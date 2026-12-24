"""
Központi media resolver: honnan jön a feldolgozandó kép.

Első verzió: slash parancs csatolmány, illetve https kép link. A felépítés miatt később
egy új forrás (válaszolt üzenet csatolmánya, felhasználó avatarja ...) egy új ``from_*``
függvény + egy sor a ``resolve``-ban; a parancsok (cogok) nem változnak.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

import aiohttp
import discord

from bot.image.errors import (
    InvalidMediaError,
    MediaDownloadError,
    MediaTooLargeError,
    NoMediaError,
    UnsupportedMediaError,
)
from bot.image.processing import DEFAULT_LIMITS, MediaLimits
from bot.services.image_fetch import (
    ImageDownloadError,
    PublicOnlyResolver,
    download_image,
    sniff_image_type,
)
from bot.services.image_search import is_safe_public_url

logger = logging.getLogger("bot.image")

SUPPORTED_MIME = {"image/png", "image/jpeg", "image/webp", "image/gif"}
SUPPORTED_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
DOWNLOAD_TIMEOUT = 10.0


@dataclass(frozen=True, slots=True)
class MediaInput:
    data: bytes
    mime: str
    filename: str
    source: str  # "attachment" / "url" / ...

    @property
    def animated_candidate(self) -> bool:
        return self.mime in ("image/gif", "image/webp")


def _too_large(limits: MediaLimits) -> MediaTooLargeError:
    return MediaTooLargeError(f"⚠️ A kép túl nagy ({limits.describe_input()}).")


def check_attachment_metadata(attachment: discord.Attachment, limits: MediaLimits = DEFAULT_LIMITS) -> None:
    """Gyors ellenőrzés letöltés előtt (a kliens által küldött méret / típus alapján)."""
    if attachment.size and attachment.size > limits.max_input_bytes:
        raise _too_large(limits)
    content_type = (attachment.content_type or "").split(";", 1)[0].strip().lower()
    name = (attachment.filename or "").lower()
    if content_type and content_type in SUPPORTED_MIME:
        return
    if content_type and not content_type.startswith("image/") and content_type != "application/octet-stream":
        raise UnsupportedMediaError(detail=f"content_type={content_type}")
    if not content_type and name and not name.endswith(SUPPORTED_EXTENSIONS):
        raise UnsupportedMediaError(detail=f"filename={name}")
    if content_type.startswith("image/") and content_type not in SUPPORTED_MIME:
        raise UnsupportedMediaError(detail=f"content_type={content_type}")


def validate_bytes(data: bytes, limits: MediaLimits, claimed_image: bool) -> str:
    """A valódi típus a bájtokból (a fájlnév / Content-Type hazudhat)."""
    if not data:
        raise InvalidMediaError(detail="üres fájl")
    if len(data) > limits.max_input_bytes:
        raise _too_large(limits)
    mime = sniff_image_type(data)
    if mime is None:
        # claimed to be an image but the bytes are not one -> broken file; otherwise wrong type
        raise InvalidMediaError(detail="sniff failed") if claimed_image else UnsupportedMediaError(detail="sniff failed")
    return mime


async def from_attachment(
    attachment: discord.Attachment,
    limits: MediaLimits = DEFAULT_LIMITS,
    session_factory: Callable[[], aiohttp.ClientSession] | None = None,
    url_validator: Callable[[str], bool] = is_safe_public_url,
) -> MediaInput:
    """Resolve an uploaded image, retrying the platform's safe CDN URLs if REST read fails.

    Some Spacebar/Dawgcord deployments return ``asset not found`` for Attachment.read()
    even while the attachment's proxy/CDN URL is still retrievable.  Never bypass the
    common downloader: every fallback URL and redirect is SSRF-checked, size-limited,
    and validated against the actual image bytes.
    """
    check_attachment_metadata(attachment, limits)
    claimed = (attachment.content_type or "").split(";", 1)[0].strip().lower().startswith("image/") or \
        (attachment.filename or "").lower().endswith(SUPPORTED_EXTENSIONS)
    filename = attachment.filename or "image"
    read_error: Exception | None = None

    try:
        data = await attachment.read()
        mime = validate_bytes(data, limits, claimed)
        return MediaInput(data, mime, filename, "attachment")
    except MediaTooLargeError:
        raise
    except (discord.HTTPException, aiohttp.ClientError, OSError, InvalidMediaError, UnsupportedMediaError) as exc:
        read_error = exc

    # proxy_url is preferred on clients that expose a separate media proxy.  attachment.url
    # remains a secondary option for instances whose proxy URL is absent or stale.
    candidates: list[str] = []
    for value in (getattr(attachment, "proxy_url", None), getattr(attachment, "url", None)):
        candidate = value.strip() if isinstance(value, str) else ""
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    fallback_error: Exception | None = None
    for candidate in candidates:
        if not candidate.startswith("https://") or not url_validator(candidate):
            continue
        session = (session_factory or _default_session)()
        try:
            downloaded = await download_image(
                session,
                candidate,
                timeout=DOWNLOAD_TIMEOUT,
                max_bytes=limits.max_input_bytes,
                url_validator=url_validator,
            )
            mime = validate_bytes(downloaded.data, limits, claimed_image=True)
            return MediaInput(downloaded.data, mime, filename, "attachment")
        except ImageDownloadError as exc:
            fallback_error = exc
        except MediaTooLargeError:
            raise
        except (InvalidMediaError, UnsupportedMediaError) as exc:
            fallback_error = exc
        finally:
            await session.close()

    # Do not log full attachment URLs: signed CDN query parameters can be credentials.
    detail = f"attachment read failed ({type(read_error).__name__ if read_error else 'invalid data'})"
    if fallback_error:
        detail += f"; safe CDN fallback failed ({type(fallback_error).__name__})"
    raise MediaDownloadError(detail=detail) from read_error


def _default_session() -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(resolver=PublicOnlyResolver(), limit=4, ttl_dns_cache=60)
    return aiohttp.ClientSession(connector=connector, trust_env=False)


async def from_url(url: str, limits: MediaLimits = DEFAULT_LIMITS,
                   session_factory: Callable[[], aiohttp.ClientSession] = _default_session,
                   url_validator: Callable[[str], bool] = is_safe_public_url) -> MediaInput:
    """https kép link letöltése SSRF-védelemmel (csak publikus IP, redirectek validálva)."""
    url = (url or "").strip()
    if not url.startswith("https://") or not url_validator(url):
        raise MediaDownloadError(message_key="img_invalid_url", detail="URL rejected by HTTPS/SSRF validation")
    session = session_factory()
    try:
        img = await download_image(session, url, timeout=DOWNLOAD_TIMEOUT, max_bytes=limits.max_input_bytes,
                                   url_validator=url_validator)
    except ImageDownloadError as exc:
        text = str(exc)
        if "túl nagy" in text:
            raise _too_large(limits) from exc
        if "Content-Type" in text or "képformátum" in text:
            raise UnsupportedMediaError(detail=text) from exc
        if "nem érvényes kép" in text:
            raise InvalidMediaError(detail=text) from exc
        raise MediaDownloadError(detail=text) from exc
    finally:
        await session.close()
    mime = validate_bytes(img.data, limits, True)
    from urllib.parse import urlsplit
    basename = urlsplit(url).path.rsplit("/", 1)[-1][:80] or "image"
    return MediaInput(img.data, mime, basename, "url")


class MediaResolver:
    """Forrás-sorrend: csatolmány -> link. (Később: válaszolt üzenet, avatar.)"""

    def __init__(self, limits: MediaLimits = DEFAULT_LIMITS,
                 session_factory: Callable[[], aiohttp.ClientSession] = _default_session) -> None:
        self.limits = limits
        self._session_factory = session_factory

    def precheck(self, *, attachment: discord.Attachment | None = None, url: str | None = None) -> None:
        """Letöltés nélküli ellenőrzés: még a defer előtt, azonnali (ephemeral) hibaválaszhoz."""
        if attachment is not None:
            check_attachment_metadata(attachment, self.limits)
        elif not (url or "").strip():
            raise NoMediaError()

    async def resolve(self, *, attachment: discord.Attachment | None = None, url: str | None = None) -> MediaInput:
        if attachment is not None:
            return await from_attachment(attachment, self.limits, self._session_factory)
        if url and url.strip():
            return await from_url(url, self.limits, self._session_factory)
        raise NoMediaError()
