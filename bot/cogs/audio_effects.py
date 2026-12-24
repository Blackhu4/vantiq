"""/audio - sound effects for the running song or for an uploaded file."""
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import tempfile

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.music.effects import EFFECTS, chain

logger = logging.getLogger("bot.audio")
MAX_FILE, MAX_SECONDS = 25_000_000, 600
NAMES = {"8d": "8D", "bassboost": "Bass boost", "distorted": "Distorted", "lofi": "Lo-fi", "nightcore": "Nightcore", "slowed": "Slowed + reverb", "vaporwave": "Vaporwave", "chipmunk": "Chipmunk", "deep": "Deep voice",
         "karaoke": "Karaoke", "reverb": "Reverb", "treble": "Treble boost", "vibrato": "Vibrato", "tremolo": "Tremolo", "radio": "Old radio", "underwater": "Underwater", "fast": "Faster", "slow": "Slower"}
TEXT = speaker({
    "on": ("{icon} **{name}** is on. `/audio off` turns it off.", "{icon} **{name}** bekapcsolva. Kikapcsolás: `/audio off`", "{icon} **{name}** ist an. Mit `/audio off` schaltest du es aus.", "{icon} **{name}** をオンにしました。`/audio off` でオフにできます。"),
    "off": ("Sound effect turned off.", "Hangeffekt kikapcsolva.", "Soundeffekt ausgeschaltet.", "サウンドエフェクトをオフにしました。"),
    "nothing": ("No music is playing. Start a song or add a sound file with `file`.", "Most nem szól zene. Indíts egy számot, vagy adj meg egy hangfájlt a `file` opcióval.",
                "Es läuft keine Musik. Starte einen Song oder hänge mit `file` eine Datei an.", "音楽が再生されていません。曲を再生するか、`file` で音声ファイルを追加してください。"),
    "bad": ("I can't read this file. Use a sound or video file of up to 25 MB and 10 minutes.", "Ezt a fájlt nem tudom olvasni. Hang vagy videó kell, legfeljebb 25 MB és 10 perc.",
            "Diese Datei kann ich nicht lesen. Nutze eine Ton- oder Videodatei bis 25 MB und 10 Minuten.", "このファイルは読み込めません。25MB・10分までの音声または動画を使ってください。"),
    "busy": ("Two files are being processed. Try again in a moment.", "Már két fájl készül. Próbáld újra kicsit később.", "Es werden schon zwei Dateien bearbeitet. Versuche es gleich noch einmal.", "処理中のファイルが2件あります。少し待ってからお試しください。"),
})
SLOTS = asyncio.Semaphore(2)


async def convert(data: bytes, name: str) -> bytes | None:
    """The file with the effect as MP3, or None when ffmpeg can't read it."""
    handle, path = tempfile.mkstemp(prefix="vantiq-fx-")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        # Only this file: a playlist inside an upload must not make ffmpeg open anything else.
        process = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-protocol_whitelist", "file,pipe", "-t", str(MAX_SECONDS), "-i", path, "-vn", *chain(name), "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1",
                                                       stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(process.communicate(), 120)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            process.kill()
            await process.wait()
            return None
        return out if process.returncode == 0 and len(out) > 500 else None
    finally:
        os.unlink(path)


class AudioCog(commands.Cog, name="Hangeffektek"):
    """Hangeffektek a zenéhez és feltöltött fájlokhoz."""

    audio = app_commands.Group(name="audio", description="Sound effects for the music or for your own file.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def apply(self, interaction: discord.Interaction, name: str, file: discord.Attachment | None) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if file is not None:
            if file.size > MAX_FILE or not (file.content_type or "").startswith(("audio/", "video/")):
                await interaction.response.send_message(TEXT(lang, "bad"), ephemeral=True)
                return
            if SLOTS.locked():
                await interaction.response.send_message(TEXT(lang, "busy"), ephemeral=True)
                return
            await interaction.response.defer()
            async with SLOTS:
                data = await convert(await file.read(), name)
            if not data or len(data) > interaction.filesize_limit:
                await interaction.followup.send(TEXT(lang, "bad"), ephemeral=True)
                return
            stem = re.sub(r"[^\w \-]", "", file.filename.rsplit(".", 1)[0])[:60] or "audio"
            await interaction.followup.send(file=discord.File(io.BytesIO(data), f"{stem} ({name}).mp3"))
            return
        music = self.bot.get_cog("Zene") if interaction.guild else None   # elsewhere only a file can get an effect
        player, problem = await music._check_voice(interaction) if music else (None, None)
        if player is None or not player.current_track:
            await interaction.response.send_message(problem or TEXT(lang, "nothing"), ephemeral=True)
            return
        await interaction.response.defer()
        await player.set_effect(name)
        with literal():
            await interaction.followup.send(TEXT(lang, "on", icon=EFFECTS[name].icon, name=NAMES[name]))

    @audio.command(name="off", description="Turn the sound effect off.")
    async def off(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        music = self.bot.get_cog("Zene")
        player, problem = await music._check_voice(interaction) if music else (None, None)
        if player is None:
            await interaction.response.send_message(problem or TEXT(lang, "nothing"), ephemeral=True)
            return
        await interaction.response.defer()
        await player.set_effect(None)
        await interaction.followup.send(TEXT(lang, "off"))


def _add(name: str) -> None:
    async def run(self: AudioCog, interaction: discord.Interaction, file: discord.Attachment | None = None) -> None:
        await self.apply(interaction, name, file)
    run.__name__, run.__qualname__ = f"fx_{name}", f"AudioCog.fx_{name}"
    described = app_commands.describe(file="Sound or video file (empty = the running song)")(run)
    AudioCog.audio.command(name=name, description=f"{NAMES[name]} effect.")(app_commands.checks.cooldown(3, 15)(described))


for _name in EFFECTS:
    _add(_name)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(AudioCog(bot))
