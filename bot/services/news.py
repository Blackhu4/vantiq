"""News for Discord channels: a list of newspapers by topic, reading their RSS feeds, and choosing what is new.

Only what the feed itself offers is used: headline, short summary, picture and the link to the article.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from bot.core.texts import speaker
from bot.services import webdata
from bot.services.streams import _NS, _dt, _safe_url

logger = logging.getLogger("bot.news")
KEEP = 480                                  # seconds one feed is reused for all servers
MAX_AGE = timedelta(hours=48)
SEEN = 700
MAX_OWN = 5
EVERY = (15, 30, 60, 180, 360, 720, 1440)   # minutes
STYLES = ("cards", "list")
LANGUAGES = ("auto", "original")

# id: (emoji, colour, names en / hu / de / ja) - the Hungarian name is the website's translation key
CATEGORIES: dict[str, tuple[str, int, tuple[str, str, str, str]]] = {
    "hungary": ("🇭🇺", 0x477050, ("Hungary", "Magyarország", "Ungarn", "ハンガリー")),
    "world": ("🌍", 0x3B82F6, ("World", "Nagyvilág", "Welt", "世界")),
    "europe": ("🇪🇺", 0x2F5BD0, ("Europe", "Európa", "Europa", "ヨーロッパ")),
    "usa": ("🇺🇸", 0xB23A48, ("USA", "USA", "USA", "アメリカ")),
    "newyork": ("🗽", 0x4F8A8B, ("New York City", "New York", "New York", "ニューヨーク")),
    "tech": ("💻", 0x6C5CE7, ("Technology", "Technológia", "Technik", "テクノロジー")),
    "gaming": ("🎮", 0x9B59B6, ("Gaming", "Videójátékok", "Gaming", "ゲーム")),
    "science": ("🔬", 0x16A085, ("Science", "Tudomány", "Wissenschaft", "科学")),
    "space": ("🚀", 0x34495E, ("Space", "Űrkutatás", "Weltraum", "宇宙")),
    "business": ("📈", 0xE0A030, ("Business", "Gazdaság és pénz", "Wirtschaft und Geld", "ビジネス")),
    "health": ("🩺", 0xE84393, ("Health", "Egészség", "Gesundheit", "健康")),
    "sport": ("⚽", 0x27AE60, ("Sport", "Sport", "Sport", "スポーツ")),
    "entertainment": ("🎬", 0xE17055, ("Film and culture", "Film és kultúra", "Film und Kultur", "映画とカルチャー")),
    "anime": ("🌸", 0xFF7EB6, ("Anime", "Anime", "Anime", "アニメ")),
}
_BBC, _NYT = "https://feeds.bbci.co.uk/news/", "https://rss.nytimes.com/services/xml/rss/nyt/"
# id: (name, language, category, address)
SOURCES: dict[str, tuple[str, str, str, str]] = {
    "telex": ("Telex", "hu", "hungary", "https://telex.hu/rss"),
    "hvg": ("HVG", "hu", "hungary", "https://hvg.hu/rss"),
    "index": ("Index", "hu", "hungary", "https://index.hu/24ora/rss/"),
    "24hu": ("24.hu", "hu", "hungary", "https://24.hu/feed/"),
    "origo": ("Origo", "hu", "hungary", "https://www.origo.hu/publicapi/hu/rss/origo/articles"),
    "bbcworld": ("BBC News", "en", "world", _BBC + "world/rss.xml"),
    "nytworld": ("The New York Times", "en", "world", _NYT + "World.xml"),
    "bbceurope": ("BBC News", "en", "europe", _BBC + "world/europe/rss.xml"),
    "nyteurope": ("The New York Times", "en", "europe", _NYT + "Europe.xml"),
    "bbcus": ("BBC News", "en", "usa", _BBC + "world/us_and_canada/rss.xml"),
    "nytus": ("The New York Times", "en", "usa", _NYT + "US.xml"),
    "nytny": ("The New York Times", "en", "newyork", _NYT + "NYRegion.xml"),
    "bbctech": ("BBC News", "en", "tech", _BBC + "technology/rss.xml"),
    "nyttech": ("The New York Times", "en", "tech", _NYT + "Technology.xml"),
    "verge": ("The Verge", "en", "tech", "https://www.theverge.com/rss/index.xml"),
    "ars": ("Ars Technica", "en", "tech", "https://feeds.arstechnica.com/arstechnica/index"),
    "hwsw": ("HWSW", "hu", "tech", "https://www.hwsw.hu/feed"),
    "prohardver": ("PROHARDVER!", "hu", "tech", "https://prohardver.hu/hirfolyam/anyagok/rss.xml"),
    "pcgamer": ("PC Gamer", "en", "gaming", "https://www.pcgamer.com/rss/"),
    "eurogamer": ("Eurogamer", "en", "gaming", "https://www.eurogamer.net/feed/news"),
    "rps": ("Rock Paper Shotgun", "en", "gaming", "https://www.rockpapershotgun.com/feed/news"),
    "ign": ("IGN", "en", "gaming", "https://www.ign.com/rss/v2/articles/feed"),
    "bbcscience": ("BBC News", "en", "science", _BBC + "science_and_environment/rss.xml"),
    "nytscience": ("The New York Times", "en", "science", _NYT + "Science.xml"),
    "nytspace": ("The New York Times", "en", "space", _NYT + "Space.xml"),
    "bbcbusiness": ("BBC News", "en", "business", _BBC + "business/rss.xml"),
    "nytbusiness": ("The New York Times", "en", "business", _NYT + "Business.xml"),
    "portfolio": ("Portfolio", "hu", "business", "https://www.portfolio.hu/rss/all.xml"),
    "bbchealth": ("BBC News", "en", "health", _BBC + "health/rss.xml"),
    "nythealth": ("The New York Times", "en", "health", _NYT + "Health.xml"),
    "bbcsport": ("BBC Sport", "en", "sport", "https://feeds.bbci.co.uk/sport/rss.xml"),
    "bbcarts": ("BBC News", "en", "entertainment", _BBC + "entertainment_and_arts/rss.xml"),
    "nytmovies": ("The New York Times", "en", "entertainment", _NYT + "Movies.xml"),
    "ann": ("Anime News Network", "en", "anime", "https://www.animenewsnetwork.com/all/rss.xml?ann-edition=us"),
}
DEFAULTS: dict[str, Any] = {"categories": [], "off": [], "own": [], "language": "auto", "every": 60, "max": 3, "style": "cards", "only": [], "skip": []}
TEXT = speaker({
    "list": ("📰 Latest news", "📰 Friss hírek", "📰 Aktuelle Nachrichten", "📰 最新ニュース"),
    "read": ("Read article", "Cikk megnyitása", "Artikel lesen", "記事を読む"),
    "translated": ("Machine translated", "Gépi fordítás", "Maschinell übersetzt", "機械翻訳"),
})


def category(cid: str, lang: str) -> str:
    names = CATEGORIES[cid][2]
    return names[{"en": 0, "hu": 1, "de": 2, "ja": 3}.get(lang, 0)]


@dataclass
class Article:
    key: str
    title: str
    url: str
    summary: str = ""
    image: str | None = None
    published: datetime | None = None
    source: str = ""
    language: str = "en"
    category: str = "world"
    translated: bool = field(default=False)


def _plain(text: str | None, most: int = 0) -> str:
    """Words of an HTML snippet."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(text or "")))
    text = re.sub(r"\s+", " ", text).strip()
    return text if not most or len(text) <= most else text[:most].rsplit(" ", 1)[0].rstrip(" ,.;:-") + "…"


def _decode(data: bytes) -> str:
    said = re.search(rb"encoding=[\"']([A-Za-z0-9._-]+)", data[:200])
    try:
        return data.decode(said[1].decode() if said else "utf-8-sig", "replace").lstrip("\ufeff")
    except LookupError:
        return data.decode("utf-8", "replace").lstrip("\ufeff")


def parse(text: str, name: str = "", language: str = "en", cid: str = "world") -> tuple[str, list[Article]]:
    """An RSS 2.0 or Atom feed -> (its title, articles). Raises ValueError for anything else."""
    if "<!DOCTYPE" in text[:2000].upper() or "<!ENTITY" in text[:5000].upper():
        raise ValueError("format")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("format") from exc
    out: list[Article] = []
    atom = root.tag == f"{{{_NS['atom']}}}feed"
    channel = root if atom else root.find("channel")
    if not atom and (root.tag != "rss" or channel is None):
        raise ValueError("format")
    title = _plain(root.findtext("atom:title", "", _NS) if atom else channel.findtext("title"), 80)
    for item in root.findall("atom:entry", _NS) if atom else channel.findall("item"):
        if atom:
            link = next((x.get("href") for x in item.findall("atom:link", _NS) if x.get("rel", "alternate") == "alternate"), None)
            guid, head = item.findtext("atom:id", "", _NS), item.findtext("atom:title", "", _NS)
            body = item.findtext("atom:summary", "", _NS) or item.findtext("atom:content", "", _NS)
            when = item.findtext("atom:published", None, _NS) or item.findtext("atom:updated", None, _NS)
        else:
            link, guid, head, body, when = item.findtext("link"), item.findtext("guid"), item.findtext("title"), item.findtext("description"), item.findtext("pubDate")
        link = _safe_url((link or "").strip())
        head = _plain(head, 250)
        if not link or not head:
            continue
        image, found = None, next((x for x in item.iter() if x.tag in (f"{{{_NS['media']}}}content", f"{{{_NS['media']}}}thumbnail") and x.get("url")), None)
        enclosure = item.find("enclosure")
        if found is not None and "video" not in (found.get("type") or found.get("medium") or ""):
            image = found.get("url")
        elif enclosure is not None and (enclosure.get("type") or "").startswith("image"):
            image = enclosure.get("url")
        else:
            picture = re.search(r"<img[^>]+src=[\"'](https://[^\"']+)", html.unescape(body or ""))
            image = picture[1] if picture else None
        published = _dt(when)
        if published and not published.tzinfo:
            published = published.replace(tzinfo=timezone.utc)
        out.append(Article(hashlib.sha1((guid or link).strip().encode()).hexdigest()[:12], head, link, _plain(body, 300), _safe_url(image), published, name or title, language, cid))
    return title, out


async def read(bot: Any, sid: str) -> list[Article]:
    """One newspaper of the list. Raises WebError or ValueError."""
    name, language, cid, url = SOURCES[sid]
    data = await webdata.get_json(bot.session, url, keep=KEEP, body=False)
    return (await asyncio.to_thread(parse, _decode(data), name, language, cid))[1]


async def read_own(url: str) -> tuple[str, list[Article]]:
    """A feed that a server added itself: only public addresses, with a size limit."""
    async with webdata.session() as client:
        _, _, data = await webdata.fetch(client, url, 6_000_000, 12)
    return await asyncio.to_thread(parse, _decode(data), "", "", "world")


def chosen(cfg: dict[str, Any]) -> list[str]:
    off = set(cfg["off"])
    return [sid for sid, (_, _, cid, _) in SOURCES.items() if cid in cfg["categories"] and sid not in off]


async def collect(bot: Any, cfg: dict[str, Any]) -> tuple[list[Article], list[str]]:
    """(articles of every chosen newspaper, names of those that did not answer)"""
    names = [*((sid, read(bot, sid)) for sid in chosen(cfg)), *((url, read_own(url)) for url in cfg["own"][:MAX_OWN])]
    found, failed = [], []
    for (name, _), answer in zip(names, await asyncio.gather(*(job for _, job in names), return_exceptions=True)):
        if isinstance(answer, BaseException):
            logger.info("Hírforrás nem olvasható (%s): %r", name, answer)
            failed.append(SOURCES[name][0] if name in SOURCES else name)
        else:
            found += answer[1] if isinstance(answer, tuple) else answer
    return found, failed


def wanted(article: Article, cfg: dict[str, Any]) -> bool:
    text = f"{article.title} {article.summary}".casefold()
    return not any(w.casefold() in text for w in cfg["skip"]) and (not cfg["only"] or any(w.casefold() in text for w in cfg["only"]))


def pick(articles: list[Article], seen: set[str], cfg: dict[str, Any], now: datetime | None = None) -> list[Article]:
    """The newest unseen articles, taking turns between the newspapers so that a busy one doesn't fill everything."""
    now, titles, queues = now or datetime.now(timezone.utc), set(), {}
    old = datetime.min.replace(tzinfo=timezone.utc)
    for a in sorted(articles, key=lambda x: x.published or old, reverse=True):
        head = a.title.casefold()
        if a.key in seen or head in titles or a.published and now - a.published > MAX_AGE or not wanted(a, cfg):
            continue
        titles.add(head)
        queues.setdefault((a.category, a.source), []).append(a)
    out: list[Article] = []
    while queues and len(out) < int(cfg["max"]):
        for key in list(queues):
            out.append(queues[key].pop(0))
            if not queues[key]:
                del queues[key]
            if len(out) >= int(cfg["max"]):
                break
    return out


def config(row: dict[str, Any] | None) -> dict[str, Any]:
    try:
        saved = json.loads((row or {}).get("data") or "{}")
    except (TypeError, ValueError):
        saved = {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
