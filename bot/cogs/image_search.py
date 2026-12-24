"""
Pinterest PFP képkereső: /search pfp style:<keresés>
A keresést a bot.services.image_search szolgáltatás végzi (cserélhető provider + cache).
"""

from __future__ import annotations

import asyncio
import io
import logging
import random

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import truncate
from bot.services.image_fetch import ImageFetcher
from bot.services.image_search import (
    DEFAULT_LIMIT,
    MAX_QUERY_LENGTH,
    ImageSearchError,
    ImageSearchService,
    ImageSearchTimeout,
    TTLCache,
    build_provider,
    is_explicit_query,
    normalize_query,
)
from config import Config

logger = logging.getLogger("bot.image_search")

USER_COOLDOWN = (1, 10.0)    # 1 keresés / 10 mp / felhasználó
GUILD_COOLDOWN = (6, 60.0)   # 6 keresés / perc / szerver
CACHE_TTL_SECONDS = 15 * 60
POOL_SIZE = 30  # ennyi találatot cache-elünk; minden futás véletlen 10-et mutat belőle
CACHE_MAX_ENTRIES = 256

MSG_NSFW = "❌ Ez a funkció profilképek keresésére szolgál, explicit / NSFW tartalmat nem keres."
MSG_EMPTY_QUERY = "❌ Adj meg egy értelmes stílust, pl. `anime pfp` vagy `blue aesthetic`."
MSG_UNAVAILABLE = "⚠️ A képkereső szolgáltatás jelenleg nem elérhető. Próbáld újra később."
MSG_TIMEOUT = "⚠️ A Pinterest keresés túl sokáig tartott."
MSG_NO_IMAGE = "⚠️ A találatok képeit most nem sikerült letölteni. Próbáld újra később."


def _guild_bucket(interaction: discord.Interaction) -> tuple[str, int]:
    # DM-ben nincs szerver: ott a felhasználó saját keretét használjuk
    if interaction.guild_id:
        return ("guild", interaction.guild_id)
    return ("dm", interaction.user.id)


def _display(text: str) -> str:
    return discord.utils.escape_markdown(discord.utils.escape_mentions(truncate(text, MAX_QUERY_LENGTH)))


class ImageSearchCog(commands.Cog, name="Képkereső"):
    """Pinterest profilkép keresés lapozható találatokkal."""

    get_group = app_commands.Group(name="search", description="Képek és tartalmak keresése.")

    def __init__(
        self,
        bot: CommunityBot,
        service: ImageSearchService | None = None,
        fetcher: ImageFetcher | None = None,
    ) -> None:
        self.bot = bot
        # A képeket a bot tölti le és csatolmányként küldi (Meowcord nem jelenít meg külső embed képet)
        self.fetcher = fetcher or ImageFetcher()
        self.service = service or ImageSearchService(
            build_provider(
                Config.IMAGE_SEARCH_PROVIDER,
                Config.IMAGE_SEARCH_API_KEY,
                lambda: self.bot.session,
            ),
            TTLCache(max_size=CACHE_MAX_ENTRIES, ttl=CACHE_TTL_SECONDS),
        )

    async def cog_load(self) -> None:
        provider = self.service.provider
        reason = getattr(provider, "reason", None)
        if reason:
            logger.warning("Pinterest képkereső kikapcsolva: %s", reason)
        else:
            logger.info("Pinterest képkereső provider: %s", provider.name)

    async def cog_unload(self) -> None:
        await self.fetcher.close()

    @get_group.command(name="pfp", description="Pinterest profilkép (PFP) keresése stílus alapján.")
    @app_commands.describe(style="A keresett stílus, pl. anime pfp, catboy pfp, blue aesthetic")
    # A checkek alulról felfelé futnak: előbb a felhasználói limit, így egy cooldownon
    # lévő felhasználó próbálkozása nem fogyasztja a szerver keretét.
    @app_commands.checks.cooldown(*GUILD_COOLDOWN, key=_guild_bucket)
    @app_commands.checks.cooldown(*USER_COOLDOWN, key=lambda i: i.user.id)
    async def pfp(
        self,
        interaction: discord.Interaction,
        style: app_commands.Range[str, 1, MAX_QUERY_LENGTH],
    ) -> None:
        await self._get(interaction, style, "pfp")

    @get_group.command(name="banner", description="Pinterest banner keresése stílus alapján.")
    @app_commands.describe(style="A keresett stílus, pl. anime banner, dark aesthetic, cat")
    @app_commands.checks.cooldown(*GUILD_COOLDOWN, key=_guild_bucket)
    @app_commands.checks.cooldown(*USER_COOLDOWN, key=lambda i: i.user.id)
    async def banner(
        self,
        interaction: discord.Interaction,
        style: app_commands.Range[str, 1, MAX_QUERY_LENGTH],
    ) -> None:
        await self._get(interaction, style, "banner")

    async def _get(self, interaction: discord.Interaction, style: str, keyword: str) -> None:
        if is_explicit_query(style):
            await interaction.response.send_message(MSG_NSFW, ephemeral=True)
            return

        query = normalize_query(style, keyword)
        if not query:
            await interaction.response.send_message(MSG_EMPTY_QUERY, ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        no_mentions = discord.AllowedMentions.none()

        try:
            result = await self.service.search(query, POOL_SIZE)
        except ImageSearchTimeout:
            logger.warning("Pinterest keresés időtúllépés (query=%r)", query, exc_info=True)
            await interaction.followup.send(MSG_TIMEOUT, allowed_mentions=no_mentions)
            return
        except ImageSearchError:
            logger.error("Pinterest keresés provider hiba (query=%r)", query, exc_info=True)
            await interaction.followup.send(MSG_UNAVAILABLE, allowed_mentions=no_mentions)
            return
        except Exception:
            logger.exception("Váratlan hiba a Pinterest keresés közben (query=%r)", query)
            await interaction.followup.send(MSG_UNAVAILABLE, allowed_mentions=no_mentions)
            return

        logger.info(
            "Pinterest keresés: %r -> %d találat (%s) | user=%s guild=%s",
            query, len(result.images), "cache" if result.cached else self.service.provider.name,
            interaction.user.id, interaction.guild_id,
        )

        if not result.images:
            await interaction.followup.send(
                f"❌ Nem találtam megfelelő Pinterest képet erre:\n**{_display(style)}**",
                allowed_mentions=no_mentions,
            )
            return

        # Heist-stílus: egy üzenet, a képek sima csatolmányként (Meowcord csak így jeleníti meg)
        picks = random.sample(result.images, min(DEFAULT_LIMIT, len(result.images)))
        downloads = await asyncio.gather(*(self.fetcher.fetch(image) for image in picks))
        files = [
            discord.File(io.BytesIO(image.data), filename=f"{keyword}_{n}.{image.extension}")
            for n, image in enumerate((d for d in downloads if d is not None), 1)
        ]
        if not files:
            await interaction.followup.send(MSG_NO_IMAGE, allowed_mentions=no_mentions)
            return
        await interaction.followup.send(
            f"**{_display(query)}** ({len(files)} kép a {len(result.images)} találatból)",
            files=files,
            allowed_mentions=no_mentions,
        )


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ImageSearchCog(bot))
