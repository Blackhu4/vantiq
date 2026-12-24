"""Keeps the autoboard messages up to date. They are set up on the dashboard (bot/dashboard/autoboard_api.py)."""
from __future__ import annotations

import logging
import time

from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.services import autoboard

logger = logging.getLogger("bot.autoboard")


class AutoboardCog(commands.Cog, name="Autoboard"):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.update.start()

    async def cog_unload(self) -> None:
        self.update.cancel()

    @tasks.loop(seconds=60)
    async def update(self) -> None:
        now = int(time.time())
        for board in await self.bot.db.list_autoboards():
            guild = self.bot.get_guild(board["guild_id"])
            if guild is None or not autoboard.due(board, now) or not autoboard.allowed(self.bot, board):
                continue
            try:
                await autoboard.refresh(self.bot, guild, board)
            except Exception:  # noqa: BLE001 - one board must not stop the others
                logger.exception("Autoboard frissítési hiba (guild=%d, tábla=%d)", guild.id, board["id"])

    @update.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(AutoboardCog(bot))
