"""Every detailed setting of a server that /setup doesn't show, for the /settings command and docs/settings.md.

A new setting needs one line in ``SETTINGS``. ``store`` says where it lives: ``extras`` (see bot/services/extras.py),
``guild`` (table guild_settings) or ``automod`` (table automod_config).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import discord

from bot.services import extras

FORMATS = ("embed", "text", "image")
PUNISHMENTS = ("alert", "timeout", "kick", "ban")
OFF = ("none", "off", "-")          # empties a channel, role or text
_ID = re.compile(r"(\d{15,22})")


@dataclass(frozen=True)
class Setting:
    kind: str                       # switch, number, choice, list, channel, category, role, roles, channels, color, zone, link, text
    text: str
    store: str = "extras"
    low: int = 0
    high: int = 0                   # largest number, or the longest text
    choices: tuple[str, ...] = ()


def _switch(text: str, store: str = "extras") -> Setting:
    return Setting("switch", text, store)


def _number(low: int, high: int, text: str, store: str = "extras") -> Setting:
    return Setting("number", text, store, low, high)


def _choice(choices: tuple[str, ...], text: str) -> Setting:
    return Setting("choice", text, choices=choices)


def _list(choices: tuple[str, ...], text: str) -> Setting:
    return Setting("list", text, choices=choices)


def _text(length: int, text: str, store: str = "extras") -> Setting:
    return Setting("text", text, store, high=length)


# topic: {name: setting}
SETTINGS: dict[str, dict[str, Setting]] = {
    "welcome": {
        "welcome_format": _choice(FORMATS, "How the welcome message looks"),
        "goodbye_format": _choice(FORMATS, "How the goodbye message looks"),
        "goodbye_message": _text(1000, "Text of the goodbye message. Variables: {username} {server} {membercount}", "guild"),
        "card_color": Setting("color", "Color of all pictures the bot draws for this server"),
        "card_background": Setting("link", "Background of those pictures: an https link to an image"),
    },
    "levels": {
        "xp_min": _number(1, 500, "Least XP for a message"),
        "xp_max": _number(1, 500, "Most XP for a message"),
        "xp_cooldown": _number(5, 3600, "Seconds between two messages that give XP"),
        "voice_xp": _number(0, 100, "XP for a minute in voice. 0 turns it off"),
        "level_base": _number(10, 100000, "XP for the first level"),
        "level_linear": _number(0, 10000, "Extra XP for each further level"),
        "level_quadratic": _number(0, 1000, "Extra XP that grows with the square of the level"),
        "level_format": _choice(FORMATS, "How the level-up message looks"),
    },
    "economy": {
        "eco_rob": _switch("Members may prank each other (/eco prank)"),
        "eco_daily_min": _number(0, 100000, "Least coins from /eco daily"),
        "eco_daily_max": _number(0, 100000, "Most coins from /eco daily"),
        "eco_work_min": _number(0, 100000, "Least coins from /eco work"),
        "eco_work_max": _number(0, 100000, "Most coins from /eco work"),
        "games_reward": _number(0, 100000, "Coins for winning a mini game"),
    },
    "verification": {
        "verify_new_role_id": Setting("role", "Role that members keep only until they are verified"),
        "verify_log_id": Setting("channel", "Channel for the verification log"),
        "verify_title": _text(200, "Title of the panel"),
        "verify_text": _text(1500, "Text of the panel"),
        "verify_button": _text(80, "Text on the button"),
        "verify_color": Setting("color", "Color of the panel"),
        "verify_min_age_days": _number(0, 3650, "Refuse accounts younger than this many days"),
        "verify_tries": _number(1, 10, "Wrong answers a member may give"),
        "verify_fail": _choice(("wait", "kick"), "What happens after too many wrong answers"),
        "verify_kick_minutes": _number(0, 10080, "Kick members who aren't verified after this many minutes. 0 = never"),
    },
    "tickets": {
        "ticket_max_open": _number(1, 2, "Open tickets a member may have"),
        "ticket_log_channel_id": Setting("channel", "Channel for the transcripts", "guild"),
        "ticket_category_id": Setting("category", "Category for new tickets, if the panel has none", "guild"),
        "ticket_welcome": _text(1500, "Extra text in a new ticket"),
        "ticket_hours_enabled": _switch("Use opening hours"),
        "ticket_hours_mode": _choice(("warn", "block"), "Outside the opening hours: warn = open it with a note, block = refuse"),
        "ticket_hours_start": _number(0, 23, "Opens at this hour"),
        "ticket_hours_end": _number(0, 23, "Closes at this hour"),
        "ticket_hours_weekend": _switch("Open on weekends"),
        "ticket_timezone": Setting("zone", "Time zone of the opening hours, for example Europe/Budapest"),
        "ticket_hours_message": _text(500, "Text shown outside the opening hours"),
        "ticket_rating_enabled": _switch("Ask for a rating after a ticket"),
        "ticket_feedback_channel_id": Setting("channel", "Channel for the ratings"),
        "ticket_dm_transcript": _switch("Send the transcript to the member"),
        "ticket_blocked_roles": Setting("roles", "Roles that can't open tickets"),
    },
    "automod": {
        "anti_spam": _switch("Many messages in a short time", "automod"),
        "automod_spam_count": _number(3, 20, "This many messages ..."),
        "automod_spam_seconds": _number(1, 60, "... within this many seconds are spam"),
        "anti_repeated": _switch("The same message again and again", "automod"),
        "anti_mentions": _switch("Too many mentions", "automod"),
        "mention_limit": _number(2, 50, "Mentions allowed in a message", "automod"),
        "anti_emojis": _switch("Too many emojis", "automod"),
        "emoji_limit": _number(2, 100, "Emojis allowed in a message", "automod"),
        "anti_caps": _switch("Too many capital letters", "automod"),
        "caps_limit": _number(20, 100, "Capital letters allowed, in percent", "automod"),
        "anti_invites": _switch("Invites to other servers", "automod"),
        "anti_links": _switch("All links", "automod"),
        "anti_scam": _switch("Known scam links", "automod"),
        "automod_masked_links": _switch("Links whose text shows another address"),
        "automod_shorteners": _switch("Link shorteners"),
        "automod_ads": _switch("Advertising"),
        "automod_zalgo": _switch("Text with stacked accents"),
        "automod_allowed_domains": _list((), "Websites that are always allowed"),
        "automod_blocked_domains": _list((), "Websites that are never allowed"),
        "automod_templates": _list(("profanity", "hate", "sexual", "scam", "ads"), "Ready-made word lists"),
        "automod_languages": _list(("en", "hu", "de", "es", "fr", "ja"), "Languages of those word lists"),
        "automod_match": _choice(("part", "word"), "Find words anywhere in the text, or only as whole words"),
        "automod_notify": _switch("Tell the member why a message was removed"),
        "automod_edits": _switch("Check edited messages too"),
        "timeout_duration": _number(60, 2419200, "Length of a timeout in seconds", "automod"),
        "whitelist_roles": Setting("roles", "Roles that AutoMod ignores", "automod"),
        "whitelist_channels": Setting("channels", "Channels that AutoMod ignores", "automod"),
    },
    "antiraid": {
        "antiraid_join_limit": _number(2, 100, "This many new members ...", "guild"),
        "raid_window": _number(3, 600, "... within this many seconds are a raid"),
        "raid_action": _choice(PUNISHMENTS, "What happens to members who joined during the raid"),
        "raid_verification": _switch("Raise the server's verification level during a raid"),
        "raid_pause_invites": _switch("Pause invites during a raid"),
        "raid_minutes": _number(1, 1440, "Minutes until the lock ends"),
        "raid_channel_id": Setting("channel", "Channel for raid alerts"),
        "raid_role_id": Setting("role", "Role that is pinged"),
        "raid_min_age_days": _number(0, 3650, "Accounts younger than this many days are suspicious. 0 = off"),
        "raid_no_avatar": _switch("Accounts without a picture are suspicious"),
        "raid_names": _list((), "Words in a name that are suspicious"),
        "raid_unverified_bots": _switch("Kick bots that Discord hasn't verified"),
        "raid_join_action": _choice(PUNISHMENTS, "What happens to a suspicious account when it joins"),
    },
    "gamenews": {
        "gamenews_stores": _list(("epic", "steam", "gog"), "Stores"),
        "gamenews_min_discount": _number(10, 100, "Smallest discount in percent"),
        "gamenews_min_rating": _number(0, 100, "Lowest rating in percent"),
        "gamenews_max": _number(1, 25, "Most games in one message"),
    },
    "question": {
        "question_kinds": _list(("own", "opinion", "trivia", "song", "artist", "number"), "Kinds of questions"),
        "question_reward": _number(0, 100000, "Coins for a right answer"),
        "question_submit": _switch("Members may send in questions"),
        "question_thread": _switch("Opinions are written in a thread"),
    },
    "greetings": {
        "birthday_format": _choice(FORMATS, "How the birthday message looks"),
        "nameday_format": _choice(FORMATS, "How the name day message looks"),
        "nameday_message": _text(500, "Your own name day text"),
        "nameday_role_id": Setting("role", "Role that is pinged on name days"),
        "nameday_quiet": _switch("Only write when a member has a name day"),
    },
    "invites": {
        "invites_format": _choice(FORMATS, "How the invite message looks"),
        "invites_message": _text(500, "Your own invite text"),
        "invites_leave": _switch("Write when a member leaves, and who invited them"),
        "invites_fake_days": _number(0, 365, "Accounts younger than this many days don't count"),
    },
}
ALL: dict[str, Setting] = {name: setting for topic in SETTINGS.values() for name, setting in topic.items()}
# min and max have to stay in order
PAIRS = (("xp_min", "xp_max"), ("eco_daily_min", "eco_daily_max"), ("eco_work_min", "eco_work_max"))


class BadValue(ValueError):
    """The text doesn't fit the setting. ``str(error)`` says what is expected."""


async def load(db: Any, guild_id: int) -> dict[str, Any]:
    """The current value of every setting."""
    stores = {"extras": await extras.load(db, guild_id), "guild": await db.get_guild_settings(guild_id), "automod": await db.get_automod_config(guild_id)}
    return {name: stores[setting.store].get(name) for name, setting in ALL.items()}


async def save(db: Any, guild_id: int, name: str, value: Any) -> None:
    update = {"extras": db.update_extras, "guild": db.update_guild_settings, "automod": db.update_automod_config}[ALL[name].store]
    await update(guild_id, **{name: value})


def expected(name: str) -> str:
    """What can be typed for a setting."""
    s = ALL[name]
    if s.kind == "switch":
        return "on, off"
    if s.kind == "number":
        return f"{s.low}-{s.high}"
    if s.kind == "choice":
        return ", ".join(s.choices)
    if s.kind == "list":
        return f"{', '.join(s.choices)}; or none" if s.choices else "words separated by commas, or none"
    return {"color": "#67e0ff", "zone": "Europe/Budapest", "link": "https://..., or none", "text": f"up to {s.high} characters, or none", "channel": "#channel, or none", "category": "the ID of a category, or none",
            "role": "@role, or none", "roles": "@role @role, or none", "channels": "#channel #channel, or none"}[s.kind]


def parse(guild: discord.Guild, name: str, text: str) -> Any:
    """The typed text as the value that is stored. Raises BadValue."""
    s, text = ALL[name], text.strip()
    low = text.lower()
    wrong = BadValue(expected(name))
    if s.kind == "switch":
        if low not in ("on", "off", "yes", "no", "1", "0", "true", "false"):
            raise wrong
        return int(low in ("on", "yes", "1", "true"))
    if s.kind == "number":
        if not re.fullmatch(r"\d{1,9}", text) or not s.low <= int(text) <= s.high:
            raise wrong
        return int(text)
    if s.kind == "choice":
        if low not in s.choices:
            raise wrong
        return low
    if s.kind == "color":
        if not re.fullmatch(r"#?[0-9a-f]{6}", low):
            raise wrong
        return "#" + low.lstrip("#")
    if s.kind == "zone":
        try:
            ZoneInfo(text)
        except Exception:  # noqa: BLE001 - unknown names raise several kinds of errors
            raise wrong from None
        return text
    empty = low in OFF
    if s.kind == "list":
        parts = [] if empty else list(dict.fromkeys(p.strip().lower() for p in text.split(",") if p.strip()))
        if s.choices and set(parts) - set(s.choices) or len(parts) > 50 or any(len(p) > 100 for p in parts):
            raise wrong
        if name.endswith("_domains"):
            parts = [re.sub(r"^(?:https?://)?(?:www\.)?", "", p).split("/")[0] for p in parts]
            if any("." not in p or " " in p for p in parts):
                raise wrong
        return json.dumps(parts, ensure_ascii=False)
    if s.kind in ("roles", "channels"):
        found = [] if empty else [int(x) for x in _ID.findall(text)]
        get = guild.get_role if s.kind == "roles" else guild.get_channel
        if (not found and not empty) or any(get(x) is None for x in found):
            raise wrong
        return json.dumps(found)
    if empty:
        return "" if s.kind == "text" else None
    if s.kind == "text":
        if len(text) > s.high:
            raise wrong
        return text.replace("\\n", "\n")
    if s.kind == "link":
        if not re.fullmatch(r"https://\S{4,500}", text):
            raise wrong
        return text
    match = _ID.search(text)
    item = match and (guild.get_role if s.kind == "role" else guild.get_channel)(int(match[1]))
    if not item or s.kind == "channel" and not isinstance(item, discord.TextChannel) or s.kind == "category" and not isinstance(item, discord.CategoryChannel):
        raise wrong
    return item.id


def check_pair(values: dict[str, Any], name: str, value: Any) -> None:
    """A minimum can't be larger than its maximum."""
    for low, high in PAIRS:
        if name == low and value > int(values[high]):
            raise BadValue(f"0-{values[high]} ({high})")
        if name == high and value < int(values[low]):
            raise BadValue(f"{values[low]}+ ({low})")


def show(name: str, value: Any) -> str:
    """A stored value as text for a message."""
    s = ALL[name]
    if s.kind == "switch":
        return "on" if value else "off"
    if s.kind in ("list", "roles", "channels"):
        sign = {"roles": "<@&{}>", "channels": "<#{}>"}.get(s.kind, "{}")
        return ", ".join(sign.format(x) for x in extras.words(value)) or "none"
    if value in (None, ""):
        return "none"
    if s.kind == "role":
        return f"<@&{value}>"
    if s.kind in ("channel", "category"):
        return f"<#{value}>"
    text = str(value).replace("\n", " ")
    return text if len(text) <= 80 else text[:79] + "…"
