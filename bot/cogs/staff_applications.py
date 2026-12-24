"""
Staff jelentkezés - gombos panel + űrlap Discordon, elbírálás Discordon vagy a dashboardon.

* A panelen egy „📝 Jelentkezés” gomb van. Kattintásra a bot ellenőrzi a feltételeket (nyitva van-e, elég régóta
  tag-e, nincs-e már függő jelentkezése, nem járt-e még le az elutasítás utáni várakozás), majd megnyit egy
  űrlapot a beállított kérdésekkel (a Discord egy űrlapon legfeljebb 5 kérdést enged).
* A beküldött jelentkezés az ellenőrző csatornába kerül, Elfogadás / Elutasítás gombokkal. Ugyanez a lista a
  dashboardon is látszik (Fogadás és segítség → Staff jelentkezés), és onnan is el lehet bírálni.
* Elfogadáskor a bot kiosztja a megadott rangokat, és mindkét esetben DM-et küld (ha be van kapcsolva).
* A jelentkezést ki-be lehet kapcsolni: zárva a panel gombja szürke és nem kattintható.
* Nincs új slash parancs (a bot a 100-as globális limitnél van) - minden a panelről és a dashboardról megy.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import discord
from discord.ext import commands
from discord.ui import Button, DynamicItem, Modal, Select, TextInput, View

from bot.core.bot import CommunityBot

logger = logging.getLogger("bot.staffapps")

COG_NAME = "Staff jelentkezés"
APPLY_ID = "vantiq:staffapp:apply"           # the single button (also on panels sent before positions existed)
APPLY_TEMPLATE = r"vantiq:staffapp:apply(?::(?P<idx>[0-9]{1,2}))?"
SELECT_ID = "vantiq:staffapp:select"
REVIEW_TEMPLATE = r"vantiq:staffapp:(?P<action>accept|reject|up|down|interview):(?P<app_id>[0-9]{1,12})"

MAX_QUESTIONS = 5          # Discord: at most 5 text inputs per modal
LABEL_MAX = 45             # Discord text input label limit
PLACEHOLDER_MAX = 100
SHORT_MAX = 200
LONG_MAX = 1000            # fits an embed field (1024)
MAX_ACCEPT_ROLES = 5
MAX_REQUIREMENTS = 1000
MAX_POSITIONS = 10         # buttons: 2 rows of 5; select menus could take 25, but more is just noise
STYLES = ("button", "select")
STATUSES = ("pending", "accepted", "rejected")
COLORS = {"pending": 0xF59E0B, "accepted": 0x22C55E, "rejected": 0xEF4444}
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

DEFAULT_QUESTIONS: dict[str, list[tuple[str, str, bool]]] = {
    "hu": [
        ("Hány éves vagy?", "pl. 16", False),
        ("Naponta mennyit és mikor vagy aktív?", "pl. hétköznap 17-22 óráig", False),
        ("Voltál már staff máshol? Hol?", "Ha nem, írd: nem", False),
        ("Miért szeretnél staff lenni?", "", True),
        ("Mit tennél, ha valaki szidja a többieket?", "", True),
    ],
    "en": [
        ("How old are you?", "e.g. 16", False),
        ("How much and when are you active daily?", "e.g. weekdays 5-10 pm", False),
        ("Have you been staff elsewhere? Where?", "If not, write: no", False),
        ("Why do you want to join the staff?", "", True),
        ("What would you do if someone insults others?", "", True),
    ],
}


class AppError(Exception):
    """A user-facing validation error (Hungarian; the dashboard translates it)."""


def _t(lang: str, hu: str, en: str) -> str:
    return hu if lang == "hu" else en


def default_config(lang: str) -> dict[str, Any]:
    hu = lang == "hu"
    return {
        "enabled": False,
        "panel_channel_id": None,
        "panel_message_id": None,
        "panel_message_channel_id": None,
        "review_channel_id": None,
        "ping_role_id": None,
        "reviewer_role_id": None,
        "accept_role_ids": [],
        "min_days": 0,               # automatic checks, off until the server wants them
        "cooldown_days": 0,
        "min_account_days": 0,
        "required_role_id": None,
        "blocked_role_id": None,
        "max_pending": 0,
        "votes_enabled": True,
        "title": "📝 Staff jelentkezés" if hu else "📝 Staff applications",
        "description": (
            "Szeretnél a csapat tagja lenni? Kattints lent a **Jelentkezés** gombra, és töltsd ki az űrlapot!"
            if hu else "Want to join the team? Click **Apply** below and fill in the form!"),
        "requirements_title": "Feltételek" if hu else "Requirements",
        "requirements": "",          # the server's own text, one requirement per line; empty = not shown
        "button_label": "Jelentkezés" if hu else "Apply",
        "panel_style": "button",
        "positions": [],
        "select_placeholder": "Válassz pozíciót…" if hu else "Choose a position…",
        "color": "#8B5CF6",
        "questions": [{"label": q, "placeholder": p, "long": long, "required": True}
                      for q, p, long in DEFAULT_QUESTIONS["hu" if hu else "en"]],
        "dm_enabled": True,
        "accept_message": (
            "🎉 Gratulálunk, {user}! Elfogadtuk a staff jelentkezésedet a(z) **{server}** szerveren."
            if hu else "🎉 Congratulations, {user}! Your staff application on **{server}** was accepted."),
        "reject_message": (
            "Sajnos most elutasítottuk a staff jelentkezésedet a(z) **{server}** szerveren.\nIndok: {reason}"
            if hu else "Unfortunately your staff application on **{server}** was declined.\nReason: {reason}"),
    }


def _snowflake(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 10 ** 14 <= value < 10 ** 22:
        return value
    if isinstance(value, str) and value.isdigit() and 15 <= len(value) <= 22:
        return int(value)
    return None


def _int_in(value: Any, lo: int, hi: int, fallback: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return fallback
    return max(lo, min(hi, value))


def parse_config(raw: str | None, lang: str) -> dict[str, Any]:
    """Stored JSON → full config with defaults; tolerant of old or damaged data."""
    cfg = default_config(lang)
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in ("panel_channel_id", "panel_message_id", "panel_message_channel_id", "review_channel_id",
                "ping_role_id", "reviewer_role_id", "required_role_id", "blocked_role_id"):
        if key in data:
            cfg[key] = _snowflake(data[key])
    if isinstance(data.get("accept_role_ids"), list):
        cfg["accept_role_ids"] = [r for r in (_snowflake(x) for x in data["accept_role_ids"]) if r][:MAX_ACCEPT_ROLES]
    for key in ("enabled", "dm_enabled", "votes_enabled"):
        if isinstance(data.get(key), bool):
            cfg[key] = data[key]
    cfg["min_days"] = _int_in(data.get("min_days"), 0, 365, cfg["min_days"])
    cfg["cooldown_days"] = _int_in(data.get("cooldown_days"), 0, 365, cfg["cooldown_days"])
    cfg["min_account_days"] = _int_in(data.get("min_account_days"), 0, 365, 0)
    cfg["max_pending"] = _int_in(data.get("max_pending"), 0, 365, 0)
    for key in ("title", "description", "button_label", "accept_message", "reject_message"):
        if isinstance(data.get(key), str) and data[key].strip():
            cfg[key] = data[key]
    if isinstance(data.get("requirements_title"), str):
        cfg["requirements_title"] = data["requirements_title"][:100]
    if isinstance(data.get("requirements"), str):
        cfg["requirements"] = data["requirements"][:MAX_REQUIREMENTS]
    elif data:   # saved before the text was the server's own: start with what its panel showed until now
        cfg["requirements"] = "\n".join(old_requirements(cfg, lang))
    if data.get("panel_style") in STYLES:
        cfg["panel_style"] = data["panel_style"]
    if isinstance(data.get("select_placeholder"), str) and data["select_placeholder"].strip():
        cfg["select_placeholder"] = data["select_placeholder"][:150]
    if isinstance(data.get("positions"), list):
        try:
            cfg["positions"] = clean_positions(data["positions"])
        except AppError:
            pass
    if isinstance(data.get("color"), str) and HEX_RE.match(data["color"]):
        cfg["color"] = data["color"]
    if isinstance(data.get("questions"), list):
        try:
            cfg["questions"] = clean_questions(data["questions"])
        except AppError:
            pass
    return cfg


def old_requirements(cfg: dict[str, Any], lang: str) -> list[str]:
    lines = []
    if cfg["min_days"]:
        lines.append(_t(lang, f"Legalább **{cfg['min_days']}** napja vagy a szerveren", f"You have been on the server for at least **{cfg['min_days']}** days"))
    if cfg["cooldown_days"]:
        lines.append(_t(lang, f"Elutasítás után **{cfg['cooldown_days']}** napig nem jelentkezhetsz újra", f"After a decline you can apply again in **{cfg['cooldown_days']}** days"))
    return lines


def requirement_block(cfg: dict[str, Any]) -> str:
    """The requirements exactly as the server wrote them, one bullet per line."""
    lines = [line.strip().removeprefix("•").removeprefix("- ").strip() for line in cfg["requirements"].splitlines()]
    body = "\n".join(f"• {line}" for line in lines if line)
    title = cfg["requirements_title"].strip()
    return f"\n\n**{title}**\n{body}" if body and title else f"\n\n{body}" if body else ""


def clean_questions(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list) or not items:
        raise AppError("Legalább 1 kérdés kell.")
    if len(items) > MAX_QUESTIONS:
        raise AppError("Legfeljebb 5 kérdés lehet (a Discord egy űrlapon ennyit enged).")
    out = []
    for i, q in enumerate(items, 1):
        if not isinstance(q, dict):
            raise AppError("Érvénytelen kérdés.")
        label = q.get("label") if isinstance(q.get("label"), str) else ""
        label = " ".join(label.split())
        if not label:
            raise AppError(f"A(z) {i}. kérdés üres.")
        if len(label) > LABEL_MAX:
            raise AppError(f"A(z) {i}. kérdés túl hosszú (legfeljebb {LABEL_MAX} karakter).")
        placeholder = q.get("placeholder") if isinstance(q.get("placeholder"), str) else ""
        placeholder = " ".join(placeholder.split())
        if len(placeholder) > PLACEHOLDER_MAX:
            raise AppError(f"A(z) {i}. kérdés mintaszövege túl hosszú (legfeljebb {PLACEHOLDER_MAX} karakter).")
        out.append({"label": label, "placeholder": placeholder, "long": q.get("long") is True,
                    "required": q.get("required") is not False})
    return out


def _emoji_ok(value: str) -> bool:
    if not value:
        return True
    if re.fullmatch(r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,22}>", value):
        return True
    return len(value) <= 8 and not any(ch.isalnum() or ch.isspace() for ch in value)


def clean_positions(items: Any) -> list[dict[str, str]]:
    if not isinstance(items, list):
        raise AppError("Érvénytelen pozíció lista.")
    if len(items) > MAX_POSITIONS:
        raise AppError(f"Legfeljebb {MAX_POSITIONS} pozíció lehet.")
    out, seen = [], set()
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise AppError("Érvénytelen pozíció lista.")
        label = " ".join(str(item.get("label") or "").split())
        emoji = str(item.get("emoji") or "").strip()
        desc = " ".join(str(item.get("description") or "").split())
        if not label:
            raise AppError(f"A(z) {i}. pozíció neve üres.")
        if len(label) > 80 or len(desc) > 100:
            raise AppError(f"A(z) {i}. pozíció neve legfeljebb 80, a leírása legfeljebb 100 karakter lehet.")
        if not _emoji_ok(emoji):
            raise AppError(f"A(z) {i}. pozíció emojija érvénytelen (egy emoji vagy <:név:id> kell).")
        if label.lower() in seen:
            raise AppError(f"A(z) „{label}” pozíció kétszer szerepel.")
        seen.add(label.lower())
        entry = {"label": label, "emoji": emoji, "description": desc}
        role_id = _snowflake(item.get("role_id"))
        if role_id:
            entry["role_id"] = str(role_id)   # given on top of the general roles when this position is accepted
        out.append(entry)
    return out


def clean_texts(body: dict[str, Any]) -> dict[str, Any]:
    """Validate the free-text / number part of a dashboard save (ids are checked by the dashboard)."""
    out: dict[str, Any] = {}
    limits = {"title": 256, "description": 2000, "button_label": 80, "accept_message": 1000, "reject_message": 1000}
    names = {"title": "A panel címe", "description": "A panel leírása", "button_label": "A gomb felirata",
             "accept_message": "Az elfogadó üzenet", "reject_message": "Az elutasító üzenet"}
    for key, limit in limits.items():
        value = body.get(key)
        if not isinstance(value, str) or not value.strip():
            raise AppError(f"{names[key]} nem lehet üres.")
        if len(value) > limit:
            raise AppError(f"{names[key]} túl hosszú (legfeljebb {limit} karakter).")
        out[key] = value.strip()
    for key, limit, name in (("requirements_title", 100, "A feltételek címe"), ("requirements", MAX_REQUIREMENTS, "A feltételek szövege")):
        value = body.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise AppError(f"{name} túl hosszú (legfeljebb {limit} karakter).")
        out[key] = value.strip()
    for key in ("min_days", "cooldown_days", "min_account_days", "max_pending"):
        value = body.get(key, 0 if key in ("min_account_days", "max_pending") else None)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 365:
            raise AppError("A napok száma 0 és 365 között lehet.")
        out[key] = value
    for key in ("enabled", "dm_enabled", "votes_enabled"):
        value = body.get(key, True if key == "votes_enabled" else None)
        if not isinstance(value, bool):
            raise AppError("érvénytelen érték")
        out[key] = value
    if body.get("panel_style") not in STYLES:
        raise AppError("érvénytelen érték")
    out["panel_style"] = body["panel_style"]
    placeholder = body.get("select_placeholder")
    if not isinstance(placeholder, str) or not placeholder.strip() or len(placeholder) > 150:
        raise AppError("A legördülő menü felirata 1-150 karakter lehet.")
    out["select_placeholder"] = placeholder.strip()
    out["positions"] = clean_positions(body.get("positions") or [])
    color = body.get("color")
    if not isinstance(color, str) or not HEX_RE.match(color):
        raise AppError("A szín formátuma #RRGGBB legyen.")
    out["color"] = color
    out["questions"] = clean_questions(body.get("questions"))
    return out


def render_dm(template: str, *, user: str, server: str, reason: str | None, lang: str) -> str:
    text = (template.replace("{user}", user).replace("{server}", server)
            .replace("{reason}", reason or _t(lang, "nincs megadva", "not given")))
    return text[:2000]


def parse_answers(raw: str | None) -> list[dict[str, str]]:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [{"q": str(a.get("q", "")), "a": str(a.get("a", ""))} for a in data if isinstance(a, dict)] \
        if isinstance(data, list) else []


def _color(cfg: dict[str, Any]) -> int:
    try:
        return int(cfg["color"][1:], 16)
    except (KeyError, ValueError, TypeError):
        return 0x8B5CF6


# ------------------------------------------------------------------------- Discord UI
def _partial_emoji(value: str) -> discord.PartialEmoji | str | None:
    if not value:
        return None
    if value.startswith("<"):
        return discord.PartialEmoji.from_str(value)
    return value


class ApplyButton(DynamicItem[Button], template=APPLY_TEMPLATE):
    """Panel button; `idx` is the position (None = the single „Jelentkezés” button)."""

    def __init__(self, idx: int | None = None, *, label: str = "Jelentkezés", emoji: str | None = "📝",
                 disabled: bool = False, row: int | None = None) -> None:
        super().__init__(Button(
            label=label[:80], emoji=("🔒" if disabled else _partial_emoji(emoji or "")) or None,
            custom_id=APPLY_ID if idx is None else f"{APPLY_ID}:{idx}", disabled=disabled, row=row,
            style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.primary))
        self.idx = idx

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: Button, match: re.Match[str], /
                             ) -> "ApplyButton":
        return cls(int(match.group("idx")) if match.group("idx") is not None else None)

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        cog = interaction.client.get_cog(COG_NAME)  # type: ignore[union-attr]
        if cog is None:
            await interaction.response.send_message("⚠️ Module unavailable.", ephemeral=True)
            return
        await cog.start_application(interaction, self.idx)


class ApplySelect(DynamicItem[Select], template=SELECT_ID):
    def __init__(self, options: list[discord.SelectOption] | None = None, *, placeholder: str | None = None,
                 disabled: bool = False) -> None:
        super().__init__(Select(custom_id=SELECT_ID, placeholder=(placeholder or None) and placeholder[:150],
                                options=options or [discord.SelectOption(label="-", value="0")],
                                min_values=1, max_values=1, disabled=disabled))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: Select, match: re.Match[str], /
                             ) -> "ApplySelect":
        return cls()

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        cog = interaction.client.get_cog(COG_NAME)  # type: ignore[union-attr]
        values = (interaction.data or {}).get("values") or []  # type: ignore[union-attr]
        if cog is None or not values or not str(values[0]).isdigit():
            await interaction.response.send_message("⚠️ Module unavailable.", ephemeral=True)
            return
        idx = int(values[0])
        await cog.start_application(interaction, idx if idx < 100 else None)


SINGLE = 99   # select value of the single option when no positions are set


def panel_view(cfg: dict[str, Any], lang: str) -> View:
    """The panel's components: one button, one button per position, or a select menu."""
    view = View(timeout=None)
    closed = not cfg["enabled"]
    positions = cfg.get("positions") or []
    if cfg.get("panel_style") == "select":
        if positions:
            options = [discord.SelectOption(label=p["label"][:100], value=str(i), description=p["description"][:100] or None,
                                            emoji=_partial_emoji(p["emoji"])) for i, p in enumerate(positions)]
        else:
            options = [discord.SelectOption(label=cfg["button_label"][:100], value=str(SINGLE), emoji="📝")]
        placeholder = _t(lang, "🔒 A jelentkezés jelenleg zárva", "🔒 Applications are closed") if closed \
            else cfg.get("select_placeholder")
        view.add_item(ApplySelect(options, placeholder=placeholder, disabled=closed))
    elif positions:
        for i, p in enumerate(positions):
            view.add_item(ApplyButton(i, label=p["label"], emoji=p["emoji"] or None, disabled=closed, row=i // 5))
    else:
        view.add_item(ApplyButton(None, label=cfg["button_label"], disabled=closed))
    return view


class ApplicationModal(Modal):
    def __init__(self, cog: "StaffApplicationsCog", cfg: dict[str, Any], lang: str, position: str | None = None) -> None:
        title = _t(lang, "Staff jelentkezés", "Staff application")
        if position:
            title = f"{_t(lang, 'Jelentkezés', 'Apply')}: {position}"
        super().__init__(title=title[:45], timeout=900)
        self.cog, self.lang, self.position = cog, lang, position
        self.inputs: list[tuple[str, TextInput]] = []
        for q in cfg["questions"][:MAX_QUESTIONS]:
            field = TextInput(
                label=q["label"][:LABEL_MAX], placeholder=(q.get("placeholder") or None),
                style=discord.TextStyle.paragraph if q.get("long") else discord.TextStyle.short,
                max_length=LONG_MAX if q.get("long") else SHORT_MAX, required=q.get("required", True))
            self.add_item(field)
            self.inputs.append((q["label"], field))

    async def on_submit(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        answers = [{"q": label, "a": (field.value or "").strip()} for label, field in self.inputs]
        await self.cog.submit(interaction, answers, self.position)


class RejectModal(Modal):
    def __init__(self, cog: "StaffApplicationsCog", app_id: int, lang: str) -> None:
        super().__init__(title=_t(lang, "Jelentkezés elutasítása", "Decline application"), timeout=600)
        self.cog, self.app_id, self.lang = cog, app_id, lang
        self.reason = TextInput(label=_t(lang, "Indok (a tag is megkapja)", "Reason (sent to the member)"),
                                style=discord.TextStyle.paragraph, required=False, max_length=500)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        await interaction.response.defer(ephemeral=True)
        result = await self.cog.decide(interaction.guild, self.app_id, accept=False,
                                       reason=(self.reason.value or "").strip() or None,
                                       moderator_id=interaction.user.id)
        await interaction.followup.send(self.cog.result_text(result, self.lang), ephemeral=True)


class ReviewButton(DynamicItem[Button], template=REVIEW_TEMPLATE):
    def __init__(self, action: str, app_id: int, lang: str = "hu") -> None:
        hu, en, emoji, style = {
            "accept": ("Elfogadás", "Accept", "✅", discord.ButtonStyle.success),
            "reject": ("Elutasítás", "Decline", "❌", discord.ButtonStyle.danger),
            "up": ("Mellette", "For", "👍", discord.ButtonStyle.secondary),
            "down": ("Ellene", "Against", "👎", discord.ButtonStyle.secondary),
            "interview": ("Interjú", "Interview", "💬", discord.ButtonStyle.primary),
        }[action]
        super().__init__(Button(
            label=_t(lang, hu, en), emoji=emoji, style=style, row=0 if action in ("accept", "reject") else 1,
            custom_id=f"vantiq:staffapp:{action}:{app_id}"))
        self.action, self.app_id = action, app_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: Button, match: re.Match[str], /
                             ) -> "ReviewButton":
        return cls(match.group("action"), int(match.group("app_id")))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        cog = interaction.client.get_cog(COG_NAME)  # type: ignore[union-attr]
        if cog is None or interaction.guild is None:
            await interaction.response.send_message("⚠️ Module unavailable.", ephemeral=True)
            return
        await cog.review_click(interaction, self.action, self.app_id)


def review_view(app_id: int, lang: str, votes: bool = True) -> View:
    view = View(timeout=None)
    for action in ("accept", "reject", *(("up", "down") if votes else ()), "interview"):
        view.add_item(ReviewButton(action, app_id, lang))
    return view


# ------------------------------------------------------------------------- the cog
class StaffApplicationsCog(commands.Cog, name=COG_NAME):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._locks: dict[tuple[int, int], asyncio.Lock] = defaultdict(asyncio.Lock)

    async def cog_load(self) -> None:
        try:
            self.bot.add_dynamic_items(ApplyButton, ApplySelect, ReviewButton)
        except Exception:  # pragma: no cover - never block the other modules
            logger.exception("Staff jelentkezés gombjainak regisztrálása sikertelen.")

    async def cog_unload(self) -> None:
        try:
            self.bot.remove_dynamic_items(ApplyButton, ApplySelect, ReviewButton)
        except Exception:  # pragma: no cover
            pass

    # ---------------------------------------------------------------- config
    async def lang(self, guild_id: int) -> str:
        return await self.bot.db.get_language(guild_id)

    async def config(self, guild_id: int) -> dict[str, Any]:
        return parse_config(await self.bot.db.get_staff_app_config(guild_id), await self.lang(guild_id))

    async def save_config(self, guild_id: int, cfg: dict[str, Any]) -> None:
        await self.bot.db.set_staff_app_config(guild_id, json.dumps(cfg, ensure_ascii=False))

    @staticmethod
    def text_channel(guild: discord.Guild, channel_id: int | None) -> discord.TextChannel | None:
        ch = guild.get_channel(channel_id) if channel_id else None
        return ch if isinstance(ch, discord.TextChannel) else None

    @staticmethod
    def accept_roles(guild: discord.Guild, cfg: dict[str, Any], position: str | None = None) -> list[discord.Role]:
        ids = list(cfg["accept_role_ids"])
        if position:
            ids += [int(p["role_id"]) for p in cfg.get("positions") or [] if p["label"] == position and p.get("role_id")]
        roles = [guild.get_role(r) for r in dict.fromkeys(ids)]
        return [r for r in roles if r is not None and not r.is_default() and not r.managed]

    def problems(self, guild: discord.Guild, cfg: dict[str, Any]) -> list[str]:
        """Setup issues shown on the dashboard (Hungarian source strings)."""
        out: list[str] = []
        me = guild.me
        if not self.text_channel(guild, cfg["review_channel_id"]):
            out.append("Nincs beállítva ellenőrző csatorna - ide érkeznek a jelentkezések.")
        if not self.text_channel(guild, cfg["panel_channel_id"]):
            out.append("Nincs beállítva a panel csatornája.")
        for key in ("panel_channel_id", "review_channel_id"):
            ch = self.text_channel(guild, cfg[key])
            if ch and me:
                perms = ch.permissions_for(me)
                if not (perms.view_channel and perms.send_messages and perms.embed_links):
                    out.append(f"A botnak nincs joga üzenetet küldeni ide: #{ch.name}")
        roles = self.accept_roles(guild, cfg)
        if roles and me:
            if not me.guild_permissions.manage_roles:
                out.append("A botnak nincs Rangok kezelése joga, ezért elfogadáskor nem tud rangot adni.")
            else:
                for role in roles:
                    if role >= me.top_role:
                        out.append(f"A(z) @{role.name} rang a bot rangja felett van - húzd a bot rangját fölé.")
        return out

    # ---------------------------------------------------------------- panel
    def panel_embed(self, guild: discord.Guild, cfg: dict[str, Any], lang: str) -> discord.Embed:
        desc = cfg["description"] + requirement_block(cfg)
        if not cfg["enabled"]:
            desc += "\n\n" + _t(lang, "🔒 **A jelentkezés jelenleg zárva.**", "🔒 **Applications are currently closed.**")
        embed = discord.Embed(title=cfg["title"][:256], description=desc[:4096],
                              color=_color(cfg) if cfg["enabled"] else 0x6B7280)
        embed.set_footer(text=guild.name)
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        return embed

    async def publish_panel(self, guild: discord.Guild) -> str:
        """Send (or update) the panel. Returns a Hungarian status message; raises AppError on failure."""
        cfg = await self.config(guild.id)
        lang = await self.lang(guild.id)
        channel = self.text_channel(guild, cfg["panel_channel_id"])
        if channel is None:
            raise AppError("Előbb válaszd ki a panel csatornáját, és mentsd el.")
        embed = self.panel_embed(guild, cfg, lang)
        view = panel_view(cfg, lang)
        old_channel = self.text_channel(guild, cfg["panel_message_channel_id"])
        if cfg["panel_message_id"] and old_channel and old_channel.id == channel.id:
            try:
                msg = await channel.fetch_message(cfg["panel_message_id"])
                await msg.edit(embed=embed, view=view)
                return "A panel frissítve."
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                raise AppError(f"A panelt nem sikerült frissíteni: {exc.text or exc}") from exc
        try:
            msg = await channel.send(embed=embed, view=view)
        except discord.Forbidden as exc:
            raise AppError(f"A botnak nincs joga üzenetet küldeni ide: #{channel.name}") from exc
        except discord.HTTPException as exc:
            raise AppError(f"A panelt nem sikerült elküldeni: {exc.text or exc}") from exc
        if cfg["panel_message_id"] and old_channel and old_channel.id != channel.id:
            try:  # the panel moved: remove the old copy
                old = await old_channel.fetch_message(cfg["panel_message_id"])
                await old.delete()
            except discord.HTTPException:
                pass
        cfg["panel_message_id"], cfg["panel_message_channel_id"] = msg.id, channel.id
        await self.save_config(guild.id, cfg)
        return "A panel kiküldve."

    async def refresh_panel(self, guild: discord.Guild) -> None:
        """Update an already published panel (after opening/closing or editing the texts)."""
        cfg = await self.config(guild.id)
        channel = self.text_channel(guild, cfg["panel_message_channel_id"])
        if not cfg["panel_message_id"] or channel is None:
            return
        try:
            msg = await channel.fetch_message(cfg["panel_message_id"])
            lang = await self.lang(guild.id)
            await msg.edit(embed=self.panel_embed(guild, cfg, lang), view=panel_view(cfg, lang))
        except discord.NotFound:
            cfg["panel_message_id"] = cfg["panel_message_channel_id"] = None
            await self.save_config(guild.id, cfg)
        except discord.HTTPException as exc:
            logger.warning("Staff panel frissítése sikertelen (guild=%d): %s", guild.id, exc)

    async def set_enabled(self, guild: discord.Guild, enabled: bool) -> None:
        cfg = await self.config(guild.id)
        cfg["enabled"] = enabled
        await self.save_config(guild.id, cfg)
        await self.refresh_panel(guild)

    # ---------------------------------------------------------------- applying
    async def eligibility(self, member: discord.Member, cfg: dict[str, Any], lang: str) -> str | None:
        """None if the member may apply now, else the reason (in the guild's language)."""
        roles = self.accept_roles(member.guild, cfg)
        if roles and any(r in member.roles for r in roles):
            return _t(lang, "✅ Már tagja vagy a staffnak.", "✅ You are already on the staff.")
        if cfg["min_days"] and member.joined_at:
            days = (datetime.now(timezone.utc) - member.joined_at).days
            if days < cfg["min_days"]:
                ready = int(member.joined_at.timestamp()) + cfg["min_days"] * 86400
                return _t(lang, f"⏳ Legalább {cfg['min_days']} napja tagnak kell lenned. Jelentkezhetsz: <t:{ready}:R>.",
                          f"⏳ You must be a member for at least {cfg['min_days']} days. You can apply <t:{ready}:R>.")
        created = getattr(member, "created_at", None)
        if cfg.get("min_account_days") and isinstance(created, datetime) and \
                (datetime.now(timezone.utc) - created).days < cfg["min_account_days"]:
            return _t(lang, f"⏳ A fiókodnak legalább {cfg['min_account_days']} naposnak kell lennie.",
                      f"⏳ Your account must be at least {cfg['min_account_days']} days old.")
        have = {r.id for r in member.roles}
        if cfg.get("required_role_id") and member.guild.get_role(cfg["required_role_id"]) and cfg["required_role_id"] not in have:
            return _t(lang, f"🔒 A jelentkezéshez <@&{cfg['required_role_id']}> rang kell.",
                      f"🔒 You need the <@&{cfg['required_role_id']}> role to apply.")
        if cfg.get("blocked_role_id") and cfg["blocked_role_id"] in have:
            return _t(lang, "🚫 Jelenleg nem jelentkezhetsz.", "🚫 You can't apply at the moment.")
        last = await self.bot.db.latest_staff_application(member.guild.id, member.id)
        if last and last["status"] == "pending":
            return _t(lang, "⏳ Már van elbírálás alatt lévő jelentkezésed - türelem, hamarosan választ kapsz!",
                      "⏳ You already have an application under review - please wait for an answer!")
        if last and last["status"] == "rejected" and cfg["cooldown_days"] and last.get("decided_at"):
            again = int(last["decided_at"]) + cfg["cooldown_days"] * 86400
            if again > time.time():
                return _t(lang, f"⏳ Elutasítás után {cfg['cooldown_days']} napig nem jelentkezhetsz. Újra: <t:{again}:R>.",
                          f"⏳ After a decline you have to wait {cfg['cooldown_days']} days. Again <t:{again}:R>.")
        return None

    async def start_application(self, interaction: discord.Interaction, idx: int | None = None) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message("❌ Server only.", ephemeral=True)
            return
        lang = await self.lang(guild.id)
        cfg = await self.config(guild.id)
        if not cfg["enabled"]:
            await interaction.response.send_message(
                _t(lang, "🔒 A jelentkezés jelenleg zárva.", "🔒 Applications are currently closed."), ephemeral=True)
            return
        if self.text_channel(guild, cfg["review_channel_id"]) is None:
            await interaction.response.send_message(_t(
                lang, "⚠️ A jelentkezés még nincs teljesen beállítva. Szólj a staffnak!",
                "⚠️ Applications are not fully set up yet. Please tell the staff!"), ephemeral=True)
            return
        reason = await self.eligibility(member, cfg, lang)
        if reason:
            await interaction.response.send_message(reason, ephemeral=True)
            return
        position = None
        if idx is not None and idx != SINGLE:
            positions = cfg.get("positions") or []
            if idx >= len(positions):
                await interaction.response.send_message(_t(
                    lang, "⚠️ Ez a pozíció már nem létezik. Válassz újra!", "⚠️ This position no longer exists. Pick again!"),
                    ephemeral=True)
                return
            position = positions[idx]["label"]
        await interaction.response.send_modal(ApplicationModal(self, cfg, lang, position))

    async def submit(self, interaction: discord.Interaction, answers: list[dict[str, str]],
                     position: str | None = None) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            return
        lang = await self.lang(guild.id)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._locks[(guild.id, member.id)]:  # double submit → one application
            cfg = await self.config(guild.id)
            reason = None if cfg["enabled"] else _t(lang, "🔒 A jelentkezés közben lezárult.",
                                                    "🔒 Applications were closed in the meantime.")
            reason = reason or await self.eligibility(member, cfg, lang)
            if reason:
                await interaction.followup.send(reason, ephemeral=True)
                return
            app_id = await self.bot.db.add_staff_application(
                guild.id, member.id, str(member), json.dumps(answers, ensure_ascii=False), position)
        logger.info("Új staff jelentkezés #%d (guild=%d, user=%d)", app_id, guild.id, member.id)
        await self.post_review(guild, app_id, cfg, lang)
        if cfg.get("max_pending"):
            row = await self.bot.db.fetch_one(
                "SELECT COUNT(*) AS n FROM staff_applications WHERE guild_id = ? AND status = 'pending'", (guild.id,))
            if row and row["n"] >= cfg["max_pending"]:  # enough to review: close the form automatically
                await self.set_enabled(guild, False)
        await interaction.followup.send(_t(
            lang, "✅ Elküldtük a jelentkezésedet! " + ("A választ DM-ben kapod meg." if cfg["dm_enabled"]
                                                        else "A staff hamarosan átnézi."),
            "✅ Your application was sent! " + ("You will get the answer in DM." if cfg["dm_enabled"]
                                               else "The staff will review it soon.")), ephemeral=True)

    # ---------------------------------------------------------------- review message
    def review_embed(self, guild: discord.Guild, app: dict[str, Any], lang: str) -> discord.Embed:
        status = app["status"]
        member = guild.get_member(int(app["user_id"]))
        embed = discord.Embed(title=_t(lang, f"📝 Staff jelentkezés #{app['id']}", f"📝 Staff application #{app['id']}"),
                              color=COLORS.get(status, 0x8B5CF6),
                              timestamp=datetime.fromtimestamp(int(app["created_at"]), timezone.utc))
        name = str(member) if member else (app.get("user_name") or str(app["user_id"]))
        if member:
            embed.set_author(name=name, icon_url=member.display_avatar.url)
            embed.set_thumbnail(url=member.display_avatar.url)
            info = [f"<@{app['user_id']}> (`{app['user_id']}`)"]
            if member.joined_at:
                info.append(_t(lang, "Csatlakozott", "Joined") + f": <t:{int(member.joined_at.timestamp())}:R>")
            info.append(_t(lang, "Fiók", "Account") + f": <t:{int(member.created_at.timestamp())}:R>")
            embed.description = "\n".join(info)
        else:
            embed.set_author(name=name)
            embed.description = f"<@{app['user_id']}> (`{app['user_id']}`)\n" + _t(
                lang, "⚠️ Már nincs a szerveren.", "⚠️ No longer on the server.")
        if app.get("position"):
            embed.add_field(name=_t(lang, "Pozíció", "Position"), value=str(app["position"])[:1024], inline=False)
        for ans in parse_answers(app["answers"])[:MAX_QUESTIONS]:
            embed.add_field(name=ans["q"][:256] or "-", value=(ans["a"] or "-")[:1024], inline=False)
        if status == "pending":
            state = _t(lang, "⏳ Elbírálásra vár", "⏳ Waiting for review")
        else:
            who = f" - <@{app['decided_by']}>" if app.get("decided_by") else ""
            state = (_t(lang, "✅ Elfogadva", "✅ Accepted") if status == "accepted"
                     else _t(lang, "❌ Elutasítva", "❌ Declined")) + who
            if app.get("reason"):
                state += "\n" + _t(lang, "Indok", "Reason") + f": {app['reason']}"
        embed.add_field(name=_t(lang, "Állapot", "Status"), value=state[:1024], inline=False)
        embed.set_footer(text=f"Vantiq • ID {app['id']}")
        return embed

    async def post_review(self, guild: discord.Guild, app_id: int, cfg: dict[str, Any], lang: str) -> None:
        channel = self.text_channel(guild, cfg["review_channel_id"])
        app = await self.bot.db.get_staff_application(guild.id, app_id)
        if channel is None or app is None:
            return
        ping = guild.get_role(cfg["ping_role_id"]) if cfg["ping_role_id"] else None
        try:
            msg = await channel.send(
                content=ping.mention if ping else None, embed=self.review_embed(guild, app, lang),
                view=review_view(app_id, lang, cfg.get("votes_enabled", True)),
                allowed_mentions=discord.AllowedMentions(roles=[ping] if ping else False, users=False, everyone=False))
        except discord.HTTPException as exc:  # still on the dashboard
            logger.warning("Staff jelentkezés #%d nem küldhető az ellenőrző csatornába: %s", app_id, exc)
            return
        await self.bot.db.update_staff_application(guild.id, app_id, review_channel_id=channel.id,
                                                   review_message_id=msg.id)

    async def update_review(self, guild: discord.Guild, app: dict[str, Any], lang: str) -> None:
        channel = self.text_channel(guild, app.get("review_channel_id"))
        if channel is None or not app.get("review_message_id"):
            return
        try:
            msg = await channel.fetch_message(int(app["review_message_id"]))
            await msg.edit(embed=self.review_embed(guild, app, lang),
                           view=None if app["status"] != "pending" else review_view(int(app["id"]), lang))
        except Exception as exc:
            logger.info("Staff jelentkezés #%s üzenete nem frissíthető: %s", app.get("id"), exc)

    def can_review(self, member: Any, cfg: dict[str, Any]) -> bool:
        perms = getattr(member, "guild_permissions", None)
        if perms and (perms.administrator or perms.manage_guild):
            return True
        rid = cfg.get("reviewer_role_id")
        return bool(rid and any(r.id == rid for r in getattr(member, "roles", [])))

    async def review_click(self, interaction: discord.Interaction, action: str, app_id: int) -> None:
        guild = interaction.guild
        lang = await self.lang(guild.id)
        cfg = await self.config(guild.id)
        if not self.can_review(interaction.user, cfg):
            await interaction.response.send_message(_t(
                lang, "❌ Jelentkezést csak a staff bírálhat el.", "❌ Only the staff can review applications."),
                ephemeral=True)
            return
        if action in ("up", "down"):
            await self.vote(interaction, app_id, 1 if action == "up" else -1, lang)
            return
        if action == "interview":
            await self.interview(interaction, app_id, cfg, lang)
            return
        if action == "reject":
            await interaction.response.send_modal(RejectModal(self, app_id, lang))
            return
        await interaction.response.defer(ephemeral=True)
        result = await self.decide(guild, app_id, accept=True, reason=None, moderator_id=interaction.user.id)
        await interaction.followup.send(self.result_text(result, lang), ephemeral=True)

    async def vote(self, interaction: discord.Interaction, app_id: int, value: int, lang: str) -> None:
        """One vote per reviewer; pressing the same button again takes it back. The tally is shown on the message."""
        db = self.bot.db
        app = await db.get_staff_application(interaction.guild.id, app_id)
        if app is None or app["status"] != "pending":
            await interaction.response.send_message(self.result_text({"error": "already" if app else "not_found"}, lang), ephemeral=True)
            return
        old = await db.fetch_one("SELECT vote FROM staff_app_votes WHERE app_id = ? AND user_id = ?", (app_id, interaction.user.id))
        if old and old["vote"] == value:
            await db.execute("DELETE FROM staff_app_votes WHERE app_id = ? AND user_id = ?", (app_id, interaction.user.id))
        else:
            await db.execute("INSERT INTO staff_app_votes (app_id, user_id, vote) VALUES (?, ?, ?) "
                             "ON CONFLICT(app_id, user_id) DO UPDATE SET vote = excluded.vote", (app_id, interaction.user.id, value))
        rows = await db.fetch_all("SELECT user_id, vote FROM staff_app_votes WHERE app_id = ?", (app_id,))
        up, down = ([f"<@{r['user_id']}>" for r in rows if r["vote"] == v] for v in (1, -1))
        name = _t(lang, "Szavazatok", "Votes")
        embed = self.review_embed(interaction.guild, app, lang)
        embed.add_field(name=name, value=(f"👍 **{len(up)}** {' '.join(up)}\n👎 **{len(down)}** {' '.join(down)}")[:1024], inline=False)
        await interaction.response.edit_message(embed=embed)

    async def interview(self, interaction: discord.Interaction, app_id: int, cfg: dict[str, Any], lang: str) -> None:
        """Private channel with the applicant and the reviewers, next to the review channel."""
        guild = interaction.guild
        app = await self.bot.db.get_staff_application(guild.id, app_id)
        member = guild.get_member(int(app["user_id"])) if app else None
        if member is None:
            await interaction.response.send_message(_t(lang, "❌ A tag már nincs a szerveren.", "❌ The member has left the server."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        allow = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        overwrites: dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False), member: allow, interaction.user: allow}
        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True)
        reviewer = guild.get_role(cfg["reviewer_role_id"]) if cfg.get("reviewer_role_id") else None
        if reviewer:
            overwrites[reviewer] = allow
        review = self.text_channel(guild, cfg["review_channel_id"])
        try:
            channel = await guild.create_text_channel(
                name=f"interview-{app_id}", category=review.category if review else None,
                overwrites=overwrites, reason=f"Staff application #{app_id}")
            await channel.send(_t(
                lang, f"💬 {member.mention}, beszélgessünk a staff jelentkezésedről (#{app_id}). {interaction.user.mention} vezeti az interjút.",
                f"💬 {member.mention}, let's talk about your staff application (#{app_id}). {interaction.user.mention} leads the interview."))
        except discord.HTTPException as exc:
            logger.info("Interjú csatorna nem hozható létre (guild=%s): %s", guild.id, exc)
            await interaction.followup.send(_t(lang, "❌ A botnak Csatornák kezelése jog kell.",
                                               "❌ The bot needs the Manage Channels permission."), ephemeral=True)
            return
        await interaction.followup.send(f"✅ {channel.mention}", ephemeral=True)

    # ---------------------------------------------------------------- decisions
    async def decide(self, guild: discord.Guild | None, app_id: int, *, accept: bool, reason: str | None,
                     moderator_id: int) -> dict[str, Any]:
        """Shared by Discord buttons and the dashboard. Result: {ok, error?, notes[], status}."""
        if guild is None:
            return {"ok": False, "error": "not_found", "notes": []}
        app = await self.bot.db.get_staff_application(guild.id, app_id)
        if app is None:
            return {"ok": False, "error": "not_found", "notes": []}
        status = "accepted" if accept else "rejected"
        reason = (reason or "").strip()[:500] or None
        if not await self.bot.db.decide_staff_application(guild.id, app_id, status, reason, moderator_id):
            return {"ok": False, "error": "already", "notes": [], "status": app["status"]}
        cfg = await self.config(guild.id)
        lang = await self.lang(guild.id)
        notes: list[str] = []
        user_id = int(app["user_id"])
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                member = None
        if accept:
            roles = self.accept_roles(guild, cfg, app.get("position"))
            if member is None:
                notes.append("left")
            elif roles:
                me = guild.me
                giveable = [r for r in roles if me is None or r < me.top_role]
                if len(giveable) < len(roles):
                    notes.append("role_high")
                try:
                    if giveable:
                        await member.add_roles(*giveable, reason=f"Staff jelentkezés #{app_id} elfogadva")
                        notes.append("roles")
                except Exception as exc:
                    logger.warning("Staff rang kiosztása sikertelen (#%d): %s", app_id, exc)
                    notes.append("role_failed")
        if cfg["dm_enabled"]:
            target: Any = member
            if target is None:
                target = self.bot.get_user(user_id)
            text = render_dm(cfg["accept_message"] if accept else cfg["reject_message"],
                             user=getattr(target, "display_name", None) or app.get("user_name") or "",
                             server=guild.name, reason=reason, lang=lang)
            if target is None:
                notes.append("dm_failed")
            else:
                try:
                    await target.send(text)
                    notes.append("dm")
                except Exception as exc:  # closed DMs etc. - the decision itself is already saved
                    logger.info("Staff döntés DM nem küldhető (#%d): %s", app_id, exc)
                    notes.append("dm_failed")
        fresh = await self.bot.db.get_staff_application(guild.id, app_id) or {**app, "status": status}
        await self.update_review(guild, fresh, lang)
        logger.info("Staff jelentkezés #%d: %s (guild=%d, moderator=%d)", app_id, status, guild.id, moderator_id)
        return {"ok": True, "status": status, "notes": notes}

    @staticmethod
    def result_text(result: dict[str, Any], lang: str) -> str:
        if not result.get("ok"):
            if result.get("error") == "already":
                return _t(lang, "ℹ️ Ezt a jelentkezést már elbírálták.", "ℹ️ This application was already reviewed.")
            return _t(lang, "❌ A jelentkezés nem található.", "❌ Application not found.")
        parts = [_t(lang, "✅ Elfogadva.", "✅ Accepted.") if result["status"] == "accepted"
                 else _t(lang, "❌ Elutasítva.", "❌ Declined.")]
        notes = result.get("notes", [])
        texts = {
            "roles": ("A rangokat megkapta.", "Roles were given."),
            "left": ("A tag már nincs a szerveren.", "The member has left the server."),
            "role_high": ("Egy rang a bot rangja felett van, azt nem tudta kiosztani.",
                          "A role is above the bot's role and could not be given."),
            "role_failed": ("A rangot nem sikerült kiosztani (jogosultság).", "Could not give the role (permissions)."),
            "dm": ("DM elküldve.", "DM sent."),
            "dm_failed": ("DM-et nem tudtam küldeni (zárt DM).", "Could not send a DM (closed DMs)."),
        }
        parts += [_t(lang, *texts[n]) for n in notes if n in texts]
        return " ".join(parts)

    # ---------------------------------------------------------------- dashboard helpers
    def describe(self, guild: discord.Guild, app: dict[str, Any]) -> dict[str, Any]:
        member = guild.get_member(int(app["user_id"]))
        mod = guild.get_member(int(app["decided_by"])) if app.get("decided_by") else None
        return {
            "id": app["id"],
            "user_id": str(app["user_id"]),
            "user_name": member.display_name if member else (app.get("user_name") or str(app["user_id"])),
            "user_tag": str(member) if member else (app.get("user_name") or ""),
            "avatar": member.display_avatar.url if member else None,
            "in_guild": member is not None,
            "joined_at": int(member.joined_at.timestamp()) if member and member.joined_at else None,
            "answers": parse_answers(app["answers"]),
            "position": app.get("position"),
            "status": app["status"],
            "reason": app.get("reason"),
            "decided_by": (mod.display_name if mod else str(app["decided_by"])) if app.get("decided_by") else None,
            "created_at": int(app["created_at"]),
            "decided_at": int(app["decided_at"]) if app.get("decided_at") else None,
        }

    async def remove(self, guild: discord.Guild, app_id: int) -> bool:
        app = await self.bot.db.get_staff_application(guild.id, app_id)
        if app is None:
            return False
        channel = self.text_channel(guild, app.get("review_channel_id"))
        if channel and app.get("review_message_id") and app["status"] == "pending":
            try:  # a deleted pending application must not stay clickable on Discord
                msg = await channel.fetch_message(int(app["review_message_id"]))
                await msg.edit(view=None)
            except discord.HTTPException:
                pass
        return await self.bot.db.delete_staff_application(guild.id, app_id)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(StaffApplicationsCog(bot))
