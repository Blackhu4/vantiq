"""XP rules of a server: how much a message gives and what a level costs.

The values live in the extras document; the defaults are the bot's original fixed rules.
"""
from __future__ import annotations

from typing import Any

from bot.services import extras

KEYS = ("xp_min", "xp_max", "xp_cooldown", "voice_xp", "level_base", "level_linear", "level_quadratic")
DEFAULTS: dict[str, int] = {k: extras.DEFAULTS[k] for k in KEYS}


async def rules(db: Any, guild_id: int | None) -> dict[str, int]:
    stored = await extras.load(db, guild_id)
    return {k: int(stored[k]) for k in KEYS}


def xp_for_level(level: int, r: dict[str, int] = DEFAULTS) -> int:
    """XP needed to get from ``level`` to the next one (not a running total)."""
    return r["level_quadratic"] * level**2 + r["level_linear"] * level + r["level_base"]


def total_xp(level: int, r: dict[str, int] = DEFAULTS) -> int:
    """All XP needed to reach ``level`` starting from zero."""
    return sum(xp_for_level(n, r) for n in range(level))
