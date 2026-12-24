"""
Fake permissions (/permissions add|remove|list): a role may use the bot's moderation commands without having the
real Discord permission. The rules are in bot/core/fake_permissions.py.
"""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.core import fake_permissions as fp
from bot.core.bot import CommunityBot
from bot.core.utils import create_embed, error_embed, success_embed

CHOICES = [app_commands.Choice(name=f"{en} / {hu}", value=key) for key, (en, hu) in fp.ALLOWED.items()]


class PermissionsCog(commands.Cog, name="Fake Permissions"):
    """Botos jogok: egy rang használhatja a moderációs parancsokat valódi Discord jog nélkül."""

    group = app_commands.Group(name="permissions", description="Bot permissions for roles, without real Discord permissions.",
                               default_permissions=discord.Permissions(administrator=True), guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def _allowed(self, interaction: discord.Interaction) -> bool:
        if fp.may_edit(interaction.user, interaction.guild):
            return True
        await interaction.response.send_message(
            embed=error_embed("Nincs jogod", "Botos jogokat csak a szerver tulajdonosa vagy egy adminisztrátor adhat."), ephemeral=True)
        return False

    def _text(self, value: int, lang: str) -> str:
        return ", ".join(fp.ALLOWED[n][1 if lang == "hu" else 0] for n in fp.names(value)) or "-"

    @group.command(name="add", description="Let a role use commands that need this permission.")
    @app_commands.describe(role="The role", permission="The permission it gets inside the bot")
    @app_commands.choices(permission=CHOICES)
    async def add(self, interaction: discord.Interaction, role: discord.Role, permission: app_commands.Choice[str]) -> None:
        await self._change(interaction, role, permission.value, True)

    @group.command(name="remove", description="Take a bot permission away from a role.")
    @app_commands.describe(role="The role", permission="The permission to take away")
    @app_commands.choices(permission=CHOICES)
    async def remove(self, interaction: discord.Interaction, role: discord.Role, permission: app_commands.Choice[str]) -> None:
        await self._change(interaction, role, permission.value, False)

    async def _change(self, interaction: discord.Interaction, role: discord.Role, permission: str, on: bool) -> None:
        if not await self._allowed(interaction):
            return
        assert interaction.guild is not None
        if on and role.is_default():
            await interaction.response.send_message(embed=error_embed("Hiba", "Az @everyone rang nem kaphat botos jogot."), ephemeral=True)
            return
        fakes, bit = self.bot.fake_permissions, fp.bits([permission])
        value = fakes.guilds.get(interaction.guild.id, {}).get(role.id, 0)
        value = value | bit if on else value & ~bit
        await fakes.save(interaction.guild.id, role.id, value)
        lang = await self.bot.db.get_language(interaction.guild.id)
        await interaction.response.send_message(
            embed=success_embed("Botos jogok mentve", f"{role.mention}: **{self._text(value, lang)}**"), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="list", description="Which roles have bot permissions on this server.")
    async def show(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        lang = await self.bot.db.get_language(interaction.guild.id)
        rows = [f"<@&{rid}>: {self._text(value, lang)}" for rid, value in self.bot.fake_permissions.guilds.get(interaction.guild.id, {}).items()]
        embed = create_embed(title="Botos jogok", description="\n".join(rows)[:4000] or "Még egy rang sem kapott botos jogot.")
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        if role.id in self.bot.fake_permissions.guilds.get(role.guild.id, {}):
            await self.bot.fake_permissions.save(role.guild.id, role.id, 0)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(PermissionsCog(bot))
