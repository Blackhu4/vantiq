"""Pictures with text: messages as an image (welcome, goodbye, birthday…), quotes, song lines and Minecraft achievements.

Plain functions that return PNG bytes; call them through ``asyncio.to_thread``.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import random
import re
from typing import Any

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from bot.services import board_image as bi
from bot.services import webdata

Image.MAX_IMAGE_PIXELS = 40_000_000   # a small file can unpack to a gigantic picture; Pillow refuses twice this size
logger = logging.getLogger("bot.cards")
FORMATS = ("embed", "text", "image")
# Every kind of message has its own picture: style, colour and background.
KINDS = ("welcome", "goodbye", "level", "birthday", "nameday", "invites")
STYLES = ("expressive", "center", "minimal", "classic")
MAX_BACKGROUND = 8_000_000
_MENTION = re.compile(r"<(@!?|@&|#)(\d+)>")
_MARKUP = re.compile(r"(\*\*|__|~~|\|\||`+)|<a?:(\w+):\d+>|<t:\d+(?::\w)?>")


def plain(text: str, guild: discord.Guild | None = None) -> str:
    """Discord markup as readable words: mentions become names."""
    def name(m: re.Match) -> str:
        found = None
        if guild:
            found = guild.get_channel(int(m[2])) if m[1] == "#" else guild.get_role(int(m[2])) if m[1] == "@&" else guild.get_member(int(m[2]))
        return ("#" if m[1] == "#" else "") + (getattr(found, "display_name", None) or getattr(found, "name", None) or "?")
    return _MARKUP.sub(lambda m: f":{m[2]}:" if m[2] else "", _MENTION.sub(name, text))


def _clean(text: str) -> str:
    """Without the characters that our fonts can't draw (emojis), so no gap stays in their place."""
    return "\n".join(" ".join("".join(c for c in line if c == " " or bi._face(c)).split()) for line in text.split("\n")).strip()


def wrap(text: str, size: int, weight: int, room: float, most: int) -> list[str]:
    lines: list[str] = []
    for part in text.split("\n"):
        line = ""
        for word in part.split():
            test = f"{line} {word}".strip()
            if bi._width(test, size, weight) <= room or not line and bi._width(word, size, weight) <= room:
                line = test
                continue
            if line:
                lines.append(line)
            while bi._width(word, size, weight) > room:   # one endless word
                cut = max(1, next((i for i in range(len(word), 0, -1) if bi._width(word[:i], size, weight) <= room), 1))
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        if line or not part:
            lines.append(line)
    if len(lines) > most:
        lines = lines[:most]
        lines[-1] = lines[-1].rstrip(" .,") + "…"
    return lines


def _open(data: bytes | None, size: tuple[int, int]) -> Image.Image | None:
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as raw:
            if raw.width * raw.height > 40_000_000:
                return None
            return ImageOps.fit(raw.convert("RGB"), size, Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _png(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def message(title: str, text: str, footer: str = "", color: str = "#8b7cff", avatar: bytes | None = None, background: bytes | None = None, name: str = "?") -> bytes:
    """A message as a picture: avatar on the left, title and text beside it."""
    width, left = 1100, 340
    lines = wrap(_clean(text), 34, 500, width - left - 56, 8) if text else []
    heads = wrap(_clean(title), 52, 800, width - left - 56, 2)
    height = max(360, 96 + len(heads) * 60 + len(lines) * 46 + (56 if footer else 16))
    back = _open(background, (width, height))
    if back:
        img = Image.blend(back.filter(ImageFilter.GaussianBlur(3)), Image.new("RGB", back.size, "#0b0d12"), .58)
    else:
        img = Image.new("RGB", (width, height), bi._mix("#101418", color, .13))
        blob = Image.new("L", (width // 4, height // 4), 0)   # soft light behind the avatar
        ImageDraw.Draw(blob).ellipse([-30, height // 8 - 80, 130, height // 8 + 80], fill=150)
        img.paste(Image.new("RGB", img.size, color), (0, 0), blob.filter(ImageFilter.GaussianBlur(34)).resize(img.size, Image.Resampling.BICUBIC))
    size = 212
    top = (height - size) // 2
    bi._box(img, 62, top - 10, size + 20, size + 20, 78, color)
    bi._picture(img, avatar, name, 72, top, size, 70, color)
    pen, y = ImageDraw.Draw(img), (height - (len(heads) * 60 + len(lines) * 46 + (44 if footer else 0))) // 2 + 46
    for line in heads:
        bi._write(pen, left, y, line, 52, "#ffffff", 800)
        y += 60
    for line in lines:
        bi._write(pen, left, y - 4, line, 34, "#d9dee6", 500)
        y += 46
    if footer:
        bi._write(pen, left, y + 6, footer, 25, bi._mix("#ffffff", color, .35), 650, room=width - left - 56)
    return _png(img)


def _shape(size: int, lobes: int, depth: float, turn: float = 0.0) -> Image.Image:
    """A Material 3 Expressive shape: a circle whose edge waves in and out (cookie, clover, sunny)."""
    big, half = size * 3, size * 3 / 2
    points = []
    for step in range(720):
        angle = math.radians(step / 2)
        radius = half * (1 - depth + depth * math.cos(lobes * angle))
        points.append((half + radius * math.cos(angle + turn), half + radius * math.sin(angle + turn)))
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def _stamp(img: Image.Image, x: int, y: int, mask: Image.Image, color: str) -> None:
    img.paste(Image.new("RGB", mask.size, color), (x, y), mask)


def _portrait(img: Image.Image, avatar: bytes | None, name: str, x: int, y: int, size: int, mask: Image.Image, color: str) -> None:
    tile = Image.new("RGB", (size, size), color)
    bi._picture(tile, avatar, name, 0, 0, size, 0, color)
    img.paste(tile, (x, y), mask)


def _backdrop(size: tuple[int, int], color: str, background: bytes | None, dark: str) -> tuple[Image.Image, bool]:
    back = _open(background, size)
    if back is None:
        return Image.new("RGB", size, dark), False
    return Image.blend(back.filter(ImageFilter.GaussianBlur(2)), Image.new("RGB", size, bi._mix("#0b0d12", color, .12)), .55), True


def _fit(text: str, sizes: tuple[int, ...], weight: int, room: int, most: int) -> tuple[int, list[str]]:
    """The largest font size with which the text needs at most ``most`` lines."""
    for size in sizes:
        lines = wrap(text, size, weight, room, 99)
        if len(lines) <= most:
            return size, lines
    return sizes[-1], wrap(text, sizes[-1], weight, room, most)


def expressive(title: str, text: str, footer: str = "", color: str = "#8b7cff", avatar: bytes | None = None, background: bytes | None = None, name: str = "?") -> bytes:
    """Material 3 Expressive: a tonal surface in the chosen colour, big soft shapes, the avatar in a cookie and the footer in a pill."""
    width, left, edge = 1200, 432, 64
    room = width - left - edge
    head, heads = _fit(_clean(title), (72, 64, 56, 48), 800, room, 2)
    lines = wrap(_clean(text), 34, 500, room, 7) if text else []
    inner = len(heads) * round(head * 1.12) + (18 + len(lines) * 46 if lines else 0) + (92 if footer else 0)
    height = max(440, inner + 112)
    dark = bi._mix("#0c0f13", color, .30)
    img, photo = _backdrop((width, height), color, background, dark)
    if not photo:
        _stamp(img, width - 330, -190, _shape(520, 9, .06, .2), bi._mix(dark, color, .20))
        _stamp(img, width - 560, height - 150, _shape(330, 4, .16, .4), bi._mix(dark, color, .12))
        _stamp(img, -170, height - 260, _shape(420, 12, .05), bi._mix(dark, color, .14))
    size = 272
    top = (height - size) // 2
    _stamp(img, 48, top - 32, _shape(size + 64, 9, .055, .35), color)
    _portrait(img, avatar, name, 80, top, size, _shape(size, 9, .055, .35), color)
    tag = 74   # a small second shape on the edge of the avatar
    _stamp(img, 80 + size - 46, top + size - 58, _shape(tag, 8, .12), bi._mix(color, "#ffffff", .62))
    pen, y = ImageDraw.Draw(img), (height - inner) // 2
    for line in heads:
        y += round(head * 1.12)
        bi._write(pen, left, y - round(head * .26), line, head, bi._mix("#ffffff", color, .10), 800)
    if lines:
        y += 18
        for line in lines:
            y += 46
            bi._write(pen, left, y - 12, line, 34, bi._mix("#e8ebf0", color, .16), 500)
    if footer:
        label = _clean(footer)
        wide = min(room, round(bi._width(label, 28, 700)) + 56)
        bi._box(img, left, y + 32, wide, 60, 30, color)
        bi._write(ImageDraw.Draw(img), left + 28, y + 72, label, 28, bi._on(color), 700, room=wide - 50)
    return _png(img)


def center(title: str, text: str, footer: str = "", color: str = "#8b7cff", avatar: bytes | None = None, background: bytes | None = None, name: str = "?") -> bytes:
    """Everything in the middle: the avatar in a sunny shape on top, the words below."""
    width, room = 1100, 940
    head, heads = _fit(_clean(title), (66, 58, 50, 44), 800, room, 2)
    lines = wrap(_clean(text), 34, 500, room, 6) if text else []
    size = 220
    height = 64 + size + 40 + len(heads) * round(head * 1.14) + len(lines) * 46 + (84 if footer else 24) + 44
    dark = bi._mix("#0c0f13", color, .24)
    img, photo = _backdrop((width, height), color, background, dark)
    if not photo:
        _stamp(img, (width - 760) // 2, 64 + size // 2 - 380, _shape(760, 12, .045), bi._mix(dark, color, .13))
    x = (width - size) // 2
    _stamp(img, x - 26, 38, _shape(size + 52, 12, .055, .13), color)
    _portrait(img, avatar, name, x, 64, size, _shape(size, 60, 0), color)
    pen, y = ImageDraw.Draw(img), 64 + size + 40

    def middle(line: str, base: int, font: int, ink: str, weight: int) -> None:
        bi._write(pen, (width - bi._width(line, font, weight)) / 2, base, line, font, ink, weight)
    for line in heads:
        y += round(head * 1.14)
        middle(line, y - round(head * .26), head, "#ffffff", 800)
    for line in lines:
        y += 46
        middle(line, y - 8, 34, bi._mix("#e8ebf0", color, .16), 500)
    if footer:
        label = _clean(footer)
        wide = min(room, round(bi._width(label, 26, 700)) + 52)
        bi._box(img, (width - wide) // 2, y + 24, wide, 54, 27, bi._mix(dark, color, .45))
        bi._write(ImageDraw.Draw(img), (width - wide) // 2 + 26, y + 60, label, 26, "#ffffff", 700, room=wide - 46)
    return _png(img)


def minimal(title: str, text: str, footer: str = "", color: str = "#8b7cff", avatar: bytes | None = None, background: bytes | None = None, name: str = "?") -> bytes:
    """Flat and quiet: a round avatar, the words, and one line in the chosen colour."""
    width, left = 1100, 270
    room = width - left - 60
    heads, lines = wrap(_clean(title), 48, 700, room, 2), wrap(_clean(text), 32, 450, room, 7) if text else []
    inner = len(heads) * 56 + len(lines) * 42 + (40 if footer else 0)
    height = max(260, inner + 96)
    img, _ = _backdrop((width, height), color, background, "#15181d")
    size = 156
    _portrait(img, avatar, name, 62, (height - size) // 2, size, _shape(size, 60, 0), color)
    pen, y = ImageDraw.Draw(img), (height - inner) // 2
    pen.rectangle([0, 0, 11, height], fill=color)
    for line in heads:
        y += 56
        bi._write(pen, left, y - 14, line, 48, "#ffffff", 700)
    for line in lines:
        y += 42
        bi._write(pen, left, y - 10, line, 32, "#c9ced6", 450)
    if footer:
        bi._write(pen, left, y + 32, _clean(footer), 24, bi._mix("#ffffff", color, .55), 600, room=room)
    return _png(img)


def quote(text: str, author: str, avatar: bytes | None, light: bool = False) -> bytes:
    """The avatar fades into the background, the words stand beside it."""
    size, back, ink, soft = (1200, 630), "#f4f2ee" if light else "#0b0b0d", "#141414" if light else "#ffffff", "#6a6a6a" if light else "#a9abb3"
    img = Image.new("RGB", size, back)
    face = _open(avatar, (630, 630))
    if face:
        fade = Image.linear_gradient("L").rotate(-90).resize((630, 630))   # white on the left, black on the right
        img.paste(ImageOps.grayscale(face).convert("RGB"), (0, 0), fade.point(lambda v: min(255, int(v * 1.35))))
    pen, x, room = ImageDraw.Draw(img), 560 if face else 90, 1200 - (560 if face else 90) - 70
    font = next((s for s in (64, 54, 46, 38, 32) if len(wrap(text, s, 700, room, 99)) * s * 1.25 <= 400), 28)
    lines = wrap(text, font, 700, room, 11)
    step = round(font * 1.25)
    y = (630 - len(lines) * step - 60) // 2 + font
    for line in lines:
        bi._write(pen, x, y, line, font, ink, 700)
        y += step
    bi._write(pen, x, y + 18, f"- {author}", 30, soft, 500, room=room)
    return _png(img)


def lines_card(text: str, song: str, artist: str, cover: bytes | None, color: str) -> bytes:
    """Song lines that the member typed, on a coloured card with the cover."""
    width, ink = 900, bi._on(color)
    lines = wrap(text, 54, 800, width - 144, 9)
    height = 72 + 120 + 48 + len(lines) * 68 + 64
    img = Image.new("RGB", (width, height), color)
    bi._picture(img, cover, song, 72, 72, 108, 22, bi._mix(color, "#000000", .4))
    pen = ImageDraw.Draw(img)
    bi._write(pen, 204, 118, song, 36, ink, 800, room=width - 276)
    bi._write(pen, 204, 160, artist, 28, bi._mix(ink, color, .25), 500, room=width - 276)
    y = 72 + 120 + 48 + 44
    for line in lines:
        bi._write(pen, 72, y, line, 54, ink, 800)
        y += 68
    img.putalpha(bi._mask(width, height, 48))
    return _png(img)


# Small pictures of our own, 12 x 12: letters are colours, a dot is empty.
_PAL = {"k": "#1b1b1b", "w": "#f2f2f2", "g": "#6ab04c", "G": "#3f7a2a", "b": "#8a5a2b", "B": "#5f3b1a", "y": "#ffd94a", "o": "#e8892b", "r": "#d8413b", "R": "#8f2320",
        "c": "#6be3e8", "C": "#2ba5b3", "s": "#b9bec6", "S": "#7d838d", "p": "#a463e0", "P": "#5f2f94"}
ICONS = {
    "sword": "..........kk" ".........kck" "........kcck" ".......kcck." "......kcck.." ".kk..kcck..." ".ksskcck...." "..kskck....." "...kssk....." "..kbkkssk..." ".kbk..kk...." ".kk.........",
    "gem": "............" "...kkkkkk..." "..kcccccck.." ".kcwcccCcck." "kcwccccCCcck" "kccccccCcCck" ".kccccCcCck." "..kccccCck.." "...kccCck..." "....kcck...." ".....kk....." "............",
    "cake": "............" ".....r......" "....kwk....." "..kkkwkkkk.." ".kwwrwwwrwk." ".kwwwwrwwwk." ".kowowwowok." ".kooooooook." ".kobooboook." ".kooooooook." "..kkkkkkkk.." "............",
    "heart": "............" "..kk....kk.." ".krrk..krrk." "krwrrkkrrrrk" "krrrrrrrrrRk" "krrrrrrrrrRk" ".krrrrrrrRk." "..krrrrrRk.." "...krrrRk..." "....krRk...." ".....kk....." "............",
    "block": "............" ".kkkkkkkkkk." ".kggGgggGgk." ".kgggggGggk." ".kGbgGbgbGk." ".kbbbbBbbbk." ".kbBbbbbbbk." ".kbbbbbbBbk." ".kbbBbbbbbk." ".kbbbbBbbbk." ".kkkkkkkkkk." "............",
    "star": "............" ".....kk....." "....kyyk...." "....kyyk...." ".kkkyyyykkk." "kyywyyyyyyok" ".kyyyyyyyok." "..kyyyyyok.." "..kyyyyyok.." ".kyyokkyyok." ".kokk..kkok." "..k......k..",
    "potion": "............" "....kkkk...." "....kbbk...." ".....ss....." "....kwsk...." "...kwppsk..." "..kwppppsk.." ".kwpppppPsk." ".kwppppPPsk." ".kspppPPPsk." "..kssssssk.." "...kkkkkk...",
    "pick": "...kkkkk...." "..kscccck..." "...kkkkbck.." "......kbkck." ".....kbk.kck" "....kbk..kck" "...kbk...kck" "..kbk....kck" ".kbk......k." "kbk........." "kk.........." "............",
}


def achievement(title: str, text: str, icon: str | None = None) -> bytes:
    """A pop-up in the style of a block game, with our own pictures and font."""
    art = ICONS.get(icon or "") or random.choice(list(ICONS.values()))
    size = 46
    width = int(max(720, min(1400, 190 + max(bi._width(title, 40, 700), bi._width(text, size, 700)) + 60)))
    lines = wrap(text, size, 700, width - 240, 3)
    height = 176 + (len(lines) - 1) * 54
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    pen = ImageDraw.Draw(img)
    pen.rectangle([8, 0, width - 9, height - 1], fill="#000000")
    pen.rectangle([0, 8, width - 1, height - 9], fill="#000000")
    pen.rectangle([8, 8, width - 9, height - 9], fill="#5a5a5a")
    pen.rectangle([16, 16, width - 17, height - 17], fill="#212121")
    dot, x0, y0 = 9, 40, (height - 108) // 2
    for i, char in enumerate(art[:144]):
        if char in _PAL:
            x, y = x0 + i % 12 * dot, y0 + i // 12 * dot
            pen.rectangle([x, y, x + dot - 1, y + dot - 1], fill=_PAL[char])
    y = (height - (52 + len(lines) * 54)) // 2 + 38
    bi._write(pen, 180, y, title, 40, "#ffff55", 700, room=width - 220)
    for line in lines:
        y += 54
        bi._write(pen, 180, y, line, size, "#ffffff", 700)
    return _png(img)


# ------------------------------------------------------------------------------------------- messages of the bot
def rank(name: str, handle: str, level: int, xp: int, need: int, place: int, avatar: bytes | None, words: tuple[str, str, str], color: str = "#8b7cff") -> bytes:
    """Avatar, name, place, level and a progress bar. ``words`` = level, place and XP in the server's language."""
    width, height = 1100, 300
    img = Image.new("RGB", (width, height), bi._mix("#101418", color, .10))
    bi._box(img, 20, 20, width - 40, height - 40, 48, bi._mix("#171c22", color, .08))
    bi._box(img, 52, 56, 188, 188, 66, color)
    bi._picture(img, avatar, name, 60, 64, 172, 60, color)
    pen, short = ImageDraw.Draw(img), lambda n: f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.1f}K" if n >= 10_000 else f"{n:,}"
    end = width - 64
    end -= bi._write(pen, end, 116, f"#{place:,}", 54, color, 800, right=True) + 16
    end -= bi._write(pen, end, 116, words[1], 24, "#9aa4b2", 600, right=True)
    bi._write(pen, 276, 112, bi.readable(name, handle), 46, "#ffffff", 800, room=end - 300)
    bi._write(pen, 276, 150, f"@{handle}", 24, "#9aa4b2", 500, room=500)
    used = bi._write(pen, 276, 200, f"{words[0]} {level:,}", 32, "#ffffff", 750)
    bi._write(pen, width - 64, 200, f"{short(xp)} / {short(need)} {words[2]}", 26, "#c5ccd6", 600, right=True, room=width - 64 - 300 - used)
    room, part = width - 64 - 276, min(max(xp / need if need else 1, 0), 1)
    bi._box(img, 276, 220, room, 28, 14, bi._mix("#171c22", "#ffffff", .10))
    if part > 0:
        bi._box(img, 276, 220, max(28, round(room * part)), 28, 14, color)
    return _png(img)


async def background(url: str | None, db: Any = None, guild_id: int = 0) -> bytes | None:
    """The background of the server's pictures: a link."""
    if not url:
        return None
    try:
        async with webdata.session() as client:
            _, kind, data = await webdata.fetch(client, url, MAX_BACKGROUND, 8)
        return data if kind.startswith("image/") else None
    except webdata.WebError as exc:
        logger.info("Háttérkép nem tölthető le: %s", exc.kind)
        return None


DRAW = {"expressive": expressive, "center": center, "minimal": minimal, "classic": message}


def look(cfg: dict[str, Any], kind: str) -> dict[str, Any]:
    """Style, colour and background of one kind of message. Until a server chooses, the shared colour and background from before 1.7.0 count."""
    style, color, back = (cfg.get(f"{kind}_card_{part}") for part in ("style", "color", "background"))
    return {"style": style if style in STYLES else STYLES[0], "color": color or cfg.get("card_color") or "#8b7cff", "background": (cfg.get("card_background") if back is None else back) or None}


async def build(cfg: dict[str, Any], style: str | None, embed: discord.Embed, member: Any = None, guild: discord.Guild | None = None, mention: str = "", db: Any = None, kind: str = "welcome") -> dict[str, Any]:
    """Arguments for ``send`` in the chosen format. ``embed`` is the normal message; text and image are made from it."""
    if style == "text":
        return {"content": "\n".join(x for x in (f"**{embed.title}**" if embed.title else "", embed.description or "") if x)[:2000]}
    if style != "image":
        return {"embed": embed}
    now = look(cfg, kind)
    face = await bi.fetch(getattr(member, "display_avatar", None) or getattr(guild, "icon", None), 256)
    back = await background(now["background"], db, guild.id if guild else 0)
    data = await asyncio.to_thread(DRAW[now["style"]], plain(embed.title or "", guild), plain(embed.description or "", guild), embed.footer.text or "", now["color"], face, back,
                                   getattr(member, "display_name", None) or getattr(guild, "name", "?"))
    return {"content": mention or None, "file": discord.File(io.BytesIO(data), "message.png")}
