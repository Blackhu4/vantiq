"""Text and link checks for AutoMod: ready-made word lists, disguised words, scam and advertising links.

Pure functions, no Discord calls, so every rule can be tested offline.
"""
from __future__ import annotations

import functools
import json
import logging
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlparse

logger = logging.getLogger("bot.automod")
FILE = Path(__file__).resolve().parent.parent / "resources" / "word_templates.json"
TEMPLATES = ("profanity", "hate", "sexual", "scam", "ads")
LANGUAGES = ("en", "hu", "de", "es", "fr", "ja")

# Letters that only look like Latin ones, and digits used as letters.
_LOOKALIKE = str.maketrans({"а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ѕ": "s", "ԁ": "d", "ӏ": "l",
                            "ı": "i", "ł": "l", "ø": "o", "ß": "ss", "κ": "k", "ο": "o", "α": "a", "ν": "v", "τ": "t"})
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "@": "a", "$": "s", "!": "i", "|": "i"})
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u2060-\u2064\ufeff\u00ad\u034f]")


def normalize(text: str, leet: bool = False) -> str:
    """Lower case, no accents, no invisible or look-alike characters."""
    text = _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text)).casefold().translate(_LOOKALIKE)
    # Japanese voiced marks are combining characters too: dropping them would turn one word into another.
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not "\u0300" <= c <= "\u036f")
    text = unicodedata.normalize("NFC", text)
    return text.translate(_LEET) if leet else text


def _squeeze(text: str) -> str:
    return re.sub(r"(.)\1+", r"\1", text)


@functools.lru_cache(maxsize=1)
def _templates() -> dict[str, dict[str, list[str]]]:
    try:
        return json.loads(FILE.read_text("utf-8"))
    except (OSError, ValueError):
        logger.exception("A szólista sablonok nem olvashatók")
        return {}


@functools.lru_cache(maxsize=512)
def _pattern(words: tuple[str, ...], squeeze: bool = False) -> re.Pattern[str] | None:
    parts = []
    for word in words:
        core = normalize(word)
        core = _squeeze(core) if squeeze else core
        if not core.strip("* "):
            continue
        body = re.escape(core).replace(r"\*", r"\w*" if core.endswith("*") and core.count("*") == 1 else r"\S*").replace(r"\ ", r"\W+")
        # Japanese has no spaces between words, so a word boundary would never match.
        parts.append(body if re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", core) else rf"(?<!\w){body}(?!\w)")
    return re.compile("|".join(parts)) if parts else None


def template_words(names: list[str], languages: list[str]) -> dict[str, tuple[str, ...]]:
    data = _templates()
    return {name: tuple(w for lang in languages for w in (data.get(name) or {}).get(lang, ())) for name in names if name in TEMPLATES}


def match_templates(text: str, names: list[str], languages: list[str]) -> str | None:
    """The first ready-made list the text breaks. Sees through accents, l33t, repeated letters and s.p.a.c.i.n.g."""
    if not names or not text:
        return None
    plain = normalize(text)
    leet = normalize(text, leet=True)
    # "f u c k" / "f.u.c.k": runs of single letters become one word.
    joined = re.sub(r"(?<!\w)(?:\w[\s.\-_*]+){3,}\w(?!\w)", lambda m: re.sub(r"[\s.\-_*]+", "", m[0]), leet)
    for name, words in template_words(names, languages).items():
        pattern = _pattern(words)
        squeezed = _pattern(words, True)
        if pattern and any(pattern.search(v) for v in (plain, leet, joined)):
            return name
        if squeezed and re.search(r"(\w)\1\1", leet) and squeezed.search(_squeeze(leet)):
            return name
    return None


def match_words(text: str, words: list[str], whole: bool = False) -> bool:
    """The server's own list. ``part`` finds the word inside others too, as it always did."""
    if not words:
        return False
    if whole:
        pattern = _pattern(tuple(words))
        return bool(pattern and pattern.search(normalize(text)))
    lower, plain = text.lower(), normalize(text)
    return any(w.strip() and (w.lower() in lower or normalize(w) in plain) for w in words)


# ------------------------------------------------------------------------------------------------ links

_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'`|]+|(?<![\w@.])(?:[a-z0-9-]+\.)+(?:com|net|org|gg|io|me|ru|xyz|top|site|online|shop|club|info|link|click|"
                  r"gift|gifts|app|dev|hu|de|co|cc|tk|ml|ga|cf|gq|pw|live|fun|store|pro|icu|zip|mov|su)(?:/[^\s<>\"'`|]*)?(?![\w.])", re.I)
_MASKED = re.compile(r"\[([^\]\n]{1,200})\]\(\s*<?(https?://[^\s)>]+)>?[^)]*\)", re.I)
_INVITE = re.compile(r"(?:discord(?:app)?\.com/invite|discord\.gg|dsc\.gg|discord\.me|invite\.gg|disboard\.org/server|top\.gg/servers)/[\w\-/]+", re.I)

OFFICIAL = {
    "discord": {"discord.com", "discord.gg", "discordapp.com", "discordapp.net", "discord.gift", "discord.new", "discord.media", "discordstatus.com",
                "discord.gifts", "discordmerch.com", "discord.co", "discord.dev"},
    "steam": {"steampowered.com", "steamcommunity.com", "steamgames.com", "steamstatic.com", "steamusercontent.com", "steamdb.info", "steamchina.com", "steamcharts.com"},
    "epicgames": {"epicgames.com", "epicgames.dev"}, "roblox": {"roblox.com", "rbxcdn.com", "robloxstatus.com"}, "paypal": {"paypal.com", "paypal.me"},
    "twitch": {"twitch.tv", "twitch.com", "twitchcdn.net"}, "minecraft": {"minecraft.net", "minecraftforum.net", "minecraft.wiki"},
    "metamask": {"metamask.io"}, "binance": {"binance.com"}, "netflix": {"netflix.com"}, "spotify": {"spotify.com", "spotify.link"},
}
# Names close to a brand that belong to somebody honest.
KNOWN_GOOD = {"stream", "steamy", "discourse", "discover", "disboard", "discordlist", "discordservers", "discords", "stem", "team", "switch", "twitchtracker"}
SCAM_NAMES = ("dlscord", "discorcl", "disc0rd", "steamcommunitv", "steamcomunity", "discord-gift", "discordgift", "discord-nitro", "discordnitro", "nitro-drop",
              "free-nitro", "freenitro", "steam-gift", "steamgift", "discord-app", "steam-trade", "csgo-skins-free", "free-robux", "freerobux", "robux-free")
BAIT = re.compile(r"nitro|gift|airdrop|giveaway|claim|free|skins?|trade|wallet|bonus|login|verify|reward", re.I)
CHEAP_TLD = {"ru", "xyz", "top", "click", "tk", "ml", "ga", "cf", "gq", "pw", "icu", "site", "online", "gift", "gifts", "link", "su", "zip", "mov", "fun", "shop", "store"}
SHORTENERS = {"bit.ly", "tinyurl.com", "cutt.ly", "is.gd", "t.ly", "goo.su", "shorturl.at", "rb.gy", "ow.ly", "tiny.cc", "clck.ru", "rebrand.ly", "s.id", "v.gd",
              "grabify.link", "iplogger.org", "iplogger.com", "2no.co", "yip.su", "adf.ly", "linkvertise.com", "ouo.io", "shorte.st"}
IP_LOGGERS = {"grabify.link", "iplogger.org", "iplogger.com", "2no.co", "yip.su", "blasze.com", "ps3cfw.com", "bmwforum.co", "leancoding.co", "stopify.co", "freegiftcards.co"}
ADVERT_HOSTS = {"t.me", "telegram.me", "wa.me", "chat.whatsapp.com", "patreon.com", "onlyfans.com", "linktr.ee", "beacons.ai", "cash.app"}


def host(url: str) -> str:
    try:
        name = urlparse(url if "://" in url else "https://" + url).hostname or ""
    except ValueError:
        return ""
    return name.lower().rstrip(".").removeprefix("www.")


def urls(text: str) -> list[str]:
    return [u.rstrip(".,;:!?)]}") for u in _URL.findall(_ZERO_WIDTH.sub("", text))]


def in_domains(name: str, domains: set[str] | list[str]) -> bool:
    return any(name == d or name.endswith("." + d) for d in domains)


def clean_domain(value: str) -> str | None:
    """What an admin typed ("https://www.example.com/x") → ``example.com``; None when it isn't a domain."""
    name = host(value.strip().lstrip("*."))
    return name if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z0-9-]{2,}", name) else None


def _distance(a: str, b: str) -> int:
    """Edit distance where swapping two neighbours is one step."""
    if abs(len(a) - len(b)) > 2:
        return 9
    rows = [list(range(len(b) + 1))]
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            cost = min(rows[-1][j] + 1, row[-1] + 1, rows[-1][j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, rows[-2][j - 2] + 1)
            row.append(cost)
        rows.append(row)
    return rows[-1][-1]


def imitates(name: str) -> str | None:
    """The brand a domain pretends to be, or None. Official addresses are never reported."""
    if any(in_domains(name, d) for d in OFFICIAL.values()):
        return None
    try:
        shown = name.encode("ascii").decode("idna") if "xn--" in name else name
    except UnicodeError:
        shown = name
    labels = normalize(shown).split(".")
    if not shown.isascii():   # "discоrd.com" with a Cyrillic о reads exactly like the real address
        for brand in ("discord", "steam", "epicgames", "roblox", "paypal", "twitch"):
            if any(brand in label for label in labels[:-1]):
                return brand
    tld = labels[-1]
    for label in labels[:-1]:
        flat = label.translate(_LEET).replace("rn", "m").replace("cl", "d").replace("vv", "w")
        for piece in {label, *re.split(r"[-_]", label)}:
            if not piece or piece in KNOWN_GOOD:
                continue
            for brand in ("discord", "steamcommunity", "steampowered", "epicgames", "roblox", "paypal", "twitch", "metamask", "binance"):
                limit = 2 if len(brand) > 9 else 1
                alike = piece.translate(_LEET).replace("rn", "m").replace("cl", "d").replace("vv", "w")
                if piece != brand and (alike == brand or 0 < _distance(piece, brand) <= limit):
                    return brand
        for brand in ("discord", "steam", "epicgames", "roblox", "paypal"):
            if brand in flat and (tld in CHEAP_TLD or "xn--" in name) and (BAIT.search(flat) or flat != brand):
                return brand
            if brand in flat and re.search(r"nitro|gift|airdrop|giveaway|claim|login|verify|wallet", flat):
                return brand
    return None


def scam_link(text: str, *, blocked: list[str] = (), allowed: list[str] = (), shorteners: bool = False, masked: bool = True) -> str | None:  # type: ignore[assignment]
    """Why a message's link is dangerous (short code), or None.

    codes: blocked, fake, masked, logger, short, bait
    """
    text = unquote(text)
    if masked:
        for label, target in _MASKED.findall(text):
            real = host(target)
            shown = next((host(u) for u in urls(label)), "")
            if shown and real and not in_domains(real, {shown}) and not in_domains(shown, {real}) and not in_domains(real, list(allowed)):
                return "masked"
    for url in urls(text):
        name = host(url)
        if not name or in_domains(name, list(allowed)):
            continue
        if in_domains(name, list(blocked)):
            return "blocked"
        if in_domains(name, IP_LOGGERS):
            return "logger"
        if any(s in name for s in SCAM_NAMES) or imitates(name):
            return "fake"
        if shorteners and in_domains(name, SHORTENERS):
            return "short"
        if name.rsplit(".", 1)[-1] in CHEAP_TLD and re.search(r"nitro|airdrop|free-?skins|robux|steam-?gift", url, re.I):
            return "bait"
    return None


def has_invite(text: str) -> bool:
    return bool(_INVITE.search(_ZERO_WIDTH.sub("", unquote(text))))


def is_advert(text: str, allowed: list[str] = ()) -> bool:  # type: ignore[assignment]
    """Discord invites (also through listing sites), and links that send people to another community or a shop page."""
    if has_invite(text):
        return True
    return any(in_domains(host(u), ADVERT_HOSTS) and not in_domains(host(u), list(allowed)) for u in urls(text))


def has_link(text: str, allowed: list[str] = ()) -> bool:  # type: ignore[assignment]
    return any(host(u) and not in_domains(host(u), list(allowed)) for u in urls(text))


def zalgo(text: str) -> bool:
    """Text with piles of combining marks."""
    marks = sum(1 for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) == "Mn" and "\u0300" <= c <= "\u036f")
    return marks > 12 and marks > len(text) * 0.4


def count_emojis(text: str) -> int:
    custom = re.findall(r"<a?:\w+:\d+>", text)
    rest = re.sub(r"<a?:\w+:\d+>", "", text)
    return len(custom) + len(re.findall(r"[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF]", rest))
