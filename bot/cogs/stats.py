"""
Vantiq - Perzisztens Statisztika Rendszer
=========================================
Szerver, felhasználói és zenei aktivitási statisztikák gyűjtése SQLite adatbázisban.
Újraindításbiztos, hatékony bufferelt üzenetnaplózással és intelligens voice trackinggel.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import format_number, format_time_hu
from bot.views.confirmation_views import ConfirmationView
from config import Config

logger = logging.getLogger("bot.stats")


def format_activity_time(dt_val: Any, is_date_only: bool = False) -> str:
    """Magyar nyelvű relatív vagy abszolút időformázó aktivitási időpontokhoz."""
    if not dt_val:
        return "-"

    now = datetime.now(timezone.utc)
    if isinstance(dt_val, (int, float)):
        dt = datetime.fromtimestamp(dt_val, tz=timezone.utc)
    elif isinstance(dt_val, str):
        try:
            if "T" in dt_val:
                dt = datetime.fromisoformat(dt_val)
            else:
                dt = datetime.strptime(dt_val, "%Y-%m-%d %H:%M:%S")
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except Exception:
            return dt_val
    elif isinstance(dt_val, datetime):
        dt = dt_val if dt_val.tzinfo else dt_val.replace(tzinfo=timezone.utc)
    else:
        return str(dt_val)

    if is_date_only:
        return f"{dt.year}.{dt.month:02d}.{dt.day:02d}."

    dt_local = dt.astimezone(timezone.utc)
    if dt_local.date() == now.date():
        return f"ma {dt_local.hour:02d}:{dt_local.minute:02d}"
    elif dt_local.date() == (now - timedelta(days=1)).date():
        return f"tegnap {dt_local.hour:02d}:{dt_local.minute:02d}"
    else:
        return f"{dt_local.year}.{dt_local.month:02d}.{dt_local.day:02d}. {dt_local.hour:02d}:{dt_local.minute:02d}"


class StatisticsCog(commands.Cog, name="Statisztika"):
    """Szerver, felhasználói és zenei aktivitások mérése és vizualizációja."""

    # Slash command group definíciók
    stats_group = app_commands.Group(
        name="stats",
        description="Szerver és felhasználói aktivitási statisztikák megtekintése.",
    )
    reset_group = app_commands.Group(
        name="reset",
        description="Statisztikák törlése (Csak Adminisztrátoroknak).",
        parent=stats_group,
    )
    counter_group = app_commands.Group(
        name="counter",
        description="Statisztika csatornák: élő számlálók a csatornanevekben (pl. 👥 Tagok: 151).",
        parent=stats_group,
    )

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

        # In-memory buffer a magas terhelésű üzenetnaplózáshoz
        self._message_buffer: list[dict[str, Any]] = []
        self._buffer_lock = asyncio.Lock()

        # Aktív voice sessionök memóriában: (guild_id, user_id) -> (join_datetime_utc, channel_id)
        self.active_voice_sessions: dict[tuple[int, int], tuple[datetime, int]] = {}

        # Log csatorna cache: guild_id -> (channel_id, expiry_monotonic)
        self._log_channel_cache: dict[int, tuple[int | None, float]] = {}

        # Háttér periodikus üzenet-kiíró feladat
        self._flush_task: asyncio.Task[None] | None = None

    async def cog_load(self) -> None:
        """Cog betöltésekor elindul a periodikus kiíró task és inicializálódik a voice tracking."""
        self._flush_task = asyncio.create_task(self._flush_loop())
        if self.bot.is_ready():
            await self._init_active_voice()

    def cog_unload(self) -> None:
        """Cog eltávolításakor kiürítjük a puffereket és leállítjuk a háttérfeladatokat."""
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()

        # Futó voice sessionök mentése a memóriából
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(self._finalize_all_sessions())

    async def _finalize_all_sessions(self) -> None:
        """Leálláskor az összes aktív voice session és üzenetpuffer lementése."""
        now = datetime.now(timezone.utc)
        for (guild_id, user_id), (join_dt, channel_id) in list(self.active_voice_sessions.items()):
            dur = (now - join_dt).total_seconds()
            if dur >= 1:
                try:
                    await self.bot.db.record_voice_session(guild_id, user_id, channel_id, join_dt, now)
                except Exception as e:
                    logger.warning("Hiba a voice session lementésekor shutdown közben: %s", e)
        self.active_voice_sessions.clear()

        await self._flush_messages()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Amikor a bot kész, szinkronizáljuk a meglévő voice állapotokat és takarítunk."""
        await self._init_active_voice()

    async def _init_active_voice(self) -> None:
        """Meglévő hangcsatorna-tagok feltérképezése és elárvult sessionök tisztítása."""
        try:
            await self.bot.db.cleanup_stale_voice_sessions()
        except Exception as e:
            logger.warning("Hiba az elárvult voice sessionök takarításakor: %s", e)

        now = datetime.now(timezone.utc)
        count = 0
        for guild in self.bot.guilds:
            afk_id = guild.afk_channel.id if guild.afk_channel else None
            for vc in guild.voice_channels:
                if afk_id and vc.id == afk_id:
                    continue
                for member in vc.members:
                    if not member.bot:
                        self.active_voice_sessions[(guild.id, member.id)] = (now, vc.id)
                        count += 1
        if count > 0:
            logger.info("Voice tracking inicializálva %d aktív taggal.", count)

    async def _get_log_channel_id(self, guild_id: int) -> int | None:
        """Lekéri a szerver konfigurált log csatornáját cache-elve (60s TTL)."""
        now = time.monotonic()
        if guild_id in self._log_channel_cache:
            cid, exp = self._log_channel_cache[guild_id]
            if now < exp:
                return cid

        try:
            settings = await self.bot.db.get_guild_settings(guild_id)
            cid = settings.get("log_channel_id")
        except Exception:
            cid = None

        self._log_channel_cache[guild_id] = (cid, now + 60.0)
        return cid

    async def _flush_loop(self) -> None:
        """5 másodpercenként kiírja a memóriában lévő üzenetszámlálókat a DB-be."""
        try:
            while True:
                await asyncio.sleep(5)
                await self._flush_messages()
        except asyncio.CancelledError:
            await self._flush_messages()

    async def _flush_messages(self) -> None:
        """Üzenetpuffer kiürítése és mentése UPSERT batch segítségével."""
        async with self._buffer_lock:
            if not self._message_buffer:
                return
            batch = self._message_buffer
            self._message_buffer = []

        try:
            await self.bot.db.record_message_batch(batch)
        except Exception as e:
            logger.error("Hiba az üzenet statisztika mentésekor: %s", e, exc_info=True)

    # =========================================================================
    # EVENT LISTENERS
    # =========================================================================

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Üzenetek mérése: kihagyja a botokat, DM-eket és a saját log csatornát."""
        if message.author.bot:
            return
        if not message.guild or not isinstance(message.author, discord.Member):
            return

        # Bot log csatorna kihagyása
        log_ch_id = await self._get_log_channel_id(message.guild.id)
        if log_ch_id and message.channel.id == log_ch_id:
            return

        async with self._buffer_lock:
            self._message_buffer.append(
                {
                    "guild_id": message.guild.id,
                    "user_id": message.author.id,
                    "channel_id": message.channel.id,
                    "created_at": message.created_at,
                }
            )
            should_flush = len(self._message_buffer) >= 100

        if should_flush:
            await self._flush_messages()

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Voice aktivitás mérése: némítás/süketítés NEM indít új sessiont."""
        if member.bot:
            return

        guild = member.guild
        # Ha a csatorna nem változott (pl. self mute, self deaf, képernyőmegosztás), nem csinálunk semmit
        if before.channel == after.channel:
            return

        now = datetime.now(timezone.utc)
        key = (guild.id, member.id)
        afk_id = guild.afk_channel.id if guild.afk_channel else None

        # 1. Kilépés az előző csatornából
        if before.channel is not None:
            is_before_afk = (afk_id is not None and before.channel.id == afk_id)
            if not is_before_afk:
                session = self.active_voice_sessions.pop(key, None)
                if session:
                    join_dt, ch_id = session
                    duration = (now - join_dt).total_seconds()
                    if duration >= 1:
                        try:
                            await self.bot.db.record_voice_session(
                                guild.id,
                                member.id,
                                ch_id,
                                join_dt,
                                now,
                            )
                        except Exception as e:
                            logger.error("Hiba a voice session mentésekor: %s", e, exc_info=True)

        # 2. Belépés az új csatornába
        if after.channel is not None:
            is_after_afk = (afk_id is not None and after.channel.id == afk_id)
            if not is_after_afk:
                self.active_voice_sessions[key] = (now, after.channel.id)

    # =========================================================================
    # SLASH COMMANDS
    # =========================================================================

    @stats_group.command(name="user", description="Egy adott felhasználó (vagy saját) statisztikáinak megtekintése.")
    @app_commands.describe(
        target="A megtekinteni kívánt felhasználó (alapértelmezett: te)",
        period="Időszak szűrése",
    )
    @app_commands.choices(
        period=[
            app_commands.Choice(name="Összes időszak", value="all"),
            app_commands.Choice(name="Ma", value="today"),
            app_commands.Choice(name="Elmúlt 7 nap", value="7d"),
            app_commands.Choice(name="Elmúlt 30 nap", value="30d"),
        ]
    )
    async def user_stats(
        self,
        interaction: discord.Interaction,
        target: discord.Member | None = None,
        period: str = "all",
    ) -> None:
        """Felhasználói aktivitási statisztikák megjelenítése."""
        await interaction.response.defer()
        user = target or interaction.user
        if not interaction.guild:
            await interaction.followup.send("❌ Ez a parancs csak szerveren használható.")
            return

        if user.bot:
            await interaction.followup.send("🤖 A botok aktivitását nem mérjük a statisztikákban.", ephemeral=True)
            return

        # Üzenetpuffer flush a pontos adatokhoz
        await self._flush_messages()

        stats = await self.bot.db.get_user_stats(interaction.guild.id, user.id, period=period)

        # Aktív voice session hozzáadása valós időben
        voice_sec = stats.get("voice_seconds", 0)
        session = self.active_voice_sessions.get((interaction.guild.id, user.id))
        if session:
            live_sec = int((datetime.now(timezone.utc) - session[0]).total_seconds())
            voice_sec += live_sec

        period_labels = {
            "all": "Összesített",
            "today": "Mai nap",
            "7d": "Elmúlt 7 nap",
            "30d": "Elmúlt 30 nap",
        }
        period_text = period_labels.get(period, "Összesített")

        embed = discord.Embed(
            title=f"📊 {user.display_name} statisztikái",
            description=f"Időszak: **{period_text}**",
            color=Config.COLOR_PRIMARY,
            timestamp=datetime.now(timezone.utc),
        )

        embed.add_field(name="💬 Üzenetek", value=f"`{format_number(stats.get('message_count', 0))}`", inline=True)
        embed.add_field(name="🔊 Voice idő", value=f"`{format_time_hu(voice_sec)}`", inline=True)
        embed.add_field(name="🎵 Kért zenék", value=f"`{format_number(stats.get('tracks_requested', 0))}`", inline=True)

        embed.add_field(name="⏭ Skip használatok", value=f"`{format_number(stats.get('skips_used', 0))}`", inline=True)
        embed.add_field(name="🎧 Meghallgatott zene", value=f"`{format_time_hu(stats.get('music_listened_seconds', 0))}`", inline=True)
        embed.add_field(name="\u200b", value="\u200b", inline=True)

        first_seen_str = format_activity_time(stats.get("first_seen"), is_date_only=True)
        last_seen_str = format_activity_time(stats.get("last_seen"), is_date_only=False)

        embed.add_field(name="📅 Első aktivitás", value=first_seen_str, inline=True)
        embed.add_field(name="🕒 Legutóbbi aktivitás", value=last_seen_str, inline=True)
        embed.add_field(name="\u200b", value="\u200b", inline=True)

        if user.display_avatar:
            embed.set_thumbnail(url=user.display_avatar.url)
        embed.set_footer(text="Vantiq • Statisztika")

        await interaction.followup.send(embed=embed)

    @stats_group.command(name="server", description="A szerver összegzett aktivitási statisztikáinak megtekintése.")
    @app_commands.describe(period="Időszak szűrése")
    @app_commands.choices(
        period=[
            app_commands.Choice(name="Összes időszak", value="all"),
            app_commands.Choice(name="Ma", value="today"),
            app_commands.Choice(name="Elmúlt 7 nap", value="7d"),
            app_commands.Choice(name="Elmúlt 30 nap", value="30d"),
        ]
    )
    async def server_stats(self, interaction: discord.Interaction, period: str = "all") -> None:
        """Szerverszintű aktivitási statisztikák megjelenítése."""
        await interaction.response.defer()
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Ez a parancs csak szerveren használható.")
            return

        # Üzenetpuffer flush
        await self._flush_messages()

        stats = await self.bot.db.get_server_stats(guild.id, period=period)

        # Szervertagok és állapotok
        total_members = guild.member_count or len(guild.members)
        bot_count = sum(1 for m in guild.members if m.bot)
        online_count = sum(1 for m in guild.members if not m.bot and m.status != discord.Status.offline)

        # Aktív voice időpontok számlálása
        live_voice_sec = 0
        now = datetime.now(timezone.utc)
        for (g_id, _), (join_dt, _) in self.active_voice_sessions.items():
            if g_id == guild.id:
                live_voice_sec += int((now - join_dt).total_seconds())

        total_voice_sec = stats.get("total_voice_seconds", 0) + live_voice_sec
        today_voice_sec = stats.get("today_voice_seconds", 0) + live_voice_sec

        period_labels = {
            "all": "Összesített",
            "today": "Mai nap",
            "7d": "Elmúlt 7 nap",
            "30d": "Elmúlt 30 nap",
        }
        period_text = period_labels.get(period, "Összesített")

        embed = discord.Embed(
            title=f"📊 {guild.name}",
            description=f"Időszak: **{period_text}**",
            color=Config.COLOR_PRIMARY,
            timestamp=now,
        )

        embed.add_field(
            name="👥 Tagok",
            value=f"👥 Összes: `{format_number(total_members)}`\n🤖 Botok: `{format_number(bot_count)}`\n🟢 Online: `{format_number(online_count)}`",
            inline=True,
        )
        embed.add_field(
            name="💬 Üzenetek",
            value=f"💬 Összes: `{format_number(stats.get('total_messages', 0))}`\n💬 Ma: `{format_number(stats.get('today_messages', 0))}`",
            inline=True,
        )
        embed.add_field(
            name="🔊 Voice aktivitás",
            value=f"🔊 Összesen: `{format_time_hu(total_voice_sec)}`\n🔊 Ma: `{format_time_hu(today_voice_sec)}`",
            inline=True,
        )

        embed.add_field(
            name="🎵 Zene aktivitás",
            value=f"🎵 Lejátszott zenék: `{format_number(stats.get('total_tracks_played', 0))}`\n🎧 Zenehallgatás: `{format_time_hu(stats.get('total_music_seconds', 0))}`",
            inline=True,
        )

        top_user_text = f"<@{stats['top_user_id']}>" if stats.get("top_user_id") else "-"
        top_txt_text = f"<#{stats['top_text_channel_id']}>" if stats.get("top_text_channel_id") else "-"
        top_vc_text = f"<#{stats['top_voice_channel_id']}>" if stats.get("top_voice_channel_id") else "-"

        embed.add_field(
            name="📈 Legaktívabbak",
            value=f"👤 Tag: {top_user_text}\n💬 Szoba: {top_txt_text}\n🔊 Voice: {top_vc_text}",
            inline=True,
        )

        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.set_footer(text="Vantiq • Statisztika")

        await interaction.followup.send(embed=embed)

    @stats_group.command(name="music", description="A szerver zenehallgatási statisztikáinak megtekintése.")
    async def music_stats(self, interaction: discord.Interaction) -> None:
        """Zenei statisztikák (lejátszások, hallgatási idő, népszerű dalok, források)."""
        await interaction.response.defer()
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Ez a parancs csak szerveren használható.")
            return

        data = await self.bot.db.get_music_stats(guild.id)
        now = datetime.now(timezone.utc)

        embed = discord.Embed(
            title="🎵 Music statisztika",
            color=Config.COLOR_PRIMARY,
            timestamp=now,
        )

        total_plays = data.get("total_plays", 0)
        total_time = data.get("total_listening_seconds", 0)

        embed.add_field(name="Összes lejátszás", value=f"`{format_number(total_plays)}`", inline=True)
        embed.add_field(name="Teljes hallgatási idő", value=f"`{format_time_hu(total_time)}`", inline=True)

        top_req = data.get("top_requester_id")
        top_req_count = data.get("top_requester_count", 0)
        top_req_str = f"<@{top_req}> - {format_number(top_req_count)} track" if top_req else "-"
        embed.add_field(name="👤 Legtöbb zenét kérte", value=top_req_str, inline=False)

        top_tracks = data.get("top_tracks", [])
        if top_tracks:
            lines = []
            medals = ["🥇", "🥈", "🥉", "4.", "5."]
            for i, track in enumerate(top_tracks[:5]):
                artist = f"{track['artist']} - " if track.get("artist") else ""
                lines.append(f"{medals[i]} **{artist}{track['title']}** - `{format_number(track['play_count'])}x`")
            embed.add_field(name="🥇 Legtöbbet játszott dalok", value="\n".join(lines), inline=False)
        else:
            embed.add_field(name="🥇 Legtöbbet játszott dalok", value="Még nem történt zenelejátszás.", inline=False)

        sources = data.get("sources", {})
        total_sources = sum(sources.values())
        if total_sources > 0:
            yt = sources.get("youtube", 0)
            sp = sources.get("spotify", 0)
            yt_pct = round((yt / total_sources) * 100)
            sp_pct = round((sp / total_sources) * 100)
            source_str = f"🔴 **YouTube:** `{yt_pct}%`\n🟢 **Spotify mirror:** `{sp_pct}%`"
        else:
            source_str = "Még nincsenek forrásadatok."
        embed.add_field(name="🔎 Források", value=source_str, inline=False)

        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.set_footer(text="Vantiq • Statisztika")

        await interaction.followup.send(embed=embed)

    # Was the top-level /bumpstats; moved here to stay within Discord's 100 global command limit.
    @stats_group.command(name="bump", description="DISBOARD bump statisztikák és rekordok megtekintése.")
    @app_commands.guild_only()
    async def stats_bump(self, interaction: discord.Interaction) -> None:
        from bot.cogs.bumps import bump_stats_embed  # local import: bumps is its own extension

        if not interaction.guild:
            await interaction.response.send_message("Ez a parancs csak szerveren használható!", ephemeral=True)
            return
        await interaction.response.send_message(embed=await bump_stats_embed(self.bot.db, interaction.guild.id))

    # ------------------------------------------------------------------ /stats counter (live counter channels)
    def _counters(self):
        return self.bot.get_cog("Statisztika csatornák")

    @staticmethod
    def _manager(interaction: discord.Interaction) -> bool:
        perms = getattr(interaction.user, "guild_permissions", None)
        return bool(perms and (perms.manage_guild or perms.administrator))

    async def _counter_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        if not interaction.guild:
            return []
        out = []
        for r in await self.bot.db.list_stat_channels(interaction.guild.id):
            ch = interaction.guild.get_channel(int(r["channel_id"]))
            label = f"#{r['id']} · {ch.name if ch else r['template']}"
            if current.lower() in label.lower():
                out.append(app_commands.Choice(name=label[:100], value=int(r["id"])))
        return out[:25]

    @counter_group.command(name="add", description="Új statisztika csatorna, pl. „👥 Tagok: {members}”.")
    @app_commands.describe(text="A csatorna neve változókkal: {members} {humans} {bots} {online} {in_voice} {boosts} {created}…",
                           channel="Meglévő hangcsatorna átvétele (üresen: újat hozok létre)",
                           category="Melyik kategóriába kerüljön az új csatorna (üresen: 📊 Statisztikák)")
    @app_commands.guild_only()
    async def counter_add(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 100],
                          channel: discord.VoiceChannel | None = None,
                          category: discord.CategoryChannel | None = None) -> None:
        from bot.cogs.server_counters import CounterError
        hu = await self.bot.db.get_language(interaction.guild_id) == "hu"
        cog = self._counters()
        if not self._manager(interaction) or cog is None:
            await interaction.response.send_message("❌ " + ("Szerver kezelése jog szükséges." if hu else
                                                            "You need the Manage Server permission."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            row = await cog.create(interaction.guild, text, channel_id=channel.id if channel else None,
                                   category_id=category.id if category else None)
        except CounterError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        await interaction.followup.send(
            (f"✅ Kész: <#{row['channel_id']}> · `{row['template']}`\nA szám ~5 percenként frissül (a Discord így engedi)."
             if hu else f"✅ Done: <#{row['channel_id']}> · `{row['template']}`\nIt updates about every 5 minutes "
             "(Discord's limit)."), ephemeral=True)

    @counter_group.command(name="remove", description="Statisztika csatorna leállítása (a csatorna törlése opcionális).")
    @app_commands.describe(counter="Melyik", delete_channel="A hangcsatornát is törölje")
    @app_commands.autocomplete(counter=_counter_autocomplete)
    @app_commands.guild_only()
    async def counter_remove(self, interaction: discord.Interaction, counter: int, delete_channel: bool = False) -> None:
        hu = await self.bot.db.get_language(interaction.guild_id) == "hu"
        cog = self._counters()
        if not self._manager(interaction) or cog is None:
            await interaction.response.send_message("❌ " + ("Szerver kezelése jog szükséges." if hu else
                                                            "You need the Manage Server permission."), ephemeral=True)
            return
        ok = await cog.remove(interaction.guild, counter, delete_channel=delete_channel)
        await interaction.response.send_message(("✅ Leállítva." if hu else "✅ Stopped.") if ok else
                                                ("❌ Nincs ilyen." if hu else "❌ Not found."), ephemeral=True)

    @counter_group.command(name="list", description="A szerver statisztika csatornái és a használható változók.")
    @app_commands.guild_only()
    async def counter_list(self, interaction: discord.Interaction) -> None:
        from bot.cogs.server_counters import VARIABLES
        hu = await self.bot.db.get_language(interaction.guild_id) == "hu"
        cog = self._counters()
        rows = await self.bot.db.list_stat_channels(interaction.guild.id)
        values = await cog.values(interaction.guild) if cog else {}
        lines = [f"**#{r['id']}** <#{r['channel_id']}> · `{r['template']}`" + (f"\n  ⚠️ {r['last_error']}" if r.get("last_error") else "")
                 for r in rows] or ["-"]
        var_lines = [f"`{{{k}}}` {lh if hu else le}: **{values.get(k, '?')}**" for k, lh, le in VARIABLES]
        var_lines.append("`{role:ID}` " + ("ennyi tagnak van meg a rang" if hu else "members with that role"))
        embed = discord.Embed(title="📊 " + ("Statisztika csatornák" if hu else "Statistics channels"),
                              color=Config.COLOR_PRIMARY, description="\n".join(lines)[:2000])
        embed.add_field(name="Változók" if hu else "Variables", value="\n".join(var_lines)[:1024], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @stats_group.command(name="leaderboard", description="Szerver aktivitási ranglista megtekintése.")
    @app_commands.describe(category="Ranglista kategóriája")
    @app_commands.choices(
        category=[
            app_commands.Choice(name="💬 Üzenetek", value="messages"),
            app_commands.Choice(name="🔊 Voice idő", value="voice"),
            app_commands.Choice(name="🎵 Kért zenék", value="music"),
        ]
    )
    async def leaderboard(self, interaction: discord.Interaction, category: str = "messages") -> None:
        """Top 10 szervertag ranglistája a megadott kategóriában."""
        await interaction.response.defer()
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Ez a parancs csak szerveren használható.")
            return

        # Üzenetpuffer kiírása
        await self._flush_messages()

        titles = {
            "messages": "💬 Üzenet ranglista",
            "voice": "🔊 Voice ranglista",
            "music": "🎵 Zene ranglista",
        }
        title = titles.get(category, "🏆 Ranglista")

        # Lekérdezünk akár 25 elemet, hogy botok kiszűrése után is meglegyen a top 10
        raw_lb = await self.bot.db.get_leaderboard(guild.id, category=category, limit=25)

        filtered: list[dict[str, Any]] = []
        for row in raw_lb:
            uid = row["user_id"]
            member = guild.get_member(uid)
            if member and member.bot:
                continue
            filtered.append(row)
            if len(filtered) >= 10:
                break

        embed = discord.Embed(
            title=f"🏆 {title}",
            color=Config.COLOR_PRIMARY,
            timestamp=datetime.now(timezone.utc),
        )

        if not filtered:
            embed.description = "Még nincsenek mérhető adatok ebben a kategóriában."
        else:
            lines = []
            medals = ["🥇", "🥈", "🥉"]
            for i, row in enumerate(filtered):
                rank_prefix = medals[i] if i < 3 else f"`#{i+1}`"
                score = row["score"]
                if category == "messages":
                    formatted_score = f"{format_number(score)} üzenet"
                elif category == "voice":
                    formatted_score = format_time_hu(score)
                else:
                    formatted_score = f"{format_number(score)} dal"
                lines.append(f"{rank_prefix} <@{row['user_id']}> - **{formatted_score}**")
            embed.description = "\n".join(lines)

        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.set_footer(text="Vantiq • Statisztika")

        await interaction.followup.send(embed=embed)

    # =========================================================================
    # ADMIN RESET COMMANDS
    # =========================================================================

    @reset_group.command(name="user", description="Egy adott felhasználó statisztikáinak törlése.")
    @app_commands.describe(target="A felhasználó, akinek a statisztikáit törölni szeretnéd")
    @app_commands.default_permissions(administrator=True)
    async def reset_user(self, interaction: discord.Interaction, target: discord.Member) -> None:
        """Egy adott felhasználó statisztikáinak nullázása megerősítéssel."""
        if not interaction.guild:
            await interaction.response.send_message("❌ Ez a parancs csak szerveren használható.", ephemeral=True)
            return

        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Ehhez a művelethez Rendszergazda (Administrator) jogosultság szükséges!",
                ephemeral=True,
            )
            return

        view = ConfirmationView(
            author_id=interaction.user.id,
            confirm_label="Igen",
            cancel_label="Mégse",
        )

        embed = discord.Embed(
            title="⚠️ Statisztika törlés megerősítése",
            description=f"Biztosan törölni szeretnéd **{target.display_name}** összes aktivitási statisztikáját a szerverről?\nEz a művelet nem vonható vissza!",
            color=Config.COLOR_WARNING,
        )

        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        await view.wait()

        if view.value is True:
            await self.bot.db.reset_user_stats(interaction.guild.id, target.id)
            # Memóriában lévő aktív session törlése
            self.active_voice_sessions.pop((interaction.guild.id, target.id), None)
            success_embed = discord.Embed(
                title="✅ Sikeres törlés",
                description=f"**{target.display_name}** statisztikái sikeresen törölve lettek.",
                color=Config.COLOR_SUCCESS,
            )
            await interaction.edit_original_response(embed=success_embed, view=None)
        elif view.value is False:
            cancel_embed = discord.Embed(
                title="✖️ Művelet megszakítva",
                description="A felhasználó statisztikái nem lettek módosítva.",
                color=Config.COLOR_INFO,
            )
            await interaction.edit_original_response(embed=cancel_embed, view=None)
        else:
            timeout_embed = discord.Embed(
                title="⌛ Időtúllépés",
                description="A művelet időtúllépés miatt megszakadt.",
                color=Config.COLOR_SECONDARY,
            )
            await interaction.edit_original_response(embed=timeout_embed, view=None)

    @reset_group.command(name="server", description="A szerver teljes statisztikájának törlése.")
    @app_commands.default_permissions(administrator=True)
    async def reset_server(self, interaction: discord.Interaction) -> None:
        """A teljes szerver statisztikáinak nullázása megerősítéssel."""
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("❌ Ez a parancs csak szerveren használható.", ephemeral=True)
            return

        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Ehhez a művelethez Rendszergazda (Administrator) jogosultság szükséges!",
                ephemeral=True,
            )
            return

        view = ConfirmationView(
            author_id=interaction.user.id,
            confirm_label="Igen",
            cancel_label="Mégse",
        )

        embed = discord.Embed(
            title="⚠️ Teljes szerver statisztika törlése",
            description=f"Biztosan törölni szeretnéd a(z) **{guild.name}** szerver **TELJES** statisztikáját?\nMinden üzenet, voice és zene aktivitási adat véglegesen elvész!",
            color=Config.COLOR_DANGER,
        )

        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        await view.wait()

        if view.value is True:
            await self.bot.db.reset_server_stats(guild.id)
            # Memóriában lévő összes szerver session törlése
            for k in list(self.active_voice_sessions.keys()):
                if k[0] == guild.id:
                    self.active_voice_sessions.pop(k, None)
            success_embed = discord.Embed(
                title="✅ Sikeres törlés",
                description=f"A(z) **{guild.name}** szerver statisztikái sikeresen nullázva lettek.",
                color=Config.COLOR_SUCCESS,
            )
            await interaction.edit_original_response(embed=success_embed, view=None)
        elif view.value is False:
            cancel_embed = discord.Embed(
                title="✖️ Művelet megszakítva",
                description="A szerver statisztikái érintetlenek maradtak.",
                color=Config.COLOR_INFO,
            )
            await interaction.edit_original_response(embed=cancel_embed, view=None)
        else:
            timeout_embed = discord.Embed(
                title="⌛ Időtúllépés",
                description="A művelet időtúllépés miatt megszakadt.",
                color=Config.COLOR_SECONDARY,
            )
            await interaction.edit_original_response(embed=timeout_embed, view=None)


async def setup(bot: CommunityBot) -> None:
    """Cog regisztrálása a Vantiq botba."""
    await bot.add_cog(StatisticsCog(bot))
