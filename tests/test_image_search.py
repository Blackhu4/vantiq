"""
Tests for the Pinterest PFP image search (/search pfp).
Covers:
- query normalization and NSFW refusal
- URL validation (SSRF), Pinterest domain filtering, dedupe, tracking filters
- size-limited TTL cache, service cache hit / timeout / provider errors
- Serper provider request format and response parsing
- end-to-end /search pfp style:anime pfp over real HTTP against a local Serper-format server
- /search pfp command flow, cooldowns, single registration
- heist-style result: one message, up to 10 images as plain attachments, Meowcord followup fallback
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from discord.webhook.async_ import handle_message_parameters

from bot.cogs.image_search import (
    MSG_NO_IMAGE,
    MSG_NSFW,
    MSG_TIMEOUT,
    MSG_UNAVAILABLE,
    ImageSearchCog,
)
from bot.services.image_search import (
    DisabledProvider,
    ImageSearchError,
    ImageSearchProvider,
    ImageSearchService,
    ImageSearchTimeout,
    ImageSearchUnavailable,
    PinterestImage,
    SerperImageSearchProvider,
    TTLCache,
    build_provider,
    filter_results,
    is_explicit_query,
    is_pinterest_url,
    is_safe_public_url,
    normalize_query,
)
from bot.services.image_fetch import ImageFetcher
from config import Config


def pin(n: int, size: str = "736x", host: str = "www.pinterest.com", title: str | None = None) -> PinterestImage:
    return PinterestImage(
        image_url=f"https://i.pinimg.com/{size}/aa/bb/cc/img{n}.jpg",
        source_url=f"https://{host}/pin/{1000 + n}/",
        title=title or f"Pin {n}",
    )


class FakeProvider(ImageSearchProvider):
    name = "fake"

    def __init__(self, results: list[PinterestImage] | None = None, exc: BaseException | None = None,
                 delay: float = 0.0) -> None:
        self.results = results or []
        self.exc = exc
        self.delay = delay
        self.calls: list[str] = []

    async def search_pinterest(self, query: str, limit: int = 10) -> list[PinterestImage]:
        self.calls.append(query)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return list(self.results)


# ============================================================
# QUERY
# ============================================================

class TestQueryHelpers(unittest.TestCase):
    def test_pfp_not_duplicated(self):
        self.assertEqual(normalize_query("anime pfp"), "anime pfp")
        self.assertEqual(normalize_query("dark anime PFP"), "dark anime PFP")
        self.assertEqual(normalize_query("catboy pfp"), "catboy pfp")

    def test_pfp_appended(self):
        self.assertEqual(normalize_query("blue anime"), "blue anime pfp")
        self.assertEqual(normalize_query("  blue \n aesthetic  "), "blue aesthetic pfp")

    def test_operators_and_pinterest_removed(self):
        self.assertEqual(normalize_query("anime site:evil.com pfp"), "anime pfp")
        self.assertEqual(normalize_query("anime pinterest"), "anime pfp")
        self.assertEqual(normalize_query('"anime" `rm -rf` pfp'), "anime rm -rf pfp")

    def test_banner_keyword(self):
        self.assertEqual(normalize_query("anime", "banner"), "anime banner")
        self.assertEqual(normalize_query("dark Banner", "banner"), "dark Banner")
        self.assertEqual(normalize_query("banners", "banner"), "")

    def test_empty(self):
        self.assertEqual(normalize_query("   "), "")
        self.assertEqual(normalize_query("pfp"), "")
        self.assertEqual(normalize_query("site:pinterest.com"), "")

    def test_length_limited(self):
        self.assertLessEqual(len(normalize_query("a" * 500)), 104)

    def test_explicit_queries_rejected(self):
        for q in ("nsfw anime pfp", "hentai pfp", "NUDE girl", "p0rn pfp", "n.s.f.w pfp", "rule 34 pfp",
                  "meztelen pfp", "anime 18+ pfp"):
            self.assertTrue(is_explicit_query(q), q)

    def test_safe_queries_allowed(self):
        for q in ("anime pfp", "catboy pfp", "dark anime pfp", "blue aesthetic pfp", "essex sunset",
                  "dickens book", "cockatiel bird pfp", "sussex pfp"):
            self.assertFalse(is_explicit_query(q), q)


# ============================================================
# URL / FILTER
# ============================================================

class TestUrlValidation(unittest.TestCase):
    def test_allowed(self):
        self.assertTrue(is_safe_public_url("https://i.pinimg.com/736x/aa/bb.jpg"))
        self.assertTrue(is_safe_public_url("http://www.pinterest.com/pin/1/"))
        self.assertTrue(is_safe_public_url("https://8.8.8.8/a.png"))

    def test_blocked(self):
        for url in (
            "file:///etc/passwd", "ftp://example.com/a.jpg", "javascript:alert(1)", "gopher://x.com",
            "http://localhost/a.jpg", "http://LOCALHOST:8080/a.jpg", "http://foo.localhost/a.jpg",
            "http://127.0.0.1/a.jpg", "http://10.0.0.5/a.jpg", "http://192.168.1.1/a.jpg",
            "http://172.16.3.4/a.jpg", "http://169.254.169.254/latest/meta-data", "http://0.0.0.0/",
            "http://[::1]/a.jpg", "http://[fe80::1]/a.jpg", "http://[::ffff:127.0.0.1]/a.jpg",
            "http://2130706433/a.jpg", "http://0x7f000001/a.jpg", "http://0177.0.0.1/a.jpg",
            "http://intranet/a.jpg", "http://printer.local/a.jpg", "http://user:pw@example.com/a.jpg",
            "", "   ", "https://exa mple.com/a.jpg", None, 123, "https://example.com:99999/a.jpg",
        ):
            self.assertFalse(is_safe_public_url(url), url)


class TestFilterResults(unittest.TestCase):
    def test_limit_and_order(self):
        out = filter_results([pin(i) for i in range(15)], limit=10)
        self.assertEqual(len(out), 10)
        self.assertEqual(out[0].source_url, "https://www.pinterest.com/pin/1000/")

    def test_fewer_results_not_padded(self):
        raw = [pin(i) for i in range(6)] + [pin(0), pin(1)]
        out = filter_results(raw, limit=10)
        self.assertEqual(len(out), 6)
        self.assertEqual(len({i.image_url for i in out}), 6)

    def test_bad_entries_filtered(self):
        good = pin(1)
        raw = [
            PinterestImage("", "https://www.pinterest.com/pin/1/"),                         # üres kép
            PinterestImage("https://i.pinimg.com/736x/x.jpg", ""),                          # üres forrás
            PinterestImage("not a url", "https://www.pinterest.com/pin/2/"),                # hibás
            PinterestImage("ftp://i.pinimg.com/736x/x.jpg", "https://www.pinterest.com/pin/3/"),
            PinterestImage("http://127.0.0.1/a.jpg", "https://www.pinterest.com/pin/4/"),   # SSRF
            PinterestImage("https://example.com/page.html", "https://www.pinterest.com/pin/5/"),  # nem kép
            PinterestImage("https://example.com/a.jpg", "https://evil-pinterest.com/pin/6/"),  # nem Pinterest
            PinterestImage("https://example.com/a.jpg", "https://pinterest.com.evil.io/pin/7/"),
            PinterestImage("https://ct.pinterest.com/v3/a.gif", "https://www.pinterest.com/pin/8/"),  # tracking
            PinterestImage("https://example.com/pixel.gif", "https://www.pinterest.com/pin/9/"),
            PinterestImage("https://example.com/b.jpg", "https://pin.it/abc"),               # rövidítő
            PinterestImage("https://i.pinimg.com/736x/n.jpg", "https://www.pinterest.com/pin/10/", "nsfw hentai"),
            good,
        ]
        self.assertEqual(filter_results(raw), [good])

    def test_duplicates_filtered(self):
        raw = [
            pin(1),
            pin(1, size="originals"),                        # ugyanaz a kép más méretben
            pin(1, host="hu.pinterest.com"),                 # ugyanaz a pin más aldomainen
            PinterestImage("https://i.pinimg.com/736x/zz.jpg", "https://www.pinterest.com/pin/1001/?utm_source=x"),
            PinterestImage("https://i.pinimg.com/736x/yy.jpg", "https://www.pinterest.co.uk/pin/1001"),
            pin(2),
        ]
        out = filter_results(raw)
        self.assertEqual([i.source_url for i in out],
                         ["https://www.pinterest.com/pin/1001/", "https://www.pinterest.com/pin/1002/"])

    def test_tracking_params_stripped_from_source(self):
        raw = [PinterestImage("https://i.pinimg.com/736x/q.jpg",
                              "https://hu.pinterest.com/pin/77/?utm_source=a&fbclid=b&x=1#frag")]
        self.assertEqual(filter_results(raw)[0].source_url, "https://hu.pinterest.com/pin/77/?x=1")


# ============================================================
# CACHE / SERVICE
# ============================================================

class TestTTLCache(unittest.TestCase):
    def test_expiry_and_size(self):
        now = [0.0]
        cache = TTLCache(max_size=2, ttl=600, clock=lambda: now[0])
        cache.set("a", [pin(1)])
        cache.set("b", [pin(2)])
        self.assertIsNotNone(cache.get("a"))   # "a" lesz a legfrissebb
        cache.set("c", [pin(3)])                # "b" kiesik
        self.assertIsNone(cache.get("b"))
        self.assertEqual(len(cache), 2)
        now[0] = 601
        self.assertIsNone(cache.get("a"))
        self.assertEqual(len(cache), 1)


class TestImageSearchService(unittest.IsolatedAsyncioTestCase):
    async def test_second_query_is_cached(self):
        provider = FakeProvider([pin(i) for i in range(12)])
        service = ImageSearchService(provider)
        first = await service.search("anime pfp")
        second = await service.search("  Anime   PFP ")
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertEqual(len(first.images), 10)
        self.assertEqual(first.images, second.images)
        self.assertEqual(provider.calls, ["anime pfp"])

    async def test_concurrent_same_query_single_call(self):
        provider = FakeProvider([pin(1)], delay=0.05)
        service = ImageSearchService(provider)
        a, b = await asyncio.gather(service.search("x pfp"), service.search("x pfp"))
        self.assertEqual(a.images, b.images)
        self.assertEqual(len(provider.calls), 1)

    async def test_timeout(self):
        service = ImageSearchService(FakeProvider(delay=1.0), timeout=0.05)
        with self.assertRaises(ImageSearchTimeout):
            await service.search("anime pfp")

    async def test_errors_not_cached(self):
        provider = FakeProvider(exc=ImageSearchError("boom"))
        service = ImageSearchService(provider)
        for _ in range(2):
            with self.assertRaises(ImageSearchError):
                await service.search("anime pfp")
        self.assertEqual(len(provider.calls), 2)

    async def test_disabled_provider(self):
        provider = build_provider("serper", "", lambda: None)
        self.assertIsInstance(provider, DisabledProvider)
        with self.assertRaises(ImageSearchUnavailable):
            await ImageSearchService(provider).search("anime pfp")


# ============================================================
# SERPER PROVIDER
# ============================================================

class _FakeResponse:
    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    closed = False

    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.calls: list[dict] = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def serper_item(i: int, **overrides) -> dict:
    """Egy elem a Serper /images válasz ``images`` listájából (hivatalos mezőnevekkel)."""
    item = {
        "title": f"Anime pfp {i}",
        "imageUrl": f"https://i.pinimg.com/originals/ab/cd/ef/anime{i}.jpg",
        "imageWidth": 736, "imageHeight": 736,
        "thumbnailUrl": f"https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9Gc{i}",
        "thumbnailWidth": 225, "thumbnailHeight": 225,
        "source": "Pinterest", "domain": "www.pinterest.com",
        "link": f"https://www.pinterest.com/pin/{5000 + i}/",
        "googleUrl": f"https://www.google.com/imgres?imgurl=x&imgrefurl=y{i}",
        "position": i + 1,
    }
    item.update(overrides)
    return item


def serper_payload(n: int, start: int = 0) -> dict:
    return {"searchParameters": {"type": "images", "engine": "google"},
            "images": [serper_item(i) for i in range(start, start + n)], "credits": 1}


class TestSerperProvider(unittest.IsolatedAsyncioTestCase):
    async def test_request_and_parse(self):
        session = _FakeSession([_FakeResponse(200, serper_payload(10))])
        provider = SerperImageSearchProvider("secret", lambda: session)
        raw = await provider.search_pinterest("anime pfp")
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call["url"], "https://google.serper.dev/images")
        self.assertEqual(call["json"], {"q": "anime pfp site:pinterest.com", "num": 10, "page": 1})
        self.assertEqual(call["headers"]["X-API-KEY"], "secret")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertFalse(call["allow_redirects"])
        self.assertEqual(raw[0], PinterestImage("https://i.pinimg.com/originals/ab/cd/ef/anime0.jpg",
                                                "https://www.pinterest.com/pin/5000/", "Anime pfp 0",
                                                "https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9Gc0"))
        self.assertEqual(filter_results(raw)[0].thumbnail_url,
                         "https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9Gc0")
        self.assertEqual(len(filter_results(raw)), 10)

    async def test_next_page_when_few_usable(self):
        first = serper_payload(6)
        first["images"] += [serper_item(0), serper_item(99, link="https://example.com/x")]  # dup + nem Pinterest
        session = _FakeSession([_FakeResponse(200, first), _FakeResponse(200, serper_payload(10, 6))])
        raw = await SerperImageSearchProvider("k", lambda: session).search_pinterest("catboy pfp")
        self.assertEqual([c["json"]["page"] for c in session.calls], [1, 2])
        self.assertEqual(len(filter_results(raw)), 10)

    async def test_stops_on_empty_page_and_caps_requests(self):
        session = _FakeSession([_FakeResponse(200, serper_payload(2)), _FakeResponse(200, {"images": []})])
        raw = await SerperImageSearchProvider("k", lambda: session).search_pinterest("rare pfp")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(len(filter_results(raw)), 2)

        session = _FakeSession([_FakeResponse(200, serper_payload(1, i)) for i in range(10)])
        await SerperImageSearchProvider("k", lambda: session).search_pinterest("rare pfp")
        self.assertEqual(len(session.calls), SerperImageSearchProvider.MAX_PAGES)

    async def test_image_url_fallback_to_thumbnail(self):
        payload = {"images": [
            serper_item(1, imageUrl="https://cdn.example.com/render?id=1"),    # nem kép URL
            serper_item(2, imageUrl="http://127.0.0.1/a.jpg"),                 # SSRF
            serper_item(3, imageUrl="", thumbnailUrl="file:///etc/passwd"),    # semmi sem jó
        ]}
        session = _FakeSession([_FakeResponse(200, payload)] * 3)
        raw = await SerperImageSearchProvider("k", lambda: session).search_pinterest("x pfp")
        self.assertTrue(raw[0].image_url.startswith("https://encrypted-tbn0.gstatic.com/"))
        self.assertTrue(raw[1].image_url.startswith("https://encrypted-tbn0.gstatic.com/"))
        self.assertEqual(raw[2].image_url, "")
        self.assertEqual(len(filter_results(raw[:3])), 2)

    async def test_non_pinterest_and_explicit_results_dropped(self):
        payload = {"images": [
            serper_item(1, link="https://www.google.com/url?q=https://pinterest.com/pin/1"),
            serper_item(2, link="https://pinterest.com.evil.io/pin/2/"),
            serper_item(3, title="NSFW hentai pfp"),
            serper_item(4, link="https://hu.pinterest.com/pin/5004/?utm_source=google"),
        ]}
        session = _FakeSession([_FakeResponse(200, payload)] * 3)
        raw = await SerperImageSearchProvider("k", lambda: session).search_pinterest("x pfp")
        self.assertEqual([i.source_url for i in filter_results(raw)], ["https://hu.pinterest.com/pin/5004/"])

    async def test_malformed_payload(self):
        for payload in ({"images": "nope"}, ["x"], {"images": [None, 1, "x"]}, {}):
            session = _FakeSession([_FakeResponse(200, payload)])
            raw = await SerperImageSearchProvider("k", lambda: session).search_pinterest("a pfp")
            self.assertEqual(filter_results(raw), [])

    async def test_http_errors(self):
        cases = [
            (_FakeResponse(401, {}), ImageSearchUnavailable),
            (_FakeResponse(403, {}), ImageSearchUnavailable),
            (_FakeResponse(429, {}), ImageSearchError),
            (_FakeResponse(500, {}), ImageSearchError),
            (asyncio.TimeoutError(), ImageSearchTimeout),
            (aiohttp.ClientConnectionError("down"), ImageSearchError),
        ]
        for response, exc_type in cases:
            provider = SerperImageSearchProvider("k", lambda r=response: _FakeSession([r]))
            with self.assertRaises(exc_type):
                await provider.search_pinterest("a pfp")

    async def test_closed_session(self):
        with self.assertRaises(ImageSearchUnavailable):
            await SerperImageSearchProvider("k", lambda: None).search_pinterest("a pfp")

    def test_build_provider(self):
        self.assertIsInstance(build_provider("serper", "key", lambda: None), SerperImageSearchProvider)
        self.assertIsInstance(build_provider("", "key", lambda: None), SerperImageSearchProvider)
        self.assertIsInstance(build_provider("serper", "", lambda: None), DisabledProvider)
        self.assertIsInstance(build_provider("brave", "key", lambda: None), DisabledProvider)


# ============================================================
# FAKE DISCORD / IMAGE HELPERS
# ============================================================

def jpeg_for(url: str) -> bytes:
    """Determinisztikus, URL-enként különböző 'JPEG' bájtok (érvényes JPEG fejléccel)."""
    return b"\xff\xd8\xff\xe0" + url.encode()


class _FakeImageResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self.status = status
        self.headers = {"Content-Type": "image/jpeg"}
        self.content_length = len(data)
        self.content = self
        self._data = data

    def iter_chunked(self, size: int):
        async def gen():
            yield self._data
        return gen()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeImageSession:
    """aiohttp session helyett: minden kép-URL-re egyedi JPEG-et ad, és számolja a letöltéseket."""

    closed = False

    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        self.requests: list[str] = []

    def get(self, url, **kwargs):
        self.requests.append(url)
        if url in self.fail:
            return _FakeImageResponse(b"", status=404)
        return _FakeImageResponse(jpeg_for(url))

    async def close(self):
        self.closed = True


def make_fetcher(session: FakeImageSession | None = None) -> tuple[ImageFetcher, FakeImageSession]:
    session = session or FakeImageSession()
    return ImageFetcher(session_factory=lambda: session), session


def make_message() -> MagicMock:
    """Egy elküldött Discord üzenet mockja; channel.send újabb üzenetet ad vissza."""
    message = MagicMock()
    message.embeds = [discord.Embed(title="régi oldal")]
    message.edit = AsyncMock()
    message.delete = AsyncMock()
    message.sent_messages = []

    def send(**kwargs):
        new = make_message()
        message.sent_messages.append(new)
        return new

    message.channel.send = AsyncMock(side_effect=send)
    return message


def make_interaction(user_id: int = 1, guild_id: int | None = 42, message: MagicMock | None = None) -> MagicMock:
    interaction = MagicMock()
    interaction.user.id = user_id
    interaction.guild_id = guild_id
    interaction.created_at = discord.utils.utcnow()
    interaction.message = message if message is not None else make_message()
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.is_done = MagicMock(return_value=False)
    interaction.edit_original_response = AsyncMock()
    interaction.followup_messages = []

    def followup(*args, **kwargs):
        new = make_message()
        interaction.followup_messages.append(new)
        return new

    interaction.followup.send = AsyncMock(side_effect=followup)
    return interaction


def meowcord(enabled: bool = True):
    """Config.is_custom_instance() kényszerítése (Meowcord / hivatalos Discord mód)."""
    # Patch both: BOT_PLATFORM from the real .env would otherwise decide the mode.
    return patch.multiple(Config, BOT_PLATFORM="dawgcord" if enabled else "discord",
                          DISCORD_API_BASE="https://api.dawgcord.lol/api/v10" if enabled else "")


def file_bytes(file: discord.File) -> bytes:
    return file.fp.getvalue()


# ============================================================
# END-TO-END (Serper HTTP + letöltés + csatolmányok)
# ============================================================

class TestGetPfpEndToEnd(unittest.IsolatedAsyncioTestCase):
    """/search pfp style:anime pfp valódi aiohttp HTTP-hívásokkal egy helyi, Serper-formátumú szerver ellen."""

    async def asyncSetUp(self):
        self.requests: list[dict] = []

        async def images(request: web.Request) -> web.Response:
            if request.headers.get("X-API-KEY") != "test-key":
                return web.json_response({"message": "Unauthorized"}, status=403)
            body = await request.json()
            self.requests.append(body)
            # 1. oldal: 8 jó + 2 zaj (duplikátum, nem Pinterest) -> kell a 2. oldal is
            if body.get("page", 1) == 1:
                items = [serper_item(i) for i in range(8)]
                items += [serper_item(3, imageUrl="https://i.pinimg.com/736x/ab/cd/ef/anime3.jpg"),
                          serper_item(50, link="https://www.example.com/anime")]
            else:
                items = [serper_item(i) for i in range(8, 18)]
            return web.json_response({"searchParameters": {"q": body["q"], "type": "images"},
                                      "images": items, "credits": 1})

        app = web.Application()
        app.router.add_post("/images", images)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.session = aiohttp.ClientSession()
        provider = SerperImageSearchProvider("test-key", lambda: self.session,
                                             endpoint=f"http://127.0.0.1:{port}/images")
        self.fetcher, self.image_session = make_fetcher()
        self.cog = ImageSearchCog(MagicMock(), ImageSearchService(provider, TTLCache(ttl=900)), self.fetcher)
        FIRST_N.start()
        self.addCleanup(FIRST_N.stop)

    async def asyncTearDown(self):
        await self.session.close()
        await self.runner.cleanup()

    async def test_anime_pfp_one_message_ten_images(self):
        interaction = make_interaction(user_id=1)
        await self.cog.pfp.callback(self.cog, interaction, "anime pfp")

        # 30-as találati készlet: mind a 3 oldalt lekéri (a 3. oldal itt csak duplikátum)
        self.assertEqual([r["q"] for r in self.requests], ["anime pfp site:pinterest.com"] * 3)
        self.assertEqual([r["page"] for r in self.requests], [1, 2, 3])
        interaction.followup.send.assert_awaited_once()  # egyetlen üzenet
        content = interaction.followup.send.call_args.args[0]
        files = interaction.followup.send.call_args.kwargs["files"]
        self.assertEqual(content, "**anime pfp** (10 kép a 18 találatból)")
        self.assertEqual([f.filename for f in files], [f"pfp_{n}.jpg" for n in range(1, 11)])
        self.assertEqual(len({file_bytes(f) for f in files}), 10)  # 10 különböző kép
        self.assertNotIn("embed", interaction.followup.send.call_args.kwargs)
        self.assertNotIn("view", interaction.followup.send.call_args.kwargs)
        self.assertEqual(len(self.image_session.requests), 10)

        # Ugyanaz a query 15 percen belül: keresési és kép cache, nincs új kérés
        again = make_interaction(user_id=3)
        await self.cog.pfp.callback(self.cog, again, "Anime  PFP")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(len(self.image_session.requests), 10)
        self.assertEqual(len(again.followup.send.call_args.kwargs["files"]), 10)

    async def test_bad_api_key_friendly_error(self):
        self.cog.service = ImageSearchService(SerperImageSearchProvider(
            "wrong-key", lambda: self.session, endpoint=self.cog.service.provider._endpoint))
        interaction = make_interaction()
        with self.assertLogs("bot.image_search", "ERROR"):
            await self.cog.pfp.callback(self.cog, interaction, "anime pfp")
        self.assertEqual(interaction.followup.send.call_args.args[0], MSG_UNAVAILABLE)


class TestMeowcordFollowupFallback(unittest.IsolatedAsyncioTestCase):
    """A main.py Spacebar fallback rétege a csatolmányos followupot csatornaüzenetként küldi tovább."""

    async def test_followup_with_attachment_redirected_with_file(self):
        import main  # a Meowcord compatibility réteg (modul-szintű patchekkel)

        data = jpeg_for("https://i.pinimg.com/originals/x.jpg")
        file = discord.File(io.BytesIO(data), filename="pinterest.jpg")
        embed = discord.Embed(title="📌 Pinterest PFP keresés")
        embed.set_image(url="attachment://pinterest.jpg")
        params = handle_message_parameters(embed=embed, file=file)
        file.fp.read()  # a sikertelen webhook próbálkozás már kiolvasta a streamet

        http = MagicMock()
        http.request = AsyncMock(return_value={"id": "999"})
        ctx = main._InteractionContext(1, 555, http)
        route = SimpleNamespace(method="POST", url="https://api.dawgcord.lol/api/v10/webhooks/1/tok")
        result = await main._interaction_webhook_fallback(
            route, ctx, {"multipart": params.multipart, "files": params.files})

        self.assertEqual(result, {"id": "999"})
        sent_route = http.request.call_args.args[0]
        self.assertEqual((sent_route.method, sent_route.path), ("POST", "/channels/{channel_id}/messages"))
        kwargs = http.request.call_args.kwargs
        payload = json.loads(next(f["value"] for f in kwargs["form"] if f["name"] == "payload_json"))
        self.assertEqual(payload["embeds"][0]["image"]["url"], "attachment://pinterest.jpg")
        self.assertEqual(payload["attachments"], [{"id": 0, "filename": "pinterest.jpg"}])
        file_field = next(f for f in kwargs["form"] if f["name"] == "files[0]")
        self.assertEqual(file_field["filename"], "pinterest.jpg")
        self.assertEqual(kwargs["files"][0].fp.read(), data)  # visszatekerve, nem üres feltöltés


# ============================================================
# COG
# ============================================================

FIRST_N = patch("bot.cogs.image_search.random.sample", lambda pool, k: pool[:k])  # determinisztikus választás


class TestGetPfpCommand(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FIRST_N.start()
        self.addCleanup(FIRST_N.stop)
        self.bot = MagicMock()
        self.provider = FakeProvider([pin(i) for i in range(12)])
        self.fetcher, self.image_session = make_fetcher()
        self.cog = ImageSearchCog(self.bot, ImageSearchService(self.provider), self.fetcher)

    async def run_pfp(self, style: str, interaction: MagicMock | None = None) -> MagicMock:
        interaction = interaction or make_interaction()
        await self.cog.pfp.callback(self.cog, interaction, style)
        return interaction

    def sent_files(self, interaction: MagicMock) -> list[discord.File]:
        return interaction.followup.send.call_args.kwargs["files"]

    async def test_anime_pfp_ten_images(self):
        interaction = await self.run_pfp("anime pfp")
        interaction.response.defer.assert_awaited_once()
        self.assertEqual(self.provider.calls, ["anime pfp"])
        files = self.sent_files(interaction)
        self.assertEqual(len(files), 10)
        self.assertEqual(file_bytes(files[0]), jpeg_for(pin(0).image_url))
        self.assertIn("**anime pfp**", interaction.followup.send.call_args.args[0])

    async def test_failed_downloads_skipped(self):
        self.image_session.fail = {pin(0).image_url, pin(5).image_url}
        with self.assertLogs("bot.image_search", "INFO"):
            interaction = await self.run_pfp("anime pfp")
        files = self.sent_files(interaction)
        self.assertEqual([f.filename for f in files], [f"pfp_{n}.jpg" for n in range(1, 9)])
        self.assertIn("(8 kép a 12 találatból)", interaction.followup.send.call_args.args[0])

    async def test_all_downloads_fail(self):
        self.image_session.fail = {pin(i).image_url for i in range(12)}
        with self.assertLogs("bot.image_search", "INFO"):
            interaction = await self.run_pfp("anime pfp")
        self.assertEqual(interaction.followup.send.call_args.args[0], MSG_NO_IMAGE)

    async def test_random_ten_from_whole_pool(self):
        with patch("bot.cogs.image_search.random.sample", side_effect=lambda pool, k: pool[-k:]) as sample:
            interaction = await self.run_pfp("anime pfp")
        pool, k = sample.call_args.args
        self.assertEqual((len(pool), k), (12, 10))  # a teljes készletből választ, nem az első 10-ből
        self.assertEqual(file_bytes(self.sent_files(interaction)[0]), jpeg_for(pin(2).image_url))

    async def test_banner(self):
        interaction = make_interaction()
        await self.cog.banner.callback(self.cog, interaction, "anime")
        self.assertEqual(self.provider.calls, ["anime banner"])
        self.assertEqual(self.sent_files(interaction)[0].filename, "banner_1.jpg")
        self.assertIn("**anime banner**", interaction.followup.send.call_args.args[0])

    async def test_banner_has_cooldown_and_nsfw_filter(self):
        self.assertTrue(await self.cog.banner._check_can_run(make_interaction(user_id=1)))
        with self.assertRaises(app_commands.CommandOnCooldown):
            await self.cog.banner._check_can_run(make_interaction(user_id=1))
        interaction = make_interaction()
        await self.cog.banner.callback(self.cog, interaction, "nsfw banner")
        interaction.response.send_message.assert_awaited_once_with(MSG_NSFW, ephemeral=True)

    async def test_catboy_adds_nothing_extra(self):
        await self.run_pfp("catboy pfp")
        await self.run_pfp("blue anime")
        self.assertEqual(self.provider.calls, ["catboy pfp", "blue anime pfp"])

    async def test_same_query_twice_uses_cache(self):
        await self.run_pfp("anime pfp")
        interaction = await self.run_pfp("anime pfp")
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(len(self.sent_files(interaction)), 10)
        self.assertEqual(len(self.image_session.requests), 10)  # a képek byte cache-ből jönnek

    async def test_no_results(self):
        self.provider.results = []
        interaction = await self.run_pfp("anime something")
        content = interaction.followup.send.call_args.args[0]
        self.assertIn("Nem találtam megfelelő Pinterest képet erre", content)
        self.assertIn("anime something", content)
        self.assertNotIn("files", interaction.followup.send.call_args.kwargs)

    async def test_provider_timeout_no_crash(self):
        self.cog.service = ImageSearchService(FakeProvider(delay=1.0), timeout=0.05)
        with self.assertLogs("bot.image_search", "WARNING"):
            interaction = await self.run_pfp("anime pfp")
        interaction.followup.send.assert_awaited_once()
        self.assertEqual(interaction.followup.send.call_args.args[0], MSG_TIMEOUT)

    async def test_provider_error_hides_exception(self):
        for exc in (ImageSearchError("secret internal detail"), RuntimeError("secret internal detail")):
            self.cog.service = ImageSearchService(FakeProvider(exc=exc))
            with self.assertLogs("bot.image_search", "ERROR") as logs:
                interaction = await self.run_pfp("anime pfp")
            self.assertEqual(interaction.followup.send.call_args.args[0], MSG_UNAVAILABLE)
            self.assertIs(logs.records[0].exc_info[1], exc)  # a teljes hiba csak a logba kerül
            self.assertNotIn("secret", str(interaction.followup.send.call_args))

    async def test_nsfw_refused_before_search(self):
        interaction = await self.run_pfp("nsfw anime pfp")
        interaction.response.send_message.assert_awaited_once_with(MSG_NSFW, ephemeral=True)
        interaction.response.defer.assert_not_awaited()
        self.assertEqual(self.provider.calls, [])

    async def test_mentions_not_pinged(self):
        self.provider.results = []
        interaction = await self.run_pfp("@everyone cats")
        kwargs = interaction.followup.send.call_args.kwargs
        self.assertEqual(kwargs["allowed_mentions"].everyone, False)
        self.assertNotIn("@everyone", interaction.followup.send.call_args.args[0])

    async def test_user_and_guild_cooldown(self):
        first = make_interaction(user_id=1)
        self.assertTrue(await self.cog.pfp._check_can_run(first))
        with self.assertRaises(app_commands.CommandOnCooldown):
            await self.cog.pfp._check_can_run(make_interaction(user_id=1))
        # Más felhasználók ugyanabban a szerverben a szerverkeretig (6/perc) futhatnak
        for uid in range(2, 7):
            self.assertTrue(await self.cog.pfp._check_can_run(make_interaction(user_id=uid)))
        with self.assertRaises(app_commands.CommandOnCooldown):
            await self.cog.pfp._check_can_run(make_interaction(user_id=99))
        # Más szerver külön keretet kap
        self.assertTrue(await self.cog.pfp._check_can_run(make_interaction(user_id=100, guild_id=7)))

    async def test_cog_unload_closes_download_session(self):
        await self.cog.cog_unload()
        self.assertFalse(self.image_session.closed)  # még nem jött létre session -> nincs mit zárni
        await self.fetcher.fetch(pin(1))
        await self.cog.cog_unload()
        self.assertTrue(self.image_session.closed)


class TestCommandRegistration(unittest.IsolatedAsyncioTestCase):
    async def test_get_group_registered_once(self):
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        await bot.add_cog(ImageSearchCog(bot, ImageSearchService(FakeProvider()), make_fetcher()[0]))
        names = [c.name for c in bot.tree.get_commands()]
        self.assertEqual(names.count("search"), 1)
        group = bot.tree.get_command("search")
        self.assertIsInstance(group, app_commands.Group)
        self.assertEqual(sorted(c.name for c in group.commands), ["banner", "pfp"])
        style = group.get_command("pfp").get_parameter("style")
        self.assertTrue(style.required)
        self.assertEqual(style.type, discord.AppCommandOptionType.string)
        await bot.close()

    def test_no_other_cog_defines_get(self):
        cogs_dir = Path(__file__).resolve().parent.parent / "bot" / "cogs"
        pattern = re.compile(r"""name\s*=\s*["']search["']""")
        owners = [p.name for p in cogs_dir.glob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(owners, ["image_search.py"])


if __name__ == "__main__":
    unittest.main()
