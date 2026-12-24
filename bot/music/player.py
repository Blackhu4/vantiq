"""
Guild Music Player for Vantiq Discord Bot.
Encapsulates playback lifecycle, queue, volume, loop, seek, autoplay,
inactivity timeouts, and Discord Voice Channel Status.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import discord
import discord.http
from discord.ext import commands

from bot.music.audio import YTDLPAudioSource
from bot.music.exceptions import PlaybackError, VoiceConnectionError
from bot.music import effects
from bot.music.models import LoopMode, MusicTrack, TrackSource
from bot.music.queue import MusicQueue
from bot.music.spotify import SpotifyClient
from bot.music.webrtc_voice import WebRTCVoiceClient
from bot.music.youtube import YouTubeService
from config import Config

if TYPE_CHECKING:
    from bot.core.bot import CommunityBot
    from bot.views.music_views import MusicControlView

logger = logging.getLogger("bot.music.player")

INACTIVITY_TIMEOUT_SECONDS = 180  # 3 minutes
VOICE_CONNECT_TIMEOUT_SECONDS = 25.0

# Voice clients that support the playback API (UDP on discord.com, WebRTC on Spacebar instances)
PlayableVoiceClient = discord.VoiceClient | WebRTCVoiceClient


def as_playable_voice_client(vc: discord.VoiceProtocol | None) -> PlayableVoiceClient | None:
    """Narrow a generic VoiceProtocol (e.g. ``guild.voice_client``) to a client we can play audio on."""
    if isinstance(vc, (discord.VoiceClient, WebRTCVoiceClient)):
        return vc
    return None


async def set_voice_channel_status(bot: CommunityBot, channel_id: int, status: str | None) -> None:
    """Safely update or clear Discord official Voice Channel Status."""
    try:
        route = discord.http.Route("PUT", f"/channels/{channel_id}/voice-status", channel_id=channel_id)
        payload = {"status": status if status else ""}
        await bot.http.request(route, json=payload)
        logger.debug("Voice Channel Status beállítva (%d): %s", channel_id, status)
    except discord.Forbidden:
        logger.warning("Nincs jogosultság a Voice Channel Status beállításához (csatorna: %d)", channel_id)
    except Exception as exc:
        logger.debug("Nem sikerült beállítani a Voice Channel Statust: %s", exc)


class GuildMusicPlayer:
    """Manages audio playback, state, and voice interaction for a single guild."""

    def __init__(
        self,
        bot: CommunityBot,
        guild_id: int,
        youtube_service: YouTubeService,
        spotify_client: SpotifyClient,
    ) -> None:
        self.bot = bot
        self.guild_id = guild_id
        self.youtube = youtube_service
        self.spotify = spotify_client

        self.queue = MusicQueue()
        self.voice_client: PlayableVoiceClient | None = None
        self.text_channel: discord.abc.Messageable | None = None

        self.current_track: MusicTrack | None = None
        self.loop_mode = LoopMode.OFF
        self.autoplay = False
        self.volume: float = 0.75  # 75% default
        self.effect: str | None = None  # /audio

        # Timing and Real Progress
        self.playback_started_at: float | None = None
        self.paused_at: float | None = None
        self.total_paused_duration: float = 0.0
        self.seek_offset_seconds: int = 0

        # Concurrency & Race Condition Guards
        self._lock = asyncio.Lock()
        self._track_generation: int = 0
        self._seeking: bool = False
        self._current_source: discord.AudioSource | None = None

        # Tasks & UI
        self.inactivity_task: asyncio.Task[None] | None = None
        self._inactivity_generation: int = 0
        self._is_disconnecting: bool = False
        self.now_playing_message: discord.Message | None = None

    @property
    def _inactivity_task(self) -> asyncio.Task[None] | None:
        return self.inactivity_task

    @_inactivity_task.setter
    def _inactivity_task(self, val: asyncio.Task[None] | None) -> None:
        self.inactivity_task = val

    # -------------------------------------------------------------------------
    # Properties
    # -------------------------------------------------------------------------

    @property
    def is_playing(self) -> bool:
        return bool(self.voice_client and self.voice_client.is_playing())

    @property
    def is_paused(self) -> bool:
        return bool(self.voice_client and self.voice_client.is_paused())

    @property
    def is_connected(self) -> bool:
        return bool(self.voice_client and self.voice_client.is_connected())

    @property
    def position_seconds(self) -> int:
        """Current track playback position in seconds, calculated accurately."""
        if not self.current_track or self.playback_started_at is None:
            return 0

        now = time.time()
        if self.is_paused and self.paused_at is not None:
            elapsed = (self.paused_at - self.playback_started_at) - self.total_paused_duration
        else:
            elapsed = (now - self.playback_started_at) - self.total_paused_duration

        total_pos = max(0, int(elapsed * effects.rate(self.effect) + self.seek_offset_seconds))
        if self.current_track.duration_seconds > 0:
            return min(total_pos, self.current_track.duration_seconds)
        return total_pos

    # -------------------------------------------------------------------------
    # Voice Connection
    # -------------------------------------------------------------------------

    async def connect(self, channel: discord.VoiceChannel | discord.StageChannel) -> None:
        """Connect to voice channel with deafen enabled."""
        self.cancel_inactivity_timer("connect called")
        self._is_disconnecting = False
        raw_vc = channel.guild.voice_client
        guild_vc = as_playable_voice_client(raw_vc)
        if raw_vc is not None and guild_vc is None:
            # Unknown VoiceProtocol (or wrong transport) - drop it and reconnect cleanly
            try:
                await raw_vc.disconnect(force=True)
            except Exception:
                pass
        if guild_vc is not None:
            if guild_vc.is_connected():
                self.voice_client = guild_vc
                if guild_vc.channel and guild_vc.channel.id != channel.id:
                    await self.clear_channel_status()
                    await guild_vc.move_to(channel)
                return
            else:
                try:
                    await guild_vc.disconnect(force=True)
                except Exception:
                    pass

        use_webrtc = Config.use_webrtc_voice()
        try:
            if use_webrtc:
                connected: discord.VoiceProtocol = await channel.connect(
                    cls=WebRTCVoiceClient, self_deaf=True, timeout=VOICE_CONNECT_TIMEOUT_SECONDS
                )
            else:
                connected = await channel.connect(self_deaf=True, timeout=VOICE_CONNECT_TIMEOUT_SECONDS)
            self.voice_client = as_playable_voice_client(connected)
        except Exception as exc:
            logger.warning(
                "Hangcsatlakozás sikertelen (guild %d, protokoll=%s): %r",
                self.guild_id,
                "webrtc" if use_webrtc else "udp",
                exc,
            )
            err_str = str(exc)
            if "4017" in err_str:
                raise VoiceConnectionError(
                    "A hangszerver DAVE (végponttól végpontig titkosított) hangot kér, de a bot nem tudta "
                    "felépíteni a DAVE kapcsolatot. Ellenőrizd, hogy a 'davey' csomag telepítve van-e "
                    "(pip install -U davey), majd indítsd újra a botot."
                ) from exc
            if "Timed out" in err_str or isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                if use_webrtc:
                    raise VoiceConnectionError(
                        "Időtúllépés a WebRTC hangkapcsolat felépítésekor! Ellenőrizd, hogy a szerver hang (UDP media) portja "
                        "elérhető-e a bot gépéről."
                    )
                raise VoiceConnectionError(
                    "Időtúllépés a hangkapcsolat felépítésekor! Ha Spacebar/Fosscord alapú szerveren fut a bot, "
                    "állítsd a VOICE_PROTOCOL=webrtc értéket a .env fájlban."
                )
            if "only webrtc" in err_str.lower():
                raise VoiceConnectionError(
                    "A szerver csak WebRTC hangot fogad el. Állítsd a VOICE_PROTOCOL=webrtc értéket a .env fájlban."
                )
            raise VoiceConnectionError(f"Nem sikerült csatlakozni a hangcsatornához: {exc}")

    async def disconnect(self) -> None:
        """Fully stop playback and leave voice channel."""
        self.cancel_inactivity_timer("disconnect initiated")
        self.effect = None
        self._is_disconnecting = True
        try:
            await self.clear_channel_status()
            await self.stop(clear_queue=True, schedule_inactivity=False)

            if self.voice_client:
                try:
                    await self.voice_client.disconnect(force=True)
                except Exception as exc:
                    logger.debug("Voice disconnect kivétel: %s", exc)
                self.voice_client = None

            guild = self.bot.get_guild(self.guild_id)
            if guild and guild.voice_client:
                try:
                    await guild.voice_client.disconnect(force=True)
                except Exception as exc:
                    logger.debug("Guild voice disconnect kivétel: %s", exc)
        finally:
            self.cancel_inactivity_timer("disconnect completed")
            self._is_disconnecting = False

    async def clear_channel_status(self) -> None:
        """Clear official Voice Channel Status if bot is in a voice channel."""
        if self.voice_client and self.voice_client.channel:
            await set_voice_channel_status(self.bot, self.voice_client.channel.id, None)

    async def update_channel_status(self, text: str) -> None:
        """Update Voice Channel Status to current track."""
        if self.voice_client and self.voice_client.channel:
            clean_text = f"🎵 {text[:95]}"
            await set_voice_channel_status(self.bot, self.voice_client.channel.id, clean_text)

    # -------------------------------------------------------------------------
    # Playback Lifecycle
    # -------------------------------------------------------------------------

    async def play_next(self) -> None:
        """Advance queue and start next track under concurrency lock."""
        async with self._lock:
            self.cancel_inactivity_timer("play_next running")
            self._track_generation += 1
            gen = self._track_generation

            # Stop the audio worker before releasing its FFmpeg source.
            if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
                self.voice_client.stop()
            if self._current_source:
                self._current_source.cleanup()
                self._current_source = None

            next_track: MusicTrack | None = None

            # Handle Loop Modes
            if self.loop_mode == LoopMode.TRACK and self.current_track:
                next_track = self.current_track
            elif self.loop_mode == LoopMode.QUEUE and self.current_track:
                self.queue.add(self.current_track)
                next_track = self.queue.pop_next()
            else:
                if self.current_track:
                    self.queue.push_history(self.current_track)
                next_track = self.queue.pop_next()

            # Autoplay fallback if queue exhausted
            if not next_track and self.autoplay and self.current_track:
                next_track = await self._find_autoplay_track()

            if not next_track:
                self.current_track = None
                await self.clear_channel_status()
                if not self._is_disconnecting and self.voice_client and self.voice_client.is_connected():
                    self.start_inactivity_timer("queue empty")
                else:
                    self.cancel_inactivity_timer("queue empty but not connected")
                logger.info("Várakozási sor kiürült a(z) %d szerveren.", self.guild_id)
                return

            # If track is from Spotify without playback_url, resolve mirror now
            if not next_track.playback_url and next_track.source == TrackSource.SPOTIFY:
                try:
                    logger.info("Spotify zene YouTube mirror keresése menet közben: '%s'", next_track.display_title)
                    next_track = await self.youtube.find_spotify_mirror(next_track)
                except Exception as exc:
                    logger.warning("Nem sikerült feloldani a Spotify számot: %s. Következő szám...", exc)
                    if self.text_channel:
                        await self.text_channel.send(
                            f"⚠️ Nincs elérhető YouTube mirror ehhez a számhoz: **{next_track.display_title}**. Átugrás..."
                        )
                    # Recursively try next track
                    asyncio.create_task(self.play_next())
                    return

            self.current_track = next_track
            await self._start_audio_stream(next_track, gen, seek_seconds=0)

    async def _start_audio_stream(self, track: MusicTrack, gen: int, seek_seconds: int = 0) -> None:
        """Create, validate and stream YTDLPAudioSource into voice client."""
        self.cancel_inactivity_timer("stream starting")
        if not self.voice_client or not self.voice_client.is_connected():
            logger.warning("Nincs aktív hangkapcsolat a lejátszáshoz (guild: %d).", self.guild_id)
            return

        target_url = track.playback_url or track.webpage_url
        if not target_url or "spotify.com" in target_url:
            parts = urlsplit(target_url or "")
            logger.error("Érvénytelen lejátszási URL a pipeline-hoz (host=%s)", parts.hostname or "unknown")
            if self.text_channel:
                await self.text_channel.send(f"❌ Nem található közvetlen YouTube audio stream a(z) **{track.display_title}** számhoz.")
            asyncio.create_task(self.play_next())
            return

        logger.info(
            "Audio pipeline indítása: track='%s', forrás=%s, host='%s'",
            track.display_title,
            track.source.value,
            urlsplit(target_url).hostname or "unknown",
        )

        # YouTube randomly answers a format URL with 403; a fresh yt-dlp run usually gets a working one.
        loop = asyncio.get_running_loop()
        is_healthy = False
        for attempt in range(3):
            try:
                raw_source = YTDLPAudioSource(
                    track=track,
                    youtube_service=self.youtube,
                    seek_seconds=seek_seconds,
                    effect=self.effect,
                )
            except Exception as exc:
                logger.error("Hiba az AudioSource indításakor: %s", exc)
                if self.text_channel:
                    await self.text_channel.send(f"❌ Nem sikerült elindítani a lejátszást: `{exc}`")
                asyncio.create_task(self.play_next())
                return

            # Validate pipeline produces actual audio frames before changing player state
            try:
                is_healthy = await loop.run_in_executor(None, raw_source.start_and_validate)
            except Exception:
                logger.exception("Audio pipeline ellenőrzése közben hiba: %s", track.display_title)
                is_healthy = False
            if is_healthy:
                break
            raw_source.cleanup()
            logger.warning("Audio pipeline újrapróbálása (%d/3): '%s'", attempt + 1, track.display_title)
        if not is_healthy:
            logger.error("Audio pipeline validáció sikertelen: '%s'", track.display_title)
            await self._record_track_stat(track, status="failed", actually_played=0)
            if self.text_channel:
                await self.text_channel.send(f"❌ Nem sikerült hangadatot beolvasni a(z) **{track.display_title}** számból.")
            asyncio.create_task(self.play_next())
            return

        # Wrap in PCMVolumeTransformer with float volume (0.0 - 1.5)
        volume_float = max(0.0, min(1.5, self.volume))
        transformer = discord.PCMVolumeTransformer(raw_source, volume=volume_float)
        self._current_source = transformer

        def after_callback(error: Exception | None) -> None:
            if error:
                logger.error("Discord audio lejátszási hiba: %s", error)
            # Schedule completion handler onto bot's event loop
            self.bot.loop.call_soon_threadsafe(
                asyncio.create_task,
                self._handle_track_finished(track, gen, error),
            )

        if self.voice_client.is_playing() or self.voice_client.is_paused():
            self.voice_client.stop()

        try:
            self.voice_client.play(transformer, after=after_callback)
        except Exception:
            logger.exception("VoiceClient.play() hiba: %s", track.display_title)
            transformer.cleanup()
            self._current_source = None
            await self._record_track_stat(track, status="failed", actually_played=0)
            asyncio.create_task(self.play_next())
            return

        logger.info(
            "VoiceClient.play() elindult: '%s' | connected=%s, playing=%s, paused=%s (volume=%.2f)",
            track.display_title,
            self.voice_client.is_connected(),
            self.voice_client.is_playing(),
            self.voice_client.is_paused(),
            volume_float,
        )

        # Initialize progress timing only after valid audio confirmed
        self.playback_started_at = time.time()
        self.paused_at = None
        self.total_paused_duration = 0.0
        self.seek_offset_seconds = seek_seconds

        # Schedule 1-second delayed health check
        asyncio.create_task(self._delayed_voice_health_check(1.0, gen))

        # Update Discord Voice Channel Status
        await self.update_channel_status(track.display_title)

        # Send / Update Now Playing message
        await self._send_now_playing_panel(track)

    async def _record_track_stat(self, track: MusicTrack, status: str, actually_played: int) -> None:
        """Record completed/skipped/failed track statistics in SQLite without sensitive data."""
        try:
            if hasattr(self.bot, "db") and self.bot.db:
                await self.bot.db.record_music_track(
                    guild_id=self.guild_id,
                    requester_id=track.requester_id,
                    title=track.title,
                    artist=track.author,
                    source=track.source.value,
                    duration_seconds=track.duration_seconds,
                    actually_played_seconds=max(0, actually_played),
                    status=status,
                )
        except Exception as exc:
            logger.debug("Nem sikerült rögzíteni a zene statisztikát: %s", exc)

    async def _delayed_voice_health_check(self, delay: float = 1.0, gen: int | None = None) -> None:
        """Log state of the exact playback generation shortly after starting."""
        await asyncio.sleep(delay)
        if gen is not None and gen != self._track_generation:
            return
        if self.voice_client:
            logger.info(
                "[Voice Health Check @ %.1fs] connected=%s, playing=%s, paused=%s, source=%s, track=%s",
                delay,
                self.voice_client.is_connected(),
                self.voice_client.is_playing(),
                self.voice_client.is_paused(),
                type(self._current_source).__name__ if self._current_source else None,
                self.current_track.display_title if self.current_track else None,
            )

    async def _handle_track_finished(self, track: MusicTrack, gen: int, error: Exception | None) -> None:
        """Handle track completion without race condition."""
        if self._seeking:
            logger.debug("Seek folyamatban, befejezési esemény figyelmen kívül hagyva.")
            return

        if gen != self._track_generation:
            logger.debug("Régi track befejezési eseménye figyelmen kívül hagyva (gen: %d vs %d).", gen, self._track_generation)
            return

        if error:
            logger.info("Szám hibával leállt: '%s' (%s)", track.display_title, error)
            await self._record_track_stat(track, status="failed", actually_played=min(self.position_seconds, 1))
        else:
            logger.info("Szám véget ért: '%s'", track.display_title)
            played = self.position_seconds if self.position_seconds > 0 else track.duration_seconds
            await self._record_track_stat(track, status="completed", actually_played=played)

        await self.play_next()

    # -------------------------------------------------------------------------
    # Controls: Pause / Resume / Skip / Seek / Stop / Volume / Loop / Shuffle
    # -------------------------------------------------------------------------

    async def pause(self) -> bool:
        if self.voice_client and self.voice_client.is_playing():
            self.voice_client.pause()
            self.paused_at = time.time()
            logger.info("Lejátszás szüneteltetve a(z) %d szerveren.", self.guild_id)
            return True
        return False

    async def resume(self) -> bool:
        if self.voice_client and self.voice_client.is_paused():
            self.voice_client.resume()
            if self.paused_at:
                self.total_paused_duration += time.time() - self.paused_at
                self.paused_at = None
            logger.info("Lejátszás folytatva a(z) %d szerveren.", self.guild_id)
            return True
        return False

    async def skip(self) -> MusicTrack | None:
        """Skip current track and immediately play next."""
        if not self.current_track:
            return None
        skipped = self.current_track
        played = self.position_seconds
        await self._record_track_stat(skipped, status="skipped", actually_played=played)

        # Force stop voice client which triggers after_callback or we directly call play_next
        if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
            self._track_generation += 1  # Invalidate current generation so after() doesn't double-trigger
            self.voice_client.stop()
        await self.play_next()
        return skipped

    async def previous(self) -> MusicTrack | None:
        """Return to the most recently played track from history."""
        prev = self.queue.pop_previous()
        if not prev:
            return None

        async with self._lock:
            # Reinsert current track at the front of queue if exists
            if self.current_track:
                self.queue._tracks.insert(0, self.current_track)

            self._track_generation += 1
            gen = self._track_generation

            if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
                self.voice_client.stop()

            self.current_track = prev
            await self._start_audio_stream(prev, gen, seek_seconds=0)
            return prev

    async def set_effect(self, name: str | None) -> None:
        """Change the sound effect; a running song goes on from the same place."""
        position, playing = self.position_seconds, bool(self.current_track and (self.is_playing or self.is_paused))
        self.effect = name
        if playing:
            await self.seek(position)

    async def seek(self, target_seconds: int) -> bool:
        """Seek to a target position in seconds by restarting the stream from offset."""
        if not self.current_track or not self.voice_client:
            return False

        duration = self.current_track.duration_seconds
        if duration > 0 and target_seconds >= duration:
            await self.skip()
            return True

        async with self._lock:
            self._seeking = True
            self._track_generation += 1
            gen = self._track_generation

            if self.voice_client.is_playing() or self.voice_client.is_paused():
                self.voice_client.stop()
            if self._current_source:
                self._current_source.cleanup()
                self._current_source = None

            self._seeking = False
            await self._start_audio_stream(self.current_track, gen, seek_seconds=target_seconds)
            logger.info("Pozícióra ugrás: %ds a '%s' számnál.", target_seconds, self.current_track.display_title)
            return True

    async def stop(self, clear_queue: bool = True, schedule_inactivity: bool = True) -> None:
        """Stop playback and optionally clear queue."""
        self.cancel_inactivity_timer("player stop called")
        self._track_generation += 1
        if self.current_track and (self.is_playing or self.is_paused):
            await self._record_track_stat(self.current_track, status="skipped", actually_played=self.position_seconds)
        if clear_queue:
            self.queue.clear()

        if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
            self.voice_client.stop()
        if self._current_source:
            self._current_source.cleanup()
            self._current_source = None

        self.current_track = None
        await self.clear_channel_status()

        if schedule_inactivity and not self._is_disconnecting:
            if self.voice_client and self.voice_client.is_connected():
                self.start_inactivity_timer("player stopped")
            else:
                self.cancel_inactivity_timer("player stopped but not connected")
        else:
            self.cancel_inactivity_timer("player stopped without scheduling")

        logger.info("Lejátszás leállítva (guild: %d).", self.guild_id)

    def set_volume(self, volume_percent: int) -> int:
        """Set playback volume between 0 and 150%."""
        vol = max(0, min(150, volume_percent))
        self.volume = vol / 100.0
        if isinstance(self._current_source, discord.PCMVolumeTransformer):
            self._current_source.volume = self.volume
        logger.info("Player hangerő beállítva: %d%% (%.2f)", vol, self.volume)
        return vol

    def toggle_loop(self) -> LoopMode:
        """Cycle loop mode between OFF -> TRACK -> QUEUE -> OFF."""
        if self.loop_mode == LoopMode.OFF:
            self.loop_mode = LoopMode.TRACK
        elif self.loop_mode == LoopMode.TRACK:
            self.loop_mode = LoopMode.QUEUE
        else:
            self.loop_mode = LoopMode.OFF
        return self.loop_mode

    # -------------------------------------------------------------------------
    # Autoplay & Inactivity Timers
    # -------------------------------------------------------------------------

    async def _find_autoplay_track(self) -> MusicTrack | None:
        """Find a similar track for autoplay when queue ends."""
        if not self.current_track:
            return None

        query = f"{self.current_track.author} {self.current_track.title} music"
        try:
            candidates = await self.youtube.resolve_query(query, requester_id=None)
            history_titles = {t.title.lower() for t in self.queue.get_history()}
            if self.current_track:
                history_titles.add(self.current_track.title.lower())

            for cand in candidates:
                if cand.title.lower() not in history_titles:
                    logger.info("Autoplay szám kiválasztva: '%s'", cand.display_title)
                    return cand
        except Exception as exc:
            logger.debug("Autoplay keresési hiba: %s", exc)

        return None

    def cleanup(self) -> None:
        """Release resources, cancel timers, clean up audio sources."""
        self.cancel_inactivity_timer("player cleanup")
        if self._current_source:
            self._current_source.cleanup()
            self._current_source = None
        self.queue.clear()
        self.current_track = None

    def cancel_inactivity_timer(self, reason: str = "") -> None:
        """Cancel the active inactivity timer for this guild."""
        self._inactivity_generation += 1
        if self.inactivity_task is not None:
            task = self.inactivity_task
            self.inactivity_task = None
            if not task.done():
                task.cancel()
            logger.info(
                "Inactivity timer CANCEL guild=%d (player_id=%s, task_id=%s, reason: %s)",
                self.guild_id,
                id(self),
                id(task),
                reason or "unspecified",
            )

    def start_inactivity_timer(self, reason: str = "") -> None:
        """Start exactly one inactivity timer for this guild if connected and idle."""
        # Always cancel any existing timer first
        self.cancel_inactivity_timer(reason=f"superseded by start ({reason})")

        # Do not start timer if disconnecting
        if self._is_disconnecting:
            return

        # Do not start timer if not connected to voice
        if not self.voice_client or not self.voice_client.is_connected():
            return

        # Check Discord guild voice client state
        guild = self.bot.get_guild(self.guild_id)
        guild_vc = as_playable_voice_client(guild.voice_client) if guild else None
        if guild_vc is None or not guild_vc.is_connected():
            return

        # Do not start timer if actively playing or paused or current_track exists or queue has items
        if self.is_playing or self.is_paused or self.current_track is not None or self.queue:
            return

        self._inactivity_generation += 1
        gen = self._inactivity_generation
        task = asyncio.create_task(
            self._inactivity_worker(gen),
            name=f"inactivity-guild-{self.guild_id}-gen-{gen}",
        )
        self.inactivity_task = task
        logger.info(
            "Inactivity timer START guild=%d player_id=%s task_id=%s (reason: %s)",
            self.guild_id,
            id(self),
            id(task),
            reason or "unspecified",
        )

    def _schedule_inactivity(self) -> None:
        """Backward-compatible alias for start_inactivity_timer."""
        self.start_inactivity_timer("legacy _schedule_inactivity call")

    def _cancel_inactivity(self) -> None:
        """Backward-compatible alias for cancel_inactivity_timer."""
        self.cancel_inactivity_timer("legacy _cancel_inactivity call")

    async def _stay_247(self) -> bool:
        """True when 24/7 is switched on."""
        try:
            settings = await self.bot.db.get_music_settings(self.guild_id)
            return bool(settings.get("stay_247"))
        except Exception:  # DB hiccup must never keep a bot stuck in voice
            return False

    def alone(self) -> bool:
        """No human left in the bot's voice channel."""
        channel = getattr(self.voice_client, "channel", None)
        return channel is not None and not any(not m.bot for m in getattr(channel, "members", ()))

    async def stay_mode_changed(self, enabled: bool) -> bool:
        """24/7 was switched. Off + nothing to play (or nobody listening): leave right away. True when it left."""
        if enabled or not self.voice_client or not self.voice_client.is_connected():
            return False
        if self.alone() or not (self.is_playing or self.is_paused or self.current_track or self.queue):
            await self.disconnect()
            return True
        return False

    async def _inactivity_worker(self, gen: int) -> None:
        """Worker task that waits for inactivity timeout and disconnects."""
        current = asyncio.current_task()
        try:
            await asyncio.sleep(INACTIVITY_TIMEOUT_SECONDS)
            # 24/7 keeps the bot in the channel. Ask again every round: when the mode is
            # switched off the bot must leave without waiting for a new song or a restart.
            while await self._stay_247():
                await asyncio.sleep(INACTIVITY_TIMEOUT_SECONDS)

            # 1. Task identity & race condition validation
            if gen != self._inactivity_generation:
                return

            if current is not self.inactivity_task:
                return

            if self._is_disconnecting:
                return

            # 2. Comprehensive voice & state re-validation
            if self.voice_client is None:
                return
            if not self.voice_client.is_connected():
                return
            if self.current_track is not None:
                return
            if self.queue:
                return
            if self.voice_client.is_playing():
                return
            if self.voice_client.is_paused():
                return

            guild = self.bot.get_guild(self.guild_id)
            guild_vc = as_playable_voice_client(guild.voice_client) if guild else None
            if guild_vc is None or not guild_vc.is_connected():
                return

            # 3. Fire timeout action
            logger.info(
                "Inactivity timer FIRE guild=%d (player_id=%s, task_id=%s, gen=%d)",
                self.guild_id,
                id(self),
                id(current),
                gen,
            )

            if self.text_channel:
                try:
                    await self.text_channel.send(
                        "👋 A lejátszási sor üres volt, inaktivitás miatt kiléptem a hangcsatornából."
                    )
                except Exception as exc:
                    logger.debug("Inaktivitási üzenet küldése sikertelen (guild %d): %s", self.guild_id, exc)

            await self.disconnect()

        except asyncio.CancelledError:
            pass
        finally:
            if self.inactivity_task is current and self._inactivity_generation == gen:
                self.inactivity_task = None

    # -------------------------------------------------------------------------
    # Now Playing UI Panel
    # -------------------------------------------------------------------------

    async def _send_now_playing_panel(self, track: MusicTrack) -> None:
        """Send or update interactive Now Playing embed with buttons."""
        target_channel = self.text_channel
        if not target_channel and self.voice_client and hasattr(self.voice_client.channel, "send"):
            target_channel = self.voice_client.channel  # type: ignore[assignment]

        if not target_channel:
            return

        from bot.views.music_views import MusicControlView, build_now_playing_embed

        if self.now_playing_message:
            try:
                await self.now_playing_message.delete()
            except Exception:
                pass
            self.now_playing_message = None

        embed = build_now_playing_embed(self, track)
        view = MusicControlView(self)

        try:
            msg = await target_channel.send(embed=embed, view=view)
            self.now_playing_message = msg
        except Exception as exc:
            logger.debug("Nem sikerült elküldeni a Now Playing panelt: %s", exc)
