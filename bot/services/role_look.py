"""How a role looks in Discord: one colour, a gradient of two, or the holographic style, plus its icon."""
from __future__ import annotations

from typing import Any

import discord

HOLOGRAPHIC = (0xA9C9FF, 0xFFBBEC, 0xFFC3A0)   # the only three-colour style that Discord has


def colors(role: Any) -> list[str]:
    """[] = no colour, one = plain, two = gradient, three = holographic."""
    values = [getattr(getattr(role, name, None), "value", 0) for name in ("colour", "secondary_colour", "tertiary_colour")]
    return [f"#{v:06x}" for v in values if v] if values[0] else []


def look(role: discord.Role) -> dict[str, Any]:
    found = colors(role)
    icon = getattr(role, "display_icon", None)
    return {"name": role.name, "color": found[0] if found else "", "colors": found, "holo": len(found) == 3,
            "icon": icon.replace(size=32).url if isinstance(icon, discord.Asset) else "", "emoji": icon if isinstance(icon, str) else ""}


def name_colors(member: discord.Member) -> dict[str, Any]:
    """The style of a member's name: from the highest role with a colour, like in Discord."""
    found = next((colors(r) for r in reversed(member.roles) if colors(r)), [])
    return {"colors": found, "holo": len(found) == 3}
