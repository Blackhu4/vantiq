"""
Starboard: messages that collect enough ⭐ reactions get reposted to a "best of" channel.

/starboard setup <channel> [threshold] [emoji]
/starboard disable

"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import defaultdict
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import error_embed, success_embed

logger = logging.getLogger("bot.starboard")

STAR_COLOR = 0xF1C40F
_CUSTOM_EMOJI = re.compile(r"^<a?:[A-Za-z0-9_]{2,32}:\d{15,22}>$")
_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def valid_emoji(value: str) -> bool:
    value = (value or "").strip()
    if not value or len(value) > 64:
        return False
    if _CUSTOM_EMOJI.match(value):
        return True
    # a unicode emoji: no letters/digits/spaces/markup, at most a few code points (flags, ZWJ sequences)
    return len(value) <= 12 and not re.search(r"[\sA-Za-z0-9<>@#:`*_~|]", value)


def ignored_ids(settings: dict[str, Any]) -> set[int]:
    try:
        return {int(x) for x in json.loads(settings.get("ignored_channels") or "[]")}
    except (ValueError, TypeError):
        return set()


def star_embed(message: discord.Message) -> discord.Embed:
    embed = discord.Embed(description=(message.content or "")[:3800] or None, color=STAR_COLOR,
                          timestamp=message.created_at)
    author = message.author
    embed.set_author(name=getattr(author, "display_name", str(author)),
                     icon_url=author.display_avatar.url if getattr(author, "display_avatar", None) else None)
    image = next((a.url for a in message.attachments
                  if (a.content_type or "").startswith("image/") or a.filename.lower().endswith(_IMAGE_EXT)), None)
    if image is None:
        for e in message.embeds:
            url = (e.image and e.image.url) or (e.thumbnail and e.thumbnail.url)
            if url:
                image = url
                break
    if image:
        embed.set_image(url=image)
    others = [a for a in message.attachments if a.url != image]
    if others:
        embed.add_field(name="📎", value="\n".join(f"[{a.filename[:60]}]({a.url})" for a in others[:5]), inline=False)
    embed.set_footer(text=f"#{getattr(message.channel, 'name', '?')}")
    return embed


def star_content(emoji: str, count: int, message: discord.Message) -> str:
    return f"{emoji} **{count}** · {message.channel.mention}"


class StarboardCog(commands.Cog, name="Starboard"):
    """Kiemelt üzenetek csatornája csillag reakciók alapján."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    # ------------------------------------------------------------------ events
    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await self._process(payload)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self._process(payload)

    async def _count(self, message: discord.Message, emoji: str, allow_self: bool) -> int:
        reaction = next((r for r in message.reactions if str(r.emoji) == emoji), None)
        if reaction is None:
            return 0
        count = reaction.count
        if not allow_self and count:
            try:
                async for user in reaction.users(limit=100):
                    if user.id == message.author.id:
                        count -= 1
                        break
            except discord.HTTPException:
                pass
        return max(count, 0)

    async def _process(self, payload: discord.RawReactionActionEvent) -> None:
        if not payload.guild_id:
            return
        try:
            settings = await self.bot.db.get_starboard_settings(payload.guild_id)
        except Exception:  # noqa: BLE001 - DB not ready during shutdown
            return
        emoji = settings.get("emoji") or "⭐"
        if not settings.get("enabled") or not settings.get("channel_id") or str(payload.emoji) != emoji:
            return
        if payload.channel_id == settings["channel_id"] or payload.channel_id in ignored_ids(settings):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        board = guild.get_channel(int(settings["channel_id"]))
        source = guild.get_channel_or_thread(payload.channel_id)
        if not isinstance(board, discord.TextChannel) or source is None:
            return
        if getattr(source, "is_nsfw", lambda: False)() and not board.is_nsfw():
            return  # never leak NSFW content into a normal channel

        if len(self._locks) > 500:  # forget idle locks now and then so the dict cannot grow forever
            for key in [k for k, v in self._locks.items() if not v.locked()]:
                del self._locks[key]
        async with self._locks[payload.message_id]:
            await self._update(guild, board, source, payload.message_id, settings, emoji)

    async def _update(self, guild: discord.Guild, board: discord.TextChannel, source: Any, message_id: int,
                      settings: dict[str, Any], emoji: str) -> None:
        try:
            message = await source.fetch_message(message_id)
        except discord.HTTPException:
            return
        count = await self._count(message, emoji, bool(settings.get("allow_self")))
        post = await self.bot.db.get_starboard_post(guild.id, message.id)
        threshold = max(1, int(settings.get("threshold") or 3))
        if not post or not post.get("star_message_id"):
            if count < threshold:
                return
            me = guild.me
            perms = board.permissions_for(me) if me else None
            if not perms or not (perms.send_messages and perms.embed_links):
                logger.warning("Starboard: nincs jog a csatornához (guild=%s)", guild.id)
                return
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Ugrás az üzenethez", url=message.jump_url, emoji="↗️"))
            try:
                star = await board.send(content=star_content(emoji, count, message), embed=star_embed(message),
                                        view=view, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                logger.warning("Starboard kiírás sikertelen (guild=%s): %s", guild.id, exc)
                return
            await self.bot.db.save_starboard_post(guild.id, message.id, source.id, message.author.id, star.id, count)
            return
        # already on the board: keep the count up to date
        try:
            star = await board.fetch_message(int(post["star_message_id"]))
            await star.edit(content=star_content(emoji, count, message))
        except discord.NotFound:
            await self.bot.db.delete_starboard_post(guild.id, message.id)  # deleted by staff: allow a repost
            return
        except discord.HTTPException:
            pass
        await self.bot.db.save_starboard_post(guild.id, message.id, source.id, message.author.id,
                                              int(post["star_message_id"]), count)

    # ------------------------------------------------------------------ commands
    starboard = app_commands.Group(name="starboard", description="Kiemelt üzenetek (csillag reakciók)",
                                   guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    @starboard.command(name="setup", description="Starboard bekapcsolása: ide kerülnek a sok csillagot kapott üzenetek.")
    @app_commands.describe(channel="Kiemelt üzenetek csatornája", threshold="Ennyi reakció kell (alap: 3)",
                           emoji="Melyik reakció számít (alap: ⭐)")
    async def starboard_setup(self, interaction: discord.Interaction, channel: discord.TextChannel,
                              threshold: app_commands.Range[int, 1, 100] = 3, emoji: str = "⭐") -> None:
        hu = await self.bot.db.get_language(interaction.guild_id) == "hu"
        perms = getattr(interaction.user, "guild_permissions", None)
        if not perms or not (perms.manage_guild or perms.administrator):
            await interaction.response.send_message(embed=error_embed(
                "Nincs jogosultság" if hu else "Missing permission",
                "Szerver kezelése jogosultság kell." if hu else "You need the Manage Server permission."), ephemeral=True)
            return
        emoji = emoji.strip()
        if not valid_emoji(emoji):
            await interaction.response.send_message(embed=error_embed(
                "Hibás emoji" if hu else "Invalid emoji",
                "Egyetlen emojit adj meg, pl. ⭐ vagy 🔥." if hu else "Give a single emoji, e.g. ⭐ or 🔥."), ephemeral=True)
            return
        me = interaction.guild.me
        p = channel.permissions_for(me)
        if not (p.view_channel and p.send_messages and p.embed_links):
            await interaction.response.send_message(embed=error_embed(
                "Nem használható csatorna" if hu else "Unusable channel",
                "A botnak kell: Csatorna megtekintése, Üzenetküldés, Linkek beágyazása." if hu
                else "The bot needs View Channel, Send Messages and Embed Links there."), ephemeral=True)
            return
        await self.bot.db.update_starboard_settings(interaction.guild_id, enabled=1, channel_id=channel.id,
                                                    threshold=int(threshold), emoji=emoji)
        await interaction.response.send_message(embed=success_embed(
            "Starboard bekapcsolva" if hu else "Starboard enabled",
            (f"Ha egy üzenet **{threshold}** {emoji} reakciót kap, bekerül ide: {channel.mention}" if hu
             else f"Messages with **{threshold}** {emoji} reactions are posted to {channel.mention}")))

    @starboard.command(name="disable", description="Starboard kikapcsolása.")
    async def starboard_disable(self, interaction: discord.Interaction) -> None:
        hu = await self.bot.db.get_language(interaction.guild_id) == "hu"
        perms = getattr(interaction.user, "guild_permissions", None)
        if not perms or not (perms.manage_guild or perms.administrator):
            await interaction.response.send_message(embed=error_embed(
                "Nincs jogosultság" if hu else "Missing permission",
                "Szerver kezelése jogosultság kell." if hu else "You need the Manage Server permission."), ephemeral=True)
            return
        await self.bot.db.update_starboard_settings(interaction.guild_id, enabled=0)
        await interaction.response.send_message(embed=success_embed(
            "Kikapcsolva" if hu else "Disabled", "A starboard ki van kapcsolva." if hu else "Starboard is off."))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(StarboardCog(bot))
