
"""
Main application entry point.
Meowcord / Dawgcord compatibility fixes.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import mimetypes
import os
import re
import signal
import sys

from collections import OrderedDict
from logging.handlers import RotatingFileHandler
from typing import Any, cast

try:
    import truststore  # type: ignore[import-untyped,import-not-found]
    truststore.inject_into_ssl()
except ImportError:
    pass

import discord
import discord.asset
import discord.http
import discord.utils as _du

from config import Config
from bot.core.bot import CommunityBot


# ============================================================
# MEOWCORD API
# ============================================================

_api_base = Config.DISCORD_API_BASE

if _api_base and Config.is_custom_instance():
    _api_base = _api_base.strip()
    if _api_base.startswith("http://") and "localhost" not in _api_base and "127.0.0.1" not in _api_base:
        _api_base = "https://" + _api_base[7:]
    discord.http.Route.BASE = _api_base.rstrip("/")

# Avatars/icons: discord.py hardcodes cdn.discordapp.com, which has no Dawgcord files.
discord.asset.Asset.BASE = Config.DISCORD_CDN_BASE


# ============================================================
# SLASH COMMAND COMPATIBILITY
# ============================================================

def _strip_nulls(payload):
    if not isinstance(payload, list):
        return payload

    for cmd in payload:
        if not isinstance(cmd, dict):
            continue

        for key in ("integration_types", "contexts"):
            if cmd.get(key) is None:
                cmd.pop(key, None)

    return payload


def _fix_response(data):
    if isinstance(data, list):
        for cmd in data:
            if (
                isinstance(cmd, dict)
                and cmd.get("default_member_permissions") == ""
            ):
                cmd["default_member_permissions"] = None

    return data


def _prepare_command_payload(payload):
    """Spacebar validates NUMBER bounds as integers, unlike Discord.

    Drop fractional bounds rather than rounding them (0.25 must not become 1).
    The command's Range transformer and processing job still validate the input.
    Preserve the original payload and native Discord's fractional bounds.
    """
    if not Config.is_custom_instance():
        return payload
    result = _strip_nulls(copy.deepcopy(payload))

    def visit(items):
        for option in items:
            if not isinstance(option, dict):
                continue
            if option.get("type") == 10:  # ApplicationCommandOptionType.number
                for key in ("min_value", "max_value"):
                    value = option.get(key)
                    if isinstance(value, float):
                        if value.is_integer():
                            option[key] = int(value)
                        else:
                            option.pop(key)
            visit(option.get("options", []))

    if isinstance(result, list):
        visit(result)
    return result


_orig_global_upsert = (
    discord.http.HTTPClient.bulk_upsert_global_commands
)

_orig_guild_upsert = (
    discord.http.HTTPClient.bulk_upsert_guild_commands
)


async def _patched_global_upsert(
    self, application_id, payload
):
    data = await _orig_global_upsert(
        self,
        application_id,
        _prepare_command_payload(payload)
    )
    return _fix_response(data)


async def _patched_guild_upsert(
    self, application_id, guild_id, payload
):
    data = await _orig_guild_upsert(
        self,
        application_id,
        guild_id,
        _prepare_command_payload(payload)
    )
    return _fix_response(data)


if Config.is_custom_instance():
    discord.http.HTTPClient.bulk_upsert_global_commands = (
        _patched_global_upsert
    )

    discord.http.HTTPClient.bulk_upsert_guild_commands = (
        _patched_guild_upsert
    )


# ============================================================
# ZSTANDARD GATEWAY
# ============================================================

def _patch_zstd_decompression():
    for name in dir(_du):
        cls = getattr(_du, name, None)

        if not (
            isinstance(cls, type)
            and "zstd" in name.lower()
            and hasattr(cls, "decompress")
        ):
            continue

        if cls.__module__ != _du.__name__:
            continue

        def _decompress(self, data):
            decompressor = self.decompressor

            if getattr(decompressor, "eof", False):
                decompressor = type(decompressor)()
                self.decompressor = decompressor

            try:
                return decompressor.decompress(
                    data
                ).decode("utf-8")

            except EOFError:
                decompressor = type(decompressor)()
                self.decompressor = decompressor

                return decompressor.decompress(
                    data
                ).decode("utf-8")

        try:
            cls.decompress = _decompress
        except TypeError:
            pass


if Config.is_custom_instance():
    _patch_zstd_decompression()


# ============================================================
# AUTO SHARD FIX
# ============================================================

def _patch_ready_shard():
    import discord.state as _ds

    cls = getattr(
        _ds,
        "AutoShardedConnectionState",
        None
    )

    if cls is None or not hasattr(cls, "parse_ready"):
        return

    original = cls.parse_ready

    def patched(self, data):
        if isinstance(data, dict):
            if "shard" not in data:
                data["shard"] = [0, 1]

        return original(self, data)

    cls.parse_ready = patched


if Config.is_custom_instance():
    _patch_ready_shard()


def _patch_guild_partial_update():
    """Spacebar can send guild events without name/icon; discord.py would overwrite the cache with None."""
    original = discord.Guild._from_data

    def patched(self, guild):
        if isinstance(guild, dict) and getattr(self, "name", None):
            if not guild.get("name"):
                guild["name"] = self.name
            for key, attr in (("icon", "_icon"), ("banner", "_banner")):
                if key not in guild:  # an explicit null still removes the icon
                    guild[key] = getattr(self, attr, None)
        return original(self, guild)

    discord.Guild._from_data = patched


if Config.is_custom_instance():
    _patch_guild_partial_update()


# ============================================================
# MEOWCORD MESSAGE_CREATE MEMBER ROLE COMPATIBILITY
# ============================================================

def _patch_message_roles():
    """Convert role objects in MESSAGE_CREATE / MESSAGE_UPDATE member data into role IDs.

    Meowcord can include full role objects in member.roles, whereas
    discord.py expects a list of Snowflake IDs.
    """
    import discord.message

    original = discord.message.Message._handle_member
    logger = logging.getLogger("bot.meowcord.roles")

    def patched_handle_member(self: discord.message.Message, member: Any) -> None:
        # Raw gateway payload; typed as Any because the normalized dict is
        # passed back to discord.py, which expects its MemberPayload TypedDict.
        payload: Any = member
        if isinstance(payload, dict) and isinstance(payload.get("roles"), list):
            roles = payload["roles"]
            if any(isinstance(role, dict) for role in roles):
                fixed_roles = []
                for role in roles:
                    role_id = role.get("id") if isinstance(role, dict) else role
                    if isinstance(role_id, (str, int)) and str(role_id).isdecimal():
                        fixed_roles.append(str(role_id))
                    else:
                        logger.warning("Invalid Meowcord role entry omitted: %r", role)
                payload = {**payload, "roles": fixed_roles}
                logger.debug("Normalized MESSAGE_CREATE member.roles")
        return original(self, cast(Any, payload))

    discord.message.Message._handle_member = patched_handle_member  # type: ignore[method-assign]

    # Message._update (MESSAGE_UPDATE) dispatches through the class-level _HANDLERS
    # list, which still holds the original function; without this, one edited message
    # with role objects crashes the gateway worker and stops the bot.
    handlers = getattr(discord.message.Message, "_HANDLERS", None)
    if isinstance(handlers, list):
        discord.message.Message._HANDLERS = [
            (key, patched_handle_member if key == "member" else handler)
            for key, handler in handlers
        ]


def _normalize_app_command_channel(data: Any) -> Any:
    """Spacebar omits resolved-channel permissions; discord.py indexes the field directly.

    Resolved option channels are only a lookup hint. Actual authorization is checked against
    the bot's effective channel permissions before a command changes or posts anything, so a
    missing value must be treated conservatively as no permissions rather than granting any.
    """
    if isinstance(data, dict) and data.get("permissions") is None:
        data = dict(data)
        data["permissions"] = "0"
    return data


def _patch_app_command_channel_permissions() -> None:
    import discord.app_commands.models as app_models

    cls = getattr(app_models, "AppCommandChannel", None)
    original_init = getattr(cls, "__init__", None) if cls is not None else None
    if original_init is None or getattr(original_init, "_vantiq_permissions_patch", False):
        return

    def patched_init(self, *, state, data, guild_id):
        return original_init(self, state=state, data=_normalize_app_command_channel(data), guild_id=guild_id)

    patched_init._vantiq_permissions_patch = True  # type: ignore[attr-defined]
    cls.__init__ = patched_init


def _normalize_message_thread(data: Any) -> Any:
    """discord.py expects `thread` to be an object when present; Spacebar may send null."""
    if isinstance(data, dict) and "thread" in data and data["thread"] is None:
        data = dict(data)
        data.pop("thread", None)
    return data


def _patch_message_thread_none() -> None:
    """Protect every Message REST/gateway construction path from `thread: null` payloads."""
    original_init = discord.message.Message.__init__
    if getattr(original_init, "_vantiq_thread_null_patch", False):
        return

    def patched_init(self, *, state, channel, data):
        return original_init(self, state=state, channel=channel, data=_normalize_message_thread(data))

    patched_init._vantiq_thread_null_patch = True  # type: ignore[attr-defined]
    discord.message.Message.__init__ = patched_init  # type: ignore[method-assign]


if Config.is_custom_instance():
    _patch_message_roles()
    _patch_message_thread_none()
    _patch_app_command_channel_permissions()


# ============================================================
# INTERACTION PAYLOAD FIX
# ============================================================

def _fix_interaction_payload(payload):
    if not isinstance(payload, dict):
        return payload

    payload = copy.deepcopy(payload)
    data = payload.get("data")

    if not isinstance(data, dict):
        return payload

    # Remove optional null values
    for key in list(data):
        if data[key] is None:
            del data[key]

    # Remove unsupported embed.flags
    embeds = data.get("embeds", [])

    if isinstance(embeds, list):
        for embed in embeds:
            if isinstance(embed, dict):
                # The `type: rich` field is server-generated for normal Discord
                # messages. Some Spacebar/Meowcord validators reject it as an
                # additional property on outbound embed payloads.
                embed.pop("flags", None)
                embed.pop("type", None)

    # Remove unsupported select-menu required
    def fix_components(components):
        if not isinstance(components, list):
            return

        for component in components:
            if not isinstance(component, dict):
                continue

            if component.get("type") in (
                3, 5, 6, 7, 8
            ):
                component.pop("required", None)

            fix_components(
                component.get("components")
            )

    fix_components(data.get("components"))

    return payload


# ============================================================
# INTERACTION RESPONSE COMPATIBILITY
# ============================================================

def _is_interaction_callback(url):
    return (
        "/interactions/" in url
        and url.split("?", 1)[0].endswith("/callback")
    )


def _fallback_callback_response(url, payload):
    match = re.search(
        r"/interactions/(\d+)/[^/]+/callback(?:\?|$)",
        url
    )

    if match is None:
        return None

    data = payload.get("data", {})

    if not isinstance(data, dict):
        data = {}

    return {
        "interaction": {
            "id": match.group(1),
            "response_message_loading": (
                payload.get("type") == 5
            ),
            "response_message_ephemeral": bool(
                data.get("flags", 0) & 64
            )
        },
        "resource": {
            "type": payload.get("type", 4)
        }
    }


# ============================================================
# INTERACTION FOLLOWUP COMPATIBILITY (SPACEBAR)
# ============================================================
# Spacebar treats DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE (defer) as a no-op, so no
# "thinking" message is ever created, and it has no interaction webhook routes
# (/webhooks/{application_id}/{token}). Every followup.send() /
# edit_original_response() therefore fails with 404 Unknown Webhook (10015) and
# the user never sees a reply. On custom instances those requests are re-sent as
# ordinary channel messages through the bot's REST API instead.

_UNKNOWN_WEBHOOK = 10015
_INTERACTION_CONTEXT_LIMIT = 500
_EPHEMERAL_FLAG = 1 << 6
_WEBHOOK_ONLY_FIELDS = ("username", "avatar_url", "thread_name", "applied_tags")
_NO_FALLBACK = object()

_UNKNOWN_WEBHOOK_TEXT_RE = re.compile(r'"code"\s*:\s*10015\b')

_INTERACTION_WEBHOOK_RE = re.compile(
    r"/webhooks/\d+/[^/?]+(?:/messages/(?P<message>@original|\d+))?/?(?:\?|$)"
)


class _InteractionContext:
    __slots__ = ("interaction_id", "channel_id", "http", "original_message_id", "original_loading")

    def __init__(self, interaction_id, channel_id, http):
        self.interaction_id = interaction_id
        self.channel_id = channel_id
        self.http = http
        self.original_message_id: int | None = None
        self.original_loading = False  # the "<bot> is thinking..." message of a defer


def _is_unknown_webhook(exc: discord.HTTPException) -> bool:
    # discord.py only decodes JSON for an exact "application/json" content type;
    # proxies adding "; charset=utf-8" leave exc.code at 0, so check the raw body too.
    if exc.code == _UNKNOWN_WEBHOOK:
        return True
    return isinstance(exc.text, str) and bool(_UNKNOWN_WEBHOOK_TEXT_RE.search(exc.text))


_interaction_contexts: OrderedDict[str, _InteractionContext] = OrderedDict()
_interaction_tokens_by_id: dict[int, str] = {}
_followup_fallback_active = False


def _patch_interaction_tracking():
    """Remember the channel of every interaction token so followups can be redirected."""
    original_init = discord.Interaction.__init__
    logger = logging.getLogger("bot.meowcord.interactions")

    def patched_init(self, *, data, state):
        original_init(self, data=data, state=state)
        try:
            if self.channel_id is None or not self.token:
                return
            _interaction_contexts[self.token] = _InteractionContext(
                self.id, self.channel_id, self._state.http
            )
            _interaction_tokens_by_id[self.id] = self.token
            while len(_interaction_contexts) > _INTERACTION_CONTEXT_LIMIT:
                _, old = _interaction_contexts.popitem(last=False)
                _interaction_tokens_by_id.pop(old.interaction_id, None)
        except Exception:
            logger.debug("Interaction context mentése sikertelen", exc_info=True)

    discord.Interaction.__init__ = patched_init  # type: ignore[method-assign]


if Config.is_custom_instance():
    _patch_interaction_tracking()


async def _record_interaction_original(message: discord.Message) -> None:
    """Spacebar creates type 4 responses as normal messages; remember them as @original."""
    meta = message.interaction_metadata
    if meta is None:
        return
    token = _interaction_tokens_by_id.get(meta.id)
    ctx = _interaction_contexts.get(token) if token else None
    if ctx is not None and ctx.original_message_id is None:
        ctx.original_message_id = message.id
        ctx.original_loading = message.flags.loading


def _strip_embed_flags(payload):
    """Normalize discord.py outgoing message payloads for Meowcord.

    Embed `type` and `flags` are server-generated/unsupported on outbound payloads
    in some Spacebar versions. In a *message* component, `required` is modal-only.
    Keep all supported fields and component IDs intact.
    """
    if not isinstance(payload, dict):
        return payload
    payload = copy.deepcopy(payload)
    embeds = payload.get("embeds")
    if isinstance(embeds, list):
        for embed in embeds:
            if isinstance(embed, dict):
                embed.pop("flags", None)
                embed.pop("type", None)
    def clean(items):
        if not isinstance(items, list):
            return
        for component in items:
            if not isinstance(component, dict):
                continue
            if component.get("type") in (3, 5, 6, 7, 8):
                component.pop("required", None)
            clean(component.get("components"))
    clean(payload.get("components"))
    return payload


_REST_MESSAGE_ROUTES = (
    "/channels/{channel_id}/messages",
    "/channels/{channel_id}/messages/{message_id}",
)


_BAN_ROUTE = "/guilds/{guild_id}/bans/{user_id}"


def _drop_null_fields(payload, method):
    """discord.py sends ``"content": null`` for embed-only messages. Discord ignores it, but
    Meowcord's MessageCreateSchema rejects it with 400 (content must be string), which broke
    every embed-only channel.send / DM (e.g. the /warn DM). On create, nulls carry no meaning."""
    if method != "POST" or not isinstance(payload, dict):
        return payload
    return {key: value for key, value in payload.items() if value is not None}


def _fix_ban_kwargs(route, kwargs):
    """discord.py's Guild.ban sends delete_message_seconds as a query parameter and no JSON
    body. Meowcord validates the body against BanCreateSchema ("In : must be object")."""
    if route.method != "PUT" or getattr(route, "path", None) != _BAN_ROUTE or "json" in kwargs:
        return kwargs
    kwargs = dict(kwargs)
    params = dict(kwargs.pop("params", None) or {})
    body = {}
    if "delete_message_seconds" in params:
        try:
            body["delete_message_seconds"] = int(params["delete_message_seconds"])
        except (TypeError, ValueError):
            pass
    kwargs["json"] = body
    return kwargs


def _sanitize_rest_message_kwargs(route, kwargs):
    """Strip embed.flags from plain REST message create / edit requests (channel.send, message.edit)."""
    if not Config.is_custom_instance():
        return kwargs
    kwargs = _fix_ban_kwargs(route, kwargs)
    if getattr(route, "path", None) not in _REST_MESSAGE_ROUTES or route.method not in ("POST", "PATCH"):
        return kwargs

    kwargs = dict(kwargs)
    if isinstance(kwargs.get("json"), dict):
        kwargs["json"] = _drop_null_fields(_strip_embed_flags(kwargs["json"]), route.method)
    form = kwargs.get("form")
    if form:
        fixed = []
        for field in form:
            # discord.py uploads every file as application/octet-stream; Meowcord stores that
            # type and its client then shows a file card instead of the image
            if field.get("filename") and field.get("content_type") == "application/octet-stream":
                guessed = mimetypes.guess_type(field["filename"])[0]
                if guessed:
                    field = {**field, "content_type": guessed}
            if field.get("name") == "payload_json":
                try:
                    data = json.loads(field["value"])
                    field = {**field, "value": json.dumps(_drop_null_fields(_strip_embed_flags(data), route.method))}
                except (TypeError, ValueError):
                    pass
            fixed.append(field)
        kwargs["form"] = fixed
    return kwargs


def _sanitize_message_payload(payload):
    payload = dict(payload)
    for key in _WEBHOOK_ONLY_FIELDS:
        payload.pop(key, None)

    # Same Meowcord incompatibility as in _fix_interaction_payload
    payload = _strip_embed_flags(payload)

    flags = payload.get("flags")
    if isinstance(flags, int) and flags & _EPHEMERAL_FLAG:
        flags &= ~_EPHEMERAL_FLAG
        if flags:
            payload["flags"] = flags
        else:
            payload.pop("flags", None)

    return payload


def _channel_message_kwargs(kwargs):
    """Convert webhook adapter kwargs into HTTPClient.request kwargs."""
    out = {}
    payload = kwargs.get("payload")
    multipart = kwargs.get("multipart")
    files = kwargs.get("files")

    if multipart:
        form = []
        for field in multipart:
            if field.get("name") == "payload_json":
                try:
                    data = json.loads(field["value"])
                    field = {**field, "value": json.dumps(_sanitize_message_payload(data))}
                except (TypeError, ValueError):
                    pass
            form.append(field)
        out["form"] = form
        if files:
            # The failed webhook attempt has already read the file streams, and
            # HTTPClient.request does not seek on its first try: rewind them here,
            # otherwise the attachment would be uploaded empty.
            for file in files:
                file.reset()
            out["files"] = files
    elif payload is not None:
        out["json"] = _sanitize_message_payload(payload)

    return out


async def _interaction_webhook_fallback(route, ctx, kwargs):
    match = _INTERACTION_WEBHOOK_RE.search(str(getattr(route, "url", "")))
    if match is None:
        return _NO_FALLBACK

    target = match.group("message")
    method = str(route.method).upper()
    http = ctx.http
    body = _channel_message_kwargs(kwargs)

    if target == "@original":
        message_id = ctx.original_message_id
    elif target:
        message_id = int(target)
    else:
        message_id = None

    def message_route(verb, msg_id=None):
        if msg_id is None:
            return discord.http.Route(
                verb, "/channels/{channel_id}/messages", channel_id=ctx.channel_id
            )
        return discord.http.Route(
            verb,
            "/channels/{channel_id}/messages/{message_id}",
            channel_id=ctx.channel_id,
            message_id=msg_id,
        )

    # followup.send() - or editing a deferred response that never produced a message
    if (method == "POST" and target is None) or (method == "PATCH" and message_id is None):
        data = await http.request(message_route("POST"), **body)
        if ctx.original_loading and ctx.original_message_id is not None:
            # A channel message cannot replace the defer's "thinking" message: remove it
            # instead, otherwise the reply shows up twice.
            try:
                await http.request(message_route("DELETE", ctx.original_message_id))
            except discord.HTTPException:
                pass
            ctx.original_message_id = None
            ctx.original_loading = False
        if ctx.original_message_id is None and isinstance(data, dict) and "id" in data:
            ctx.original_message_id = int(data["id"])
        return data

    if method == "PATCH":
        return await http.request(message_route("PATCH", message_id), **body)

    if method == "DELETE":
        if message_id is not None:
            await http.request(message_route("DELETE", message_id))
            if message_id == ctx.original_message_id:
                ctx.original_message_id = None
        return None

    if method == "GET" and message_id is not None:
        return await http.request(message_route("GET", message_id))

    return _NO_FALLBACK


# ============================================================
# HTTP DEBUGGING & PATCHES
# ============================================================

def _redact_interaction_webhook_url(url: str) -> str:
    """Redact interaction/webhook tokens before URLs are written to application logs."""
    return re.sub(r"(/webhooks/\d+/)[^/?#]+", r"\1[REDACTED]", str(url), flags=re.IGNORECASE)


def _patch_http():
    logger = logging.getLogger("bot.debug400")

    from discord.webhook.async_ import (
        AsyncWebhookAdapter
    )

    original_webhook_request = (
        AsyncWebhookAdapter.request
    )

    async def webhook_request(
        self, route, session, *args, **kwargs
    ):
        url = str(getattr(route, "url", ""))
        payload = kwargs.get("payload")

        is_callback = _is_interaction_callback(url)

        if is_callback and isinstance(payload, dict):
            payload = _fix_interaction_payload(payload)
            kwargs["payload"] = payload

        global _followup_fallback_active

        ctx = None
        if not is_callback:
            token = getattr(route, "webhook_token", None)
            ctx = _interaction_contexts.get(token) if token else None

        try:
            result = await original_webhook_request(
                self,
                route,
                session,
                *args,
                **kwargs
            )

            if (
                is_callback
                and isinstance(payload, dict)
                and not isinstance(result, dict)
            ):
                fallback = _fallback_callback_response(
                    url, payload
                )

                if fallback is not None:
                    logger.warning(
                        "Meowcord returned %s instead "
                        "of callback JSON",
                        type(result).__name__
                    )
                    return fallback

            return result

        except discord.NotFound as exc:
            if ctx is None or not _is_unknown_webhook(exc):
                raise

            if not _followup_fallback_active:
                logger.warning(
                    "Interaction followup webhook 10015 (%s %s): %s - a "
                    "válasz normál csatornaüzenetként megy ki.",
                    route.method, _redact_interaction_webhook_url(url), str(exc.text)[:300]
                )
            _followup_fallback_active = True

            result = await _interaction_webhook_fallback(
                route, ctx, kwargs
            )
            if result is _NO_FALLBACK:
                raise
            return result

        except discord.HTTPException as exc:
            if exc.status == 400:
                logger.error(
                    "400 interaction %s payload=%s",
                    _redact_interaction_webhook_url(url),
                    json.dumps(
                        kwargs.get("payload"),
                        ensure_ascii=False,
                        default=str
                    )[:3000]
                )
            raise

    AsyncWebhookAdapter.request = webhook_request

    original_http_request = (
        discord.http.HTTPClient.request
    )

    async def http_request(self, route, **kwargs):
        kwargs = _sanitize_rest_message_kwargs(route, kwargs)
        try:
            return await original_http_request(
                self,
                route,
                **kwargs
            )

        except discord.HTTPException as exc:
            if exc.status == 400:
                logger.error(
                    "400 REST %s %s payload=%s",
                    route.method,
                    _redact_interaction_webhook_url(route.url),
                    str(
                        kwargs.get("json")
                        or kwargs.get("data")
                        or next(
                            (f.get("value") for f in kwargs.get("form") or []
                             if f.get("name") == "payload_json"),
                            None,
                        )
                    )[:3000]
                )
            raise

    discord.http.HTTPClient.request = http_request


if Config.is_custom_instance():
    _patch_http()


# ============================================================
# LOGGING
# ============================================================

def setup_logging():
    log_format = (
        "%(asctime)s [%(levelname)s] "
        "%(name)s: %(message)s"
    )

    date_format = "%Y-%m-%d %H:%M:%S"

    level = getattr(
        logging,
        Config.LOG_LEVEL,
        logging.INFO
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(  # type: ignore[union-attr]
            encoding="utf-8",
            errors="replace"
        )

    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(  # type: ignore[union-attr]
            encoding="utf-8",
            errors="replace"
        )

    console_handler = logging.StreamHandler(
        sys.stdout
    )

    console_handler.setLevel(level)

    console_handler.setFormatter(
        logging.Formatter(
            log_format,
            date_format
        )
    )

    root_logger.addHandler(console_handler)

    file_handler = RotatingFileHandler(
        Config.LOG_FILE,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8"
    )

    file_handler.setLevel(level)

    file_handler.setFormatter(
        logging.Formatter(
            log_format,
            date_format
        )
    )

    root_logger.addHandler(file_handler)

    from bot.core.log_tail import install
    install()   # last warnings for the admin panel

    logging.getLogger(
        "discord.http"
    ).setLevel(logging.WARNING)

    logging.getLogger(
        "discord.gateway"
    ).setLevel(logging.INFO)


# ============================================================
# BOT STARTUP & SHUTDOWN
# ============================================================

async def main():
    setup_logging()

    logger = logging.getLogger("bot.main")

    try:
        Config.validate()

    except ValueError as exc:
        logger.critical(
            "Konfigurációs hiba: %s",
            exc
        )
        sys.exit(1)

    bot = CommunityBot()

    if Config.is_custom_instance():
        bot.add_listener(
            _record_interaction_original,
            "on_message"
        )

    loop = asyncio.get_running_loop()

    shutdown_task = None

    async def do_shutdown():
        try:
            logger.info(
                "Bot bezárása folyamatban..."
            )

            if not bot.is_closed():
                await asyncio.wait_for(
                    bot.close(),
                    timeout=8.0
                )

        except TimeoutError:
            logger.warning(
                "A bot leállítása túllépte "
                "a 8 másodperces időkeretet."
            )
            sys.exit(0)

        except Exception as exc:
            logger.error(
                "Leállítási hiba: %s",
                exc
            )

    def signal_handler():
        nonlocal shutdown_task

        if (
            shutdown_task is not None
            and not shutdown_task.done()
        ):
            logger.warning(
                "Ismételt leállítási szignál."
            )
            sys.exit(1)

        shutdown_task = asyncio.create_task(
            do_shutdown()
        )

    if os.name != "nt":
        for sig in (
            signal.SIGINT,
            signal.SIGTERM
        ):
            loop.add_signal_handler(
                sig,
                signal_handler
            )

    else:
        try:
            signal.signal(
                signal.SIGINT,
                lambda *_: loop.call_soon_threadsafe(
                    signal_handler
                )
            )

            signal.signal(
                signal.SIGTERM,
                lambda *_: loop.call_soon_threadsafe(
                    signal_handler
                )
            )

        except Exception:
            pass

    try:
        async with bot:
            await bot.start(
                Config.BOT_TOKEN
            )

    except (
        KeyboardInterrupt,
        asyncio.CancelledError
    ):
        logger.info(
            "Bot leállítása..."
        )

    except Exception as exc:
        logger.critical(
            "Kritikus hiba: %s",
            exc,
            exc_info=True
        )

    finally:
        if not bot.is_closed():
            try:
                await asyncio.wait_for(
                    bot.close(),
                    timeout=8.0
                )

            except TimeoutError:
                logger.warning(
                    "A bot leállítása időtúllépés miatt "
                    "nem fejeződött be."
                )

            except Exception as exc:
                logger.error(
                    "Végleges leállítási hiba: %s",
                    exc
                )


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
