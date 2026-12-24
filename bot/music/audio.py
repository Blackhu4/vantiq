"""
Direct Subprocess Audio Streamer for Vantiq Discord Bot.
Pipes yt-dlp stdout directly into FFmpeg stdin, converting to PCM audio
for discord.py without intermediate googlevideo.com URLs.
"""

from __future__ import annotations

import collections
import logging
import subprocess
import threading
import time
from typing import IO

import discord

from bot.music import effects
from bot.music.models import MusicTrack
from bot.music.youtube import YouTubeService

logger = logging.getLogger("bot.music.audio")


class YTDLPAudioSource(discord.AudioSource):
    """
    Discord AudioSource reading PCM directly from an FFmpeg process
    fed by a yt-dlp stdout stream.
    """

    FRAME_SIZE = 3840  # 20ms of 48kHz 16-bit stereo PCM (48000 * 2 channels * 2 bytes * 0.02s)

    def __init__(
        self,
        track: MusicTrack,
        youtube_service: YouTubeService,
        seek_seconds: int = 0,
        effect: str | None = None,
    ) -> None:
        self.track = track
        self.seek_seconds = seek_seconds
        self._closed = False
        self._read_count = 0
        self._logged_eof = False
        self._prefetched_frame: bytes | None = None

        self._ytdlp_stderr_lines: collections.deque[str] = collections.deque(maxlen=20)
        self._ffmpeg_stderr_lines: collections.deque[str] = collections.deque(maxlen=20)

        target_url = track.playback_url or track.webpage_url
        if not target_url:
            raise ValueError(f"A(z) '{track.display_title}' nem rendelkezik lejátszható URL-lel!")

        if "spotify.com" in target_url:
            raise ValueError(f"Spotify URL nem adható át közvetlenül a yt-dlp-nek: {target_url}")

        # 1. yt-dlp process
        ytdlp_args = youtube_service.get_cli_args(target_url)
        logger.info(
            "yt-dlp folyamat indítása: '%s' (seek: %ds, input: '%s')",
            track.display_title,
            seek_seconds,
            target_url,
        )

        self.ytdlp_proc = subprocess.Popen(
            ytdlp_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )

        # 2. FFmpeg process
        # Input: pipe:0, -vn (drop video), output: s16le, 48000Hz, stereo
        ffmpeg_args = ["ffmpeg", "-i", "pipe:0", "-vn"]
        if seek_seconds > 0:
            # after the effect: a faster song reaches the same place earlier
            ffmpeg_args.extend(["-ss", f"{seek_seconds / effects.rate(effect):.2f}"])
        ffmpeg_args.extend(effects.chain(effect))

        ffmpeg_args.extend([
            "-f", "s16le",
            "-ar", "48000",
            "-ac", "2",
            "-loglevel", "warning",
            "pipe:1",
        ])

        self.ffmpeg_proc = subprocess.Popen(
            ffmpeg_args,
            stdin=self.ytdlp_proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Close ytdlp stdout in parent so EOF propagates directly to FFmpeg
        if self.ytdlp_proc.stdout:
            self.ytdlp_proc.stdout.close()

        # 3. Drain stderr streams in daemon threads with error logging
        self._threads: list[threading.Thread] = []
        if self.ytdlp_proc.stderr:
            t1 = threading.Thread(
                target=self._drain_stderr,
                args=(self.ytdlp_proc.stderr, "yt-dlp", self._ytdlp_stderr_lines),
                daemon=True,
            )
            t1.start()
            self._threads.append(t1)

        if self.ffmpeg_proc.stderr:
            t2 = threading.Thread(
                target=self._drain_stderr,
                args=(self.ffmpeg_proc.stderr, "ffmpeg", self._ffmpeg_stderr_lines),
                daemon=True,
            )
            t2.start()
            self._threads.append(t2)

    def is_opus(self) -> bool:
        """PCM audio is not opus encoded."""
        return False

    def _drain_stderr(self, stream: IO[bytes], name: str, buffer: collections.deque[str]) -> None:
        """Continuously drain a process stderr stream to prevent pipe stalls and log errors."""
        try:
            for raw_line in iter(stream.readline, b""):
                if self._closed:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    buffer.append(line)
                    lower = line.lower()
                    if any(kw in lower for kw in (
                        "error", "invalid data", "broken pipe", "error while decoding",
                        "output file is empty", "conversion failed", "traceback"
                    )):
                        logger.warning("[%s stderr] %s", name, line)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _read_frame(self) -> bytes:
        """
        Accumulate exactly 3840 bytes of PCM audio from FFmpeg stdout.
        Avoids premature EOF on partial chunk reads.
        """
        if self._closed or not self.ffmpeg_proc or not self.ffmpeg_proc.stdout:
            return b""

        buf = bytearray()
        needed = self.FRAME_SIZE

        while len(buf) < needed:
            try:
                chunk = self.ffmpeg_proc.stdout.read(needed - len(buf))
            except Exception as exc:
                logger.warning("FFmpeg stdout olvasási hiba: %s", exc)
                break

            if not chunk:
                break

            buf.extend(chunk)

        if len(buf) < needed:
            return b""

        return bytes(buf)

    def start_and_validate(self) -> bool:
        """
        Validate that yt-dlp and FFmpeg start successfully and produce valid audio.
        Saves the first frame to _prefetched_frame so it is not consumed twice.
        """
        t0 = time.time()
        frame = self._read_frame()
        elapsed = time.time() - t0

        if not frame or len(frame) < self.FRAME_SIZE:
            ytdlp_poll = self.ytdlp_proc.poll()
            ffmpeg_poll = self.ffmpeg_proc.poll()
            logger.error(
                "Audio pipeline indulási hiba! frame_len=%d, yt-dlp poll=%s, ffmpeg poll=%s (eltelt: %.2fs)",
                len(frame) if frame else 0,
                ytdlp_poll,
                ffmpeg_poll,
                elapsed,
            )
            if self._ytdlp_stderr_lines:
                logger.error("yt-dlp utolsó stderr: %s", " | ".join(list(self._ytdlp_stderr_lines)[-3:]))
            if self._ffmpeg_stderr_lines:
                logger.error("FFmpeg utolsó stderr: %s", " | ".join(list(self._ffmpeg_stderr_lines)[-3:]))
            return False

        self._prefetched_frame = frame
        nonzero = any(frame)
        logger.info(
            "Audio pipeline sikeresen inicializálva: yt-dlp PID=%d (poll=%s), FFmpeg PID=%d (poll=%s). Első frame: %d bytes (nonzero=%s) in %.2fs",
            self.ytdlp_proc.pid,
            self.ytdlp_proc.poll(),
            self.ffmpeg_proc.pid,
            self.ffmpeg_proc.poll(),
            len(frame),
            nonzero,
            elapsed,
        )
        return True

    def read(self) -> bytes:
        """
        Read 20ms (3840 bytes) of PCM audio from FFmpeg stdout.
        Returns b'' when the stream is exhausted (true EOF).
        """
        if self._prefetched_frame is not None:
            data = self._prefetched_frame
            self._prefetched_frame = None
        else:
            data = self._read_frame()

        self._read_count += 1
        if self._read_count <= 10:
            nonzero = any(data) if data else False
            logger.info(
                "Audio frame #%d: %d bytes (nonzero=%s, yt-dlp poll=%s, ffmpeg poll=%s)",
                self._read_count,
                len(data),
                nonzero,
                self.ytdlp_proc.poll(),
                self.ffmpeg_proc.poll(),
            )
        elif not data and not self._logged_eof:
            self._logged_eof = True
            logger.info(
                "AudioSource.read() -> EOF történt (read_count=%d, yt-dlp poll=%s, ffmpeg poll=%s)",
                self._read_count,
                self.ytdlp_proc.poll(),
                self.ffmpeg_proc.poll(),
            )
            if self._ffmpeg_stderr_lines:
                logger.debug("FFmpeg záró stderr: %s", " | ".join(list(self._ffmpeg_stderr_lines)[-3:]))

        return data

    def cleanup(self) -> None:
        """Safely terminate subprocesses and close all pipes without leaving zombies."""
        if self._closed:
            return
        self._closed = True

        logger.debug("AudioSource folyamatok takarítása: '%s' (összesen %d frame)", self.track.display_title, self._read_count)

        # 1. Terminate FFmpeg
        if self.ffmpeg_proc:
            try:
                if self.ffmpeg_proc.poll() is None:
                    self.ffmpeg_proc.terminate()
                    try:
                        self.ffmpeg_proc.wait(timeout=0.6)
                    except subprocess.TimeoutExpired:
                        self.ffmpeg_proc.kill()
            except Exception as e:
                logger.debug("FFmpeg leállítási kivétel: %s", e)

            if self.ffmpeg_proc.stdout:
                try:
                    self.ffmpeg_proc.stdout.close()
                except Exception:
                    pass

        # 2. Terminate yt-dlp
        if self.ytdlp_proc:
            try:
                if self.ytdlp_proc.poll() is None:
                    self.ytdlp_proc.terminate()
                    try:
                        self.ytdlp_proc.wait(timeout=0.6)
                    except subprocess.TimeoutExpired:
                        self.ytdlp_proc.kill()
            except Exception as e:
                logger.debug("yt-dlp leállítási kivétel: %s", e)

        logger.debug("AudioSource folyamatok sikeresen lezárva.")
