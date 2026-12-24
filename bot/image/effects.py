"""Independent Pillow implementations of common esmBot-style editing effects.

Jobs run in MediaWorker, retain animation timing/loop metadata and share its limits.
No esmBot assets or native libvips implementation are required.
"""

from __future__ import annotations

import io
import math
from dataclasses import replace
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from bot.image.errors import InvalidEffectOptionError, OnlyAnimatedError, TooManyFramesError
from bot.image.processing import (
    DEFAULT_LIMITS, CancelToken, LoadedMedia, MediaLimits, encode_media, map_frames, open_media,
)

FRAME_EFFECTS = {
    "blur", "flip", "flop", "rotate", "grayscale", "invert", "pixelate", "stretch",
    "sepia", "sharpen", "circle", "crop", "jpeg", "hue",
}
ANIMATION_EFFECTS = {"spin", "bounce", "squish", "slide"}
EFFECTS = FRAME_EFFECTS | ANIMATION_EFFECTS | {"gif", "reverse", "speed", "slow", "freeze", "unfreeze"}


def _number(options: dict[str, Any], key: str, default: float, low: float, high: float) -> float:
    value = options.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidEffectOptionError(detail=f"invalid {key}")
    if not low <= value <= high:
        raise InvalidEffectOptionError(detail=f"{key} out of range")
    return value


def _fit(media: LoadedMedia, output_size: tuple[int, int], count: int,
         animated: bool, limits: MediaLimits, token: CancelToken) -> LoadedMedia:
    """Budget expanded/generated output BEFORE allocating the frames."""
    if count > limits.max_frames:
        raise TooManyFramesError()
    w, h = output_size
    side = limits.max_animated_side if animated else limits.max_static_side
    pixels = limits.max_animated_pixels / count if animated else limits.max_pixels
    scale = min(1.0, side / max(w, h), math.sqrt(pixels / (w * h)))
    if scale < 1:
        size = (max(1, int(media.size[0] * scale)), max(1, int(media.size[1] * scale)))
        media = map_frames(media, lambda f: f.resize(size, Image.Resampling.LANCZOS), token)
    return media


def _keep_alpha(rgb: Image.Image, source: Image.Image) -> Image.Image:
    result = rgb.convert("RGBA")
    result.putalpha(source.getchannel("A"))
    return result


def _frame_effect(frame: Image.Image, effect: str, options: dict[str, Any]) -> Image.Image:
    if effect == "blur":
        return frame.filter(ImageFilter.GaussianBlur(_number(options, "radius", 5, 1, 20)))
    if effect == "flip":
        return ImageOps.mirror(frame)
    if effect == "flop":
        return ImageOps.flip(frame)
    if effect == "rotate":
        degrees = _number(options, "degrees", 90, 90, 270)
        if degrees not in (90, 180, 270):
            raise InvalidEffectOptionError()
        return frame.rotate(-degrees, expand=True)
    if effect == "grayscale":
        return _keep_alpha(ImageOps.grayscale(frame), frame)
    if effect == "invert":
        return _keep_alpha(ImageOps.invert(frame.convert("RGB")), frame)
    if effect == "pixelate":
        block = int(_number(options, "size", 16, 2, 64))
        small = frame.resize((max(1, frame.width // block), max(1, frame.height // block)), Image.Resampling.BOX)
        return small.resize(frame.size, Image.Resampling.NEAREST)
    if effect == "stretch":
        factor = _number(options, "factor", 2, 1, 3)
        w, h = frame.size
        size = (w, max(1, int(h * factor))) if options.get("vertical", False) else (max(1, int(w * factor)), h)
        return frame.resize(size, Image.Resampling.LANCZOS)
    if effect == "sepia":
        return _keep_alpha(ImageOps.colorize(ImageOps.grayscale(frame), "#291a0d", "#ffe9bc"), frame)
    if effect == "sharpen":
        return frame.filter(ImageFilter.UnsharpMask(radius=2, percent=180, threshold=3))
    if effect in {"circle", "crop"}:
        side = min(frame.size)
        result = ImageOps.fit(frame, (side, side))
        if effect == "circle":
            mask = Image.new("L", result.size)
            ImageDraw.Draw(mask).ellipse((0, 0, side - 1, side - 1), fill=255)
            result.putalpha(ImageChops.multiply(result.getchannel("A"), mask))
        return result
    if effect == "jpeg":
        quality = int(_number(options, "quality", 10, 1, 95))
        flat = Image.new("RGB", frame.size, "white")
        flat.paste(frame, mask=frame.getchannel("A"))
        buf = io.BytesIO()
        flat.save(buf, "JPEG", quality=quality)
        with Image.open(io.BytesIO(buf.getvalue())) as compressed:
            return compressed.convert("RGBA")
    if effect == "hue":
        shift = round(_number(options, "degrees", 90, 0, 360) * 255 / 360)
        h, s, v = frame.convert("RGB").convert("HSV").split()
        h = h.point([(i + shift) % 256 for i in range(256)])
        return _keep_alpha(Image.merge("HSV", (h, s, v)).convert("RGB"), frame)
    raise InvalidEffectOptionError(detail=f"unknown frame effect: {effect}")


def _animate(media: LoadedMedia, effect: str, limits: MediaLimits, token: CancelToken) -> LoadedMedia:
    count = len(media.frames) if media.animated else min(24, limits.max_frames)
    if count < 2:
        raise TooManyFramesError()
    side = math.ceil(math.hypot(*media.size)) if effect == "spin" else max(media.size)
    media = _fit(media, (side, side), count, True, limits, token)
    side = math.ceil(math.hypot(*media.size)) if effect == "spin" else max(media.size)
    frames = []
    for index in range(count):
        token.check()
        source = media.frames[index % len(media.frames)]
        phase = index / count
        canvas = Image.new("RGBA", (side, side))
        if effect == "spin":
            source = source.rotate(-360 * phase, Image.Resampling.BICUBIC, expand=True)
            canvas.paste(source, ((side - source.width) // 2, (side - source.height) // 2))
        elif effect == "slide":
            canvas.paste(source, ((side - source.width) // 2, (side - source.height) // 2))
            canvas = ImageChops.offset(canvas, round(side * phase), 0)
        else:
            # Leave room for vertical motion, and keep the bottom edge stable when squishing.
            source = source.resize((max(1, round(source.width * .75)), max(1, round(source.height * .75))),
                                   Image.Resampling.LANCZOS)
            if effect == "squish":
                height = max(1, round(source.height * (0.6 + 0.4 * abs(math.cos(math.tau * phase)))))
                source = source.resize((source.width, height), Image.Resampling.LANCZOS)
                y = side - source.height
            else:
                y = round((side - source.height) * (1 - abs(math.sin(math.tau * phase))))
            canvas.paste(source, ((side - source.width) // 2, y))
        frames.append(canvas)
    durations = list(media.durations) if media.animated else [60] * count
    return LoadedMedia(frames, durations=durations, animated=True, loop=media.loop)


def effect_job(data: bytes, effect: str, options: dict[str, Any], limits: MediaLimits = DEFAULT_LIMITS,
               token: CancelToken | None = None) -> tuple[bytes, str]:
    """Shared worker entry point; never decode an image on the event loop."""
    token = token or CancelToken()
    if effect not in EFFECTS:
        raise InvalidEffectOptionError(detail=f"unknown effect: {effect}")
    media = open_media(data, limits, token)
    if effect in {"reverse", "speed", "slow"} and not media.animated:
        raise OnlyAnimatedError()
    if effect == "reverse":
        media = replace(media, frames=list(reversed(media.frames)), durations=list(reversed(media.durations)))
    elif effect in {"speed", "slow"}:
        multiplier = _number(options, "multiplier", 0.5 if effect == "slow" else 2, 0.25, 4)
        media = replace(media, durations=[max(20, round(ms / multiplier / 10) * 10) for ms in media.durations])
    elif effect == "freeze":
        # Like esmBot's freeze: play the sequence once and stop at the end frame.
        count = len(media.frames)
        if options.get("frame") is not None:
            index = _number(options, "frame", count, 1, count)
            if int(index) != index:
                raise InvalidEffectOptionError()
            count = int(index)
        media = replace(media, frames=media.frames[:count], durations=media.durations[:count], loop=None)
    elif effect == "unfreeze":
        media = replace(media, loop=0)
    elif effect in ANIMATION_EFFECTS:
        media = _animate(media, effect, limits, token)
    elif effect in FRAME_EFFECTS:
        w, h = media.size
        if effect == "stretch":
            factor = _number(options, "factor", 2, 1, 3)
            w, h = (w, math.ceil(h * factor)) if options.get("vertical") else (math.ceil(w * factor), h)
        elif effect == "rotate" and options.get("degrees", 90) != 180:
            w, h = h, w
        media = _fit(media, (w, h), len(media.frames), media.animated, limits, token)
        media = map_frames(media, lambda frame: _frame_effect(frame, effect, options), token)
    return encode_media(media, limits, token, force_gif=effect in {"gif", "freeze", "unfreeze"})


def to_gif_job(data: bytes, limits: MediaLimits = DEFAULT_LIMITS,
               token: CancelToken | None = None) -> tuple[bytes, str]:
    return effect_job(data, "gif", {}, limits, token)
