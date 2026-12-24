"""/spotify - control your own Spotify player from Discord. Playback control needs Spotify Premium (Spotify's rule)."""

from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.services import spotify_link as sp
from config import Config

logger = logging.getLogger("bot.spotify")
GREEN = 0x1DB954

ERRORS = {
    "unlinked": ("Your Spotify account isn't linked. Use `/spotify login`.", "Nincs összekötve a Spotify-fiókod. Használd: `/spotify login`."),
    "premium": ("Spotify only allows this with Spotify Premium.", "A Spotify ezt csak Spotify Premiummal engedi."),
    "device": ("No active Spotify player. Start a song in the Spotify app first.", "Nincs aktív Spotify-lejátszó. Előbb indíts el egy számot a Spotify appban."),
    "allowlist": ("Spotify refused the request. The bot's Spotify app may still be in Development Mode, where the owner has to add every user by hand.",
                  "A Spotify elutasította a kérést. Lehet, hogy a bot Spotify-alkalmazása még fejlesztői módban van, ahol a tulajdonosnak kézzel kell felvennie minden felhasználót."),
    "rate": ("Too many requests. Try again in a minute.", "Túl sok kérés. Próbáld újra egy perc múlva."),
    "search": ("I couldn't find that song.", "Nem találtam ilyen számot."),
    "unavailable": ("Spotify isn't answering right now.", "A Spotify most nem válaszol."),
    "off": ("Spotify isn't set up on this bot yet.", "A Spotify még nincs beállítva ezen a boton."),
}


def _t(lang: str, en: str, hu: str) -> str:
    return hu if lang == "hu" else en


def clock(ms: int) -> str:
    return f"{ms // 60000}:{ms // 1000 % 60:02d}"


def track_line(track: dict[str, Any]) -> str:
    artists = ", ".join(a.get("name", "") for a in track.get("artists") or []) or "-"
    name = discord.utils.escape_markdown(str(track.get("name") or "?"))[:150]
    url = (track.get("external_urls") or {}).get("spotify")
    return (f"[**{name}**]({url})" if url else f"**{name}**") + f" - {discord.utils.escape_markdown(artists)[:150]}"


class SpotifyCog(commands.Cog, name="Spotify"):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.api = sp.client(bot)

    spotify = app_commands.Group(name="spotify", description="Link and control your own Spotify player.")

    async def run(self, interaction: discord.Interaction, work: Any) -> None:
        """Defer, run ``work(lang) -> str | Embed``, and turn every Spotify problem into one clear sentence."""
        lang = await self.bot.db.get_language(interaction.guild_id)
        if not sp.ready():
            await interaction.response.send_message("⚙️ " + _t(lang, *ERRORS["off"]), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            result = await work(lang)
        except sp.SpotifyError as exc:
            result = "⚠️ " + _t(lang, *ERRORS.get(str(exc), ERRORS["unavailable"]))
        await interaction.followup.send(**({"embed": result} if isinstance(result, discord.Embed) else {"content": result}), ephemeral=True)

    async def simple(self, interaction: discord.Interaction, action: str, done: tuple[str, str], **query: Any) -> None:
        async def work(lang: str) -> str:
            await self.api.command(interaction.user.id, action, **query)
            return _t(lang, *done)
        await self.run(interaction, work)

    @spotify.command(name="login", description="Link your Spotify account.")
    async def login(self, interaction: discord.Interaction) -> None:
        from bot.dashboard.server import sign
        lang = await self.bot.db.get_language(interaction.guild_id)
        if not sp.ready():
            await interaction.response.send_message("⚙️ " + _t(lang, *ERRORS["off"]), ephemeral=True)
            return
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label=_t(lang, "Link Spotify", "Spotify összekötése"), emoji="🎧",
                                        url=f"{Config.DASHBOARD_URL}/spotify/login?t={sign(interaction.user.id, 600, 'spotify')}"))
        await interaction.response.send_message(_t(
            lang, "Press the button and allow access on Spotify. The link is only for you and works for 10 minutes.",
            "Nyomd meg a gombot, és engedélyezd a hozzáférést a Spotify oldalán. A link csak a tiéd, és 10 percig működik."),
            view=view, ephemeral=True)

    @spotify.command(name="logout", description="Unlink your Spotify account and delete the stored token.")
    async def logout(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        had = await self.api.unlink(interaction.user.id)
        await interaction.response.send_message(_t(lang, "✅ Spotify unlinked, the token was deleted.", "✅ Spotify leválasztva, a tokent töröltem.")
                                                if had else _t(lang, *ERRORS["unlinked"]), ephemeral=True)

    @spotify.command(name="now", description="Show what you are listening to.")
    @app_commands.describe(share="Show it to everybody in the channel")
    async def now(self, interaction: discord.Interaction, share: bool = False) -> None:
        async def work(lang: str) -> str | discord.Embed:
            state = await self.api.now(interaction.user.id)
            if not state:
                return _t(lang, "🔇 Nothing is playing.", "🔇 Most nem szól semmi.")
            track = state["item"]
            total, done = int(track.get("duration_ms") or 1), int(state.get("progress_ms") or 0)
            filled = min(14, done * 15 // max(1, total))
            embed = discord.Embed(description=f"{track_line(track)}\n`{clock(done)}` {'▬' * filled}🔘{'▬' * (14 - filled)} `{clock(total)}`", color=GREEN)
            embed.set_author(name=f"{interaction.user.display_name} · Spotify", icon_url=interaction.user.display_avatar.url)
            images = (track.get("album") or {}).get("images") or []
            if images:
                embed.set_thumbnail(url=images[0]["url"])
            if share and interaction.guild and interaction.channel:
                perms = interaction.channel.permissions_for(interaction.user)   # never post where the member can't
                if perms.send_messages and perms.embed_links:
                    try:
                        await interaction.channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                        return "✅"
                    except discord.HTTPException:
                        pass
            return embed
        await self.run(interaction, work)

    @spotify.command(name="play", description="Play a song now.")
    @app_commands.describe(song="Song name or Spotify link")
    async def play(self, interaction: discord.Interaction, song: app_commands.Range[str, 1, 200]) -> None:
        async def work(lang: str) -> str:
            track = await self.api.find(interaction.user.id, song)
            await self.api.play(interaction.user.id, track["uri"])
            return f"▶️ {track_line(track)}"
        await self.run(interaction, work)

    @spotify.command(name="queue", description="Add a song to your Spotify queue.")
    @app_commands.describe(song="Song name or Spotify link")
    async def queue(self, interaction: discord.Interaction, song: app_commands.Range[str, 1, 200]) -> None:
        async def work(lang: str) -> str:
            track = await self.api.find(interaction.user.id, song)
            await self.api.command(interaction.user.id, "queue", uri=track["uri"])
            return "➕ " + track_line(track)
        await self.run(interaction, work)

    @spotify.command(name="pause", description="Pause your player.")
    async def pause(self, interaction: discord.Interaction) -> None:
        await self.simple(interaction, "pause", ("⏸️ Paused.", "⏸️ Szüneteltetve."))

    @spotify.command(name="resume", description="Continue playing.")
    async def resume(self, interaction: discord.Interaction) -> None:
        await self.simple(interaction, "resume", ("▶️ Playing.", "▶️ Folytatva."))

    @spotify.command(name="next", description="Skip to the next song.")
    async def next(self, interaction: discord.Interaction) -> None:
        await self.simple(interaction, "next", ("⏭️ Next song.", "⏭️ Következő szám."))

    @spotify.command(name="previous", description="Go back to the previous song.")
    async def previous(self, interaction: discord.Interaction) -> None:
        await self.simple(interaction, "previous", ("⏮️ Previous song.", "⏮️ Előző szám."))

    @spotify.command(name="volume", description="Set the volume of your player.")
    @app_commands.describe(percent="0-100")
    async def volume(self, interaction: discord.Interaction, percent: app_commands.Range[int, 0, 100]) -> None:
        await self.simple(interaction, "volume", (f"🔊 Volume: {percent}%", f"🔊 Hangerő: {percent}%"), volume_percent=percent)

    @spotify.command(name="shuffle", description="Turn shuffle on or off.")
    @app_commands.describe(enabled="On or off")
    async def shuffle(self, interaction: discord.Interaction, enabled: bool) -> None:
        await self.simple(interaction, "shuffle", ("🔀 Shuffle on.", "🔀 Keverés be.") if enabled else ("➡️ Shuffle off.", "➡️ Keverés ki."),
                          state=str(enabled).lower())

    @spotify.command(name="repeat", description="Repeat the song, the list, or nothing.")
    @app_commands.describe(mode="What to repeat")
    @app_commands.choices(mode=[app_commands.Choice(name="Off / Ki", value="off"), app_commands.Choice(name="Song / Szám", value="track"),
                                app_commands.Choice(name="List / Lista", value="context")])
    async def repeat(self, interaction: discord.Interaction, mode: app_commands.Choice[str]) -> None:
        await self.simple(interaction, "repeat", (f"🔁 {mode.name}", f"🔁 {mode.name}"), state=mode.value)

    @spotify.command(name="top", description="Your most played songs.")
    @app_commands.describe(period="Time range")
    @app_commands.choices(period=[app_commands.Choice(name="4 weeks / 4 hét", value="short_term"), app_commands.Choice(name="6 months / 6 hónap", value="medium_term"),
                                  app_commands.Choice(name="1 year / 1 év", value="long_term")])
    async def top(self, interaction: discord.Interaction, period: app_commands.Choice[str] | None = None) -> None:
        async def work(lang: str) -> str | discord.Embed:
            tracks = await self.api.top(interaction.user.id, period.value if period else "short_term")
            if not tracks:
                return _t(lang, "Spotify has no data for this period yet.", "A Spotifynak erre az időszakra még nincs adata.")
            return discord.Embed(title=_t(lang, "🎧 Your top songs", "🎧 A legtöbbet hallgatott számaid"), color=GREEN,
                                 description="\n".join(f"**{i}.** {track_line(tr)}" for i, tr in enumerate(tracks, 1))[:4000])
        await self.run(interaction, work)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(SpotifyCog(bot))
