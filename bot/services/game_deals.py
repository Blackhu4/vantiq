"""Free games, discounts and seasonal sales from Epic, Steam and GOG for the game notifications.

Sources (all free, no key):
* Epic's own promotions feed (bot/services/epic_games.py)
* GamerPower - giveaways on Steam, GOG and Epic; its terms ask for a link back, shown in the footer/button
* CheapShark - discounts per store; links must go through its redirect address
* bot/resources/sale_calendar.json - Valve's published sale dates; the owner can add more in the admin panel

Parsing is separate from fetching so it can be tested offline.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

from config import Config
from bot.services.epic_games import FreeGame, fetch_free_games

logger = logging.getLogger("bot.gamenews")

CALENDAR = Path(__file__).resolve().parent.parent / "resources" / "sale_calendar.json"
STORES = {"epic": "Epic Games", "steam": "Steam", "gog": "GOG"}
KINDS = ("free", "upcoming", "loot", "discount", "event")
CHEAPSHARK_STORES = {"1": "steam", "7": "gog", "25": "epic"}
HEADERS = {"User-Agent": f"VantiqBot/{Config.BOT_VERSION} (+{Config.REPOSITORY})", "Accept": "application/json"}
TIMEOUT = aiohttp.ClientTimeout(total=20)


@dataclass(frozen=True)
class Deal:
    key: str
    kind: str                 # one of KINDS
    store: str                # epic, steam, gog
    title: str
    url: str
    image: str | None = None
    text: str = ""
    old_price: str | None = None
    new_price: str | None = None
    percent: int = 0
    rating: int = 0           # Steam users' positive reviews, 0 = unknown
    start: datetime | None = None
    end: datetime | None = None
    source: str = ""


def _https(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    url = value.replace("http://", "https://", 1)
    return url if urlparse(url).scheme == "https" and urlparse(url).netloc else None


def _date(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=timezone.utc)
    except ValueError:   # "N/A"
        return None


def from_epic(game: FreeGame) -> Deal:
    # The key stays the one used before this module existed, so nothing is announced twice after the update.
    return Deal(key=game.key, kind="upcoming" if game.upcoming else "free", store="epic", title=game.title, url=game.url,
                image=game.image_url, text=game.description, old_price=game.original_price, percent=100,
                start=game.start, end=game.end, source="Epic Games Store")


def parse_giveaways(payload: Any, now: datetime | None = None) -> list[Deal]:
    now = now or datetime.now(timezone.utc)
    out: list[Deal] = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict) or str(item.get("status", "Active")).lower() != "active":
            continue
        platforms = str(item.get("platforms") or "").lower()
        store = next((k for k, word in (("steam", "steam"), ("gog", "gog"), ("epic", "epic")) if word in platforms), None)
        url = _https(item.get("open_giveaway_url")) or _https(item.get("gamerpower_url"))
        end = _date(item.get("end_date"))
        if store is None or url is None or not item.get("id") or (end and end < now):
            continue
        kind = "free" if str(item.get("type") or "").lower() in ("game", "full game") else "loot"
        if store == "epic" and kind == "free":
            continue   # Epic's own feed is better: exact times, no duplicates
        worth = str(item.get("worth") or "")
        out.append(Deal(key=f"gp:{item['id']}", kind=kind, store=store, title=str(item.get("title") or "?")[:200], url=url,
                        image=_https(item.get("image")) or _https(item.get("thumbnail")), text=str(item.get("description") or "").strip(),
                        old_price=worth if worth not in ("", "N/A") else None, percent=100, end=end, source="GamerPower"))
    return out


def parse_discounts(payload: Any) -> list[Deal]:
    out: list[Deal] = []
    for item in payload if isinstance(payload, list) else []:
        try:
            store = CHEAPSHARK_STORES[str(item["storeID"])]
            percent = round(float(item["savings"]))
            rating = int(item.get("steamRatingPercent") or 0)
            old, new, deal_id = float(item["normalPrice"]), float(item["salePrice"]), str(item["dealID"])
            title = str(item["title"])[:200]
        except (KeyError, TypeError, ValueError):
            continue
        if percent >= 100 or new <= 0:
            continue   # free games come from the giveaway feeds
        out.append(Deal(key=f"cs:{store}:{item.get('gameID')}:{percent}", kind="discount", store=store, title=title,
                        url=f"https://www.cheapshark.com/redirect?dealID={deal_id}", image=_https(item.get("thumb")),
                        old_price=f"${old:.2f}", new_price=f"${new:.2f}", percent=percent, rating=rating, source="CheapShark"))
    return out


def load_calendar(extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    try:
        rows = json.loads(CALENDAR.read_text("utf-8"))
    except (OSError, ValueError):
        logger.exception("Az akciónaptár nem olvasható")
        rows = []
    return rows + list(extra or [])


def parse_calendar(rows: list[dict[str, Any]], today: date | None = None) -> list[Deal]:
    """Running events (announced on their first days, not at the end) - the key is posted once."""
    today = today or datetime.now(timezone.utc).date()
    out: list[Deal] = []
    for row in rows:
        try:
            start, end = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
            if not start <= today <= end:
                continue
            # Steam sales start and end at 10:00 Pacific time, 18:00 UTC in winter.
            at = lambda d: datetime(d.year, d.month, d.day, 18, tzinfo=timezone.utc)  # noqa: E731
            out.append(Deal(key=f"ev:{row['id']}", kind="event", store=row["store"], title=str(row["name"]), url=str(row["url"]),
                            image=_https(row.get("image")), text=str(row.get("text") or ""), start=at(start), end=at(end), source=STORES.get(row["store"], "")))
        except (KeyError, TypeError, ValueError):
            logger.warning("Hibás sor az akciónaptárban: %r", row)
    return out


class DealSource:
    """Fetches every source at most once per ``ttl`` and survives a source being down."""

    def __init__(self, session_getter: Any, extra_events: Any = None, ttl: int = 900) -> None:
        self._session_getter, self._extra_events, self.ttl = session_getter, extra_events, ttl
        self._cache: dict[str, tuple[float, list[Deal]]] = {}
        self._lock = asyncio.Lock()
        self.errors: dict[str, str] = {}

    async def _json(self, url: str, params: dict[str, str]) -> Any:
        session = self._session_getter()
        own = session is None or session.closed
        session = aiohttp.ClientSession() if own else session
        try:
            async with session.get(url, params=params, headers=HEADERS, timeout=TIMEOUT) as resp:
                if resp.status == 201:   # GamerPower: no active giveaway
                    return []
                resp.raise_for_status()
                return await resp.json(content_type=None)
        finally:
            if own:
                await session.close()

    async def _epic(self) -> list[Deal]:
        session = self._session_getter()
        return [from_epic(g) for g in await fetch_free_games(session if session and not session.closed else None)]

    async def _giveaways(self) -> list[Deal]:
        rows: list[Deal] = []
        for platform in ("steam", "gog", "epic-games-store"):
            rows += parse_giveaways(await self._json("https://www.gamerpower.com/api/giveaways", {"platform": platform}))
        return list({d.key: d for d in rows}.values())

    async def _discounts(self) -> list[Deal]:
        rows: list[Deal] = []
        for store_id in CHEAPSHARK_STORES:   # per store, otherwise Steam fills the whole list
            rows += parse_discounts(await self._json("https://www.cheapshark.com/api/1.0/deals", {
                "storeID": store_id, "onSale": "1", "sortBy": "Deal Rating", "pageSize": "60"}))
        return rows

    async def _events(self) -> list[Deal]:
        extra = await self._extra_events() if self._extra_events else []
        return parse_calendar(load_calendar(extra))

    async def get(self, kinds: set[str]) -> list[Deal]:
        wanted = []
        if kinds & {"free", "upcoming"}:
            wanted.append(("epic", self._epic))
        if kinds & {"free", "loot"}:
            wanted.append(("giveaways", self._giveaways))
        if "discount" in kinds:
            wanted.append(("discounts", self._discounts))
        if "event" in kinds:
            wanted.append(("events", self._events))
        out: list[Deal] = []
        async with self._lock:
            for name, fetch in wanted:
                cached = self._cache.get(name)
                if not cached or cached[0] < time.monotonic():
                    try:
                        self._cache[name] = cached = (time.monotonic() + self.ttl, await fetch())
                        self.errors.pop(name, None)
                    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                        logger.warning("Játék forrás nem elérhető (%s): %s", name, type(exc).__name__)
                        self.errors[name] = type(exc).__name__
                        # Keep the last good list, ask again in five minutes.
                        self._cache[name] = cached = (time.monotonic() + 300, cached[1] if cached else [])
                out += cached[1]
        return [d for d in out if d.kind in kinds]


def pick(deals: list[Deal], *, kinds: set[str], stores: set[str], min_discount: int = 0, min_rating: int = 0,
         posted: set[str] = frozenset()) -> list[Deal]:  # type: ignore[assignment]
    """What one server wants and hasn't seen yet; discounts best first."""
    chosen, titles = [], set()
    for d in deals:
        if d.kind not in kinds or d.store not in stores or d.key in posted:
            continue
        if d.kind == "discount" and (d.percent < min_discount or (min_rating and d.rating < min_rating)):
            continue
        name = (d.kind, d.store, d.title.casefold())
        if name in titles:
            continue
        titles.add(name)
        chosen.append(d)
    order = {k: i for i, k in enumerate(("event", "free", "loot", "upcoming", "discount"))}
    return sorted(chosen, key=lambda d: (order[d.kind], -d.percent * max(d.rating, 40) if d.kind == "discount" else 0))
