"""Giveaways: requirements, bonus entries, drawing, and the message. Used by /giveaway."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Any

import discord

from bot.core.reply_language import literal
from bot.core.texts import speaker

logger = logging.getLogger("bot.giveaways")
_rng = random.SystemRandom()
_writing = asyncio.Lock()      # two members can press at the same moment
LIMIT = 25                      # running at the same time per server
MAX_WINNERS, MAX_SECONDS = 50, 365 * 86400
OPTIONS: dict[str, Any] = {
    "description": "", "image": "", "color": "#8b7cff", "ping_role_id": None,
    "role_id": None, "blocked_role_id": None, "min_level": 0, "min_account_days": 0, "min_member_days": 0,
    "bonus_role_id": None, "bonus_entries": 1, "dm": 1, "winner_role_id": None, "paused": 0, "left": 0, "winners": [],
}
TEXT = speaker({
    "head": ("🎉 Giveaway: {prize}", "🎉 Nyereményjáték: {prize}", "🎉 Gewinnspiel: {prize}", "🎉 プレゼント企画: {prize}"),
    "over": ("🎉 Giveaway ended: {prize}", "🎉 Lezárult nyereményjáték: {prize}", "🎉 Gewinnspiel beendet: {prize}", "🎉 終了したプレゼント企画: {prize}"),
    "press": ("Press the button below to join!", "Kattints a lenti gombra a jelentkezéshez!", "Klicke unten auf den Button, um mitzumachen!", "下のボタンを押して参加しよう！"),
    "winners": ("**Winners:** {n}", "**Nyertesek száma:** {n}", "**Gewinner:** {n}", "**当選者数:** {n}"),
    "ends": ("**Ends:** {when}", "**Vége:** {when}", "**Endet:** {when}", "**終了:** {when}"),
    "paused": ("⏸️ **Paused**", "⏸️ **Szünetel**", "⏸️ **Pausiert**", "⏸️ **一時停止中**"),
    "host": ("**Host:** {who}", "**Házigazda:** {who}", "**Veranstalter:** {who}", "**主催者:** {who}"),
    "won": ("**Winners:** {who}", "**Nyertesek:** {who}", "**Gewinner:** {who}", "**当選者:** {who}"),
    "nobody": ("No valid entries.", "Nem volt érvényes jelentkező.", "Keine gültigen Teilnahmen.", "有効な応募がありませんでした。"),
    "rules": ("Requirements", "Feltételek", "Bedingungen", "参加条件"),
    "r_role": ("Role: {x}", "Rang: {x}", "Rolle: {x}", "ロール: {x}"),
    "r_blocked": ("Not with the role {x}", "Nem lehet {x} rangod", "Nicht mit der Rolle {x}", "{x} ロール所持者は不可"),
    "r_level": ("Level {x} or higher", "Legalább {x}. szint", "Mindestens Level {x}", "レベル {x} 以上"),
    "r_account": ("Account at least {x} days old", "Legalább {x} napos fiók", "Konto mindestens {x} Tage alt", "アカウント作成から {x} 日以上"),
    "r_member": ("On this server for {x} days", "Legalább {x} napja a szerveren", "Seit {x} Tagen auf dem Server", "サーバー参加から {x} 日以上"),
    "r_bonus": ("{x} gets {n} entries", "{x}: {n} esély", "{x} bekommt {n} Lose", "{x} は {n} 口"),
    "count": ("{n} entries", "{n} jelentkező", "{n} Teilnahmen", "応募 {n} 件"),
    "join": ("Join ({n})", "Jelentkezés ({n})", "Mitmachen ({n})", "参加 ({n})"),
    "grats": ("🎉 Congratulations {who}! You won **{prize}**!", "🎉 Gratulálunk, {who}! A nyeremény: **{prize}**!", "🎉 Glückwunsch {who}! Ihr habt **{prize}** gewonnen!", "🎉 {who} さん、おめでとうございます！ **{prize}** に当選しました！"),
    "again": ("🎉 New draw: congratulations {who}! You won **{prize}**!", "🎉 Újrasorsolás: gratulálunk, {who}! A nyeremény: **{prize}**!", "🎉 Neue Ziehung: Glückwunsch {who}! Ihr habt **{prize}** gewonnen!", "🎉 再抽選: {who} さん、おめでとうございます！ **{prize}** に当選しました！"),
    "none": ("**{prize}** ended without a valid entry.", "A(z) **{prize}** sorsolás érvényes jelentkező nélkül zárult.", "**{prize}** endete ohne gültige Teilnahme.", "**{prize}** は有効な応募がないまま終了しました。"),
    "dm": ("🎉 You won **{prize}** on **{server}**!\n{url}", "🎉 Megnyerted ezt: **{prize}**, itt: **{server}**!\n{url}", "🎉 Du hast **{prize}** auf **{server}** gewonnen!\n{url}", "🎉 **{server}** で **{prize}** に当選しました！\n{url}"),
    "joined": ("🎉 You're in, good luck!", "🎉 Jelentkeztél, sok sikert!", "🎉 Du bist dabei, viel Glück!", "🎉 参加しました。幸運を！"),
    "joined_n": ("🎉 You're in with **{n}** entries, good luck!", "🎉 Jelentkeztél **{n}** eséllyel, sok sikert!", "🎉 Du bist mit **{n}** Losen dabei, viel Glück!", "🎉 **{n}** 口で参加しました。幸運を！"),
    "out": ("You left the giveaway.", "Kiléptél a nyereményjátékból.", "Du nimmst nicht mehr teil.", "参加を取り消しました。"),
    "gone": ("❌ This giveaway no longer exists.", "❌ Ez a nyereményjáték már nem található.", "❌ Dieses Gewinnspiel gibt es nicht mehr.", "❌ この企画はもう存在しません。"),
    "ended": ("❌ This giveaway has ended.", "❌ Ez a nyereményjáték már lezárult.", "❌ Dieses Gewinnspiel ist beendet.", "❌ この企画は終了しました。"),
    "pausing": ("⏸️ This giveaway is paused, try again later.", "⏸️ Ez a nyereményjáték most szünetel, próbáld később.", "⏸️ Dieses Gewinnspiel ist pausiert.", "⏸️ この企画は一時停止中です。"),
    "own": ("❌ You can't join your own giveaway.", "❌ A saját nyereményjátékodra nem jelentkezhetsz.", "❌ Du kannst nicht an deinem eigenen Gewinnspiel teilnehmen.", "❌ 自分の企画には参加できません。"),
    "cant": ("❌ You can't join yet. Missing: {what}", "❌ Még nem jelentkezhetsz. Hiányzik: {what}", "❌ Du kannst noch nicht mitmachen. Es fehlt: {what}", "❌ まだ参加できません。条件: {what}"),
})
PROBLEMS = {   # Hungarian: also the keys of the website's translations
    "prize": "Add meg a nyereményt (legfeljebb 200 karakter).", "channel": "Válassz egy szöveges csatornát.", "rights": "A botnak nincs joga üzenetet és beágyazást küldeni ide.",
    "time": "Az időtartam 30 másodperc és 1 év között lehet.", "limit": f"Egyszerre legfeljebb {LIMIT} nyereményjáték futhat.", "image": "A kép https:// kezdetű link legyen.",
}


class GiveawayError(ValueError):
    def __init__(self, kind: str) -> None:
        super().__init__(PROBLEMS[kind])
        self.kind = kind


def options(ga: dict[str, Any]) -> dict[str, Any]:
    try:
        saved = json.loads(ga.get("options") or "{}")
    except ValueError:
        saved = {}
    return {**OPTIONS, **{k: v for k, v in saved.items() if k in OPTIONS}}


def entries(ga: dict[str, Any]) -> list[int]:
    return [int(u) for u in json.loads(ga["participants"] or "[]") if int(u) != ga["host_id"]]


def clean_options(guild: discord.Guild, values: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(old or OPTIONS)
    for key, value in values.items():
        if key not in OPTIONS or key in ("paused", "left", "winners"):
            continue
        if key.endswith("role_id"):
            try:
                role = guild.get_role(int(value)) if value else None
            except (TypeError, ValueError):
                role = None
            out[key] = role.id if role and not role.is_default() else None
        elif key in ("description", "image"):
            out[key] = str(value or "").strip()[:1500 if key == "description" else 500]
        elif key == "color":
            out[key] = str(value).lower() if re.fullmatch(r"#[0-9a-fA-F]{6}", str(value or "")) else OPTIONS["color"]
        else:
            top = {"bonus_entries": 20, "min_level": 500, "dm": 1}.get(key, 3650)
            try:
                out[key] = max(1 if key == "bonus_entries" else 0, min(top, int(value or 0)))
            except (TypeError, ValueError):
                pass
    if out["image"] and not re.fullmatch(r"https://[^\s\"<>]+", out["image"]):
        raise GiveawayError("image")
    return out


def rules(opts: dict[str, Any], lang: str) -> list[str]:
    out = [TEXT(lang, key, x=f"<@&{opts[name]}>" if name.endswith("role_id") else opts[name])
           for key, name in (("r_role", "role_id"), ("r_blocked", "blocked_role_id"), ("r_level", "min_level"), ("r_account", "min_account_days"), ("r_member", "min_member_days")) if opts[name]]
    if opts["bonus_role_id"] and opts["bonus_entries"] > 1:
        out.append("✨ " + TEXT(lang, "r_bonus", x=f"<@&{opts['bonus_role_id']}>", n=opts["bonus_entries"]))
    return out


def embed(ga: dict[str, Any], lang: str) -> discord.Embed:
    opts, over = options(ga), bool(ga["ended"])
    lines = [opts["description"]] if opts["description"] else []
    if over:
        who = " ".join(f"<@{u}>" for u in opts["winners"]) or TEXT(lang, "nobody")
        lines += ["", TEXT(lang, "won", who=who)[:2000], TEXT(lang, "host", who=f"<@{ga['host_id']}>")]
    else:
        end = ga["end_time"]
        lines += [TEXT(lang, "press"), "", TEXT(lang, "winners", n=ga["winner_count"]), TEXT(lang, "paused") if opts["paused"] else TEXT(lang, "ends", when=f"<t:{end}:R> (<t:{end}:f>)"),
                  TEXT(lang, "host", who=f"<@{ga['host_id']}>")]
    out = discord.Embed(title=TEXT(lang, "over" if over else "head", prize=ga["prize"])[:256], description="\n".join(lines).strip()[:4096], color=0x95A5A6 if over else discord.Color.from_str(opts["color"]))
    needs = rules(opts, lang)
    if needs and not over:
        out.add_field(name=TEXT(lang, "rules"), value="\n".join(needs)[:1024], inline=False)
    if opts["image"]:
        out.set_image(url=opts["image"])
    if over:
        out.set_footer(text=TEXT(lang, "count", n=len(entries(ga))))
    return out


def view(ga: dict[str, Any], lang: str) -> discord.ui.View | None:
    if ga["ended"]:
        return None
    from bot.views.giveaway_views import GiveawayView
    out = GiveawayView()
    out.join_button.label = TEXT(lang, "join", n=len(entries(ga)))
    out.join_button.disabled = bool(options(ga)["paused"])
    return out


async def level(db: Any, guild_id: int, user_id: int) -> int:
    row = await db.fetch_one("SELECT level FROM levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
    return int((row or {}).get("level") or 0)


async def missing(db: Any, opts: dict[str, Any], member: discord.Member, lang: str) -> list[str]:
    """The requirements that this member doesn't meet."""
    have, now, out = {r.id for r in member.roles}, discord.utils.utcnow(), []
    if opts["role_id"] and member.guild.get_role(opts["role_id"]) and opts["role_id"] not in have:
        out.append(TEXT(lang, "r_role", x=f"<@&{opts['role_id']}>"))
    if opts["blocked_role_id"] in have:
        out.append(TEXT(lang, "r_blocked", x=f"<@&{opts['blocked_role_id']}>"))
    if opts["min_level"] and await level(db, member.guild.id, member.id) < opts["min_level"]:
        out.append(TEXT(lang, "r_level", x=opts["min_level"]))
    if opts["min_account_days"] and (now - member.created_at).days < opts["min_account_days"]:
        out.append(TEXT(lang, "r_account", x=opts["min_account_days"]))
    if opts["min_member_days"] and (member.joined_at is None or (now - member.joined_at).days < opts["min_member_days"]):
        out.append(TEXT(lang, "r_member", x=opts["min_member_days"]))
    return out


def chances(opts: dict[str, Any], member: discord.Member) -> int:
    return int(opts["bonus_entries"]) if opts["bonus_role_id"] and any(r.id == opts["bonus_role_id"] for r in member.roles) else 1


async def draw(db: Any, guild: discord.Guild, ga: dict[str, Any], count: int, skip: set[int] = frozenset()) -> list[int]:
    """Members who left or lost a requirement can't win. More entries mean a better chance, but one member wins once."""
    opts, pool = options(ga), {}
    for uid in dict.fromkeys(entries(ga)):
        member = guild.get_member(uid)
        if member is not None and uid not in skip and not await missing(db, opts, member, "en"):
            pool[uid] = chances(opts, member)
    out: list[int] = []
    while pool and len(out) < count:
        uid = _rng.choices(list(pool), list(pool.values()))[0]
        out.append(uid)
        del pool[uid]
    return out


def _channel(guild: discord.Guild, value: Any) -> discord.TextChannel:
    try:
        channel = guild.get_channel(int(value))
    except (TypeError, ValueError):
        channel = None
    if not isinstance(channel, discord.TextChannel):
        raise GiveawayError("channel")
    rights = channel.permissions_for(guild.me)
    if not (rights.view_channel and rights.send_messages and rights.embed_links):
        raise GiveawayError("rights")
    return channel


async def get(db: Any, guild_id: int, message_id: int) -> dict[str, Any] | None:
    return await db.fetch_one("SELECT * FROM giveaways WHERE guild_id = ? AND message_id = ?", (guild_id, message_id))


async def running(db: Any, guild_id: int) -> list[dict[str, Any]]:
    return await db.fetch_all("SELECT * FROM giveaways WHERE guild_id = ? AND ended = 0 ORDER BY end_time", (guild_id,))


async def create(bot: Any, guild: discord.Guild, host_id: int, prize: str, seconds: int | None, winners: int, channel_id: Any, values: dict[str, Any]) -> dict[str, Any]:
    prize = " ".join(str(prize or "").split())
    if not 1 <= len(prize) <= 200:
        raise GiveawayError("prize")
    if not seconds or not 30 <= seconds <= MAX_SECONDS:
        raise GiveawayError("time")
    channel, opts = _channel(guild, channel_id), clean_options(guild, values)
    if len(await running(bot.db, guild.id)) >= LIMIT:
        raise GiveawayError("limit")
    ga = {"guild_id": guild.id, "channel_id": channel.id, "message_id": 0, "prize": prize, "winner_count": max(1, min(MAX_WINNERS, winners)), "end_time": int(time.time()) + seconds,
          "host_id": host_id, "ended": 0, "participants": "[]", "options": json.dumps(opts)}
    lang = await bot.db.get_language(guild.id, channel.id)
    role = guild.get_role(opts["ping_role_id"]) if opts["ping_role_id"] else None
    with literal():
        message = await channel.send(role.mention if role else None, embed=embed(ga, lang), view=view(ga, lang), allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False))
    ga["message_id"] = message.id
    ga["id"] = await bot.db.execute(f"INSERT INTO giveaways ({', '.join(ga)}) VALUES ({', '.join('?' * len(ga))})", tuple(ga.values()))
    return ga


async def save(db: Any, ga: dict[str, Any], **values: Any) -> dict[str, Any]:
    if "options" in values:
        values["options"] = json.dumps(values["options"])
    await db.execute(f"UPDATE giveaways SET {', '.join(k + ' = ?' for k in values)} WHERE id = ?", (*values.values(), ga["id"]))
    return {**ga, **values}


async def show(bot: Any, guild: discord.Guild, ga: dict[str, Any]) -> None:
    """Bring the message up to date."""
    channel = guild.get_channel(ga["channel_id"])
    if channel is None:
        return
    lang = await bot.db.get_language(guild.id, channel.id)
    try:
        with literal():
            await channel.get_partial_message(ga["message_id"]).edit(embed=embed(ga, lang), view=view(ga, lang))
    except discord.HTTPException as exc:
        logger.info("A nyereményjáték üzenete nem frissíthető (%s): %s", ga["message_id"], exc)


async def edit(bot: Any, guild: discord.Guild, ga: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {"options": clean_options(guild, values, options(ga))}
    if values.get("prize") is not None:
        prize = " ".join(str(values["prize"]).split())
        if not 1 <= len(prize) <= 200:
            raise GiveawayError("prize")
        changes["prize"] = prize
    if values.get("winners"):
        changes["winner_count"] = max(1, min(MAX_WINNERS, int(values["winners"])))
    if values.get("seconds"):   # counted from now
        if not 30 <= int(values["seconds"]) <= MAX_SECONDS:
            raise GiveawayError("time")
        changes["end_time"] = int(time.time()) + int(values["seconds"])
        if changes["options"]["paused"]:
            changes["options"]["left"] = int(values["seconds"])
    ga = await save(bot.db, ga, **changes)
    await show(bot, guild, ga)
    return ga


async def pause(bot: Any, guild: discord.Guild, ga: dict[str, Any]) -> dict[str, Any]:
    """Stop the clock, or let it go on with the time that was left."""
    opts, now = options(ga), int(time.time())
    if opts["paused"]:
        ga = await save(bot.db, ga, end_time=now + max(30, int(opts["left"])), options={**opts, "paused": 0})
    else:
        ga = await save(bot.db, ga, end_time=now + 50 * 365 * 86400, options={**opts, "paused": 1, "left": max(30, ga["end_time"] - now)})
    await show(bot, guild, ga)
    return ga


async def cancel(bot: Any, guild: discord.Guild, ga: dict[str, Any]) -> None:
    await bot.db.execute("DELETE FROM giveaways WHERE id = ?", (ga["id"],))
    channel = guild.get_channel(ga["channel_id"])
    try:
        if channel is not None:
            await channel.get_partial_message(ga["message_id"]).delete()
    except discord.HTTPException:
        pass


async def _reward(bot: Any, guild: discord.Guild, ga: dict[str, Any], winners: list[int], key: str) -> None:
    opts, channel = options(ga), guild.get_channel(ga["channel_id"])
    lang = await bot.db.get_language(guild.id, ga["channel_id"])
    who = ", ".join(f"<@{u}>" for u in winners)
    url = f"https://discord.com/channels/{guild.id}/{ga['channel_id']}/{ga['message_id']}"
    if channel is not None:
        try:
            with literal():
                await channel.send(TEXT(lang, key if winners else "none", who=who, prize=ga["prize"])[:2000], allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
                                   reference=discord.MessageReference(message_id=ga["message_id"], channel_id=channel.id, fail_if_not_exists=False))
        except discord.HTTPException as exc:
            logger.warning("A nyertesek kihirdetése sikertelen (guild %d): %s", guild.id, exc)
    role = guild.get_role(opts["winner_role_id"]) if opts["winner_role_id"] else None
    for uid in winners:
        member = guild.get_member(uid)
        if member is None:
            continue
        try:
            if role is not None and role < guild.me.top_role:
                await member.add_roles(role, reason="Giveaway")
            if opts["dm"]:
                with literal():
                    await member.send(TEXT(lang, "dm", prize=ga["prize"], server=guild.name, url=url))
        except discord.HTTPException:
            pass   # closed DMs


async def finish(bot: Any, guild: discord.Guild, ga: dict[str, Any]) -> list[int]:
    ga = await save(bot.db, ga, ended=1)   # first, so that it can't be drawn twice
    winners = await draw(bot.db, guild, ga, ga["winner_count"])
    ga = await save(bot.db, ga, options={**options(ga), "winners": winners, "paused": 0}, end_time=min(ga["end_time"], int(time.time())))
    await show(bot, guild, ga)
    await _reward(bot, guild, ga, winners, "grats")
    return winners


async def reroll(bot: Any, guild: discord.Guild, ga: dict[str, Any], count: int = 1) -> list[int]:
    """New winners; earlier ones can't be drawn again."""
    opts = options(ga)
    winners = await draw(bot.db, guild, ga, count, set(opts["winners"]))
    if winners:
        ga = await save(bot.db, ga, options={**opts, "winners": [*opts["winners"], *winners]})
        await show(bot, guild, ga)
        await _reward(bot, guild, ga, winners, "again")
    return winners


async def toggle(bot: Any, member: discord.Member, message_id: int, lang: str) -> tuple[str, dict[str, Any] | None]:
    """The button: join or leave. Returns the answer and, when the number changed, the giveaway."""
    ga = await get(bot.db, member.guild.id, message_id)
    if ga is None:
        return TEXT(lang, "gone"), None
    opts = options(ga)
    if ga["ended"] or opts["paused"]:
        return TEXT(lang, "ended" if ga["ended"] else "pausing"), None
    if member.id == ga["host_id"]:
        return TEXT(lang, "own"), None
    joined = member.id in entries(ga)
    if not joined:
        lack = await missing(bot.db, opts, member, lang)
        if lack:
            return TEXT(lang, "cant", what=" · ".join(lack)), None
    async with _writing:
        ga = await get(bot.db, member.guild.id, message_id) or ga
        people = [u for u in entries(ga) if u != member.id] + ([] if joined else [member.id])
        ga = await save(bot.db, ga, participants=json.dumps(people))
    if joined:
        return TEXT(lang, "out"), ga
    n = chances(opts, member)
    return TEXT(lang, "joined_n" if n > 1 else "joined", n=n), ga
