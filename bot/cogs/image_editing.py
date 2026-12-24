"""Localized /media editing commands; all CPU work runs through MediaWorker."""

from __future__ import annotations

import io
import inspect
import logging
import re
from functools import partial

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.i18n import command_description, t
from bot.image.caption import MAX_CAPTION_LENGTH, caption_job
from bot.image.effects import effect_job
from bot.image.errors import MediaError, NoTextError
from bot.image.fonts import FONTS
from bot.image.media import MediaResolver
from bot.image.processing import DEFAULT_LIMITS, MediaLimits, MediaWorker

logger = logging.getLogger("bot.image")

FONT_CHOICES = [app_commands.Choice(name=spec.label, value=spec.key) for spec in FONTS.available()][:25]

_USER_RE = re.compile(r"<@!?(\d+)>")
_ROLE_RE = re.compile(r"<@&(\d+)>")
_CHANNEL_RE = re.compile(r"<#(\d+)>")
_EMOJI_RE = re.compile(r"<a?:([A-Za-z0-9_]+):\d+>")


def clean_caption_text(text: str, guild: discord.Guild | None, lang: str = "en") -> str:
    """Mentionök és egyedi emojik olvasható szövegre (a képen nincs értelme a <@123> nyers alaknak)."""
    def user(m: re.Match[str]) -> str:
        member = guild.get_member(int(m.group(1))) if guild else None
        return f"@{member.display_name}" if member else f"@{t(lang, 'img_user')}"

    def role(m: re.Match[str]) -> str:
        r = guild.get_role(int(m.group(1))) if guild else None
        return f"@{r.name}" if r else f"@{t(lang, 'img_role')}"

    def channel(m: re.Match[str]) -> str:
        c = guild.get_channel(int(m.group(1))) if guild else None
        return f"#{c.name}" if c else f"#{t(lang, 'img_channel')}"

    text = _USER_RE.sub(user, text)
    text = _ROLE_RE.sub(role, text)
    text = _CHANNEL_RE.sub(channel, text)
    return _EMOJI_RE.sub(r":\1:", text)


def bot_can_attach(interaction: discord.Interaction) -> bool:
    """Spacebar nem mindig küld app_permissions-t, ezért ha lehet, a cache-ből számolunk."""
    guild, channel = interaction.guild, interaction.channel
    if guild is not None and guild.me is not None and isinstance(channel, discord.abc.GuildChannel):
        return channel.permissions_for(guild.me).attach_files
    if guild is None:
        return True  # DM
    return interaction.app_permissions.attach_files


async def send_error(interaction: discord.Interaction, message: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.response.send_message(message, ephemeral=True,
                                                    allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException as exc:
        logger.warning("Képszerkesztő hibaüzenet küldése sikertelen: %s", exc)


def _with_font_choices(func):  # type: ignore[no-untyped-def]
    # Only offer fonts that really exist on this deployment; no choices = free text with fallback.
    return app_commands.choices(font=FONT_CHOICES)(func) if FONT_CHOICES else func


def _command(group: app_commands.Group | None, name: str, **option_keys: str):
    """Keep metadata and per-command cooldowns consistent across the editing group."""
    def decorate(func):
        keys = {"image": "media_image_option", "link": "media_link_option", **option_keys}
        params = inspect.signature(func).parameters
        func = app_commands.describe(**{key: command_description(value) for key, value in keys.items()
                                        if key in params})(func)
        func = app_commands.checks.cooldown(1, 5.0, key=lambda i: i.user.id)(func)
        factory = group.command if group is not None else app_commands.command
        return factory(name=name, description=command_description(f"media_{name}_desc"))(func)
    return decorate


class ImageEditingCog(commands.Cog, name="Képszerkesztés"):
    """esmBot-szerű képszerkesztő parancsok."""

    media = app_commands.Group(name="media", description=command_description("media_desc"))

    def __init__(self, bot: CommunityBot, *, limits: MediaLimits = DEFAULT_LIMITS,
                 worker: MediaWorker | None = None, resolver: MediaResolver | None = None) -> None:
        self.bot = bot
        self.limits = limits
        self.worker = worker or MediaWorker(max_concurrent=2)
        self.resolver = resolver or MediaResolver(limits)
        self._running: set[int] = set()

    @_command(media, "caption", text="media_text_option", font="media_font_option", togif="media_togif_option")
    @_with_font_choices
    async def caption(
        self,
        interaction: discord.Interaction,
        text: app_commands.Range[str, 1, MAX_CAPTION_LENGTH],
        image: discord.Attachment | None = None,
        font: str | None = None,
        link: app_commands.Range[str, 1, 500] | None = None,
        togif: bool = False,
    ) -> None:
        await self.run_caption(interaction, text=text, image=image, font=font, link=link, togif=togif)

    @_command(media, "gif")
    async def gif(self, interaction: discord.Interaction, image: discord.Attachment) -> None:
        await self.run_media(interaction, "gif", image=image)

    @_command(None, "gif")
    async def gif_shortcut(self, interaction: discord.Interaction, image: discord.Attachment) -> None:
        await self.run_media(interaction, "gif", image=image)

    @_command(media, "blur", radius="media_radius_option")
    async def blur(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None,
                   radius: app_commands.Range[int, 1, 20] = 5) -> None:
        await self.run_media(interaction, "blur", image=image, link=link, radius=radius)

    @_command(media, "flip")
    async def flip(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "flip", image=image, link=link)

    @_command(media, "flop")
    async def flop(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "flop", image=image, link=link)

    @_command(media, "rotate", degrees="media_degrees_option")
    @app_commands.choices(degrees=[app_commands.Choice(name=f"{n}°", value=n) for n in (90, 180, 270)])
    async def rotate(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                     link: app_commands.Range[str, 1, 500] | None = None, degrees: int = 90) -> None:
        await self.run_media(interaction, "rotate", image=image, link=link, degrees=degrees)

    @_command(media, "grayscale")
    async def grayscale(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                        link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "grayscale", image=image, link=link)

    @_command(media, "invert")
    async def invert(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                     link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "invert", image=image, link=link)

    @_command(media, "pixelate", size="media_size_option")
    async def pixelate(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                       link: app_commands.Range[str, 1, 500] | None = None,
                       size: app_commands.Range[int, 2, 64] = 16) -> None:
        await self.run_media(interaction, "pixelate", image=image, link=link, size=size)

    @_command(media, "reverse")
    async def reverse(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                      link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "reverse", image=image, link=link)

    @_command(media, "speed", multiplier="media_multiplier_option")
    async def speed(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                    link: app_commands.Range[str, 1, 500] | None = None,
                    multiplier: app_commands.Range[float, 0.25, 4.0] = 2.0) -> None:
        await self.run_media(interaction, "speed", image=image, link=link, multiplier=multiplier)

    @_command(media, "slow")
    async def slow(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "slow", image=image, link=link)

    @_command(media, "spin")
    async def spin(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "spin", image=image, link=link)

    @_command(media, "stretch", factor="media_factor_option", vertical="media_vertical_option")
    async def stretch(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                      link: app_commands.Range[str, 1, 500] | None = None,
                      factor: app_commands.Range[float, 1.0, 3.0] = 2.0, vertical: bool = False) -> None:
        await self.run_media(interaction, "stretch", image=image, link=link, factor=factor, vertical=vertical)

    @_command(media, "sepia")
    async def sepia(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                    link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "sepia", image=image, link=link)

    @_command(media, "sharpen")
    async def sharpen(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                      link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "sharpen", image=image, link=link)

    @_command(media, "circle")
    async def circle(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                     link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "circle", image=image, link=link)

    @_command(media, "crop")
    async def crop(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "crop", image=image, link=link)

    @_command(media, "jpeg", quality="media_quality_option")
    async def jpeg(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                   link: app_commands.Range[str, 1, 500] | None = None,
                   quality: app_commands.Range[int, 1, 95] = 10) -> None:
        await self.run_media(interaction, "jpeg", image=image, link=link, quality=quality)

    @_command(media, "freeze", frame="media_frame_option")
    async def freeze(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                     link: app_commands.Range[str, 1, 500] | None = None,
                     frame: app_commands.Range[int, 1, 150] | None = None) -> None:
        await self.run_media(interaction, "freeze", image=image, link=link, frame=frame)

    @_command(media, "unfreeze")
    async def unfreeze(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                       link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "unfreeze", image=image, link=link)

    @_command(media, "bounce")
    async def bounce(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                     link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "bounce", image=image, link=link)

    @_command(media, "squish")
    async def squish(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                     link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "squish", image=image, link=link)

    @_command(media, "slide")
    async def slide(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                    link: app_commands.Range[str, 1, 500] | None = None) -> None:
        await self.run_media(interaction, "slide", image=image, link=link)

    @_command(media, "hue", degrees="media_hue_option")
    async def hue(self, interaction: discord.Interaction, image: discord.Attachment | None = None,
                  link: app_commands.Range[str, 1, 500] | None = None,
                  degrees: app_commands.Range[int, 0, 360] = 90) -> None:
        await self.run_media(interaction, "hue", image=image, link=link, degrees=degrees)

    async def run_caption(self, interaction: discord.Interaction, *, text: str | None,
                          image: discord.Attachment | None, font: str | None, link: str | None,
                          togif: bool = False) -> None:
        await self.run_media(interaction, "caption", image=image, link=link, text=text, font=font, togif=togif)

    async def run_media(self, interaction: discord.Interaction, effect: str, *,
                        image: discord.Attachment | None = None, link: str | None = None, **options) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        user_id = interaction.user.id
        if user_id in self._running:
            await send_error(interaction, t(lang, "img_running"))
            return
        if not bot_can_attach(interaction):
            await send_error(interaction, t(lang, "img_no_attach"))
            return
        try:
            if effect == "caption":
                text = clean_caption_text(options.get("text") or "", interaction.guild, lang).strip()
                if not text:
                    raise NoTextError()
                job = partial(caption_job, togif=options.get("togif", False))
                args = (text, FONTS.resolve(options.get("font")))
            else:
                job, args = effect_job, (effect, options)
            self.resolver.precheck(attachment=image, url=link)
        except MediaError as exc:
            await send_error(interaction, self.error_message(lang, exc))
            return

        self._running.add(user_id)
        try:
            await interaction.response.defer(thinking=True)
            media = await self.resolver.resolve(attachment=image, url=link)
            data, ext = await self.worker.run(job, media.data, *args, self.limits, timeout=self.limits.timeout)
            await interaction.followup.send(file=discord.File(io.BytesIO(data), filename=f"{effect}.{ext}"),
                                            allowed_mentions=discord.AllowedMentions.none())
            logger.info("/media %s: %s -> %s (%d bytes) | user=%s guild=%s",
                        effect, media.mime, ext, len(data), user_id, interaction.guild_id)
        except MediaError as exc:
            logger.info("/media %s rejected (%s): %s | user=%s", effect, type(exc).__name__, exc.detail, user_id)
            await send_error(interaction, self.error_message(lang, exc))
        except Exception:
            logger.exception("/media %s unexpected error | user=%s guild=%s", effect, user_id, interaction.guild_id)
            await send_error(interaction, t(lang, "img_generic_err"))
        finally:
            self._running.discard(user_id)

    def error_message(self, lang: str, error: MediaError) -> str:
        return t(lang, error.message_key, max=self.limits.max_frames,
                 mb=self.limits.max_input_bytes // (1024 * 1024), side=self.limits.max_side)

    async def cog_app_command_error(self, interaction: discord.Interaction,
                                    error: app_commands.AppCommandError) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if isinstance(error, app_commands.CommandOnCooldown):
            await send_error(interaction, t(lang, "cooldown", s=round(error.retry_after, 1)))
        else:
            logger.error("Media command error: %s", error, exc_info=error)
            await send_error(interaction, t(lang, "img_generic_err"))
        interaction.extras["error_handled"] = True


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ImageEditingCog(bot))
