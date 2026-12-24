"""
Epic Games Store free-games feed.

Reads Epic's public promotions endpoint (the same one the store front page uses) and turns
it into a list of :class:`FreeGame` offers: the games that are free right now and the ones
that will be free next ("upcoming"). Parsing is kept pure so it can be unit tested offline.
"""

from __future__ import annotations

import datetime
import logging
import os
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger("bot.epic")

PROMOTIONS_URL = "https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"
STORE_BASE = "https://store.epicgames.com"
EPIC_COUNTRY = os.getenv("EPIC_COUNTRY", "US").strip().upper() or "US"
EPIC_LOCALE = os.getenv("EPIC_LOCALE", "en-US").strip() or "en-US"


@dataclass(frozen=True)
class FreeGame:
    title: str
    description: str
    url: str
    launcher_url: str
    image_url: str | None
    original_price: str | None
    start: datetime.datetime
    end: datetime.datetime
    upcoming: bool
    offer_id: str

    @property
    def key(self) -> str:
        """Stable key per offer *and* promotion window, so a game that returns later is posted again."""
        state = "upcoming" if self.upcoming else "live"
        return f"{self.offer_id}:{self.start.isoformat()}:{state}"


def _parse_date(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _slug(element: dict[str, Any]) -> tuple[str | None, str]:
    """Return (slug, store path kind) for the store page of an element."""
    for mapping in (element.get("catalogNs") or {}).get("mappings") or []:
        if mapping.get("pageSlug") and mapping.get("pageType") in (None, "productHome", "bundleHome"):
            return mapping["pageSlug"], "bundles" if mapping.get("pageType") == "bundleHome" else "p"
    for mapping in element.get("offerMappings") or []:
        if mapping.get("pageSlug"):
            return mapping["pageSlug"], "bundles" if mapping.get("pageType") == "bundleHome" else "p"
    product = (element.get("productSlug") or "").split("/")[0].strip()
    if product:
        return product, "bundles" if element.get("offerType") == "BUNDLE" else "p"
    url_slug = element.get("urlSlug")
    if url_slug and not all(c in "0123456789abcdef" for c in url_slug):
        return url_slug, "p"
    return None, "p"


def _image(element: dict[str, Any]) -> str | None:
    images = {img.get("type"): img.get("url") for img in element.get("keyImages") or [] if img.get("url")}
    for kind in ("OfferImageWide", "DieselStoreFrontWide", "featuredMedia", "OfferImageTall", "Thumbnail", "DieselStoreFrontTall"):
        if images.get(kind):
            return images[kind]
    return next(iter(images.values()), None)


def _free_windows(groups: Any) -> list[tuple[datetime.datetime, datetime.datetime]]:
    windows = []
    for group in groups or []:
        for offer in group.get("promotionalOffers") or []:
            setting = offer.get("discountSetting") or {}
            if setting.get("discountPercentage") != 0:
                continue
            start, end = _parse_date(offer.get("startDate")), _parse_date(offer.get("endDate"))
            if start and end:
                windows.append((start, end))
    return windows


def parse_free_games(payload: dict[str, Any], now: datetime.datetime | None = None) -> list[FreeGame]:
    """Extract live and upcoming 100%-off offers from a freeGamesPromotions response."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    elements = (((payload.get("data") or {}).get("Catalog") or {}).get("searchStore") or {}).get("elements") or []
    games: list[FreeGame] = []
    seen: set[str] = set()
    for element in elements:
        promotions = element.get("promotions") or {}
        live = [(s, e, False) for s, e in _free_windows(promotions.get("promotionalOffers")) if s <= now < e]
        upcoming = [(s, e, True) for s, e in _free_windows(promotions.get("upcomingPromotionalOffers")) if s > now]
        if not live and not upcoming:
            continue

        slug, kind = _slug(element)
        url = f"{STORE_BASE}/{EPIC_LOCALE}/{kind}/{slug}" if slug else f"{STORE_BASE}/{EPIC_LOCALE}/free-games"
        launcher = f"com.epicgames.launcher://store/{kind}/{slug}" if slug else "com.epicgames.launcher://store/free-games"
        price = ((element.get("price") or {}).get("totalPrice") or {})
        original = (price.get("fmtPrice") or {}).get("originalPrice")
        if not price.get("originalPrice"):
            original = None

        for start, end, is_upcoming in live + upcoming:
            game = FreeGame(
                title=str(element.get("title") or "Unknown game"),
                description=str(element.get("description") or "").strip(),
                url=url,
                launcher_url=launcher,
                image_url=_image(element),
                original_price=original,
                start=start,
                end=end,
                upcoming=is_upcoming,
                offer_id=str(element.get("id") or element.get("title")),
            )
            if game.key not in seen:
                seen.add(game.key)
                games.append(game)
    games.sort(key=lambda g: (g.upcoming, g.start, g.title))
    return games


async def fetch_free_games(session: aiohttp.ClientSession | None = None) -> list[FreeGame]:
    params = {"locale": EPIC_LOCALE, "country": EPIC_COUNTRY, "allowCountries": EPIC_COUNTRY}
    own = session is None
    session = session or aiohttp.ClientSession()
    try:
        async with session.get(PROMOTIONS_URL, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            resp.raise_for_status()
            payload = await resp.json(content_type=None)
    finally:
        if own:
            await session.close()
    return parse_free_games(payload)
