"""
Vantiq - Szerver napló (audit log) rendszer  (v3 - eseményenként állítható)
===========================================================================
* Fő log csatorna (`/logs set`) + kategóriánként saját csatorna (`/logs channel`).
* Minden esemény külön ki/bekapcsolható (`/logs event`).
* Kivételezett csatornák (üzenet események), bot üzenetek kihagyása.
* Hibadiagnosztika: ha a csatorna törölve lett vagy a botnak nincs joga, a `/logs status`, a `/logs test`
  pontosan megmondja, mi a baj (korábban ilyenkor csendben nem történt semmi).
* A beállítások 30 mp-ig vannak cache-elve, egy mentés azonnal érvényes.

DEDUPLIKÁCIÓ: minden eseményhez kulcs (<event>:<guild>:<target>), DEDUP_TTL-en belül nem logolunk kétszer.
MESSAGE DELETE: csak on_raw_message_delete; a bulk delete előre regisztrálja a kulcsokat.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.reply_language import literal
from bot.core.bot import CommunityBot
from bot.core.texts import speaker
from bot.core import log_texts
from bot.core.log_texts import mark
from bot.core.utils import create_embed, error_embed, success_embed, truncate

logger = logging.getLogger("bot.server_logs")

AUDIT_LOG_DELAY = 0.6
AUDIT_LOG_MAX_AGE = 10
DEDUP_TTL = 5.0
DEDUP_CLEANUP_INTERVAL = 30
CONFIG_TTL = 30.0
PROBLEM_LOG_EVERY = 600.0
FIELD_MAX = 1024
DESC_MAX = 4096
FOOTER_TEXT = "Vantiq • Server Logs"

# (category key, emoji, Hungarian title, English title, [(event key, Hungarian label, English label)])
LOG_CATEGORIES: list[tuple[str, str, str, str, list[tuple[str, str, str]]]] = [
    ("members", "👥", "Tagok", "Members", [
        ("member_join", "Belépés", "Joins"),
        ("member_leave", "Kilépés", "Leaves"),
    ]),
    ("moderation", "🔨", "Moderáció", "Moderation", [
        ("member_kick", "Kirúgás", "Kicks"),
        ("member_ban", "Kitiltás", "Bans"),
        ("member_unban", "Kitiltás feloldása", "Unbans"),
        ("member_timeout", "Timeout", "Timeouts"),
        ("mod_case", "Vantiq moderációs esetek (/warn add, /mute…)", "Vantiq moderation cases (/warn add, /mute…)"),
    ]),
    ("automod", "🛡️", "AutoMod & Anti-Raid", "AutoMod & anti-raid", [
        ("automod_action", "AutoMod beavatkozás", "AutoMod actions"),
        ("antiraid_alert", "Raid riasztás", "Raid alerts"),
    ]),
    ("member_updates", "🏷️", "Tag változások", "Member changes", [
        ("member_nick", "Becenév", "Nicknames"),
        ("member_roles", "Rang hozzáadás / elvétel", "Role added / removed"),
        ("role_panel", "Rang panel használat", "Role panel use"),
    ]),
    ("messages", "💬", "Üzenetek", "Messages", [
        ("message_delete", "Törlés", "Deletions"),
        ("message_bulk_delete", "Tömeges törlés", "Bulk deletions"),
        ("message_edit", "Szerkesztés", "Edits"),
    ]),
    ("voice", "🔊", "Hang", "Voice", [
        ("voice_join", "Csatlakozás", "Joins"),
        ("voice_leave", "Kilépés", "Leaves"),
        ("voice_move", "Csatornaváltás", "Moves"),
        ("voice_moderation", "Szerver némítás / süketítés", "Server mute / deafen"),
    ]),
    ("roles", "🎭", "Rangok", "Roles", [
        ("role_create", "Létrehozás", "Created"),
        ("role_delete", "Törlés", "Deleted"),
        ("role_update", "Módosítás", "Changed"),
    ]),
    ("channels", "📁", "Csatornák", "Channels", [
        ("channel_create", "Létrehozás", "Created"),
        ("channel_delete", "Törlés", "Deleted"),
        ("channel_update", "Módosítás (név, téma, jogosultságok…)", "Changed (name, topic, permissions…)"),
        ("thread_create", "Szál létrehozás", "Thread created"),
        ("thread_delete", "Szál törlés", "Thread deleted"),
    ]),
    ("server", "⚙️", "Szerver", "Server", [
        ("guild_update", "Szerver beállítások", "Server settings"),
        ("expressions_update", "Emojik és matricák", "Emojis and stickers"),
        ("invite_create", "Meghívó létrehozás", "Invite created"),
        ("invite_delete", "Meghívó törlés", "Invite deleted"),
    ]),
]
EVENT_CATEGORY: dict[str, str] = {e[0]: cat for cat, _i, _h, _e, events in LOG_CATEGORIES for e in events}
CATEGORY_KEYS = [c[0] for c in LOG_CATEGORIES]
MESSAGE_EVENTS = {"message_delete", "message_bulk_delete", "message_edit"}


def default_config() -> dict[str, Any]:
    return {"main": None, "channels": {}, "disabled": [], "ignored_channels": [], "ignore_bots": True}


def parse_config(main_id: int | None, raw: str | None) -> dict[str, Any]:
    cfg = default_config()
    cfg["main"] = int(main_id) if main_id else None
    try:
        data = json.loads(raw or "{}")
    except (ValueError, TypeError):
        data = {}
    if isinstance(data, dict):
        chans = data.get("channels") or {}
        if isinstance(chans, dict):
            cfg["channels"] = {k: int(v) for k, v in chans.items() if k in CATEGORY_KEYS and str(v).isdigit() and int(v)}
        cfg["disabled"] = sorted({e for e in data.get("disabled") or [] if e in EVENT_CATEGORY})
        cfg["ignored_channels"] = sorted({int(c) for c in data.get("ignored_channels") or [] if str(c).isdigit()})
        cfg["ignore_bots"] = bool(data.get("ignore_bots", True))
    return cfg


def dump_config(cfg: dict[str, Any]) -> str:
    return json.dumps({"channels": {k: str(v) for k, v in cfg["channels"].items()}, "disabled": cfg["disabled"],
                       "ignored_channels": [str(c) for c in cfg["ignored_channels"]],
                       "ignore_bots": bool(cfg["ignore_bots"])})


def channel_for_event(cfg: dict[str, Any], event: str) -> int | None:
    """Which channel id an event goes to (None = not logged)."""
    if event in cfg["disabled"]:
        return None
    category = EVENT_CATEGORY.get(event)
    return cfg["channels"].get(category) or cfg["main"] if category else cfg["main"]


async def _fetch_audit_entry(guild: discord.Guild, action: discord.AuditLogAction, target_id: int | None = None,
                             max_age: int = AUDIT_LOG_MAX_AGE) -> discord.AuditLogEntry | None:
    """Latest matching audit log entry (target + time window), or None."""
    await asyncio.sleep(AUDIT_LOG_DELAY)
    try:
        now = datetime.now(timezone.utc)
        async for entry in guild.audit_logs(limit=5, action=action):
            if (now - entry.created_at).total_seconds() > max_age:
                break
            if target_id is None or (entry.target and getattr(entry.target, "id", None) == target_id):
                return entry
    except discord.Forbidden:
        logger.debug("Nincs View Audit Log jog a(z) %d szerveren.", guild.id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Audit log lekérési hiba: %s", exc)
    return None


def _who(entry: discord.AuditLogEntry | None, default: str = mark("Ismeretlen")) -> str:
    return f"{entry.user.mention}\n`{entry.user}`" if entry and entry.user else default


def _reason(entry: discord.AuditLogEntry) -> str:
    """What a moderator wrote stays as it is; the bot's own reasons are translated."""
    me = getattr(entry.guild, "me", None)
    return mark(entry.reason or "") if me is not None and entry.user and entry.user.id == me.id else entry.reason or ""


async def log_destination(bot: Any, guild: discord.Guild, event: str) -> discord.abc.Messageable | None:
    """For other cogs: where to post an `event` (respects per-event switches and category channels)."""
    cog = bot.get_cog("Szerver Logok")
    if cog is not None and hasattr(cog, "destination"):
        return await cog.destination(guild, event)
    settings = await bot.db.get_guild_settings(guild.id)  # cog not loaded: old behaviour
    ch = guild.get_channel(settings.get("log_channel_id") or 0)
    return ch if isinstance(ch, discord.TextChannel) else None


_BARE = re.compile(r"^[^\w\[(]+")   # titles carry no emoji: the coloured edge already says what happened
LOOK = speaker({
    "edited": ("**Message edited in** {where}", "**Üzenet szerkesztve itt:** {where}", "**Nachricht bearbeitet in** {where}", "**メッセージ編集：** {where}"),
    "deleted": ("**Message deleted in** {where}", "**Üzenet törölve itt:** {where}", "**Nachricht gelöscht in** {where}", "**メッセージ削除：** {where}"),
    "bulk": ("**{n} messages deleted in** {where}", "**{n} üzenet törölve itt:** {where}", "**{n} Nachrichten gelöscht in** {where}", "**{n} 件のメッセージ削除：** {where}"),
    "saved": ("{n} of them are in the attached file.", "Ebből {n} a csatolt fájlban olvasható.", "{n} davon stehen in der angehängten Datei.", "うち {n} 件を添付ファイルに保存しました。"),
    "old": ("Old", "Régi", "Alt", "変更前"), "new": ("New", "Új", "Neu", "変更後"), "content": ("Content", "Tartalom", "Inhalt", "内容"), "files": ("Files", "Fájlok", "Dateien", "ファイル"),
    "sent": ("Sent", "Elküldve", "Gesendet", "送信"), "by": ("Deleted by", "Törölte", "Gelöscht von", "削除した人"), "jump": ("Jump", "Ugrás", "Springen", "移動"),
    "nothing": ("*no text*", "*nincs szöveg*", "*kein Text*", "*テキストなし*"), "unknown": ("The message was sent before I started, so I don't know its content.", "Az üzenet az indulásom előtt íródott, ezért nem ismerem a tartalmát.",
                "Die Nachricht wurde vor meinem Start geschrieben, daher kenne ich ihren Inhalt nicht.", "起動前のメッセージのため、内容は不明です。"),
})


class ServerLogsCog(commands.Cog, name="Szerver Logok"):
    """Szerver események naplózása - eseményenként állítható csatornákba."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._config_cache: dict[int, tuple[float, dict[str, Any]]] = {}
        self._dedup: dict[str, float] = {}
        # (guild_id, channel_id) -> (problem text, when) - shown by /logs status
        self._problems: dict[tuple[int, int], tuple[str, float]] = {}
        self._warned: dict[tuple[int, int], float] = {}
        self._missing_until: dict[tuple[int, int], float] = {}
        self._cleanup_task: asyncio.Task[None] | None = None

    async def cog_load(self) -> None:
        self._cleanup_task = asyncio.create_task(self._dedup_cleanup_loop())

    def cog_unload(self) -> None:
        if self._cleanup_task:
            self._cleanup_task.cancel()

    # ─── Deduplikáció ────────────────────────────────────────────────────────
    def _is_duplicate(self, key: str, ttl: float = DEDUP_TTL) -> bool:
        now = time.monotonic()
        if key in self._dedup and self._dedup[key] > now:
            return True
        self._dedup[key] = now + ttl
        return False

    def _register_key(self, key: str, ttl: float = DEDUP_TTL) -> None:
        self._dedup[key] = time.monotonic() + ttl

    async def _dedup_cleanup_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(DEDUP_CLEANUP_INTERVAL)
                now = time.monotonic()
                for k in [k for k, exp in self._dedup.items() if exp <= now]:
                    self._dedup.pop(k, None)
        except asyncio.CancelledError:
            pass

    # ─── Beállítások ─────────────────────────────────────────────────────────
    async def config(self, guild_id: int) -> dict[str, Any]:
        cached = self._config_cache.get(guild_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        settings = await self.bot.db.get_guild_settings(guild_id)
        cfg = parse_config(settings.get("log_channel_id"), await self.bot.db.get_log_config(guild_id))
        self._config_cache[guild_id] = (time.monotonic() + CONFIG_TTL, cfg)
        return cfg

    def invalidate(self, guild_id: int) -> None:
        self._config_cache.pop(guild_id, None)
        for key in [k for k in self._missing_until if k[0] == guild_id]:
            self._missing_until.pop(key, None)

    _invalidate_cache = invalidate  # old name, still used by other modules

    async def save_config(self, guild_id: int, cfg: dict[str, Any]) -> None:
        await self.bot.db.update_guild_settings(guild_id, log_channel_id=cfg["main"])
        await self.bot.db.set_log_config(guild_id, dump_config(cfg))
        self.invalidate(guild_id)

    # ─── Csatorna feloldás + diagnosztika ────────────────────────────────────
    def _problem(self, guild: discord.Guild, channel_id: int, text: str | None) -> None:
        key = (guild.id, channel_id)
        if text is None:
            self._problems.pop(key, None)
            return
        self._problems[key] = (text, time.time())
        if time.monotonic() - self._warned.get(key, -PROBLEM_LOG_EVERY) >= PROBLEM_LOG_EVERY:
            self._warned[key] = time.monotonic()
            logger.warning("Log csatorna nem használható (guild=%d, channel=%d): %s", guild.id, channel_id, text)

    async def resolve(self, guild: discord.Guild, channel_id: int) -> tuple[Any | None, str | None]:
        """Return (channel, None) when the bot can post there, else (None, reason in Hungarian)."""
        key = (guild.id, channel_id)
        ch: Any = guild.get_channel_or_thread(channel_id)
        if ch is None:
            if self._missing_until.get(key, 0) > time.monotonic():
                return None, self._problems.get(key, ("A csatorna nem található.", 0))[0]
            try:
                ch = await guild.fetch_channel(channel_id)
            except discord.NotFound:
                self._missing_until[key] = time.monotonic() + 300
                self._problem(guild, channel_id, "A log csatorna törölve lett - állíts be újat.")
                return None, self._problems[key][0]
            except discord.Forbidden:
                self._missing_until[key] = time.monotonic() + 300
                self._problem(guild, channel_id, "A bot nem látja a log csatornát (Csatorna megtekintése jog hiányzik).")
                return None, self._problems[key][0]
            except discord.HTTPException:
                return None, "A csatorna most nem kérdezhető le."
        if isinstance(ch, (discord.CategoryChannel, discord.ForumChannel)) or not hasattr(ch, "send"):
            self._problem(guild, channel_id, "Ez nem szöveges csatorna - válassz szöveges csatornát.")
            return None, self._problems[key][0]
        me = guild.me
        if me is not None and hasattr(ch, "permissions_for"):
            perms = ch.permissions_for(me)
            missing = [name for name, ok in (("Csatorna megtekintése", perms.view_channel),
                                             ("Üzenetek küldése", perms.send_messages),
                                             ("Linkek beágyazása", perms.embed_links)) if not ok]
            if isinstance(ch, discord.Thread) and not perms.send_messages_in_threads:
                missing.append("Üzenetküldés szálakban")
            if missing:
                self._problem(guild, channel_id, "Hiányzó botjogosultság: " + ", ".join(missing))
                return None, self._problems[key][0]
        self._problem(guild, channel_id, None)
        return ch, None

    async def destination(self, guild: discord.Guild, event: str) -> Any | None:
        try:
            cfg = await self.config(guild.id)
        except Exception:  # noqa: BLE001 - DB closed during shutdown
            return None
        channel_id = channel_for_event(cfg, event)
        if not channel_id:
            return None
        ch, _problem = await self.resolve(guild, channel_id)
        return ch

    async def ignored(self, guild: discord.Guild, channel_id: int | None, is_bot: bool = False) -> bool:
        """Message events: skip ignored channels, the log channels themselves and (optionally) bots."""
        cfg = await self.config(guild.id)
        if is_bot and cfg["ignore_bots"]:
            return True
        if channel_id is None:
            return False
        log_channels = {cfg["main"], *cfg["channels"].values()}
        if channel_id in cfg["ignored_channels"] or channel_id in log_channels:
            return True
        parent = getattr(guild.get_channel_or_thread(channel_id), "parent_id", None)  # threads of ignored channels
        return parent is not None and parent in cfg["ignored_channels"]

    async def diagnostics(self, guild: discord.Guild) -> list[dict[str, Any]]:
        """Every configured log channel with its problem (None = OK)."""
        cfg = await self.config(guild.id)
        targets: dict[int, list[str]] = {}
        if cfg["main"]:
            targets.setdefault(cfg["main"], []).append("main")
        for cat, cid in cfg["channels"].items():
            targets.setdefault(cid, []).append(cat)
        out = []
        for cid, uses in targets.items():
            self._missing_until.pop((guild.id, cid), None)  # always look again when someone asks
            ch, problem = await self.resolve(guild, cid)
            out.append({"id": cid, "name": getattr(ch, "name", None), "uses": uses, "problem": problem})
        return out

    async def audit_log_ok(self, guild: discord.Guild) -> bool:
        me = guild.me
        return bool(me and me.guild_permissions.view_audit_log)

    # ─── Egységes log küldő ──────────────────────────────────────────────────
    async def send_log(self, guild: discord.Guild, *, title: str, description: str | None = None,
                       color: int = 0x5865F2, fields: list[tuple[str, str, bool]] | None = None,
                       author: discord.abc.User | None = None, thumbnail_url: str | None = None,
                       footer_extra: str | None = None, event: str = "misc", channel: Any | None = None,
                       jump: str | None = None, file: discord.File | None = None) -> bool:
        """Build the embed and post it where `event` is routed. Returns True when it was sent.

        The colour says what happened, the author line says who, the footer carries the ID. Fields that would only repeat
        those are left out. ``jump`` adds a button that leads to the message.
        """
        log_channel = channel or await self.destination(guild, event)
        if log_channel is None:
            return False

        lang = await self.bot.db.get_language(guild.id)
        # Decided on the Hungarian names, before anything is translated.
        fields = [f for f in fields or [] if not f[0].endswith(" ID") and not (author and f[0] in ("Felhasználó", "Tag"))]
        title = log_texts.label(_BARE.sub("", title), lang)
        description = log_texts.lines(description, lang) if description else None
        fields = [(log_texts.label(name, lang), log_texts.value(str(text), lang), inline) for name, text, inline in fields if text]
        footer = log_texts.lines(footer_extra, lang) if footer_extra else FOOTER_TEXT

        embed = discord.Embed(title=truncate(title, 256) or None,
                              description=truncate(description, DESC_MAX) if description else None, color=color)
        embed.timestamp = datetime.now(timezone.utc)
        embed.set_footer(text=footer)
        if author:
            embed.set_author(name=str(author), icon_url=author.display_avatar.url if author.display_avatar else None)
        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)
        for name, value, inline in fields or []:
            if value:
                embed.add_field(name=truncate(name, 256), value=truncate(str(value), FIELD_MAX), inline=inline)

        try:
            with literal():   # every text above is ready
                more: dict[str, Any] = {"file": file} if file else {}
                if jump:
                    more["view"] = discord.ui.View().add_item(discord.ui.Button(label=LOOK(lang, "jump"), url=jump))
                await log_channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), **more)
            return True
        except discord.Forbidden:
            self._problem(guild, log_channel.id, "A Discord elutasította a küldést (hiányzó jogosultság).")
        except discord.NotFound:
            self._problem(guild, log_channel.id, "A log csatorna törölve lett - állíts be újat.")
            self.invalidate(guild.id)
        except discord.HTTPException as exc:
            logger.warning("Log küldési hiba (guild=%d): %s", guild.id, exc)
        return False

    # =========================================================================
    # SLASH COMMANDS - /logs set | disable | status | channel | event | ignore | test
    # =========================================================================
    logs_group = app_commands.Group(name="logs", description="Szerver napló beállítása",
                                    default_permissions=discord.Permissions(manage_guild=True), guild_only=True)

    @staticmethod
    def _allowed(interaction: discord.Interaction) -> bool:
        m = interaction.user
        return isinstance(m, discord.Member) and (m.guild_permissions.manage_guild or m.guild_permissions.administrator)

    async def _deny(self, interaction: discord.Interaction, hu: bool) -> None:
        await interaction.response.send_message(
            "❌ **Szerver kezelése** jog szükséges." if hu else "❌ You need the **Manage Server** permission.",
            ephemeral=True)

    async def _hu(self, interaction: discord.Interaction) -> bool:
        return await self.bot.db.get_language(interaction.guild_id) == "hu"

    async def _explain(self, interaction: discord.Interaction, problem: str | None) -> str | None:
        return log_texts.problem(problem, await self.bot.db.get_language(interaction.guild_id)) if problem else None

    @logs_group.command(name="set", description="Fő log csatorna beállítása (ide megy minden, aminek nincs saját csatornája)")
    @app_commands.describe(channel="A szöveges csatorna, ahova a logokat küldjük")
    async def logs_set(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        hu = await self._hu(interaction)
        if not self._allowed(interaction):
            await self._deny(interaction, hu)
            return
        cfg = dict(await self.config(interaction.guild_id))
        cfg["main"] = channel.id
        await self.save_config(interaction.guild_id, cfg)
        _ch, problem = await self.resolve(interaction.guild, channel.id)
        if problem:
            await interaction.response.send_message(embed=error_embed(
                "Beállítva, de nem tudok írni oda" if hu else "Saved, but the bot cannot post there",
                f"{channel.mention}: {await self._explain(interaction, problem)}"), ephemeral=True)
            return
        await interaction.response.send_message(embed=success_embed(
            "Log csatorna beállítva" if hu else "Log channel configured",
            (f"Log üzenetek → {channel.mention}\nKategóriánként külön csatorna: `/logs channel` · "
             "események ki/be: `/logs event`" if hu else
             f"Log messages → {channel.mention}\nPer-category channels: `/logs channel` · switch events: "
             "`/logs event`")), ephemeral=True)
        await self.send_log(interaction.guild, title="✅ Log Rendszer Aktiválva", color=0x2ECC71,
                            description=f"Log rendszer beállítva.\nBeállította: {interaction.user.mention}",
                            channel=channel)

    @logs_group.command(name="disable", description="Naplózás teljes kikapcsolása")
    async def logs_disable(self, interaction: discord.Interaction) -> None:
        hu = await self._hu(interaction)
        if not self._allowed(interaction):
            await self._deny(interaction, hu)
            return
        cfg = dict(await self.config(interaction.guild_id))
        cfg["main"], cfg["channels"] = None, {}
        await self.save_config(interaction.guild_id, cfg)
        await interaction.response.send_message(embed=success_embed(
            "Naplózás kikapcsolva" if hu else "Logging disabled",
            "Nem küldök több log üzenetet." if hu else "No more log messages will be sent."), ephemeral=True)

    @logs_group.command(name="channel", description="Egy kategória saját log csatornája (üresen: a fő log csatornába megy)")
    @app_commands.describe(category="Melyik eseménycsoport", channel="Saját csatorna (hagyd üresen a visszaállításhoz)")
    @app_commands.choices(category=[app_commands.Choice(name=f"{c[1]} {c[2]} / {c[3]}", value=c[0]) for c in LOG_CATEGORIES])
    async def logs_channel(self, interaction: discord.Interaction, category: app_commands.Choice[str],
                           channel: discord.TextChannel | None = None) -> None:
        hu = await self._hu(interaction)
        if not self._allowed(interaction):
            await self._deny(interaction, hu)
            return
        cfg = dict(await self.config(interaction.guild_id))
        cfg["channels"] = dict(cfg["channels"])
        if channel is None:
            cfg["channels"].pop(category.value, None)
        else:
            cfg["channels"][category.value] = channel.id
        await self.save_config(interaction.guild_id, cfg)
        target = channel.mention if channel else ("a fő log csatorna" if hu else "the main log channel")
        problem = (await self.resolve(interaction.guild, channel.id))[1] if channel else None
        name = next(c[2 if hu else 3] for c in LOG_CATEGORIES if c[0] == category.value)
        text = f"**{name}** → {target}" + (f"\n⚠️ {await self._explain(interaction, problem)}" if problem else "")
        await interaction.response.send_message(embed=(error_embed if problem else success_embed)(
            "Mentve" if hu else "Saved", text), ephemeral=True)

    async def event_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        hu = await self._hu(interaction)
        out = []
        for _cat, emoji, cat_hu, cat_en, events in LOG_CATEGORIES:
            for key, label_hu, label_en in events:
                label = f"{emoji} {cat_hu if hu else cat_en}: {label_hu if hu else label_en}"
                if current.lower() in label.lower() or current.lower() in key:
                    out.append(app_commands.Choice(name=label[:100], value=key))
        return out[:25]

    @logs_group.command(name="event", description="Egy esemény naplózásának be- vagy kikapcsolása")
    @app_commands.describe(event="Melyik esemény", enabled="Naplózza-e")
    @app_commands.autocomplete(event=event_autocomplete)
    async def logs_event(self, interaction: discord.Interaction, event: str, enabled: bool) -> None:
        hu = await self._hu(interaction)
        if not self._allowed(interaction):
            await self._deny(interaction, hu)
            return
        if event not in EVENT_CATEGORY:
            await interaction.response.send_message("❌ " + ("Ismeretlen esemény." if hu else "Unknown event."), ephemeral=True)
            return
        cfg = dict(await self.config(interaction.guild_id))
        disabled = set(cfg["disabled"])
        disabled.discard(event) if enabled else disabled.add(event)
        cfg["disabled"] = sorted(disabled)
        await self.save_config(interaction.guild_id, cfg)
        await interaction.response.send_message(embed=success_embed(
            "Mentve" if hu else "Saved", f"`{event}` → **{('be' if enabled else 'ki') if hu else ('on' if enabled else 'off')}**"),
            ephemeral=True)

    @logs_group.command(name="ignore", description="Csatorna kivétele az üzenet-naplózásból (újra futtatva visszateszi)")
    @app_commands.describe(channel="A csatorna, amelynek az üzeneteit nem naplózzuk")
    async def logs_ignore(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        hu = await self._hu(interaction)
        if not self._allowed(interaction):
            await self._deny(interaction, hu)
            return
        cfg = dict(await self.config(interaction.guild_id))
        ignored = set(cfg["ignored_channels"])
        now_ignored = channel.id not in ignored
        ignored.add(channel.id) if now_ignored else ignored.discard(channel.id)
        cfg["ignored_channels"] = sorted(ignored)
        await self.save_config(interaction.guild_id, cfg)
        await interaction.response.send_message(embed=success_embed(
            "Mentve" if hu else "Saved",
            (f"{channel.mention} üzeneteit **nem** naplózom." if now_ignored else f"{channel.mention} üzeneteit újra naplózom.")
            if hu else (f"Messages in {channel.mention} are **not** logged." if now_ignored
                        else f"Messages in {channel.mention} are logged again.")), ephemeral=True)

    @logs_group.command(name="test", description="Teszt üzenet minden beállított log csatornába")
    async def logs_test(self, interaction: discord.Interaction) -> None:
        hu = await self._hu(interaction)
        if not self._allowed(interaction):
            await self._deny(interaction, hu)
            return
        await interaction.response.defer(ephemeral=True)
        results = await self.send_tests(interaction.guild, interaction.user)
        if not results:
            await interaction.followup.send(embed=error_embed(
                "Nincs log csatorna" if hu else "No log channel",
                "Állíts be egyet: `/logs set`" if hu else "Set one with `/logs set`"), ephemeral=True)
            return
        for r in results:
            r["problem"] = await self._explain(interaction, r["problem"])
        lines = [f"{'✅' if r['ok'] else '❌'} <#{r['id']}> - {r['problem'] or ('elküldve' if hu else 'sent')}" for r in results]
        await interaction.followup.send(embed=(success_embed if all(r["ok"] for r in results) else error_embed)(
            "Log teszt" if hu else "Log test", "\n".join(lines)), ephemeral=True)

    async def send_tests(self, guild: discord.Guild, user: discord.abc.User | None) -> list[dict[str, Any]]:
        out = []
        for d in await self.diagnostics(guild):
            ok = False
            if d["problem"] is None:
                ch, _ = await self.resolve(guild, d["id"])
                cats = ", ".join(mark("fő" if u == "main" else next(c[2] for c in LOG_CATEGORIES if c[0] == u)) for u in d["uses"])
                ok = await self.send_log(guild, title="🧪 Log Teszt", color=0x5865F2, channel=ch,
                                         description=f"Ez a csatorna működik. Ide kerül: **{cats}**"
                                                     + (f"\nKérte: {user.mention}" if user else ""))
                if not ok:
                    d["problem"] = self._problems.get((guild.id, d["id"]), ("Küldés sikertelen.", 0))[0]
            out.append({"id": d["id"], "ok": ok, "problem": d["problem"]})
        return out

    @logs_group.command(name="status", description="Naplózás állapota és hibadiagnosztika")
    async def logs_status(self, interaction: discord.Interaction) -> None:
        hu = await self._hu(interaction)
        guild = interaction.guild
        cfg = await self.config(guild.id)
        if not cfg["main"] and not cfg["channels"]:
            await interaction.response.send_message(embed=error_embed(
                "Naplózás" if hu else "Logging",
                "Nincs beállítva. Használd a `/logs set` parancsot." if hu else "Not configured. Use `/logs set`."),
                ephemeral=True)
            return
        diag = {d["id"]: d for d in await self.diagnostics(guild)}
        lines = []
        for cat, emoji, cat_hu, cat_en, events in LOG_CATEGORIES:
            cid = cfg["channels"].get(cat) or cfg["main"]
            on = [e for e in events if e[0] not in cfg["disabled"]]
            state = "⛔" if not cid or not on else ("⚠️" if diag.get(cid, {}).get("problem") else "✅")
            where = f"<#{cid}>" if cid else ("nincs csatorna" if hu else "no channel")
            lines.append(f"{state} {emoji} **{cat_hu if hu else cat_en}** → {where} · {len(on)}/{len(events)}")
        problems = [f"⚠️ <#{d['id']}>: {await self._explain(interaction, d['problem'])}" for d in diag.values() if d["problem"]]
        if not await self.audit_log_ok(guild):
            problems.append("⚠️ " + ("Nincs **Audit napló megtekintése** jog: nem látszik, ki csinálta."
                                     if hu else "Missing **View Audit Log**: the log cannot show who did it."))
        if cfg["ignored_channels"]:
            lines.append(("🙈 Kivételek: " if hu else "🙈 Ignored: ") + ", ".join(f"<#{c}>" for c in cfg["ignored_channels"]))
        embed = create_embed(title="📋 Naplózás állapota" if hu else "📋 Logging status",
                             description="\n".join(lines + ([""] + problems if problems else [])),
                             color=0xE67E22 if problems else 0x2ECC71)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # =========================================================================
    # MEMBER EVENTS
    # =========================================================================
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if self._is_duplicate(f"member_join:{member.guild.id}:{member.id}"):
            return
        age_days = (datetime.now(timezone.utc) - member.created_at).days
        age_warn = f"\n⚠️ **Fiatal fiók!** ({age_days} napos)" if age_days < 7 else ""
        await self.send_log(
            member.guild, event="member_join", title="📥 Tag Csatlakozott",
            description=f"{member.mention} (`{member}`) csatlakozott.{age_warn}", color=0x2ECC71, author=member,
            thumbnail_url=member.display_avatar.url if member.display_avatar else None,
            fields=[("Felhasználó", f"{member.mention}\n`{member}`", True),
                    ("Fiók létrehozva", f"<t:{int(member.created_at.timestamp())}:R>", True),
                    ("Tag ID", str(member.id), True), ("Tagok száma", str(member.guild.member_count), True)],
            footer_extra=f"ID: {member.id}")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if self._is_duplicate(f"member_remove:{member.guild.id}:{member.id}"):
            return
        guild = member.guild
        entry = None
        if await self.destination(guild, "member_kick") is not None:
            entry = await _fetch_audit_entry(guild, discord.AuditLogAction.kick, target_id=member.id)
        if entry is not None:
            await self.send_log(
                guild, event="member_kick", title="👢 Tag Kickelve", color=0xE67E22, author=member,
                description=f"{member.mention} (`{member}`) ki lett rúgva.",
                thumbnail_url=member.display_avatar.url if member.display_avatar else None,
                fields=[("Felhasználó", f"{member.mention}\n`{member}`", True), ("Moderátor", _who(entry), True),
                        ("Indoklás", _reason(entry) or mark("Nincs indoklás megadva."), False), ("Tag ID", str(member.id), True)],
                footer_extra=f"ID: {member.id}")
            return
        roles = [r.mention for r in member.roles if not r.is_default()]
        await self.send_log(
            guild, event="member_leave", title="📤 Tag Elhagyta a Szervert", color=0x95A5A6, author=member,
            description=f"{member.mention} (`{member}`) elhagyta a szervert.",
            thumbnail_url=member.display_avatar.url if member.display_avatar else None,
            fields=[("Felhasználó", f"{member.mention}\n`{member}`", True),
                    ("Csatlakozott", f"<t:{int(member.joined_at.timestamp())}:R>" if member.joined_at else mark("Ismeretlen"), True),
                    ("Tag ID", str(member.id), True), ("Tagok száma", str(guild.member_count), True),
                    ("Szerepkörök", truncate(", ".join(roles) or mark("Nincs"), 512), False)],
            footer_extra=f"ID: {member.id}")

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User) -> None:
        if self._is_duplicate(f"member_ban:{guild.id}:{user.id}") or await self.destination(guild, "member_ban") is None:
            return
        entry = await _fetch_audit_entry(guild, discord.AuditLogAction.ban, target_id=user.id)
        await self.send_log(
            guild, event="member_ban", title="🔨 Tag Kitiltva", description=f"**{user}** ki lett tiltva.", color=0xE74C3C,
            thumbnail_url=user.display_avatar.url if user.display_avatar else None,
            fields=[("Felhasználó", f"{user.mention}\n`{user}`", True), ("Moderátor", _who(entry), True),
                    ("Indoklás", (_reason(entry) if entry and entry.reason else mark("Nincs indoklás megadva.")), False),
                    ("User ID", str(user.id), True)],
            footer_extra=f"ID: {user.id}")

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User) -> None:
        if self._is_duplicate(f"member_unban:{guild.id}:{user.id}") or await self.destination(guild, "member_unban") is None:
            return
        entry = await _fetch_audit_entry(guild, discord.AuditLogAction.unban, target_id=user.id)
        await self.send_log(
            guild, event="member_unban", title="✅ Ban Feloldva", description=f"**{user}** kitiltása feloldva.",
            color=0x2ECC71, thumbnail_url=user.display_avatar.url if user.display_avatar else None,
            fields=[("Felhasználó", f"`{user}`", True), ("Moderátor", _who(entry), True),
                    ("Indoklás", (_reason(entry) if entry and entry.reason else mark("Nincs indoklás megadva.")), False),
                    ("User ID", str(user.id), True)],
            footer_extra=f"ID: {user.id}")

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        now_dt = datetime.now(timezone.utc)
        guild = after.guild

        if before.timed_out_until != after.timed_out_until and not self._is_duplicate(f"timeout:{guild.id}:{after.id}") \
                and await self.destination(guild, "member_timeout") is not None:
            entry = await _fetch_audit_entry(guild, discord.AuditLogAction.member_update, target_id=after.id)
            reason = _reason(entry) if entry and entry.reason else mark("Nincs indoklás megadva.")
            if after.timed_out_until and after.timed_out_until > now_dt:
                await self.send_log(
                    guild, event="member_timeout", title="⏱️ Timeout Kiszabva", color=0xF39C12, author=after,
                    description=f"{after.mention} (`{after}`) timeout-ot kapott.",
                    fields=[("Felhasználó", f"{after.mention}\n`{after}`", True), ("Moderátor", _who(entry), True),
                            ("Lejár", f"<t:{int(after.timed_out_until.timestamp())}:R>", True),
                            ("Indoklás", reason, False), ("Tag ID", str(after.id), True)],
                    footer_extra=f"ID: {after.id}")
            elif before.timed_out_until and before.timed_out_until > now_dt:
                await self.send_log(
                    guild, event="member_timeout", title="✅ Timeout Eltávolítva", color=0x2ECC71, author=after,
                    description=f"{after.mention} (`{after}`) timeout-ja eltávolítva.",
                    fields=[("Felhasználó", f"{after.mention}\n`{after}`", True), ("Eltávolította", _who(entry), True),
                            ("Tag ID", str(after.id), True)],
                    footer_extra=f"ID: {after.id}")

        if before.nick != after.nick and not self._is_duplicate(f"nick:{guild.id}:{after.id}") \
                and await self.destination(guild, "member_nick") is not None:
            entry = await _fetch_audit_entry(guild, discord.AuditLogAction.member_update, target_id=after.id)
            await self.send_log(
                guild, event="member_nick", title="🏷️ Becenév Megváltoztatva", color=0x3498DB, author=after,
                description=f"{after.mention} beceneve módosult.",
                fields=[("Felhasználó", f"{after.mention}\n`{after}`", True), ("Módosította", _who(entry), True),
                        ("Régi", before.nick or f"*{before.name}* ({mark('nincs')})", True),
                        ("Új", after.nick or f"*{after.name}* ({mark('nincs')})", True), ("Tag ID", str(after.id), True)],
                footer_extra=f"ID: {after.id}")

        if before.roles != after.roles:
            added = [r for r in after.roles if r not in before.roles]
            removed = [r for r in before.roles if r not in after.roles]
            if (added or removed) and not self._is_duplicate(f"role_update:{guild.id}:{after.id}") \
                    and await self.destination(guild, "member_roles") is not None:
                entry = await _fetch_audit_entry(guild, discord.AuditLogAction.member_role_update, target_id=after.id)
                fields: list[tuple[str, str, bool]] = [("Felhasználó", f"{after.mention}\n`{after}`", True),
                                                       ("Módosította", _who(entry), True), ("Tag ID", str(after.id), True)]
                if added:
                    fields.append(("➕ Hozzáadva", ", ".join(r.mention for r in added), False))
                if removed:
                    fields.append(("➖ Eltávolítva", ", ".join(r.mention for r in removed), False))
                await self.send_log(guild, event="member_roles", title="🎭 Szerepkör Módosítás", color=0x9B59B6,
                                    author=after, fields=fields, footer_extra=f"ID: {after.id}",
                                    description=f"{after.mention} (`{after}`) szerepkörei megváltoztak.")

    # =========================================================================
    # MESSAGE EVENTS
    # =========================================================================
    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is None or self._is_duplicate(f"msg_delete:{payload.guild_id}:{payload.message_id}"):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        msg = payload.cached_message
        if await self.ignored(guild, payload.channel_id, bool(msg and msg.author.bot)):
            return
        dest = await self.destination(guild, "message_delete")
        if dest is None:
            return
        channel = guild.get_channel_or_thread(payload.channel_id)
        channel_mention = channel.mention if channel else f"<#{payload.channel_id}>"
        lang = await self.bot.db.get_language(guild.id)
        if msg is None:
            await self.send_log(guild, event="message_delete", title="", color=0xE74C3C, channel=dest, description=f"{LOOK(lang, 'deleted', where=channel_mention)}\n-# {LOOK(lang, 'unknown')}", footer_extra=f"Message ID: {payload.message_id}")
            return
        entry = await _fetch_audit_entry(guild, discord.AuditLogAction.message_delete, target_id=msg.author.id)
        fields: list[tuple[str, str, bool]] = [(LOOK(lang, "content"), truncate(msg.content, FIELD_MAX), False)] if msg.content else []
        if msg.attachments:
            fields.append((LOOK(lang, "files"), truncate("\n".join(f"`{a.filename}` · {a.size / 1024:,.0f} KB" for a in msg.attachments), FIELD_MAX), False))
        if not fields:
            fields = [(LOOK(lang, "content"), LOOK(lang, "nothing"), False)]
        fields.append((LOOK(lang, "sent"), f"<t:{int(msg.created_at.timestamp())}:R>", True))
        if entry and entry.user:
            fields.append((LOOK(lang, "by"), entry.user.mention, True))
        await self.send_log(guild, event="message_delete", title="", color=0xE74C3C, fields=fields, channel=dest, author=msg.author,
                            description=LOOK(lang, "deleted", where=channel_mention), footer_extra=f"User ID: {msg.author.id}")

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        for mid in payload.message_ids:  # so the single-delete handler stays quiet for these
            self._register_key(f"msg_delete:{payload.guild_id}:{mid}", ttl=10.0)
        if await self.ignored(guild, payload.channel_id):
            return
        dest = await self.destination(guild, "message_bulk_delete")
        if dest is None:
            return
        count, lang = len(payload.message_ids), await self.bot.db.get_language(guild.id)
        channel = guild.get_channel_or_thread(payload.channel_id)
        known = sorted(payload.cached_messages, key=lambda m: m.id)
        rows = [f"[{m.created_at:%Y-%m-%d %H:%M}] {m.author} ({m.author.id}): {m.content}" + "".join(f" [{a.filename}]" for a in m.attachments) for m in known]
        file = discord.File(io.BytesIO("\n".join(rows).encode()), f"messages-{payload.channel_id}.txt") if rows else None
        await self.send_log(guild, event="message_bulk_delete", title="", color=0xC0392B, channel=dest, file=file,
                            description=LOOK(lang, "bulk", n=count, where=channel.mention if channel else f"<#{payload.channel_id}>") + (f"\n-# {LOOK(lang, 'saved', n=len(rows))}" if rows else ""),
                            footer_extra=f"Channel ID: {payload.channel_id}")

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if not before.guild or before.content == after.content:
            return
        if await self.ignored(before.guild, before.channel.id, before.author.bot):
            return
        if self._is_duplicate(f"msg_edit:{before.guild.id}:{before.id}", ttl=3.0):
            return
        lang = await self.bot.db.get_language(before.guild.id)
        await self.send_log(
            before.guild, event="message_edit", title="", color=0xF1C40F, author=before.author, jump=after.jump_url,
            description=LOOK(lang, "edited", where=before.channel.mention),  # type: ignore[union-attr]
            fields=[(LOOK(lang, "old"), truncate(before.content or LOOK(lang, "nothing"), FIELD_MAX), False),
                    (LOOK(lang, "new"), truncate(after.content or LOOK(lang, "nothing"), FIELD_MAX), False)],
            footer_extra=f"User ID: {before.author.id}")

    # =========================================================================
    # VOICE
    # =========================================================================
    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState) -> None:
        guild = member.guild
        if before.channel == after.channel:
            changes = []
            if before.mute != after.mute:
                changes.append(("Szerver némítás", f"🔇 {mark('Be')}" if after.mute else f"🔊 {mark('Ki')}", True))
            if before.deaf != after.deaf:
                changes.append(("Szerver süketítés", f"🔇 {mark('Be')}" if after.deaf else f"🔊 {mark('Ki')}", True))
            if not changes or self._is_duplicate(f"voice_mod:{guild.id}:{member.id}", ttl=2.0) \
                    or await self.destination(guild, "voice_moderation") is None:
                return
            entry = await _fetch_audit_entry(guild, discord.AuditLogAction.member_update, target_id=member.id)
            await self.send_log(
                guild, event="voice_moderation", title="🎙️ Hang Moderáció", color=0xE67E22, author=member,
                fields=[("Felhasználó", f"{member.mention}\n`{member}`", True), ("Módosította", _who(entry), True),
                        ("Csatorna", f"`{after.channel.name}`" if after.channel else "-", True)] + changes,
                footer_extra=f"ID: {member.id}")
            return
        direction = "join" if before.channel is None else ("leave" if after.channel is None else "move")
        if self._is_duplicate(f"voice_{direction}:{guild.id}:{member.id}", ttl=2.0):
            return
        base = [("Felhasználó", f"{member.mention}\n`{member}`", True)]
        if direction == "join":
            await self.send_log(guild, event="voice_join", title="🔊 Voice Csatorna Csatlakozás", color=0x2ECC71,
                                author=member, description=f"{member.mention} csatlakozott.",
                                fields=base + [("Csatorna", f"`{after.channel.name}`", True), ("Tag ID", str(member.id), True)],
                                footer_extra=f"ID: {member.id}")
        elif direction == "leave":
            await self.send_log(guild, event="voice_leave", title="🔇 Voice Csatorna Elhagyva", color=0xE74C3C,
                                author=member, description=f"{member.mention} elhagyta.",
                                fields=base + [("Csatorna", f"`{before.channel.name}`", True), ("Tag ID", str(member.id), True)],
                                footer_extra=f"ID: {member.id}")
        else:
            await self.send_log(guild, event="voice_move", title="🔁 Voice Csatorna Váltás", color=0x3498DB,
                                author=member, description=f"{member.mention} csatornát váltott.",
                                fields=base + [("Innen", f"`{before.channel.name}`", True),  # type: ignore[union-attr]
                                               ("Ide", f"`{after.channel.name}`", True),  # type: ignore[union-attr]
                                               ("Tag ID", str(member.id), True)],
                                footer_extra=f"ID: {member.id}")

    # =========================================================================
    # ROLES
    # =========================================================================
    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role) -> None:
        if self._is_duplicate(f"role_create:{role.guild.id}:{role.id}") or await self.destination(role.guild, "role_create") is None:
            return
        entry = await _fetch_audit_entry(role.guild, discord.AuditLogAction.role_create, target_id=role.id)
        await self.send_log(
            role.guild, event="role_create", title="🎭 Szerepkör Létrehozva", color=0x2ECC71,
            fields=[("Szerepkör", f"{role.mention} (`{role.name}`)", True), ("Létrehozta", _who(entry), True),
                    ("Szín", str(role.color), True), ("Hozható", f"✅ {mark('Igen')}" if role.hoist else mark("Nem"), True),
                    ("Mentionálható", f"✅ {mark('Igen')}" if role.mentionable else mark("Nem"), True), ("Role ID", str(role.id), True)],
            footer_extra=f"Role ID: {role.id}")

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        if self._is_duplicate(f"role_delete:{role.guild.id}:{role.id}") or await self.destination(role.guild, "role_delete") is None:
            return
        entry = await _fetch_audit_entry(role.guild, discord.AuditLogAction.role_delete, target_id=role.id)
        await self.send_log(
            role.guild, event="role_delete", title="🗑️ Szerepkör Törölve", color=0xE74C3C,
            fields=[("Szerepkör neve", f"`{role.name}`", True), ("Törölte", _who(entry), True), ("Role ID", str(role.id), True)],
            footer_extra=f"Role ID: {role.id}")

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        changes: list[tuple[str, str, bool]] = []
        if before.name != after.name:
            changes.append(("Név", f"`{before.name}` → `{after.name}`", False))
        if before.color != after.color:
            changes.append(("Szín", f"`{before.color}` → `{after.color}`", True))
        if before.hoist != after.hoist:
            changes.append(("Külön megjelenítés", f"`{before.hoist}` → `{after.hoist}`", True))
        if before.mentionable != after.mentionable:
            changes.append(("Mentionálható", f"`{before.mentionable}` → `{after.mentionable}`", True))
        if before.permissions != after.permissions:
            gained = [p for p, v in after.permissions if v and not getattr(before.permissions, p)]
            lost = [p for p, v in before.permissions if v and not getattr(after.permissions, p)]
            if gained:
                changes.append(("➕ Jogok", truncate(", ".join(f"`{p}`" for p in gained), FIELD_MAX), False))
            if lost:
                changes.append(("➖ Jogok", truncate(", ".join(f"`{p}`" for p in lost), FIELD_MAX), False))
        if not changes or self._is_duplicate(f"role_edit:{after.guild.id}:{after.id}") \
                or await self.destination(after.guild, "role_update") is None:
            return
        entry = await _fetch_audit_entry(after.guild, discord.AuditLogAction.role_update, target_id=after.id)
        await self.send_log(
            after.guild, event="role_update", title="🔧 Szerepkör Módosítva", color=0x9B59B6,
            fields=[("Szerepkör", f"{after.mention} (`{after.name}`)", True), ("Módosította", _who(entry), True),
                    ("Role ID", str(after.id), True)] + changes,
            footer_extra=f"Role ID: {after.id}")

    # =========================================================================
    # CHANNELS & THREADS
    # =========================================================================
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        if self._is_duplicate(f"ch_create:{channel.guild.id}:{channel.id}") \
                or await self.destination(channel.guild, "channel_create") is None:
            return
        entry = await _fetch_audit_entry(channel.guild, discord.AuditLogAction.channel_create, target_id=channel.id)
        await self.send_log(
            channel.guild, event="channel_create", title="📁 Csatorna Létrehozva", color=0x2ECC71,
            fields=[("Csatorna", f"{channel.mention} (`{channel.name}`)", True),
                    ("Típus", str(channel.type).replace("_", " ").title(), True), ("Létrehozta", _who(entry), True),
                    ("Csatorna ID", str(channel.id), True),
                    ("Kategória", f"`{channel.category.name}`" if channel.category else mark("Nincs"), True)],
            footer_extra=f"Csatorna ID: {channel.id}")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        cfg = await self.config(channel.guild.id)
        if channel.id in {cfg["main"], *cfg["channels"].values()}:
            self.invalidate(channel.guild.id)
            logger.warning("Egy log csatornát töröltek (guild=%d, channel=%d)", channel.guild.id, channel.id)
        if self._is_duplicate(f"ch_delete:{channel.guild.id}:{channel.id}") \
                or await self.destination(channel.guild, "channel_delete") is None:
            return
        entry = await _fetch_audit_entry(channel.guild, discord.AuditLogAction.channel_delete, target_id=channel.id)
        await self.send_log(
            channel.guild, event="channel_delete", title="🗑️ Csatorna Törölve", color=0xE74C3C,
            fields=[("Csatorna neve", f"`{channel.name}`", True),
                    ("Típus", str(channel.type).replace("_", " ").title(), True), ("Törölte", _who(entry), True),
                    ("Csatorna ID", str(channel.id), True)],
            footer_extra=f"Csatorna ID: {channel.id}")

    @staticmethod
    def _overwrite_changes(before: discord.abc.GuildChannel, after: discord.abc.GuildChannel) -> list[str]:
        lines = []
        b, a = before.overwrites, after.overwrites
        for target in {*b, *a}:
            name = getattr(target, "mention", str(target))
            if target not in b:
                lines.append(f"➕ {name}")
            elif target not in a:
                lines.append(f"➖ {name}")
            else:
                diff = []
                for (perm, old), (_p, new) in zip(b[target], a[target]):
                    if old != new:
                        sym = {True: "✅", False: "❌", None: "➖"}
                        diff.append(f"`{perm}` {sym[old]}→{sym[new]}")
                if diff:
                    lines.append(f"🔧 {name}: " + ", ".join(diff[:8]) + (" …" if len(diff) > 8 else ""))
        return lines

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel) -> None:
        changes: list[tuple[str, str, bool]] = []
        if before.name != after.name:
            changes.append(("Név", f"`{before.name}` → `{after.name}`", False))
        if isinstance(before, discord.TextChannel) and isinstance(after, discord.TextChannel):
            if before.topic != after.topic:
                changes.append(("Téma", f"**{mark('Előtte')}:** {truncate(before.topic or mark('Nincs'), 400)}\n"
                                        f"**{mark('Utána')}:** {truncate(after.topic or mark('Nincs'), 400)}", False))
            if before.slowmode_delay != after.slowmode_delay:
                changes.append(("Slowmode", f"`{before.slowmode_delay}s` → `{after.slowmode_delay}s`", True))
            if before.nsfw != after.nsfw:
                changes.append(("NSFW", f"`{before.nsfw}` → `{after.nsfw}`", True))
        if isinstance(before, discord.VoiceChannel) and isinstance(after, discord.VoiceChannel):
            if before.bitrate != after.bitrate:
                changes.append(("Bitrate", f"`{before.bitrate // 1000}kbps` → `{after.bitrate // 1000}kbps`", True))
            if before.user_limit != after.user_limit:
                changes.append(("Felhasználói limit", f"`{before.user_limit or mark('Korlátlan')}` → `{after.user_limit or mark('Korlátlan')}`", True))
        if getattr(before, "category_id", None) != getattr(after, "category_id", None):
            changes.append(("Kategória", f"`{getattr(before.category, 'name', mark('Nincs'))}` → `{getattr(after.category, 'name', mark('Nincs'))}`", True))
        perms = self._overwrite_changes(before, after)
        if perms:
            changes.append(("Jogosultságok", truncate("\n".join(perms), FIELD_MAX), False))
        if not changes or self._is_duplicate(f"ch_update:{after.guild.id}:{after.id}") \
                or await self.destination(after.guild, "channel_update") is None:
            return
        entry = await _fetch_audit_entry(after.guild, discord.AuditLogAction.channel_update, target_id=after.id)
        if entry is None and perms:
            entry = await _fetch_audit_entry(after.guild, discord.AuditLogAction.overwrite_update, target_id=after.id,
                                             max_age=15)
        await self.send_log(
            after.guild, event="channel_update", title="🔧 Csatorna Módosítva", color=0x3498DB,
            fields=[("Csatorna", f"{after.mention} (`{after.name}`)", True), ("Módosította", _who(entry), True),
                    ("Csatorna ID", str(after.id), True)] + changes,
            footer_extra=f"Csatorna ID: {after.id}")

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        if self._is_duplicate(f"thread_create:{thread.guild.id}:{thread.id}") or await self.ignored(thread.guild, thread.parent_id):
            return
        owner = thread.owner or (thread.guild.get_member(thread.owner_id) if thread.owner_id else None)
        await self.send_log(
            thread.guild, event="thread_create", title="🧵 Szál Létrehozva", color=0x2ECC71,
            fields=[("Szál", f"{thread.mention} (`{thread.name}`)", True),
                    ("Szülő csatorna", f"<#{thread.parent_id}>", True),
                    ("Létrehozta", f"{owner.mention}\n`{owner}`" if owner else mark("Ismeretlen"), True)],
            footer_extra=f"Szál ID: {thread.id}")

    @commands.Cog.listener()
    async def on_thread_delete(self, thread: discord.Thread) -> None:
        if self._is_duplicate(f"thread_delete:{thread.guild.id}:{thread.id}") or await self.ignored(thread.guild, thread.parent_id):
            return
        await self.send_log(
            thread.guild, event="thread_delete", title="🧵 Szál Törölve", color=0xE74C3C,
            fields=[("Szál neve", f"`{thread.name}`", True), ("Szülő csatorna", f"<#{thread.parent_id}>", True)],
            footer_extra=f"Szál ID: {thread.id}")

    # =========================================================================
    # SERVER
    # =========================================================================
    @commands.Cog.listener()
    async def on_guild_update(self, before: discord.Guild, after: discord.Guild) -> None:
        changes: list[tuple[str, str, bool]] = []
        if before.name != after.name:
            changes.append(("Szerver neve", f"`{before.name}` → `{after.name}`", False))
        if before.icon != after.icon:
            changes.append(("Szerver ikon", mark("Megváltozott"), True))
        if before.banner != after.banner:
            changes.append(("Banner", mark("Megváltozott"), True))
        if before.description != after.description:
            changes.append(("Leírás", f"**{mark('Előtte')}:** {truncate(before.description or mark('Nincs'), 300)}\n"
                                      f"**{mark('Utána')}:** {truncate(after.description or mark('Nincs'), 300)}", False))
        if before.verification_level != after.verification_level:
            changes.append(("Ellenőrzési szint", f"`{before.verification_level}` → `{after.verification_level}`", True))
        if before.explicit_content_filter != after.explicit_content_filter:
            changes.append(("Tartalom szűrő", f"`{before.explicit_content_filter}` → `{after.explicit_content_filter}`", True))
        if getattr(before, "vanity_url_code", None) != getattr(after, "vanity_url_code", None):
            changes.append(("Egyedi meghívó", f"`{before.vanity_url_code}` → `{after.vanity_url_code}`", True))
        if not changes or self._is_duplicate(f"guild_update:{after.id}") or await self.destination(after, "guild_update") is None:
            return
        entry = await _fetch_audit_entry(after, discord.AuditLogAction.guild_update)
        await self.send_log(
            after, event="guild_update", title="⚙️ Szerver Beállítás Módosítva", color=0xF1C40F,
            thumbnail_url=after.icon.url if after.icon else None,
            fields=[("Módosította", _who(entry), True), ("Szerver ID", str(after.id), True)] + changes,
            footer_extra=f"Szerver ID: {after.id}")

    async def _expressions(self, guild: discord.Guild, kind: str, before: Any, after: Any) -> None:
        b, a = {x.id: x for x in before}, {x.id: x for x in after}
        added = [a[i] for i in a.keys() - b.keys()]
        removed = [b[i] for i in b.keys() - a.keys()]
        renamed = [(b[i], a[i]) for i in a.keys() & b.keys() if a[i].name != b[i].name]
        if not (added or removed or renamed) or self._is_duplicate(f"expr:{kind}:{guild.id}:{len(a)}:{len(b)}", ttl=2.0):
            return
        fields: list[tuple[str, str, bool]] = []
        show = (lambda x: f"{x} `:{x.name}:`") if kind == "emoji" else (lambda x: f"`{x.name}`")
        if added:
            fields.append(("➕ Hozzáadva", truncate(" ".join(show(x) for x in added), FIELD_MAX), False))
        if removed:
            fields.append(("➖ Törölve", truncate(", ".join(f"`{x.name}`" for x in removed), FIELD_MAX), False))
        if renamed:
            fields.append(("✏️ Átnevezve", truncate("\n".join(f"`{o.name}` → `{n.name}`" for o, n in renamed), FIELD_MAX), False))
        await self.send_log(guild, event="expressions_update", color=0xF1C40F, fields=fields,
                            title="😀 Emojik Módosítva" if kind == "emoji" else "🏷️ Matricák Módosítva")

    @commands.Cog.listener()
    async def on_guild_emojis_update(self, guild: discord.Guild, before: Any, after: Any) -> None:
        await self._expressions(guild, "emoji", before, after)

    @commands.Cog.listener()
    async def on_guild_stickers_update(self, guild: discord.Guild, before: Any, after: Any) -> None:
        await self._expressions(guild, "sticker", before, after)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        guild = invite.guild
        if not isinstance(guild, discord.Guild) or self._is_duplicate(f"invite_create:{guild.id}:{invite.code}"):
            return
        inviter = invite.inviter
        await self.send_log(
            guild, event="invite_create", title="🔗 Meghívó Létrehozva", color=0x2ECC71,
            fields=[("Kód", f"`{invite.code}`", True),
                    ("Létrehozta", f"{inviter.mention}\n`{inviter}`" if inviter else mark("Ismeretlen"), True),
                    ("Csatorna", invite.channel.mention if hasattr(invite.channel, "mention") else "-", True),
                    ("Lejár", f"<t:{int(invite.expires_at.timestamp())}:R>" if invite.expires_at else mark("Soha"), True),
                    ("Max. használat", str(invite.max_uses or "∞"), True)],
            footer_extra=f"Kód: {invite.code}")

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        guild = invite.guild
        if not isinstance(guild, discord.Guild) or self._is_duplicate(f"invite_delete:{guild.id}:{invite.code}"):
            return
        await self.send_log(
            guild, event="invite_delete", title="🔗 Meghívó Törölve", color=0xE74C3C,
            fields=[("Kód", f"`{invite.code}`", True),
                    ("Csatorna", invite.channel.mention if hasattr(invite.channel, "mention") else "-", True)],
            footer_extra=f"Kód: {invite.code}")


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ServerLogsCog(bot))
