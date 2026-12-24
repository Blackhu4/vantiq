"""
Statisztika csatornák - hangcsatornák, amelyek neve élő számláló (pl. „👥 Tagok: 151”).

* Teljesen szabad szöveg változókkal: {members} {humans} {bots} {online} {in_voice} {boosts} {boost_level}
  {channels} {roles} {emojis} {created} {age_days} {today_messages} {total_messages} {bump_streak} {date}
  és {role:<rang ID>} (ennyi tagnak van meg az adott rang).
* Új, zárt hangcsatornát hoz létre, VAGY átvesz egy meglévőt (pl. amit eddig egy másik bot frissített).
* A Discord csatornánként 10 percenként csak 2 átnevezést enged, ezért egy csatorna legfeljebb ~5,5 percenként
  változik, és csak akkor, ha tényleg más lett a szám.
* Kezelés: `/stats counter add | remove | list`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from config import Config

logger = logging.getLogger("bot.counters")

MIN_RENAME_GAP = 330          # s - Discord allows 2 renames / 10 min per channel; we use at most 1 / 5.5 min
VALUES_TTL = 60               # s - member counts etc.
ONLINE_TTL = 600              # s - approximate presence count (one REST call per guild)
RENAME_TIMEOUT = 20           # s - never let a rate-limited rename block the loop
MAX_TEMPLATE = 100
CATEGORY_NAME = "📊 Statisztikák"

# key, Hungarian label, English label
VARIABLES: list[tuple[str, str, str]] = [
    ("members", "Összes tag", "All members"),
    ("humans", "Emberek (botok nélkül)", "Humans (no bots)"),
    ("bots", "Botok", "Bots"),
    ("online", "Online tagok", "Online members"),
    ("in_voice", "Hangcsatornában", "In voice channels"),
    ("boosts", "Boostok", "Boosts"),
    ("boost_level", "Boost szint", "Boost level"),
    ("channels", "Csatornák", "Channels"),
    ("roles", "Rangok", "Roles"),
    ("emojis", "Emojik", "Emojis"),
    ("created", "Szerver létrehozva (dátum)", "Server created (date)"),
    ("age_days", "Szerver kora (nap)", "Server age (days)"),
    ("today_messages", "Mai üzenetek", "Messages today"),
    ("total_messages", "Összes üzenet", "Total messages"),
    ("bump_streak", "Bump sorozat", "Bump streak"),
    ("date", "Mai dátum", "Today's date"),
]
VARIABLE_KEYS = {v[0] for v in VARIABLES}
PRESETS = [
    "👥 Tagok: {members}", "🙋 Emberek: {humans}", "🤖 Botok: {bots}", "🟢 Online: {online}",
    "🔊 Hangban: {in_voice}", "💎 Boostok: {boosts}", "📅 Szerver készült: {created}",
    "💬 Mai üzenetek: {today_messages}", "🎯 Cél: {members}/200",
]
_TOKEN = re.compile(r"\{(role:\d{15,22}|[a-z_]+)\}")


class CounterError(ValueError):
    """User-facing problem (bad template, missing permission, limit…)."""


def _tz() -> Any:
    try:
        return ZoneInfo(Config.BIRTHDAY_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def fmt_number(n: int) -> str:
    return f"{n:,}".replace(",", " ") if n >= 10000 else str(n)


def fmt_date(dt: datetime, lang: str) -> str:
    local = dt.astimezone(_tz())
    return local.strftime("%Y.%m.%d.") if lang == "hu" else local.strftime("%Y-%m-%d")


def render(template: str, values: dict[str, str], role_counts: dict[int, int] | None = None) -> str:
    """Fill the template. Unknown placeholders stay as written so the user sees the typo."""
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key.startswith("role:"):
            count = (role_counts or {}).get(int(key[5:]))
            return fmt_number(count) if count is not None else "?"
        return values.get(key, match.group(0))
    text = _TOKEN.sub(repl, template)
    text = " ".join(text.split())[:MAX_TEMPLATE]
    return text or "-"


def check_template(template: str) -> str:
    template = " ".join((template or "").split())
    if not template:
        raise CounterError("Adj meg egy szöveget, pl. „👥 Tagok: {members}”.")
    if len(template) > MAX_TEMPLATE:
        raise CounterError(f"Legfeljebb {MAX_TEMPLATE} karakter lehet.")
    unknown = [t for t in _TOKEN.findall(template) if not t.startswith("role:") and t not in VARIABLE_KEYS]
    if unknown:
        raise CounterError("Ismeretlen változó: " + ", ".join("{" + u + "}" for u in unknown))
    return template


def role_ids(template: str) -> set[int]:
    return {int(t[5:]) for t in _TOKEN.findall(template) if t.startswith("role:")}


class ServerCountersCog(commands.Cog, name="Statisztika csatornák"):
    """Élő számlálók hangcsatorna-nevekben."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._values: dict[int, tuple[float, dict[str, str]]] = {}
        self._online: dict[int, tuple[float, int | None]] = {}
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def cog_load(self) -> None:
        if not self.update_loop.is_running():
            self.update_loop.start()

    async def cog_unload(self) -> None:
        self.update_loop.cancel()

    # ------------------------------------------------------------------ values
    async def _online_count(self, guild: discord.Guild) -> int | None:
        cached = self._online.get(guild.id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        count = None
        try:  # REST with_counts: works without the privileged presence intent
            full = await self.bot.fetch_guild(guild.id, with_counts=True)
            count = full.approximate_presence_count
        except (discord.HTTPException, AttributeError, TypeError):
            pass
        self._online[guild.id] = (time.monotonic() + ONLINE_TTL, count)
        return count

    async def values(self, guild: discord.Guild, *, fresh: bool = False) -> dict[str, str]:
        await self.bot.load_members(guild)   # shortly after the start the list is still on its way
        cached = self._values.get(guild.id)
        if cached and not fresh and cached[0] > time.monotonic():
            return cached[1]
        lang = await self.bot.db.get_language(guild.id)
        members = guild.member_count or len(guild.members)
        bots = sum(1 for m in guild.members if m.bot)
        humans = max(members - bots, 0) if guild.members else members
        in_voice = sum(len(getattr(c, "members", [])) for c in [*guild.voice_channels, *guild.stage_channels])
        try:
            stats = await self.bot.db.get_server_stats(guild.id, "all")
        except Exception:  # noqa: BLE001 - stats module optional
            stats = {}
        try:
            bump = await self.bot.db.get_bump_stats(guild.id)
        except Exception:  # noqa: BLE001
            bump = {}
        online = await self._online_count(guild)
        created = guild.created_at
        out = {
            "members": fmt_number(members), "humans": fmt_number(humans), "bots": fmt_number(bots),
            "online": fmt_number(online) if online is not None else "?",
            "in_voice": fmt_number(in_voice), "boosts": fmt_number(guild.premium_subscription_count or 0),
            "boost_level": str(guild.premium_tier),
            "channels": fmt_number(len([c for c in guild.channels if not isinstance(c, discord.CategoryChannel)])),
            "roles": fmt_number(max(len(guild.roles) - 1, 0)), "emojis": fmt_number(len(guild.emojis)),
            "created": fmt_date(created, lang),
            "age_days": fmt_number((datetime.now(timezone.utc) - created).days),
            "today_messages": fmt_number(int(stats.get("today_messages") or 0)),
            "total_messages": fmt_number(int(stats.get("total_messages") or 0)),
            "bump_streak": fmt_number(int(bump.get("current_streak") or 0)),
            "date": fmt_date(datetime.now(timezone.utc), lang),
        }
        self._values[guild.id] = (time.monotonic() + VALUES_TTL, out)
        return out

    @staticmethod
    def role_counts(guild: discord.Guild, ids: set[int]) -> dict[int, int]:
        out = {}
        for rid in ids:
            role = guild.get_role(rid)
            if role is not None:
                out[rid] = len(role.members)
        return out

    async def preview(self, guild: discord.Guild, template: str) -> str:
        return render(template, await self.values(guild), self.role_counts(guild, role_ids(template)))

    # ------------------------------------------------------------------ apply
    async def apply(self, guild: discord.Guild, row: dict[str, Any], *, force: bool = False) -> str | None:
        """Rename the channel if its counter changed and the rate limit allows. Returns the error, if any."""
        async with self._locks[int(row["channel_id"])]:
            channel = guild.get_channel(int(row["channel_id"]))
            if channel is None:
                err = "A csatorna törölve lett."
                await self.bot.db.update_stat_channel(guild.id, row["id"], last_error=err)
                return err
            name = render(row["template"], await self.values(guild), self.role_counts(guild, role_ids(row["template"])))
            if channel.name == name:
                if row.get("last_error") or row.get("last_name") != name:
                    await self.bot.db.update_stat_channel(guild.id, row["id"], last_name=name, last_error=None)
                return None
            now = int(time.time())
            if not force and now - int(row.get("last_update") or 0) < MIN_RENAME_GAP:
                return None  # Discord rate limit: the next round will do it
            me = guild.me
            if me is None or not channel.permissions_for(me).manage_channels:
                err = "A botnak nincs Csatornák kezelése joga ehhez a csatornához."
                await self.bot.db.update_stat_channel(guild.id, row["id"], last_error=err)
                return err
            try:
                await asyncio.wait_for(channel.edit(name=name, reason="Vantiq statisztika csatorna"), RENAME_TIMEOUT)
            except asyncio.TimeoutError:
                err = "A Discord most korlátozza az átnevezést - pár perc múlva újra próbálom."
                await self.bot.db.update_stat_channel(guild.id, row["id"], last_update=now, last_error=err)
                return err
            except discord.HTTPException as exc:
                err = f"A Discord elutasította az átnevezést: {exc.text or exc.status}"[:300]
                await self.bot.db.update_stat_channel(guild.id, row["id"], last_update=now, last_error=err)
                return err
            await self.bot.db.update_stat_channel(guild.id, row["id"], last_name=name, last_update=now, last_error=None)
            return None

    @tasks.loop(seconds=60)
    async def update_loop(self) -> None:
        try:
            rows = await self.bot.db.list_stat_channels()
        except Exception:  # noqa: BLE001 - DB closed during shutdown
            return
        by_guild: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_guild[int(r["guild_id"])].append(r)
        now = int(time.time())
        for gid, items in by_guild.items():
            guild = self.bot.get_guild(gid)
            if guild is None or not running(self.bot, "counters"):
                continue
            due = [r for r in items if now - int(r.get("last_update") or 0) >= MIN_RENAME_GAP]
            for r in due:
                try:
                    await self.apply(guild, r)
                except Exception:  # noqa: BLE001 - one channel must not stop the rest
                    logger.exception("Statisztika csatorna frissítési hiba (guild=%s, counter=%s)", gid, r["id"])

    @update_loop.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ management
    async def limit_for(self, guild_id: int) -> int:
        return Config.MAX_STAT_CHANNELS

    async def _category(self, guild: discord.Guild, category_id: int | None) -> discord.CategoryChannel:
        if category_id:
            cat = guild.get_channel(int(category_id))
            if not isinstance(cat, discord.CategoryChannel):
                raise CounterError("A kategória nem található.")
            return cat
        existing = next((c for c in guild.categories if c.name == CATEGORY_NAME), None)
        if existing:
            return existing
        return await guild.create_category(CATEGORY_NAME, position=0, reason="Vantiq statisztika csatornák")

    async def create(self, guild: discord.Guild, template: str, *, channel_id: int | None = None,
                     category_id: int | None = None) -> dict[str, Any]:
        """New locked voice channel (or take over an existing one) showing `template`."""
        template = check_template(template)
        rows = await self.bot.db.list_stat_channels(guild.id)
        limit = await self.limit_for(guild.id)
        if len(rows) >= limit:
            raise CounterError(f"Elérted a limitet ({limit} statisztika csatorna).")
        me = guild.me
        if me is None or not me.guild_permissions.manage_channels:
            raise CounterError("A botnak kell a Csatornák kezelése jog.")
        name = await self.preview(guild, template)
        if channel_id:
            channel = guild.get_channel(int(channel_id))
            if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                raise CounterError("Csak hangcsatorna lehet statisztika csatorna (a szöveges csatornák neve nem "
                                   "tartalmazhat szóközt és nagybetűt).")
            if any(int(r["channel_id"]) == channel.id for r in rows):
                raise CounterError("Ez a csatorna már statisztika csatorna.")
            if not channel.permissions_for(me).manage_channels:
                raise CounterError("A botnak nincs Csatornák kezelése joga ehhez a csatornához.")
        else:
            category = await self._category(guild, category_id)
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
                me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True),
            }
            try:
                channel = await guild.create_voice_channel(name, category=category, overwrites=overwrites,
                                                           reason="Vantiq statisztika csatorna")
            except discord.HTTPException as exc:
                raise CounterError(f"A csatorna létrehozása sikertelen: {exc.text or exc.status}") from exc
        counter_id = await self.bot.db.add_stat_channel(guild.id, channel.id, template)
        row = await self.bot.db.get_stat_channel(guild.id, counter_id)
        if channel_id:
            await self.apply(guild, row, force=True)  # a taken-over channel gets its new name right away
            row = await self.bot.db.get_stat_channel(guild.id, counter_id)
        else:
            await self.bot.db.update_stat_channel(guild.id, counter_id, last_name=name, last_update=int(time.time()))
            row = await self.bot.db.get_stat_channel(guild.id, counter_id)
        return row

    async def change(self, guild: discord.Guild, counter_id: int, template: str) -> dict[str, Any]:
        template = check_template(template)
        row = await self.bot.db.get_stat_channel(guild.id, counter_id)
        if row is None:
            raise CounterError("Nincs ilyen statisztika csatorna.")
        await self.bot.db.update_stat_channel(guild.id, counter_id, template=template)
        row = await self.bot.db.get_stat_channel(guild.id, counter_id)
        await self.apply(guild, row)  # renames now if the rate limit allows, else within ~5 minutes
        return await self.bot.db.get_stat_channel(guild.id, counter_id)

    async def remove(self, guild: discord.Guild, counter_id: int, *, delete_channel: bool = False) -> bool:
        row = await self.bot.db.get_stat_channel(guild.id, counter_id)
        if row is None:
            return False
        await self.bot.db.delete_stat_channel(guild.id, counter_id)
        if delete_channel:
            channel = guild.get_channel(int(row["channel_id"]))
            if channel is not None:
                try:
                    await channel.delete(reason="Vantiq statisztika csatorna törölve")
                except discord.HTTPException:
                    pass
        return True

    def describe(self, guild: discord.Guild, row: dict[str, Any]) -> dict[str, Any]:
        channel = guild.get_channel(int(row["channel_id"]))
        wait = MIN_RENAME_GAP - (int(time.time()) - int(row.get("last_update") or 0))
        return {"id": row["id"], "channel_id": str(row["channel_id"]), "template": row["template"],
                "channel_name": channel.name if channel else None, "exists": channel is not None,
                "last_error": row.get("last_error") or "", "next_update_in": max(wait, 0)}


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ServerCountersCog(bot))
