"""
Interactive Discord UI Views and Embed Builders for the Vantiq Music System.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import discord

from bot.music.models import LoopMode, MusicTrack, TrackSource, format_duration
from config import Config

if TYPE_CHECKING:
    from bot.music.player import GuildMusicPlayer


def make_progress_bar(position_s: int, duration_s: int, length: int = 14) -> str:
    """Generate a clean visual progress bar: 1:27 ━━━━━●──────── 3:42."""
    if duration_s <= 0:
        return f"`{format_duration(position_s)}` 🔴 `Élő adás`"

    ratio = max(0.0, min(1.0, position_s / duration_s))
    filled = int(round(length * ratio))
    unfilled = max(0, length - filled)
    bar = "━" * filled + "●" + "─" * unfilled
    return f"`{format_duration(position_s)}` {bar} `{format_duration(duration_s)}`"


def build_now_playing_embed(player: GuildMusicPlayer, track: MusicTrack) -> discord.Embed:
    """Build the official Now Playing embed."""
    is_spotify = track.source == TrackSource.SPOTIFY
    color = 0x1DB954 if is_spotify else Config.COLOR_PRIMARY

    embed = discord.Embed(
        title=f"🎵 {track.title}",
        url=track.spotify_url or track.webpage_url,
        color=color,
    )

    if track.artwork:
        embed.set_thumbnail(url=track.artwork)

    # Progress Bar
    progress_text = make_progress_bar(player.position_seconds, track.duration_seconds)
    embed.description = f"**Előadó:** `{track.display_author}`\n\n{progress_text}"

    # Status Fields
    status_icon = "⏸️ Szüneteltetve" if player.is_paused else "▶️ Lejátszás alatt"
    source_str = "Spotify (YouTube mirror)" if is_spotify else "YouTube"

    embed.add_field(name="Állapot", value=status_icon, inline=True)
    embed.add_field(name="Hangerő", value=f"🔊 {int(player.volume * 100)}%", inline=True)
    embed.add_field(name="Loop Mód", value=f"🔁 {player.loop_mode.value}", inline=True)
    embed.add_field(name="Autoplay", value="Bekapcsolva ✅" if player.autoplay else "Kikapcsolva ❌", inline=True)
    embed.add_field(name="Forrás", value=source_str, inline=True)

    if track.requester_id:
        embed.add_field(name="Kérte", value=f"<@{track.requester_id}>", inline=True)

    embed.set_footer(text="Vantiq • Music Engine")
    return embed


class MusicControlView(discord.ui.View):
    """Interactive Now Playing buttons: Previous, Pause/Resume, Skip, Loop, Stop."""

    def __init__(self, player: GuildMusicPlayer) -> None:
        super().__init__(timeout=None)
        self.player = player

    async def _check_voice(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("❌ Lépj be egy hangcsatornába a vezérléshez!", ephemeral=True)
            return False

        if (
            self.player.voice_client
            and self.player.voice_client.channel
            and interaction.user.voice.channel.id != self.player.voice_client.channel.id
        ):
            await interaction.response.send_message("❌ Nem vagy ugyanabban a hangcsatornában, mint a bot!", ephemeral=True)
            return False

        return True

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, custom_id="music:prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_voice(interaction):
            return

        self.player.cancel_inactivity_timer("prev button clicked")
        prev = await self.player.previous()
        if prev:
            await interaction.response.send_message(f"⏮️ Visszaugrás az előző számra: **{prev.display_title}**", ephemeral=True)
        else:
            await interaction.response.send_message("❌ Nincs korábbi szám az előzményekben.", ephemeral=True)

    @discord.ui.button(emoji="⏯️", style=discord.ButtonStyle.primary, custom_id="music:playpause")
    async def play_pause_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_voice(interaction):
            return

        self.player.cancel_inactivity_timer("play/pause button clicked")
        if self.player.is_paused:
            await self.player.resume()
            msg = "▶️ Lejátszás folytatva."
        elif self.player.is_playing:
            await self.player.pause()
            msg = "⏸️ Lejátszás szüneteltetve."
        else:
            msg = "❌ Nincs aktív zene."

        if self.player.current_track:
            embed = build_now_playing_embed(self.player, self.player.current_track)
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="music:skip")
    async def skip_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_voice(interaction):
            return

        self.player.cancel_inactivity_timer("skip button clicked")
        skipped = await self.player.skip()
        if skipped:
            if hasattr(self.player.bot, "db"):
                await self.player.bot.db.record_user_skip(interaction.guild_id, interaction.user.id)
            await interaction.response.send_message(f"⏭️ Átugorva: **{skipped.display_title}**", ephemeral=True)
        else:
            await interaction.response.send_message("❌ Nincs átugorható szám.", ephemeral=True)

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="music:loop")
    async def loop_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_voice(interaction):
            return

        mode = self.player.toggle_loop()
        if self.player.current_track:
            embed = build_now_playing_embed(self.player, self.player.current_track)
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.send_message(f"🔁 Loop mód beállítva: **{mode.value}**", ephemeral=True)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="music:stop")
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_voice(interaction):
            return

        self.player.cancel_inactivity_timer("stop button clicked")
        await self.player.stop(clear_queue=True)
        await interaction.response.send_message("⏹️ Lejátszás leállítva, a várakozási sor kiürítve.", ephemeral=True)


class QueuePaginationView(discord.ui.View):
    """Paginated view for inspecting upcoming tracks in /queue."""

    PAGE_SIZE = 10

    def __init__(self, player: GuildMusicPlayer) -> None:
        super().__init__(timeout=60)
        self.player = player
        self.page = 0
        self.tracks = player.queue.get_tracks()
        self.max_pages = max(1, math.ceil(len(self.tracks) / self.PAGE_SIZE))
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= self.max_pages - 1

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🎶 Lejátszási Sor",
            color=Config.COLOR_PRIMARY,
        )

        curr = self.player.current_track
        if curr:
            curr_str = f"▶️ **[{curr.display_title}]({curr.spotify_url or curr.webpage_url})** (`{curr.formatted_duration}`)"
            embed.description = f"**Most szól:**\n{curr_str}\n\n**Következő dalok:**"
        else:
            embed.description = "**Nincs éppen lejátszott dal.**\n\n**Következő dalok:**"

        start = self.page * self.PAGE_SIZE
        end = start + self.PAGE_SIZE
        page_tracks = self.tracks[start:end]

        if not page_tracks:
            embed.add_field(name="Sor", value="*A várakozási sor üres.*", inline=False)
        else:
            lines = []
            for i, t in enumerate(page_tracks, start=start + 1):
                url = t.spotify_url or t.webpage_url or ""
                link_text = f"[{t.display_title}]({url})" if url else t.display_title
                lines.append(f"`{i}.` {link_text} (`{t.formatted_duration}`)")
            embed.add_field(name=f"Dalok ({len(self.tracks)} db összesen)", value="\n".join(lines), inline=False)

        total_sec = self.player.queue.total_duration_ms // 1000
        embed.set_footer(
            text=f"Oldal {self.page + 1}/{self.max_pages} • Teljes hossz: {format_duration(total_sec)} • Vantiq"
        )
        return embed

    @discord.ui.button(label="◀ Előző", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.page > 0:
            self.page -= 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Következő ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.page < self.max_pages - 1:
            self.page += 1
            self._update_buttons()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)
