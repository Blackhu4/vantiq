"""
Discord UI Components for the high-grade Ticket System.
Includes persistent launch views, control buttons, modals, and HTML/text transcript generator.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from datetime import datetime, timezone
from html import escape as html_escape
import discord
from discord.ui import Modal, TextInput

from bot.core.utils import error_embed, info_embed, success_embed, warning_embed
from config import Config
from bot.core.i18n import t
from bot.services import extras, ticket_flow
from bot.services.ticket_panels import DEFAULT_CATEGORIES, decode_categories, local_category

logger = logging.getLogger("bot.tickets")
_ticket_creation_locks: dict[tuple[int, int], asyncio.Lock] = {}


class TicketRenameModal(Modal, title="Rename Ticket"):
    """Modal dialog to rename an existing ticket channel."""

    def __init__(self, lang: str = "en") -> None:
        super().__init__(title="Ticket átnevezése" if lang == "hu" else "Rename Ticket")
        # Labels are passed to the constructor: assigning .label afterwards is deprecated in discord.py 2.7
        self.new_name = TextInput(
            label="Új csatornanév" if lang == "hu" else "New channel name",
            placeholder="pl. ticket-partnerseg" if lang == "hu" else "e.g. ticket-partnership",
            min_length=2,
            max_length=50,
            required=True,
        )
        self.add_item(self.new_name)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        lang = await ticket_language(interaction)
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message(ticket_text(lang, "Invalid channel.", "Érvénytelen csatorna."), ephemeral=True)
            return
        cleaned_name = ''.join(c if c.isalnum() or c in '-_' else '-' for c in self.new_name.value.lower())[:50]
        await interaction.channel.edit(name=cleaned_name)
        await interaction.response.send_message(embed=success_embed(
            ticket_text(lang, "Renamed", "Átnevezve"), ticket_text(lang,
                f"Ticket channel renamed to `{cleaned_name}`", f"A ticket csatorna új neve: `{cleaned_name}`")))


class TicketCloseReasonModal(Modal, title="Close Ticket"):
    """Modal dialog to optionally supply a reason when closing a ticket."""

    def __init__(self, lang: str = "en") -> None:
        super().__init__(title="Ticket lezárása" if lang == "hu" else "Close Ticket")
        self.reason = TextInput(
            label="Lezárás indoka" if lang == "hu" else "Closing reason",
            placeholder="Megoldva / Elintézve..." if lang == "hu" else "Resolved / Completed...",
            style=discord.TextStyle.paragraph,
            max_length=500,
            required=False,
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        lang = await ticket_language(interaction)
        reason = (self.reason.value or "").strip() or ticket_text(lang, "Resolved.", "Megoldva.")
        await close_ticket_channel(interaction, reason, lang)


class TicketCloseConfirmView(discord.ui.View):
    """Ephemeral confirmation shown by the Close button.

    Closing works without the modal too, so a client/server that cannot open modals
    (or a lost modal state after a bot restart) can never leave a ticket unclosable.
    """

    def __init__(self, lang: str = "en") -> None:
        super().__init__(timeout=120)
        self.lang = lang
        self.close_now.label = "Bezárás most" if lang == "hu" else "Close now"
        self.close_reason.label = "Bezárás indokkal" if lang == "hu" else "Close with reason"
        self.cancel.label = "Mégse" if lang == "hu" else "Cancel"

    @discord.ui.button(label="Close now", style=discord.ButtonStyle.danger, emoji="🔒")
    async def close_now(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await close_ticket_channel(interaction, ticket_text(self.lang, "Resolved.", "Megoldva."), self.lang)

    @discord.ui.button(label="Close with reason", style=discord.ButtonStyle.secondary, emoji="📝")
    async def close_reason(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.send_modal(TicketCloseReasonModal(self.lang))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            content=ticket_text(self.lang, "Closing cancelled.", "Lezárás megszakítva."), view=None)


async def can_close_ticket(interaction: discord.Interaction, ticket: dict | None) -> bool:
    return bool(ticket) and (ticket["user_id"] == interaction.user.id or await ticket_staff_check(interaction))


async def close_ticket_channel(interaction: discord.Interaction, reason: str, lang: str) -> None:
    """Close the ticket of ``interaction.channel``: log + transcript, DB update, delete channel.

    Every step after acknowledging the interaction is best-effort, and the database is
    updated before the channel is deleted, so a failure in one step can't leave the
    ticket half-closed. If the channel can't be deleted it is locked and renamed instead.
    """
    bot = interaction.client
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message(ticket_text(lang, "Invalid channel.", "Érvénytelen csatorna."), ephemeral=True)
        return

    ticket_data = await bot.db.get_ticket_by_channel(channel.id)
    if not await can_close_ticket(interaction, ticket_data):
        await interaction.response.send_message(
            ticket_text(lang, "You cannot close this ticket.", "Nem zárhatod le ezt a jegyet."), ephemeral=True)
        return

    await interaction.response.send_message(embed=warning_embed(
        ticket_text(lang, "Closing ticket...", "Jegy lezárása..."),
        ticket_text(lang,
            f"The ticket will be closed and deleted in 5 seconds.\n**Reason:** {reason}",
            f"A jegy 5 másodpercen belül lezárul és törlődik.\n**Indok:** {reason}")))

    await finalize_ticket(bot, interaction.guild, channel, ticket_data, reason, lang, interaction.user, delay=5)


async def finalize_ticket(bot, guild: discord.Guild | None, channel: discord.TextChannel, ticket_data: dict | None,
                          reason: str, lang: str, closer: discord.abc.User | None, *, delay: float = 0) -> None:
    """The actual closing, shared by the button, /ticket close and automatic closing."""
    log = logger
    await bot.db.close_ticket(channel.id, reason=reason)
    transcript: bytes | None = None
    by = closer.mention if closer else "Vantiq"
    if guild:
        try:
            transcript = (await generate_transcript_file(channel, lang)).getvalue()
        except Exception:
            log.warning("Ticket napló készítése sikertelen (#%s)", channel.name, exc_info=True)
        try:
            settings = await bot.db.get_guild_settings(guild.id)
            log_chan_id = settings.get("ticket_log_channel_id") or settings.get("log_channel_id")
            log_chan = guild.get_channel(log_chan_id) if log_chan_id else None
            if isinstance(log_chan, discord.TextChannel):
                log_embed = info_embed(
                    ticket_text(lang, "Ticket closed", "Ticket lezárva"),
                    ticket_text(lang,
                        f"**Channel:** `#{channel.name}`\n**Closed by:** {by}\n**Reason:** {reason}",
                        f"**Csatorna:** `#{channel.name}`\n**Lezárta:** {by}\n**Indok:** {reason}")
                    + f"\n**Ticket ID:** #{ticket_data['ticket_id'] if ticket_data else 'N/A'}",
                )
                extra = {"file": discord.File(fp=io.BytesIO(transcript), filename=f"transcript-{channel.name}.html")} if transcript else {}
                await log_chan.send(embed=log_embed, **extra)
        except Exception:
            log.warning("Ticket napló/transcript küldése sikertelen (#%s)", channel.name, exc_info=True)
        if ticket_data and ticket_data.get("id"):
            try:
                await ticket_flow.notify_owner(bot, guild, ticket_data, reason, lang, transcript)
            except Exception:
                log.warning("Ticket lezáró DM hiba (#%s)", channel.name, exc_info=True)

    if delay:
        await asyncio.sleep(delay)
    try:
        await channel.delete(reason=f"Ticket closed: {closer or 'automatic'}")
        return
    except Exception:
        log.warning("Ticket csatorna törlése sikertelen (#%s), lezárás jogosultsággal", channel.name, exc_info=True)

    # Fallback: lock the channel for the ticket owner and mark it closed
    try:
        owner = guild.get_member(ticket_data["user_id"]) if guild and ticket_data else None
        if owner is not None:
            await channel.set_permissions(owner, view_channel=True, send_messages=False, reason="Ticket closed")
        await channel.edit(name=f"closed-{channel.name}"[:100])
        await channel.send(embed=info_embed(
            ticket_text(lang, "Ticket closed", "Ticket lezárva"),
            ticket_text(lang, "The channel couldn't be deleted automatically (missing Manage Channels permission?). "
                              "It has been locked; staff can delete it manually.",
                        "A csatornát nem sikerült automatikusan törölni (hiányzó Csatornák kezelése jog?). "
                        "Lezártam, a staff kézzel törölheti.")))
    except Exception:
        log.warning("Ticket csatorna lezárása sikertelen (#%s)", channel.name, exc_info=True)


async def generate_transcript_file(channel: discord.TextChannel, lang: str = "en") -> io.BytesIO:
    """Read history and render a clean, styled HTML transcript document."""
    messages = [msg async for msg in channel.history(limit=500, oldest_first=True)]

    html_parts = [
        "<!DOCTYPE html>",
        f"<html lang='{lang if lang in ('en','hu') else 'en'}'>",
        "<head>",
        "<meta charset='utf-8'>",
        f"<title>Transcript - #{html_escape(channel.name)}</title>",
        "<style>",
        "body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: #1e1f22; color: #dbdee1; padding: 20px; }",
        ".header { border-bottom: 2px solid #35363c; padding-bottom: 15px; margin-bottom: 20px; }",
        ".msg { display: flex; margin-bottom: 14px; }",
        ".avatar { width: 40px; height: 40px; border-radius: 50%; margin-right: 15px; }",
        ".content { flex: 1; }",
        ".author { font-weight: bold; color: #f2f3f5; font-size: 14px; margin-right: 8px; }",
        ".time { font-size: 11px; color: #949ba4; }",
        ".text { margin-top: 4px; font-size: 14px; line-height: 1.4; color: #dbdee1; word-break: break-word; }",
        ".attachment { margin-top: 6px; font-size: 12px; color: #5865f2; }",
        "</style>",
        "</head>",
        "<body>",
        f"<div class='header'><h2>{ticket_text(lang,'Ticket Transcript','Ticket napló')}: #{html_escape(channel.name)}</h2><p>{ticket_text(lang,'Generated','Létrehozva')}: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}</p></div>",
    ]

    for msg in messages:
        avatar_url = msg.author.display_avatar.url if msg.author.display_avatar else f"{Config.DISCORD_CDN_BASE}/embed/avatars/0.png"
        created = msg.created_at.strftime("%Y-%m-%d %H:%M:%S")
        content_html = html_escape(msg.content).replace("\n", "<br>")

        attachments_html = ""
        for att in msg.attachments:
            href = html_escape(att.url, quote=True) if att.url.startswith("https://") else "#"
            attachments_html += f"<div class='attachment'>📎 {ticket_text(lang, 'Attachment', 'Csatolmány')}: <a href='{href}' target='_blank' rel='noopener noreferrer' style='color:#5865f2;'>{html_escape(att.filename)}</a></div>"

        html_parts.append(
            f"<div class='msg'>"
            f"<img class='avatar' src='{avatar_url}' alt='Avatar'>"
            f"<div class='content'>"
            f"<div><span class='author'>{html_escape(msg.author.display_name)}</span><span class='time'>{created}</span></div>"
            f"<div class='text'>{content_html}</div>"
            f"{attachments_html}"
            f"</div></div>"
        )

    html_parts.append("</body></html>")
    full_html = "\n".join(html_parts)

    file_bytes = io.BytesIO(full_html.encode("utf-8"))
    file_bytes.seek(0)
    return file_bytes


async def ticket_language(interaction: discord.Interaction) -> str:
    return await interaction.client.db.get_language(interaction.guild.id if interaction.guild else None)


def ticket_text(lang: str, en: str, hu: str) -> str:
    return hu if lang == "hu" else en


async def ticket_staff_check(interaction: discord.Interaction) -> bool:
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    if interaction.user.guild_permissions.manage_channels or interaction.user.guild_permissions.administrator:
        return True
    settings = await interaction.client.db.get_guild_settings(interaction.guild.id)
    role_id = settings.get("ticket_staff_role_id") or settings.get("staff_role_id")
    ticket = await interaction.client.db.get_ticket_by_channel(interaction.channel_id)
    # Ticket owner can close their own ticket, not change other users' access.
    return bool(role_id and any(role.id == role_id for role in interaction.user.roles))


class TicketControlView(discord.ui.View):
    """
    Persistent Control Bar posted inside active ticket channels.
    Provides Close, Claim, Unclaim, Add User, Remove User, Rename, Transcript.
    """

    def __init__(self, lang: str = "en") -> None:
        super().__init__(timeout=None)
        if lang == "hu":
            for item in self.children:
                if isinstance(item, discord.ui.Button):
                    item.label = {"ticket:close": "Bezárás", "ticket:claim": "Átvétel",
                                  "ticket:unclaim": "Visszaadás", "ticket:rename": "Átnevezés",
                                  "ticket:transcript": "Jegy mentése"}.get(item.custom_id, item.label)

    @discord.ui.button(
        label="Close",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="ticket:close",
    )
    async def close_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        lang = await ticket_language(interaction)
        ticket = await interaction.client.db.get_ticket_by_channel(interaction.channel_id)
        if not await can_close_ticket(interaction, ticket):
            await interaction.response.send_message(ticket_text(lang, "You cannot close this ticket.", "Nem zárhatod le ezt a jegyet."), ephemeral=True)
            return
        await interaction.response.send_message(
            ticket_text(lang, "Are you sure you want to close this ticket?", "Biztosan lezárod ezt a jegyet?"),
            view=TicketCloseConfirmView(lang), ephemeral=True)

    @discord.ui.button(
        label="Claim",
        style=discord.ButtonStyle.success,
        emoji="🙋",
        custom_id="ticket:claim",
    )
    async def claim_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Invalid channel.", ephemeral=True)
            return
        if not await ticket_staff_check(interaction):
            await interaction.response.send_message(ticket_text(await ticket_language(interaction), "Staff only.", "Csak munkatársaknak."), ephemeral=True)
            return
        ticket = await bot.db.get_ticket_by_channel(channel.id)
        if not ticket:
            await interaction.response.send_message(ticket_text(await ticket_language(interaction),
                "This channel is not an active ticket.", "Ez a csatorna nem aktív ticket."), ephemeral=True)
            return
        if ticket.get("claimed_by"):
            claimer_id = ticket["claimed_by"]
            await interaction.response.send_message(
                ticket_text(await ticket_language(interaction), f"❌ Ticket already claimed by <@{claimer_id}>.",
                            f"❌ Ezt a jegyet már átvette: <@{claimer_id}>!"),
                ephemeral=True,
            )
            return

        await bot.db.claim_ticket(channel.id, interaction.user.id)
        await interaction.response.send_message(
            embed=success_embed(
                ticket_text(await ticket_language(interaction), "Ticket claimed", "Jegy átvéve"),
                ticket_text(await ticket_language(interaction), f"{interaction.user.mention} is handling this ticket.",
                            f"{interaction.user.mention} átvette ennek a jegynek a kezelését!"),
            )
        )

    @discord.ui.button(
        label="Unclaim",
        style=discord.ButtonStyle.secondary,
        emoji="↩️",
        custom_id="ticket:unclaim",
    )
    async def unclaim_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Invalid channel.", ephemeral=True)
            return
        if not await ticket_staff_check(interaction):
            await interaction.response.send_message(ticket_text(await ticket_language(interaction), "Staff only.", "Csak munkatársaknak."), ephemeral=True)
            return
        ticket = await bot.db.get_ticket_by_channel(channel.id)
        if not ticket or not ticket.get("claimed_by"):
            await interaction.response.send_message(
                ticket_text(await ticket_language(interaction), "❌ This ticket has not been claimed.",
                            "❌ Ezt a jegyet még nem vette át senki!"), ephemeral=True
            )
            return

        if ticket["claimed_by"] != interaction.user.id and not interaction.permissions.administrator:
            await interaction.response.send_message(
                ticket_text(await ticket_language(interaction), "❌ Only the claimant or an administrator can unclaim this ticket.",
                            "❌ Csak az ügyintéző vagy egy adminisztrátor adhatja vissza a jegyet."),
                ephemeral=True,
            )
            return

        await bot.db.claim_ticket(channel.id, None)
        await interaction.response.send_message(
            embed=info_embed(
                ticket_text(await ticket_language(interaction), "Ticket unclaimed", "Jegy visszaadva"),
                ticket_text(await ticket_language(interaction), f"{interaction.user.mention} returned the ticket to the queue.",
                            f"{interaction.user.mention} visszaadta a jegyet a várakozólistára."),
            )
        )

    @discord.ui.button(
        label="Rename",
        style=discord.ButtonStyle.secondary,
        emoji="✏️",
        custom_id="ticket:rename",
    )
    async def rename_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await ticket_staff_check(interaction):
            await interaction.response.send_message(ticket_text(await ticket_language(interaction), "Staff only.", "Csak munkatársaknak."), ephemeral=True)
            return
        await interaction.response.send_modal(TicketRenameModal(await ticket_language(interaction)))

    @discord.ui.button(
        label="Transcript",
        style=discord.ButtonStyle.secondary,
        emoji="📜",
        custom_id="ticket:transcript",
    )
    async def transcript_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(ticket_text(await ticket_language(interaction), "Invalid channel.", "Érvénytelen csatorna."), ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        transcript_io = await generate_transcript_file(channel, await ticket_language(interaction))
        file = discord.File(fp=transcript_io, filename=f"transcript-{channel.name}.html")
        await interaction.followup.send(
            embed=success_embed(ticket_text(await ticket_language(interaction), "Transcript ready", "Jegynapló elkészült"),
                                 ticket_text(await ticket_language(interaction), "Here is the ticket's HTML transcript:", "Itt találod a jegy HTML naplóját:")),
            file=file,
            ephemeral=True,
        )


class TicketLaunchSelect(discord.ui.Select):
    """Persistent dropdown: selected value must also exist in the stored panel."""

    def __init__(self, categories: list[dict] | None = None, lang: str = "en") -> None:
        categories = categories or DEFAULT_CATEGORIES
        options = []
        for c in categories[:25]:
            opts = {"label": local_category(c, "label", lang)[:80], "value": c["id"],
                    "description": local_category(c, "description", lang)[:100] or None}
            if c.get("emoji"):
                opts["emoji"] = c["emoji"]
            options.append(discord.SelectOption(**opts))
        super().__init__(placeholder="Válassz ticket kategóriát" if lang == "hu" else "Select a ticket category",
                         min_values=1, max_values=1, options=options, custom_id="ticket:select_category")

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        lang = await ticket_language(interaction)
        if not guild or not interaction.message:
            await interaction.response.send_message(ticket_text(lang, "Invalid panel.", "Érvénytelen panel."), ephemeral=True)
            return
        values = getattr(self, "values", None)
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
            await interaction.response.send_message(ticket_text(lang, "Invalid ticket category.", "Érvénytelen ticket kategória."), ephemeral=True)
            return
        try:
            panel = await interaction.client.db.ticket_panel_by_message(guild.id, interaction.message.id)
        except Exception:
            logger.exception("Ticket panel lookup failed (guild=%s, message=%s)", guild.id, interaction.message.id)
            await interaction.response.send_message(ticket_text(lang, "This panel is temporarily unavailable.", "A panel átmenetileg nem érhető el."), ephemeral=True)
            return
        # Before this update, the original static /ticket panel posted category
        # values Support/Report/Partnership/Other without storing a panel record.
        # Only those exact legacy messages get the compatibility fallback.
        legacy = {"Support": "support", "Report": "report", "Partnership": "partnership", "Other": "other"}
        if not panel and values[0] not in legacy:
            await interaction.response.send_message(ticket_text(lang, "This panel is no longer active.",
                                        "Ez a panel már nem aktív."), ephemeral=True)
            return
        categories = decode_categories(panel) if panel else DEFAULT_CATEGORIES
        selected_value = legacy.get(values[0], values[0])
        selected = next((c for c in categories if c["id"] == selected_value), None)
        if not selected:
            await interaction.response.send_message(ticket_text(lang, "This category is unavailable.", "Ez a kategória nem elérhető."), ephemeral=True)
            return
        await handle_ticket_creation(interaction, selected, lang)


class TicketLaunchView(discord.ui.View):
    """Persistent view: one static custom_id works for all saved panels after restart."""

    def __init__(self, categories: list[dict] | None = None, lang: str = "en") -> None:
        super().__init__(timeout=None)
        self.add_item(TicketLaunchSelect(categories, lang))


async def handle_ticket_creation(interaction: discord.Interaction, category_data: dict, lang: str) -> None:
    """Check who may open a ticket, ask the category's questions if it has any, then create it."""
    if interaction.guild and isinstance(interaction.user, discord.Member):
        reason = await ticket_flow.refusal(interaction.client, interaction.user, lang)
        if reason:
            await interaction.response.send_message(reason, ephemeral=True)
            return
    questions = category_data.get("questions") if isinstance(category_data, dict) else None
    if isinstance(questions, list) and questions:
        await interaction.response.send_modal(ticket_flow.TicketFormModal(category_data, lang))
        return
    await create_ticket(interaction, category_data, lang)


async def create_ticket(interaction: discord.Interaction, category_data: dict, lang: str,
                        answers: list[dict] | None = None) -> None:
    """Serialize each member's ticket creation so concurrent clicks cannot create duplicates."""
    guild = interaction.guild
    user = interaction.user
    if not guild or not isinstance(user, discord.Member):
        await _handle_ticket_creation_locked(interaction, category_data, lang, answers)
        return
    key = (guild.id, user.id)
    lock = _ticket_creation_locks.setdefault(key, asyncio.Lock())
    if lock.locked():
        await interaction.response.send_message(
            ticket_text(lang, "Your ticket request is already being processed.", "A ticket kérésed már feldolgozás alatt van."),
            ephemeral=True,
        )
        return
    try:
        async with lock:
            await _handle_ticket_creation_locked(interaction, category_data, lang, answers)
    finally:
        if not lock.locked() and _ticket_creation_locks.get(key) is lock:
            del _ticket_creation_locks[key]


async def _handle_ticket_creation_locked(interaction: discord.Interaction, category_data: dict, lang: str,
                                         answers: list[dict] | None = None) -> None:
    """Create a private ticket for the selected and validated category (caller holds per-user lock)."""
    bot = interaction.client
    guild = interaction.guild
    user = interaction.user
    if not guild or not isinstance(user, discord.Member):
        await interaction.response.send_message(ticket_text(lang, "Invalid server.", "Érvénytelen szerver."), ephemeral=True)
        return
    bot_member = guild.me
    if bot_member is None and getattr(bot, "user", None) is not None:
        bot_member = guild.get_member(bot.user.id)
    if bot_member is None:
        await interaction.response.send_message(ticket_text(lang,
            "The bot's server membership is unavailable. Please try again.",
            "A bot szervertagsága nem érhető el. Próbáld újra."), ephemeral=True)
        return
    if not isinstance(category_data, dict) or not isinstance(category_data.get("id"), str):
        await interaction.response.send_message(ticket_text(lang, "Invalid ticket category.", "Érvénytelen ticket kategória."), ephemeral=True)
        return
    settings = await bot.db.get_guild_settings(guild.id)
    channel_category_id = category_data.get("category_id") or settings.get("ticket_category_id")
    staff_role_id = category_data.get("staff_role_id") or settings.get("ticket_staff_role_id")
    active = await bot.db.get_user_open_tickets(guild.id, user.id)
    cfg = await extras.load(bot.db, guild.id)
    if active and len(active) >= await ticket_flow.open_limit(bot, guild.id, cfg):
        links = " ".join(f"<#{t['channel_id']}>" for t in active[:5] if isinstance(t, dict) and t.get("channel_id"))
        await interaction.response.send_message(embed=error_embed(
            ticket_text(lang, "Ticket limit", "Jegylimit"),
            ticket_text(lang, "You already have an open ticket in this server.", "Már van nyitott jegyed ezen a szerveren.")
            + (f"\n{links}" if links else "")), ephemeral=True)
        return
    channel_category = guild.get_channel(channel_category_id) if channel_category_id else None
    if not isinstance(channel_category, discord.CategoryChannel):
        channel_category = None
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True,
                                          attach_files=True, embed_links=True, read_message_history=True),
        bot_member: discord.PermissionOverwrite(view_channel=True, read_messages=True, send_messages=True,
                                                  manage_channels=True, read_message_history=True),
    }
    staff = guild.get_role(staff_role_id) if staff_role_id else None
    if staff:
        overwrites[staff] = discord.PermissionOverwrite(view_channel=True, read_messages=True,
                                                       send_messages=True, attach_files=True, read_message_history=True)
    name = ''.join(c for c in user.name.lower() if c.isalnum() or c in "-_" )[:15] or str(user.id)[-8:]
    try:
        channel = await guild.create_text_channel(name=f"ticket-{name}", category=channel_category,
                                                  overwrites=overwrites, reason="Support ticket created")
    except discord.HTTPException:
        await interaction.response.send_message(embed=error_embed(
            ticket_text(lang, "Error", "Hiba"),
            ticket_text(lang, "Couldn't create the ticket channel. Check Manage Channels permission.",
                        "Nem sikerült létrehozni a ticket csatornát. Ellenőrizd a Csatornák kezelése jogot.")), ephemeral=True)
        return
    try:
        ticket_type = category_data["id"]
        ticket_id = await bot.db.create_ticket(guild.id, channel.id, user.id, ticket_type)
        category_name = local_category(category_data, "label", lang)
        desc = (f"Welcome {user.mention}! Our staff will assist you soon.\n"
                "Describe your request below and use the buttons to manage this ticket." if lang == "en"
                else f"Üdvözlünk {user.mention}! Munkatársaink hamarosan segítenek.\n"
                     "Írd le a problémádat, és használd a gombokat a jegy kezeléséhez.")
        custom = (cfg.get("ticket_welcome") or "").strip()
        if custom:
            desc = (custom.replace("{user}", user.mention).replace("{server}", guild.name)
                    .replace("{category}", category_name).replace("{id}", str(ticket_id)))[:3500]
        if not extras.support_open(cfg):
            desc += "\n\n" + ticket_flow.hours_text(cfg, lang)
        welcome = info_embed(f"Ticket #{ticket_id} - {category_name}", desc)
        for item in (answers or [])[:5]:
            welcome.add_field(name=str(item["q"])[:256] or "-", value=(item["a"] or "-")[:1024], inline=False)
        if answers:
            await bot.db.execute("UPDATE tickets SET answers = ? WHERE channel_id = ?",
                                 (json.dumps(answers, ensure_ascii=False), channel.id))
        welcome.set_footer(text=f"Ticket ID: #{ticket_id} • {category_name}")
        await channel.send(content=user.mention + (f" <@&{staff_role_id}>" if staff else ""),
                           embed=welcome, view=TicketControlView(lang),
                           allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=True))
    except Exception:
        # Avoid untracked private support channels on seed failure.
        try:
            await bot.db.close_ticket(channel.id, "Ticket setup failed")
            await channel.delete(reason="Ticket setup failed")
        except discord.HTTPException:
            pass
        await interaction.response.send_message(ticket_text(lang,
            "Ticket setup failed. Please contact the moderators.",
            "Nem sikerült megnyitni a jegyet. Keresd a moderátorokat."), ephemeral=True)
        return
    await interaction.response.send_message(embed=success_embed(
        ticket_text(lang, "Ticket created", "Jegy létrehozva"),
        ticket_text(lang, f"Your support ticket is open: {channel.mention}",
                    f"A támogatási jegyed elkészült: {channel.mention}")), ephemeral=True)
