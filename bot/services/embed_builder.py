"""
Embed készítő (Discohook-szerű) - az üzenet ellenőrzése és elküldése.

Formátum (Discohook-kompatibilis, így onnan JSON-ként át is lehet hozni):
    {"content": "...", "username": "...", "avatar_url": "...",
     "embeds": [{"title", "description", "url", "color": 0x5865F2, "timestamp": ISO|None,
                 "author": {"name", "url", "icon_url"}, "footer": {"text", "icon_url"},
                 "image": {"url"}, "thumbnail": {"url"}, "fields": [{"name", "value", "inline"}]}],
     "buttons": [{"label", "url", "emoji"}]}           # link gombok - csak a bottal küldve

Küldés: a bottal egy csatornába, vagy webhookkal (a webhooknak ehhez a szerverhez kell tartoznia - így a
botot nem lehet más szerverek spamelésére használni). Meglévő üzenet szerkesztése üzenet linkkel.
A webhook tokenje soha nem kerül a naplóba.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

import aiohttp
import discord

from bot.core.reply_language import literal

LIMITS = {"content": 2000, "embeds": 10, "title": 256, "description": 4096, "fields": 25, "field_name": 256,
          "field_value": 1024, "footer": 2048, "author": 256, "total": 6000, "buttons": 5, "button_label": 80,
          "username": 80, "url": 2048}
MESSAGE_LINK = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d{15,22})/(\d{15,22})/(\d{15,22})/?$")
SEND_WINDOW, SEND_MAX = 60.0, 12          # per guild: 12 sends a minute is plenty for a human
_sends: dict[int, deque[float]] = defaultdict(deque)


class EmbedError(Exception):
    """User-facing error (Hungarian source text)."""


def _text(value: Any, limit: int, what: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise EmbedError(f"{what}: szöveg kell.")
    if len(value) > limit:
        raise EmbedError(f"{what} túl hosszú ({len(value)}/{limit} karakter).")
    return value


def _url(value: Any, what: str, *, allow_discord: bool = False) -> str | None:
    value = _text(value, LIMITS["url"], what).strip()
    if not value:
        return None
    if not (value.startswith(("https://", "http://")) or (allow_discord and value.startswith("discord://"))):
        raise EmbedError(f"{what}: https:// kezdetű link kell.")
    if any(c.isspace() for c in value):
        raise EmbedError(f"{what}: a link nem tartalmazhat szóközt.")
    return value


def _color(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        return int(value.lstrip("#"), 16)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 0xFFFFFF:
        return value
    raise EmbedError("Érvénytelen embed szín.")


def build_embed(data: Any, n: int) -> tuple[discord.Embed, int]:
    """One embed dict → discord.Embed and its character count (Discord's 6000 total limit)."""
    if not isinstance(data, dict):
        raise EmbedError("Érvénytelen embed.")
    w = f"{n}. embed"
    title = _text(data.get("title"), LIMITS["title"], f"{w} címe")
    desc = _text(data.get("description"), LIMITS["description"], f"{w} leírása")
    embed = discord.Embed(title=title or None, description=desc or None,
                          url=_url(data.get("url"), f"{w} címének linkje"), color=_color(data.get("color")))
    chars = len(title) + len(desc)
    author = data.get("author") or {}
    if isinstance(author, dict) and (author.get("name") or "").strip():
        name = _text(author.get("name"), LIMITS["author"], f"{w} szerzője")
        embed.set_author(name=name, url=_url(author.get("url"), f"{w} szerzőjének linkje"),
                         icon_url=_url(author.get("icon_url"), f"{w} szerzőjének ikonja"))
        chars += len(name)
    footer = data.get("footer") or {}
    if isinstance(footer, dict) and (footer.get("text") or "").strip():
        text = _text(footer.get("text"), LIMITS["footer"], f"{w} lábléce")
        embed.set_footer(text=text, icon_url=_url(footer.get("icon_url"), f"{w} láblécének ikonja"))
        chars += len(text)
    image = _url((data.get("image") or {}).get("url") if isinstance(data.get("image"), dict) else None, f"{w} képe")
    thumb = _url((data.get("thumbnail") or {}).get("url") if isinstance(data.get("thumbnail"), dict) else None,
                 f"{w} kis képe")
    if image:
        embed.set_image(url=image)
    if thumb:
        embed.set_thumbnail(url=thumb)
    fields = data.get("fields") or []
    if not isinstance(fields, list) or len(fields) > LIMITS["fields"]:
        raise EmbedError(f"{w}: legfeljebb {LIMITS['fields']} mező lehet.")
    for i, f in enumerate(fields, 1):
        if not isinstance(f, dict):
            raise EmbedError(f"{w}: érvénytelen mező.")
        name = _text(f.get("name"), LIMITS["field_name"], f"{w} {i}. mezőjének neve").strip()
        value = _text(f.get("value"), LIMITS["field_value"], f"{w} {i}. mezőjének értéke").strip()
        if not name or not value:
            raise EmbedError(f"{w} {i}. mezőjének neve és értéke sem lehet üres.")
        embed.add_field(name=name, value=value, inline=f.get("inline") is True)
        chars += len(name) + len(value)
    ts = data.get("timestamp")
    if ts:
        try:
            embed.timestamp = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError as exc:
            raise EmbedError(f"{w}: érvénytelen időbélyeg.") from exc
        if embed.timestamp.tzinfo is None:
            embed.timestamp = embed.timestamp.replace(tzinfo=timezone.utc)
    if not (title or desc or embed.fields or image or thumb or embed.author or embed.footer):
        raise EmbedError(f"A(z) {w} üres - írj bele valamit, vagy töröld.")
    return embed, chars


def build_message(payload: Any) -> dict[str, Any]:
    """Validate the whole message. Returns kwargs-ready parts; raises EmbedError."""
    if not isinstance(payload, dict):
        raise EmbedError("Érvénytelen üzenet.")
    content = _text(payload.get("content"), LIMITS["content"], "Az üzenet szövege")
    raw = payload.get("embeds") or []
    if not isinstance(raw, list) or len(raw) > LIMITS["embeds"]:
        raise EmbedError(f"Legfeljebb {LIMITS['embeds']} embed lehet egy üzenetben.")
    embeds, total = [], 0
    for i, data in enumerate(raw, 1):
        embed, chars = build_embed(data, i)
        embeds.append(embed)
        total += chars
    if total > LIMITS["total"]:
        raise EmbedError(f"Az embedek együtt legfeljebb {LIMITS['total']} karakteresek lehetnek (most {total}).")
    if not content.strip() and not embeds:
        raise EmbedError("Az üzenet üres - írj szöveget vagy adj hozzá egy embedet.")
    username = _text(payload.get("username"), LIMITS["username"], "A webhook neve").strip()
    if username and re.search(r"discord|clyde", username, re.I):
        raise EmbedError("A webhook neve nem tartalmazhatja a „discord” vagy „clyde” szót.")
    buttons = payload.get("buttons") or []
    if not isinstance(buttons, list) or len(buttons) > LIMITS["buttons"]:
        raise EmbedError(f"Legfeljebb {LIMITS['buttons']} link gomb lehet.")
    clean_buttons = []
    for i, b in enumerate(buttons, 1):
        if not isinstance(b, dict):
            raise EmbedError("Érvénytelen gomb.")
        label = _text(b.get("label"), LIMITS["button_label"], f"A(z) {i}. gomb felirata").strip()
        url = _url(b.get("url"), f"A(z) {i}. gomb linkje", allow_discord=True)
        emoji = _text(b.get("emoji"), 64, f"A(z) {i}. gomb emojija").strip()
        if not url or not (label or emoji):
            raise EmbedError(f"A(z) {i}. gombnak felirat (vagy emoji) és link is kell.")
        clean_buttons.append({"label": label, "url": url, "emoji": emoji})
    return {"content": content or None, "embeds": embeds, "username": username or None,
            "avatar_url": _url(payload.get("avatar_url"), "A webhook profilképe"), "buttons": clean_buttons}


def link_view(buttons: list[dict[str, str]]) -> discord.ui.View | None:
    if not buttons:
        return None
    view = discord.ui.View(timeout=None)
    for b in buttons:
        emoji = discord.PartialEmoji.from_str(b["emoji"]) if b["emoji"] else None
        view.add_item(discord.ui.Button(label=b["label"] or None, url=b["url"], emoji=emoji))
    return view


def mentions(allow: bool) -> discord.AllowedMentions:
    return discord.AllowedMentions(everyone=True, users=True, roles=True) if allow else discord.AllowedMentions.none()


def parse_message_link(link: str, guild_id: int) -> tuple[int, int] | None:
    """'https://discord.com/channels/g/c/m' → (channel_id, message_id); raises if it is another server's."""
    link = (link or "").strip()
    if not link:
        return None
    m = MESSAGE_LINK.match(link)
    if not m:
        raise EmbedError("Érvénytelen üzenet link (jobb klikk az üzeneten → Üzenet hivatkozásának másolása).")
    if int(m.group(1)) != guild_id:
        raise EmbedError("Az üzenet link egy másik szerverre mutat.")
    return int(m.group(2)), int(m.group(3))


def check_rate(guild_id: int) -> None:
    now = time.monotonic()
    q = _sends[guild_id]
    while q and now - q[0] > SEND_WINDOW:
        q.popleft()
    if len(q) >= SEND_MAX:
        raise EmbedError("Túl sok küldés egy perc alatt - várj egy kicsit.")
    q.append(now)


def message_url(guild_id: int, channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


async def send_with_bot(guild: discord.Guild, channel_id: int | None, msg: dict[str, Any], *, edit_link: str = "",
                        allow_mentions: bool = False) -> str:
    target = parse_message_link(edit_link, guild.id)
    cid = target[0] if target else channel_id
    channel = guild.get_channel(cid) if cid else None
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        raise EmbedError("Válassz egy szöveges csatornát.")
    me = guild.me
    perms = channel.permissions_for(me) if me else None
    if perms is None or not (perms.view_channel and perms.send_messages and perms.embed_links):
        raise EmbedError(f"A botnak nincs joga üzenetet és embedet küldeni ide: #{channel.name}")
    view = link_view(msg["buttons"])
    kwargs: dict[str, Any] = {"content": msg["content"], "embeds": msg["embeds"], "allowed_mentions": mentions(allow_mentions)}
    try:
        if target:
            try:
                old = await channel.fetch_message(target[1])
            except discord.NotFound as exc:
                raise EmbedError("A szerkesztendő üzenet nem található.") from exc
            if not me or old.author.id != me.id:
                raise EmbedError("Csak a bot saját üzenetét lehet szerkeszteni (webhook üzenethez válaszd a webhook módot).")
            with literal():
                await old.edit(**kwargs, view=view)
            return message_url(guild.id, channel.id, old.id)
        with literal():
            sent = await channel.send(**kwargs, **({"view": view} if view else {}))
    except discord.Forbidden as exc:
        raise EmbedError(f"A botnak nincs joga üzenetet és embedet küldeni ide: #{channel.name}") from exc
    except discord.HTTPException as exc:
        raise EmbedError(f"A Discord elutasította az üzenetet: {exc.text or exc}") from exc
    return message_url(guild.id, channel.id, sent.id)


async def send_with_webhook(guild: discord.Guild, webhook_url: str, msg: dict[str, Any], *, edit_link: str = "",
                            allow_mentions: bool = False, session: aiohttp.ClientSession | None = None) -> str:
    if msg["buttons"]:
        raise EmbedError("Link gombokat csak a bottal küldött üzenet tartalmazhat (a sima webhook nem tud gombot).")
    target = parse_message_link(edit_link, guild.id)
    own = session is None
    session = session or aiohttp.ClientSession()
    try:
        try:
            hook = discord.Webhook.from_url((webhook_url or "").strip(), session=session)
        except ValueError as exc:
            raise EmbedError("Érvénytelen webhook link (Csatorna beállításai → Integrációk → Webhookok → URL másolása).") from exc
        try:
            info = await hook.fetch()
        except discord.NotFound as exc:
            raise EmbedError("Ez a webhook nem létezik (törölték?).") from exc
        except discord.HTTPException as exc:
            raise EmbedError("A webhookot nem sikerült elérni.") from exc
        if info.guild_id != guild.id:
            raise EmbedError("Ez a webhook egy másik szerverhez tartozik.")
        kwargs: dict[str, Any] = {"content": msg["content"] or discord.utils.MISSING, "embeds": msg["embeds"],
                                  "allowed_mentions": mentions(allow_mentions)}
        try:
            if target:
                edited = await info.edit_message(target[1], **kwargs)
                return message_url(guild.id, target[0], edited.id)
            sent = await info.send(**kwargs, username=msg["username"] or discord.utils.MISSING,
                                   avatar_url=msg["avatar_url"] or discord.utils.MISSING, wait=True)
        except discord.NotFound as exc:
            raise EmbedError("A szerkesztendő üzenet nem található, vagy nem ez a webhook küldte.") from exc
        except discord.HTTPException as exc:
            raise EmbedError(f"A Discord elutasította az üzenetet: {exc.text or exc}") from exc
        return message_url(guild.id, info.channel_id or 0, sent.id)
    finally:
        if own:
            await session.close()


def from_message(message: discord.Message) -> dict[str, Any]:
    """An existing message → builder JSON (to load it for editing)."""
    out: dict[str, Any] = {"content": message.content or "", "embeds": []}
    for e in message.embeds[:LIMITS["embeds"]]:
        d = e.to_dict()
        out["embeds"].append({k: d[k] for k in ("title", "description", "url", "color", "timestamp", "author",
                                                 "footer", "image", "thumbnail", "fields") if k in d})
    buttons = []
    for row in message.components:
        for c in getattr(row, "children", []):
            if getattr(c, "url", None):
                buttons.append({"label": c.label or "", "url": c.url, "emoji": str(c.emoji) if c.emoji else ""})
    if buttons:
        out["buttons"] = buttons[:LIMITS["buttons"]]
    return out
