"""
Music Domain Models for Vantiq Discord Bot.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class TrackSource(str, Enum):
    YOUTUBE = "youtube"
    SPOTIFY = "spotify"
    SEARCH = "search"


class LoopMode(str, Enum):
    OFF = "Ki"
    TRACK = "🔂 Szám"
    QUEUE = "🔁 Várakozási sor"


def format_duration(seconds: int) -> str:
    """Format seconds into HH:MM:SS or M:SS / MM:SS."""
    if seconds <= 0:
        return "0:00"
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"



@dataclass
class MusicTrack:
    """Represents a standardized playable audio track."""

    title: str
    author: str
    webpage_url: str | None
    playback_url: str | None
    artwork: str | None
    duration_ms: int
    requester_id: int | None
    source: TrackSource
    spotify_url: str | None = None
    isrc: str | None = None
    collection_name: str | None = None

    @property
    def duration_seconds(self) -> int:
        return max(0, self.duration_ms // 1000)

    @property
    def formatted_duration(self) -> str:
        return format_duration(self.duration_seconds)

    @property
    def display_title(self) -> str:
        """
        Return a clean display title, avoiding redundant author repetition
        like 'Azahriah - Azahriah - 3korty'.
        """
        clean_title = (self.title or "").strip()
        clean_author = (self.author or "").strip()

        if not clean_author or clean_author.lower() == "unknown":
            return clean_title or "Ismeretlen szám"

        if clean_title.lower().startswith(clean_author.lower()):
            return clean_title

        if clean_author.lower() in clean_title.lower():
            return clean_title

        return f"{clean_author} - {clean_title}"

    @property
    def display_author(self) -> str:
        return (self.author or "").strip() or "Ismeretlen előadó"
