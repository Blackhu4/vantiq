"""Settings of the newer optional modules (tickets+, automod, anti-raid, game news, games, bot name).

They live as one JSON document per server (table ``guild_extras``), so a new switch needs a default here
and a line in server_settings.py - no database migration.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger("bot.extras")

DEFAULTS: dict[str, Any] = {
    "mute_role_made": 0,                  # the Muted role was made (or found) once
    # economy: rewards of /eco daily and /eco work, and whether members may rob each other
    "eco_rob": 1,
    "eco_daily_min": 200,
    "eco_daily_max": 350,
    "eco_work_min": 40,
    "eco_work_max": 150,
    # levels: XP per message and the cost of a level (see bot.services.leveling)
    "xp_min": 15,
    "xp_max": 25,
    "xp_cooldown": 60,
    "voice_xp": 0,                        # XP per minute in voice, 0 = off
    "level_base": 100,
    "level_linear": 50,
    "level_quadratic": 5,
    # verification of new members (bot/services/verification.py)
    "verify_enabled": 0,
    "verify_since": 0,                    # when it was turned on; older members are never kicked
    "verify_mode": "code",                # button, code, math
    "verify_channel_id": None,
    "verify_role_id": None,
    "verify_new_role_id": None,           # only until the member is verified
    "verify_log_id": None,
    "verify_title": None,
    "verify_text": None,
    "verify_button": None,
    "verify_color": "#57F287",
    "verify_min_age_days": 0,
    "verify_tries": 3,
    "verify_fail": "wait",                # wait, kick
    "verify_kick_minutes": 0,             # 0 = nobody is kicked for being slow
    "verify_message": None,               # {"channel": id, "message": id} of the panel
    "verify_closed": None,                # channels that /verify close changed
    # tickets
    "ticket_max_open": 1,
    "ticket_welcome": "",
    "ticket_hours_enabled": 0,
    "ticket_hours_mode": "warn",          # warn = open anyway + notice, block = refuse
    "ticket_hours_start": 9,
    "ticket_hours_end": 21,
    "ticket_hours_weekend": 1,
    "ticket_timezone": "Europe/Budapest",
    "ticket_hours_message": "",
    "ticket_rating_enabled": 1,
    "ticket_feedback_channel_id": None,
    "ticket_dm_transcript": 0,
    "ticket_blocked_roles": "[]",
    "ticket_blocked_users": [],
    # automatic roles: None = never saved here, the old single role still counts
    "autoroles_members": None,
    "autoroles_bots": None,
    # automod
    "automod_templates": "[]",
    "automod_languages": '["en"]',
    "automod_match": "part",              # part = anywhere in the text, word = whole words only
    "automod_blocked_domains": "[]",
    "automod_allowed_domains": "[]",
    "automod_shorteners": 0,
    "automod_masked_links": 1,
    "automod_ads": 0,
    "automod_zalgo": 0,
    "automod_spam_count": 5,
    "automod_spam_seconds": 3,
    "automod_notify": 1,
    "automod_edits": 1,
    # anti-raid
    "raid_window": 10,
    "raid_action": "alert",               # alert, timeout, kick, ban: members who joined during the raid
    "raid_verification": 0,
    "raid_pause_invites": 0,
    "raid_minutes": 15,
    "raid_channel_id": None,
    "raid_role_id": None,
    "raid_min_age_days": 0,
    "raid_no_avatar": 0,
    "raid_names": "[]",
    "raid_join_action": "alert",
    "raid_unverified_bots": 0,
    "raid_exempt_users": [],
    # game notifications (channel and role stay in the epic_settings table)
    "gamenews_kinds": '["free","upcoming"]',
    "gamenews_stores": '["epic","steam","gog"]',
    "gamenews_min_discount": 75,
    "gamenews_min_rating": 70,
    "gamenews_digest": "daily",
    "gamenews_max": 8,
    "gamenews_last_digest": 0,
    # games
    "games_reward": 25,
    # how a message looks: embed, text or image; the pictures share a colour and a background
    "welcome_format": "embed",
    "goodbye_format": "embed",
    "level_format": "embed",
    "birthday_format": "text",
    "card_color": "#8b7cff",              # shared by all pictures before 1.7.0; still counts until a kind has its own
    "card_background": None,
    **{f"{kind}_card_{part}": None for kind in ("welcome", "goodbye", "level", "birthday", "nameday", "invites") for part in ("style", "color", "background")},
    "question_color": None,
    # daily question
    "question_enabled": 0,
    "question_channel_id": None,
    "question_role_id": None,
    "question_hour": 9,
    "question_kinds": '["own","opinion","trivia","song","artist","number"]',
    "question_reward": 100,
    "question_submit": 1,                 # members may send in questions
    "question_thread": 1,                 # opinions are written in a thread
    "question_state": "{}",               # the running question
    # name days
    "nameday_enabled": 0,
    "nameday_channel_id": None,
    "nameday_hour": 8,
    "nameday_calendar": "hu",
    "nameday_role_id": None,
    "nameday_message": None,
    "nameday_format": "embed",
    "nameday_quiet": 0,                   # 1: only when a member has a name day
    "nameday_last": None,
    # invite logger
    "invites_enabled": 0,
    "invites_channel_id": None,
    "invites_format": "embed",
    "invites_message": None,
    "invites_leave": 1,
    "invites_fake_days": 7,
}

TIMEZONES = ["Europe/Budapest", "Europe/London", "Europe/Berlin", "Europe/Paris", "Europe/Madrid", "Europe/Bucharest",
             "Europe/Istanbul", "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles",
             "America/Mexico_City", "America/Sao_Paulo", "America/Argentina/Buenos_Aires", "Asia/Dubai", "Asia/Kolkata",
             "Asia/Shanghai", "Asia/Tokyo", "Australia/Sydney", "UTC"]


def ids(value: Any) -> list[int]:
    """A stored JSON list of IDs, tolerant of anything odd."""
    try:
        return [int(x) for x in (json.loads(value) if isinstance(value, str) else value or [])]
    except (ValueError, TypeError):
        return []


def words(value: Any) -> list[str]:
    try:
        return [str(x) for x in (json.loads(value) if isinstance(value, str) else value or [])]
    except (ValueError, TypeError):
        return []


def autoroles(settings: dict[str, Any], cfg: dict[str, Any], bots: bool = False) -> list[int]:
    """Every automatic role. Servers from before the list existed keep their single role."""
    saved = cfg.get("autoroles_bots" if bots else "autoroles_members")
    if saved is not None:
        return ids(saved)
    old = settings.get("welcome_bot_role_id" if bots else "welcome_role_id")
    return [int(old)] if old else []


async def load(db: Any, guild_id: int | None) -> dict[str, Any]:
    """Defaults + stored values. Never raises: an optional setting must not break a ticket or a game."""
    try:
        stored = await db.get_extras(guild_id) if guild_id else {}
        if not isinstance(stored, dict):
            stored = {}
    except Exception:  # noqa: BLE001
        logger.debug("Extra beállítások nem olvashatók (guild=%s)", guild_id, exc_info=True)
        stored = {}
    return {**DEFAULTS, **stored}


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001 - unknown name or missing tzdata
        return ZoneInfo("UTC")


def support_open(cfg: dict[str, Any], now: datetime | None = None) -> bool:
    """Are we inside the configured support hours? Handles ranges over midnight (22-6)."""
    if not cfg.get("ticket_hours_enabled"):
        return True
    local = (now or datetime.now(ZoneInfo("UTC"))).astimezone(zone(cfg.get("ticket_timezone")))
    if local.weekday() >= 5 and not cfg.get("ticket_hours_weekend"):
        return False
    start, end = int(cfg["ticket_hours_start"]) % 24, int(cfg["ticket_hours_end"]) % 24
    if start == end:
        return True
    return start <= local.hour < end if start < end else local.hour >= start or local.hour < end
