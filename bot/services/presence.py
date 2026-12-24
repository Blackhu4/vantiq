"""The activity text under the bot's name, with live numbers such as {servers}."""
from __future__ import annotations

import logging
from typing import Any

import discord

from bot.core.command_catalog import catalog
from bot.core.utils import ping_ms
from config import Config

logger = logging.getLogger("bot.presence")
ACTIVITIES = ("watching", "playing", "listening", "competing")
DEFAULT = {"type": "watching", "text": "/help"}
LIMIT = 128
VARIABLES = ("servers", "members", "shards", "shards_online", "commands", "ping", "version")


def values(bot: Any) -> dict[str, str]:
    shards = getattr(bot, "shards", None)
    shards = shards if isinstance(shards, dict) else {}
    ping = ping_ms(bot) or 0
    return {
        "servers": f"{len(bot.guilds):,}",
        "members": f"{sum(g.member_count or 0 for g in bot.guilds):,}",
        "shards": str(len(shards) or 1),
        "shards_online": str(sum(not s.is_closed() for s in shards.values()) if shards else int(bot.is_ready())),
        "commands": str(sum(not item.get("group") for item in catalog(bot.tree))),
        "ping": f"{ping:.0f}",
        "version": Config.BOT_VERSION,
    }


def render(bot: Any, text: str) -> str:
    """Unknown {words} stay as they are."""
    if "{" in text:
        for name, value in values(bot).items():
            text = text.replace("{" + name + "}", value)
    return text[:LIMIT]


async def saved(bot: Any) -> dict[str, str]:
    data = await bot.db.get_state("presence") or {}
    return {"type": data["type"] if data.get("type") in ACTIVITIES else DEFAULT["type"], "text": data.get("text") or DEFAULT["text"]}


async def apply(bot: Any, force: bool = False) -> None:
    """Sends the activity to Discord, but only when the text changed or ``force`` is set."""
    data = await saved(bot)
    now = (data["type"], render(bot, data["text"]))
    if not force and getattr(bot, "_presence_now", None) == now:
        return
    await bot.change_presence(status=discord.Status.online, activity=discord.Activity(type=getattr(discord.ActivityType, now[0]), name=now[1]))
    bot._presence_now = now
