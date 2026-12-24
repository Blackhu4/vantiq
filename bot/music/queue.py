"""
Thread-safe music track queue and history management for Vantiq Discord Bot.
"""

from __future__ import annotations

import random
from typing import Iterator

from bot.music.models import MusicTrack


class MusicQueue:
    """Manages the upcoming tracks and previous playback history for a single guild."""

    def __init__(self, max_history: int = 50) -> None:
        self._tracks: list[MusicTrack] = []
        self._history: list[MusicTrack] = []
        self.max_history = max_history

    def __len__(self) -> int:
        return len(self._tracks)

    def __bool__(self) -> bool:
        return len(self._tracks) > 0

    def __iter__(self) -> Iterator[MusicTrack]:
        return iter(self._tracks)

    @property
    def is_empty(self) -> bool:
        return len(self._tracks) == 0

    @property
    def total_duration_ms(self) -> int:
        return sum(t.duration_ms for t in self._tracks)

    def get_tracks(self) -> list[MusicTrack]:
        """Return a shallow copy of upcoming tracks."""
        return list(self._tracks)

    def get_history(self) -> list[MusicTrack]:
        """Return a shallow copy of recently played tracks."""
        return list(self._history)

    def add(self, track: MusicTrack) -> None:
        """Append a single track to the end of the queue."""
        self._tracks.append(track)

    def add_all(self, tracks: list[MusicTrack]) -> None:
        """Append multiple tracks to the end of the queue."""
        self._tracks.extend(tracks)

    def push_history(self, track: MusicTrack) -> None:
        """Push a completed or skipped track to the history buffer."""
        self._history.append(track)
        if len(self._history) > self.max_history:
            self._history.pop(0)

    def pop_next(self) -> MusicTrack | None:
        """Remove and return the next track in the queue."""
        if not self._tracks:
            return None
        return self._tracks.pop(0)

    def pop_previous(self) -> MusicTrack | None:
        """Retrieve the most recent track from history."""
        if not self._history:
            return None
        return self._history.pop()

    def remove(self, index: int) -> MusicTrack:
        """Remove and return track at 1-based index."""
        if index < 1 or index > len(self._tracks):
            raise IndexError("Érvénytelen sorszám a lejátszási listában.")
        return self._tracks.pop(index - 1)

    def clear(self) -> int:
        """Remove all upcoming tracks and return the number of cleared items."""
        count = len(self._tracks)
        self._tracks.clear()
        return count

    def shuffle(self) -> None:
        """Randomize the order of upcoming tracks."""
        random.shuffle(self._tracks)
