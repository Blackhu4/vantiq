"""
Utility functions for embeds, time parsing, formatting, and string helpers.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any
import discord

from config import Config


def create_embed(
    title: str | None = None,
    description: str | None = None,
    color: int = Config.COLOR_PRIMARY,
    footer: str | None = None,
    author: discord.User | discord.Member | None = None,
    thumbnail: str | None = None,
    image: str | None = None,
    fields: list[tuple[str, str, bool]] | None = None,
    timestamp: bool = True,
) -> discord.Embed:
    """Build a standard, consistent Discord Embed."""
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
    )
    if timestamp:
        embed.timestamp = datetime.now(timezone.utc)

    if footer:
        embed.set_footer(text=footer)

    if author:
        embed.set_author(
            name=author.display_name,
            icon_url=author.display_avatar.url if author.display_avatar else None,
        )

    if thumbnail:
        embed.set_thumbnail(url=thumbnail)

    if image:
        embed.set_image(url=image)

    if fields:
        for name, value, inline in fields:
            embed.add_field(name=name, value=value, inline=inline)

    return embed


def success_embed(title: str, description: str, **kwargs: Any) -> discord.Embed:
    """Generate a consistent success embed (Green)."""
    return create_embed(
        title=f"✅ {title}",
        description=description,
        color=Config.COLOR_SUCCESS,
        **kwargs,
    )


def error_embed(title: str, description: str, **kwargs: Any) -> discord.Embed:
    """Generate a consistent error embed (Red)."""
    return create_embed(
        title=f"❌ {title}",
        description=description,
        color=Config.COLOR_ERROR,
        **kwargs,
    )


def warning_embed(title: str, description: str, **kwargs: Any) -> discord.Embed:
    """Generate a consistent warning embed (Yellow)."""
    return create_embed(
        title=f"⚠️ {title}",
        description=description,
        color=Config.COLOR_WARNING,
        **kwargs,
    )


def info_embed(title: str, description: str, **kwargs: Any) -> discord.Embed:
    """Generate a consistent information embed (Blue)."""
    return create_embed(
        title=f"ℹ️ {title}",
        description=description,
        color=Config.COLOR_INFO,
        **kwargs,
    )


async def change_rules(channel: Any, target: Any, reason: str | None = None, **change: bool | None) -> None:
    """Change only the named permissions of a role or member on a channel.

    ``channel.set_permissions(role, send_messages=False)`` would replace the whole rule: a hidden channel would become visible.
    """
    rules = channel.overwrites_for(target)
    rules.update(**change)
    await channel.set_permissions(target, overwrite=None if rules.is_empty() else rules, reason=reason)


def truncate(text: str, max_length: int = 1024, suffix: str = "...") -> str:
    """Safely truncate text to Discord field/embed length limits."""
    if not text:
        return ""
    if len(text) <= max_length:
        return text
    return text[: max_length - len(suffix)] + suffix


def parse_duration(duration_str: str) -> int | None:
    """
    Parse a duration string into seconds.
    Examples: '30s', '15m', '2h', '7d', '1w'
    Returns seconds as integer, or None if invalid.
    """
    duration_str = duration_str.strip().lower()
    pattern = r"^(\d+)([smhdw])$"
    match = re.match(pattern, duration_str)
    if not match:
        return None

    value, unit = match.groups()
    amount = int(value)
    multipliers = {
        "s": 1,
        "m": 60,
        "h": 3600,
        "d": 86400,
        "w": 604800,
    }
    return amount * multipliers.get(unit, 1)


def format_duration(seconds: int) -> str:
    """Format seconds into human-readable string (e.g. '2 óra 15 perc')."""
    if seconds <= 0:
        return "0 másodperc"

    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)

    parts: list[str] = []
    if days > 0:
        parts.append(f"{days} nap")
    if hours > 0:
        parts.append(f"{hours} óra")
    if minutes > 0:
        parts.append(f"{minutes} perc")
    if secs > 0 and not parts:
        parts.append(f"{secs} mp")

    return " ".join(parts) if parts else "0 mp"


def format_number(val: int | float) -> str:
    """Format integer with space as thousands separator (e.g. 12840 -> '12 840')."""
    try:
        int_val = int(val)
        return f"{int_val:,}".replace(",", " ")
    except (ValueError, TypeError):
        return str(val)


def format_time_hu(seconds: int, include_seconds: bool = False) -> str:
    """Format duration in Hungarian with unbounded hours (e.g. '32 óra 18 perc', '824 óra')."""
    if seconds <= 0:
        return "0 perc" if not include_seconds else "0 másodperc"

    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)

    parts: list[str] = []
    if hours > 0:
        parts.append(f"{format_number(hours)} óra")
    if minutes > 0:
        parts.append(f"{minutes} perc")
    if include_seconds and secs > 0 and not hours:
        parts.append(f"{secs} mp")

    if not parts:
        return f"{secs} mp" if include_seconds else "0 perc"
    return " ".join(parts)


def progress_bar(current: int, total: int, length: int = 10) -> str:
    """Generate a visual ASCII progress bar."""
    if total <= 0:
        return "░" * length + " 0%"
    progress = max(0.0, min(1.0, current / total))
    filled_length = int(round(length * progress))
    bar = "█" * filled_length + "░" * (length - filled_length)
    percent = int(round(progress * 100))
    return f"{bar} {percent}%"


def ping_ms(bot: Any) -> int | None:
    """The answer time of the gateway in ms, or None when nobody knows it yet.

    discord.py reports nan before the first heartbeat and infinity for a shard that is reconnecting. One such
    shard would spoil the average of all of them, so only shards with a real number count.
    """
    pairs = getattr(bot, "latencies", None)
    values = [p[1] for p in pairs] if isinstance(pairs, list) and pairs else [getattr(bot, "latency", None)]
    good = [v for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    return round(sum(good) / len(good) * 1000) if good else None
