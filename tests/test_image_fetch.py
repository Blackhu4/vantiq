"""
Tests for downloading Pinterest images as Discord / Meowcord attachments.
Covers:
- download over real HTTP (local aiohttp server): content type, size limits, magic bytes
- redirects followed manually, every hop re-validated (SSRF), redirect limit, timeout
- DNS resolver that only allows public IPs
- size/TTL limited byte cache, original -> thumbnail -> None fallback chain
"""

from __future__ import annotations

import asyncio
import socket
import unittest

import aiohttp
from aiohttp import web

from bot.services.image_fetch import (
    DownloadedImage,
    ImageByteCache,
    ImageDownloadError,
    ImageFetcher,
    PublicOnlyResolver,
    download_image,
    sniff_image_type,
)
from bot.services.image_search import PinterestImage, is_safe_public_url

JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-body" * 10
PNG = b"\x89PNG\r\n\x1a\n" + b"png-body" * 10
GIF = b"GIF89a" + b"gif-body" * 10
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"webp-body" * 10


class LocalImageServer:
    """Helyi HTTP szerver; a validator csak ezt a szervert engedi a publikus URL-ek mellett."""

    def __init__(self) -> None:
        self.hits: dict[str, int] = {}
        self.app = web.Application()
        self.app.router.add_get("/{name}", self.handle)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        self.hits[name] = self.hits.get(name, 0) + 1
        routes = {
            "a.jpg": lambda: web.Response(body=JPEG, content_type="image/jpeg"),
            "b.png": lambda: web.Response(body=PNG, content_type="image/png"),
            "c.gif": lambda: web.Response(body=GIF, content_type="image/gif"),
            "d.webp": lambda: web.Response(body=WEBP, content_type="image/webp"),
            "charset.jpg": lambda: web.Response(body=JPEG, headers={"Content-Type": "image/jpeg; charset=binary"}),
            "lying.jpg": lambda: web.Response(body=PNG, content_type="image/jpeg"),   # valójában PNG
            "html.jpg": lambda: web.Response(text="<html>", content_type="text/html"),
            "svg.svg": lambda: web.Response(text="<svg/>", content_type="image/svg+xml"),
            "fake.jpg": lambda: web.Response(body=b"not an image at all", content_type="image/jpeg"),
            "big.jpg": lambda: web.Response(body=JPEG + b"x" * 5000, content_type="image/jpeg"),
            "missing.jpg": lambda: web.Response(status=404),
            "redirect": lambda: web.HTTPFound(f"{self.base}/b.png"),
            "relative": lambda: web.HTTPMovedPermanently("/a.jpg"),
            "to-metadata": lambda: web.HTTPFound("http://169.254.169.254/latest/meta-data/"),
            "to-localhost": lambda: web.HTTPTemporaryRedirect("http://localhost/a.jpg"),
            "to-file": lambda: web.HTTPFound("file:///etc/passwd"),
            "loop": lambda: web.HTTPFound(f"{self.base}/loop"),
            "no-location": lambda: web.Response(status=302),
        }
        if name == "slow.jpg":
            await asyncio.sleep(2)
            return web.Response(body=JPEG, content_type="image/jpeg")
        if name == "chunked.jpg":  # nincs Content-Length, streamelve túl nagy
            resp = web.StreamResponse(headers={"Content-Type": "image/jpeg"})
            await resp.prepare(request)
            await resp.write(JPEG)
            for _ in range(10):
                await resp.write(b"x" * 1000)
            await resp.write_eof()
            return resp
        factory = routes.get(name)
        if factory is None:
            return web.Response(status=404)
        result = factory()
        if isinstance(result, web.HTTPException):
            return web.Response(status=result.status, headers=result.headers)
        return result

    async def start(self) -> None:
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"

    def validator(self, url: str) -> bool:
        return url.startswith(self.base + "/") or is_safe_public_url(url)

    async def close(self) -> None:
        await self.runner.cleanup()


class ServerTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = LocalImageServer()
        await self.server.start()
        self.session = aiohttp.ClientSession()

    async def asyncTearDown(self):
        await self.session.close()
        await self.server.close()

    async def dl(self, name: str, **kwargs) -> DownloadedImage:
        kwargs.setdefault("url_validator", self.server.validator)
        return await download_image(self.session, f"{self.server.base}/{name}", **kwargs)


class TestDownloadImage(ServerTestCase):
    async def test_formats_and_filenames(self):
        cases = {"a.jpg": ("image/jpeg", "pinterest.jpg", JPEG), "b.png": ("image/png", "pinterest.png", PNG),
                 "c.gif": ("image/gif", "pinterest.gif", GIF), "d.webp": ("image/webp", "pinterest.webp", WEBP),
                 "charset.jpg": ("image/jpeg", "pinterest.jpg", JPEG)}
        for name, (ctype, filename, data) in cases.items():
            image = await self.dl(name)
            self.assertEqual((image.content_type, image.filename, image.data), (ctype, filename, data), name)

    async def test_real_type_wins_over_header(self):
        image = await self.dl("lying.jpg")
        self.assertEqual(image.filename, "pinterest.png")

    async def test_rejected(self):
        for name in ("html.jpg", "svg.svg", "fake.jpg", "missing.jpg", "no-location"):
            with self.assertRaises(ImageDownloadError, msg=name):
                await self.dl(name)

    async def test_size_limit(self):
        with self.assertRaises(ImageDownloadError):
            await self.dl("big.jpg", max_bytes=1000)      # Content-Length alapján
        with self.assertRaises(ImageDownloadError):
            await self.dl("chunked.jpg", max_bytes=2000)  # letöltés közben
        self.assertEqual((await self.dl("big.jpg", max_bytes=10_000)).content_type, "image/jpeg")

    async def test_timeout(self):
        with self.assertRaises(ImageDownloadError):
            await self.dl("slow.jpg", timeout=0.2)

    async def test_redirects_revalidated(self):
        self.assertEqual((await self.dl("redirect")).data, PNG)
        self.assertEqual((await self.dl("relative")).data, JPEG)
        for name in ("to-metadata", "to-localhost", "to-file", "loop"):
            with self.assertRaises(ImageDownloadError, msg=name):
                await self.dl(name)
        self.assertEqual(self.server.hits["loop"], 4)  # 1 + MAX_REDIRECTS, aztán leáll

    async def test_ssrf_urls_never_requested(self):
        for url in ("http://127.0.0.1/a.jpg", "http://localhost/a.jpg", "file:///etc/passwd",
                    "ftp://example.com/a.jpg", "http://169.254.169.254/latest/meta-data/",
                    "http://10.0.0.1/a.jpg", "http://[::1]/a.jpg"):
            with self.assertRaises(ImageDownloadError, msg=url):
                await download_image(self.session, url)  # alapértelmezett SSRF validator


class TestPublicOnlyResolver(unittest.IsolatedAsyncioTestCase):
    class _Inner:
        def __init__(self, ips):
            self.ips = ips

        async def resolve(self, host, port=0, family=socket.AF_INET):
            return [{"hostname": host, "host": ip, "port": port, "family": family, "proto": 0, "flags": 0}
                    for ip in self.ips]

        async def close(self):
            pass

    async def test_private_ips_filtered(self):
        resolver = PublicOnlyResolver(self._Inner(["10.0.0.1", "151.101.0.84", "127.0.0.1", "::ffff:192.168.0.1"]))
        self.assertEqual([r["host"] for r in await resolver.resolve("i.pinimg.com", 443)], ["151.101.0.84"])

    async def test_only_private_raises(self):
        for ips in (["127.0.0.1"], ["169.254.169.254"], ["192.168.1.10", "fd00::1"], []):
            with self.assertRaises(OSError):
                await PublicOnlyResolver(self._Inner(ips)).resolve("evil.example", 80)

    async def test_session_refuses_rebinding_host(self):
        connector = aiohttp.TCPConnector(resolver=PublicOnlyResolver(self._Inner(["127.0.0.1"])))
        async with aiohttp.ClientSession(connector=connector) as session:
            with self.assertRaises(ImageDownloadError):
                await download_image(session, "http://127.0.0.1.nip.io/a.jpg")


class TestImageByteCache(unittest.TestCase):
    def test_ttl_and_total_size(self):
        now = [0.0]
        cache = ImageByteCache(max_bytes=250, ttl=600, clock=lambda: now[0])
        img = lambda n: DownloadedImage(bytes([0xFF, 0xD8, 0xFF]) + b"x" * (n - 3), "image/jpeg")
        cache.set("a", img(100))
        cache.set("b", img(100))
        self.assertIsNotNone(cache.get("a"))   # "a" a legfrissebb
        cache.set("c", img(100))                # 300 > 250 -> "b" kiesik
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.total_bytes, 200)
        cache.set("huge", img(1000))            # nagyobb mint a teljes keret: nem tárolja
        self.assertIsNone(cache.get("huge"))
        now[0] = 601
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.total_bytes, 100)
        self.assertEqual(len(cache), 1)

    def test_sniff(self):
        self.assertEqual(sniff_image_type(JPEG), "image/jpeg")
        self.assertEqual(sniff_image_type(WEBP), "image/webp")
        self.assertIsNone(sniff_image_type(b"<svg/>"))


class TestImageFetcher(ServerTestCase):
    def fetcher(self) -> ImageFetcher:
        return ImageFetcher(session_factory=lambda: self.session, url_validator=self.server.validator)

    async def test_original_then_cache(self):
        fetcher = self.fetcher()
        image = PinterestImage(f"{self.server.base}/a.jpg", "https://www.pinterest.com/pin/1/")
        for _ in range(3):
            self.assertEqual((await fetcher.fetch(image)).data, JPEG)
        self.assertEqual(self.server.hits["a.jpg"], 1)

    async def test_thumbnail_fallback(self):
        fetcher = self.fetcher()
        image = PinterestImage(f"{self.server.base}/missing.jpg", "https://www.pinterest.com/pin/1/",
                               thumbnail_url=f"{self.server.base}/b.png")
        with self.assertLogs("bot.image_search", "INFO"):
            downloaded = await fetcher.fetch(image)
        self.assertEqual(downloaded.filename, "pinterest.png")

    async def test_everything_fails_returns_none(self):
        fetcher = self.fetcher()
        image = PinterestImage(f"{self.server.base}/html.jpg", "https://www.pinterest.com/pin/1/",
                               thumbnail_url="http://169.254.169.254/x.jpg")
        with self.assertLogs("bot.image_search", "INFO"):
            self.assertIsNone(await fetcher.fetch(image))
        self.assertNotIn("x.jpg", self.server.hits)

    async def test_default_session_uses_public_resolver(self):
        fetcher = ImageFetcher()
        session = fetcher._get_session()
        self.assertIsInstance(session.connector._resolver, PublicOnlyResolver)
        await fetcher.close()
        self.assertTrue(session.closed)


if __name__ == "__main__":
    unittest.main()
