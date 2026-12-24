"""The /leaderboard pictures: who is on the board, and what is written next to them. Days are UTC, like the statistics."""
from __future__ import annotations

import asyncio
import io
from datetime import date, datetime, timedelta, timezone
from typing import Any

import discord

from bot.services import leveling
from bot.services import board_image

PERIODS = {"all": 0, "day": 1, "week": 7, "month": 30}
PERIOD_KINDS = ("xp", "messages", "voice", "wins")   # stored per day; coins only have a total

TEXT: dict[str, tuple[str, str, str, str]] = {   # en, hu, de, ja
    "xp": ("Level leaderboard", "Szint ranglista", "Level-Rangliste", "レベルランキング"),
    "coins": ("Richest members", "Leggazdagabb tagok", "Reichste Mitglieder", "コインランキング"),
    "messages": ("Most messages", "Legtöbb üzenet", "Meiste Nachrichten", "メッセージランキング"),
    "voice": ("Most time in voice", "Legtöbb idő hangcsatornában", "Meiste Zeit in Sprachkanälen", "ボイス時間ランキング"),
    "wins": ("Most games won", "Legtöbb nyert játék", "Meiste gewonnene Spiele", "ゲーム勝利数ランキング"),
    "day": ("today", "ma", "heute", "今日"), "week": ("last 7 days", "elmúlt 7 nap", "letzte 7 Tage", "過去 7 日間"),
    "month": ("last 30 days", "elmúlt 30 nap", "letzte 30 Tage", "過去 30 日間"),
    "row_gain": ("**{score}** XP",) * 4,
    "row_xp": ("Level **{level}** · {score} XP", "**{level}.** szint · {score} XP", "Level **{level}** · {score} XP", "レベル **{level}** · {score} XP"),
    "row_coins": ("**{score}** coins", "**{score}** érme", "**{score}** Münzen", "**{score}** コイン"),
    "row_messages": ("**{score}** messages", "**{score}** üzenet", "**{score}** Nachrichten", "**{score}** 件"),
    "row_voice": ("**{score}** h", "**{score}** óra", "**{score}** Std.", "**{score}** 時間"),
    "row_wins": ("**{score}** wins", "**{score}** győzelem", "**{score}** Siege", "**{score}** 勝"),
    "empty": ("No data yet.", "Még nincs adat.", "Noch keine Daten.", "まだデータがありません。"),
}


def say(lang: str, key: str, **values: Any) -> str:
    return TEXT[key][{"hu": 1, "de": 2, "ja": 3}.get(lang, 0)].format(**values)


def number(value: float, lang: str) -> str:
    text = f"{value:,.1f}" if isinstance(value, float) else f"{value:,}"
    return text.translate(str.maketrans({",": "\u00a0", ".": ","})) if lang == "hu" else text.translate(str.maketrans(",.", ".,")) if lang == "de" else text


def today() -> date:
    return datetime.now(timezone.utc).date()


def dates(board: dict[str, Any]) -> tuple[date, date] | None:
    """The days a board is about, or None for all time."""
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


def heading(board: dict[str, Any], lang: str) -> tuple[str, str]:
    """(title, the days it covers)"""
    return say(lang, board["kind"]), say(lang, board["period"]) if dates(board) else ""


async def image(db: Any, guild: discord.Guild, board: dict[str, Any], lang: str) -> bytes:
    title, when = heading(board, lang)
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
