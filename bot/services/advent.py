"""Advent calendar: every server builds its own. Rules, validation, the picture and opening a door.

Used by the Discord cog, the dashboard and the public /advent page, so all three always agree. One calendar per
server; its start date is the "season", so moving the start to next year begins a fresh calendar.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import random
import re
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from bot.services import extras
from config import Config

logger = logging.getLogger("bot.advent")
FONT = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Jost-Variable.ttf"
MAX_DAYS, MAX_COINS, MAX_XP = 31, 1_000_000, 10_000

# name -> (top colour, bottom colour, door colour, second door colour, open door colour, text on doors)
THEMES: dict[str, tuple[str, ...]] = {
    "christmas": ("#7A1027", "#2B0711", "#F7E7D0", "#E9C98F", "#B3243F", "#5A0F20"),
    "winter": ("#1F4E8C", "#0B1B3A", "#E6F1FF", "#B9D4F5", "#3D7BC9", "#12335F"),
    "halloween": ("#4B1D6B", "#150A22", "#F6A443", "#E07B26", "#6E3796", "#3A1405"),
    "easter": ("#8CCB8F", "#4A8F6D", "#FFF4D6", "#FFD3E0", "#5FA97C", "#2C5A43"),
    "birthday": ("#E2557E", "#5B2A86", "#FFF0C9", "#CDEBFF", "#8E3FA8", "#4B1F63"),
    "night": ("#2B2D42", "#101120", "#DDE0F2", "#B5BADB", "#4B5078", "#1F2136"),
}


class AdventError(Exception):
    """Reason key; the website and the bot translate it."""


class AdventInvalid(ValueError):
    """A wrong setting. ``day`` points at the door that has to be fixed."""

    def __init__(self, text: str, day: int | None = None) -> None:
        super().__init__(text)
        self.day = day


# ------------------------------------------------------------------------------------------- calendar rules
def default_reward(day: int, days: int) -> dict[str, Any]:
    """Growing coins, a bigger gift every sixth day and a big finale. Admins change whatever they like."""
    if day == days:
        return {"coins": 3000, "xp": 300, "role_id": "", "text": "", "image": ""}
    big = day % 6 == 0
    return {"coins": 750 if big else 100 + 25 * ((day - 1) % 6), "xp": 100 if big else 25, "role_id": "", "text": "", "image": ""}


def default_start(day: date) -> date:
    """December, or the next one once this year's calendar is over."""
    return date(day.year, 12, 1) if day <= date(day.year, 12, 24) else date(day.year + 1, 12, 1)


def defaults(day: date) -> dict[str, Any]:
    return {"enabled": False, "title": "", "text": "", "theme": "christmas", "image": "", "start": default_start(day).isoformat(), "days": 24,
            "catchup": True, "channel_id": "", "role_id": "", "timezone": Config.HOLIDAY_TIMEZONE, "remind": True,
            "rewards": [default_reward(d, 24) for d in range(1, 25)]}


def load(row: dict[str, Any] | None, day: date | None = None) -> dict[str, Any]:
    base = defaults(day or datetime.now(extras.zone(Config.HOLIDAY_TIMEZONE)).date())
    try:
        stored = json.loads(row["data"]) if row else {}
    except (TypeError, ValueError):
        stored = {}
    cal = {**base, **(stored if isinstance(stored, dict) else {})}
    rewards = [r for r in cal["rewards"] if isinstance(r, dict)][:cal["days"]]
    cal["rewards"] = rewards + [default_reward(d, cal["days"]) for d in range(len(rewards) + 1, cal["days"] + 1)]
    return cal


def today(cal: dict[str, Any], now: datetime | None = None) -> date:
    return (now or datetime.now(extras.zone("UTC"))).astimezone(extras.zone(cal.get("timezone"))).date()


def door_state(cal: dict[str, Any], number: int, day: date, opened: bool = False) -> str:
    """opened, open (today), late (an earlier door that may still be opened), missed, locked."""
    if opened:
        return "opened"
    when = date.fromisoformat(cal["start"]) + timedelta(days=number - 1)
    if when > day:
        return "locked"
    if when == day:
        return "open"
    return "late" if cal["catchup"] and day <= last_day(cal) + timedelta(days=7) else "missed"


def last_day(cal: dict[str, Any]) -> date:
    return date.fromisoformat(cal["start"]) + timedelta(days=cal["days"] - 1)


def running(cal: dict[str, Any], day: date) -> bool:
    """From two weeks before the first door until a week after the last one."""
    return bool(cal["enabled"]) and date.fromisoformat(cal["start"]) - timedelta(days=14) <= day <= last_day(cal) + timedelta(days=7)


def order(cal: dict[str, Any], guild_id: int) -> list[int]:
    """The doors are mixed up like on a paper calendar, but always in the same way for one season."""
    numbers = list(range(1, cal["days"] + 1))
    random.Random(f"{guild_id}:{cal['start']}:{cal['days']}").shuffle(numbers)
    return numbers


def member_view(cal: dict[str, Any], guild_id: int, day: date, claims: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every door in picture order. A closed door never says what is inside, otherwise there is no surprise."""
    start = date.fromisoformat(cal["start"])
    out = []
    for number in order(cal, guild_id):
        gift = claims.get(number)
        out.append({"day": number, "date": (start + timedelta(days=number - 1)).isoformat(),
                    "state": door_state(cal, number, day, gift is not None), "gift": gift})
    return out


# ------------------------------------------------------------------------------------------- validation (dashboard)
def validate(guild: discord.Guild, body: dict[str, Any], unassignable: Any = None, media: set[str] | None = None) -> dict[str, Any]:
    def number(value: Any, low: int, high: int, what: str, at: int | None = None) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise AdventInvalid(f"{what}: {low} és {high} között kell lennie", at)
        return value

    def text(value: Any, high: int, what: str, at: int | None = None) -> str:
        if not isinstance(value, str) or len(value.strip()) > high:
            raise AdventInvalid(f"{what}: legfeljebb {high} karakter", at)
        return value.strip()

    def picture(value: Any, at: int | None = None) -> str:
        name = str(value or "")
        if name and (media is None or name not in media):
            raise AdventInvalid("ez a kép már nem létezik, töltsd fel újra", at)
        return name

    def role(value: Any, at: int | None = None, give: bool = False) -> str:
        raw = str(value or "")
        if not raw:
            return ""
        found = guild.get_role(int(raw)) if raw.isdigit() else None
        if found is None:
            raise AdventInvalid("a rang nem található ezen a szerveren", at)
        if give:
            problem = unassignable(guild, [raw]) if unassignable else None
            if problem is None and found.permissions.value & DANGEROUS.value:
                problem = f"@{found.name}: moderátori jogokat adó rang nem lehet ajándék"
            if problem:
                raise AdventInvalid(problem, at)
        return raw

    if body.get("theme") not in THEMES:
        raise AdventInvalid("érvénytelen téma")
    try:
        start = date.fromisoformat(str(body.get("start")))
    except ValueError:
        raise AdventInvalid("érvénytelen kezdőnap") from None
    if not 2024 <= start.year <= 2100:
        raise AdventInvalid("érvénytelen kezdőnap")
    days = number(body.get("days"), 1, MAX_DAYS, "Ablakok száma")
    channel = str(body.get("channel_id") or "")
    if channel and not (channel.isdigit() and isinstance(guild.get_channel(int(channel)), discord.TextChannel)):
        raise AdventInvalid("a csatorna nem található ezen a szerveren")
    zone = str(body.get("timezone") or Config.HOLIDAY_TIMEZONE)
    if zone not in extras.TIMEZONES and zone != Config.HOLIDAY_TIMEZONE:
        raise AdventInvalid("érvénytelen időzóna")
    raw_rewards = body.get("rewards")
    if not isinstance(raw_rewards, list) or len(raw_rewards) < days:
        raise AdventInvalid("minden naphoz kell ajándék")
    rewards = []
    for at, raw in enumerate(raw_rewards[:days], 1):
        if not isinstance(raw, dict):
            raise AdventInvalid("érvénytelen ajándék", at)
        reward = {"coins": number(raw.get("coins", 0), 0, MAX_COINS, "Érme", at), "xp": number(raw.get("xp", 0), 0, MAX_XP, "XP", at),
                  "role_id": role(raw.get("role_id"), at, give=True), "text": text(raw.get("text", ""), 500, "Üzenet", at),
                  "image": picture(raw.get("image"), at)}
        if not any(reward.values()):
            raise AdventInvalid("üres ablak: adj meg legalább egy ajándékot", at)
        rewards.append(reward)
    return {"enabled": body.get("enabled") is True, "title": text(body.get("title", ""), 60, "Cím"), "text": text(body.get("text", ""), 500, "Leírás"),
            "theme": body["theme"], "image": picture(body.get("image")), "start": start.isoformat(), "days": days, "catchup": body.get("catchup") is True,
            "remind": body.get("remind") is True, "channel_id": channel, "role_id": role(body.get("role_id")), "timezone": zone, "rewards": rewards}


DANGEROUS = discord.Permissions(administrator=True, manage_guild=True, manage_roles=True, manage_channels=True, ban_members=True, kick_members=True,
                                moderate_members=True, manage_messages=True, manage_webhooks=True, mention_everyone=True)


# ------------------------------------------------------------------------------------------- opening a door
async def open_door(bot: Any, user_id: int, guild_id: int, number: int, now: datetime | None = None) -> dict[str, Any]:
    """Validate, pay and return the gift. Raises AdventError(key)."""
    guild = bot.get_guild(guild_id)
    member = guild.get_member(user_id) if guild else None
    if guild is not None and member is None:   # not every member of a large server is known
        try:
            member = await guild.fetch_member(user_id)
        except discord.HTTPException:
            member = None
    if guild is None or member is None:
        raise AdventError("not_member")
    cal = load(await bot.db.get_advent(guild_id))
    if not cal["enabled"]:
        raise AdventError("disabled")
    if not 1 <= number <= cal["days"]:
        raise AdventError("no_door")
    status = door_state(cal, number, today(cal, now))
    if status not in ("open", "late"):
        raise AdventError(status)
    reward = dict(cal["rewards"][number - 1])
    role = guild.get_role(int(reward["role_id"])) if reward["role_id"] else None
    reward["role"] = role.name if role else ""
    if not await bot.db.claim_advent(guild_id, user_id, cal["start"], number, reward):
        raise AdventError("already")
    gift = {**reward, "day": number, "role_failed": False}
    if role is not None and role not in member.roles:
        try:
            await member.add_roles(role, reason=f"Advent calendar, door {number}")
        except discord.HTTPException as exc:   # the coins are paid; tell the member an admin has to help
            logger.info("Adventi rang nem adható ki (guild=%s, role=%s): %s", guild_id, role.id, exc)
            gift["role_failed"] = True
    return gift


# ------------------------------------------------------------------------------------------- picture
@lru_cache(maxsize=32)
def _font(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONT), size)
    try:
        font.set_variation_by_axes([weight])
    except OSError:   # FreeType without variable font support
        pass
    return font


def _rgb(value: str) -> tuple[int, int, int]:
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)


def _gradient(size: tuple[int, int], top: str, bottom: str) -> Image.Image:
    mask = Image.linear_gradient("L").resize(size)
    return Image.composite(Image.new("RGB", size, _rgb(bottom)), Image.new("RGB", size, _rgb(top)), mask)


def _scenery(img: Image.Image, theme: str, seed: str) -> None:
    """Simple decoration behind the doors: snow and firs, bats, eggs, confetti or stars."""
    rng, draw, (w, h) = random.Random(seed), ImageDraw.Draw(img, "RGBA"), img.size
    if theme in ("christmas", "winter"):
        for k, (shade, scale) in enumerate(((60, 1.5), (110, 1.0))):
            for x in range(-40, w + 80, int(120 * scale)):
                x, size = x + rng.randrange(-20, 20), int(scale * rng.randrange(120, 190))
                for step in range(3):
                    y, half = h - 10 - step * size // 4, int(size * (.42 - .1 * step))
                    draw.polygon([(x - half, y), (x + half, y), (x, y - size // 2)], fill=(8, 60 - k * 18, 48 - k * 10, shade))
        draw.ellipse([-w * .3, h - 60, w * .8, h + 260], fill=(255, 255, 255, 46))
        draw.ellipse([w * .3, h - 44, w * 1.3, h + 260], fill=(255, 255, 255, 70))
        for _ in range(150):
            x, y, r = rng.randrange(w), rng.randrange(h), rng.choice((1, 2, 2, 3, 4))
            draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rng.randrange(60, 190)))
    elif theme == "halloween":
        draw.ellipse([w - 330, 30, w - 90, 270], fill=(255, 214, 140, 70))
        for _ in range(16):
            x, y, s = rng.randrange(w), rng.randrange(h), rng.randrange(14, 34)
            draw.polygon([(x, y), (x - s, y - s // 2), (x - 2 * s, y), (x - s, y + s // 5), (x, y + s // 2), (x + s, y + s // 5), (x + 2 * s, y), (x + s, y - s // 2)],
                         fill=(10, 4, 18, 120))
    elif theme == "easter":
        for _ in range(26):
            x, y, s = rng.randrange(w), rng.randrange(h), rng.randrange(16, 40)
            draw.ellipse([x - s * .75, y - s, x + s * .75, y + s], fill=(*rng.choice(((255, 211, 224), (255, 244, 180), (190, 225, 255))), 80))
    else:
        for _ in range(130):
            x, y, s = rng.randrange(w), rng.randrange(h), rng.randrange(3, 11 if theme == "birthday" else 5)
            colour = rng.choice(((255, 214, 90), (125, 211, 252), (255, 255, 255), (249, 168, 212))) if theme == "birthday" else (255, 255, 255)
            draw.ellipse([x - s, y - s, x + s, y + s], fill=(*colour, rng.randrange(70, 170)))


def _star(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    from math import cos, pi, sin
    return [(cx + (r if k % 2 == 0 else r * .45) * sin(k * pi / 5), cy - (r if k % 2 == 0 else r * .45) * cos(k * pi / 5)) for k in range(10)]


def _icon(draw: ImageDraw.ImageDraw, kind: str, cx: float, cy: float, r: float) -> None:
    if kind == "coins":
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill="#F5B841", outline="#A96B00", width=max(2, int(r / 9)))
        draw.polygon(_star(cx, cy, r * .55), fill="#A96B00")
    elif kind == "xp":
        draw.polygon(_star(cx, cy, r * 1.1), fill="#7DD3FC", outline="#0369A1")
    elif kind == "role":
        draw.polygon([(cx - r * .85, cy - r * .7), (cx, cy - r), (cx + r * .85, cy - r * .7), (cx + r * .7, cy + r * .35), (cx, cy + r), (cx - r * .7, cy + r * .35)],
                     fill="#C4B5FD", outline="#5B21B6")
    else:   # a wrapped present
        draw.rounded_rectangle([cx - r, cy - r * .45, cx + r, cy + r], r * .15, fill="#F87171")
        draw.rounded_rectangle([cx - r * 1.12, cy - r * .7, cx + r * 1.12, cy - r * .3], r * .12, fill="#EF4444")
        draw.rectangle([cx - r * .16, cy - r * .7, cx + r * .16, cy + r], fill="#FDE68A")
        draw.ellipse([cx - r * .62, cy - r * 1.15, cx - r * .02, cy - r * .66], outline="#FDE68A", width=max(2, int(r / 7)))
        draw.ellipse([cx + r * .02, cy - r * 1.15, cx + r * .62, cy - r * .66], outline="#FDE68A", width=max(2, int(r / 7)))


def _fit(draw: ImageDraw.ImageDraw, text: str, size: int, width: float, weight: int = 700) -> tuple[str, ImageFont.FreeTypeFont]:
    while size > 14 and draw.textlength(text, _font(size, weight)) > width:
        size -= 2
    font = _font(size, weight)
    while text and draw.textlength(text, font) > width:
        text = text[:-2] + "…" if len(text) > 2 else ""
    return text, font


def _short(n: int) -> str:
    return f"{n / 1000:g}k" if n >= 10_000 else str(n)


def _open_image(data: bytes | None) -> Image.Image | None:
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as raw:
            return raw.convert("RGB")
    except Exception:  # noqa: BLE001 - a broken picture must not break the calendar
        logger.warning("Az adventi kép nem olvasható")
        return None


def render(cal: dict[str, Any], doors: list[dict[str, Any]], title: str, subtitle: str = "", pictures: dict[str, bytes] | None = None) -> bytes:
    """The calendar as a JPEG. ``doors`` comes from member_view(); without a member nothing is opened."""
    pictures = pictures or {}
    top, bottom, door_a, door_b, glow, ink = THEMES[cal["theme"]]
    cols = 5 if len(doors) <= 25 else 7
    rows = -(-len(doors) // cols)
    width, gap, pad, head = 1200, 16, 44, 156
    cell_w = (width - 2 * pad - gap * (cols - 1)) // cols
    cell_h = int(cell_w * (.62 if cols == 5 else .86))
    height = head + rows * (cell_h + gap) - gap + pad
    own = _open_image(pictures.get(cal["image"]))
    if own is not None:
        img = ImageOps.fit(own, (width, height), Image.Resampling.LANCZOS)
        shade = Image.linear_gradient("L").resize((width, head + 60)).transpose(Image.Transpose.FLIP_TOP_BOTTOM).point(lambda v: v * 170 // 255)
        img.paste(Image.new("RGB", shade.size, (0, 0, 0)), (0, 0), shade)
    else:
        img = _gradient((width, height), top, bottom)
        _scenery(img, cal["theme"], cal["start"])
    draw = ImageDraw.Draw(img, "RGBA")
    name, font = _fit(draw, title, 68, width - 2 * pad, 800)
    draw.text((width / 2, 62 if subtitle else 78), name, "#FFFFFF", font, "mm", stroke_width=2, stroke_fill=(0, 0, 0, 90))
    if subtitle:
        line, font = _fit(draw, subtitle, 30, width - 2 * pad, 500)
        draw.text((width / 2, 116), line, (255, 255, 255, 225), font, "mm")
    base = img.filter(ImageFilter.GaussianBlur(6)) if own is not None else None
    for k, door in enumerate(doors):
        row, col = divmod(k, cols)
        in_row = min(cols, len(doors) - row * cols)
        left = (width - in_row * cell_w - (in_row - 1) * gap) // 2 + col * (cell_w + gap)
        upper = head + row * (cell_h + gap)
        box, state = (left, upper, left + cell_w, upper + cell_h), door["state"]
        cx, cy, radius = left + cell_w / 2, upper + cell_h / 2, 26
        if state == "opened":
            gift = door["gift"] or {}
            draw.rounded_rectangle(box, radius, fill=(0, 0, 0, 120), outline=(255, 255, 255, 90), width=2)
            photo = _open_image(pictures.get(gift.get("image") or ""))
            if photo is not None:
                inner = ImageOps.fit(photo, (cell_w - 12, cell_h - 12), Image.Resampling.LANCZOS)
                mask = Image.new("L", inner.size, 0)
                ImageDraw.Draw(mask).rounded_rectangle([0, 0, inner.width - 1, inner.height - 1], radius - 6, fill=255)
                img.paste(inner, (left + 6, upper + 6), mask)
            else:
                kinds = [x for x in ("role_id", "coins", "xp") if gift.get(x)] or ["gift"]
                icon = {"role_id": "role"}.get(kinds[0], kinds[0])
                _icon(draw, icon, cx, cy - cell_h * .12, cell_h * .2)
                label = f"+{_short(gift['coins'])}" if icon == "coins" else f"+{_short(gift['xp'])} XP" if icon == "xp" else str(gift.get("role") or "")
                label, font = _fit(draw, label, 28, cell_w - 20)
                draw.text((cx, cy + cell_h * .28), label, "#FFFFFF", font, "mm")
            draw.text((left + 16, upper + 10), str(door["day"]), (255, 255, 255, 190), _font(22), "la")
            continue
        colour = _rgb(door_a if (row + col) % 2 == 0 else door_b)
        alpha = {"open": 255, "late": 246, "locked": 236, "missed": 96}[state]
        if state == "open":
            draw.rounded_rectangle((left - 7, upper - 7, left + cell_w + 7, upper + cell_h + 7), radius + 7, fill=(255, 214, 90, 255))
        if base is not None and state != "open":   # doors cut out of the server's own picture
            piece = Image.blend(base.crop(box), Image.new("RGB", (cell_w, cell_h), colour), .78 if state != "missed" else .2)
            mask = Image.new("L", piece.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, cell_w - 1, cell_h - 1], radius, fill=255)
            img.paste(piece, (left, upper), mask)
        else:
            draw.rounded_rectangle(box, radius, fill=(*colour, alpha))
        draw.rounded_rectangle((left + 8, upper + 8, left + cell_w - 8, upper + cell_h - 8), radius - 8, outline=(*_rgb(ink), 70 if state != "missed" else 30), width=2)
        draw.ellipse([left + cell_w - 30, cy - 6, left + cell_w - 18, cy + 6], fill=(*_rgb(ink), 150 if state != "missed" else 60))
        tint = (*_rgb(ink), 255) if state != "missed" else (255, 255, 255, 130)
        draw.text((cx, cy), str(door["day"]), tint, _font(int(cell_h * .5), 800), "mm")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88)
    return out.getvalue()


async def picture(db: Any, guild_id: int, cal: dict[str, Any], doors: list[dict[str, Any]], title: str, subtitle: str = "") -> bytes:
    """Loads the uploaded pictures that are really visible and draws in a thread."""
    names = {cal["image"], *((d["gift"] or {}).get("image") or "" for d in doors)} - {""}
    pictures = {}
    for name in names:
        row = await db.get_media(guild_id, name)
        if row:
            pictures[name] = row["data"]
    return await asyncio.to_thread(render, cal, doors, title, subtitle, pictures)


def plain(text: str) -> str:
    return re.sub(r"[*_`~|]", "", text)


def stamp(cal: dict[str, Any]) -> int:
    """Unix time of the first door, for Discord's countdown text."""
    when = datetime.combine(date.fromisoformat(cal["start"]), datetime.min.time(), extras.zone(cal["timezone"]))
    return int(when.timestamp()) if when.timestamp() > 0 else int(time.time())
