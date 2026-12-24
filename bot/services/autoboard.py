"""Autoboard: a leaderboard message in a channel that the bot keeps up to date.

A server sets its boards up on the dashboard. A board is one message that is edited in place. When someone deletes it, the
next update sends a new one. A weekly or monthly board starts again on Monday or on the first of the month: the old
message keeps the final result, and a new one is sent as soon as there is something to show. Days are UTC, like the
daily statistics in the database.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import discord

from bot.services import leveling
from bot.core.features import running
from bot.core.reply_language import literal
from bot.services import board_image

logger = logging.getLogger("bot.autoboard")
LIMIT = 5                                   # boards per server
KINDS = {"xp": "levels", "coins": "economy", "messages": "stats", "voice": "stats", "wins": "games"}   # kind -> feature
PERIODS = {"all": 0, "day": 1, "week": 7, "month": 30}
PERIOD_KINDS = ("xp", "messages", "voice", "wins")   # stored per day; coins only have a total
RENEW = ("", "week", "month")               # when a new message starts
STYLES = ("image", "text")
SIZES = (3, 5, 10, 15, 20, 25)
INTERVALS = (10, 30, 60, 360, 1440)         # minutes
MEDALS = ("🥇", "🥈", "🥉")

TEXT: dict[str, tuple[str, str, str, str]] = {   # en, hu, de, ja
    "xp": ("Level leaderboard", "Szint ranglista", "Level-Rangliste", "レベルランキング"),
    "coins": ("Richest members", "Leggazdagabb tagok", "Reichste Mitglieder", "コインランキング"),
    "messages": ("Most messages", "Legtöbb üzenet", "Meiste Nachrichten", "メッセージランキング"),
    "voice": ("Most time in voice", "Legtöbb idő hangcsatornában", "Meiste Zeit in Sprachkanälen", "ボイス時間ランキング"),
    "wins": ("Most games won", "Legtöbb nyert játék", "Meiste gewonnene Spiele", "ゲーム勝利数ランキング"),
    "day": ("today", "ma", "heute", "今日"), "week": ("last 7 days", "elmúlt 7 nap", "letzte 7 Tage", "過去 7 日間"),
    "month": ("last 30 days", "elmúlt 30 nap", "letzte 30 Tage", "過去 30 日間"),
    "final": ("Final result", "Végeredmény", "Endstand", "最終結果"),
    "row_gain": ("**{score}** XP",) * 4,
    "row_xp": ("Level **{level}** · {score} XP", "**{level}.** szint · {score} XP", "Level **{level}** · {score} XP", "レベル **{level}** · {score} XP"),
    "row_coins": ("**{score}** coins", "**{score}** érme", "**{score}** Münzen", "**{score}** コイン"),
    "row_messages": ("**{score}** messages", "**{score}** üzenet", "**{score}** Nachrichten", "**{score}** 件"),
    "row_voice": ("**{score}** h", "**{score}** óra", "**{score}** Std.", "**{score}** 時間"),
    "row_wins": ("**{score}** wins", "**{score}** győzelem", "**{score}** Siege", "**{score}** 勝"),
    "empty": ("No data yet.", "Még nincs adat.", "Noch keine Daten.", "まだデータがありません。"),
    "updated": ("Updated", "Frissítve", "Aktualisiert", "更新"),
}


class BoardError(ValueError):
    """A user-facing error (Hungarian; the dashboard translates it)."""


def say(lang: str, key: str, **values: Any) -> str:
    return TEXT[key][{"hu": 1, "de": 2, "ja": 3}.get(lang, 0)].format(**values)


def number(value: float, lang: str) -> str:
    text = f"{value:,.1f}" if isinstance(value, float) else f"{value:,}"
    return text.translate(str.maketrans({",": "\u00a0", ".": ","})) if lang == "hu" else text.translate(str.maketrans(",.", ".,")) if lang == "de" else text


def clean(guild: discord.Guild, body: dict[str, Any]) -> dict[str, Any]:
    """The checked settings of one board."""
    raw = str(body.get("channel_id") or "")
    channel = guild.get_channel(int(raw)) if raw.isdigit() else None
    if not isinstance(channel, discord.TextChannel):
        raise BoardError("Válassz csatornát.")
    kind, period, size, every = body.get("kind"), body.get("period") or "all", body.get("size"), body.get("every")
    if kind not in KINDS or period not in PERIODS or size not in SIZES or every not in INTERVALS or isinstance(size, bool) or isinstance(every, bool):
        raise BoardError("érvénytelen érték")
    renew, style = body.get("renew") or "", body.get("style") or "image"
    if renew not in RENEW or style not in STYLES or (renew and kind not in PERIOD_KINDS):
        raise BoardError("érvénytelen érték")
    title, color = " ".join(str(body.get("title") or "").split()), str(body.get("color") or "")
    if len(title) > 100:
        raise BoardError("A cím legfeljebb 100 karakter lehet.")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise BoardError("A szín formátuma #RRGGBB legyen.")
    return {"channel_id": channel.id, "kind": kind, "period": period if kind in PERIOD_KINDS and not renew else "all", "renew": renew, "style": style, "size": size, "every": every, "title": title, "color": color}


def today() -> date:
    return datetime.now(timezone.utc).date()


def span(renew: str, day: date) -> tuple[date, date]:
    """First and last day of the week (from Monday) or the month that has this day."""
    if renew == "week":
        first = day - timedelta(days=day.weekday())
        return first, first + timedelta(days=6)
    first = day.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def dates(board: dict[str, Any]) -> tuple[date, date] | None:
    """The days a board is about, or None for all time. ``start``: an earlier week or month."""
    if board.get("renew"):
        return span(board["renew"], date.fromisoformat(board["start"]) if board.get("start") else today())
    days = PERIODS[board["period"]]
    return (today() - timedelta(days=days - 1), today()) if days else None


async def entries(db: Any, guild: discord.Guild, board: dict[str, Any], lang: str) -> list[dict[str, Any]]:
    """The people on the board: member, score (Discord text), detail and part (0-1, for the bar)."""
    between, kind = dates(board), board["kind"]
    rows = await db.recent_board(kind, guild.id, between[0].isoformat(), board["size"] + 25, between[1].isoformat()) if between \
        else await db.board(kind, guild.id, board["size"] + 25)
    out: list[dict[str, Any]] = []
    top = 0
    rules = await leveling.rules(db, guild.id) if kind == "xp" and not between else leveling.DEFAULTS
    for row in rows:
        member = guild.get_member(int(row["user_id"]))
        if member is None or member.bot:   # left the server, or a bot
            continue
        raw, detail = int(row["score"]), ""
        if kind == "xp" and not between:
            level, xp = divmod(raw, 1_000_000_000)
            need = leveling.xp_for_level(level, rules)
            detail, part = f"{number(xp, lang)} / {number(need, lang)} XP", min(1.0, xp / need)
            text = say(lang, "row_xp", level=level, score=f"{number(xp, lang)}/{number(need, lang)}")
        else:
            top = top or raw
            part = raw / top
            text = say(lang, "row_gain" if kind == "xp" else f"row_{kind}", score=number(round(raw / 3600, 1) if kind == "voice" else raw, lang))
        out.append({"member": member, "text": text, "detail": detail, "part": part})
        if len(out) == board["size"]:
            break
    return out


async def lines(db: Any, guild: discord.Guild, board: dict[str, Any], lang: str) -> list[str]:
    return [f"{MEDALS[i] if i < 3 else f'`{i + 1}.`'} **{discord.utils.escape_markdown(e['member'].display_name)}** - {e['text']}"
            for i, e in enumerate(await entries(db, guild, board, lang))]


def heading(board: dict[str, Any], lang: str, final: bool = False) -> tuple[str, str]:
    """(title, the days it covers)"""
    between = dates(board)
    when = "" if between is None else say(lang, board["period"]) if not board.get("renew") else f"{between[0]:%Y.%m.%d} - {between[1]:%Y.%m.%d}"
    return board["title"] or say(lang, board["kind"]), " · ".join(x for x in (when, say(lang, "final") if final else "") if x)


async def embed(db: Any, guild: discord.Guild, board: dict[str, Any], lang: str, final: bool = False) -> discord.Embed:
    title, when = heading(board, lang, final)
    body = "\n".join(await lines(db, guild, board, lang))
    out = discord.Embed(title=f"🏆 {title}{f' ({when})' if when else ''}"[:256], description=body[:4096] or say(lang, "empty"), color=int(board["color"][1:], 16), timestamp=discord.utils.utcnow())
    if guild.icon:
        out.set_thumbnail(url=guild.icon.url)
    return out.set_footer(text=say(lang, "updated"))


async def image(db: Any, guild: discord.Guild, board: dict[str, Any], lang: str, final: bool = False) -> bytes:
    title, when = heading(board, lang, final)
    people = await entries(db, guild, board, lang)
    icon, *faces = await asyncio.gather(board_image.fetch(guild.icon), *(board_image.fetch(e["member"].display_avatar) for e in people))
    rows = []
    for e, face in zip(people, faces):
        score = e["text"].replace("**", "")
        rows.append(board_image.Row(e["member"].display_name, str(getattr(e["member"], "name", "?")), score.split(" · ")[0], e["detail"], e["part"], face))
    subtitle = " · ".join(x for x in (guild.name, when) if x)
    return await asyncio.to_thread(board_image.draw, title, subtitle, rows, board["color"], icon, say(lang, "empty"))


def picture_file(data: bytes, title: str) -> discord.File:
    return discord.File(io.BytesIO(data), "leaderboard.png", description=title[:1024])


def allowed(bot: Any, board: dict[str, Any]) -> bool:
    return running(bot, "autoboard") and running(bot, KINDS[board["kind"]])


_locks: dict[int, asyncio.Lock] = {}   # the dashboard and the timer must not send the same board twice


def due(board: dict[str, Any], now: int) -> bool:
    waited = now - (board["last_update"] or 0)
    if waited >= board["every"] * 60:
        return True
    return bool(board["renew"] and board["start"] and board["start"] != span(board["renew"], today())[0].isoformat() and (not board["last_error"] or waited >= 600))


async def refresh(bot: Any, guild: discord.Guild, board: dict[str, Any]) -> str | None:
    """Edit the message, or send it. Returns the problem in Hungarian, or None. Never raises for Discord errors."""
    async with _locks.setdefault(board["id"], asyncio.Lock()):
        fresh = await bot.db.get_autoboard(guild.id, board["id"])
        return await _refresh(bot, guild, fresh) if fresh else None


async def _refresh(bot: Any, guild: discord.Guild, board: dict[str, Any]) -> str | None:
    channel, error, message_id, start = guild.get_channel(int(board["channel_id"])), None, board["message_id"], board["start"]
    files = False
    if not isinstance(channel, discord.TextChannel):
        error = "A csatorna nem található - válassz újat."
    else:
        rights = channel.permissions_for(guild.me)
        files = board["style"] == "image" and rights.attach_files
        if not (rights.view_channel and rights.send_messages and (files or rights.embed_links)):
            error = f"A botnak nincs joga üzenetet küldeni ide: #{channel.name}"
    if error is None:
        lang = await bot.db.get_language(guild.id, int(board["channel_id"]))

        async def content(final: bool = False) -> dict[str, Any]:
            if files:
                return {"embed": None, "file": picture_file(await image(bot.db, guild, board, lang, final), heading(board, lang)[0])}
            return {"embed": await embed(bot.db, guild, board, lang, final), "file": None}

        async def edit(final: bool = False) -> bool:
            """False when the message is gone."""
            new = await content(final)
            try:
                await channel.get_partial_message(int(message_id)).edit(embed=new["embed"], attachments=[new["file"]] if new["file"] else [])
            except discord.NotFound:
                return False
            return True

        try:
            with literal():
                waiting = False
                if board["renew"]:
                    now = span(board["renew"], today())[0].isoformat()
                    if start and start != now:   # the week or month is over
                        if message_id:
                            await edit(final=True)
                        message_id = None
                    board["start"] = start = now
                    # a new week begins without data; the first message of a new board is sent anyway
                    waiting = not message_id and bool(board["last_update"]) and not await entries(bot.db, guild, board, lang)
                if message_id and not await edit():
                    message_id = None
                if not message_id and not waiting:
                    new = {k: v for k, v in (await content()).items() if v is not None}
                    message_id = (await channel.send(**new, allowed_mentions=discord.AllowedMentions.none())).id
        except discord.HTTPException as exc:
            error = f"Discord elutasította: {exc.text or exc}"
    await bot.db.update_autoboard(guild.id, board["id"], message_id=message_id, start=start, last_update=int(time.time()), last_error=error)
    return error


async def remove_message(guild: discord.Guild, board: dict[str, Any]) -> None:
    channel = guild.get_channel(int(board["channel_id"]))
    if board.get("message_id") and isinstance(channel, discord.TextChannel):
        try:
            await channel.get_partial_message(int(board["message_id"])).delete()
        except discord.HTTPException:
            logger.debug("Régi autoboard üzenet nem törölhető (guild=%d)", guild.id)
