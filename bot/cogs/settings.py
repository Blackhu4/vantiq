"""/settings - every detailed setting that /setup doesn't show. The list is in bot/services/server_settings.py."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import extras
from bot.services import server_settings as ss
from config import Config

TEXT = speaker({
    "title": ("Settings: {topic}", "Beállítások: {topic}", "Einstellungen: {topic}", "設定：{topic}"),
    "how": ("Change one with `/settings change`.", "Módosítás: `/settings change`.", "Ändern mit `/settings change`.", "`/settings change` で変更できます。"),
    "saved": ("✅ `{name}` is now **{value}**.", "✅ `{name}` új értéke: **{value}**.", "✅ `{name}` ist jetzt **{value}**.", "✅ `{name}` を **{value}** に変更しました。"),
    "wrong": ("❌ That doesn't fit `{name}`. Possible: {hint}", "❌ Ez nem jó ide: `{name}`. Lehetséges: {hint}", "❌ Das passt nicht zu `{name}`. Möglich: {hint}", "❌ `{name}` には使えない値です。使用できる値：{hint}"),
    "unknown": ("❌ There is no setting called `{name}`. Pick one from the list.", "❌ Nincs `{name}` nevű beállítás. Válassz a listából.", "❌ Es gibt keine Einstellung `{name}`. Wähle eine aus der Liste.", "❌ `{name}` という設定はありません。リストから選んでください。"),
})


class SettingsCog(commands.Cog, name="Beállítások"):
    """The detailed settings of a server."""

    group = app_commands.Group(name="settings", description="Detailed settings of this server.", guild_only=True,
                               default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:  # type: ignore[override]
        # a server can open the command to everybody, so ask again
        if interaction.permissions.manage_guild:
            return True
        raise app_commands.MissingPermissions(["manage_guild"])

    async def _names(self, _interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        words = current.lower().split()
        return [app_commands.Choice(name=f"{name} - {s.text}"[:100], value=name) for name, s in ss.ALL.items()
                if all(w in f"{name} {s.text}".lower() for w in words)][:25]

    async def _values(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        setting = ss.ALL.get(str(getattr(interaction.namespace, "setting", "")))
        options = () if setting is None else ("on", "off") if setting.kind == "switch" else setting.choices
        return [app_commands.Choice(name=x, value=x) for x in options if current.lower() in x][:25]

    @group.command(name="show", description="Show the settings of a topic.")
    @app_commands.choices(topic=[app_commands.Choice(name=t, value=t) for t in ss.SETTINGS])
    async def show(self, interaction: discord.Interaction, topic: app_commands.Choice[str]) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        values = await ss.load(self.bot.db, interaction.guild_id)
        lines = [f"`{name}` **{ss.show(name, values[name])}**\n-# {s.text}" for name, s in ss.SETTINGS[topic.value].items()]
        card = discord.Embed(title=TEXT(lang, "title", topic=topic.value), description="\n".join([*lines, "", TEXT(lang, "how")])[:4096], color=Config.COLOR_PRIMARY)
        with literal():
            await interaction.response.send_message(embed=card, ephemeral=True)

    @group.command(name="change", description="Change a setting.")
    async def change(self, interaction: discord.Interaction, setting: str, value: app_commands.Range[str, 1, 1500]) -> None:
        await self._save(interaction, setting, value)

    @group.command(name="reset", description="Set a setting back to its default.")
    async def reset(self, interaction: discord.Interaction, setting: str) -> None:
        await self._save(interaction, setting, None)

    @change.autocomplete("setting")
    async def _change_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._names(interaction, current)

    @reset.autocomplete("setting")
    async def _reset_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._names(interaction, current)

    @change.autocomplete("value")
    async def _change_values(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._values(interaction, current)

    async def _default(self, name: str) -> object:
        """The default of a setting: from extras, or from the column of its table."""
        store = ss.ALL[name].store
        if store == "extras":
            return extras.DEFAULTS[name]
        return await self.bot.db.column_default({"guild": "guild_settings", "automod": "automod_config"}[store], name)

    async def _save(self, interaction: discord.Interaction, name: str, text: str | None) -> None:
        guild, name = interaction.guild, name.strip().lower()
        lang = await self.bot.db.get_language(guild.id)
        if name not in ss.ALL:
            answer = TEXT(lang, "unknown", name=discord.utils.escape_markdown(name[:50]))
        else:
            try:
                values = await ss.load(self.bot.db, guild.id)
                value = await self._default(name) if text is None else ss.parse(guild, name, text)
                ss.check_pair(values, name, value)
            except ss.BadValue as exc:
                answer = TEXT(lang, "wrong", name=name, hint=exc)
            else:
                await ss.save(self.bot.db, guild.id, name, value)
                answer = TEXT(lang, "saved", name=name, value=ss.show(name, value))
        with literal():
            await interaction.response.send_message(answer, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(SettingsCog(bot))
