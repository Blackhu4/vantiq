"""
Csatorna játékok: számolós csatorna és magyar szólánc.

Számolás
* A tagok sorban írják a számokat (1, 2, 3 …). A bot ✅-tal jelzi a jót; a hibát ❌-tal, és (ha be van kapcsolva)
  elölről indítja 1-től. Egy tag nem számolhat kétszer egymás után (kikapcsolható).
* „Hol tartunk”: beállítható az utolsó helyes szám - így egy másik botról is át lehet állni, vagy egy
  elrontott menetet vissza lehet állítani. A bot ilyenkor kiírja a csatornába, mi a következő szám.
* Ha valaki törli az utolsó helyes számát (hogy összezavarja a többieket), a bot kiírja, mi volt és mi jön.
* Rekord, összes helyes szám és hibák száma.

Szólánc (csak magyar szavak)
* A következő szónak az előző szó utolsó betűjével kell kezdődnie. A magyar kettős és hármas betűket betűként
  kezeli (cs, dz, dzs, gy, ly, ny, sz, ty, zs): a „kosz” után „sz”-szel kell kezdeni.
* Csak a magyar szótárban szereplő szótári alak fogadható el (Magyar Ispell, ~70 000 szó), alapból a
  tulajdonnevekkel együtt (~13 000: országok, városok, folyók, keresztnevek - kikapcsolható), plusz
  felvett saját szavak. Egy szó egy láncban csak egyszer szerepelhet (kikapcsolható).
* Alapból az ékezetes és ékezet nélküli betű egyenlő (a = á, o = ó, ö = ő …) - kikapcsolható.
* A hibás szót a bot törli, és pár másodpercre kiírja, mi volt a gond; kérésre a hiba újraindítja a láncot.
* Beállítható az utolsó szó („innen folytatjuk”), vagy üresen hagyva új lánc indul.

Beállítás: /channelgame.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

from bot.core.bot import CommunityBot

logger = logging.getLogger("bot.games")

COG_NAME = "Csatorna játékok"
WORDS_FILE = Path(__file__).resolve().parent.parent / "resources" / "hu_words.txt.gz"
NAMES_FILE = Path(__file__).resolve().parent.parent / "resources" / "hu_names.txt.gz"   # countries, cities, rivers, first names
NUMBER_RE = re.compile(r"^(\d{1,12})(?:\s|$)")
WORD_RE = re.compile(r"^[a-záéíóöőúüű]{2,40}$")
DIGRAPHS = ("dzs", "cs", "dz", "gy", "ly", "ny", "sz", "ty", "zs")   # longest first
ACCENTS = str.maketrans("áéíóúőű", "aeiouöü")
NOTICE_SECONDS = 8
CONFIG_TTL = 20


def _t(lang: str, hu: str, en: str) -> str:
    return hu if lang == "hu" else en


# ----------------------------------------------------------------------------- Hungarian letters
def first_letter(word: str) -> str:
    for d in DIGRAPHS:
        if word.startswith(d):
            return d
    return word[:1]


def last_letter(word: str) -> str:
    for d in DIGRAPHS:
        if word.endswith(d) and len(word) > len(d):
            return d
    return word[-1:]


def same_letter(a: str, b: str, merge_accents: bool) -> bool:
    return a.translate(ACCENTS) == b.translate(ACCENTS) if merge_accents else a == b


def normalize_word(text: str) -> str | None:
    """Message → one lower-case word, or None if it is not a single word of letters."""
    word = (text or "").strip().lower().strip(".!?,;:")
    return word if WORD_RE.match(word) else None


_LISTS: dict[Path, frozenset[str]] = {}


def _load(path: Path) -> frozenset[str]:
    if path not in _LISTS:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                _LISTS[path] = frozenset(w for w in fh.read().split("\n") if w)
        except OSError:
            logger.exception("A magyar szólista nem olvasható: %s", path)
            _LISTS[path] = frozenset()
        logger.info("Magyar szólista betöltve (%s): %d szó", path.name, len(_LISTS[path]))
    return _LISTS[path]


def hungarian_words() -> frozenset[str]:
    """Common words in base form (~70 000)."""
    return _load(WORDS_FILE)


def hungarian_names() -> frozenset[str]:
    """Proper nouns, lower-cased (~13 000): Nílus, Románia, Budapest, Bence …"""
    return _load(NAMES_FILE)


def custom_words(cfg: dict[str, Any]) -> set[str]:
    try:
        return {w for w in (normalize_word(str(x)) for x in json.loads(cfg.get("custom_words") or "[]")) if w}
    except (TypeError, ValueError):
        return set()


def is_known_word(word: str, cfg: dict[str, Any]) -> bool:
    if word in hungarian_words() or word in custom_words(cfg):
        return True
    return bool(cfg.get("allow_names", 1)) and word in hungarian_names()


class ChannelGamesCog(commands.Cog, name=COG_NAME):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._locks: dict[tuple[str, int], asyncio.Lock] = defaultdict(asyncio.Lock)
        self._cache: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}

    async def cog_load(self) -> None:
        # load the 70k words off the event loop, so the first word-chain message is instant
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, hungarian_words)
        loop.run_in_executor(None, hungarian_names)

    # ---------------------------------------------------------------- config cache
    async def _cfg(self, kind: str, guild_id: int) -> dict[str, Any]:
        hit = self._cache.get((kind, guild_id))
        if hit and time.monotonic() - hit[0] < CONFIG_TTL:
            return hit[1]
        getter = self.bot.db.get_counting_settings if kind == "count" else self.bot.db.get_wordchain_settings
        cfg = await getter(guild_id)
        self._cache[(kind, guild_id)] = (time.monotonic(), cfg)
        return cfg

    async def _save(self, kind: str, guild_id: int, **values: Any) -> None:
        if kind == "count":
            await self.bot.db.update_counting_settings(guild_id, **values)
        else:
            await self.bot.db.update_wordchain_settings(guild_id, **values)
        hit = self._cache.get((kind, guild_id))
        if hit:
            hit[1].update(values)

    def invalidate(self, guild_id: int) -> None:
        self._cache.pop(("count", guild_id), None)
        self._cache.pop(("chain", guild_id), None)

    @staticmethod
    async def _react(message: discord.Message, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            pass

    @staticmethod
    async def _notice(channel: Any, text: str, *, delete_after: float | None = NOTICE_SECONDS) -> None:
        try:
            await channel.send(text, delete_after=delete_after, allowed_mentions=discord.AllowedMentions(users=True))
        except discord.HTTPException:
            pass

    @staticmethod
    async def _delete(message: discord.Message) -> None:
        try:
            await message.delete()
        except discord.HTTPException:
            pass

    # ---------------------------------------------------------------- dispatch
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        guild = message.guild
        if guild is None or message.webhook_id or getattr(message.author, "bot", False):
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        count = await self._cfg("count", guild.id)
        if count.get("enabled") and count.get("channel_id") and message.channel.id == int(count["channel_id"]):
            async with self._locks[("count", guild.id)]:
                await self.handle_count(message)
            return
        chain = await self._cfg("chain", guild.id)
        if chain.get("enabled") and chain.get("channel_id") and message.channel.id == int(chain["channel_id"]):
            async with self._locks[("chain", guild.id)]:
                await self.handle_word(message)

    # ---------------------------------------------------------------- counting
    async def handle_count(self, message: discord.Message) -> None:
        guild = message.guild
        cfg = await self._cfg("count", guild.id)
        lang = await self.bot.db.get_language(guild.id)
        m = NUMBER_RE.match((message.content or "").strip())
        if not m:
            if cfg.get("numbers_only"):
                await self._delete(message)
            return
        number, current = int(m.group(1)), int(cfg.get("current") or 0)
        expected = current + 1
        twice = bool(cfg.get("no_double") and cfg.get("last_user_id") == message.author.id)
        if number == expected and not twice:
            old_high = int(cfg.get("high_score") or 0)
            await self._save("count", guild.id, current=number, last_user_id=message.author.id,
                             last_message_id=message.id, total=int(cfg.get("total") or 0) + 1,
                             high_score=max(old_high, number))
            emoji = "💯" if number % 100 == 0 else ("🏆" if old_high >= 10 and number == old_high + 1 else "✅")
            await self._react(message, emoji)
            return
        reason = (_t(lang, "nem számolhatsz kétszer egymás után", "you can't count twice in a row") if twice
                  else _t(lang, f"a következő szám **{expected}** lett volna", f"the next number was **{expected}**"))
        if cfg.get("reset_on_fail"):
            await self._react(message, "❌")
            await self._save("count", guild.id, current=0, last_user_id=None, last_message_id=None,
                             fails=int(cfg.get("fails") or 0) + 1)
            record = int(cfg.get("high_score") or 0)
            await self._notice(message.channel, _t(
                lang, f"❌ {message.author.mention} elrontotta - {reason}! **{current}**-ig jutottatok.\n"
                      f"🔁 Újra kezdjük: a következő szám **1**. (Rekord: **{record}**)",
                f"❌ {message.author.mention} ruined it at **{current}** - {reason}!\n"
                f"🔁 Starting over: the next number is **1**. (Record: **{record}**)"), delete_after=None)
        else:
            await self._delete(message)
            await self._save("count", guild.id, fails=int(cfg.get("fails") or 0) + 1)
            await self._notice(message.channel, _t(
                lang, f"⚠️ {message.author.mention}, {reason}. A következő szám: **{expected}**",
                f"⚠️ {message.author.mention}, {reason}. The next number: **{expected}**"))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        """Someone deleted the last correct number: tell the channel where we are."""
        if payload.guild_id is None:
            return
        cfg = await self._cfg("count", payload.guild_id)
        if not cfg.get("enabled") or payload.message_id != cfg.get("last_message_id"):
            return
        guild = self.bot.get_guild(payload.guild_id)
        channel = guild.get_channel(payload.channel_id) if guild else None
        if channel is None:
            return
        lang = await self.bot.db.get_language(payload.guild_id)
        current = int(cfg.get("current") or 0)
        await self._save("count", payload.guild_id, last_message_id=None)
        who = f"<@{cfg['last_user_id']}>" if cfg.get("last_user_id") else _t(lang, "Valaki", "Someone")
        await self._notice(channel, _t(lang, f"🗑️ {who} törölte a számát (**{current}**). A következő szám: **{current + 1}**",
                                       f"🗑️ {who} deleted their number (**{current}**). The next number: **{current + 1}**"),
                           delete_after=None)

    # ---------------------------------------------------------------- word chain
    async def handle_word(self, message: discord.Message) -> None:
        guild = message.guild
        cfg = await self._cfg("chain", guild.id)
        lang = await self.bot.db.get_language(guild.id)
        word = normalize_word(message.content)
        last = cfg.get("last_word")
        merge = bool(cfg.get("merge_accents"))
        problem: str | None = None
        if word is None:
            problem = _t(lang, "egyetlen szót írj, csak betűkkel", "write a single word, letters only")
        elif cfg.get("no_double") and cfg.get("last_user_id") == message.author.id:
            problem = _t(lang, "nem írhatsz kétszer egymás után - várd meg a következőt", "you can't go twice in a row")
        elif last and not same_letter(first_letter(word), last_letter(last), merge):
            problem = _t(lang, f"a(z) „{last}” után **{last_letter(last).upper()}** betűvel kezdődő szó kell",
                         f"after “{last}” the word must start with **{last_letter(last).upper()}**")
        elif not is_known_word(word, cfg):
            if word in hungarian_names():
                problem = _t(lang, f"a(z) „{word}” tulajdonnév, ezeket ezen a szerveren nem lehet használni",
                             f"“{word}” is a proper noun, and those are turned off on this server")
            else:
                problem = _t(lang, f"a(z) „{word}” nincs a magyar szótárban (szótári alakot írj, pl. „alma”, nem „almák”)",
                             f"“{word}” is not in the Hungarian dictionary (use the base form)")
        elif cfg.get("no_repeat") and await self.bot.db.wordchain_word_used(guild.id, word):
            problem = _t(lang, f"a(z) „{word}” már volt ebben a láncban", f"“{word}” was already used in this chain")
        if problem is None:
            length = int(cfg.get("chain_length") or 0) + 1
            await self._save("chain", guild.id, last_word=word, last_user_id=message.author.id, last_message_id=message.id,
                             chain_length=length, record=max(int(cfg.get("record") or 0), length))
            await self.bot.db.wordchain_add_used(guild.id, word)
            await self._react(message, "💯" if length % 100 == 0 else "✅")
            return
        if cfg.get("reset_on_fail") and last:
            await self._react(message, "❌")
            await self._save("chain", guild.id, last_word=None, last_user_id=None, last_message_id=None, chain_length=0)
            await self.bot.db.wordchain_clear_used(guild.id)
            await self._notice(message.channel, _t(
                lang, f"❌ {message.author.mention}: {problem}.\n🔁 A lánc **{cfg.get('chain_length') or 0}** szónál "
                      "megszakadt - új lánc indul, bármilyen szóval lehet kezdeni!",
                f"❌ {message.author.mention}: {problem}.\n🔁 The chain broke at **{cfg.get('chain_length') or 0}** words "
                "- a new chain starts, any word is fine!"), delete_after=None)
            return
        await self._delete(message)
        hint = ""
        if last:
            hint = _t(lang, f" A következő szó **{last_letter(last).upper()}** betűvel kezdődik.",
                      f" The next word starts with **{last_letter(last).upper()}**.")
        await self._notice(message.channel, f"⚠️ {message.author.mention}: {problem}.{hint}")

    # ---------------------------------------------------------------- setup
    async def after_save(self, guild: discord.Guild, kind: str, old: dict[str, Any]) -> None:
        """The settings changed: when 'where we are' changed, tell the channel."""
        self.invalidate(guild.id)
        cfg = await self._cfg(kind, guild.id)
        channel = guild.get_channel(int(cfg["channel_id"])) if cfg.get("channel_id") else None
        lang = await self.bot.db.get_language(guild.id)
        if kind == "count":
            if int(cfg.get("current") or 0) == int(old.get("current") or 0):
                return
            n = int(cfg.get("current") or 0)
            await self._save("count", guild.id, last_user_id=None, last_message_id=None,
                             high_score=max(n, int(cfg.get("high_score") or 0)))
            if channel and cfg.get("enabled"):
                await self._notice(channel, _t(lang, f"🔢 A számolást átállították. Az utolsó szám: **{n}**, a következő: **{n + 1}**.",
                                               f"🔢 The count was set by an admin: we're at **{n}**, the next number is **{n + 1}**."),
                                   delete_after=None)
            return
        if (cfg.get("last_word") or None) == (old.get("last_word") or None):
            return
        word = cfg.get("last_word")
        await self._save("chain", guild.id, last_user_id=None, last_message_id=None)
        if word:
            await self.bot.db.wordchain_add_used(guild.id, word)
            text = _t(lang, f"🔤 A szóláncot átállították. Utolsó szó: **{word}** - a következő szó **{last_letter(word).upper()}** betűvel kezdődik.",
                      f"🔤 The word chain was set by an admin. Last word: **{word}** - the next word starts with **{last_letter(word).upper()}**.")
        else:
            await self._save("chain", guild.id, chain_length=0)
            await self.bot.db.wordchain_clear_used(guild.id)
            text = _t(lang, "🔤 Új szólánc indul - bármilyen magyar szóval lehet kezdeni!",
                      "🔤 A new word chain starts - any Hungarian word is fine!")
        if channel and cfg.get("enabled"):
            await self._notice(channel, text, delete_after=None)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ChannelGamesCog(bot))
