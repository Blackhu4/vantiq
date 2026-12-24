"""/text encode and decode, and /tts."""
from __future__ import annotations

import base64
import binascii
import codecs
import io
import logging
import os
import re
import tempfile
from collections.abc import Callable
from urllib.parse import quote, unquote

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services.cards import plain
from bot.services.webdata import WebError, get_json

logger = logging.getLogger("bot.texttools")
_MORSE = dict(zip("abcdefghijklmnopqrstuvwxyz0123456789.,?!/@-:()'\"=+",
                  ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- -.-- --.. ----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----. "
                  ".-.-.- --..-- ..--.. -.-.-- -..-. .--.-. -....- ---... -.--. -.--.- .----. .-..-. -...- .-.-.".split(), strict=True))
_FROM_MORSE = {v: k for k, v in _MORSE.items()}


def _b64(text: str) -> str:
    clean = re.sub(r"\s", "", text).replace("-", "+").replace("_", "/")
    return base64.b64decode(clean + "=" * (-len(clean) % 4), validate=True).decode("utf-8")


def _b32(text: str) -> str:
    clean = re.sub(r"[\s=]", "", text).upper()
    return base64.b32decode(clean + "=" * (-len(clean) % 8)).decode("utf-8")


def _binary(text: str) -> str:
    bits = re.sub(r"\s", "", text)
    if not bits or len(bits) % 8 or set(bits) - {"0", "1"}:
        raise ValueError
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)).decode("utf-8")


def _morse(text: str) -> str:
    words = re.split(r"\s*/\s*|\s{3,}", text.strip().replace("·", ".").replace("−", "-"))
    return " ".join("".join(_FROM_MORSE[c] for c in word.split()) for word in words)


# name: (encode, decode)
CODES: dict[str, tuple[Callable[[str], str], Callable[[str], str]]] = {
    "base64": (lambda t: base64.b64encode(t.encode()).decode(), _b64),
    "base32": (lambda t: base64.b32encode(t.encode()).decode(), _b32),
    "hex": (lambda t: t.encode().hex(" "), lambda t: bytes.fromhex(re.sub(r"0x|[\s:]", "", t)).decode("utf-8")),
    "binary": (lambda t: " ".join(f"{b:08b}" for b in t.encode()), _binary),
    "url": (lambda t: quote(t, safe=""), lambda t: unquote(t, errors="strict")),
    "rot13": (lambda t: codecs.encode(t, "rot13"), lambda t: codecs.decode(t, "rot13")),
    "morse": (lambda t: " / ".join(" ".join(_MORSE[c] for c in word if c in _MORSE) for word in t.lower().split()), _morse),
    "reverse": (lambda t: t[::-1], lambda t: t[::-1]),
}
CHOICES = [app_commands.Choice(name=n, value=n) for n in CODES]
VOICES = {"hu": "Magyar", "en": "English", "de": "Deutsch", "ja": "日本語", "es": "Español", "fr": "Français", "it": "Italiano", "pl": "Polski", "ro": "Română", "sk": "Slovenčina", "cs": "Čeština", "ru": "Русский", "uk": "Українська", "ko": "한국어"}
TEXT = speaker({
    "bad": ("This isn't valid {f}.", "Ez nem érvényes {f}.", "Das ist kein gültiges {f}.", "正しい {f} ではありません。"),
    "novoice": ("Join a voice channel first, or leave `voice` off to get a file.", "Előbb lépj be egy hangcsatornába, vagy hagyd ki a `voice` opciót, és fájlt kapsz.",
                "Gehe zuerst in einen Sprachkanal, oder lass `voice` weg, dann bekommst du eine Datei.", "先にボイスチャンネルに入るか、`voice` をオフにするとファイルで受け取れます。"),
    "busy": ("Music is playing right now. Here is the file instead.", "Most zene szól, ezért itt van fájlként.", "Gerade läuft Musik, daher hier als Datei.", "音楽の再生中のため、ファイルで送ります。"),
    "said": ("🔊 {text}", "🔊 {text}", "🔊 {text}", "🔊 {text}"),
})


def pieces(text: str, size: int = 190) -> list[str]:
    """Parts that end at a sentence or a word."""
    out, rest = [], " ".join(text.split())
    while rest:
        if len(rest) <= size:
            out.append(rest)
            break
        cut = max(rest.rfind(mark, 0, size) + 1 for mark in ".!?,;:。、")
        cut = cut if cut > size // 2 else rest.rfind(" ", 0, size) if " " in rest[:size] else size
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [p for p in out if p]


class TextToolsCog(commands.Cog, name="Szöveg eszközök"):
    """Kódolás, dekódolás és felolvasás."""

    text = app_commands.Group(name="text", description="Encode and decode text: base64, hex, binary, morse and more.")

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def answer(self, interaction: discord.Interaction, kind: str, text: str, decode: bool) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        try:
            out = CODES[kind][decode](text)
            if not out.strip():
                raise ValueError
        except (ValueError, KeyError, binascii.Error, UnicodeError):
            await interaction.response.send_message("❌ " + TEXT(lang, "bad", f=kind), ephemeral=True)
            return
        with literal():
            if len(out) > 1900:
                await interaction.response.send_message(file=discord.File(io.BytesIO(out.encode()), f"{kind}.txt"))
            else:
                await interaction.response.send_message(f"**{kind}**\n```\n{out.replace('```', '`​``')}\n```", allowed_mentions=discord.AllowedMentions.none())

    @text.command(name="encode", description="Turn text into base64, hex, morse…")
    @app_commands.describe(format="Which code?", text="Your text")
    @app_commands.choices(format=CHOICES)
    async def encode(self, interaction: discord.Interaction, format: app_commands.Choice[str], text: app_commands.Range[str, 1, 3000]) -> None:
        await self.answer(interaction, format.value, text, False)

    @text.command(name="decode", description="Read base64, hex, morse… as normal text.")
    @app_commands.describe(format="Which code?", text="The encoded text")
    @app_commands.choices(format=CHOICES)
    async def decode(self, interaction: discord.Interaction, format: app_commands.Choice[str], text: app_commands.Range[str, 1, 4000]) -> None:
        await self.answer(interaction, format.value, text, True)

    async def speech(self, text: str, voice: str) -> bytes:
        parts = [await get_json(self.bot.session, "https://translate.google.com/translate_tts", params={"ie": "UTF-8", "client": "tw-ob", "tl": voice, "q": part}, keep=300, body=False) for part in pieces(text)]
        if not all(p[:3] == b"ID3" or p[:1] == b"\xff" for p in parts):
            raise WebError("down")
        return b"".join(parts)

    @app_commands.command(name="tts", description="Read a text aloud, as a file or in your voice channel.")
    @app_commands.describe(text="What should be said?", language="Language of the voice (empty = the server's language)", voice="Say it in your voice channel")
    @app_commands.choices(language=[app_commands.Choice(name=n, value=v) for v, n in VOICES.items()])
    @app_commands.checks.cooldown(3, 20)
    @app_commands.guild_only()
    async def tts(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 500], language: app_commands.Choice[str] | None = None, voice: bool = False) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        where = getattr(getattr(interaction.user, "voice", None), "channel", None)
        if voice and where is None:
            await interaction.response.send_message(TEXT(lang, "novoice"), ephemeral=True)
            return
        await interaction.response.defer()
        words = plain(text, interaction.guild)
        data = await self.speech(words, language.value if language else lang)
        note = None
        if voice:
            if await self.say(interaction, where, data):
                with literal():
                    await interaction.followup.send(TEXT(lang, "said", text=words[:1800]), allowed_mentions=discord.AllowedMentions.none())
                return
            note = TEXT(lang, "busy")
        await interaction.followup.send(content=note, file=discord.File(io.BytesIO(data), "tts.mp3"))

    async def say(self, interaction: discord.Interaction, channel: discord.VoiceChannel, data: bytes) -> bool:
        """Play it with the music player's connection. False when music is on."""
        music = self.bot.get_cog("Zene")
        if music is None or not channel.permissions_for(interaction.guild.me).speak:
            return False
        player = music.get_player(interaction.guild_id)
        if player.is_playing or player.is_paused or player.current_track:
            return False
        await player.connect(channel)
        client = player.voice_client
        if client is None or client.is_playing():
            return False
        handle, path = tempfile.mkstemp(suffix=".mp3", prefix="vantiq-tts-")
        with os.fdopen(handle, "wb") as file:
            file.write(data)

        def done(_error: Exception | None) -> None:
            try:
                os.unlink(path)
            except OSError:
                pass
            self.bot.loop.call_soon_threadsafe(player.start_inactivity_timer, "tts")
        player.cancel_inactivity_timer("tts")
        client.play(discord.FFmpegPCMAudio(path), after=done)
        return True


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(TextToolsCog(bot))
