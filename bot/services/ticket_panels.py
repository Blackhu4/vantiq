"""Validation and publishing of persistent ticket panels."""
from __future__ import annotations

import json
import re
from typing import Any

import discord

from bot.core.reply_language import literal

MAX_CATEGORIES = 25  # Discord string-select limit

# The panel title, description and footer are shared across languages.
# Category labels and descriptions are also shared. System ticket messages
# continue to use the guild's configured language.
# A new panel starts in the language of the server; from then on its text belongs to the admins.
_IDS = (("support", "💬"), ("report", "🚨"), ("appeal", "⚖️"), ("partnership", "🤝"), ("other", "📩"))
TEMPLATES: dict[str, dict[str, Any]] = {
    "en": {
        "name": "Support", "title": "How can we help?", "footer": "Please open only one ticket at a time",
        "description": "Pick a topic below and a private channel opens for you. Only you and our team can see it.\n\n"
                       "**To get an answer faster**\n• Describe what happened and when\n• Add screenshots or links if you have them\n• Wait for a reply without pinging the team",
        "categories": (("Help and questions", "Something is unclear or doesn't work"), ("Report a member", "Somebody breaks the rules"),
                       ("Appeal a punishment", "You think a warning or mute was wrong"), ("Partnership", "Work together with our server"), ("Something else", "Anything that fits nowhere else")),
    },
    "hu": {
        "name": "Ügyfélszolgálat", "title": "Miben segíthetünk?", "footer": "Egyszerre csak egy ticketet nyiss",
        "description": "Válassz témát lent, és megnyílik egy privát csatorna. Csak te és a csapatunk látja.\n\n"
                       "**Így kapsz gyorsabban választ**\n• Írd le, mi történt és mikor\n• Csatolj képernyőképet vagy linket, ha van\n• Várd meg a választ, ne pingeld a csapatot",
        "categories": (("Segítség és kérdések", "Valami nem világos vagy nem működik"), ("Tag jelentése", "Valaki megszegi a szabályokat"),
                       ("Fellebbezés büntetés ellen", "Szerinted hibás volt a figyelmeztetés vagy némítás"), ("Partnerség", "Együttműködnél a szerverünkkel"), ("Egyéb", "Minden, ami máshová nem illik")),
    },
    "de": {
        "name": "Support", "title": "Wie können wir helfen?", "footer": "Bitte immer nur ein Ticket gleichzeitig öffnen",
        "description": "Wähle unten ein Thema und es öffnet sich ein privater Kanal. Nur du und unser Team können ihn sehen.\n\n"
                       "**So bekommst du schneller eine Antwort**\n• Beschreibe, was wann passiert ist\n• Füge Screenshots oder Links hinzu, falls vorhanden\n• Warte auf die Antwort, ohne das Team zu pingen",
        "categories": (("Hilfe und Fragen", "Etwas ist unklar oder funktioniert nicht"), ("Mitglied melden", "Jemand verstößt gegen die Regeln"),
                       ("Einspruch gegen eine Strafe", "Eine Verwarnung oder Stummschaltung war falsch"), ("Partnerschaft", "Mit unserem Server zusammenarbeiten"), ("Etwas anderes", "Alles, was sonst nirgends passt")),
    },
    "ja": {
        "name": "サポート", "title": "どうされましたか？", "footer": "チケットは一度に1つだけ開いてください",
        "description": "下からトピックを選ぶと、専用のチャンネルが開きます。見られるのはあなたとスタッフだけです。\n\n"
                       "**早く回答を受け取るには**\n• いつ何が起きたかを書いてください\n• スクリーンショットやリンクがあれば添付してください\n• スタッフにメンションせず、返信をお待ちください",
        "categories": (("ヘルプと質問", "わからないことや動かないものがある"), ("メンバーを通報", "ルール違反を見つけた"),
                       ("処罰への異議申し立て", "警告やミュートが間違いだと思う"), ("提携", "このサーバーと協力したい"), ("その他", "どれにも当てはまらないもの")),
    },
}


def default_categories(lang: str = "en") -> list[dict[str, Any]]:
    texts = TEMPLATES.get(lang, TEMPLATES["en"])["categories"]
    return [{"id": key, "label": name, "description": about, "emoji": emoji} for (key, emoji), (name, about) in zip(_IDS, texts)]


DEFAULT_CATEGORIES = default_categories()


def default_panel(lang: str = "en") -> dict[str, Any]:
    texts = TEMPLATES.get(lang, TEMPLATES["en"])
    return {**{key: texts[key] for key in ("name", "title", "description", "footer")}, "channel_id": None, "color": "#5865f2", "categories": default_categories(lang)}


def decode_categories(record: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        value = record.get("categories")
        data = json.loads(value) if isinstance(value, str) else value
        if not isinstance(data, list) or not data:
            return [dict(c) for c in DEFAULT_CATEGORIES]
        # Historical panels may contain label_hu/description_hu. Don't expose
        # or render separate language variants from stored JSON; the existing
        # label and description become the shared values until edited.
        return [{key: value for key, value in category.items()
                 if key not in ("label_hu", "description_hu")}
                if isinstance(category, dict) else category for category in data]
    except (TypeError, ValueError):
        return [dict(c) for c in DEFAULT_CATEGORIES]


def localized(record: dict[str, Any], field: str, lang: str) -> str:
    # User-authored panel text is language-neutral. The locale is used for
    # built-in bot messages (ticket opening, errors, controls) separately.
    return record.get(field) or ""


def local_category(category: dict[str, Any], field: str, lang: str) -> str:
    # lang is retained for compatibility with existing ticket view callers.
    # Category labels and descriptions always use their single shared value.
    return category.get(field) or ""


def validate_panel(guild: discord.Guild, body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("Panel settings must be an object")
    data: dict[str, Any] = {}
    limits = {"name": 75, "title": 150, "description": 1800, "footer": 190}
    for key, limit in limits.items():
        v = body.get(key, "")
        if not isinstance(v, str) or len(v.strip()) > limit:
            raise ValueError(f"Invalid {key} (maximum {limit} characters)")
        data[key] = v.strip()
    # Retain the historical SQLite columns (no schema migration needed).
    # Do not accept legacy localized versions from old settings.
    data.update(title_hu="", description_hu="", footer_hu="")
    for key in ("name", "title", "description"):
        if not data[key]:
            raise ValueError(f"{key} is required")
    color = body.get("color", "#5865f2")
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("Invalid hex color")
    data["color"] = color
    channel_id = body.get("channel_id")
    if channel_id not in (None, "", 0):
        if not str(channel_id).isdigit() or not isinstance(guild.get_channel(int(channel_id)), discord.TextChannel):
            raise ValueError("Choose a valid text channel for this server")
        channel_id = int(channel_id)
    else:
        channel_id = None
    data["channel_id"] = channel_id
    categories = body.get("categories")
    if not isinstance(categories, list) or not 1 <= len(categories) <= MAX_CATEGORIES:
        raise ValueError("Choose between 1 and 25 ticket categories")
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    for idx, c in enumerate(categories):
        if not isinstance(c, dict):
            raise ValueError(f"Invalid category #{idx + 1}")
        key = c.get("id", "")
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", key):
            raise ValueError("Category ID must use letters, numbers, _ or - (max 32)")
        if key in seen:
            raise ValueError("Duplicate ticket category ID")
        seen.add(key)
        entry = {"id": key}
        for field, maximum in (("label", 80), ("description", 100), ("emoji", 16)):
            value = c.get(field, "")
            if not isinstance(value, str) or len(value.strip()) > maximum:
                raise ValueError(f"Invalid category {field}")
            entry[field] = value.strip()
        if not entry["label"]:
            raise ValueError("Each category needs a label")
        for field, cls, getter in (("category_id", discord.CategoryChannel, guild.get_channel),
                                   ("staff_role_id", discord.Role, guild.get_role)):
            v = c.get(field)
            if v in (None, "", 0):
                entry[field] = None
            elif not str(v).isdigit() or not isinstance(getter(int(v)), cls):
                raise ValueError(f"Invalid {field} for {entry['label']}")
            else:
                entry[field] = int(v)
        questions = c.get("questions") or []
        if not isinstance(questions, list) or len(questions) > 5:
            raise ValueError("A category form can have at most 5 questions")
        questions = [" ".join(q.split()) for q in questions if isinstance(q, str) and q.strip()]
        if any(len(q) > 45 for q in questions):
            raise ValueError("A form question can be at most 45 characters")
        if questions:
            entry["questions"] = questions
        clean.append(entry)
    data["categories"] = json.dumps(clean, ensure_ascii=False)
    return data


def make_panel_embed(panel: dict[str, Any], lang: str) -> discord.Embed:
    embed = discord.Embed(title="🎫 " + localized(panel, "title", lang),
                          description=localized(panel, "description", lang),
                          color=int((panel.get("color") or "#5865f2")[1:], 16))
    footer = localized(panel, "footer", lang)
    if footer:
        embed.set_footer(text=footer)
    return embed


async def publish_panel(bot: Any, guild: discord.Guild, panel: dict[str, Any]) -> dict[str, Any]:
    """Create/update a panel message; don't claim success until send/edit succeeds."""
    from bot.views.ticket_views import TicketLaunchView
    channel = guild.get_channel(panel.get("channel_id"))
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
        raise ValueError("Select a text channel from this server before publishing")
    me = guild.me
    if me is None:
        raise ValueError("The bot's server membership is unavailable; try again after it reconnects")
    permissions = channel.permissions_for(me)
    missing = []
    if not getattr(permissions, "view_channel", False):
        missing.append("View Channel")
    if not getattr(permissions, "send_messages", False):
        missing.append("Send Messages")
    if not getattr(permissions, "embed_links", False):
        missing.append("Embed Links")
    if missing:
        raise ValueError("Bot is missing channel permissions: " + ", ".join(missing))
    lang = await bot.db.get_language(guild.id)
    embed = make_panel_embed(panel, lang)
    view = TicketLaunchView(decode_categories(panel), lang)
    message = None
    previous = None
    if panel.get("message_id"):
        old_channel = guild.get_channel(panel.get("published_channel_id") or panel["channel_id"])
        if isinstance(old_channel, discord.TextChannel):
            try:
                previous = await old_channel.fetch_message(panel["message_id"])
            except discord.NotFound:
                previous = None
            except (TypeError, KeyError, AttributeError):
                # Some Dawgcord REST messages include thread: null. discord.py
                # cannot deserialize those messages, even though they exist.
                # Use the raw message-edit HTTP endpoint instead of fetch_message.
                if old_channel.id == channel.id:
                    from discord.webhook.async_ import handle_message_parameters
                    with handle_message_parameters(embed=embed, view=view) as params:
                        from main import _sanitize_rest_message_kwargs
                        from discord.http import Route
                        route = Route("PATCH", "/channels/{channel_id}/messages/{message_id}",
                                      channel_id=channel.id, message_id=panel["message_id"])
                        kwargs = _sanitize_rest_message_kwargs(route, {"json": params.payload})
                        await bot.http.request(route, **kwargs)
                    await bot.db.set_ticket_panel_message(guild.id, panel["id"], channel.id, panel["message_id"])
                    return {"channel_id": str(channel.id), "message_id": str(panel["message_id"]), "panel_id": panel["id"]}
                raise ValueError("The previous ticket message could not be decoded; please republish in the original channel first")
    if previous and previous.channel.id == channel.id:
        with literal():
            await previous.edit(embed=embed, view=view)
        message = previous
    else:
        with literal():   # the server's own words
            message = await channel.send(embed=embed, view=view)
        # Keep the old message if deletion fails, but prevent both from being active:
        # deletion must finish before replacing the persistent message ID in the DB.
        if previous:
            try:
                await previous.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                # Don't orphan the old panel: remove the new one and report the failure.
                try:
                    await message.delete()
                except discord.HTTPException:
                    pass
                raise ValueError("Could not remove previous ticket panel from its old channel")
    await bot.db.set_ticket_panel_message(guild.id, panel["id"], channel.id, message.id)
    return {"channel_id": str(channel.id), "message_id": str(message.id), "panel_id": panel["id"]}
