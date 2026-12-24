"""A server's own slash commands: a name and a text or an embed, answered by the bot.

They are registered together with the server's copy of the bot's commands (bot/core/guild_commands.py), so members find them
in Discord's list like any other command. Discord allows 100 commands per server; what the bot leaves free is theirs.
"""
from __future__ import annotations

import json
import random
import re
import time
from typing import Any

import discord

from bot.core.reply_language import literal
from bot.core.texts import speaker
from config import Config

NAME = re.compile(r"[-_\w]{1,32}")
IMAGE = re.compile(r"https://[^\s\"<>]{4,480}")
DEFAULTS: dict[str, Any] = {"description": "", "text": "", "embed": 0, "title": "", "color": "#8b7cff", "image": "", "thumbnail": "", "footer": "", "private": 0, "target": 0, "role_id": "", "cooldown": 0, "enabled": 1}
SIZES = {"description": 100, "text": 2000, "title": 256, "footer": 200, "image": 500, "thumbnail": 500}
VARIABLES = ("{mention}", "{user}", "{username}", "{server}", "{members}", "{channel}", "{target}", "{random: a | b | c}")
PROBLEMS = {   # Hungarian source texts, translated by the website and by the reply table
    "name": "A név 1-32 karakter: kisbetű, szám, kötőjel vagy aláhúzás.", "taken": "Ilyen nevű parancsa már van a botnak. Válassz másikat.", "empty": "Írj választ a parancshoz.",
    "image": "A kép https:// kezdetű link legyen.", "limit": "Elérted a saját parancsok számát.", "full": "A Discord szerverenként 100 parancsot enged, és nincs több szabad hely.",
}
TEXT = speaker({
    "role": ("You need the role {role} for this command.", "Ehhez a parancshoz a(z) {role} rang kell.", "Für diesen Befehl brauchst du die Rolle {role}.", "このコマンドには {role} ロールが必要です。"),
    "wait": ("You can use this command again <t:{at}:R>.", "Ezt a parancsot ekkor használhatod újra: <t:{at}:R>.", "Du kannst diesen Befehl <t:{at}:R> wieder benutzen.", "このコマンドは <t:{at}:R> に再度使えます。"),
    "who": ("Which member?", "Melyik tag?", "Welches Mitglied?", "どのメンバー？"),
    "own": ("A command of this server.", "Ennek a szervernek a saját parancsa.", "Ein Befehl dieses Servers.", "このサーバーのコマンド。"),
})
_last: dict[tuple[int, str, int], float] = {}


class CustomError(ValueError):
    """``str(exc)`` is a ready Hungarian text from ``PROBLEMS``."""


def clean(body: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = body.get(key, default)
        if isinstance(default, int):
            try:
                out[key] = int(value)
            except (TypeError, ValueError):
                out[key] = default
        else:
            out[key] = str(value or "").strip()[:SIZES.get(key, 40)]
    for key in ("embed", "private", "target", "enabled"):
        out[key] = int(bool(out[key]))
    out["cooldown"] = min(max(out["cooldown"], 0), 86400)
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", out["color"]):
        out["color"] = DEFAULTS["color"]
    out["role_id"] = out["role_id"] if out["role_id"].isdigit() else ""
    if any(out[k] and not IMAGE.fullmatch(out[k]) for k in ("image", "thumbnail")):
        raise CustomError(PROBLEMS["image"])
    if not (out["text"] or out["embed"] and (out["title"] or out["image"])):
        raise CustomError(PROBLEMS["empty"])
    return out


def _row(row: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(row["data"])
    except (TypeError, ValueError):
        data = {}
    return {**DEFAULTS, **(data if isinstance(data, dict) else {}), "name": row["name"], "uses": row["uses"]}


async def items(db: Any, guild_id: int) -> list[dict[str, Any]]:
    return [_row(r) for r in await db.fetch_all("SELECT * FROM custom_commands WHERE guild_id = ? ORDER BY name", (guild_id,))]


async def get(db: Any, guild_id: int, name: str) -> dict[str, Any] | None:
    row = await db.fetch_one("SELECT * FROM custom_commands WHERE guild_id = ? AND name = ?", (guild_id, name))
    return _row(row) if row else None


def taken(tree: Any) -> set[str]:
    return {c.name for c in tree.get_commands(type=discord.AppCommandType.chat_input)}


async def limit(bot: Any, guild_id: int) -> int:
    free = 100 - len(taken(bot.tree))
    return max(0, min(free, Config.MAX_CUSTOM_COMMANDS))


async def save(bot: Any, guild_id: int, name: Any, body: dict[str, Any], old: str | None = None) -> str:
    """Create or change a command. ``old`` = its name so far."""
    name = str(name or "").strip().lstrip("/").lower().replace(" ", "-")
    if not NAME.fullmatch(name) or name != name.lower():
        raise CustomError(PROBLEMS["name"])
    if name in taken(bot.tree):
        raise CustomError(PROBLEMS["taken"])
    data = clean(body)
    known = {c["name"] for c in await items(bot.db, guild_id)}
    if name != old and name in known and old is not None:
        raise CustomError(PROBLEMS["taken"])
    if name not in known and old not in known and len(known) >= await limit(bot, guild_id):
        raise CustomError(PROBLEMS["limit"] if len(known) + len(taken(bot.tree)) < 100 else PROBLEMS["full"])
    if old in known and old != name:
        await bot.db.execute("UPDATE custom_commands SET name = ? WHERE guild_id = ? AND name = ?", (name, guild_id, old))
    await bot.db.execute("INSERT INTO custom_commands (guild_id, name, data, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, name) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
                         (guild_id, name, json.dumps(data, ensure_ascii=False), int(time.time())))
    bot.command_languages.changed(guild_id)
    return name


async def remove(bot: Any, guild_id: int, name: str) -> bool:
    if await get(bot.db, guild_id, name) is None:
        return False
    await bot.db.execute("DELETE FROM custom_commands WHERE guild_id = ? AND name = ?", (guild_id, name))
    bot.command_languages.changed(guild_id)
    return True


async def payload(bot: Any, guild_id: int, lang: str) -> list[dict[str, Any]]:
    """What Discord gets to register. Never more than there is room for."""
    states = getattr(bot, "features", None)
    if states is not None and not states.on("customcommands"):
        return []
    names, out = taken(bot.tree), []
    for item in await items(bot.db, guild_id):
        if item["enabled"] and item["name"] not in names:
            out.append({"type": 1, "name": item["name"], "description": item["description"] or TEXT(lang, "own"),
                        "options": [{"type": 6, "name": "member", "description": TEXT(lang, "who"), "required": True}] if item["target"] else []})
    return out[:await limit(bot, guild_id)]


def fill(text: str, guild: Any, user: Any, channel: Any, target: Any = None, choose: Any = random.choice) -> str:
    values = {"mention": getattr(user, "mention", ""), "user": getattr(user, "display_name", ""), "username": getattr(user, "name", ""), "server": getattr(guild, "name", ""),
              "members": f"{getattr(guild, 'member_count', 0) or 0:,}".replace(",", " "), "channel": getattr(channel, "mention", ""), "target": getattr(target, "mention", "")}
    # Everything in one pass: a member's name that looks like a variable stays a name.
    return re.sub(r"\{(?:random:([^{}]*)|(\w+))\}", lambda m: choose([p.strip() for p in m[1].split("|")]) if m[1] is not None else str(values[m[2]]) if m[2] in values else m[0], text)


def message(item: dict[str, Any], guild: Any, user: Any, channel: Any, target: Any = None) -> dict[str, Any]:
    """Arguments of ``send``."""
    say = lambda key, size: fill(item[key], guild, user, channel, target)[:size]  # noqa: E731
    pings = discord.AllowedMentions(everyone=False, roles=False, users=[u for u in (user, target) if isinstance(u, (discord.User, discord.Member))])
    if not item["embed"]:
        return {"content": say("text", 2000), "allowed_mentions": pings}
    card = discord.Embed(title=say("title", 256) or None, description=say("text", 4000) or None, color=int(item["color"][1:], 16))
    if item["image"]:
        card.set_image(url=item["image"])
    if item["thumbnail"]:
        card.set_thumbnail(url=item["thumbnail"])
    if item["footer"]:
        card.set_footer(text=say("footer", 200))
    return {"embed": card, "allowed_mentions": pings}


async def run(interaction: discord.Interaction) -> bool:
    """Answers when the used command belongs to the server. False: it is one of the bot's own."""
    data, bot = interaction.data or {}, interaction.client
    name = str(data.get("name") or "")
    tree = getattr(bot, "tree", None)
    if not interaction.guild_id or data.get("type", 1) != 1 or tree is None or name in taken(tree):
        return False
    item = await get(bot.db, interaction.guild_id, name)  # type: ignore[attr-defined]
    if item is None:
        return False
    lang = await bot.db.get_language(interaction.guild_id)  # type: ignore[attr-defined]
    member, guild = interaction.user, interaction.guild
    problem = None
    if item["role_id"] and not any(str(r.id) == item["role_id"] for r in getattr(member, "roles", ())) and not interaction.permissions.manage_guild:
        problem = TEXT(lang, "role", role=f"<@&{item['role_id']}>")
    key, now = (interaction.guild_id, name, member.id), time.time()
    if problem is None and item["cooldown"] and _last.get(key, 0) + item["cooldown"] > now:
        problem = TEXT(lang, "wait", at=int(_last[key] + item["cooldown"]) + 1)
    with literal():
        if problem:
            await interaction.response.send_message(problem, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return True
        if item["cooldown"]:
            if len(_last) > 5000:
                _last.clear()
            _last[key] = now
        chosen = next((o.get("value") for o in data.get("options") or [] if o.get("name") == "member"), None)
        target = guild.get_member(int(chosen)) if guild and str(chosen or "").isdigit() else None
        await interaction.response.send_message(**message(item, guild, member, interaction.channel, target or member), ephemeral=bool(item["private"]))
    await bot.db.execute("UPDATE custom_commands SET uses = uses + 1 WHERE guild_id = ? AND name = ?", (interaction.guild_id, name))  # type: ignore[attr-defined]
    return True
