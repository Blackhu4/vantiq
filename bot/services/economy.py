"""Rules of the economy that need more than a balance: bank levels, streaks, quests, businesses and cooldowns.

Everything besides the balance itself is one small JSON per member (``eco_state``). ``change()`` reads, edits and saves it
under a lock, so two quick clicks can never pay twice.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import json
import random
import time
from collections.abc import AsyncIterator
from typing import Any
from weakref import WeakValueDictionary

BANK_BASE, BANK_TOP = 5_000, 12
COOLDOWNS = {"weekly": 7 * 86400, "monthly": 30 * 86400, "busk": 300, "prank": 2 * 3600, "pranked": 3600}
STREAK_BONUS, STREAK_TOP = 25, 14

# key: (icon emoji, price, income per hour, names en / hu / de / ja)
BUSINESSES: dict[str, tuple[str, int, int, tuple[str, str, str, str]]] = {
    "lemonade": ("🍋", 2_000, 25, ("Lemonade stand", "Limonádés stand", "Limonadenstand", "レモネードスタンド")),
    "bakery": ("🥐", 10_000, 110, ("Bakery", "Pékség", "Bäckerei", "ベーカリー")),
    "gaming": ("🕹️", 35_000, 340, ("Gaming café", "Gamer kávézó", "Gaming-Café", "ゲームカフェ")),
    "mine": ("⛏️", 100_000, 880, ("Diamond mine", "Gyémántbánya", "Diamantmine", "ダイヤモンド鉱山")),
    "studio": ("🎬", 300_000, 2_400, ("Film studio", "Filmstúdió", "Filmstudio", "映画スタジオ")),
    "rocket": ("🚀", 1_000_000, 7_200, ("Rocket company", "Rakétagyár", "Raketenfirma", "ロケット会社")),
}
BUSINESS_TOP, STORE_HOURS = 10, 24
# kind: (possible goals, coins for one step)
QUESTS: dict[str, tuple[tuple[int, ...], int]] = {"work": ((1, 2, 3), 90), "arcade": ((3, 5, 10), 25), "explore": ((3, 5, 8), 40), "daily": ((1,), 80), "games": ((1, 2, 3), 80), "bank": ((1,), 60)}

_rng = random.SystemRandom()
_locks: WeakValueDictionary[tuple[int, int], asyncio.Lock] = WeakValueDictionary()


def lock(guild_id: int, user_id: int) -> asyncio.Lock:
    found = _locks.get((guild_id, user_id))
    if found is None:
        found = _locks[(guild_id, user_id)] = asyncio.Lock()
    return found


async def state(db: Any, guild_id: int, user_id: int) -> dict[str, Any]:
    row = await db.fetch_one("SELECT data FROM eco_state WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
    try:
        data = json.loads(row["data"]) if row else {}
    except (TypeError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


@contextlib.asynccontextmanager
async def change(db: Any, guild_id: int, user_id: int) -> AsyncIterator[dict[str, Any]]:
    """``async with change(...) as data:`` - what is in ``data`` afterwards is saved, unless the block raised."""
    async with lock(guild_id, user_id):
        data = await state(db, guild_id, user_id)
        before = json.dumps(data, sort_keys=True)
        yield data
        after = json.dumps(data, sort_keys=True)
        if after != before:
            await db.execute("INSERT INTO eco_state (guild_id, user_id, data) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET data = excluded.data", (guild_id, user_id, after))


# ---------------------------------------------------------------- cooldowns
def wait(data: dict[str, Any], kind: str, now: float | None = None) -> int:
    """Seconds left, 0 = ready."""
    left = float((data.get("at") or {}).get(kind) or 0) + COOLDOWNS[kind] - (time.time() if now is None else now)
    return max(0, int(left + 0.999))


def used(data: dict[str, Any], kind: str, now: float | None = None) -> None:
    data.setdefault("at", {})[kind] = int(time.time() if now is None else now)


# ---------------------------------------------------------------- bank
def bank_space(data: dict[str, Any]) -> int:
    return BANK_BASE * 2 ** min(int(data.get("bank") or 0), BANK_TOP)


def bank_price(data: dict[str, Any]) -> int | None:
    level = int(data.get("bank") or 0)
    return None if level >= BANK_TOP else bank_space(data) // 2


async def move(db: Any, guild_id: int, user_id: int, amount: int) -> bool:
    """Positive: wallet to bank, negative: bank to wallet. One statement, so the money exists exactly once."""
    await db.execute("INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
    before = await db.fetch_one("SELECT bank FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
    await db.execute("UPDATE economy SET wallet = wallet - ?, bank = bank + ? WHERE guild_id = ? AND user_id = ? AND wallet >= ? AND bank >= ?", (amount, amount, guild_id, user_id, amount, -amount))
    after = await db.fetch_one("SELECT bank FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
    return bool(amount) and after["bank"] - before["bank"] == amount


# ---------------------------------------------------------------- daily streak
def streak(data: dict[str, Any], today: datetime.date | None = None) -> int:
    """Called when a daily reward is taken: how many days in a row, this one included."""
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    last = str(data.get("day") or "")
    data["streak"] = int(data.get("streak") or 0) + 1 if last in (str(today - datetime.timedelta(days=1)), str(today - datetime.timedelta(days=2))) else 1
    data["day"] = str(today)
    return data["streak"]


def streak_bonus(days: int) -> int:
    return STREAK_BONUS * min(max(days - 1, 0), STREAK_TOP)


# ---------------------------------------------------------------- businesses
def business_price(key: str, level: int) -> int | None:
    """Price of the next level; level 0 = not owned yet."""
    return None if level >= BUSINESS_TOP else BUSINESSES[key][1] * (level + 1)


def business_store(key: str, owned: dict[str, Any], now: float | None = None) -> int:
    hours = min(max(((time.time() if now is None else now) - float(owned.get("at") or 0)) / 3600, 0), STORE_HOURS)
    return int(BUSINESSES[key][2] * int(owned.get("level") or 1) * hours)


# ---------------------------------------------------------------- quests
def quests(data: dict[str, Any], guild_id: int, user_id: int, today: str | None = None) -> list[dict[str, Any]]:
    """Today's three quests of a member. They are chosen from the date and the member, so nothing has to be stored for them."""
    today = today or str(datetime.datetime.now(datetime.timezone.utc).date())
    dice = random.Random(hashlib.sha256(f"{today}:{guild_id}:{user_id}".encode()).hexdigest())
    if (data.get("quests") or {}).get("day") != today:
        data["quests"] = {"day": today, "done": {}, "paid": []}
    now = data["quests"]
    out = []
    for kind in dice.sample(sorted(QUESTS), 3):
        goals, coins = QUESTS[kind]
        goal = dice.choice(goals)
        out.append({"kind": kind, "goal": goal, "done": min(int(now["done"].get(kind) or 0), goal), "coins": goal * coins, "paid": kind in now["paid"]})
    return out


async def progress(db: Any, guild_id: int | None, user_id: int, kind: str) -> None:
    """One step towards a quest. Never stops the command that called it."""
    if not guild_id:
        return
    with contextlib.suppress(Exception):
        async with change(db, guild_id, user_id) as data:
            quests(data, guild_id, user_id)
            done = data["quests"]["done"]
            done[kind] = int(done.get(kind) or 0) + 1


def roll(low: int, high: int) -> int:
    return _rng.randint(low, high)
