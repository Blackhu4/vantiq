"""
Ticket Management Cog for creating panels and handling ticket channels.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import create_embed, success_embed
from bot.views.ticket_views import ticket_text
from bot.services import extras, ticket_flow
from bot.services.ticket_panels import default_panel, validate_panel, publish_panel


logger = logging.getLogger("bot.tickets")


class TicketsCog(commands.Cog, name="Tickets"):
    """Támogatási jegy (Ticket) kezelő rendszer."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        try:
            self.bot.add_dynamic_items(ticket_flow.RatingButton)
        except Exception:
            logger.exception("Ticket értékelő gombok regisztrálása sikertelen.")

    async def cog_unload(self) -> None:
        pass

    ticket_group = app_commands.Group(name="ticket", description="Ticket management commands")

    @ticket_group.command(name="panel", description="Publish a configurable ticket panel in this channel.")
    @app_commands.describe(title="Panel title (same in every language)",
                           description="Panel description (optional)", role="Who answers the tickets", category="Category for the new channels")
    async def ticket_panel(self, interaction: discord.Interaction,
                           title: str | None = None, description: str | None = None,
                           role: discord.Role | None = None, category: discord.CategoryChannel | None = None) -> None:
        guild, channel = interaction.guild, interaction.channel
        lang = await self.bot.db.get_language(guild.id if guild else None)
        if not guild or not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(ticket_text(lang,
                "Use this command in a server text channel.", "Használd ezt a parancsot egy szerver szöveges csatornájában."), ephemeral=True)
            return
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(ticket_text(lang,
                "Manage Server permission is required.", "A Szerver kezelése jogosultság szükséges."), ephemeral=True)
            return
        cfg = default_panel(lang)
        cfg["channel_id"] = channel.id
        if title:
            cfg["title"] = title
        if description:
            cfg["description"] = description
        for part in cfg["categories"]:
            if role:
                part["staff_role_id"] = role.id
            if category:
                part["category_id"] = category.id
        data = validate_panel(guild, cfg)
        panel_id = await self.bot.db.save_ticket_panel(guild.id, data)
        panel = await self.bot.db.ticket_panel(guild.id, panel_id)
        try:
            result = await publish_panel(self.bot, guild, panel)
        except (discord.HTTPException, ValueError) as exc:
            await interaction.response.send_message(ticket_text(lang,
                "Failed to publish the panel. Check the bot's permissions and try again.",
                "Nem sikerült közzétenni a panelt. Ellenőrizd a bot jogosultságait."), ephemeral=True)
            return
        await interaction.response.send_message(embed=success_embed(
            ticket_text(lang, "Ticket panel published", "Ticket panel közzétéve"),
            ticket_text(lang, f"Panel posted in {channel.mention}. More: `/settings show topic: tickets`.",
                        f"A panel megjelent itt: {channel.mention}. Több beállítás: `/settings show topic: tickets`.")), ephemeral=True)

    @ticket_group.command(name="close", description="Close this ticket.")
    @app_commands.describe(reason="Closing reason (optional)")
    async def ticket_close(self, interaction: discord.Interaction, reason: str | None = None) -> None:
        from bot.views.ticket_views import close_ticket_channel

        lang = await self.bot.db.get_language(interaction.guild.id if interaction.guild else None)
        ticket = await self.bot.db.get_ticket_by_channel(interaction.channel_id)
        if not ticket:
            await interaction.response.send_message(ticket_text(lang,
                "Use this command inside a ticket channel.", "Csak ticket csatornán használható."), ephemeral=True)
            return
        await close_ticket_channel(interaction, (reason or "").strip()[:500] or ticket_text(lang, "Resolved.", "Megoldva."), lang)

    @ticket_group.command(name="add", description="Add a member to this ticket.")
    @app_commands.describe(member="Member to add")
    async def ticket_add(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return

        ticket = await self.bot.db.get_ticket_by_channel(channel.id)
        if not ticket:
            await interaction.response.send_message(ticket_text(await self.bot.db.get_language(interaction.guild.id),
                "Use this command inside a ticket channel.", "Csak ticket csatornán használható."), ephemeral=True)
            return

        from bot.views.ticket_views import ticket_staff_check
        lang = await self.bot.db.get_language(interaction.guild.id)
        if not await ticket_staff_check(interaction):
            await interaction.response.send_message(ticket_text(lang, "Staff only.", "Csak munkatársaknak."), ephemeral=True)
            return
        await channel.set_permissions(member, view_channel=True, read_messages=True, send_messages=True, attach_files=True)
        await interaction.response.send_message(embed=success_embed(
            ticket_text(lang,"Member added","Tag hozzáadva"), ticket_text(lang,
                f"{member.mention} can now access the ticket.", f"{member.mention} mostantól hozzáfér a jegyhez.")))

    @ticket_group.command(name="remove", description="Remove a member from this ticket.")
    @app_commands.describe(member="Member to remove")
    async def ticket_remove(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return

        ticket = await self.bot.db.get_ticket_by_channel(channel.id)
        if not ticket:
            await interaction.response.send_message(ticket_text(await self.bot.db.get_language(interaction.guild.id),
                "Use this command inside a ticket channel.", "Csak ticket csatornán használható."), ephemeral=True)
            return

        from bot.views.ticket_views import ticket_staff_check
        lang = await self.bot.db.get_language(interaction.guild.id)
        if not await ticket_staff_check(interaction):
            await interaction.response.send_message(ticket_text(lang, "Staff only.", "Csak munkatársaknak."), ephemeral=True)
            return
        if member.id == ticket["user_id"]:
            await interaction.response.send_message(ticket_text(lang,
                "You cannot remove the ticket owner.", "A jegy tulajdonosát nem távolíthatod el."), ephemeral=True)
            return
        await channel.set_permissions(member, overwrite=None)
        await interaction.response.send_message(embed=success_embed(
            ticket_text(lang,"Member removed","Tag eltávolítva"), ticket_text(lang,
                f"{member.mention} can no longer access the ticket.", f"{member.mention} hozzáférése visszavonva.")))

    async def _staff_ticket(self, interaction: discord.Interaction) -> tuple[str, dict | None]:
        """(language, ticket) - answers the interaction itself and returns None when it is not allowed here."""
        from bot.views.ticket_views import ticket_staff_check
        lang = await self.bot.db.get_language(interaction.guild_id)
        ticket = await self.bot.db.get_ticket_by_channel(interaction.channel_id)
        text = None
        if not ticket or ticket["status"] == "closed" or not isinstance(interaction.channel, discord.TextChannel):
            text = ticket_text(lang, "Use this command inside a ticket channel.", "Csak ticket csatornán használható.")
        elif not await ticket_staff_check(interaction):
            text = ticket_text(lang, "Staff only.", "Csak munkatársaknak.")
        if text:
            await interaction.response.send_message(text, ephemeral=True)
            return lang, None
        return lang, ticket

    @ticket_group.command(name="priority", description="Set how urgent this ticket is.")
    @app_commands.describe(level="How urgent the ticket is")
    @app_commands.choices(level=[app_commands.Choice(name=f"{e} {en} / {hu}", value=k)
                                 for k, (e, en, hu) in ticket_flow.PRIORITIES.items()])
    async def ticket_priority(self, interaction: discord.Interaction, level: app_commands.Choice[str]) -> None:
        lang, ticket = await self._staff_ticket(interaction)
        if not ticket:
            return
        emoji, en, hu = ticket_flow.PRIORITIES[level.value]
        await self.bot.db.execute("UPDATE tickets SET priority = ? WHERE id = ?", (level.value, ticket["id"]))
        await interaction.response.send_message(embed=success_embed(
            ticket_text(lang, "Priority changed", "Sürgősség módosítva"), f"{emoji} **{ticket_text(lang, en, hu)}**"))
        try:
            await interaction.channel.edit(topic=f"{emoji} {ticket_text(lang, en, hu)} · Ticket #{ticket['ticket_id']}")
        except discord.HTTPException:
            pass

    @ticket_group.command(name="transfer", description="Hand this ticket over to another team.")
    @app_commands.describe(role="The role that takes over")
    async def ticket_transfer(self, interaction: discord.Interaction, role: discord.Role) -> None:
        lang, ticket = await self._staff_ticket(interaction)
        if not ticket:
            return
        if role.is_default() or role.managed:
            await interaction.response.send_message(ticket_text(lang, "Choose a normal staff role.",
                                                                "Válassz egy rendes staff rangot."), ephemeral=True)
            return
        try:
            await interaction.channel.set_permissions(role, view_channel=True, read_messages=True, send_messages=True,
                                                      attach_files=True, read_message_history=True)
        except discord.HTTPException:
            await interaction.response.send_message(ticket_text(lang, "The bot needs the Manage Channels permission.",
                                                                "A botnak Csatornák kezelése jog kell."), ephemeral=True)
            return
        await self.bot.db.claim_ticket(interaction.channel_id, None)
        await interaction.response.send_message(content=role.mention, embed=success_embed(
            ticket_text(lang, "Ticket transferred", "Jegy átadva"),
            ticket_text(lang, f"{interaction.user.mention} handed this ticket over to {role.mention}.",
                        f"{interaction.user.mention} átadta a jegyet nekik: {role.mention}.")),
            allowed_mentions=discord.AllowedMentions(roles=[role]))

    @ticket_group.command(name="stats", description="Support team statistics and ratings.")
    async def ticket_stats(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        lang = await self.bot.db.get_language(guild.id)
        totals = await self.bot.db.fetch_one(
            "SELECT COUNT(*) AS n, SUM(status != 'closed') AS open, AVG(rating) AS rating, COUNT(rating) AS ratings, "
            "AVG(CASE WHEN closed_at IS NOT NULL THEN closed_at - created_at END) AS secs FROM tickets WHERE guild_id = ?",
            (guild.id,)) or {}
        embed = create_embed(ticket_text(lang, "🎫 Ticket statistics", "🎫 Jegy statisztika"), "")
        rating = f"{totals['rating']:.1f} ⭐ ({totals['ratings']})" if totals.get("rating") else "-"
        hours = f"{totals['secs'] / 3600:.1f} h" if totals.get("secs") else "-"
        for name, value in ((ticket_text(lang, "Total", "Összes"), totals.get("n") or 0),
                            (ticket_text(lang, "Open", "Nyitott"), totals.get("open") or 0),
                            (ticket_text(lang, "Rating", "Értékelés"), rating),
                            (ticket_text(lang, "Average time open", "Átlagos nyitva tartás"), hours)):
            embed.add_field(name=name, value=str(value), inline=True)
        rows = await self.bot.db.ticket_staff_stats(guild.id)
        lines = [f"**{i}.** <@{r['user_id']}> - {r['handled']}" + (f" · {r['rating']:.1f} ⭐" if r["rating"] else "")
                 for i, r in enumerate(rows, 1)]
        embed.add_field(name=ticket_text(lang, "Staff", "Munkatársak"), value="\n".join(lines) or "-", inline=False)
        await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    async def _set_blocked(self, interaction: discord.Interaction, member: discord.Member, blocked: bool) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if not interaction.user.guild_permissions.manage_channels:
            await interaction.response.send_message(ticket_text(lang, "Staff only.", "Csak munkatársaknak."), ephemeral=True)
            return
        cfg = await extras.load(self.bot.db, interaction.guild_id)
        ids = ticket_flow.clean_ids(cfg["ticket_blocked_users"])
        (ids.add if blocked else ids.discard)(member.id)
        await self.bot.db.update_extras(interaction.guild_id, ticket_blocked_users=sorted(ids))
        await interaction.response.send_message(ticket_text(
            lang, f"✅ {member.mention} {'can no longer open tickets' if blocked else 'can open tickets again'}.",
            f"✅ {member.mention} {'mostantól nem nyithat jegyet' if blocked else 'újra nyithat jegyet'}."),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @ticket_group.command(name="block", description="Stop a member from opening tickets.")
    @app_commands.describe(member="Member to block")
    async def ticket_block(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await self._set_blocked(interaction, member, True)

    @ticket_group.command(name="unblock", description="Allow a member to open tickets again.")
    @app_commands.describe(member="Member to unblock")
    async def ticket_unblock(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await self._set_blocked(interaction, member, False)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(TicketsCog(bot))
