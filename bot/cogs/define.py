"""/define - what a word means, from Wiktionary in the server's language, or from an English dictionary."""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker, web_problem
from bot.services.webdata import WebError, get_json
from config import Config

TEXT = speaker({
    "none": ("I couldn't find **{word}** in the dictionary.", "Nem találom a szótárban: **{word}**.", "**{word}** steht nicht im Wörterbuch.", "**{word}** は辞書に見つかりませんでした。"),
    "synonyms": ("Similar words", "Hasonló szavak", "Ähnliche Wörter", "類義語"), "source": ("Source: {name}", "Forrás: {name}", "Quelle: {name}", "出典：{name}"), "open": ("Open", "Megnyitás", "Öffnen", "開く"),
})
_TAG = re.compile(r"<(style|script)\b.*?</\1>|<[^>]+>", re.S)


def text(raw: str) -> str:
    return " ".join(html.unescape(_TAG.sub("", raw)).split())


def from_english(data: Any) -> tuple[list[tuple[str, list[str]]], str, list[str]]:
    """dictionaryapi.dev: ([(kind of word, definitions)], pronunciation, similar words)."""
    parts, sound, near = [], "", []
    for entry in data if isinstance(data, list) else []:
        sound = sound or str(entry.get("phonetic") or "")
        for meaning in entry.get("meanings") or []:
            rows = [str(d.get("definition") or "") + (f"\n-# “{d['example']}”" if d.get("example") else "") for d in (meaning.get("definitions") or [])[:3] if d.get("definition")]
            if rows and len(parts) < 4:
                parts.append((str(meaning.get("partOfSpeech") or ""), rows))
            near += [str(w) for w in meaning.get("synonyms") or []]
    return parts, sound, list(dict.fromkeys(near))[:8]


def from_wiktionary(data: Any) -> list[tuple[str, list[str]]]:
    """en.wiktionary.org REST: definitions grouped by the language of the word; the first language counts."""
    out = []
    for entry in next(iter(data.values()), []) if isinstance(data, dict) else []:
        rows = [t for t in (text(str(d.get("definition") or "")) for d in entry.get("definitions") or []) if t][:3]
        if rows and len(out) < 4:
            out.append((f"{entry.get('language') or ''} · {entry.get('partOfSpeech') or ''}".strip(" ·"), rows))
    return out


def from_extract(raw: str) -> list[tuple[str, list[str]]]:
    """A local Wiktionary as plain text: headings with lines below them."""
    out: list[tuple[str, list[str]]] = []
    kind = ""
    for line in raw.split("\n"):
        line = line.strip()
        head = re.fullmatch(r"=+\s*(.+?)\s*=+", line)
        if head:
            kind = head[1]
        elif len(line) > 3 and not line.startswith(("IPA", "Kiejtés", "Aussprache")):
            if not out or out[-1][0] != kind:
                if len(out) == 3:
                    break
                out.append((kind, []))
            if len(out[-1][1]) < 4:
                out[-1][1].append(line[:300])
    return out


class DefineCog(commands.Cog, name="Szótár"):
    """Szavak jelentése."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def find(self, word: str, lang: str) -> tuple[list[tuple[str, list[str]]], str, list[str], str, str]:
        """(meanings, pronunciation, similar words, source, address). WebError only when no source answered."""
        problem: WebError | None = None
        w = quote(word, safe="")
        if lang in ("hu", "de", "ja"):
            try:
                data = await get_json(self.bot.session, f"https://{lang}.wiktionary.org/w/api.php", params={"action": "query", "prop": "extracts", "explaintext": "1", "format": "json", "redirects": "1", "titles": word}, keep=3600)
                pages = ((data.get("query") or {}).get("pages") or {}).values()
                found = from_extract(str(next((p.get("extract") for p in pages if p.get("extract")), "")))
                if found:
                    return found, "", [], f"{lang}.wiktionary.org", f"https://{lang}.wiktionary.org/wiki/{w}"
            except WebError as exc:
                problem = exc if exc.kind != "missing" else None
        for url, name, link in ((f"https://api.dictionaryapi.dev/api/v2/entries/en/{w}", "dictionaryapi.dev", f"https://en.wiktionary.org/wiki/{w}"), (f"https://en.wiktionary.org/api/rest_v1/page/definition/{w}", "en.wiktionary.org", f"https://en.wiktionary.org/wiki/{w}")):
            try:
                data = await get_json(self.bot.session, url, keep=3600)
            except WebError as exc:
                problem = problem or (exc if exc.kind != "missing" else None)
                continue
            parts, sound, near = from_english(data) if name.startswith("dictionary") else (from_wiktionary(data), "", [])
            if parts:
                return parts, sound, near, name, link
        if problem:
            raise problem
        return [], "", [], "", ""

    @app_commands.command(name="define", description="What does a word mean?")
    @app_commands.describe(word="One word or a short expression")
    async def define(self, interaction: discord.Interaction, word: app_commands.Range[str, 1, 60]) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        await interaction.response.defer()
        word = " ".join(word.split())
        safe = discord.utils.escape_markdown(word)
        try:
            parts, sound, near, name, link = await self.find(word if lang == "de" else word.lower(), lang)
        except WebError as exc:
            await interaction.followup.send(web_problem(lang, exc.kind))
            return
        with literal():
            if not parts:
                await interaction.followup.send(TEXT(lang, "none", word=safe), allowed_mentions=discord.AllowedMentions.none())
                return
            body = "\n\n".join((f"**{kind}**\n" if kind else "") + "\n".join(f"{n}. {row}" for n, row in enumerate(rows, 1)) for kind, rows in parts)
            card = discord.Embed(title=word, url=link, description=(f"{sound}\n\n" if sound else "") + body[:3500], color=Config.COLOR_PRIMARY)
            if near:
                card.add_field(name=TEXT(lang, "synonyms"), value=", ".join(near)[:1000])
            card.set_footer(text=TEXT(lang, "source", name=name))
            await interaction.followup.send(embed=card)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(DefineCog(bot))
