"""The shop of a server: items for coins, with a role, a stock and a limit per member. Used by /eco."""
from __future__ import annotations

import time
from typing import Any

import discord

from bot.services import economy as eco
from bot.services.role_panels import dangerous_permissions

MAX_ITEMS = 50
PROBLEMS = {   # Hungarian source texts, translated by the website and by the reply table
    "name": "Adj nevet a terméknek.", "price": "Az ár 1 és 1 000 000 000 között legyen.", "full": "Legfeljebb 50 termék lehet a boltban.",
    "role": "Ezt a rangot a bot nem tudja kiadni. Az a rang választható, amelyik a bot rangja alatt van.", "danger": "Moderátori jogot adó rang nem árulható a boltban.",
    "missing": "Ez a termék már nem létezik.",
}


class ShopError(ValueError):
    """``str(exc)`` is a ready Hungarian text from ``PROBLEMS``."""


def role_problem(guild: discord.Guild, role: discord.Role | None) -> str | None:
    """Coins must never buy moderation rights, whoever set up the shop."""
    if role is None or role.is_default() or role.managed or role >= guild.me.top_role:
        return "role"
    return "danger" if role.permissions.administrator or dangerous_permissions(role) else None


def _number(value: Any, low: int, high: int) -> int:
    try:
        return min(max(int(value), low), high)
    except (TypeError, ValueError):
        return low


async def items(db: Any, guild_id: int) -> list[dict[str, Any]]:
    return await db.fetch_all("SELECT s.*, (SELECT COUNT(*) FROM inventories i WHERE i.guild_id = s.guild_id AND i.item_id = s.id) AS sold FROM shop_items s WHERE s.guild_id = ? ORDER BY s.price, s.id", (guild_id,))


async def save(db: Any, guild: discord.Guild, body: dict[str, Any], item_id: int | None = None) -> int:
    name = " ".join(str(body.get("name") or "").split())[:80]
    price, rid = _number(body.get("price"), 0, 1_000_000_001), str(body.get("role_id") or "")
    if not name:
        raise ShopError(PROBLEMS["name"])
    if not 1 <= price <= 1_000_000_000:
        raise ShopError(PROBLEMS["price"])
    if rid:
        problem = role_problem(guild, guild.get_role(int(rid)) if rid.isdigit() else None)
        if problem:
            raise ShopError(PROBLEMS[problem])
    stock = body.get("stock")
    values = (name, price, int(rid) if rid else None, str(body.get("description") or "").strip()[:200], -1 if stock in (None, "", -1) else _number(stock, 0, 1_000_000), _number(body.get("max_each"), 0, 1000), int(body.get("active", True) is not False))
    if item_id is None:
        count = await db.fetch_one("SELECT COUNT(*) AS n FROM shop_items WHERE guild_id = ?", (guild.id,))
        if count["n"] >= MAX_ITEMS:
            raise ShopError(PROBLEMS["full"])
        return await db.execute("INSERT INTO shop_items (name, price, role_id, description, stock, max_each, active, guild_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*values, guild.id))
    if not await db.fetch_one("SELECT id FROM shop_items WHERE guild_id = ? AND id = ?", (guild.id, item_id)):
        raise ShopError(PROBLEMS["missing"])
    await db.execute("UPDATE shop_items SET name = ?, price = ?, role_id = ?, description = ?, stock = ?, max_each = ?, active = ? WHERE guild_id = ? AND id = ?", (*values, guild.id, item_id))
    return item_id


async def remove(db: Any, guild_id: int, item_id: int) -> None:
    await db.execute("DELETE FROM inventories WHERE guild_id = ? AND item_id = ?", (guild_id, item_id))
    await db.execute("DELETE FROM shop_items WHERE guild_id = ? AND id = ?", (guild_id, item_id))


async def buy(db: Any, guild_id: int, user_id: int, item_id: int) -> tuple[str, dict[str, Any] | None]:
    """("ok" | "missing" | "stock" | "limit" | "poor", item). Everything under one lock per server: the last piece is sold once."""
    async with eco.lock(guild_id, 0):
        item = await db.fetch_one("SELECT * FROM shop_items WHERE guild_id = ? AND id = ? AND active = 1", (guild_id, item_id))
        if item is None:
            return "missing", None
        if item["stock"] == 0:
            return "stock", item
        if item["max_each"]:
            have = await db.fetch_one("SELECT COUNT(*) AS n FROM inventories WHERE guild_id = ? AND user_id = ? AND item_id = ?", (guild_id, user_id, item_id))
            if have["n"] >= item["max_each"]:
                return "limit", item
        if not await db.spend(guild_id, user_id, item["price"]):
            return "poor", item
        if item["stock"] > 0:
            await db.execute("UPDATE shop_items SET stock = stock - 1 WHERE id = ? AND stock > 0", (item_id,))
        await db.execute("INSERT INTO inventories (guild_id, user_id, item_id, bought_at) VALUES (?, ?, ?, ?)", (guild_id, user_id, item_id, int(time.time())))
        return "ok", item
