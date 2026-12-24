"""The leaderboard picture: used by /leaderboard."""
from __future__ import annotations

import asyncio
import io
import logging
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from bot.image.fonts import FONTS

logger = logging.getLogger("bot.board")
FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
FACES = ("Jost-Variable.ttf", "Arimo-Variable.ttf", "NotoSansCJK-Subset.otf")   # Latin; Cyrillic and Greek; Japanese and Korean
AVATAR_WAIT, AVATAR_CACHE = 6, 600
PLACES = ("#F5B841", "#C3CBD6", "#D08B5B")
BACK, CARD, TEXT, SOFT = "#101418", "#1B2126", "#F1F4F7", "#A9B4BE"


@dataclass(slots=True)
class Row:
    name: str
    handle: str               # the username, always plain letters
    score: str
    detail: str = ""
    part: float = 0.0         # 0-1, the bar
    avatar: bytes | None = None


# ------------------------------------------------------------------------------------------- text
@lru_cache(maxsize=64)
def _font(face: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONT_DIR / face), size)
    try:
        font.set_variation_by_axes([weight])
    except (OSError, ValueError):   # not a variable font
        pass
    return font


@lru_cache(maxsize=8192)
def _face(char: str) -> str | None:
    """The first font that has this character."""
    return next((f for f in FACES if FONTS._has_glyph_uncached(_font(f, 24, 700), char)), None)


def _runs(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for char in text:
        face = out[-1][0] if char == " " and out else _face(char)
        if face is None:
            continue
        if out and out[-1][0] == face:
            out[-1] = (face, out[-1][1] + char)
        else:
            out.append((face, char))
    return out


def readable(name: str, handle: str) -> str:
    """Fancy letters become normal ones and emojis are left out. When little is left, the username stands there."""
    plain = unicodedata.normalize("NFKC", name)
    kept = " ".join("".join(c for c in plain if _face(c)).split())
    letters = sum(c.isalnum() for c in plain)
    return kept if any(c.isalnum() for c in kept) and sum(c.isalnum() for c in kept) * 2 >= letters else handle


def _width(text: str, size: int, weight: int) -> float:
    return sum(_font(face, size, weight).getlength(part) for face, part in _runs(text))


def _write(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, size: int, color: str, weight: int = 700, right: bool = False, room: float = 0) -> float:
    """Text on one baseline. Returns its width."""
    if room and _width(text, size, weight) > room:
        while text and _width(text + "…", size, weight) > room:
            text = text[:-1]
        text = text.rstrip() + "…"
    width = _width(text, size, weight)
    x -= width if right else 0
    for face, part in _runs(text):
        font = _font(face, size, weight)
        draw.text((x, y), part, color, font, "ls")
        x += font.getlength(part)
    return width


# ------------------------------------------------------------------------------------------- shapes
@lru_cache(maxsize=64)
def _mask(width: int, height: int, radius: int) -> Image.Image:
    big = Image.new("L", (width * 4, height * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle([0, 0, width * 4 - 1, height * 4 - 1], radius * 4, fill=255)
    return big.resize((width, height), Image.Resampling.LANCZOS)


def _box(img: Image.Image, x: int, y: int, width: int, height: int, radius: int, color: str) -> None:
    img.paste(Image.new("RGB", (width, height), color), (x, y), _mask(width, height, radius))


def _mix(a: str, b: str, part: float) -> str:
    one, two = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (a, b))
    return "#" + "".join(f"{round(p + (q - p) * part):02x}" for p, q in zip(one, two))


def _on(color: str) -> str:
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#14181C" if r * 299 + g * 587 + b * 114 > 140_000 else "#FFFFFF"


def _picture(img: Image.Image, data: bytes | None, name: str, x: int, y: int, size: int, radius: int, accent: str) -> None:
    face = None
    if data:
        try:
            with Image.open(io.BytesIO(data)) as raw:
                pic = raw.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
            face = Image.new("RGB", (size, size), CARD)
            face.paste(pic, (0, 0), pic)
        except (OSError, ValueError):
            face = None
    if face is None:
        face = Image.new("RGB", (size, size), _mix(CARD, accent, .35))
        letter = next((c for c in name if c.isalnum() and _face(c)), "?").upper()
        ImageDraw.Draw(face).text((size / 2, size / 2), letter, TEXT, _font(_face(letter) or FACES[0], size // 2, 700), "mm")
    img.paste(face, (x, y), _mask(size, size, radius))


def draw(title: str, subtitle: str, rows: list[Row], accent: str = "#F5B841", icon: bytes | None = None, empty: str = "") -> bytes:
    """A PNG: one column up to ten people, two columns above that."""
    columns = 2 if len(rows) > 10 else 1
    column, line, gap, edge, head = 1000 if columns == 1 else 860, 96, 12, 40, 152
    lines = max(1, -(-len(rows) // columns))
    width, height = edge * 2 + column * columns + 24 * (columns - 1), head + lines * (line + gap) - gap + edge
    img = Image.new("RGB", (width, height), BACK)
    pen = ImageDraw.Draw(img)
    _picture(img, icon, title, edge, 36, 88, 28, accent)
    room = width - edge * 2 - 116
    _write(pen, edge + 116, 80 if subtitle else 94, title, 44, TEXT, 800, room=room)
    if subtitle:
        _write(pen, edge + 116, 116, subtitle, 26, SOFT, 500, room=room)
    if not rows:
        _box(img, edge, head, column, line, 28, CARD)
        _write(pen, edge + 32, head + 58, empty, 28, SOFT, 500, room=column - 64)
    for i, row in enumerate(rows):
        x, y = edge + (i // lines) * (column + 24), head + (i % lines) * (line + gap)
        medal = PLACES[i] if i < 3 else None
        _box(img, x, y, column, line, 28, _mix(CARD, medal, .16) if medal else CARD)
        place = str(i + 1)
        _box(img, x + 20, y + 22, 52, 52, 18, medal or _mix(CARD, "#FFFFFF", .08))
        pen.text((x + 46, y + 48), place, _on(medal) if medal else TEXT, _font(FACES[0], 28, 800), "mm")
        name = readable(row.name, row.handle)
        _picture(img, row.avatar, name, x + 88, y + 16, 64, 32, accent)
        right = x + column - 28
        used = _write(pen, right, y + (48 if row.detail else 60), row.score, 30, TEXT, 750, right=True)
        if row.detail:
            used = max(used, _write(pen, right, y + 76, row.detail, 20, SOFT, 500, right=True))
        left = x + 172
        _write(pen, left, y + 46, name, 30, TEXT, 700, room=right - used - 24 - left)
        track = int(min(column * .42, right - used - 32 - left))
        if track > 60:
            _box(img, left, y + 62, track, 10, 5, _mix(CARD, "#FFFFFF", .1))
            _box(img, left, y + 62, max(10, round(track * min(1.0, max(0.0, row.part)))), 10, 5, medal or accent)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# ------------------------------------------------------------------------------------------- avatars
_avatars: OrderedDict[str, bytes] = OrderedDict()


async def fetch(asset: Any, size: int = 128) -> bytes | None:
    """A small avatar or server icon. The address changes with the picture, so a saved copy never gets old."""
    if asset is None:
        return None
    try:
        small = asset.replace(size=size, static_format="png")
        key = str(small.url)
        if key in _avatars:
            _avatars.move_to_end(key)
            return _avatars[key]
        data = await asyncio.wait_for(small.read(), AVATAR_WAIT)
    except Exception as exc:  # noqa: BLE001 - the first letter stands there instead
        logger.debug("Profilkép nem tölthető le: %r", exc)
        return None
    _avatars[key] = data
    while len(_avatars) > AVATAR_CACHE:
        _avatars.popitem(last=False)
    return data
