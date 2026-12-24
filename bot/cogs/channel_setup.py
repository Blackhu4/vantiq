"""/honeypot and /channelgame: the setup of the channels where members don't use commands."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker

TEXT = speaker({
    "trap": ("🪤 {channel} is a trap now. Whoever writes there gets: **{action}**. Make sure that normal members can't take it for a real channel.",
             "🪤 {channel} mostantól csapda. Aki oda ír, ezt kapja: **{action}**. Figyelj rá, hogy a rendes tagok ne higgyék igazi csatornának.",
             "🪤 {channel} ist jetzt eine Falle. Wer dort schreibt, bekommt: **{action}**. Achte darauf, dass normale Mitglieder ihn nicht für einen echten Kanal halten.",
             "🪤 {channel} をわなに設定しました。書き込んだ人への処置：**{action}**。通常のメンバーが間違えないようにしてください。"),
    "trap_off": ("The trap channel is off.", "A csapda csatorna ki van kapcsolva.", "Der Fallen-Kanal ist aus.", "わなチャンネルをオフにしました。"),
    "count": ("🔢 Counting runs in {channel}. Next number: **{n}**", "🔢 A számolás itt megy: {channel}. A következő szám: **{n}**", "🔢 Gezählt wird in {channel}. Nächste Zahl: **{n}**", "🔢 {channel} でカウントを始めました。次の数字：**{n}**"),
    "chain": ("🔤 The Hungarian word chain runs in {channel}.", "🔤 A szólánc itt megy: {channel}.", "🔤 Die ungarische Wortkette läuft in {channel}.", "🔤 {channel} でハンガリー語のしりとりを始めました。"),
    "game_off": ("The game is off.", "A játék ki van kapcsolva.", "Das Spiel ist aus.", "ゲームをオフにしました。"),
    "rights": ("❌ In {channel} I need these permissions: {names}.", "❌ Ezekre a jogokra van szükségem itt: {channel}: {names}.", "❌ In {channel} brauche ich diese Rechte: {names}.", "❌ {channel} で次の権限が必要です：{names}"),
})
ACTIONS = ("softban", "ban", "kick")


class ChannelSetupCog(commands.Cog, name="Csatorna beállítás"):
    """Csapda csatorna, számolás és szólánc beállítása."""

    honeypot = app_commands.Group(name="honeypot", description="A trap channel for spam accounts.", guild_only=True, default_permissions=discord.Permissions(administrator=True))
    game = app_commands.Group(name="channelgame", description="Counting and word chain in a channel.", guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def _say(self, interaction: discord.Interaction, key: str, **values: object) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        with literal():
            await interaction.followup.send(TEXT(lang, key, **values), ephemeral=True)

    async def _may(self, interaction: discord.Interaction, channel: discord.TextChannel) -> bool:
        """Defers, and says which permissions are missing in the channel."""
        await interaction.response.defer(ephemeral=True)
        rights = channel.permissions_for(interaction.guild.me)
        missing = [name for name, ok in (("View Channel", rights.view_channel), ("Send Messages", rights.send_messages), ("Embed Links", rights.embed_links),
                                         ("Manage Messages", rights.manage_messages), ("Add Reactions", rights.add_reactions), ("Read Message History", rights.read_message_history)) if not ok]
        if missing:
            await self._say(interaction, "rights", channel=channel.mention, names=", ".join(missing))
        return not missing

    @honeypot.command(name="setup", description="Turn a channel into a trap for spam accounts.")
    @app_commands.describe(channel="A channel where nobody should write", action="What happens to whoever writes there")
    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in ACTIONS])
    async def setup_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel, action: str = "softban") -> None:
        if not await self._may(interaction, channel):
            return
        await self.bot.db.update_honeypot_settings(interaction.guild_id, enabled=1, channel_id=channel.id, action=action, post_warning=1)
        cog = self.bot.get_cog("Csapda csatorna")
        if cog is not None:
            await cog.after_save(interaction.guild)
        await self._say(interaction, "trap", channel=channel.mention, action=action)

    @honeypot.command(name="off", description="Turn the trap channel off.")
    async def off_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_honeypot_settings(interaction.guild_id, enabled=0)
        cog = self.bot.get_cog("Csapda csatorna")
        if cog is not None:
            await cog.after_save(interaction.guild)
        await self._say(interaction, "trap_off")

    @game.command(name="counting", description="Members count together in a channel.")
    @app_commands.describe(channel="The channel for it", last="The last right number, if you already started")
    async def counting_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel, last: app_commands.Range[int, 0, 1_000_000_000] | None = None) -> None:
        if not await self._may(interaction, channel):
            return
        old = dict(await self.bot.db.get_counting_settings(interaction.guild_id) or {})
        now = int(old.get("current") or 0) if last is None else last
        await self.bot.db.update_counting_settings(interaction.guild_id, enabled=1, channel_id=channel.id, current=now)
        cog = self.bot.get_cog("Csatorna játékok")
        if cog is not None:
            await cog.after_save(interaction.guild, "count", old)
        await self._say(interaction, "count", channel=channel.mention, n=now + 1)

    @game.command(name="wordchain", description="A Hungarian word chain in a channel.")
    @app_commands.describe(channel="The channel for it")
    async def wordchain_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not await self._may(interaction, channel):
            return
        await self.bot.db.update_wordchain_settings(interaction.guild_id, enabled=1, channel_id=channel.id)
        cog = self.bot.get_cog("Csatorna játékok")
        if cog is not None:
            cog.invalidate(interaction.guild_id)
        await self._say(interaction, "chain", channel=channel.mention)

    @game.command(name="off", description="Turn a channel game off.")
    @app_commands.choices(game=[app_commands.Choice(name="counting", value="count"), app_commands.Choice(name="wordchain", value="chain")])
    async def game_off_cmd(self, interaction: discord.Interaction, game: str) -> None:
        await interaction.response.defer(ephemeral=True)
        update = self.bot.db.update_counting_settings if game == "count" else self.bot.db.update_wordchain_settings
        await update(interaction.guild_id, enabled=0)
        cog = self.bot.get_cog("Csatorna játékok")
        if cog is not None:
            cog.invalidate(interaction.guild_id)
        await self._say(interaction, "game_off")


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ChannelSetupCog(bot))
