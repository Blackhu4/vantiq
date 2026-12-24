"""Slash commands registered per server, so their descriptions follow the server's /language.

Discord shows a command's description in the language of each viewer's own Discord app; there is no setting for
"this server is Hungarian". A server's own copy of the commands can carry one language for everybody, so the bot
registers the full list on every server. Globally it only keeps the commands of ``everywhere.py``, for people who added the
bot to their own account. Those carry the texts of all languages, because no server decides there.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

import discord
from discord import app_commands

from bot.core.command_catalog import DESCRIPTIONS as SHORT, DEVELOPER_NAMES
from bot.core.command_descriptions import DESCRIPTIONS
from bot.core.features import FeatureStates
from bot.core import everywhere
from bot.core.i18n import meta_text
from bot.core.reply_language import table, translate
from bot.services import custom_commands
from config import Config

logger = logging.getLogger("bot.commands")

# Hungarian halves of two-language choices that have no accent to recognise them by.
HUNGARIAN = {"Ki", "Lista", "Fej", "Hang", "Rangok", "Tagok", "Magas", "Alacsony", "Szerver", "Nagyobb vagy kisebb", "AutoMod & Anti-Raid"}


def _describe(name: str, current: str, lang: str) -> str:
    known = DESCRIPTIONS.get(name) or {}
    short = SHORT.get(name)
    text = known.get(lang) or known.get("en") or (short[1 if lang == "hu" else 0] if short else None) or translate(current, lang, True)
    return text[:100] or name


def _choice(name: str, lang: str) -> str:
    known = meta_text(name, lang)
    return known if known != name else _halves(name, lang)


def _halves(name: str, lang: str) -> str:
    """"Off / Ki" becomes one language; everything else goes through the reply table."""
    halves = name.split(" / ")
    if len(halves) == 2:
        rows = table("en").exact
        bare = [h.split(" ", 1)[1] if h[:1] and not h[0].isalnum() and " " in h else h for h in halves]
        hungarian = next((i for i, h in enumerate(bare) if any(c in "áéíóöőúüűÁÉÍÓÖŐÚÜŰ" for c in h) or h in rows or h in HUNGARIAN), None)
        if hungarian is not None:
            lead = halves[0].split(" ")[0] + " " if halves[0][:1] and not halves[0][:1].isalnum() else ""
            picked = halves[hungarian if lang == "hu" else 1 - hungarian]
            return picked if picked.startswith(lead) else lead + picked
    return translate(name, lang, True)


def localize(payload: dict[str, Any], lang: str, path: str = "") -> dict[str, Any]:
    """One command (or option) payload in one language, without the per-viewer translations."""
    out = {k: v for k, v in payload.items() if not k.endswith("_localizations")}
    name = f"{path} {out['name']}".strip()
    group = out.get("type") in (1, 2) or not path
    if out.get("type") == 1 and path and "options" not in payload and "description" not in payload:
        return out   # context menus have no description
    if "description" in out and (group or out.get("type") in (None, 1, 2)):
        out["description"] = _describe(name, out["description"], lang)
    elif "description" in out:
        known = meta_text(out["description"], lang, out["name"])
        text = known if known != out["description"] else translate(known, lang, True)
        out["description"] = ("…" if not text else text)[:100]
    if out.get("choices"):
        out["choices"] = [{"name": _choice(c["name"], lang)[:100], "value": c["value"]} for c in out["choices"]]
    if out.get("options"):
        # Only (sub)commands extend the name; ordinary options keep the command's own name out of the lookup.
        out["options"] = [localize(o, lang, name) for o in out["options"]]
    return out


def in_all_languages(payload: dict[str, Any]) -> dict[str, Any]:
    """English texts plus Discord's own translations: every person reads them in the language of their Discord."""
    base = localize(payload, "en")
    others = {lang: localize(payload, lang) for lang in ("hu", "de", "ja")}

    def merge(item: dict[str, Any], rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
        out = dict(item)
        if "description" in item:
            out["description_localizations"] = {k: r["description"] for k, r in rows.items() if r["description"] != item["description"]} or None
        if item.get("choices"):
            out["choices"] = [{**c, "name_localizations": {k: r["choices"][n]["name"] for k, r in rows.items() if r["choices"][n]["name"] != c["name"]} or None} for n, c in enumerate(item["choices"])]
        if item.get("options"):
            out["options"] = [merge(o, {k: r["options"][n] for k, r in rows.items()}) for n, o in enumerate(item["options"])]
        return out
    return merge(base, others)


class CommandLanguages:
    def __init__(self, bot: Any) -> None:
        self.bot, self._lock = bot, asyncio.Lock()
        self._base: list[dict[str, Any]] | None = None
        self._tasks: set[asyncio.Task] = set()

    def base(self) -> list[dict[str, Any]]:
        """Every command as Discord gets it, without those of a feature that the bot owner switched off."""
        if self._base is None:
            self._base = [c.to_dict(self.bot.tree) for c in self.bot.tree.get_commands()]
        states = getattr(self.bot, "features", None)
        hidden = states.hidden_cogs() if isinstance(states, FeatureStates) else set()
        if not hidden:
            return self._base
        gone = {c.qualified_name for c in self.bot.tree.walk_commands() if isinstance(c, app_commands.Command) and getattr(c.binding, "qualified_name", None) in hidden}
        coinless = not states.on("arcade")   # /game twentyone stays, but without its option for coins

        def keep(item: dict[str, Any], path: str = "") -> dict[str, Any] | None:
            name = f"{path} {item['name']}".strip()
            if name in gone:
                return None
            options = item.get("options") or []
            if name == "game twentyone" and coinless:
                return {**item, "options": [o for o in options if o["name"] != "coins"]}
            if not any(o.get("type") in (1, 2) for o in options):
                return item
            left = [o for o in (keep(o, name) for o in options) if o]
            return {**item, "options": left} if left else None
        return [c for c in map(keep, self._base) if c]

    def payload(self, lang: str, open_to_all: bool = False) -> list[dict[str, Any]]:
        """``open_to_all``: this server uses fake permissions, so the bot itself checks who may use a command."""
        out = [localize(c, lang) for c in self.base()]
        if open_to_all:
            for command in out:
                if command["name"] not in DEVELOPER_NAMES and command.get("default_member_permissions") is not None:
                    command["default_member_permissions"] = None
        return out

    async def allow_user_install(self) -> bool:
        """Turn on "User Install" for the application, like in the Developer Portal. The server part stays as it is."""
        if not Config.USER_INSTALL:
            return False
        route = discord.http.Route
        try:
            app = await self.bot.http.request(route("GET", "/applications/@me"))
            kinds = dict(app.get("integration_types_config") or {})
            if "1" not in kinds:
                kinds = {"0": {}, **kinds, "1": {"oauth2_install_params": {"scopes": ["applications.commands"], "permissions": "0"}}}
                await self.bot.http.request(route("PATCH", "/applications/@me"), json={"integration_types_config": kinds})
                logger.info("A bot mostantól felhasználói fiókhoz is hozzáadható.")
            return True
        except discord.HTTPException as exc:
            logger.warning("A felhasználói telepítés nem kapcsolható be, a Developer Portalon az Installation oldalon teheted meg: %s", exc)
            return False

    def everywhere(self, user_install: bool = True) -> list[dict[str, Any]]:
        """The global list. integration_types: 0 = server, 1 = account. contexts: 0 = servers, 1 = the bot's DM, 2 = other chats."""
        out = []
        for command in self.base():
            small = everywhere.shrink(command)
            if small is None:
                continue
            small = {**in_all_languages(small), "default_member_permissions": None}
            if not user_install:
                out.append({**small, "integration_types": [0], "contexts": [1]})
            elif command["name"] in everywhere.DM_FOR_ALL:   # not on servers: there everybody would see it twice
                out.append({**small, "integration_types": [0, 1], "contexts": [1, 2]})
            else:
                out.append({**small, "integration_types": [1], "contexts": [0, 1, 2]})
        return out

    async def sync_dm(self) -> None:
        await self._put(None, self.everywhere(await self.allow_user_install()))

    async def sync_global(self) -> int:
        """One global list for everything (GUILD_COMMANDS off): the commands of ``everywhere.py`` also work on accounts."""
        if Config.is_custom_instance() or not await self.allow_user_install():
            return len(await self.bot.tree.sync())
        payload = []
        for command in self.base():
            command = in_all_languages(command)
            if everywhere.shrink(command) is None:
                payload.append({**command, "integration_types": [0], "contexts": [0]})
            else:
                payload.append({**command, "integration_types": [0, 1], "contexts": [0, 1, 2]})
        await self._put(None, payload)
        return len(payload)

    async def sync_guild(self, guild_id: int, lang: str | None = None, force: bool = False) -> bool:
        lang = lang or await self.bot.db.get_language(guild_id)
        fakes = getattr(self.bot, "fake_permissions", None)
        open_to_all = bool(fakes and fakes.active(guild_id))
        payload = self.payload(lang, open_to_all) if Config.GUILD_COMMANDS else []
        payload += await custom_commands.payload(self.bot, guild_id, lang)
        stamp = ("o" if open_to_all else "") + hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        async with self._lock:   # one server at a time keeps us far from Discord's rate limit
            if not force and await self.bot.db.get_command_stamp(guild_id) == stamp:
                return False
            if open_to_all:   # checked by the bot from before the list is public until after it is restricted again
                fakes.open.add(guild_id)
            await self._put(guild_id, payload)
            await self.bot.db.set_command_stamp(guild_id, stamp)
            if fakes and not open_to_all:
                fakes.open.discard(guild_id)
        logger.info("Slash parancsok regisztrálva (guild=%s, nyelv=%s)", guild_id, lang)
        return True

    async def _put(self, guild_id: int | None, payload: list[dict[str, Any]]) -> None:
        http, app = self.bot.http, self.bot.application_id
        if guild_id is None:
            await http.bulk_upsert_global_commands(app, payload=payload)
        else:
            await http.bulk_upsert_guild_commands(app, guild_id, payload=payload)

    async def sync_all(self, force: bool = False) -> int:
        """Every server first, then the short global list: until then the old global commands keep working."""
        done, retry = 0, False
        for guild in list(self.bot.guilds):
            try:
                done += await self.sync_guild(guild.id, force=force)
            except discord.Forbidden:   # invited without the applications.commands scope: no command is shown there anyway
                logger.warning("Slash parancsok nem regisztrálhatók (guild=%s): hiányzó applications.commands jog", guild.id)
            except discord.HTTPException as exc:
                retry = True
                logger.warning("Slash parancsok regisztrálása sikertelen (guild=%s): %s", guild.id, exc)
        if not retry:
            await self.sync_dm()
        return done

    async def clear_all(self) -> None:
        """GUILD_COMMANDS was switched off: remove the servers' own lists, or every command would show up twice."""
        for guild in list(self.bot.guilds):
            own = await custom_commands.payload(self.bot, guild.id, await self.bot.db.get_language(guild.id))
            if own or await self.bot.db.get_command_stamp(guild.id):
                try:
                    await self._put(guild.id, own)
                    await self.bot.db.set_command_stamp(guild.id, "own" if own else "")
                except discord.HTTPException as exc:
                    logger.warning("A szerver saját parancslistája nem törölhető (guild=%s): %s", guild.id, exc)

    def changed(self, guild_id: int) -> None:
        """Called by the database when a server's language was saved, from a command."""
        async def run() -> None:
            try:
                await self.sync_guild(guild_id)
            except discord.HTTPException as exc:
                logger.warning("Slash parancsok frissítése sikertelen (guild=%s): %s", guild_id, exc)
        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
