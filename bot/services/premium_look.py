"""How the bot looks on one server: gold with Premium, the server's own look on top, the normal bot without it.

Discord lets a bot have its own name, avatar, banner and bio per server (the member profile). With Premium the bot is
gold and called "Vantiq Premium"; whatever the server uploads on the dashboard replaces that part. When Premium ends
everything goes back to the normal bot, but the settings stay saved, so they return with the next Premium.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import time
from typing import Any

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageSequence

from bot.services import extras
from bot.services.advent import FONT
from config import DATA_DIR, Config

logger = logging.getLogger("bot.premium")
NAME = "Vantiq Premium"
GOLD_HUE = 31            # on Pillow's 0-255 wheel, about 44 degrees
RETRY = 1800             # seconds before a refused change is tried again
MAX_UPLOAD = 8 * 1024 * 1024
UPLOADS = {"avatar": (512, 512), "banner": (1360, 480), "advent": (1600, 1600), "door": (900, 900)}
PARTS = ("nick", "avatar", "banner", "bio")


# ------------------------------------------------------------------------------------------- pictures
def gold(data: bytes, size: int = 512) -> bytes:
    """The same logo in gold: only the colours turn, white, black and transparent parts stay."""
    with Image.open(io.BytesIO(data)) as raw:
        img = raw.convert("RGBA")
    img.thumbnail((size, size), Image.Resampling.LANCZOS)
    alpha = img.getchannel("A")
    hue, sat, value = img.convert("RGB").convert("HSV").split()
    hue = hue.point(lambda _v: GOLD_HUE)
    sat = sat.point(lambda v: v if v < 40 else min(255, 90 + v * 165 // 255))
    value = value.point(lambda v: v if v < 24 else min(245, 40 + v * 205 // 255))
    out = Image.merge("HSV", (hue, sat, value)).convert("RGB")
    out.putalpha(alpha)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def gold_banner(avatar: bytes | None = None) -> bytes:
    """A gold banner for a bot that has no banner of its own."""
    width, height = UPLOADS["banner"]
    mask = Image.linear_gradient("L").rotate(90, expand=True).resize((width, height))
    img = Image.composite(Image.new("RGB", (width, height), "#D98A00"), Image.new("RGB", (width, height), "#FFD45E"), mask)
    glow = Image.new("L", (width // 4, height // 4), 0)
    ImageDraw.Draw(glow).ellipse([width // 7, -height // 8, width // 3, height // 3], fill=150)
    img.paste(Image.new("RGB", img.size, "#FFF3C4"), (0, 0), glow.filter(ImageFilter.GaussianBlur(30)).resize(img.size))
    draw = ImageDraw.Draw(img, "RGBA")
    for k in range(7):
        x = width * k // 6
        draw.polygon([(x, 0), (x + 90, 0), (x - 170, height), (x - 260, height)], fill=(255, 255, 255, 20))
    font = ImageFont.truetype(str(FONT), 130)
    try:
        font.set_variation_by_axes([800])
    except OSError:
        pass
    left = width / 2
    if avatar:
        with Image.open(io.BytesIO(avatar)) as raw:
            logo = raw.convert("RGBA").resize((210, 210), Image.Resampling.LANCZOS)
        shape = Image.new("L", logo.size, 0)
        ImageDraw.Draw(shape).ellipse([0, 0, 209, 209], fill=255)
        span = 210 + 40 + draw.textlength(NAME, font)
        at = int((width - span) / 2)
        draw.ellipse([at - 9, height // 2 - 114, at + 219, height // 2 + 114], fill="#FFFFFF")
        img.paste(logo.convert("RGB"), (at, height // 2 - 105), shape)
        draw.text((at + 250, height / 2), NAME, "#3B2500", font, "lm")
    else:
        draw.text((left, height / 2), NAME, "#3B2500", font, "mm")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def prepare_upload(data: bytes, kind: str) -> tuple[bytes, str]:
    """Check an uploaded picture and store it in a sensible size, without its metadata. Returns (bytes, mime)."""
    size = UPLOADS[kind]
    try:
        with Image.open(io.BytesIO(data)) as raw:
            if raw.format not in ("PNG", "JPEG", "WEBP", "GIF"):
                raise ValueError("PNG, JPG, WEBP vagy GIF kép kell")
            if raw.width * raw.height > 40_000_000:
                raise ValueError("ez a kép túl nagy felbontású")
            if min(raw.size) < 32:
                raise ValueError("ez a kép túl kicsi")
            if raw.format == "GIF" and getattr(raw, "is_animated", False) and kind in ("avatar", "banner"):
                if sum(1 for _ in ImageSequence.Iterator(raw)) > 400:
                    raise ValueError("ez a GIF túl hosszú")
                return data, "image/gif"
            img = raw.convert("RGBA" if "A" in raw.getbands() or "transparency" in raw.info else "RGB")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types for broken files
        raise ValueError("ezt a képet nem sikerült megnyitni") from exc
    if kind in ("avatar", "banner"):   # the browser already cropped it; this only guards the proportions
        ratio = size[0] / size[1]
        width, height = min(img.width, int(img.height * ratio)), min(img.height, int(img.width / ratio))
        left, top = (img.width - width) // 2, (img.height - height) // 2
        img = img.crop((left, top, left + width, top + height))
    img.thumbnail(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    if img.mode == "RGBA" and img.getchannel("A").getextrema()[0] < 250:
        img.save(buf, "PNG")
        return buf.getvalue(), "image/png"
    img.convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue(), "image/jpeg"


def upload_name(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


# ------------------------------------------------------------------------------------------- the look
def branding() -> dict[str, Any]:
    try:
        data = json.loads((DATA_DIR / "branding.json").read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _data_url(value: Any) -> bytes | None:
    try:
        return base64.b64decode(str(value).split(",", 1)[1]) if value else None
    except (IndexError, ValueError):
        return None


class PremiumLook:
    def __init__(self, bot: Any, fetch: Any = None) -> None:
        self.bot, self.fetch = bot, fetch   # fetch(url) -> bytes, for links saved before uploads existed
        self._lock = asyncio.Lock()
        self._gold: dict[str, tuple[str, bytes]] = {}
        self._banner_checked = 0.0
        self._tasks: set[asyncio.Task] = set()

    async def gold_picture(self, part: str) -> tuple[str, bytes]:
        """(version, picture). The owner's own gold pictures from the admin panel win over the automatic ones."""
        own = _data_url(branding().get(f"premium_{part}"))
        if own:
            return hashlib.sha256(own).hexdigest()[:12], own
        me = self.bot.user
        if part == "avatar":
            key = str(me.display_avatar.key)
            if self._gold.get(part, ("",))[0] != key:
                asset = me.display_avatar.replace(size=512, static_format="png")
                self._gold[part] = (key, await asyncio.to_thread(gold, await asset.read()))
            return self._gold[part]
        if part in self._gold and time.time() - self._banner_checked < 3600:
            return self._gold[part]
        user = await self.bot.fetch_user(me.id)   # the banner is only known after a fetch
        self._banner_checked = time.time()
        key = str(user.banner.key) if user.banner else f"made-{me.display_avatar.key}"
        if self._gold.get(part, ("",))[0] != key:
            if user.banner:
                made = await asyncio.to_thread(gold, await user.banner.replace(size=1024, static_format="png").read(), 1360)
            else:
                made = await asyncio.to_thread(gold_banner, (await self.gold_picture("avatar"))[1])
            self._gold[part] = (key, made)
        return self._gold[part]

    async def wanted(self, guild_id: int) -> dict[str, str]:
        """What each part should be; an empty value is the normal bot. Pictures are named, not loaded."""
        if not await self.bot.db.is_premium(guild_id):
            return dict.fromkeys(PARTS, "")
        settings, cfg = await self.bot.db.get_guild_settings(guild_id), await extras.load(self.bot.db, guild_id)
        look = {"nick": cfg["bot_nickname"] or ("" if Config.FREE_EDITION else NAME), "bio": settings.get("bot_bio") or ""}
        for part in ("avatar", "banner"):
            look[part] = settings.get(f"bot_{part}_url") or ("" if Config.FREE_EDITION else f"gold:{(await self.gold_picture(part))[0]}")
        return look

    async def _picture(self, guild_id: int, part: str, name: str) -> bytes | None:
        if not name:
            return None
        if name.startswith("gold:"):
            return (await self.gold_picture(part))[1]
        if name.startswith("https://"):
            if self.fetch is None:
                raise ValueError("a kép nem tölthető le")
            return await self.fetch(name)
        row = await self.bot.db.get_media(guild_id, name)
        if row is None:
            raise ValueError("ez a kép már nem létezik, töltsd fel újra")
        return row["data"]

    async def _current(self, guild: discord.Guild) -> dict[str, str]:
        row = await self.bot.db.get_look(guild.id)
        if row:
            return {**dict.fromkeys(PARTS, ""), **json.loads(row["look"])}
        # Never handled here: older versions already changed the profile of Premium servers.
        settings = await self.bot.db.get_guild_settings(guild.id)
        old = {"avatar": settings.get("bot_avatar_url") or "", "banner": settings.get("bot_banner_url") or "", "bio": settings.get("bot_bio") or ""}
        nick = guild.me.nick or ""
        if nick and nick != NAME and (await extras.load(self.bot.db, guild.id))["bot_nickname"] is None and await self.bot.db.is_premium(guild.id):
            await self.bot.db.update_extras(guild.id, bot_nickname=nick)   # keep the name the server already chose
        return {**old, "nick": nick if any(old.values()) or await self.bot.db.is_premium(guild.id) else ""}

    async def apply(self, guild: discord.Guild, force: bool = False) -> str | None:
        """Bring one server up to date. Sends only what changed; returns the reason when Discord refused it."""
        async with self._lock:
            row = await self.bot.db.get_look(guild.id)
            if row and row["error"] and not force and time.time() - row["tried_at"] < RETRY:
                return row["error"]
            current, wanted = await self._current(guild), {}
            try:
                wanted = await self.wanted(guild.id)
                changed = [p for p in PARTS if current.get(p, "") != wanted[p]]
                if not changed:
                    if row is None and any(wanted.values()) or row and row["error"]:
                        await self.bot.db.save_look(guild.id, json.dumps(wanted))
                    return None
                values: dict[str, Any] = {}
                for part in changed:
                    values[part] = await self._picture(guild.id, part, wanted[part]) if part in ("avatar", "banner") else wanted[part] or None
                note = await self._edit(guild, values)
            except (discord.HTTPException, ValueError, OSError) as exc:
                text = f"Discord elutasította: {exc.text or exc}" if isinstance(exc, discord.HTTPException) else str(exc)
                await self.bot.db.save_look(guild.id, json.dumps(current), text[:300])
                logger.warning("A bot megjelenése nem módosítható (guild=%s): %s", guild.id, text)
                return text
            if note:   # everything but the name went through
                wanted["nick"] = current.get("nick", "")
            await self.bot.db.save_look(guild.id, json.dumps(wanted), note)
            logger.info("Bot megjelenés frissítve (guild=%s): %s", guild.id, ", ".join(changed))
            return note

    @staticmethod
    async def _edit(guild: discord.Guild, values: dict[str, Any]) -> str | None:
        try:
            await guild.me.edit(**values, reason="Vantiq Premium")
        except discord.Forbidden:
            if "nick" not in values:
                raise
            rest = {k: v for k, v in values.items() if k != "nick"}
            if rest:   # without the right to change its name the bot can still change its pictures
                await guild.me.edit(**rest, reason="Vantiq Premium")
            return "A bot nem módosíthatja a nevét: add meg neki a Becenév módosítása jogot."
        return None

    async def sweep(self) -> int:
        """Finds servers whose Premium started or ended since the last look."""
        done = 0
        for guild_id in await self.bot.db.look_guilds():
            guild = self.bot.get_guild(guild_id)
            if guild is None or guild.me is None:
                continue
            try:
                await self.apply(guild)
                done += 1
            except Exception:
                logger.exception("Premium megjelenés hiba (guild=%s)", guild_id)
        return done

    def changed(self, guild_id: int) -> None:
        """Called by the database right after Premium was given or taken."""
        guild = self.bot.get_guild(guild_id)
        if guild is None or guild.me is None:
            return
        task = asyncio.get_running_loop().create_task(self.apply(guild, force=True))
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.error("Premium megjelenés hiba", exc_info=task.exception())
