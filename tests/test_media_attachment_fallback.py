"""Regression tests for Dawgcord/Spacebar attachment CDN fallback."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import pytest

from bot.image.errors import MediaDownloadError
from bot.image.media import from_attachment
from bot.services.image_fetch import DownloadedImage, ImageDownloadError

GIF = b"GIF89a" + b"valid-gif-data"


def attachment(*, read_result=None, read_error=None, proxy_url="https://cdn.example.test/proxy.gif",
               url="https://cdn.example.test/attachment.gif"):
    async def read():
        if read_error is not None:
            raise read_error
        return read_result

    return SimpleNamespace(
        size=len(GIF), filename="upload.gif", content_type="image/gif",
        proxy_url=proxy_url, url=url, read=read,
    )


def not_found():
    response = SimpleNamespace(status=404, reason="Not Found", headers={})
    return discord.NotFound(response, {"code": 0, "message": "asset not found"})


@pytest.mark.asyncio
async def test_valid_attachment_is_used_without_http_fallback():
    source = attachment(read_result=GIF)
    with patch("bot.image.media.download_image", new_callable=AsyncMock) as download:
        result = await from_attachment(source)
    assert result.data == GIF
    assert result.mime == "image/gif"
    assert result.source == "attachment"
    download.assert_not_awaited()


@pytest.mark.asyncio
async def test_asset_not_found_uses_safe_proxy_cdn_url():
    source = attachment(read_error=not_found())
    session = SimpleNamespace(close=AsyncMock())
    with patch("bot.image.media.download_image", new_callable=AsyncMock,
               return_value=DownloadedImage(GIF, "image/gif")) as download:
        result = await from_attachment(
            source,
            session_factory=lambda: session,
            url_validator=lambda url: url.startswith("https://cdn.example.test/"),
        )
    assert result.data == GIF
    assert result.mime == "image/gif"
    download.assert_awaited_once()
    assert download.await_args.args[1] == source.proxy_url
    session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_unsafe_proxy_is_skipped_and_secondary_url_is_checked():
    source = attachment(read_error=not_found(), proxy_url="https://127.0.0.1/private",
                        url="https://cdn.example.test/attachment.gif")
    session = SimpleNamespace(close=AsyncMock())
    with patch("bot.image.media.download_image", new_callable=AsyncMock,
               return_value=DownloadedImage(GIF, "image/gif")) as download:
        result = await from_attachment(
            source,
            session_factory=lambda: session,
            url_validator=lambda url: url.startswith("https://cdn.example.test/"),
        )
    assert result.data == GIF
    assert download.await_args.args[1] == source.url


@pytest.mark.asyncio
async def test_missing_asset_and_failed_fallback_returns_error_not_fake_success():
    secret_url = "https://cdn.example.test/private?token=do-not-log"
    source = attachment(read_error=not_found(), proxy_url=secret_url, url=secret_url)
    session = SimpleNamespace(close=AsyncMock())
    with patch("bot.image.media.download_image", new_callable=AsyncMock,
               side_effect=ImageDownloadError("HTTP 404")):
        with pytest.raises(MediaDownloadError) as error:
            await from_attachment(
                source,
                session_factory=lambda: session,
                url_validator=lambda _url: True,
            )
    assert "do-not-log" not in error.value.detail
    assert "NotFound" in error.value.detail


@pytest.mark.asyncio
async def test_oversized_attachment_is_rejected_before_read_or_network():
    source = attachment(read_result=GIF)
    source.size = 20_000
    source.read = AsyncMock(return_value=GIF)
    with patch("bot.image.media.download_image", new_callable=AsyncMock) as download:
        with pytest.raises(Exception, match="túl nagy"):
            await from_attachment(source)
    source.read.assert_not_awaited()
    download.assert_not_awaited()
