"""Guess the song or the artist: popular songs with a short preview, and comparing answers."""
from __future__ import annotations

import difflib
import logging
import random
import re
import unicodedata
from typing import Any, NamedTuple

import aiohttp

from bot.services.webdata import WebError, get_json

logger = logging.getLogger("bot.guess")
_rng = random.SystemRandom()
STORES = {"hu": "hu", "de": "de", "ja": "jp", "en": "us"}
MAX_PREVIEW = 3_000_000


class Song(NamedTuple):
    title: str
    artist: str
    preview: str
    cover: str
    link: str


def _https(url: Any) -> str:
    return url if isinstance(url, str) and url.startswith("https://") else ""


def parse_itunes(data: Any) -> list[Song]:
    out = []
    for entry in (data.get("feed") or {}).get("entry") or []:
        try:
            links = entry["link"] if isinstance(entry["link"], list) else [entry["link"]]
            sound = next((x["attributes"]["href"] for x in links if str(x["attributes"].get("type", "")).startswith("audio")), "")
            page = next((x["attributes"]["href"] for x in links if x["attributes"].get("type") == "text/html"), "")
            images = entry.get("im:image") or [{}]
            out.append(Song(entry["im:name"]["label"], entry["im:artist"]["label"], _https(sound), _https(images[-1].get("label")), _https(page)))
        except (KeyError, TypeError, AttributeError):
            continue
    return [s for s in out if s.preview]


def parse_deezer(data: Any) -> list[Song]:
    out = []
    for row in data.get("data") or []:
        try:
            out.append(Song(row["title_short"] if row.get("title_short") else row["title"], row["artist"]["name"], _https(row.get("preview")), _https((row.get("album") or {}).get("cover_big")), _https(row.get("link"))))
        except (KeyError, TypeError, AttributeError):
            continue
    return [s for s in out if s.preview]


async def songs(session: aiohttp.ClientSession, lang: str) -> list[Song]:
    """The chart of the language's country, otherwise the worldwide one."""
    for url, read in ((f"https://itunes.apple.com/{STORES.get(lang, 'us')}/rss/topsongs/limit=100/json", parse_itunes), ("https://api.deezer.com/chart/0/tracks?limit=100", parse_deezer)):
        try:
            # Deezer's preview links run out after a while: don't keep them long.
            found = read(await get_json(session, url, keep=1200))
        except (WebError, AttributeError) as exc:
            logger.info("A slágerlista nem érhető el (%s): %s", url, exc)
            continue
        if found:
            return found
    raise WebError("down")


async def pick(session: aiohttp.ClientSession, lang: str, avoid: set[str] = frozenset()) -> tuple[Song, bytes]:
    """A random song and its preview."""
    pool = await songs(session, lang)
    fresh = [s for s in pool if key(s) not in avoid] or pool
    for song in _rng.sample(fresh, min(3, len(fresh))):
        try:
            data = await get_json(session, song.preview, keep=60, body=False)
        except WebError:
            continue
        if 10_000 < len(data) <= MAX_PREVIEW:
            return song, data
    raise WebError("down")


def key(song: Song) -> str:
    return f"{norm(song.artist)}|{norm(song.title)}"


def norm(text: str) -> str:
    """Without accents, brackets, "feat." parts and punctuation."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("ß", "ss").replace("ø", "o").replace("ł", "l").replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[(\[].*?[)\]]", " ", text)
    text = re.sub(r"\s-\s.*(remix|remaster|version|edit|live|mix|single).*$", " ", text)
    text = re.sub(r"\b(feat|ft|featuring)\b\.?.*$", " ", text)
    return " ".join(re.sub(r"[^\w\s]|_", " ", re.sub(r"['’`.]", "", text)).split())


def same(answer: str, guess: str) -> bool:
    a, g = norm(answer) or answer.casefold().strip(), norm(guess) or guess.casefold().strip()
    if not a or not g:
        return False
    if a == g or a.replace(" ", "") == g.replace(" ", ""):
        return True
    if a.startswith("the ") and a[4:] == g or g.startswith("the ") and g[4:] == a:
        return True
    if a.isdecimal() or g.isdecimal() or len(a) < 4:   # "7" isn't nearly "17"
        return False
    return difflib.SequenceMatcher(None, a, g).ratio() >= (.85 if len(a) > 5 else .88)


def artists(name: str) -> list[str]:
    """Every artist of a song counts as a right answer."""
    parts = re.split(r"\s*(?:,|&|\bx\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\band\b|\bés\b|\+)\s*", name, flags=re.I)
    return [name, *[p.strip() for p in parts if len(p.strip()) > 1]]


def right(options: list[str], guess: str) -> bool:
    return any(same(o, guess) for o in options)


def hint(text: str) -> str:
    """The first letter of every word."""
    return " ".join(w[0] + "".join("＿" if c.isalnum() else c for c in w[1:]) for w in text.split())
