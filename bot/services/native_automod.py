"""Rules inside Discord's own AutoMod. Discord checks them before a message appears, so they work even while the bot is offline.

The rules themselves are the only storage: what a server has is read from Discord, and only rules that this bot created
are changed or deleted.
"""
from __future__ import annotations

import datetime
from typing import Any

import discord

PREFIX = "Vantiq "
KINDS = {"invites": "Invite Filter", "links": "Link Filter", "words": "Word Filter", "spam": "Spam Filter", "mentions": "Mention Filter", "preset": "Bad Language Filter"}
CAN_TIMEOUT = {"invites", "links", "words", "mentions"}   # Discord allows a timeout only for these
INVITE = r"(?i)(?:discord(?:app)?\.com\s*/\s*invite|discord\.gg|dsc\.gg|discord\.me)\s*/\s*[\w-]{2,}"
LINK = r"(?i)https?://[^\s]+"
PROBLEMS = {
    "rights": "A botnak Szerver kezelése jogosultság kell a Discord AutoMod szabályokhoz.", "words": "Adj meg legalább egy tiltott szót.", "full": "A Discord nem enged több ilyen szabályt. Törölj egyet a Szerverbeállítások > AutoMod oldalon.",
    "channel": "A riasztási csatorna nem található, vagy a bot nem írhat bele.", "failed": "A Discord elutasította a szabályt. Ellenőrizd a szavakat.",
}


class AutoModError(ValueError):
    """``str(exc)`` is a ready Hungarian text from ``PROBLEMS``."""


def words(value: Any) -> list[str]:
    rows = value if isinstance(value, list) else str(value or "").replace("\n", ",").split(",")
    out: list[str] = []
    for word in rows:
        word = str(word).strip().lower()[:60]
        if word and word not in out:
            out.append(word)
    return out[:1000]


def trigger(kind: str, body: dict[str, Any]) -> discord.AutoModTrigger:
    kinds = discord.AutoModRuleTriggerType
    if kind == "invites":
        return discord.AutoModTrigger(type=kinds.keyword, regex_patterns=[INVITE])
    if kind == "links":
        return discord.AutoModTrigger(type=kinds.keyword, regex_patterns=[LINK], allow_list=[f"*{w}*" for w in words(body.get("allow"))][:100])
    if kind == "words":
        found = words(body.get("words"))
        if not found:
            raise AutoModError(PROBLEMS["words"])
        return discord.AutoModTrigger(type=kinds.keyword, keyword_filter=found)
    if kind == "spam":
        return discord.AutoModTrigger(type=kinds.spam)
    if kind == "mentions":
        return discord.AutoModTrigger(type=kinds.mention_spam, mention_limit=min(max(int(body.get("limit") or 5), 1), 50))
    return discord.AutoModTrigger(type=kinds.keyword_preset, presets=discord.AutoModPresets(profanity=True, sexual_content=True, slurs=True))


def actions(kind: str, body: dict[str, Any], guild: discord.Guild) -> list[discord.AutoModRuleAction]:
    out = [discord.AutoModRuleAction()]
    channel_id = str(body.get("alert") or "")
    if channel_id:
        channel = guild.get_channel(int(channel_id)) if channel_id.isdigit() else None
        if not isinstance(channel, discord.TextChannel):
            raise AutoModError(PROBLEMS["channel"])
        out.append(discord.AutoModRuleAction(channel_id=channel.id))
    minutes = min(max(int(body.get("timeout") or 0), 0), 40320)
    if minutes and kind in CAN_TIMEOUT:
        out.append(discord.AutoModRuleAction(duration=datetime.timedelta(minutes=minutes)))
    return out


async def fetch(guild: discord.Guild) -> dict[str, discord.AutoModRule]:
    if not guild.me.guild_permissions.manage_guild:
        raise AutoModError(PROBLEMS["rights"])
    names = {PREFIX + label: kind for kind, label in KINDS.items()}
    return {names[r.name]: r for r in await guild.fetch_automod_rules() if r.creator_id == guild.me.id and r.name in names}


def state(kind: str, rule: discord.AutoModRule | None) -> dict[str, Any]:
    """One rule as plain data."""
    out = {"kind": kind, "on": bool(rule and rule.enabled), "timeout": 0, "alert": "", "words": [], "allow": [], "limit": 5, "roles": [], "can_timeout": kind in CAN_TIMEOUT}
    if rule is None:
        return out
    for action in rule.actions:
        if action.duration:
            out["timeout"] = int(action.duration.total_seconds() // 60)
        elif action.channel_id:
            out["alert"] = str(action.channel_id)
    out["words"], out["allow"] = list(rule.trigger.keyword_filter or []), [w.strip("*") for w in rule.trigger.allow_list or []]
    out["limit"] = rule.trigger.mention_limit or 5
    out["roles"] = [str(r) for r in rule.exempt_role_ids]
    return out


async def save(guild: discord.Guild, kind: str, body: dict[str, Any], by: str = "") -> None:
    if kind not in KINDS:
        raise AutoModError(PROBLEMS["failed"])
    rule = (await fetch(guild)).get(kind)
    reason = f"Vantiq AutoMod{f' ({by})' if by else ''}"
    try:
        if not body.get("on"):
            if rule is not None:
                await rule.delete(reason=reason)
            return
        values: dict[str, Any] = {"trigger": trigger(kind, body), "actions": actions(kind, body, guild), "enabled": True, "reason": reason,
                                  "exempt_roles": [discord.Object(int(r)) for r in body.get("roles") or [] if str(r).isdigit() and guild.get_role(int(r))][:20]}
        if rule is None:
            await guild.create_automod_rule(name=PREFIX + KINDS[kind], event_type=discord.AutoModRuleEventType.message_send, **values)
        else:
            await rule.edit(**values)
    except discord.Forbidden:
        raise AutoModError(PROBLEMS["rights"]) from None
    except discord.HTTPException as exc:
        raise AutoModError(PROBLEMS["full" if "AUTO_MODERATION_MAX" in str(exc) or "maximum" in str(exc).lower() else "failed"]) from None
