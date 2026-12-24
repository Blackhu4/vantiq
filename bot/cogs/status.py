"""
Status monitor behind the public /status page: one sample a minute, stored per day and component.

A stopped process can't report itself, so on start the minutes since the last sample are booked as downtime.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.services import presence
from config import Config

logger = logging.getLogger("bot.status")
KEEP_DAYS = 120


class StatusCog(commands.Cog, name="Állapotfigyelő"):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.latest: dict[str, bool] = {}
        self._booked_gap = False

    async def cog_load(self) -> None:
        self.sample.start()
        self.activity.start()

    async def cog_unload(self) -> None:
        self.sample.cancel()
        self.activity.cancel()

    async def _last(self) -> int:
        row = await self.bot.db.fetch_one("SELECT ok FROM status_days WHERE day = '-' AND component = '_last'")
        return int(row["ok"]) if row else 0

    async def book_gap(self, now: int) -> int:
        """Count the minutes the bot was not running. Returns the booked minutes."""
        last = await self._last()
        missed = (now - last) // 60 - 1 if last else 0
        if missed < 2:
            return 0
        per_day: dict[str, int] = {}
        for i in range(min(missed, KEEP_DAYS * 1440)):
            day = datetime.fromtimestamp(last + (i + 1) * 60, timezone.utc).date().isoformat()
            per_day[day] = per_day.get(day, 0) + 1
        for day, minutes in per_day.items():
            for component in ("gateway", "website"):
                await self.bot.db.execute(
                    "INSERT INTO status_days (day, component, ok, total) VALUES (?, ?, 0, ?) "
                    "ON CONFLICT(day, component) DO UPDATE SET total = total + excluded.total", (day, component, minutes))
        return missed

    async def check(self) -> dict[str, bool]:
        shards = getattr(self.bot, "shards", None)
        shards = shards if isinstance(shards, dict) else {}
        gateway = self.bot.is_ready() and not any(s.is_closed() for s in shards.values())
        try:
            await asyncio.wait_for(self.bot.db.fetch_one("SELECT 1 AS ok"), 3)
            database = True
        except Exception:  # noqa: BLE001
            database = False
        return {"gateway": bool(gateway), "database": database, "website": Config.DASHBOARD_ENABLED}

    @tasks.loop(minutes=1)
    async def sample(self) -> None:
        try:
            now = int(time.time())
            if not self._booked_gap:
                self._booked_gap = True
                await self.book_gap(now)
            self.latest = await self.check()
            day = datetime.now(timezone.utc).date().isoformat()
            for component, ok in self.latest.items():
                await self.bot.db.add_status_sample(day, component, ok)
            await self.bot.db.execute("INSERT INTO status_days (day, component, ok, total) VALUES ('-', '_last', ?, 0) "
                                      "ON CONFLICT(day, component) DO UPDATE SET ok = excluded.ok", (now,))
        except Exception:
            logger.exception("Állapot mintavétel hiba")

    @tasks.loop(minutes=5)
    async def activity(self) -> None:
        """Keeps {servers} and the other numbers of the activity text up to date."""
        try:
            await presence.apply(self.bot)
        except Exception:  # noqa: BLE001 - a closed connection; the next round tries again
            logger.debug("Az állapotszöveg most nem frissíthető", exc_info=True)

    @activity.before_loop
    @sample.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()   # a normal start-up is not an outage
        except RuntimeError:
            pass

    @commands.Cog.listener()
    async def on_shard_disconnect(self, shard_id: int) -> None:
        logger.warning("Shard #%s lekapcsolódott a Discordról.", shard_id)

    @commands.Cog.listener()
    async def on_shard_connect(self, shard_id: int) -> None:
        if not hasattr(self.bot, "shard_connected"):
            self.bot.shard_connected = {}
        self.bot.shard_connected[shard_id] = time.monotonic()

    @commands.Cog.listener()
    async def on_shard_ready(self, shard_id: int) -> None:
        logger.info("Shard #%s készen áll.", shard_id)
        if self.bot.is_ready():   # a shard that logged in again has lost the activity text
            await presence.apply(self.bot, force=True)

    @commands.Cog.listener()
    async def on_shard_resumed(self, shard_id: int) -> None:
        logger.info("Shard #%s visszatért.", shard_id)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(StatusCog(bot))
