"""Server boost thank-you messages with per-member boost-event totals.

The bot records a boost transition once per premium_since timestamp, even when
announcements are disabled, so the member's history remains consistent.
"""
from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.cogs.starboard import valid_emoji
from bot.core.utils import error_embed

logger = logging.getLogger("bot.boosts")

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "Thank you!", "message": "**{mention}** just boosted the server {emoji}",
        "user_total": "Recorded boost activations", "server_total": "Server boosts", "level": "Boost level",
        "configured": "Boost notifications are enabled in {channel}.", "disabled": "Boost notifications are disabled.",
        "setup_error": "I need View Channel and Send Messages permission in the selected channel.",
    },
    "hu": {
        "title": "Köszönjük!", "message": "**{mention}** boostolta a szervert {emoji}",
        "user_total": "Rögzített boost alkalmak", "server_total": "Szerver boostjai", "level": "Boost szint",
        "configured": "A boost értesítések engedélyezve: {channel}.", "disabled": "A boost értesítések kikapcsolva.",
        "setup_error": "A kiválasztott csatornában szükségem van a Csatorna megtekintése és Üzenetek küldése jogokra.",
    },
    "de": {
        "title": "Vielen Dank!", "message": "**{mention}** hat den Server geboostet {emoji}",
        "user_total": "Erfasste Boost-Aktivierungen", "server_total": "Server-Boosts", "level": "Boost-Level",
        "configured": "Boost-Benachrichtigungen sind in {channel} aktiviert.", "disabled": "Boost-Benachrichtigungen sind deaktiviert.",
        "setup_error": "Ich benötige Kanal ansehen und Nachrichten senden im ausgewählten Kanal.",
    },
    "ja": {
        "title": "ありがとう！", "message": "**{mention}** がサーバーをブーストしました {emoji}",
        "user_total": "記録されたブースト開始回数", "server_total": "サーバーブースト", "level": "ブーストレベル",
        "configured": "{channel} でブースト通知を有効にしました。", "disabled": "ブースト通知を無効にしました。",
        "setup_error": "選択したチャンネルでチャンネルの閲覧とメッセージ送信の権限が必要です。",
    },
}


def _text(language: str, key: str, **values: Any) -> str:
    template = TEXT.get(language, TEXT["en"]).get(key, TEXT["en"][key])
    return template.format(**values)


def _render(template: str, *, member: discord.Member, user_total: int, server_total: int,
            level: int, emoji: str) -> str:
    values = {
        "mention": member.mention,
        "user": discord.utils.escape_markdown(member.display_name),
        "server": discord.utils.escape_markdown(member.guild.name),
        "user_total": str(user_total), "server_total": str(server_total),
        "level": str(level), "emoji": emoji,
    }
    result = template or TEXT["en"]["message"]
    for key, value in values.items():
        result = result.replace("{" + key + "}", value)
    return result[:1900]


def compose(member: discord.Member, settings: dict[str, Any], language: str, user_total: int) -> dict[str, Any]:
    """The finished thank-you message. The dashboard shows the same one as a preview."""
    guild, words = member.guild, TEXT.get(language, TEXT["en"])
    server_total, level = int(guild.premium_subscription_count or 0), int(guild.premium_tier or 0)
    content = _render(settings.get("message") or words["message"], member=member, user_total=user_total, server_total=server_total, level=level, emoji=str(settings.get("emoji") or "✨"))
    include_user, include_server = bool(settings.get("include_user_total", 1)), bool(settings.get("include_server_total", 1))
    if settings.get("style") == "message":
        lines = [content]
        if include_user:
            lines.append(f"-# {words['user_total']}: {user_total}")
        if include_server:
            lines.append(f"-# {words['server_total']}: {server_total} · {words['level']}: {level}")
        return {"content": "\n".join(lines)}
    embed = discord.Embed(title=(settings.get("title") or words["title"])[:256], description=content, color=discord.Color.from_rgb(246, 93, 166))
    embed.set_thumbnail(url=member.display_avatar.url)
    if include_user:
        embed.add_field(name=words["user_total"], value=str(user_total), inline=True)
    if include_server:
        embed.add_field(name=words["server_total"], value=str(server_total), inline=True)
        embed.add_field(name=words["level"], value=str(level), inline=True)
    embed.set_footer(text=guild.name)
    return {"embed": embed}


class BoostsCog(commands.Cog, name="Server Boost Alerts"):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if before.premium_since is not None or after.premium_since is None:
            return
        guild = after.guild
        boosted_at = int(after.premium_since.timestamp())
        try:
            totals = await self.bot.db.record_boost_event(guild.id, after.id, boosted_at)
            settings = await self.bot.db.get_boost_settings(guild.id)
            if not settings.get("enabled") or not settings.get("channel_id"):
                return
            if not await self.bot.db.is_premium(guild.id):   # Premium feature; the boost itself is still recorded above
                return
            channel = guild.get_channel(int(settings["channel_id"]))
            if not isinstance(channel, discord.TextChannel):
                logger.warning("Boost alert channel missing for guild %s", guild.id)
                return
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages):
                logger.warning("Boost alert channel permissions missing for guild %s", guild.id)
                return

            language = await self.bot.db.get_language(guild.id, channel.id)
            message = compose(after, settings, language, int(totals.get("user_total") or 1))
            await channel.send(**message, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        except (discord.HTTPException, ValueError, TypeError):
            logger.exception("Could not publish boost notification for guild %s", guild.id)

    boost = app_commands.Group(name="boost", description="Configure server boost messages.",
                               default_permissions=discord.Permissions(manage_guild=True), guild_only=True)

    @boost.command(name="setup", description="Set up automatic server boost notifications.")
    @app_commands.describe(channel="Where boost notifications should be sent", style="Choose an embed or a simple message",
                           message="Optional template: {mention}, {user_total}, {server_total}, {level}, {emoji}",
                           emoji="Unicode or custom server emoji")
    @app_commands.choices(style=[app_commands.Choice(name="Embed card", value="embed"),
                                 app_commands.Choice(name="Simple message", value="message")])
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def setup_boost(self, interaction: discord.Interaction, channel: discord.TextChannel,
                          style: app_commands.Choice[str], message: str | None = None,
                          emoji: str = "✨") -> None:
        if not interaction.guild:
            return
        if not await self.bot.db.is_premium(interaction.guild.id):
            await interaction.response.send_message(embed=error_embed(
                "Premium funkció", "A boost üzenetek csak Premium szervereken érhetők el. Részletek: /premium"), ephemeral=True)
            return
        if not valid_emoji(emoji):
            await interaction.response.send_message("Please provide a valid Unicode or custom server emoji.", ephemeral=True)
            return
        perms = channel.permissions_for(interaction.guild.me)
        language = await self.bot.db.get_language(interaction.guild.id)
        if not (perms.view_channel and perms.send_messages):
            await interaction.response.send_message(_text(language, "setup_error"), ephemeral=True)
            return
        await self.bot.db.update_boost_settings(
            interaction.guild.id, enabled=1, channel_id=channel.id, style=style.value,
            message=(message or "")[:1500], emoji=emoji,
        )
        await interaction.response.send_message(_text(language, "configured", channel=channel.mention), ephemeral=True)

    @boost.command(name="disable", description="Turn off server boost notifications.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def disable_boost(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        await self.bot.db.update_boost_settings(interaction.guild.id, enabled=0)
        language = await self.bot.db.get_language(interaction.guild.id)
        await interaction.response.send_message(_text(language, "disabled"), ephemeral=True)

    @boost.command(name="status", description="Show the server boost notification settings.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def boost_status(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        settings = await self.bot.db.get_boost_settings(interaction.guild.id)
        channel = interaction.guild.get_channel(settings.get("channel_id")) if settings.get("channel_id") else None
        enabled = bool(settings.get("enabled")) and channel is not None
        status = "Bekapcsolva" if enabled else "Kikapcsolva"
        await interaction.response.send_message(f"**Boost értesítések:** {status}\n**Csatorna:** {channel.mention if channel else '-'}",
                                                ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(BoostsCog(bot))
