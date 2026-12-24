"""Ticket extras: opening form, support hours, priority, rating and automatic closing.

Kept apart from ticket_views.py so the persistent panel code stays small. Everything here is best effort:
a missing setting or a closed DM must never stop somebody from opening or closing a ticket.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import discord
from discord.ui import Button, DynamicItem, Modal, TextInput

from bot.services import extras

logger = logging.getLogger("bot.tickets")

PRIORITIES = {"low": ("🟢", "Low", "Alacsony"), "normal": ("🔵", "Normal", "Normál"),
              "high": ("🟠", "High", "Magas"), "urgent": ("🔴", "Urgent", "Sürgős")}
RATE_TEMPLATE = r"vantiq:trate:(?P<row>[0-9]{1,12}):(?P<stars>[1-5])"


def _t(lang: str, en: str, hu: str) -> str:
    return hu if lang == "hu" else en


def clean_ids(raw: Any) -> set[int]:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        return {int(x) for x in data or []}
    except (TypeError, ValueError):
        return set()


async def refusal(bot: Any, member: discord.Member, lang: str) -> str | None:
    """Reason (in the server's language) why this member may not open a ticket now, else None."""
    cfg = await extras.load(bot.db, member.guild.id)
    blocked_roles = clean_ids(cfg["ticket_blocked_roles"])
    if member.id in clean_ids(cfg["ticket_blocked_users"]) or \
            any(getattr(r, "id", None) in blocked_roles for r in getattr(member, "roles", []) or []):
        return _t(lang, "🚫 You can't open tickets on this server.", "🚫 Ezen a szerveren nem nyithatsz jegyet.")
    if cfg["ticket_hours_mode"] == "block" and not extras.support_open(cfg):
        return hours_text(cfg, lang)
    return None


def hours_text(cfg: dict[str, Any], lang: str) -> str:
    if (cfg.get("ticket_hours_message") or "").strip():
        return cfg["ticket_hours_message"].strip()[:1000]
    span = f"{int(cfg['ticket_hours_start']):02d}:00-{int(cfg['ticket_hours_end']):02d}:00 ({cfg['ticket_timezone']})"
    return _t(lang, f"🌙 Our support team is offline right now. Support hours: **{span}**.",
              f"🌙 Az ügyfélszolgálat most nem elérhető. Nyitvatartás: **{span}**.")


async def open_limit(bot: Any, guild_id: int, cfg: dict[str, Any]) -> int:
    """Open tickets per member."""
    from config import Config
    try:
        return max(1, min(Config.MAX_OPEN_TICKETS, int(cfg["ticket_max_open"])))
    except (TypeError, ValueError):
        return 1


class TicketFormModal(Modal):
    """The category's own questions, asked before the channel is created."""

    def __init__(self, category: dict[str, Any], lang: str) -> None:
        super().__init__(title=(category.get("label") or "Ticket")[:45], timeout=900)
        self.category, self.lang = category, lang
        self.inputs: list[tuple[str, TextInput]] = []
        for question in category["questions"][:5]:
            field = TextInput(label=question[:45], style=discord.TextStyle.paragraph, max_length=900, required=True)
            self.add_item(field)
            self.inputs.append((question, field))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        from bot.views.ticket_views import create_ticket
        answers = [{"q": q, "a": (f.value or "").strip()} for q, f in self.inputs]
        await create_ticket(interaction, self.category, self.lang, answers)


class RatingButton(DynamicItem[Button], template=RATE_TEMPLATE):
    """1-5 stars in the closing DM. Works after a restart; the first answer counts."""

    def __init__(self, row_id: int, stars: int) -> None:
        super().__init__(Button(label=str(stars), emoji="⭐", style=discord.ButtonStyle.secondary,
                                custom_id=f"vantiq:trate:{row_id}:{stars}"))
        self.row_id, self.stars = row_id, stars

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: Button, match: re.Match[str], /
                             ) -> "RatingButton":
        return cls(int(match["row"]), int(match["stars"]))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        bot = interaction.client
        row = await bot.db.fetch_one("SELECT * FROM tickets WHERE id = ?", (self.row_id,))  # type: ignore[attr-defined]
        if not row or row["user_id"] != interaction.user.id:
            await interaction.response.send_message("❌", ephemeral=True)
            return
        lang = await bot.db.get_language(row["guild_id"])  # type: ignore[attr-defined]
        if row.get("rating"):
            await interaction.response.send_message(_t(lang, "You already rated this ticket.",
                                                       "Ezt a jegyet már értékelted."), ephemeral=True)
            return
        await bot.db.execute("UPDATE tickets SET rating = ? WHERE id = ? AND rating IS NULL",  # type: ignore[attr-defined]
                             (self.stars, self.row_id))
        await interaction.response.edit_message(
            content=_t(lang, f"Thank you for your feedback! {'⭐' * self.stars}",
                       f"Köszönjük a visszajelzést! {'⭐' * self.stars}"), view=None)
        cfg = await extras.load(bot.db, row["guild_id"])  # type: ignore[attr-defined]
        guild = bot.get_guild(row["guild_id"])
        channel = guild.get_channel(int(cfg["ticket_feedback_channel_id"])) if guild and cfg["ticket_feedback_channel_id"] else None
        if isinstance(channel, discord.TextChannel):
            staff = f" · <@{row['claimed_by']}>" if row.get("claimed_by") else ""
            embed = discord.Embed(title=f"{'⭐' * self.stars}{'☆' * (5 - self.stars)}", color=0xF1C40F,
                                  description=f"Ticket #{row['ticket_id']} · <@{row['user_id']}>{staff}")
            try:
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                logger.info("Ticket értékelés nem küldhető (guild=%s)", row["guild_id"])


def rating_view(row_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for stars in range(1, 6):
        view.add_item(RatingButton(row_id, stars))
    return view


async def notify_owner(bot: Any, guild: discord.Guild, ticket: dict[str, Any], reason: str, lang: str,
                       transcript: bytes | None) -> None:
    """Closing DM: reason, optional transcript and the star rating."""
    import io
    cfg = await extras.load(bot.db, guild.id)
    if not cfg["ticket_rating_enabled"] and not cfg["ticket_dm_transcript"]:
        return
    user = guild.get_member(ticket["user_id"]) or bot.get_user(ticket["user_id"])
    if user is None or getattr(user, "bot", False):
        return
    text = _t(lang, f"Your ticket #{ticket['ticket_id']} on **{guild.name}** was closed.\nReason: {reason}",
              f"A(z) #{ticket['ticket_id']} jegyedet lezárták itt: **{guild.name}**.\nIndok: {reason}")
    kwargs: dict[str, Any] = {}
    if cfg["ticket_rating_enabled"]:
        text += "\n\n" + _t(lang, "How was the support?", "Milyen volt a segítség?")
        kwargs["view"] = rating_view(ticket["id"])
    if cfg["ticket_dm_transcript"] and transcript:
        kwargs["file"] = discord.File(io.BytesIO(transcript), filename=f"transcript-{ticket['ticket_id']}.html")
    try:
        await user.send(text[:2000], **kwargs)
    except Exception:  # noqa: BLE001 - closed DMs are normal
        logger.info("Ticket lezáró DM nem küldhető (ticket=%s)", ticket.get("id"))
