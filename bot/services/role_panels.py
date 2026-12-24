"""
Vantiq - gombos rang panelek (Button Roles) üzleti logikája
==========================================================
Közös réteg a /rolepanel parancsok
(bot/cogs/reaction_roles.py) és a persistent gomb (bot/views/role_views.py) számára,
így a validáció mindenhol ugyanaz, és nem csak a frontendben fut.

- custom_id: ``vantiq:rolepanel:<panel_id>:<button_id>`` - stabil, restart után is ugyanaz.
  A role ID-t sosem a custom_id-ből vesszük: a panel/gomb párost a DB-ből olvassuk vissza.
- Rang hierarchia: kiosztás előtt minden kattintásnál újra ellenőrizzük (a hierarchia a panel
  létrehozása után megváltozhat).
- Meowcord / Spacebar: a külső embed kép URL-eket a kliens nem jeleníti meg, ezért custom
  instance-en a thumbnail / kép csatolmányként megy ki (``attachment://``), ehhez Attach Files kell.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

import aiohttp
import discord

from config import Config
from bot.core.reply_language import literal
from bot.services.image_fetch import safe_image_source_label

if TYPE_CHECKING:
    from bot.core.bot import CommunityBot

logger = logging.getLogger("bot.role_panels")

# Discord-kompatibilis component limitek: 5 sor x 5 gomb / üzenet
MAX_BUTTONS = 25
BUTTONS_PER_ROW = 5
MAX_PANELS_PER_GUILD = 50
NAME_MAX = 100
TITLE_MAX = 256
DESCRIPTION_MAX = 4000
FOOTER_MAX = 2048
LABEL_MAX = 80
URL_MAX = 500
DEFAULT_COLOR = 0x5865F2

CUSTOM_ID_PREFIX = "vantiq:rolepanel"
CUSTOM_ID_TEMPLATE = r"vantiq:rolepanel:(?P<panel_id>[0-9]{1,19}):(?P<button_id>[0-9]{1,19})"

BUTTON_STYLES: dict[str, discord.ButtonStyle] = {
    "primary": discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "success": discord.ButtonStyle.success,
    "danger": discord.ButtonStyle.danger,
}

# (discord.Permissions attribútum, Discord UI név)
REQUIRED_CHANNEL_PERMISSIONS: tuple[tuple[str, str], ...] = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
)
ATTACH_FILES = ("attach_files", "Attach Files")

# Self-assign panelen veszélyes jogok: az administrator tiltva, a többire figyelmeztetünk.
DANGEROUS_PERMISSIONS = ("manage_guild", "manage_roles", "manage_channels", "ban_members", "kick_members",
                         "manage_messages", "mention_everyone", "moderate_members", "manage_webhooks")

SERVER_LOGS_COG = "Szerver Logok"
LOG_COLOR = 0x9B59B6

PANEL_IMAGE_TIMEOUT = 10.0
PANEL_IMAGE_MAX_BYTES = 8 * 1024 * 1024


def make_custom_id(panel_id: int, button_id: int) -> str:
    return f"{CUSTOM_ID_PREFIX}:{panel_id}:{button_id}"


def _q(name: str) -> str:
    return discord.utils.escape_markdown(name)


# =============================================================================
# Ellenőrzések
# =============================================================================

@dataclass(frozen=True, slots=True)
class RoleCheck:
    ok: bool
    code: str = "ok"
    message: str = ""


def check_role_assignable(guild: discord.Guild, role: discord.Role | None,
                          bot_member: discord.Member | None = None) -> RoleCheck:
    """Ki tudja-e osztani a Vantiq ezt a rangot? (Discord szabályok szerint)"""
    me = bot_member or guild.me
    if role is None or guild.get_role(role.id) is None:
        return RoleCheck(False, "role_missing", "❌ Ez a rang már nem létezik a szerveren.")
    if role.is_default():
        return RoleCheck(False, "everyone", "❌ Az @everyone rang nem osztható ki.")
    if role.managed or role.is_bot_managed() or role.is_integration() or role.is_premium_subscriber():
        return RoleCheck(False, "managed",
                         f"❌ A(z) „{role.name}” rangot egy bot vagy integráció kezeli, kézzel nem osztható ki.")
    if me is None:
        return RoleCheck(False, "bot_missing", "❌ A Vantiq nem található a szerveren.")
    if not me.guild_permissions.manage_roles:
        return RoleCheck(False, "bot_no_manage_roles",
                         "❌ A Vantiqának nincs „Manage Roles” (Rangok kezelése) jogosultsága.")
    if not role < me.top_role:
        return RoleCheck(
            False, "hierarchy",
            "❌ Ezt a rangot a Vantiq nem tudja kiosztani.\n"
            f"Helyezd a Vantiq rangját a „{role.name}” rang fölé a szerver Settings → Roles részében.",
        )
    if role.permissions.administrator:
        return RoleCheck(False, "admin_role",
                         "❌ Administrator joggal rendelkező rang nem tehető önkiszolgáló panelre.")
    return RoleCheck(True)


def check_executor_can_grant(guild: discord.Guild, executor: discord.Member | None, role: discord.Role) -> RoleCheck:
    """A panelt szerkesztő admin sem tehet ki a saját legmagasabb rangjánál magasabb rangot
    (különben Manage Roles joggal Administrator-t adhatna magának egy panelen keresztül)."""
    if executor is None:
        return RoleCheck(False, "executor_missing", "❌ Nem vagy tagja ennek a szervernek.")
    if executor.id == guild.owner_id:
        return RoleCheck(True)
    if not role < executor.top_role:
        return RoleCheck(False, "executor_hierarchy",
                         f"❌ A(z) „{role.name}” rang a te legmagasabb rangodnál nem alacsonyabb, ezért nem teheted panelre.")
    return RoleCheck(True)


def dangerous_permissions(role: discord.Role) -> list[str]:
    return [p for p in DANGEROUS_PERMISSIONS if getattr(role.permissions, p, False)]


def can_manage_panels(member: discord.Member | None, guild: discord.Guild) -> bool:
    """Panel szerkesztés: Manage Roles vagy Administrator (a szerver tulajdonosa mindig)."""
    if member is None:
        return False
    if member.id == guild.owner_id:
        return True
    perms = member.guild_permissions
    return bool(perms.administrator or perms.manage_roles)


def needs_attachments(thumbnail_url: str | None, image_url: str | None) -> bool:
    """Custom instance-en a panel képei csatolmányként mennek ki (Attach Files kell)."""
    return Config.is_custom_instance() and bool(thumbnail_url or image_url)


def missing_channel_permissions(channel: discord.abc.GuildChannel, me: discord.Member, *,
                                attach_files: bool = False) -> list[str]:
    perms = channel.permissions_for(me)
    required = list(REQUIRED_CHANNEL_PERMISSIONS) + ([ATTACH_FILES] if attach_files else [])
    return [label for attr, label in required if not getattr(perms, attr, False)]


def channel_error(channel_name: str, missing: list[str]) -> str:
    return (f"❌ A Vantiq nem tud ebbe a csatornába írni (#{channel_name}).\n\nHiányzó jogosultságok:\n"
            + "\n".join(f"• {m}" for m in missing))


# =============================================================================
# Payload validáció (/rolepanel parancs)
# =============================================================================

@dataclass(slots=True)
class ButtonDraft:
    role_id: int
    label: str
    emoji: str | None
    style: str
    id: int | None = None

    def as_row(self) -> dict[str, Any]:
        return {"id": self.id, "role_id": self.role_id, "label": self.label, "emoji": self.emoji, "style": self.style}


@dataclass(slots=True)
class PanelDraft:
    name: str
    channel_id: int
    title: str
    description: str
    color: int
    thumbnail_url: str | None
    image_url: str | None
    footer: str | None
    exclusive: bool
    buttons: list[ButtonDraft]

    def as_row(self) -> dict[str, Any]:
        return {"channel_id": self.channel_id, "name": self.name, "title": self.title,
                "description": self.description, "color": self.color, "thumbnail_url": self.thumbnail_url,
                "image_url": self.image_url, "footer": self.footer, "exclusive": int(self.exclusive)}

    def button_rows(self) -> list[dict[str, Any]]:
        return [b.as_row() for b in self.buttons]


@dataclass(slots=True)
class PanelValidation:
    draft: PanelDraft | None
    errors: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    channel_missing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.draft is not None


def parse_color(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("érvénytelen szín")
    if isinstance(value, int):
        if 0 <= value <= 0xFFFFFF:
            return value
        raise ValueError("érvénytelen szín")
    if value in (None, ""):
        return DEFAULT_COLOR
    text = str(value).strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", text):
        return int(text, 16)
    raise ValueError("a színt #RRGGBB formában add meg")


def _optional_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("szöveg kell")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"legfeljebb {limit} karakter")
    return value or None


def parse_https_url(value: Any) -> str | None:
    text = _optional_text(value, URL_MAX)
    if text is None:
        return None
    parsed = urlparse(text)
    if parsed.scheme != "https" or not parsed.netloc or " " in text:
        raise ValueError("https:// kezdetű kép link kell")
    return text


_CUSTOM_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:(?P<id>[0-9]{15,21})>")


def parse_emoji(value: Any, emoji_exists: Callable[[int], bool] | None = None) -> str | None:
    """Unicode emoji (🎮) vagy egyedi emoji (<:név:id>); minden más hiba."""
    text = _optional_text(value, 64)
    if text is None:
        return None
    custom = _CUSTOM_EMOJI_RE.fullmatch(text)
    if custom:
        if emoji_exists is not None and not emoji_exists(int(custom.group("id"))):
            raise ValueError("ezt az egyedi emojit a Vantiq nem éri el")
        return text
    if len(text) > 16 or any(c.isspace() for c in text):
        raise ValueError("érvénytelen emoji")
    if not all(ord(c) > 127 or c in "#*0123456789" for c in text) or not any(ord(c) > 0x2000 for c in text):
        raise ValueError("érvénytelen emoji (unicode emoji vagy <:név:id> kell)")
    return text


def _snowflake(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def validate_panel(
    guild: discord.Guild,
    body: dict[str, Any],
    *,
    executor: discord.Member | None,
    emoji_exists: Callable[[int], bool] | None = None,
    existing_button_ids: set[int] | None = None,
) -> PanelValidation:
    """Teljes szerveroldali validáció. A hibák mezőnként (``buttons.<n>.role_id`` stb.) jönnek vissza."""
    errors: dict[str, str] = {}
    warnings: list[str] = []
    result = PanelValidation(draft=None, errors=errors, warnings=warnings)
    me = guild.me

    def text(key: str, limit: int, required: bool = False) -> str:
        try:
            value = _optional_text(body.get(key), limit)
        except ValueError as exc:
            errors[key] = str(exc)
            return ""
        if required and not value:
            errors[key] = "kötelező mező"
        return value or ""

    title = text("title", TITLE_MAX, required=True)
    description = text("description", DESCRIPTION_MAX)
    footer = text("footer", FOOTER_MAX) or None
    name = text("name", NAME_MAX) or title[:NAME_MAX] or "Role panel"

    try:
        color = parse_color(body.get("color"))
    except ValueError as exc:
        errors["color"] = str(exc)
        color = DEFAULT_COLOR

    urls: dict[str, str | None] = {}
    for key in ("thumbnail_url", "image_url"):
        try:
            urls[key] = parse_https_url(body.get(key))
        except ValueError as exc:
            errors[key] = str(exc)
            urls[key] = None

    exclusive = body.get("exclusive", False)
    if not isinstance(exclusive, bool):
        errors["exclusive"] = "igaz/hamis érték kell"
        exclusive = False

    # --- csatorna + bot jogosultságok
    channel_id = _snowflake(body.get("channel_id"))
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel_id is None:
        errors["channel_id"] = "válassz csatornát"
    elif not isinstance(channel, discord.TextChannel):
        errors["channel_id"] = "a csatorna nem található ezen a szerveren (szöveges csatorna kell)"
    elif me is not None:
        missing = missing_channel_permissions(
            channel, me, attach_files=needs_attachments(urls["thumbnail_url"], urls["image_url"]))
        if missing:
            result.channel_missing = missing
            errors["channel_id"] = channel_error(channel.name, missing)

    # --- gombok
    raw_buttons = body.get("buttons")
    buttons: list[ButtonDraft] = []
    if not isinstance(raw_buttons, list) or not raw_buttons:
        errors["buttons"] = "adj hozzá legalább egy rang gombot"
        raw_buttons = []
    elif len(raw_buttons) > MAX_BUTTONS:
        errors["buttons"] = f"legfeljebb {MAX_BUTTONS} gomb lehet egy panelen"
        raw_buttons = raw_buttons[:MAX_BUTTONS]

    seen_roles: set[int] = set()
    seen_ids: set[int] = set()
    for i, raw in enumerate(raw_buttons):
        prefix = f"buttons.{i}"
        if not isinstance(raw, dict):
            errors[prefix] = "érvénytelen gomb"
            continue
        role_id = _snowflake(raw.get("role_id"))
        role = guild.get_role(role_id) if role_id else None
        if role_id is None:
            errors[f"{prefix}.role_id"] = "válassz rangot"
        else:
            check = check_role_assignable(guild, role, me)
            if check.ok and role is not None:
                check = check_executor_can_grant(guild, executor, role)
            if not check.ok:
                errors[f"{prefix}.role_id"] = check.message
            elif role_id in seen_roles:
                errors[f"{prefix}.role_id"] = "ez a rang már szerepel a panelen"
            elif role is not None:
                danger = dangerous_permissions(role)
                if danger:
                    warnings.append(f"⚠️ A(z) „{role.name}” rang veszélyes jogokat ad: {', '.join(danger)}")
            if role_id is not None:
                seen_roles.add(role_id)

        try:
            label = _optional_text(raw.get("label"), LABEL_MAX) or ""
        except ValueError as exc:
            errors[f"{prefix}.label"] = str(exc)
            label = ""
        try:
            emoji = parse_emoji(raw.get("emoji"), emoji_exists)
        except ValueError as exc:
            errors[f"{prefix}.emoji"] = str(exc)
            emoji = None
        if not label and not emoji and f"{prefix}.emoji" not in errors:
            errors[f"{prefix}.label"] = "adj meg feliratot vagy emojit"

        style = raw.get("style") or "secondary"
        if style not in BUTTON_STYLES:
            errors[f"{prefix}.style"] = "érvénytelen gomb stílus"
            style = "secondary"

        bid = _snowflake(raw.get("id"))
        if bid is not None and (existing_button_ids is None or bid not in existing_button_ids or bid in seen_ids):
            bid = None  # foreign / duplicate ID -> new button, never rebinds another panel's custom_id
        if bid is not None:
            seen_ids.add(bid)
        buttons.append(ButtonDraft(role_id=role_id or 0, label=label, emoji=emoji, style=style, id=bid))

    result.draft = PanelDraft(
        name=name, channel_id=channel_id or 0, title=title, description=description, color=color,
        thumbnail_url=urls["thumbnail_url"], image_url=urls["image_url"], footer=footer,
        exclusive=exclusive, buttons=buttons,
    )
    return result


# =============================================================================
# Megjelenítés + közzététel
# =============================================================================

class PanelPublishError(Exception):
    """Felhasználónak megjeleníthető (magyar) hibaüzenettel."""

    def __init__(self, message: str, *, field: str = "channel_id", missing: list[str] | None = None) -> None:
        super().__init__(message)
        self.field = field
        self.missing = missing or []


def build_embed(panel: dict[str, Any], *, thumbnail: str | None = None, image: str | None = None) -> discord.Embed:
    embed = discord.Embed(
        title=panel.get("title") or None,
        description=panel.get("description") or None,
        color=int(panel.get("color") or DEFAULT_COLOR),
    )
    thumb = thumbnail or panel.get("thumbnail_url")
    img = image or panel.get("image_url")
    if thumb:
        embed.set_thumbnail(url=thumb)
    if img:
        embed.set_image(url=img)
    if panel.get("footer"):
        embed.set_footer(text=panel["footer"])
    return embed


async def _download_panel_image(url: str, stem: str) -> discord.File:
    """SSRF-védett letöltés (csak publikus IP, méret + típus ellenőrzés)."""
    from bot.services.image_fetch import ImageDownloadError, PublicOnlyResolver, download_image

    connector = aiohttp.TCPConnector(resolver=PublicOnlyResolver(), limit=2)
    async with aiohttp.ClientSession(connector=connector, trust_env=False) as session:
        try:
            img = await download_image(session, url, timeout=PANEL_IMAGE_TIMEOUT, max_bytes=PANEL_IMAGE_MAX_BYTES)
        except ImageDownloadError as exc:
            logger.info("Panel kép letöltése sikertelen (%s): %s", safe_image_source_label(url), exc)
            raise PanelPublishError("❌ A panel képe nem tölthető le (https kép link kell, max 8 MB).",
                                    field="image_url" if stem == "image" else "thumbnail_url") from exc
    return discord.File(io.BytesIO(img.data), filename=f"panel_{stem}.{img.extension}")


async def render_panel(panel: dict[str, Any]) -> tuple[discord.Embed, discord.ui.View, list[discord.File]]:
    from bot.views.role_views import build_panel_view

    files: list[discord.File] = []
    thumb = image = None
    if needs_attachments(panel.get("thumbnail_url"), panel.get("image_url")):
        if panel.get("thumbnail_url"):
            f = await _download_panel_image(panel["thumbnail_url"], "thumbnail")
            files.append(f)
            thumb = f"attachment://{f.filename}"
        if panel.get("image_url"):
            f = await _download_panel_image(panel["image_url"], "image")
            files.append(f)
            image = f"attachment://{f.filename}"
    return build_embed(panel, thumbnail=thumb, image=image), build_panel_view(panel), files


def preflight(guild: discord.Guild, panel: dict[str, Any]) -> None:
    """Küldés előtti utolsó ellenőrzés a friss cache-ből (raise PanelPublishError)."""
    channel = guild.get_channel(int(panel["channel_id"]))
    if not isinstance(channel, discord.TextChannel):
        raise PanelPublishError("❌ A panel csatornája már nem létezik.")
    me = guild.me
    missing = missing_channel_permissions(
        channel, me, attach_files=needs_attachments(panel.get("thumbnail_url"), panel.get("image_url")))
    if missing:
        raise PanelPublishError(channel_error(channel.name, missing), missing=missing)
    if not panel.get("buttons"):
        raise PanelPublishError("❌ A panelen nincs egy gomb sem.", field="buttons")
    for i, btn in enumerate(panel["buttons"]):
        check = check_role_assignable(guild, guild.get_role(int(btn["role_id"])), me)
        if not check.ok:
            raise PanelPublishError(check.message, field=f"buttons.{i}.role_id")


async def publish_panel(bot: CommunityBot, guild: discord.Guild, panel_id: int, *, resend: bool = False,
                        previous_channel_id: int | None = None) -> discord.Message | discord.PartialMessage:
    """Közzététel. Ha már ki van rakva és ``resend`` hamis, a meglévő üzenetet szerkeszti;
    ha az üzenet eltűnt (vagy resend), újat küld és a régit (ha még megvan) törli.
    ``previous_channel_id``: a régi üzenet csatornája, ha a panel közben másik csatornába került."""
    panel = await bot.db.get_role_panel(panel_id, guild.id)
    if panel is None:
        raise PanelPublishError("❌ A panel nem található.", field="panel")
    preflight(guild, panel)
    channel = guild.get_channel(int(panel["channel_id"]))
    assert isinstance(channel, discord.TextChannel)
    embed, view, files = await render_panel(panel)
    old_id = panel.get("message_id")
    old_channel = guild.get_channel(int(previous_channel_id or panel["channel_id"]))
    if old_channel is not channel:
        resend = True  # a message cannot move between channels

    if old_id and not resend:
        try:
            message = channel.get_partial_message(int(old_id))
            with literal():
                edited = await message.edit(embed=embed, view=view, attachments=files)
            await bot.db.set_role_panel_message(panel_id, channel.id, int(old_id), "published")
            return edited
        except discord.NotFound:
            logger.info("Role panel #%d üzenete már nem létezik, újraküldés.", panel_id)
            files = (await render_panel(panel))[2]  # the failed attempt consumed the file streams
        except discord.HTTPException as exc:
            # Some custom instances reject attachment edits: fall back to a fresh message.
            logger.warning("Role panel #%d szerkesztése sikertelen (%s), újraküldés.", panel_id, exc)
            files = (await render_panel(panel))[2]

    try:
        with literal():   # the server's own words
            message = await channel.send(embed=embed, view=view, files=files)
    except discord.Forbidden as exc:
        raise PanelPublishError("❌ A bot nem tud üzenetet küldeni ebbe a csatornába "
                                f"(#{channel.name}). Ellenőrizd a csatorna jogosultságait.") from exc
    except discord.HTTPException as exc:
        logger.warning("Role panel #%d küldése sikertelen: %s", panel_id, exc)
        raise PanelPublishError(f"❌ A panel küldése sikertelen: {exc.text or exc}") from exc

    await bot.db.set_role_panel_message(panel_id, channel.id, message.id, "published")
    if old_id and int(old_id) != message.id and isinstance(old_channel, discord.TextChannel):
        await delete_panel_message(old_channel, int(old_id))
    return message


async def delete_panel_message(channel: discord.TextChannel, message_id: int) -> bool:
    try:
        await channel.get_partial_message(message_id).delete()
        return True
    except discord.HTTPException:
        return False


async def message_exists(guild: discord.Guild, panel: dict[str, Any]) -> bool | None:
    """True/False ha biztosan tudjuk, None ha nem ellenőrizhető (pl. nincs jog)."""
    if not panel.get("message_id"):
        return None
    channel = guild.get_channel(int(panel["channel_id"]))
    if not isinstance(channel, discord.TextChannel):
        return False
    try:
        await channel.fetch_message(int(panel["message_id"]))
        return True
    except discord.NotFound:
        return False
    except discord.HTTPException:
        return None


# =============================================================================
# Kattintás: rang ki/be kapcsolása
# =============================================================================

@dataclass(slots=True)
class ToggleResult:
    ok: bool
    message: str
    action: str | None = None           # "added" / "removed"
    role: discord.Role | None = None
    removed: list[discord.Role] = field(default_factory=list)


_member_locks: dict[tuple[int, int], asyncio.Lock] = {}


BUSY_MESSAGE = "⏳ Az előző kattintásod még feldolgozás alatt van, várj egy pillanatot."
STALE_MESSAGE = "❌ Ez a panel gomb már nem érvényes (a panelt törölték vagy módosították)."
OUTDATED_MESSAGE = "❌ Ez a panel üzenet elavult. Szólj egy adminisztrátornak, hogy küldje újra a panelt."


async def toggle_panel_role(
    bot: CommunityBot,
    guild: discord.Guild,
    member: discord.Member,
    panel_id: int,
    button_id: int,
    message_id: int | None,
    *,
    allow_missing_message_id: bool = False,
    interaction_channel_id: int | None = None,
) -> ToggleResult:
    """Toggle: nincs rang -> add_roles, van rang -> remove_roles. Exclusive panelen a panel
    többi rangja lekerül. Egy tag egyszerre csak egy kattintást dolgoztathat (dupla kattintás ellen)."""
    key = (guild.id, member.id)
    lock = _member_locks.setdefault(key, asyncio.Lock())
    if lock.locked():  # no await between this check and acquiring: atomic on the event loop
        return ToggleResult(False, BUSY_MESSAGE)
    try:
        async with lock:
            return await _toggle_locked(
                bot, guild, member, panel_id, button_id, message_id,
                allow_missing_message_id=allow_missing_message_id,
                interaction_channel_id=interaction_channel_id,
            )
    finally:
        if not lock.locked() and _member_locks.get(key) is lock:
            del _member_locks[key]


async def _toggle_locked(bot: CommunityBot, guild: discord.Guild, member: discord.Member,
                         panel_id: int, button_id: int, message_id: int | None, *,
                         allow_missing_message_id: bool = False,
                         interaction_channel_id: int | None = None) -> ToggleResult:
    try:
        btn = await bot.db.get_role_panel_button(panel_id, button_id)
        if btn is None or btn["guild_id"] != guild.id:
            return ToggleResult(False, STALE_MESSAGE)
        if btn.get("status") != "published" or not btn.get("message_id"):
            return ToggleResult(False, STALE_MESSAGE)
        if message_id is None:
            # Spacebar/Meowcord sometimes omits the message object entirely. Only the
            # dedicated fallback listener may opt in, and the exact panel/button pair,
            # guild, published state and active message ID are still resolved from DB.
            # Normal DynamicItem dispatch remains strict and rejects a missing message.
            if (not allow_missing_message_id or interaction_channel_id is None
                    or int(btn["channel_id"]) != int(interaction_channel_id)):
                return ToggleResult(False, STALE_MESSAGE)
        elif int(btn["message_id"]) != int(message_id):
            return ToggleResult(False, OUTDATED_MESSAGE)

        role = guild.get_role(int(btn["role_id"]))
        check = check_role_assignable(guild, role)
        if not check.ok or role is None:
            return ToggleResult(False, f"{check.message}\n\n*Szólj egy adminisztrátornak.*")

        has_role = any(r.id == role.id for r in member.roles)
        reason = f"Vantiq role panel #{panel_id}"
        _claim_member_log(bot, guild, member)
        if has_role:
            await member.remove_roles(role, reason=reason)
            return ToggleResult(True, f"➖ A(z) **{_q(role.name)}** rang eltávolítva.", "removed", role)

        removed: list[discord.Role] = []
        if btn["exclusive"]:
            panel_roles = set(await bot.db.get_role_panel_role_ids(panel_id)) - {role.id}
            others = [r for r in member.roles if r.id in panel_roles and check_role_assignable(guild, r).ok]
            if others:
                await member.remove_roles(*others, reason=f"{reason} (exclusive)")
                removed = others
        await member.add_roles(role, reason=reason)
        text = f"✅ Megkaptad a(z) **{_q(role.name)}** rangot."
        if removed:
            text += "\n➖ Levéve: " + ", ".join(f"**{_q(r.name)}**" for r in removed)
        return ToggleResult(True, text, "added", role, removed)
    except discord.Forbidden:
        logger.warning("Role panel #%d: Forbidden a rang módosításakor (guild=%d)", panel_id, guild.id)
        return ToggleResult(False, "❌ A Discord megtagadta a rangmódosítást. "
                                   "Szólj egy adminisztrátornak, hogy ellenőrizze a Vantiq rangját és jogait.")
    except discord.NotFound:
        return ToggleResult(False, "❌ A rang vagy a tagság időközben megszűnt.")
    except discord.HTTPException as exc:
        logger.warning("Role panel #%d: HTTP hiba a rang módosításakor: %s", panel_id, exc)
        return ToggleResult(False, "❌ Nem sikerült módosítani a rangodat, próbáld újra később.")


# =============================================================================
# Server Logs integráció
# =============================================================================

def _logs_cog(bot: CommunityBot) -> Any:
    return bot.get_cog(SERVER_LOGS_COG)


def _claim_member_log(bot: CommunityBot, guild: discord.Guild, member: discord.Member) -> None:
    """A rangváltozást a panel saját logja írja meg: a ServerLogs általános
    „Szerepkör Módosítás” logját erre a tagra elnyomjuk (különben dupla log lenne)."""
    cog = _logs_cog(bot)
    if cog is not None and hasattr(cog, "_register_key"):
        cog._register_key(f"role_update:{guild.id}:{member.id}")


async def server_log(bot: CommunityBot, guild: discord.Guild, *, key: str, title: str, description: str,
                     author: discord.abc.User | None = None, fields: list[tuple[str, str, bool]] | None = None,
                     color: int = LOG_COLOR) -> None:
    cog = _logs_cog(bot)
    if cog is None or not hasattr(cog, "send_log"):
        return
    if hasattr(cog, "_is_duplicate") and cog._is_duplicate(key):
        return
    try:
        await cog.send_log(guild, title=title, description=description, color=color, fields=fields,
                           author=author, footer_extra="Role panel", event="role_panel")
    except Exception:
        logger.debug("Role panel log küldése sikertelen", exc_info=True)


async def log_toggle(bot: CommunityBot, guild: discord.Guild, member: discord.Member, panel_id: int,
                     result: ToggleResult) -> None:
    if not result.ok or result.role is None:
        return
    if result.action == "added":
        title = "🎭 Rang felvéve (role panel)"
        desc = f"{member.mention} felvette a(z) {result.role.mention} rangot a #{panel_id} panelen."
    else:
        title = "🎭 Rang levéve (role panel)"
        desc = f"{member.mention} levette a(z) {result.role.mention} rangot a #{panel_id} panelen."
    fields = [("Tag", f"{member.mention}\n`{member}`", True), ("Rang", result.role.mention, True)]
    if result.removed:
        fields.append(("➖ Levéve (exclusive)", ", ".join(r.mention for r in result.removed), False))
    await server_log(bot, guild, key=f"rolepanel_toggle:{guild.id}:{member.id}:{result.role.id}:{result.action}",
                     title=title, description=desc, author=member, fields=fields)


async def log_panel_change(bot: CommunityBot, guild: discord.Guild, panel: dict[str, Any], action: str,
                           user: discord.abc.User | None) -> None:
    titles = {"created": "🧩 Role panel létrehozva", "edited": "🧩 Role panel módosítva",
              "deleted": "🗑️ Role panel törölve", "published": "📨 Role panel közzétéve"}
    channel = guild.get_channel(int(panel.get("channel_id") or 0))
    fields = [("Panel", f"#{panel['id']} · {panel.get('name') or panel.get('title')}", True),
              ("Csatorna", channel.mention if channel else "-", True),
              ("Gombok", str(len(panel.get("buttons") or [])), True)]
    if user is not None:
        fields.append(("Végrehajtotta", f"{getattr(user, 'mention', '')}\n`{user}`", True))
    await server_log(bot, guild, key=f"rolepanel_{action}:{guild.id}:{panel['id']}", title=titles.get(action, action),
                     description=f"„{panel.get('title') or ''}”", author=user, fields=fields)


# =============================================================================
# JSON
# =============================================================================

def panel_json(panel: dict[str, Any], guild: discord.Guild) -> dict[str, Any]:
    def role_name(rid: int) -> str | None:
        role = guild.get_role(rid)
        return role.name if role else None

    return {
        "id": panel["id"], "name": panel["name"], "title": panel["title"], "description": panel["description"],
        "color": f"#{int(panel['color']):06x}", "thumbnail_url": panel.get("thumbnail_url") or "",
        "image_url": panel.get("image_url") or "", "footer": panel.get("footer") or "",
        "exclusive": bool(panel.get("exclusive")), "channel_id": str(panel["channel_id"]),
        "message_id": str(panel["message_id"]) if panel.get("message_id") else None,
        "status": panel.get("status") or "draft", "created_at": panel.get("created_at"),
        "updated_at": panel.get("updated_at"),
        "buttons": [{"id": b["id"], "role_id": str(b["role_id"]), "role_name": role_name(int(b["role_id"])),
                     "label": b["label"], "emoji": b.get("emoji") or "", "style": b["style"],
                     "custom_id": b.get("custom_id")} for b in panel.get("buttons", [])],
    }


def roles_json(guild: discord.Guild, executor: discord.Member | None) -> list[dict[str, Any]]:
    """Rang lista hierarchia sorrendben, kioszthatóság + ok jelöléssel."""
    out = []
    for role in reversed(guild.roles):
        if role.is_default():
            continue
        check = check_role_assignable(guild, role)
        if check.ok:
            check = check_executor_can_grant(guild, executor, role)
        out.append({"id": str(role.id), "name": role.name, "color": str(role.colour), "position": role.position,
                    "assignable": check.ok, "reason": check.message, "code": check.code,
                    "dangerous": dangerous_permissions(role)})
    return out


def channels_json(guild: discord.Guild) -> list[dict[str, Any]]:
    me = guild.me
    out = []
    for ch in guild.text_channels:
        out.append({"id": str(ch.id), "name": ch.name,
                    "missing": missing_channel_permissions(ch, me) if me else ["View Channel"],
                    "missing_attach": not ch.permissions_for(me).attach_files if me else True})
    return out
