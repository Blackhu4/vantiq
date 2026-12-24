"""/download: videos and sound.

It takes a link from one of ``SITES`` (YouTube, TikTok, Instagram...) with yt-dlp and ffmpeg, a file from a free library
(Internet Archive, Wikimedia Commons: the credit line comes with it), or a direct link to a media file.
"""
from __future__ import annotations

import asyncio
import html
import logging
import posixpath
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from bot.services import webdata
from bot.services.webdata import WebError

logger = logging.getLogger("bot.downloads")
MAX_SECONDS = 15 * 60
MAX_SOURCE = 120_000_000
SLOTS = asyncio.Semaphore(2)
AUDIO, VIDEO = ("mp3", "m4a", "opus", "wav"), ("mp4", "webm")
FILES = (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".ogv", ".mp3", ".m4a", ".ogg", ".oga", ".opus", ".wav", ".flac")
# Only these go to yt-dlp. Its "generic" extractor is off as well, so nobody can make the bot open other addresses with it.
SITES = ("youtube.com", "youtu.be", "tiktok.com", "instagram.com", "twitter.com", "x.com", "reddit.com", "redd.it", "soundcloud.com", "twitch.tv", "vimeo.com", "facebook.com", "fb.watch",
         "streamable.com", "dailymotion.com", "dai.ly", "bandcamp.com", "bsky.app", "pinterest.com", "pin.it", "medal.tv", "videa.hu", "imgur.com")
# Copy-protected services: no attempt is made.
PROTECTED = ("spotify.com", "scdn.co", "netflix.com", "disneyplus.com", "crunchyroll.com", "primevideo.com", "hbomax.com", "deezer.com", "tidal.com")
FREE_LICENSE = re.compile(r"creativecommons\.org/(licenses|publicdomain)/|publicdomain", re.I)


class DownloadError(Exception):
    """kind: site, page, licence, long, big, failed, busy, private, blocked."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass
class Source:
    """Where a file is, and whose it is."""
    url: str
    title: str
    page: str
    author: str = ""
    license: str = ""       # empty: a direct link


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _on(host: str, sites: tuple[str, ...]) -> bool:
    return any(host == s or host.endswith("." + s) for s in sites)


def _plain(value: Any, most: int = 120) -> str:
    value = ", ".join(map(str, value)) if isinstance(value, list) else str(value or "")
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value))).strip()[:most]


def license_name(url: str) -> str:
    """CC BY-SA 4.0 from https://creativecommons.org/licenses/by-sa/4.0/"""
    found = re.search(r"licenses/([a-z\-]+)/([\d.]+)", url, re.I)
    if found:
        return f"CC {found[1].upper()} {found[2]}"
    return "CC0 1.0" if "zero" in url.lower() else "Public domain"


async def _archive(session: Any, url: str, audio: bool) -> Source:
    parts = [unquote(p) for p in urlsplit(url).path.split("/") if p]
    if len(parts) < 2 or parts[0] not in ("details", "download", "embed") or not re.fullmatch(r"[\w.\-]{1,100}", parts[1]):
        raise DownloadError("page")
    data = await webdata.get_json(session, f"https://archive.org/metadata/{parts[1]}", keep=600)
    info = data.get("metadata") or {}
    terms = str(info.get("licenseurl") or "")
    if not FREE_LICENSE.search(terms) or data.get("is_dark"):
        raise DownloadError("licence")
    wanted = (".mp3", ".ogg", ".m4a", ".flac", ".wav") if audio else (".mp4", ".webm", ".ogv", ".mp3", ".ogg", ".m4a", ".flac", ".wav")
    files = [f for f in data.get("files") or [] if str(f.get("name", "")).lower().endswith(wanted) and int(float(f.get("size") or 0)) <= MAX_SOURCE and not f.get("private")]
    asked = "/".join(parts[2:])
    files = [f for f in files if f["name"] == asked] or files
    if not files:
        raise DownloadError("big" if data.get("files") else "page")
    best = min(files, key=lambda f: wanted.index(posixpath.splitext(f["name"])[1].lower()))
    return Source(f"https://archive.org/download/{parts[1]}/{quote(best['name'])}", _plain(info.get("title")) or parts[1], f"https://archive.org/details/{parts[1]}", _plain(info.get("creator")), license_name(terms))


async def _commons(session: Any, url: str) -> Source:
    path = unquote(urlsplit(url).path)
    if _host(url) == "upload.wikimedia.org":
        pieces = path.split("/")
        name = pieces[-2] if "/thumb/" in path or "/transcoded/" in path else pieces[-1]
    else:
        found = re.search(r"/wiki/(?:File|Fájl|Datei|ファイル):(.+)", path)
        name = found[1] if found else ""
    if not name:
        raise DownloadError("page")
    data = await webdata.get_json(session, "https://commons.wikimedia.org/w/api.php", keep=600,
                                  params={"action": "query", "format": "json", "titles": f"File:{name}", "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiextmetadatafilter": "Artist|LicenseShortName|ObjectName"})
    page = next(iter(((data.get("query") or {}).get("pages") or {}).values()), {})
    info = (page.get("imageinfo") or [{}])[0]
    if not info.get("url"):
        raise WebError("missing")
    if not info["url"].lower().split("?")[0].endswith(FILES):
        raise DownloadError("page")
    if int(info.get("size") or 0) > MAX_SOURCE:
        raise DownloadError("big")
    more = info.get("extmetadata") or {}
    terms = _plain((more.get("LicenseShortName") or {}).get("value"), 60)
    if not terms:
        raise DownloadError("licence")
    return Source(info["url"], posixpath.splitext(name.replace("_", " "))[0], info.get("descriptionurl") or url, _plain((more.get("Artist") or {}).get("value")), terms)


def on_site(url: str) -> bool:
    """Is this a link that yt-dlp should handle? (A direct link to a file on such a site isn't.)"""
    return _on(_host(url), SITES)


def free_library(url: str) -> bool:
    """Does this address belong to a library that publishes the licence of its files?"""
    host = _host(url)
    return _on(host, ("archive.org",)) or host in ("commons.wikimedia.org", "upload.wikimedia.org") or host.endswith(".wikipedia.org")


async def find(session: Any, url: str, audio: bool = False) -> Source:
    """What a link leads to. ``DownloadError`` when it isn't something that may be downloaded."""
    host = _host(url)
    if _on(host, PROTECTED):
        raise DownloadError("site")
    if _on(host, ("archive.org",)):
        return await _archive(session, url, audio)
    if free_library(url):
        return await _commons(session, url)
    path = unquote(urlsplit(url).path)
    if not path.lower().endswith(FILES):
        raise DownloadError("page")
    return Source(url, _plain(posixpath.splitext(path.rsplit("/", 1)[-1])[0]) or host, url)


def container(data: bytes) -> str | None:
    """The real type of a media file from its first bytes: a name for ffmpeg, so that it never guesses (a playlist could point it at other files)."""
    if data[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free"):
        return "mov"
    if data[:4] == b"\x1aE\xdf\xa3":
        return "matroska"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:3] == b"ID3" or len(data) > 1 and data[0] == 0xFF and data[1] & 0xE6 in (0xE2, 0xE4, 0xE6):
        return "mp3"
    return None


async def _run(args: list[str], timeout: float) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        raise DownloadError("failed") from None
    return process.returncode or 0, out.decode("utf-8", "replace")


async def _facts(path: Path, kind: str) -> tuple[float, bool]:
    """(seconds, has moving pictures)"""
    _, out = await _run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", kind, "-show_entries", "format=duration:stream=codec_type:stream_disposition=attached_pic", "-of", "default=nw=1", str(path)], 30)
    found = re.search(r"duration=([\d.]+)", out)
    video = any(a == "video" and b == "0" for a, b in re.findall(r"codec_type=(\w+)\s+DISPOSITION:attached_pic=(\d)", out))
    return float(found[1]) if found else 0.0, video


CODECS = {"mp3": ["-c:a", "libmp3lame"], "m4a": ["-c:a", "aac"], "opus": ["-c:a", "libopus"], "wav": ["-c:a", "pcm_s16le"], "mp4": ["-c:a", "aac"], "webm": ["-c:a", "libopus"]}


async def _convert(path: Path, kind: str, out: Path, form: str, height: int | None, seconds: float, limit: int) -> None:
    """Encode so that the result fits into Discord's limit."""
    total = int(limit * 8 * .9 / max(seconds, 1))          # bits per second
    base = ["ffmpeg", "-y", "-v", "error", "-protocol_whitelist", "file", "-f", kind, "-i", str(path), "-map_metadata", "-1"]
    if form in AUDIO:
        if form == "wav":
            if total < 1_500_000:
                raise DownloadError("big")
            rate: list[str] = []
        else:
            if total < 32_000:
                raise DownloadError("big")
            rate = ["-b:a", str(min(total, 192_000))]
        args = [*base, "-map", "0:a:0", "-vn", *CODECS[form], *rate, str(out)]
    else:
        video = min(total - 64_000, 5_000_000)
        if video < 110_000:
            raise DownloadError("big")
        fits = 1080 if video > 3_000_000 else 720 if video > 1_500_000 else 480 if video > 600_000 else 360 if video > 300_000 else 240
        size = f"scale=-2:'min({min(height or 1080, fits)},trunc(ih/2)*2)'"
        codec = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart"] if form == "mp4" else ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1"]
        args = [*base, "-map", "0:v:0", "-map", "0:a:0?", "-vf", size, *codec, "-b:v", str(video), "-maxrate", str(video), "-bufsize", str(video * 2), *CODECS[form], "-b:a", "64k", str(out)]
    code, said = await _run(args, 240)
    if code or not out.exists():
        logger.info("Átalakítás sikertelen: %s", said[-300:].strip())
        raise DownloadError("failed")
    if out.stat().st_size > limit:
        raise DownloadError("big")


async def media(source: Source, form: str, height: int | None, limit: int) -> tuple[str, bytes]:
    """(file name, content), never bigger than ``limit``."""
    if SLOTS.locked():
        raise DownloadError("busy")
    async with SLOTS:
        async with webdata.session() as client:
            try:
                final, _, data = await webdata.fetch(client, source.url, MAX_SOURCE, 120)
            except WebError as exc:
                raise DownloadError("big" if exc.kind == "big" else "failed") from exc
        if _on(_host(final), PROTECTED):   # a short link that ended up there
            raise DownloadError("site")
        kind = container(data)
        if kind is None:
            raise DownloadError("page")
        name = re.sub(r"[^\w .\-()]+", "_", source.title).strip(" ._")[:80] or "download"
        folder = Path(tempfile.mkdtemp(prefix="vantiq-dl-"))
        try:
            path = folder / "source"
            await asyncio.to_thread(path.write_bytes, data)
            seconds, moving = await _facts(path, kind)
            if seconds > MAX_SECONDS:
                raise DownloadError("long")
            if not moving and form in VIDEO:
                form = "mp3"
            same = {"mp4": data[4:12] in (b"ftypisom", b"ftypmp42", b"ftypiso2", b"ftypavc1"), "mp3": kind == "mp3", "wav": kind == "wav"}.get(form, False)
            if same and height is None and len(data) <= limit:
                return f"{name}.{form}", data
            out = folder / f"out.{form}"
            await _convert(path, kind, out, form, height, seconds, limit)
            return f"{name}.{form}", await asyncio.to_thread(out.read_bytes)
        finally:
            await asyncio.to_thread(shutil.rmtree, folder, True)


def arguments(youtube: Any, url: str, folder: str, form: str, height: int | None, limit: int) -> list[str]:
    """The yt-dlp call for one link: best quality up to ``height``, no playlists, no live streams."""
    known = youtube.get_cli_args(url)          # python -m yt_dlp, then the settings of the player (cookies and the like)
    keep = [x for i, a in enumerate(known[3:-1], 3) if a in ("--cookies", "--extractor-args", "--js-runtimes") for x in known[i:i + 2]]
    args = [*known[:3], *keep, "--use-extractors", "default,-generic", "--no-playlist", "--playlist-items", "1", "--no-warnings", "--no-progress", "--socket-timeout", "15", "--retries", "2",
            "--match-filters", f"!is_live & duration<=?{MAX_SECONDS}", "--max-filesize", str(max(limit * 6, MAX_SOURCE)), "--no-mtime", "-o", f"{folder}/%(title).80B.%(ext)s"]
    if form in AUDIO:
        args += ["-f", "ba/b", "-x", "--audio-format", form, "--audio-quality", "2"]
    else:
        # H.264 and AAC play in every Discord app, on phones too.
        codec = "vcodec:h264,acodec:aac" if form == "mp4" else "vcodec:vp9,acodec:opus"
        args += ["-f", "bv*+ba/b", "-S", f"res:{height or 1080},{codec}", "--merge-output-format", f"{form}/mkv", "--recode-video", form]
    return [*args, "--", url]


async def from_site(youtube: Any, url: str, form: str, height: int | None, limit: int) -> tuple[str, bytes]:
    """The same as ``media``, for a link of ``SITES``."""
    if not on_site(url):
        raise DownloadError("site")
    if SLOTS.locked():
        raise DownloadError("busy")
    async with SLOTS:
        folder = Path(tempfile.mkdtemp(prefix="vantiq-dl-"))
        try:
            code, said = await _run(arguments(youtube, url, str(folder), form, height, limit), 240)
            files = sorted((f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in FILES), key=lambda f: f.stat().st_size)
            if not files:
                logger.info("Letöltés sikertelen (%s, kód %d): %s", _host(url), code, said[-300:].strip())
                lower = said.lower()
                if "not a bot" in lower or "http error 429" in lower:
                    logger.warning("A(z) %s botnak nézi a szervert. Segíthet egy cookie fájl: YTDLP_COOKIE_FILE a .env-ben.", _host(url))
                    raise DownloadError("blocked")
                raise DownloadError("big" if "max-filesize" in lower else "long" if "does not pass filter" in lower
                                    else "private" if any(w in lower for w in ("private", "login", "log in", "sign in", "age-restricted", "confirm your age")) else "failed")
            path = files[-1]
            name = re.sub(r"[^\w .\-()]+", "_", path.stem).strip(" ._")[:80] or "download"
            if path.stat().st_size > limit:        # smaller, so that it fits into Discord's limit
                with path.open("rb") as file:
                    kind = container(file.read(16))
                if kind is None:
                    raise DownloadError("big")
                seconds, moving = await _facts(path, kind)
                if not seconds:
                    raise DownloadError("big")
                if not moving and form in VIDEO:
                    form = "mp3"
                out = folder / f"small.{form}"
                await _convert(path, kind, out, form, height, seconds, limit)
                path = out
            return f"{name}{path.suffix.lower()}", await asyncio.to_thread(path.read_bytes)
        finally:
            await asyncio.to_thread(shutil.rmtree, folder, True)
