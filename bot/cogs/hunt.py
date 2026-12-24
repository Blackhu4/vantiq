"""
OwO-style collecting: /eco explore meets 1-3 animals (some are rare); it costs nothing,
/eco zoo shows the collection with points, /eco sell turns a rarity into coins.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.i18n import t
from bot.services import economy as eco
from config import Config

COOLDOWN = 15.0
_rng = random.SystemRandom()

# rarity: (weight, sell price, zoo points, animals)
RARITIES: dict[str, tuple[int, int, int, list[str]]] = {
    "common": (6000, 1, 1, ["🐛", "🐌", "🐝", "🐞", "🦋"]),
    "uncommon": (2800, 3, 10, ["🐤", "🐭", "🐰", "🐸", "🐿️"]),
    "rare": (1000, 10, 20, ["🐮", "🐷", "🐔", "🐑", "🦊"]),
    "epic": (180, 250, 400, ["🐊", "🐢", "🦎", "🐍", "🦖"]),
    "mythic": (19, 3000, 1000, ["🦄", "🐉", "🦅", "🐲", "🦚"]),
    "legendary": (1, 25000, 2000, ["🌟", "👑", "💎", "🔥", "🌈"]),
}
RARITY_EMOJI = {"common": "⚪", "uncommon": "🟢", "rare": "🔵", "epic": "🟣", "mythic": "🟡", "legendary": "🔴"}
ANIMAL_RARITY = {a: r for r, (_, _, _, animals) in RARITIES.items() for a in animals}


def roll_animals(n: int) -> list[str]:
    names = list(RARITIES)
    picks = _rng.choices(names, weights=[RARITIES[r][0] for r in names], k=n)
    return [_rng.choice(RARITIES[r][3]) for r in picks]


class HuntCog(commands.Cog, name="Állatkert"):
    """OwO-szerű állatgyűjtés."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._last: dict[tuple[int, int], float] = {}
        self._locks: defaultdict[tuple[int, int], asyncio.Lock] = defaultdict(asyncio.Lock)  # no double-sell

    @app_commands.command(name="explore", description="🌿 Fedezd fel az erdőt, és gyűjts állatokat.")
    @app_commands.guild_only()
    async def explore(self, interaction: discord.Interaction) -> None:
        gid, uid = interaction.guild_id, interaction.user.id
        assert gid is not None
        lang = await self.bot.db.get_language(gid)
        wait = COOLDOWN - (time.monotonic() - self._last.get((gid, uid), 0))
        if wait > 0:
            await interaction.response.send_message(t(lang, "cooldown", s=f"{wait:.0f}"), ephemeral=True)
            return
        self._last[(gid, uid)] = time.monotonic()
        animals = roll_animals(_rng.choice((1, 1, 2, 2, 3)))
        await eco.progress(self.bot.db, gid, uid, "explore")
        await self.bot.db.executemany(
            "INSERT INTO zoo (guild_id, user_id, animal, count) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(guild_id, user_id, animal) DO UPDATE SET count = count + 1",
            [(gid, uid, a) for a in animals],
        )
        lines = " ".join(f"{RARITY_EMOJI[ANIMAL_RARITY[a]]}{a}" for a in animals)
        desc = f"{t(lang, 'hunt_caught', user=interaction.user.display_name)}\n## {lines}"
        e = discord.Embed(title=t(lang, "hunt_title"), description=desc, color=Config.COLOR_SUCCESS)
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="zoo", description="🦁 Az állatkerted.")
    @app_commands.guild_only()
    async def zoo(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        target = member or interaction.user
        lang = await self.bot.db.get_language(interaction.guild_id)
        rows = await self.bot.db.fetch_all(
            "SELECT animal, count FROM zoo WHERE guild_id = ? AND user_id = ? AND count > 0",
            (interaction.guild_id, target.id))
        owned = {r["animal"]: r["count"] for r in rows}
        e = discord.Embed(title=t(lang, "zoo_title", name=target.display_name), color=Config.COLOR_PRIMARY)
        if not owned:
            e.description = t(lang, "zoo_empty")
        points = 0
        for rarity, (_, _, pts, animals) in RARITIES.items():
            if not any(a in owned for a in animals):
                continue
            points += pts * sum(owned.get(a, 0) for a in animals)
            e.add_field(name=f"{RARITY_EMOJI[rarity]} {rarity.title()}", inline=False,
                        value="  ".join(f"{a}`{owned[a]}`" if a in owned else "❔" for a in animals))
        if owned:
            e.description = t(lang, "zoo_points", points=points)
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="sell", description="💰 Állatok eladása ritkaság szerint.")
    @app_commands.choices(rarity=[app_commands.Choice(name=f"{RARITY_EMOJI[r]} {r}", value=r) for r in RARITIES])
    @app_commands.guild_only()
    async def sell(self, interaction: discord.Interaction, rarity: app_commands.Choice[str]) -> None:
        gid, uid = interaction.guild_id, interaction.user.id
        lang = await self.bot.db.get_language(gid)
        _, price, _, animals = RARITIES[rarity.value]
        async with self._locks[(gid, uid)]:
            marks = ",".join("?" * len(animals))
            row = await self.bot.db.fetch_one(
                f"SELECT COALESCE(SUM(count), 0) AS n FROM zoo WHERE guild_id = ? AND user_id = ? AND animal IN ({marks})",
                (gid, uid, *animals))
            count = row["n"] if row else 0
            if not count:
                await interaction.response.send_message(t(lang, "sell_none"), ephemeral=True)
                return
            await self.bot.db.execute(
                f"UPDATE zoo SET count = 0 WHERE guild_id = ? AND user_id = ? AND animal IN ({marks})", (gid, uid, *animals))
            await self.bot.db.credit(gid, uid, count * price)
        await interaction.response.send_message(t(lang, "sell_done", count=count, amount=count * price))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(HuntCog(bot))
