"""
Persistent gombok az önkiszolgáló rang panelekhez.

- ``RolePanelButton``: ``vantiq:rolepanel:<panel_id>:<button_id>`` - az új (/rolepanel)
  panelek gombja. DynamicItem, ezért egyetlen regisztráció (bot.register_persistent_views) kezeli
  az összes panelt, restart után is, üzenetenkénti add_view nélkül.
- ``DynamicRoleButton``: a régi ``role_toggle:<role_id>`` gombok (korábbi /rolepanel create).
  A role ID itt a custom_id-ben van, ezért a DB-ből ellenőrizzük, hogy az adott üzenethez tartozik-e.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import discord
from discord.ui import Button, DynamicItem

from bot.services import role_panels as rp
from config import Config

logger = logging.getLogger("bot.role_panels")

# Meowcord/Spacebar nem biztos, hogy ephemeral-ként jeleníti meg a választ: ott a megerősítés
# néhány másodperc múlva törlődik, hogy ne teljen meg a role csatorna.
CUSTOM_INSTANCE_DELETE_AFTER = 8.0


async def respond(interaction: discord.Interaction, text: str) -> None:
    kwargs: dict[str, Any] = {"ephemeral": True, "allowed_mentions": discord.AllowedMentions.none()}
    if Config.is_custom_instance():
        kwargs["delete_after"] = CUSTOM_INSTANCE_DELETE_AFTER
    try:
        if interaction.response.is_done():
            kwargs.pop("delete_after", None)
            await interaction.followup.send(text, **kwargs)
        else:
            await interaction.response.send_message(text, **kwargs)
    except discord.HTTPException as exc:
        logger.warning("Role panel válasz küldése sikertelen: %s", exc)


class RolePanelButton(DynamicItem[Button], template=rp.CUSTOM_ID_TEMPLATE):
    """Egy rang gomb egy role panelen. Kattintás: rang ki/be kapcsolása (a DB alapján)."""

    def __init__(self, panel_id: int, button_id: int, *, label: str | None = None, emoji: str | None = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary, row: int | None = None) -> None:
        super().__init__(
            Button(label=label or None, emoji=emoji or None, style=style,
                   custom_id=rp.make_custom_id(panel_id, button_id), row=row)
        )
        self.panel_id = panel_id
        self.button_id = button_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: Button, match: re.Match[str], /
                             ) -> RolePanelButton:
        return cls(int(match.group("panel_id")), int(match.group("button_id")))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await self._handle(interaction, allow_missing_message_id=False)

    async def callback_without_message(self, interaction: discord.Interaction) -> None:
        """Spacebar/Meowcord fallback used only when the platform omits the message object."""
        await self._handle(interaction, allow_missing_message_id=True)

    async def _handle(self, interaction: discord.Interaction, *, allow_missing_message_id: bool) -> None:
        guild = interaction.guild
        member = interaction.user
        if guild is None or getattr(member, "roles", None) is None:  # DM / plain User: no guild roles
            await respond(interaction, "❌ Ez a gomb csak szerveren használható.")
            return
        bot = interaction.client
        message_id = interaction.message.id if interaction.message else None
        try:
            result = await rp.toggle_panel_role(
                bot, guild, member, self.panel_id, self.button_id, message_id,
                allow_missing_message_id=allow_missing_message_id and message_id is None,
                interaction_channel_id=(
                    getattr(interaction, "channel_id", None)
                    or getattr(getattr(interaction, "channel", None), "id", None)
                ),
            )  # type: ignore[arg-type]
        except Exception:
            logger.exception("Role panel interaction processing failed (guild=%s, panel=%s, button=%s)",
                             guild.id, self.panel_id, self.button_id)
            await respond(interaction, "❌ A panel gomb feldolgozása most nem sikerült. Próbáld újra később.")
            return
        await respond(interaction, result.message)
        if result.ok:
            try:
                await rp.log_toggle(bot, guild, member, self.panel_id, result)  # type: ignore[arg-type]
            except Exception:
                logger.exception("Role panel audit log failed (guild=%s, panel=%s)", guild.id, self.panel_id)


def build_panel_view(panel: dict[str, Any]) -> discord.ui.View:
    """A panel gombjai sorrendben, soronként max 5 (5 sor x 5 = 25)."""
    view = discord.ui.View(timeout=None)
    for index, btn in enumerate(panel.get("buttons", [])[: rp.MAX_BUTTONS]):
        view.add_item(RolePanelButton(
            int(panel["id"]), int(btn["id"]), label=btn.get("label"), emoji=btn.get("emoji"),
            style=rp.BUTTON_STYLES.get(btn.get("style") or "secondary", discord.ButtonStyle.secondary),
            row=index // rp.BUTTONS_PER_ROW,
        ))
    return view


class DynamicRoleButton(DynamicItem[Button], template=r"role_toggle:(?P<role_id>[0-9]+)"):
    """Régi panelek (``role_toggle:<role_id>``) - visszafelé kompatibilitás, DB ellenőrzéssel."""

    def __init__(self, role_id: int) -> None:
        super().__init__(Button(style=discord.ButtonStyle.secondary, custom_id=f"role_toggle:{role_id}"))
        self.role_id = role_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: Button, match: re.Match[str], /
                             ) -> DynamicRoleButton:
        return cls(int(match.group("role_id")))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        guild = interaction.guild
        member = interaction.user
        if guild is None or getattr(member, "roles", None) is None or interaction.message is None:
            await respond(interaction, "❌ Ez a gomb csak szerveren használható.")
            return
        bot: Any = interaction.client
        # never trust the role ID in the custom_id: it must belong to this very panel message
        if not await bot.db.is_legacy_role_button(interaction.message.id, self.role_id):
            await respond(interaction, rp.STALE_MESSAGE)
            return
        role = guild.get_role(self.role_id)
        check = rp.check_role_assignable(guild, role)
        if not check.ok or role is None:
            await respond(interaction, f"{check.message}\n\n*Szólj egy adminisztrátornak.*")
            return
        lock = rp._member_locks.setdefault((guild.id, member.id), asyncio.Lock())
        if lock.locked():
            await respond(interaction, rp.BUSY_MESSAGE)
            return
        try:
            async with lock:
                if any(r.id == role.id for r in member.roles):
                    await member.remove_roles(role, reason="Vantiq role panel (régi)")
                    text = f"➖ A(z) **{discord.utils.escape_markdown(role.name)}** rang eltávolítva."
                else:
                    await member.add_roles(role, reason="Vantiq role panel (régi)")
                    text = f"✅ Megkaptad a(z) **{discord.utils.escape_markdown(role.name)}** rangot."
        except discord.HTTPException as exc:
            logger.warning("Régi role panel gomb hiba (guild=%d): %s", guild.id, exc)
            text = "❌ Nem sikerült módosítani a rangodat. Szólj egy adminisztrátornak."
        finally:
            if not lock.locked() and rp._member_locks.get((guild.id, member.id)) is lock:
                del rp._member_locks[(guild.id, member.id)]
        await respond(interaction, text)
