"""The last warnings and errors, kept in memory for the admin panel."""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

TAIL: deque[dict[str, Any]] = deque(maxlen=200)


class TailHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1]:
                text += f" - {type(record.exc_info[1]).__name__}: {record.exc_info[1]}"
        except Exception:  # noqa: BLE001 - a broken log line must not raise
            return
        if TAIL and TAIL[-1]["text"] == text[:600] and TAIL[-1]["source"] == record.name:
            TAIL[-1].update(at=int(record.created), times=TAIL[-1]["times"] + 1)
        else:
            TAIL.append({"at": int(record.created), "level": record.levelname, "source": record.name, "text": text[:600], "times": 1})


def install() -> None:
    root = logging.getLogger()
    if not any(isinstance(h, TailHandler) for h in root.handlers):
        root.addHandler(TailHandler(level=logging.WARNING))
