"""
/media caption - klasszikus meme / iFunny felirat: fehér sáv a kép fölött, középre igazított fekete szöveg.

Az elrendezés az esmBot caption parancsának ötletét követi (https://github.com/esmBot/esmBot,
MIT licenc, Copyright (c) Essem): betűméret ~ képszélesség / 10, oldalsó margó szélesség / 25,
a sáv magassága = szöveg + egy betűméretnyi padding, animációnál minden képkocka ugyanazt a sávot kapja.
A kód Python/Pillow alapú, önálló újraírás (nem a libvips/C++ implementáció portja); a hosszú
szövegek automatikus fontméret-csökkentése Vantiq kiegészítés.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from PIL import Image, ImageDraw, ImageFont

from bot.image.errors import NoTextError, OutputTooLargeError
from bot.image.fonts import FONTS, FontRegistry
from bot.image.processing import (
    DEFAULT_LIMITS,
    CancelToken,
    LoadedMedia,
    MediaLimits,
    encode_media,
    open_media,
)

MAX_CAPTION_LENGTH = 500
MIN_FONT_SIZE = 10
SHRINK_STEP = 0.88
LINE_SPACING = 1.12


@dataclass(slots=True)
class CaptionLayout:
    font_size: int
    lines: list[str]
    line_height: int
    block_height: int
    text_width: int


def _wrap_word(word: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, max_width: int) -> list[str]:
    """Egy túl hosszú szót betűnként tör (pl. URL vagy „aaaaaaaa...”)."""
    parts, current = [], ""
    for ch in word:
        if current and font.getlength(current + ch) > max_width:
            parts.append(current)
            current = ch
        else:
            current += ch
    if current:
        parts.append(current)
    return parts


def wrap_text(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}" if current else word
            if font.getlength(candidate) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
            if font.getlength(word) <= max_width:
                current = word
            else:
                *full, current = _wrap_word(word, font, max_width)
                lines.extend(full)
        lines.append(current)
    # trailing empty lines add nothing but height
    while len(lines) > 1 and not lines[-1]:
        lines.pop()
    return lines


def layout_caption(text: str, width: int, frame_height: int, font_key: str | None,
                   fonts: FontRegistry = FONTS) -> tuple[CaptionLayout, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    start = max(MIN_FONT_SIZE, width // 10)
    margin = width // 25
    text_width = max(1, width - 2 * margin)
    # Long captions shrink until the band is at most ~the image height (but never below MIN_FONT_SIZE).
    max_block = max(frame_height, int(start * 3.2))
    size = start
    while True:
        font = fonts.load(font_key, size)
        lines = wrap_text(text, font, text_width)
        ascent, descent = font.getmetrics() if hasattr(font, "getmetrics") else (size, size // 4)
        line_height = max(1, int((ascent + descent) * LINE_SPACING))
        block_height = line_height * len(lines) + size  # esmBot: text height + one font size of padding
        if block_height <= max_block or size <= MIN_FONT_SIZE:
            return CaptionLayout(size, lines, line_height, block_height, text_width), font
        size = max(MIN_FONT_SIZE, int(size * SHRINK_STEP))


def render_caption_band(text: str, width: int, frame_height: int, font_key: str | None,
                        fonts: FontRegistry = FONTS) -> Image.Image:
    layout, font = layout_caption(text, width, frame_height, font_key, fonts)
    band = Image.new("RGBA", (width, layout.block_height), (255, 255, 255, 255))
    draw = ImageDraw.Draw(band)
    y = layout.font_size // 2
    for line in layout.lines:
        if line:
            x = (width - font.getlength(line)) / 2
            draw.text((x, y), line, font=font, fill=(0, 0, 0, 255))
        y += layout.line_height
    return band


def add_caption(media: LoadedMedia, text: str, font_key: str | None, token: CancelToken,
                fonts: FontRegistry = FONTS) -> LoadedMedia:
    width, height = media.size
    band = render_caption_band(text, width, height, font_key, fonts)
    frames = []
    for frame in media.frames:
        token.check()
        canvas = Image.new("RGBA", (width, band.height + frame.height), (255, 255, 255, 0))
        canvas.paste(band, (0, 0))
        canvas.paste(frame, (0, band.height))  # no mask: keeps the frame's own transparency
        frames.append(canvas)
    return LoadedMedia(frames=frames, durations=list(media.durations), loop=media.loop,
                       animated=media.animated, source_format=media.source_format)


def prepare_caption_text(text: str | None, font_key: str | None, fonts: FontRegistry = FONTS) -> str:
    """Szöveg normalizálása; a fontból hiányzó karakterek (emoji) elhagyva."""
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        raise NoTextError()
    cleaned = cleaned[:MAX_CAPTION_LENGTH]
    renderable = fonts.renderable(font_key, cleaned).strip()
    if not renderable:
        raise NoTextError(message_key="img_unrenderable_text")
    return renderable


def caption_job(data: bytes, text: str, font_key: str | None, limits: MediaLimits = DEFAULT_LIMITS,
                token: CancelToken | None = None, fonts: FontRegistry = FONTS,
                *, togif: bool = False) -> tuple[bytes, str]:
    """A teljes szinkron pipeline (MediaWorker háttérszálában fut): megnyitás -> felirat -> kódolás."""
    token = token or CancelToken()
    text = prepare_caption_text(text, font_key, fonts)
    media = open_media(data, limits, token)
    result = add_caption(media, text, font_key, token, fonts)
    try:
        return encode_media(result, limits, token, force_gif=togif)
    except OutputTooLargeError:
        if not media.animated:
            raise
        # A big GIF: one retry at half the processing size instead of failing outright.
        smaller = replace(limits, max_animated_side=max(160, limits.max_animated_side // 2))
        media = open_media(data, smaller, token)
        return encode_media(add_caption(media, text, font_key, token, fonts), smaller, token, force_gif=togif)
