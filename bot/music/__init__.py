"""
Vantiq Music Package.
Modular, robust, high-performance music engine for Discord.
"""

from bot.music.audio import YTDLPAudioSource
from bot.music.exceptions import (
    MusicError,
    NoMirrorFoundError,
    PlaybackError,
    QueueEmptyError,
    QueueLimitError,
    SpotifyError,
    TrackNotFoundError,
    VoiceConnectionError,
    YouTubeExtractionError,
)
from bot.music.models import LoopMode, MusicTrack, TrackSource, format_duration
from bot.music.player import GuildMusicPlayer
from bot.music.queue import MusicQueue
from bot.music.resolver import SourceResolver
from bot.music.spotify import SpotifyClient
from bot.music.youtube import YouTubeService, is_youtube_url, normalize_youtube_url

__all__ = [
    "MusicTrack",
    "TrackSource",
    "LoopMode",
    "format_duration",
    "MusicError",
    "TrackNotFoundError",
    "PlaybackError",
    "SpotifyError",
    "NoMirrorFoundError",
    "VoiceConnectionError",
    "QueueEmptyError",
    "QueueLimitError",
    "YouTubeExtractionError",
    "SpotifyClient",
    "YouTubeService",
    "is_youtube_url",
    "normalize_youtube_url",
    "YTDLPAudioSource",
    "MusicQueue",
    "SourceResolver",
    "GuildMusicPlayer",
]
