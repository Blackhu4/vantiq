"""
Önkiszolgáló gombos rang panelek (Button Roles).

A /rolepanel parancsok
ugyanazt a szolgáltatást (bot/services/role_panels.py) és ugyanazt a validációt használják.
A gombok kezelése a persistent ``RolePanelButton`` (bot/views/role_views.py).
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import create_embed, error_embed, success_embed, truncate
from bot.services import role_panels as rp
from bot.views.role_views import RolePanelButton

logger = logging.getLogger("bot.role_panels")


def rp_dispatchable_by_library(interaction: discord.Interaction, custom_id: str) -> bool:
    """Mirrors ViewStore.schedule_dynamic_item_call: it needs the button in message.components."""
    message = interaction.message
    if message is None:
        return False

    def walk(components: list) -> bool:  # type: ignore[type-arg]
        for comp in components:
            if getattr(comp, "custom_id", None) == custom_id:
                return True
            if walk(list(getattr(comp, "children", []) or [])):
                return True
        return False

    return walk(list(message.components))


class ReactionRolesCog(commands.Cog, name="Szerepkör Panelek"):
    """Önkiszolgáló gombos szerepkör panelek kezelése."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    rolepanel_group = app_commands.Group(
        name="rolepanel",
        description="Gombos szerepkör kiosztó panelek",
        default_permissions=discord.Permissions(manage_roles=True),
        guild_only=True,
    )

    # ------------------------------------------------------------------ helpers
    async def _guard(self, interaction: discord.Interaction) -> discord.Member | None:
        """default_permissions-t a szerver felülírhatja, ezért futásidőben is ellenőrzünk."""
        member = interaction.user
        if interaction.guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message("❌ Csak szerveren használható.", ephemeral=True)
            return None
        if not rp.can_manage_panels(member, interaction.guild):
            await interaction.response.send_message(
                embed=error_embed("Hiányzó jogosultság", "Role panelt csak **Manage Roles** vagy "
                                  "**Administrator** joggal kezelhetsz."), ephemeral=True)
            return None
        return member

    @staticmethod
    async def _reply(interaction: discord.Interaction, embed: discord.Embed) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------ commands
    @rolepanel_group.command(name="create", description="Új gombos rang panel közzététele.")
    @app_commands.describe(
        title="A panel (embed) címe",
        description="A panel leírása",
        role1="1. választható rang", label1="1. gomb felirata", emoji1="1. gomb emojija (opcionális)",
        role2="2. rang (opcionális)", label2="2. gomb felirata", emoji2="2. gomb emojija",
        role3="3. rang (opcionális)", label3="3. gomb felirata", emoji3="3. gomb emojija",
        channel="Csatorna (alapértelmezés: ez a csatorna)",
        exclusive="Csak egy rang választható a panelről (pl. színrangok)",
        color="Embed szín #RRGGBB formában",
    )
    async def create_panel(
        self,
        interaction: discord.Interaction,
        title: app_commands.Range[str, 1, rp.TITLE_MAX],
        role1: discord.Role,
        label1: app_commands.Range[str, 1, rp.LABEL_MAX],
        description: app_commands.Range[str, 0, 2000] = "Kattints az alábbi gombokra a rangok felvételéhez vagy levételéhez.",
        emoji1: str | None = None,
        role2: discord.Role | None = None,
        label2: app_commands.Range[str, 1, rp.LABEL_MAX] | None = None,
        emoji2: str | None = None,
        role3: discord.Role | None = None,
        label3: app_commands.Range[str, 1, rp.LABEL_MAX] | None = None,
        emoji3: str | None = None,
        channel: discord.TextChannel | None = None,
        exclusive: bool = False,
        color: str | None = None,
    ) -> None:
        member = await self._guard(interaction)
        if member is None:
            return
        guild = interaction.guild
        assert guild is not None
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await self._reply(interaction, error_embed("Hibás csatorna", "Szöveges csatornát adj meg."))
            return
        if await self.bot.db.count_role_panels(guild.id) >= rp.MAX_PANELS_PER_GUILD:
            await self._reply(interaction, error_embed("Limit", f"Legfeljebb {rp.MAX_PANELS_PER_GUILD} panel lehet."))
            return

        buttons = [{"role_id": str(role1.id), "label": label1, "emoji": emoji1, "style": "primary"}]
        for role, label, emoji in ((role2, label2, emoji2), (role3, label3, emoji3)):
            if role is not None:
                buttons.append({"role_id": str(role.id), "label": label or role.name[: rp.LABEL_MAX],
                                "emoji": emoji, "style": "primary"})
        body = {"name": title, "channel_id": str(target.id), "title": title, "description": description,
                "color": color, "exclusive": exclusive, "buttons": buttons}
        check = rp.validate_panel(guild, body, executor=member,
                                  emoji_exists=lambda i: self.bot.get_emoji(i) is not None)
        if not check.ok or check.draft is None:
            errors = "\n".join(f"• {msg}" for msg in check.errors.values())
            await self._reply(interaction, error_embed("A panel nem hozható létre", truncate(errors, 3500)))
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        panel_id = await self.bot.db.create_role_panel(guild.id, member.id, check.draft.as_row(),
                                                       check.draft.button_rows())
        try:
            message = await rp.publish_panel(self.bot, guild, panel_id)
        except rp.PanelPublishError as exc:
            await self._reply(interaction, error_embed(
                "Közzététel sikertelen", f"{exc}\n\nA panel piszkozatként elmentve (#{panel_id}), "
                "a `/rolepanel resend` paranccsal újraküldheted."))
            return
        panel = await self.bot.db.get_role_panel(panel_id, guild.id)
        if panel:
            await rp.log_panel_change(self.bot, guild, panel, "created", member)
        extra = ("\n" + "\n".join(check.warnings)) if check.warnings else ""
        await self._reply(interaction, success_embed(
            "Role panel sikeresen létrehozva", f"Panel #{panel_id} közzétéve: {target.mention} "
            f"([üzenet]({message.jump_url})).{extra}"))

    @rolepanel_group.command(name="list", description="A szerver role paneljei.")
    async def list_panels(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction) is None:
            return
        assert interaction.guild is not None
        panels = await self.bot.db.list_role_panels(interaction.guild.id)
        if not panels:
            await self._reply(interaction, create_embed("🎭 Role panelek", "Még nincs panel. Hozz létre egyet "
                                                        "a `/rolepanel create` paranccsal."))
            return
        status = {"published": "✅", "missing": "⚠️ üzenet törölve", "draft": "📝 piszkozat"}
        lines = [f"**#{p['id']}** {discord.utils.escape_markdown(p['name'] or p['title'])} · <#{p['channel_id']}> · "
                 f"{len(p['buttons'])} gomb · {status.get(p['status'], p['status'])}" for p in panels]
        await self._reply(interaction, create_embed("🎭 Role panelek", truncate("\n".join(lines), 4000)))

    @rolepanel_group.command(name="resend", description="Panel újraküldése (pl. ha az üzenetet törölték).")
    @app_commands.describe(panel_id="A panel azonosítója (/rolepanel list)")
    async def resend_panel(self, interaction: discord.Interaction, panel_id: int) -> None:
        member = await self._guard(interaction)
        if member is None:
            return
        guild = interaction.guild
        assert guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await rp.publish_panel(self.bot, guild, panel_id, resend=True)
        except rp.PanelPublishError as exc:
            await self._reply(interaction, error_embed("Újraküldés sikertelen", str(exc)))
            return
        panel = await self.bot.db.get_role_panel(panel_id, guild.id)
        if panel:
            await rp.log_panel_change(self.bot, guild, panel, "published", member)
        await self._reply(interaction, success_embed("Panel újraküldve", f"[Ugrás az üzenetre]({message.jump_url})"))

    @rolepanel_group.command(name="delete", description="Role panel törlése.")
    @app_commands.describe(panel_id="A panel azonosítója (/rolepanel list)",
                           delete_message="Az eredeti Discord üzenet törlése is")
    async def delete_panel(self, interaction: discord.Interaction, panel_id: int, delete_message: bool = True) -> None:
        member = await self._guard(interaction)
        if member is None:
            return
        guild = interaction.guild
        assert guild is not None
        panel = await self.bot.db.get_role_panel(panel_id, guild.id)
        if panel is None:
            await self._reply(interaction, error_embed("Nem található", "Nincs ilyen panel ezen a szerveren."))
            return
        if delete_message and panel.get("message_id"):
            channel = guild.get_channel(int(panel["channel_id"]))
            if isinstance(channel, discord.TextChannel):
                await rp.delete_panel_message(channel, int(panel["message_id"]))
        await self.bot.db.delete_role_panel(panel_id, guild.id)
        await rp.log_panel_change(self.bot, guild, panel, "deleted", member)
        await self._reply(interaction, success_embed("Panel törölve", f"A #{panel_id} panel törölve."))

    # ------------------------------------------------------------------ events
    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Spacebar/Meowcord fallback. discord.py only dispatches a DynamicItem when the clicked
        button is also present in ``interaction.message.components``; if a custom instance sends the
        interaction without the message (or without its components), discord.py silently drops it and
        the user sees "This interaction failed". Exactly in that case we handle the click here, so a
        click is never processed twice."""
        if interaction.type is not discord.InteractionType.component:
            return
        data = interaction.data or {}
        custom_id = data.get("custom_id") if isinstance(data, dict) else None
        if not isinstance(custom_id, str):
            return
        match = RolePanelButton.__discord_ui_compiled_template__.fullmatch(custom_id)
        if match is None or rp_dispatchable_by_library(interaction, custom_id):
            return
        logger.info("Role panel kattintás fallback úton (nincs message.components): %s", custom_id)
        item = RolePanelButton(int(match.group("panel_id")), int(match.group("button_id")))
        if interaction.message is None:
            await item.callback_without_message(interaction)
        else:
            await item.callback(interaction)

    # Only marks the status; the Server Logs cog keeps its own delete logging.
    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is not None:
            await self._mark_missing([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is not None:
            await self._mark_missing(list(payload.message_ids))

    async def _mark_missing(self, message_ids: list[int]) -> None:
        try:
            rows = await self.bot.db.mark_role_panel_messages_missing(message_ids)
        except Exception:
            logger.debug("Role panel törölt üzenet jelölése sikertelen", exc_info=True)
            return
        for row in rows:
            logger.info("Role panel #%d üzenete törölve lett (guild=%d).", row["id"], row["guild_id"])


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ReactionRolesCog(bot))
