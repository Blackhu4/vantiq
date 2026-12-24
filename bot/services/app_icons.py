"""Vantiq's own icons inside Discord messages, as emojis that belong to the application (up to 2000, no server needed).

The pictures in ``bot/resources/icons`` are uploaded once after the start. Until then, and wherever Discord refuses them,
``icon()`` returns an ordinary emoji, so no message ever waits for them.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import discord

from config import Config

logger = logging.getLogger("bot.icons")
FOLDER = Path(__file__).resolve().parent.parent / "resources" / "icons"
PREFIX = "vq1_"   # raise the number when the pictures change
FALLBACK = {
    "settings": "⚙️", "gavel": "🔨", "shield2": "🛡️", "archive": "🗄️", "tag2": "🏷️", "ticket": "🎫", "bell": "🔔", "party": "🎉", "trophy": "🏆", "coins": "🪙",
    "dices": "🎲", "smile": "😄", "heart": "💜", "music2": "🎵", "image2": "🖼️", "mic2": "🎙️", "game": "🎮", "build": "🔧", "info": "ℹ️", "crown2": "👑",
    "home": "🏠", "lock": "🔒", "star2": "⭐", "help": "❓", "back": "◀️", "forward": "▶️", "globe": "🌐", "message": "💬", "bolt": "⚡", "timer": "⏱️",
    "users": "👥", "dns": "🖥️", "pulse2": "📶", "link": "🔗", "database": "🗃️", "chart": "📊", "code": "⌨️", "bank": "🏦",
}
_known: dict[str, discord.Emoji] = {}


def icon(name: str) -> str:
    """For message text."""
    emoji = _known.get(name)
    return str(emoji) if emoji else FALLBACK.get(name, "")


def button(name: str) -> Any:
    """For buttons and menus."""
    return _known.get(name) or FALLBACK.get(name)


async def load(bot: Any) -> int:
    """Find the uploaded icons and add the missing ones. Returns how many can be used."""
    if Config.is_custom_instance():
        return 0
    try:
        have = {e.name: e for e in await bot.fetch_application_emojis()}
    except (discord.HTTPException, discord.DiscordException) as exc:
        logger.info("Az alkalmazás emojijai nem érhetők el, marad a sima emoji: %s", exc)
        return 0
    for name in FALLBACK:
        emoji = have.get(PREFIX + name)
        path = FOLDER / f"{name}.png"
        if emoji is None and path.is_file():
            try:
                emoji = await bot.create_application_emoji(name=PREFIX + name, image=path.read_bytes())
                await asyncio.sleep(1)   # far from the rate limit
            except discord.HTTPException as exc:
                logger.warning("Ikon feltöltése sikertelen (%s): %s", name, exc)
                break
        if emoji is not None:
            _known[name] = emoji
    return len(_known)
