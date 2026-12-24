"""/caption és a közös képszerkesztő pipeline: formátumok, GIF, ékezetek, hosszú szöveg, limitek,
timeout, hibás bájtok, font fallback, cog válaszok."""

from __future__ import annotations

import asyncio
import io
import os
import struct
import sys
import threading
import time
import unittest
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.image import caption as cap  # noqa: E402
from bot.image import media  # noqa: E402
from bot.image.errors import (  # noqa: E402
    InvalidMediaError, MediaBusyError, MediaTooLargeError, NoMediaError, NoTextError,
    ProcessingTimeoutError, TooManyFramesError, UnsupportedMediaError,
)
from bot.image.fonts import FONT_DIR, FONTS, HUNGARIAN_SAMPLE  # noqa: E402
from bot.image.processing import CancelToken, MediaLimits, MediaWorker, open_media  # noqa: E402


def encode(img: Image.Image, fmt: str, **kw) -> bytes:  # noqa: ANN003
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


def picture(size=(320, 200), mode="RGB") -> Image.Image:  # noqa: ANN001
    img = Image.new(mode, size, (40, 120, 200) if mode == "RGB" else (40, 120, 200, 255))
    ImageDraw.Draw(img).ellipse((60, 40, 200, 160), fill=(250, 200, 0))
    return img


def gif_bytes(n=6, size=(200, 120), duration=70) -> bytes:  # noqa: ANN001
    frames = []
    for i in range(n):
        f = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(f).rectangle((i * 20, 30, i * 20 + 40, 90), fill=(255, 0, 0, 255))
        frames.append(f)
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=duration, loop=0, disposal=2)
    return buf.getvalue()


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png_header_only(width: int, height: int) -> bytes:
    """A tiny PNG whose header claims a huge size (decompression bomb probe): ~70 bytes on disk."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(b""))
            + _chunk(b"IEND", b""))


def result_image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


class CaptionFormats(unittest.TestCase):
    def check_static(self, data: bytes) -> None:
        out, ext = cap.caption_job(data, "get real", "futura")
        self.assertEqual(ext, "png")
        img = result_image(out).convert("RGB")
        self.assertEqual(img.width, 320)
        self.assertGreater(img.height, 200)  # caption band on top, image not stretched
        self.assertEqual(img.getpixel((2, 2)), (255, 255, 255))           # white band
        self.assertEqual(img.getpixel((2, img.height - 2)), (40, 120, 200))  # original pixels below
        band = img.crop((0, 0, img.width, img.height - 200))
        self.assertLess(band.convert("L").getextrema()[0], 50)  # black text present

    def test_png(self) -> None:
        self.check_static(encode(picture(), "PNG"))

    def test_jpeg(self) -> None:
        out, _ = cap.caption_job(encode(picture(), "JPEG", quality=95), "get real", "futura")
        img = result_image(out).convert("RGB")
        self.assertEqual(img.size[0], 320)
        r, g, b = img.getpixel((2, img.height - 2))
        self.assertTrue(abs(r - 40) < 12 and abs(g - 120) < 12 and abs(b - 200) < 12)

    def test_webp(self) -> None:
        self.check_static(encode(picture(), "WEBP", lossless=True))

    def test_gif_stays_animated(self) -> None:
        out, ext = cap.caption_job(gif_bytes(n=6, duration=70), "pörgő gif", "impact")
        self.assertEqual(ext, "gif")
        img = Image.open(io.BytesIO(out))
        self.assertEqual(img.n_frames, 6)
        self.assertEqual(img.width, 200)
        self.assertEqual(img.info.get("duration"), 70)
        self.assertEqual(img.info.get("loop"), 0)

    def test_animated_webp_becomes_gif(self) -> None:
        frames = []
        for i in range(3):
            f = picture((120, 80)).convert("RGBA")
            ImageDraw.Draw(f).rectangle((i * 30, 0, i * 30 + 20, 20), fill=(255, 0, 0, 255))
            frames.append(f)
        data = encode(frames[0], "WEBP", save_all=True, append_images=frames[1:], duration=100, lossless=True)
        out, ext = cap.caption_job(data, "anim", "futura")
        self.assertEqual(ext, "gif")
        self.assertEqual(Image.open(io.BytesIO(out)).n_frames, 3)

    def test_transparent_png_keeps_alpha(self) -> None:
        img = Image.new("RGBA", (100, 80), (0, 0, 0, 0))
        out, _ = cap.caption_job(encode(img, "PNG"), "átlátszó", "futura")
        res = result_image(out).convert("RGBA")
        self.assertEqual(res.getpixel((1, res.height - 1))[3], 0)
        self.assertEqual(res.getpixel((1, 1))[3], 255)


class CaptionText(unittest.TestCase):
    def test_hungarian_accents_supported_by_every_offered_font(self) -> None:
        self.assertTrue(FONTS.available(), "no caption font available")
        for spec in FONTS.available():
            self.assertEqual(FONTS.renderable(spec.key, HUNGARIAN_SAMPLE), HUNGARIAN_SAMPLE, spec.key)
        self.assertEqual(cap.prepare_caption_text("  árvíztűrő tükörfúrógép ŐŰ ", "futura"),
                         "árvíztűrő tükörfúrógép ŐŰ")
        out, _ = cap.caption_job(encode(picture(), "PNG"), "árvíztűrő tükörfúrógép", "futura")
        self.assertGreater(result_image(out).height, 200)

    def test_accented_glyphs_render_differently_from_plain(self) -> None:
        font = FONTS.load("futura", 48)
        self.assertNotEqual(bytes(font.getmask("o")), bytes(font.getmask("ő")))
        self.assertNotEqual(bytes(font.getmask("u")), bytes(font.getmask("ű")))

    def test_long_multiline_caption_wraps_and_shrinks(self) -> None:
        text = "ez egy nagyon hosszú felirat ami sok sorba tördelődik " * 8
        layout, _font = cap.layout_caption(text, 400, 300, "futura")
        self.assertGreater(len(layout.lines), 3)
        self.assertLess(layout.font_size, 400 // 10)  # shrunk from the esmBot default (width / 10)
        self.assertLessEqual(layout.block_height, max(300, int(40 * 3.2)))
        for line in layout.lines:
            self.assertLessEqual(_font.getlength(line), layout.text_width)
        explicit, _ = cap.layout_caption("első sor\nmásodik sor", 400, 300, "futura")
        self.assertEqual(explicit.lines, ["első sor", "második sor"])
        word, f2 = cap.layout_caption("a" * 120, 200, 200, "futura")  # one huge word is broken up
        self.assertTrue(all(f2.getlength(line) <= word.text_width for line in word.lines))

    def test_empty_and_emoji_only_text(self) -> None:
        with self.assertRaises(NoTextError) as ctx:
            cap.prepare_caption_text("   ", "futura")
        self.assertEqual(ctx.exception.user_message, "❌ Adj meg caption szöveget.")
        with self.assertRaises(NoTextError):
            cap.prepare_caption_text("🔥🔥", "futura")
        self.assertEqual(cap.prepare_caption_text("lol 🔥", "futura"), "lol")

    def test_font_fallback(self) -> None:
        self.assertEqual(FONTS.resolve("comic sans ms"), FONTS.default_key)
        self.assertEqual(FONTS.resolve(None), "futura")
        self.assertEqual(FONTS.resolve("IMPACT"), "impact")
        for spec in FONTS.available():
            path = next(c for c in spec.candidates if (FONT_DIR / c).is_file() or os.path.isabs(c))
            self.assertTrue((FONT_DIR / path).is_file() or os.path.isfile(path))
        out, _ = cap.caption_job(encode(picture(), "PNG"), "x", "nincs-ilyen-font")
        self.assertTrue(out.startswith(b"\x89PNG"))


class Limits(unittest.TestCase):
    def test_unsupported_file(self) -> None:
        with self.assertRaises(UnsupportedMediaError) as ctx:
            open_media(encode(picture(), "BMP"))
        self.assertEqual(ctx.exception.user_message, "❌ Ez a fájltípus nem támogatott. (PNG, JPEG, WebP vagy GIF kell)")
        with self.assertRaises(UnsupportedMediaError):
            media.validate_bytes(b"%PDF-1.7 hello", MediaLimits(), claimed_image=False)
        pdf = SimpleNamespace(size=100, content_type="application/pdf", filename="a.pdf")
        with self.assertRaises(UnsupportedMediaError):
            media.check_attachment_metadata(pdf)  # type: ignore[arg-type]
        svg = SimpleNamespace(size=100, content_type="image/svg+xml", filename="a.svg")
        with self.assertRaises(UnsupportedMediaError):
            media.check_attachment_metadata(svg)  # type: ignore[arg-type]

    def test_too_large_bytes(self) -> None:
        limits = MediaLimits(max_input_bytes=1000)
        with self.assertRaises(MediaTooLargeError) as ctx:
            open_media(encode(picture(), "PNG") + b"\0" * 2000, limits)
        self.assertTrue(ctx.exception.user_message.startswith("⚠️ A kép túl nagy"))
        big = SimpleNamespace(size=50 * 1024 * 1024, content_type="image/png", filename="a.png")
        with self.assertRaises(MediaTooLargeError):
            media.check_attachment_metadata(big)  # type: ignore[arg-type]

    def test_too_large_dimensions_rejected_before_decoding(self) -> None:
        for side in (9000, 60000):  # 9000: our own limit; 60000: Pillow's bomb guard -> same friendly error
            with self.assertRaises(MediaTooLargeError):
                open_media(png_header_only(side, side))  # header only, never decoded
        with self.assertRaises(MediaTooLargeError):
            open_media(encode(Image.new("RGB", (5000, 10)), "PNG"))

    def test_too_many_gif_frames(self) -> None:
        with self.assertRaises(TooManyFramesError):
            open_media(gif_bytes(n=12), MediaLimits(max_frames=10))

    def test_animation_pixel_budget_downscales(self) -> None:
        loaded = open_media(gif_bytes(n=10, size=(400, 400)), MediaLimits(max_animated_pixels=200_000))
        w, h = loaded.size
        self.assertLessEqual(w * h * 10, 200_000)

    def test_broken_bytes(self) -> None:
        good = encode(picture(), "PNG")
        with self.assertRaises(InvalidMediaError) as ctx:
            open_media(good[:60] + b"garbage" * 20)
        self.assertEqual(ctx.exception.user_message, "❌ A fájl sérült, vagy nem érvényes kép.")
        with self.assertRaises(InvalidMediaError):
            open_media(b"")
        with self.assertRaises(InvalidMediaError):
            media.validate_bytes(b"not an image", MediaLimits(), claimed_image=True)


class Worker(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_stops_thread(self) -> None:
        finished = threading.Event()

        def slow(token: CancelToken) -> str:
            try:
                for _ in range(500):
                    token.check()
                    time.sleep(0.01)
                return "done"
            finally:
                finished.set()

        worker = MediaWorker(max_concurrent=1)
        started = time.monotonic()
        with self.assertRaises(ProcessingTimeoutError) as ctx:
            await worker.run(slow, timeout=0.2)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(ctx.exception.user_message, "⚠️ A képfeldolgozás túl sokáig tartott.")
        await asyncio.to_thread(finished.wait, 2)
        self.assertTrue(finished.is_set())  # the thread really stopped, not left spinning
        await asyncio.sleep(0.05)
        self.assertEqual(await worker.run(lambda token: "ok", timeout=1), "ok")  # slot released

    async def test_event_loop_not_blocked(self) -> None:
        worker = MediaWorker()
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.01)

        t = asyncio.create_task(ticker())
        await worker.run(lambda token: time.sleep(0.3), timeout=2)
        t.cancel()
        self.assertGreater(ticks, 10)

    async def test_busy(self) -> None:
        worker = MediaWorker(max_concurrent=1, queue_timeout=0.05)
        gate = threading.Event()
        first = asyncio.create_task(worker.run(lambda token: gate.wait(2), timeout=3))
        await asyncio.sleep(0.05)
        with self.assertRaises(MediaBusyError):
            await worker.run(lambda token: None, timeout=1)
        gate.set()
        await first

    async def test_real_job_in_worker(self) -> None:
        out, ext = await MediaWorker().run(cap.caption_job, encode(picture(), "PNG"), "teszt", "roboto",
                                           MediaLimits(), timeout=10)
        self.assertEqual(ext, "png")


# ---------------------------------------------------------------------------- cog
class FakeAttachment:
    def __init__(self, data: bytes, filename: str, content_type: str | None) -> None:
        self._data, self.filename, self.content_type, self.size = data, filename, content_type, len(data)

    async def read(self) -> bytes:
        return self._data


def fake_interaction(attach_files: bool = True):  # noqa: ANN201
    perms = discord.Permissions(attach_files=attach_files, send_messages=True)
    channel = MagicMock(spec=discord.TextChannel)
    channel.permissions_for = lambda _m: perms
    guild = SimpleNamespace(me=object(), get_member=lambda i: SimpleNamespace(display_name="Béla"),
                            get_role=lambda i: None, get_channel=lambda i: None)
    response = SimpleNamespace(done=False, sent=[])
    response.is_done = lambda: response.done

    async def send_message(content=None, **kw):  # noqa: ANN001,ANN003
        response.done = True
        response.sent.append((content, kw))

    async def defer(**kw):  # noqa: ANN003
        response.done = True

    response.send_message, response.defer = send_message, defer
    followup = SimpleNamespace(sent=[])

    async def fsend(content=None, **kw):  # noqa: ANN001,ANN003
        followup.sent.append((content, kw))

    followup.send = fsend
    return SimpleNamespace(user=SimpleNamespace(id=42), guild=guild, guild_id=1, channel=channel, extras={},
                           created_at=discord.utils.utcnow(),
                           response=response, followup=followup,
                            app_permissions=discord.Permissions.none())


def fake_bot(lang="hu"):
    return SimpleNamespace(db=SimpleNamespace(get_language=AsyncMock(return_value=lang)))


class CaptionCog(unittest.IsolatedAsyncioTestCase):
    def cog(self):  # noqa: ANN201
        from bot.cogs.image_editing import ImageEditingCog
        return ImageEditingCog(fake_bot())

    async def test_success_sends_attachment(self) -> None:
        inter = fake_interaction()
        att = FakeAttachment(encode(picture(), "PNG"), "meme.png", "image/png")
        await self.cog().run_caption(inter, text="get real", image=att, font="futura", link=None)  # type: ignore[arg-type]
        self.assertEqual(len(inter.followup.sent), 1)
        file = inter.followup.sent[0][1]["file"]
        self.assertEqual(file.filename, "caption.png")

    async def test_gif_attachment(self) -> None:
        inter = fake_interaction()
        att = FakeAttachment(gif_bytes(), "a.gif", "image/gif")
        await self.cog().run_caption(inter, text="gif", image=att, font=None, link=None)  # type: ignore[arg-type]
        self.assertEqual(inter.followup.sent[0][1]["file"].filename, "caption.gif")

    async def test_errors_are_friendly(self) -> None:
        cases = [
            (dict(text="x", image=None, font=None, link=None), "❌ Adj meg egy képet (PNG, JPEG, WebP vagy GIF)."),
            (dict(text="   ", image=FakeAttachment(b"x", "a.png", "image/png"), font=None, link=None),
             "❌ Adj meg caption szöveget."),
            (dict(text="x", image=FakeAttachment(b"%PDF", "a.pdf", "application/pdf"), font=None, link=None),
             "❌ Ez a fájltípus nem támogatott. (PNG, JPEG, WebP vagy GIF kell)"),
            (dict(text="x", image=FakeAttachment(b"\x89PNG\r\n\x1a\nbroken", "a.png", "image/png"), font=None,
                  link=None), "❌ A fájl sérült, vagy nem érvényes kép."),
        ]
        for kwargs, expected in cases:
            inter = fake_interaction()
            await self.cog().run_caption(inter, **kwargs)  # type: ignore[arg-type]
            sent = inter.response.sent + inter.followup.sent
            self.assertEqual(sent[0][0], expected, kwargs)
            self.assertTrue(sent[0][1]["ephemeral"])

    async def test_too_large_and_timeout_messages(self) -> None:
        from bot.cogs.image_editing import ImageEditingCog
        inter = fake_interaction()
        cog = ImageEditingCog(fake_bot(), limits=MediaLimits(max_input_bytes=100))
        await cog.run_caption(inter, text="x", image=FakeAttachment(encode(picture(), "PNG"), "a.png", "image/png"),  # type: ignore[arg-type]
                              font=None, link=None)
        self.assertTrue(inter.response.sent[0][0].startswith("⚠️ A kép túl nagy"))

        inter = fake_interaction()
        worker = MediaWorker()
        worker.run = AsyncMock(side_effect=ProcessingTimeoutError())  # type: ignore[method-assign]
        cog = ImageEditingCog(fake_bot(), worker=worker)
        await cog.run_caption(inter, text="x", image=FakeAttachment(encode(picture(), "PNG"), "a.png", "image/png"),  # type: ignore[arg-type]
                              font=None, link=None)
        self.assertEqual(inter.followup.sent[0][0], "⚠️ A képfeldolgozás túl sokáig tartott.")
        self.assertEqual(cog._running, set())

    async def test_unexpected_error_is_logged_not_leaked(self) -> None:
        from bot.cogs.image_editing import ImageEditingCog
        worker = MediaWorker()
        worker.run = AsyncMock(side_effect=RuntimeError("secret internals"))  # type: ignore[method-assign]
        inter = fake_interaction()
        with self.assertLogs("bot.image", "ERROR"):
            await ImageEditingCog(fake_bot(), worker=worker).run_caption(
                inter, text="x", image=FakeAttachment(encode(picture(), "PNG"), "a.png", "image/png"),  # type: ignore[arg-type]
                font=None, link=None)
        self.assertNotIn("secret", inter.followup.sent[0][0])

    async def test_missing_attach_files_permission(self) -> None:
        inter = fake_interaction(attach_files=False)
        await self.cog().run_caption(inter, text="x", image=FakeAttachment(b"x", "a.png", "image/png"),  # type: ignore[arg-type]
                                     font=None, link=None)
        self.assertIn("Attach Files", inter.response.sent[0][0])

    async def test_one_job_per_user(self) -> None:
        cog = self.cog()
        cog._running.add(42)
        inter = fake_interaction()
        await cog.run_caption(inter, text="x", image=None, font=None, link=None)
        self.assertIn("Már fut", inter.response.sent[0][0])

    def test_mentions_are_cleaned(self) -> None:
        from bot.cogs.image_editing import clean_caption_text
        guild = SimpleNamespace(get_member=lambda i: SimpleNamespace(display_name="Béla"), get_role=lambda i: None,
                                get_channel=lambda i: None)
        self.assertEqual(clean_caption_text("szia <@123> <:pepe:456> <#9>", guild, "hu"), "szia @Béla :pepe: #csatorna")  # type: ignore[arg-type]

    async def test_url_source_rejects_private_hosts(self) -> None:
        from bot.image.errors import MediaDownloadError
        with self.assertRaises(MediaDownloadError):
            await media.from_url("https://127.0.0.1/a.png")
        with self.assertRaises(MediaDownloadError):
            await media.from_url("http://example.com/a.png")
        with self.assertRaises(NoMediaError):
            media.MediaResolver().precheck(attachment=None, url="  ")


if __name__ == "__main__":
    unittest.main()
