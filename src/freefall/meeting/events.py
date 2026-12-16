"""In-process pub/sub event bus backing the live view SSE stream (`GET /events`)."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

MAX_HISTORY = 200


@dataclass(frozen=True)
class Event:
    id: int
    type: str
    data: dict[str, Any]
    ts: float

    def to_sse(self) -> bytes:
        payload = json.dumps(self.data, ensure_ascii=False)
        return f"id: {self.id}\nevent: {self.type}\ndata: {payload}\n\n".encode("utf-8")


class EventBus:
    """Thread-safe event bus with a 200-event replay buffer and SSE subscriber queues."""

    def __init__(self, max_history: int = MAX_HISTORY):
        self._lock = threading.RLock()
        self._next_id = 0
        self._history: deque[Event] = deque(maxlen=max_history)
        self._subscribers: set[queue.Queue[Event | None]] = set()
        self._closed = False

    def publish(self, event_type: str, data: dict[str, Any]) -> Event:
        with self._lock:
            self._next_id += 1
            ev = Event(id=self._next_id, type=event_type, data=dict(data), ts=time.time())
            self._history.append(ev)
            for sub in list(self._subscribers):
                try:
                    sub.put_nowait(ev)
                except queue.Full:
                    pass
            return ev

    def history(self, after_id: int | None = None) -> list[Event]:
        with self._lock:
            if after_id is None:
                return list(self._history)
            return [ev for ev in self._history if ev.id > after_id]

    def subscribe(self, last_event_id: int | None = None) -> tuple[list[Event], queue.Queue[Event | None]]:
        """Return `(replay_events, live_queue)` atomically so no events are missed or duplicated."""
        q: queue.Queue[Event | None] = queue.Queue(maxsize=512)
        with self._lock:
            replay = self.history(after_id=last_event_id)
            if self._closed:
                q.put_nowait(None)
            else:
                self._subscribers.add(q)
            return replay, q

    def unsubscribe(self, q: queue.Queue[Event | None]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for sub in list(self._subscribers):
                try:
                    sub.put_nowait(None)
                except queue.Full:
                    pass
            self._subscribers.clear()
