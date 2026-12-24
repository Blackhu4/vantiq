"""
Közös, parancs-független képfeldolgozó pipeline (megnyitás -> képkockák -> kódolás) és a
háttérszálas worker. Minden későbbi esmBot-szerű parancs (/blur, /flip, /circle ...) erre épül:
csak egy ``frame -> frame`` függvényt kell írni hozzá (lásd ``map_frames``).

Védelmek:
- bájtméret, oldalhossz, pixelszám és GIF képkocka limit MÉG a dekódolás előtt
  (a Pillow lusta megnyitása csak a fejlécet olvassa) -> decompression bomb ellen
- animált bemenetnél képkocka x pixel költségvetés, szükség esetén kicsinyítés
- időkorlát: a háttérszál kooperatívan, képkockánként ellenőrzi a ``CancelToken``-t,
  így timeout után tényleg leáll, nem pörög tovább a CPU-n
- a CPU-igényes munka ``asyncio.to_thread``-ben fut, sosem blokkolja az event loopot;
  egyszerre legfeljebb ``max_concurrent`` feladat fut
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
import warnings
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

from bot.image.errors import (
    InvalidMediaError,
    MediaBusyError,
    MediaTooLargeError,
    OutputTooLargeError,
    ProcessingTimeoutError,
    TooManyFramesError,
    UnsupportedMediaError,
)

T = TypeVar("T")

SUPPORTED_FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}
MB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class MediaLimits:
    max_input_bytes: int = 8 * MB
    max_side: int = 4096                 # bemenet: max szélesség / magasság
    max_pixels: int = 4096 * 4096        # bemenet: egy képkocka pixelszáma
    max_frames: int = 150                # animált bemenet max képkocka
    max_static_side: int = 2048          # állókép feldolgozási méret (nagyobbat kicsinyítünk)
    max_animated_side: int = 640         # animáció feldolgozási méret
    max_animated_pixels: int = 30_000_000  # képkockák x pixel költségvetés animációnál
    max_output_bytes: int = 8 * MB       # Discord / Meowcord feltöltési korlát alatt
    timeout: float = 20.0

    def describe_input(self) -> str:
        return f"max {self.max_input_bytes // MB} MB, {self.max_side}×{self.max_side} px, {self.max_frames} GIF képkocka"


DEFAULT_LIMITS = MediaLimits()


class CancelToken:
    """Kooperatív megszakítás + határidő a háttérszálban futó feldolgozáshoz."""

    def __init__(self, timeout: float | None = None) -> None:
        self._event = threading.Event()
        self.deadline = time.monotonic() + timeout if timeout else None

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set() or (self.deadline is not None and time.monotonic() > self.deadline):
            self._event.set()
            raise ProcessingTimeoutError(detail="feldolgozás megszakítva (timeout)")


@dataclass(slots=True)
class LoadedMedia:
    frames: list[Image.Image]          # RGBA képkockák, azonos méret
    durations: list[int] = field(default_factory=list)  # ms / képkocka (animációnál)
    loop: int | None = 0              # None = play once (no GIF loop extension)
    animated: bool = False
    source_format: str = "PNG"

    @property
    def size(self) -> tuple[int, int]:
        return self.frames[0].size


def _scaled(size: tuple[int, int], max_side: int) -> tuple[int, int] | None:
    w, h = size
    if max(w, h) <= max_side:
        return None
    ratio = max_side / max(w, h)
    return max(1, round(w * ratio)), max(1, round(h * ratio))


def open_media(data: bytes, limits: MediaLimits = DEFAULT_LIMITS, token: CancelToken | None = None) -> LoadedMedia:
    """Bájtok -> RGBA képkockák, minden limit ellenőrzésével (szinkron, háttérszálba való)."""
    token = token or CancelToken()
    if not data:
        raise InvalidMediaError(detail="üres fájl")
    if len(data) > limits.max_input_bytes:
        raise MediaTooLargeError(f"⚠️ A kép túl nagy ({limits.describe_input()}).", detail=f"{len(data)} bájt")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(data))  # lazy: only the header is parsed here
            fmt = (img.format or "").upper()
            if fmt not in SUPPORTED_FORMATS:
                raise UnsupportedMediaError(detail=f"formátum: {fmt or '?'}")
            w, h = img.size
            if w < 1 or h < 1:
                raise InvalidMediaError(detail="0 méretű kép")
            if max(w, h) > limits.max_side or w * h > limits.max_pixels:
                raise MediaTooLargeError(f"⚠️ A kép túl nagy ({limits.describe_input()}).", detail=f"{w}x{h}")
            n_frames = int(getattr(img, "n_frames", 1) or 1)
            animated = n_frames > 1 and fmt in ("GIF", "WEBP")
            if animated:
                return _open_animated(img, n_frames, fmt, limits, token)
            img.load()
            if fmt == "JPEG":
                img = ImageOps.exif_transpose(img) or img
            frame = img.convert("RGBA")
            target = _scaled(frame.size, limits.max_static_side)
            if target:
                frame = frame.resize(target, Image.Resampling.LANCZOS)
            return LoadedMedia(frames=[frame], source_format=fmt)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise MediaTooLargeError(f"⚠️ A kép túl nagy ({limits.describe_input()}).", detail=repr(exc)) from exc
    except UnidentifiedImageError as exc:
        raise InvalidMediaError(detail=repr(exc)) from exc
    except (OSError, SyntaxError, ValueError, EOFError) as exc:
        raise InvalidMediaError(detail=repr(exc)) from exc


def _open_animated(img: Image.Image, n_frames: int, fmt: str, limits: MediaLimits, token: CancelToken) -> LoadedMedia:
    if n_frames > limits.max_frames:
        raise TooManyFramesError(f"⚠️ A GIF túl sok képkockából áll (max {limits.max_frames}).",
                                 detail=f"{n_frames} képkocka")
    target = _scaled(img.size, limits.max_animated_side)
    w, h = target or img.size
    if w * h * n_frames > limits.max_animated_pixels:
        # shrink further so frames x pixels fits the budget
        ratio = (limits.max_animated_pixels / (n_frames * w * h)) ** 0.5
        w, h = max(1, int(w * ratio)), max(1, int(h * ratio))
        target = (w, h)
    frames: list[Image.Image] = []
    durations: list[int] = []
    default_duration = int(img.info.get("duration") or 100)
    loop = int(img.info["loop"]) if "loop" in img.info else None
    for frame in ImageSequence.Iterator(img):
        token.check()
        rgba = frame.convert("RGBA")
        if target and rgba.size != target:
            rgba = rgba.resize(target, Image.Resampling.LANCZOS)
        frames.append(rgba)
        durations.append(max(20, int(frame.info.get("duration") or default_duration)))
    if not frames:
        raise InvalidMediaError(detail="nincs képkocka")
    return LoadedMedia(frames=frames, durations=durations, loop=loop, animated=True, source_format=fmt)


def map_frames(media: LoadedMedia, fn: Callable[[Image.Image], Image.Image], token: CancelToken) -> LoadedMedia:
    """Egy képkocka-függvény alkalmazása minden képkockára (a jövőbeli parancsok építőköve)."""
    out = []
    for frame in media.frames:
        token.check()
        out.append(fn(frame))
    return LoadedMedia(frames=out, durations=list(media.durations), loop=media.loop,
                       animated=media.animated, source_format=media.source_format)


def encode_media(media: LoadedMedia, limits: MediaLimits = DEFAULT_LIMITS,
                 token: CancelToken | None = None, *, force_gif: bool = False) -> tuple[bytes, str]:
    """Animation -> GIF; still -> PNG/JPEG unless force_gif. Returns (bytes, extension)."""
    token = token or CancelToken()
    token.check()
    buf = io.BytesIO()
    if force_gif or (media.animated and len(media.frames) > 1):
        first, *rest = media.frames
        # Pillow can inherit the source loop extension from frame.info even when
        # the save() keyword is omitted. Explicitly remove it for play-once output.
        if media.loop is None:
            first = first.copy()
            first.info.pop("loop", None)
        first.save(buf, format="GIF", save_all=True, append_images=rest,
                   duration=media.durations or [100] * len(media.frames),
                   disposal=2, optimize=False, **({"loop": media.loop} if media.loop is not None else {}))
        data, ext = buf.getvalue(), "gif"
    else:
        media.frames[0].save(buf, format="PNG", optimize=False, compress_level=6)
        data, ext = buf.getvalue(), "png"
        if len(data) > limits.max_output_bytes:
            flat = Image.new("RGB", media.frames[0].size, (255, 255, 255))
            flat.paste(media.frames[0], mask=media.frames[0].getchannel("A"))
            buf = io.BytesIO()
            flat.save(buf, format="JPEG", quality=88, optimize=True)
            data, ext = buf.getvalue(), "jpg"
    token.check()
    if len(data) > limits.max_output_bytes:
        raise OutputTooLargeError(detail=f"{len(data)} bájt ({ext})")
    return data, ext


class MediaWorker:
    """Háttérszálas futtató: időkorlát, kooperatív megszakítás, párhuzamossági limit."""

    def __init__(self, max_concurrent: int = 2, queue_timeout: float = 5.0) -> None:
        self.max_concurrent = max_concurrent
        self.queue_timeout = queue_timeout
        self._sem: asyncio.Semaphore | None = None

    def _semaphore(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.max_concurrent)
        return self._sem

    async def run(self, fn: Callable[..., T], *args: Any, timeout: float) -> T:
        """``fn(*args, token)`` futtatása háttérszálban. Timeout -> ProcessingTimeoutError, és a
        szál a következő ``token.check()``-nél leáll. A slot csak a szál tényleges végén szabadul fel."""
        sem = self._semaphore()
        try:
            await asyncio.wait_for(sem.acquire(), timeout=self.queue_timeout)
        except TimeoutError as exc:
            raise MediaBusyError(detail="worker queue timeout") from exc
        token = CancelToken(timeout)
        task = asyncio.ensure_future(asyncio.to_thread(fn, *args, token))

        def _release(t: asyncio.Future[Any]) -> None:
            sem.release()
            if not t.cancelled():
                t.exception()  # mark as retrieved: a late failure after a timeout is expected

        task.add_done_callback(_release)
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except TimeoutError as exc:
            token.cancel()
            raise ProcessingTimeoutError(detail=f"> {timeout}s") from exc
