"""Where the running command was used: (server, channel). Lets a channel have its own language."""
from __future__ import annotations

from contextvars import ContextVar

current_channel: ContextVar[tuple[int, int] | None] = ContextVar("current_channel", default=None)
