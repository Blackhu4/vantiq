"""
Modern, modular Music Cog for Vantiq Discord Bot.
Replaces legacy monolithic music system with high-stability SourceResolver,
piped yt-dlp -> FFmpeg -> Discord Voice playback, and Spotify mirror matching.
"""

from __future__ import annotations

import logging
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.music.exceptions import (
    MusicError,
    NoMirrorFoundError,
    TrackNotFoundError,
    VoiceConnectionError,
)
from bot.music.models import LoopMode, format_duration
from bot.music.player import GuildMusicPlayer, as_playable_voice_client
from bot.music.resolver import SourceResolver
from bot.music.spotify import SpotifyClient
from bot.music.youtube import YouTubeService
from bot.views.music_views import (
    MusicControlView,
    QueuePaginationView,
    build_now_playing_embed,
)
from config import Config

logger = logging.getLogger("bot.music.cog")


def parse_time_str(time_str: str) -> int | None:
    """Parse time string like '1:25', '85', '01:30:00' into seconds."""
    time_str = time_str.strip()
    if time_str.isdigit():
        return int(time_str)

    parts = time_str.split(":")
    try:
        if len(parts) == 2:
            minutes, secs = map(int, parts)
            return minutes * 60 + secs
        elif len(parts) == 3:
            hours, minutes, secs = map(int, parts)
            return hours * 3600 + minutes * 60 + secs
    except ValueError:
        return None
    return None


class MusicCog(commands.Cog, name="Zene"):
    """Teljes körű, modern zenelejátszó rendszer YouTube és Spotify támogatással."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.youtube = YouTubeService()
        self.spotify = SpotifyClient(Config.SPOTIFY_CLIENT_ID, Config.SPOTIFY_CLIENT_SECRET)
        self.resolver = SourceResolver(self.youtube, self.spotify)

        self._players: dict[int, GuildMusicPlayer] = {}

        if not discord.opus.is_loaded():
            try:
                discord.opus._load_default()
            except Exception as exc:
                logger.warning("Opus lib betöltése sikertelen: %s", exc)

        logger.info(
            "Voice Dependencies: opus_loaded=%s, has_nacl=%s, has_dave=%s, voice_protocol=%s",
            discord.opus.is_loaded(),
            getattr(discord.voice_client, 'has_nacl', None),
            getattr(discord.voice_client, 'has_dave', None),
            "webrtc" if Config.use_webrtc_voice() else "udp",
        )

    async def cog_unload(self) -> None:
        """Gracefully disconnect and cleanup all guild music players."""
        for player in list(self._players.values()):
            try:
                player.cancel_inactivity_timer("cog unload")
                await player.disconnect()
            except Exception as e:
                logger.debug("Hiba a player leállítása közben (guild %d): %s", player.guild_id, e)
        self._players.clear()
        await self.spotify.close()
        logger.info("MusicCog leállítva, minden player sikeresen kitakarítva.")

    def get_player(self, guild_id: int | None) -> GuildMusicPlayer:
        """Fetch or instantiate the GuildMusicPlayer for a guild.
        Raises:
            ValueError: If guild_id is None.
        """
        if guild_id is None:
            raise ValueError("guild_id cannot be None when retrieving a music player.")
        if guild_id not in self._players:
            self._players[guild_id] = GuildMusicPlayer(
                bot=self.bot,
                guild_id=guild_id,
                youtube_service=self.youtube,
                spotify_client=self.spotify,
            )
        return self._players[guild_id]

    async def _check_voice(
        self,
        interaction: discord.Interaction,
        connect_if_needed: bool = False,
    ) -> tuple[GuildMusicPlayer | None, str | None]:
        """Validate user and bot voice state and optionally connect."""
        if not interaction.guild:
            return None, "Ez a parancs csak szerveren használható!"

        user = interaction.user
        if not isinstance(user, discord.Member) or not user.voice or not user.voice.channel:
            return None, "❌ Csatlakozz egy hangcsatornához a parancs használatához!"

        user_channel = user.voice.channel
        player = self.get_player(interaction.guild.id)

        # Only assign text channels that support .send (exclude ForumChannel)
        if isinstance(interaction.channel, (discord.TextChannel, discord.VoiceChannel, discord.Thread)):
            player.text_channel = interaction.channel

        # Sync voice_client from guild if exists - narrow VoiceProtocol to a playable client (UDP or WebRTC)
        vc = as_playable_voice_client(interaction.guild.voice_client)
        if vc is not None:
            player.voice_client = vc

        # Permission checks
        bot_member = interaction.guild.me
        if bot_member:
            perms = user_channel.permissions_for(bot_member)
            if not perms.connect:
                return None, f"❌ Nincs jogom csatlakozni ehhez a hangcsatornához: {user_channel.mention}!"
            if not perms.speak:
                return None, f"❌ Nincs jogom beszélni (Speak) ebben a hangcsatornában: {user_channel.mention}!"

        # Check existing connection
        if player.voice_client and player.voice_client.is_connected():
            if player.voice_client.channel and player.voice_client.channel.id != user_channel.id:
                # Check if anyone is in the bot's channel
                members = [m for m in player.voice_client.channel.members if not m.bot]
                if members:
                    return None, f"❌ A bot már egy másik hangcsatornában játszik: {player.voice_client.channel.mention}!"
                elif connect_if_needed:
                    try:
                        await player.connect(user_channel)
                    except VoiceConnectionError as e:
                        return None, f"❌ {e.message}"
        elif connect_if_needed:
            try:
                await player.connect(user_channel)
            except VoiceConnectionError as e:
                return None, f"❌ {e.message}"

        return player, None

    # =========================================================================
    # SLASH COMMANDS
    # =========================================================================

    @app_commands.command(name="play", description="Zene lejátszása cím, YouTube URL vagy Spotify link alapján.")
    @app_commands.describe(query="Dal címe, előadó, YouTube videó/playlist link vagy Spotify link")
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        """Main entry point to play music."""
        await interaction.response.defer()

        player, err = await self._check_voice(interaction, connect_if_needed=True)
        if not player or err:
            try:
                await interaction.followup.send(err or "Hiba történt a csatlakozáskor.")
            except discord.NotFound:
                ch = interaction.channel
                if isinstance(ch, (discord.TextChannel, discord.VoiceChannel, discord.Thread, discord.DMChannel)):
                    await ch.send(err or "Hiba történt a csatlakozáskor.")
            return

        player.cancel_inactivity_timer("/play command started")

        # Load database defaults on first connection
        try:
            if interaction.guild:
                settings = await self.bot.db.get_music_settings(interaction.guild.id)
                if settings:
                    player.volume = (settings.get("default_volume", 75)) / 100.0
                    player.autoplay = bool(settings.get("autoplay", 0))
        except Exception:
            pass

        try:
            tracks, collection_title = await self.resolver.resolve(query, requester_id=interaction.user.id)
        except NoMirrorFoundError as e:
            await interaction.followup.send(e.message)
            return
        except (TrackNotFoundError, MusicError) as e:
            await interaction.followup.send(f"❌ {e.message}")
            return
        except Exception as e:
            logger.error("Kivétel a dal feloldásakor (%s): %s", query, e, exc_info=True)
            await interaction.followup.send("❌ Hiba történt a dal keresése közben.")
            return

        if not tracks:
            await interaction.followup.send("❌ Nem található lejátszható találat.")
            return

        # If single track
        if len(tracks) == 1:
            track = tracks[0]
            player.cancel_inactivity_timer("track added via /play")
            player.queue.add(track)
            if interaction.guild:
                await self.bot.db.record_track_requested(interaction.guild.id, interaction.user.id, count=1)

            if not player.is_playing and not player.is_paused:
                await interaction.followup.send(f"🎶 Lejátszás indítása: **{track.display_title}**")
                await player.play_next()
            else:
                embed = discord.Embed(
                    title="📥 Hozzáadva a lejátszási sorhoz",
                    description=f"**[{track.display_title}]({track.spotify_url or track.webpage_url})**",
                    color=Config.COLOR_SUCCESS,
                )
                embed.add_field(name="Hossz", value=f"`{track.formatted_duration}`", inline=True)
                embed.add_field(name="Pozíció a sorban", value=f"`#{len(player.queue)}`", inline=True)
                if track.artwork:
                    embed.set_thumbnail(url=track.artwork)
                await interaction.followup.send(embed=embed)
        else:
            # Collection / Playlist
            player.cancel_inactivity_timer("playlist added via /play")
            player.queue.add_all(tracks)
            if interaction.guild:
                await self.bot.db.record_track_requested(interaction.guild.id, interaction.user.id, count=len(tracks))
            embed = discord.Embed(
                title=f"📥 {collection_title or 'Gyűjtemény'} hozzáadva a sorhoz",
                description=f"**{len(tracks)}** dal sikeresen betöltve a várakozási sorba.",
                color=Config.COLOR_PRIMARY,
            )
            total_sec = sum(t.duration_seconds for t in tracks)
            embed.add_field(name="Összesített hossz", value=f"`{format_duration(total_sec)}`", inline=True)
            embed.set_footer(text=f"Kérte: {interaction.user.display_name}")
            await interaction.followup.send(embed=embed)

            if not player.is_playing and not player.is_paused:
                await player.play_next()

    @app_commands.command(name="pause", description="Az aktuális dal szüneteltetése.")
    async def pause(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        if await player.pause():
            await interaction.response.send_message("⏸️ Lejátszás szüneteltetve.")
        else:
            await interaction.response.send_message("❌ Nincs aktív zene vagy már szünetel.", ephemeral=True)

    @app_commands.command(name="resume", description="A szüneteltetett dal folytatása.")
    async def resume(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        if await player.resume():
            await interaction.response.send_message("▶️ Lejátszás folytatva.")
        else:
            await interaction.response.send_message("❌ A zene nincs szüneteltetve.", ephemeral=True)

    @app_commands.command(name="skip", description="Az aktuális dal átugrása.")
    async def skip(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        skipped = await player.skip()
        if skipped:
            if hasattr(self.bot, "db") and interaction.guild:
                await self.bot.db.record_user_skip(interaction.guild.id, interaction.user.id)
            await interaction.response.send_message(f"⏭️ Átugorva: **{skipped.display_title}**")
        else:
            await interaction.response.send_message("❌ Nincs éppen lejátszott dal.", ephemeral=True)

    @app_commands.command(name="previous", description="Visszaugrás az előző dalra az előzményekből.")
    async def previous(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        prev = await player.previous()
        if prev:
            await interaction.response.send_message(f"⏮️ Visszaugrás az előző számra: **{prev.display_title}**")
        else:
            await interaction.response.send_message("❌ Nincs korábbi szám az előzményekben.", ephemeral=True)

    @app_commands.command(name="stop", description="A lejátszás leállítása és a lejátszási sor kiürítése.")
    async def stop(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        player.cancel_inactivity_timer("/stop command")
        await player.stop(clear_queue=True)
        await interaction.response.send_message("⏹️ Lejátszás leállítva, a sor kiürítve.")

    @app_commands.command(name="leave", description="A bot kiléptetése a hangcsatornából.")
    async def disconnect(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        player.cancel_inactivity_timer("/leave command")
        await player.disconnect()
        await interaction.response.send_message("👋 Lecsatlakoztam a hangcsatornáról.")

    queue_group = app_commands.Group(name="queue", description="A várakozási sor kezelése")

    @queue_group.command(name="show", description="A várakozási sor megtekintése.")
    async def queue_cmd(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Ez a parancs csak szerveren használható!", ephemeral=True)
            return
        player = self.get_player(interaction.guild.id)
        if not player.current_track and player.queue.is_empty:
            await interaction.response.send_message("🎶 A várakozási sor üres.", ephemeral=True)
            return

        view = QueuePaginationView(player)
        await interaction.response.send_message(embed=view.build_embed(), view=view)

    @app_commands.command(name="nowplaying", description="Információk az aktuálisan szóló dalról.")
    async def now_playing(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Ez a parancs csak szerveren használható!", ephemeral=True)
            return
        player = self.get_player(interaction.guild.id)
        if not player.current_track:
            await interaction.response.send_message("❌ Jelenleg nem szól semmi.", ephemeral=True)
            return

        embed = build_now_playing_embed(player, player.current_track)
        view = MusicControlView(player)
        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="seek", description="Ugrás egy adott időpontra a jelenlegi dalban.")
    @app_commands.describe(idopont="Időpont formátuma (pl. 1:25 vagy 85)")
    async def seek(self, interaction: discord.Interaction, idopont: str) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        seconds = parse_time_str(idopont)
        if seconds is None or seconds < 0:
            await interaction.response.send_message("❌ Érvénytelen időformátum! Használj pl. `1:25` vagy `85` formátumot.", ephemeral=True)
            return

        await interaction.response.defer()
        success = await player.seek(seconds)
        if success:
            await interaction.followup.send(f"⏩ Ugrás a következő időpontra: `{format_duration(seconds)}`")
        else:
            await interaction.followup.send("❌ Nem sikerült a kívánt pozícióra ugrani.")

    @app_commands.command(name="volume", description="Lejátszási hangerő módosítása (0-150%).")
    @app_commands.describe(szazalek="Hangerő százalékban (0-150)")
    async def volume(self, interaction: discord.Interaction, szazalek: app_commands.Range[int, 0, 150]) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        vol = player.set_volume(szazalek)

        # Update persistent guild setting
        try:
            if interaction.guild:
                await self.bot.db.update_music_settings(interaction.guild.id, {"default_volume": vol})
        except Exception:
            pass

        await interaction.response.send_message(f"🔊 Hangerő beállítva: **{vol}%**")

    @app_commands.command(name="loop", description="Ismétlési mód váltása (Ki / Szám / Várakozási sor).")
    @app_commands.describe(mod="Kívánt ismétlési mód")
    async def loop(
        self,
        interaction: discord.Interaction,
        mod: Literal["Ki", "🔂 Szám", "🔁 Várakozási sor"] | None = None,
    ) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        if mod is None:
            new_mode = player.toggle_loop()
        else:
            if mod == "🔂 Szám":
                player.loop_mode = LoopMode.TRACK
            elif mod == "🔁 Várakozási sor":
                player.loop_mode = LoopMode.QUEUE
            else:
                player.loop_mode = LoopMode.OFF
            new_mode = player.loop_mode

        await interaction.response.send_message(f"🔁 Ismétlési mód: **{new_mode.value}**")

    @queue_group.command(name="shuffle", description="A várakozási sor véletlenszerű megkeverése.")
    async def shuffle(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        if len(player.queue) < 2:
            await interaction.response.send_message("❌ Legalább 2 dal szükséges a keveréshez.", ephemeral=True)
            return

        player.queue.shuffle()
        await interaction.response.send_message(f"🔀 A várakozási sor ({len(player.queue)} dal) megkeverve!")

    @queue_group.command(name="clear", description="A teljes várakozási sor kiürítése az aktuális dal megtartásával.")
    async def clear_queue(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        cleared = player.queue.clear()
        await interaction.response.send_message(f"🗑️ A várakozási sor kiürítve (**{cleared}** dal törölve).")

    @queue_group.command(name="remove", description="Egy adott dal eltávolítása a várakozási sorból sorszám alapján.")
    @app_commands.describe(sorszam="A dal sorszáma a /queue show listában (1-től kezdve)")
    async def remove(self, interaction: discord.Interaction, sorszam: int) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        try:
            removed = player.queue.remove(sorszam)
            await interaction.response.send_message(f"🗑️ Eltávolítva a sorból: **{removed.display_title}**")
        except IndexError:
            await interaction.response.send_message(f"❌ Nincs ilyen sorszámú dal a sorban (1 és {len(player.queue)} között válassz)!", ephemeral=True)

    @app_commands.command(name="autoplay", description="Automatikus hasonló dalok lejátszása a sor kiürülésekor.")
    async def autoplay_cmd(self, interaction: discord.Interaction) -> None:
        player, err = await self._check_voice(interaction)
        if not player or err:
            await interaction.response.send_message(err or "Hiba.", ephemeral=True)
            return

        player.autoplay = not player.autoplay
        try:
            if interaction.guild:
                await self.bot.db.update_music_settings(interaction.guild.id, {"autoplay": int(player.autoplay)})
        except Exception:
            pass

        state_str = "Bekapcsolva ✅" if player.autoplay else "Kikapcsolva ❌"
        await interaction.response.send_message(f"📻 Autoplay mód: **{state_str}**")

    @app_commands.command(name="247", description="24/7 mód: a bot akkor is bent marad, ha üres a sor.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def stay_247_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        settings = await self.bot.db.get_music_settings(interaction.guild.id)
        enabled = not settings.get("stay_247")
        await self.bot.db.update_music_settings(interaction.guild.id, {"stay_247": int(enabled)})
        text = f"🌙 24/7 mód: **{'Bekapcsolva ✅' if enabled else 'Kikapcsolva ❌'}**"
        if await self.apply_stay_mode(interaction.guild.id, enabled):
            text += "\nNem szólt zene, ezért kiléptem a hangcsatornából."
        await interaction.response.send_message(text)

    async def apply_stay_mode(self, guild_id: int, enabled: bool) -> bool:
        """Stops a running wait when the mode is switched off."""
        player = self._players.get(guild_id)
        return bool(player) and await player.stay_mode_changed(enabled)

    # =========================================================================
    # VOICE STATE EVENTS
    # =========================================================================

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Handle bot disconnects, moving, and empty voice channel events."""
        guild = member.guild
        player = self._players.get(guild.id)
        if not player or not player.voice_client:
            return

        # 1. Bot itself was disconnected or moved
        if self.bot.user and member.id == self.bot.user.id:
            if after.channel is None:
                logger.info("Botot lecsatlakoztatták a hangcsatornáról a(z) %d szerveren.", guild.id)
                player.cancel_inactivity_timer("bot kicked/disconnected from voice")
                await player.stop(clear_queue=True, schedule_inactivity=False)
                player.voice_client = None
            elif before.channel and after.channel and before.channel.id != after.channel.id:
                logger.info("Bot új hangcsatornába költözött: %s -> %s", before.channel.name, after.channel.name)
                player.cancel_inactivity_timer("bot moved to new voice channel")
                await player.clear_channel_status()
                if player.current_track:
                    await player.update_channel_status(player.current_track.display_title)
            return

        # 2. User left or joined bot's channel
        bot_channel = player.voice_client.channel
        if bot_channel:
            # User left bot's channel - check if bot is now alone
            if before.channel and before.channel.id == bot_channel.id:
                human_members = [m for m in bot_channel.members if not m.bot]
                if len(human_members) == 0:
                    logger.info("A hangcsatorna kiürült a(z) %d szerveren, inaktivitási időzítő elindítása.", guild.id)
                    player.start_inactivity_timer("voice channel empty")

            # User joined bot's channel - check if channel is no longer empty
            if after.channel and after.channel.id == bot_channel.id and not member.bot:
                if player.is_playing or player.is_paused or player.current_track or player.queue:
                    player.cancel_inactivity_timer("human joined active channel")


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(MusicCog(bot))
