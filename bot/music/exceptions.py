"""
Custom Exceptions for the Vantiq Music System.
"""

from __future__ import annotations


class MusicError(Exception):
    """Base exception for all music operations."""

    def __init__(self, message: str = "Ismeretlen zenei hiba történt.") -> None:
        super().__init__(message)
        self.message = message


class TrackNotFoundError(MusicError):
    """Raised when no track or video could be found."""


class PlaybackError(MusicError):
    """Raised when audio stream fails to start or dies unexpectedly."""


class SpotifyError(MusicError):
    """Raised when Spotify metadata lookup fails."""


class NoMirrorFoundError(SpotifyError):
    """Raised when no suitable YouTube mirror meets the matching threshold for a Spotify track."""


class VoiceConnectionError(MusicError):
    """Raised when joining or staying in a voice channel fails."""


class QueueEmptyError(MusicError):
    """Raised when an operation requires items in the queue but it is empty."""


class QueueLimitError(MusicError):
    """Raised when queue exceeds configured maximum capacity."""


class YouTubeExtractionError(MusicError):
    """Raised when yt-dlp encounters a fatal extraction error."""
