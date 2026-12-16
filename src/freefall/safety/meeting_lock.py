"""Process-wide acting lock for meeting mode.

While meeting mode is active (either brain `serve` or laptop `client`),
Freefall must never inject mouse or keyboard input, construct a live input
backend, or enter `drive` or `background` session modes.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

REFUSAL_MESSAGE = "refused: meeting mode never acts"


class MeetingLock:
    """Process-wide, thread-safe lock preventing Freefall from acting.

    Supports nested activation (e.g. `freefall meeting start` running both
    server and client in one process) via a reference count. Calling
    `release()` decrements the count; `reset()` clears it unconditionally.
    """

    _lock = threading.RLock()
    _depth = 0

    @classmethod
    def activate(cls) -> None:
        with cls._lock:
            cls._depth += 1

    @classmethod
    def release(cls) -> None:
        with cls._lock:
            if cls._depth > 0:
                cls._depth -= 1

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._depth = 0

    @classmethod
    def active(cls) -> bool:
        with cls._lock:
            return cls._depth > 0

    @classmethod
    @contextmanager
    def held(cls) -> Iterator[None]:
        cls.activate()
        try:
            yield
        finally:
            cls.release()
