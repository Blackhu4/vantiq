"""Every reply in the server's language.

The cogs write their texts in Hungarian (some in English). This module translates authored text just before
it leaves the bot, so embeds, buttons, menus, forms and plain replies all follow the server's /language.

* ``bot/resources/replies.json`` holds rows of [hu, en, de, ja]; ``{0}`` or ``{name}`` marks a value.
* Text is compared line by line. A value inside a line (a member's name, a channel) is copied unchanged.
* Unknown text is never touched, and ``literal()`` switches the module off for user-written messages.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import json
import logging
import re
from pathlib import Path
from typing import Any, Iterator

import discord

from bot.core.everywhere import enter, viewer

logger = logging.getLogger("bot.replies")
FILE = Path(__file__).resolve().parent.parent / "resources" / "replies.json"
CODES = ("hu", "en", "de", "ja")

_guild: contextvars.ContextVar[int | None] = contextvars.ContextVar("vantiq_reply_guild", default=None)
_mode: contextvars.ContextVar[str] = contextvars.ContextVar("vantiq_reply_mode", default="on")

# Single words that may be translated even as a value or as a whole line of body text.
STATUS = {"BE", "KI", "Bekapcsolva", "Kikapcsolva", "BEKAPCSOLVA", "KIKAPCSOLVA", "Be", "Ki", "Igen", "Nem", "Nincs", "végleges", "korlátlan",
          "mindkettő", "tagok", "botok", "Soha", "Ismeretlen", "Korlátlan", "Megváltozott", "elküldve", "Törölve", "Normál", "Sürgős", "Alacsony", "Magas"}
UNITS = {"en": {"nap": "d", "óra": "h", "perc": "min", "mp": "s", "másodperc": "s"},
         "de": {"nap": "Tage", "óra": "Std.", "perc": "Min.", "mp": "Sek.", "másodperc": "Sek."},
         "ja": {"nap": "日", "óra": "時間", "perc": "分", "mp": "秒", "másodperc": "秒"}}
_DURATION = re.compile(r"\d[\d \u00a0]*(?:nap|óra|perc|mp|másodperc)(?: \d+ (?:nap|óra|perc|mp|másodperc))*")
_SLOT = re.compile(r"\{\w+\}")
_WRAP = re.compile(r"^([*_`~> ]*)(.*?)([*_`~ ]*)$", re.S)


class Table:
    """Exact lines and patterns that lead to one target language."""

    def __init__(self, rows: list[list[str]], lang: str) -> None:
        self.lang, self.exact, patterns = lang, {}, []
        to = CODES.index(lang)
        for row in rows:
            for source in row[:2]:   # texts are authored in Hungarian or English
                if source == row[to]:
                    continue
                if not _SLOT.search(source):
                    self.exact.setdefault(source, row[to])
                    continue
                names = _SLOT.findall(source)
                parts = _SLOT.split(source)
                literal = "".join(parts)
                regex = "(.+?)".join(re.escape(p) for p in parts)
                letters = len(re.findall(r"[^\W\d_]", literal))
                if letters < 2:
                    continue
                # "{0} people" would also match somebody's sentence: such short patterns only accept numbers and markup.
                weak = letters < 14 and not parts[0] and not re.search(r"[^\w\s.,:!?'’()\-]", literal)
                patterns.append((len(literal), parts[0][:1], re.compile(regex, re.S), names, row[to], weak))
        self.patterns: dict[str, list[tuple]] = {}
        self.loose: list[tuple] = []
        for item in sorted(patterns, key=lambda p: -p[0]):
            (self.patterns.setdefault(item[1], []) if item[1] else self.loose).append(item)
        self.line = functools.lru_cache(maxsize=4096)(self._line)

    def value(self, text: str) -> str:
        """A value inside a line: only a known phrase or a duration is translated, never a name."""
        head, core, tail = _WRAP.match(text).groups()  # type: ignore[union-attr]
        if core in self.exact and (core in STATUS or re.search(r"\W", core)):
            return head + self.exact[core] + tail
        if self.lang in UNITS and _DURATION.fullmatch(core):
            words = UNITS[self.lang]
            gap = "" if self.lang == "ja" else " "
            return head + re.sub(r"(\d) (nap|óra|perc|mp|másodperc)", lambda m: m[1] + gap + words[m[2]], core) + tail
        return text

    def _line(self, text: str, label: bool) -> str:
        core = text.strip()
        if not core:
            return text
        pad = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
        found = self.exact.get(core)
        if found is not None and (label or core in STATUS or re.search(r"[^\w-]", core)):
            return pad[0] + found + pad[1]
        for _, _, regex, names, target, weak in (*self.patterns.get(core[0], ()), *self.loose):
            match = regex.fullmatch(core)
            if match is None:
                continue
            values = match.groups()
            if weak and not all(re.fullmatch(r"[\W\d_]*|.*[`<*].*", v, re.S) for v in values):
                continue
            done = {n: self.value(v) for n, v in zip(names, values)}
            return pad[0] + _SLOT.sub(lambda m: done.get(m[0], m[0]), target) + pad[1]
        value = self.value(core)
        return pad[0] + value + pad[1] if value != core else text

    def text(self, text: str, label: bool = False) -> str:
        if text in self.exact and (label or len(text) > 25):
            return self.exact[text]
        return "\n".join(self.line(part, label) for part in text.split("\n"))


@functools.lru_cache(maxsize=1)
def _rows() -> list[list[str]]:
    try:
        return json.loads(FILE.read_text("utf-8"))
    except (OSError, ValueError):
        logger.exception("A bot válaszainak fordításai nem olvashatók")
        return []


@functools.lru_cache(maxsize=8)
def table(lang: str) -> Table:
    return Table(_rows(), lang if lang in CODES else "en")


def translate(text: Any, lang: str, label: bool = False) -> Any:
    return table(lang).text(text, label) if isinstance(text, str) and text else text


@contextlib.contextmanager
def literal(mode: str = "off") -> Iterator[None]:
    """``off``: send exactly this text. ``labels``: leave field values alone (server logs quote members)."""
    token = _mode.set(mode)
    try:
        yield
    finally:
        _mode.reset(token)


def translate_embed(embed: discord.Embed, lang: str, mode: str = "on") -> discord.Embed:
    data = embed.to_dict()
    fixed = lambda s: s.startswith(("[", "*[")) or s in STATUS or len(s) < 60 and s in table(lang).exact  # noqa: E731
    body = lambda s: translate(s, lang) if mode == "on" or fixed(s) else s  # noqa: E731
    name = lambda s, size: translate(s, lang, True)[:size]  # noqa: E731
    if data.get("title"):
        data["title"] = name(data["title"], 256)
    if data.get("description"):
        data["description"] = translate(data["description"], lang)[:4096]
    if data.get("footer", {}).get("text"):
        data["footer"] = {**data["footer"], "text": name(data["footer"]["text"], 2048)}
    if data.get("fields"):
        data["fields"] = [{**f, "name": name(f["name"], 256), "value": body(f["value"])[:1024]} for f in data["fields"]]
    return discord.Embed.from_dict(data)


def _attribute(item: Any, key: str, lang: str, size: int) -> None:
    current = getattr(item, key, None)
    if not isinstance(current, str) or not current:
        return
    try:
        # The same view can be sent again in another language: always start from the authored text.
        known = item.__dict__.setdefault("_vantiq_source", {}) if hasattr(item, "__dict__") else {}
        source, last = known.get(key, (current, current))
        if last != current:   # the cog changed the label since
            source = current
        new = translate(source, lang, True)[:size]
        known[key] = (source, new)
        if new != current:
            setattr(item, key, new)
    except (AttributeError, TypeError, ValueError):
        pass


def translate_view(view: Any, lang: str) -> Any:
    items = view.walk_children() if hasattr(view, "walk_children") else getattr(view, "children", ())
    for item in items:
        _attribute(item, "label", lang, 45 if isinstance(item, discord.ui.TextInput) else 80)
        _attribute(item, "placeholder", lang, 100 if isinstance(item, discord.ui.TextInput) else 150)
        for option in getattr(item, "options", None) or ():
            if isinstance(option, discord.SelectOption):
                option.label = translate(option.label, lang, True)[:100]
                if option.description:
                    option.description = translate(option.description, lang, True)[:100]
        inner = getattr(item, "item", None)   # DynamicItem
        if inner is not None:
            _attribute(inner, "label", lang, 80)
    if isinstance(view, discord.ui.Modal):
        _attribute(view, "title", lang, 45)
    return view


def _content(text: Any, lang: str, mode: str) -> Any:
    return translate(text, lang) if mode == "on" and isinstance(text, str) else text


async def _language(client: Any, guild_id: int | None, channel_id: int | None = None) -> str | None:
    db = getattr(client, "db", None)
    if db is None:
        return None
    if not guild_id:
        return viewer.get()
    try:
        lang = await (db.get_language(guild_id, channel_id) if channel_id else db.get_language(guild_id))
        return lang if lang in CODES else "en"
    except Exception:  # noqa: BLE001 - a reply must go out even when the language can't be read
        return None


async def _prepare(client: Any, guild_id: int | None, args: tuple, kwargs: dict[str, Any], channel_id: int | None = None) -> tuple[tuple, dict[str, Any]]:
    mode = _mode.get()
    if mode == "off":
        return args, kwargs
    lang = await _language(client, guild_id, channel_id)
    if lang is None:
        return args, kwargs
    try:
        kwargs = dict(kwargs)
        if args:
            args = (_content(args[0], lang, mode), *args[1:])
        if "content" in kwargs:
            kwargs["content"] = _content(kwargs["content"], lang, mode)
        if isinstance(kwargs.get("embed"), discord.Embed):
            kwargs["embed"] = translate_embed(kwargs["embed"], lang, mode)
        if isinstance(kwargs.get("embeds"), (list, tuple)):
            kwargs["embeds"] = [translate_embed(e, lang, mode) for e in kwargs["embeds"]]
        if isinstance(kwargs.get("view"), discord.ui.view.BaseView if hasattr(discord.ui.view, "BaseView") else discord.ui.View):
            translate_view(kwargs["view"], lang)
    except Exception:  # noqa: BLE001
        logger.exception("A válasz fordítása sikertelen, az eredeti szöveg megy ki")
    return args, kwargs


def _wrap(owner: type, name: str, find: Any, skip: int = 0) -> None:
    original = getattr(owner, name)
    if getattr(original, "_vantiq_reply", False):
        return

    @functools.wraps(original)
    async def call(self: Any, *args: Any, **kwargs: Any) -> Any:
        client, guild_id, *channel = find(self)
        lead, rest = args[:skip], args[skip:]
        rest, kwargs = await _prepare(client, guild_id, rest, kwargs, *channel)
        # Nested calls (Message.reply → channel.send) must not translate the finished text again.
        with literal():
            return await original(self, *lead, *rest, **kwargs)

    call._vantiq_reply = True  # type: ignore[attr-defined]
    setattr(owner, name, call)


def _client(state: Any) -> Any:
    getter = getattr(state, "_get_client", None)
    return getter() if callable(getter) else None


def _of_channel(self: Any) -> tuple[Any, int | None, int | None]:
    guild = getattr(self, "guild", None)
    place = getattr(self, "channel", None) or self   # a message, or the channel itself; a thread speaks like its channel
    return _client(getattr(self, "_state", None)), getattr(guild, "id", None) or _guild.get(), channel_of(place)


def channel_of(place: Any) -> int | None:
    found = getattr(place, "parent_id", None) if isinstance(place, discord.Thread) else getattr(place, "id", None)
    return found if isinstance(found, int) else None


def _of_interaction(self: Any) -> tuple[Any, int | None]:
    return self.client, self.guild_id


def _of_response(self: Any) -> tuple[Any, int | None]:
    return self._parent.client, self._parent.guild_id


def _of_webhook(self: Any) -> tuple[Any, int | None]:
    # Only interaction follow-ups speak for the bot; a server's own webhook sends what its owner wrote.
    if self.type is not discord.WebhookType.application:
        return None, None
    return _client(getattr(self, "_state", None)), _guild.get()


def install() -> None:
    """Hook the few places where discord.py sends a message. Safe to call twice."""
    if getattr(discord.Interaction.__init__, "_vantiq_reply", False):
        return
    created = discord.Interaction.__init__

    @functools.wraps(created)
    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        created(self, *args, **kwargs)
        enter(self)   # on somebody's own account there is no server
        _guild.set(self.guild_id)   # inherited by the task that runs this command or button

    init._vantiq_reply = True  # type: ignore[attr-defined]
    discord.Interaction.__init__ = init  # type: ignore[method-assign]
    _wrap(discord.abc.Messageable, "send", _of_channel)
    _wrap(discord.PartialMessage, "edit", _of_channel)
    _wrap(discord.Message, "edit", _of_channel)
    _wrap(discord.InteractionResponse, "send_message", _of_response)
    _wrap(discord.InteractionResponse, "edit_message", _of_response)
    _wrap(discord.Interaction, "edit_original_response", _of_interaction)
    _wrap(discord.Webhook, "send", _of_webhook)
    _wrap(discord.Webhook, "edit_message", _of_webhook, 1)

    modal = discord.InteractionResponse.send_modal

    @functools.wraps(modal)
    async def send_modal(self: Any, form: Any, /) -> Any:
        client, guild_id = _of_response(self)
        lang = await _language(client, guild_id)
        if lang and _mode.get() != "off":
            translate_view(form, lang)
        return await modal(self, form)

    discord.InteractionResponse.send_modal = send_modal  # type: ignore[method-assign]
