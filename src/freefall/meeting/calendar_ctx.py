"""Read-only calendar awareness for Freefall Meeting Mode.

Fetches upcoming meetings via an optional user-configured local helper command
(exact same subprocess boundary as `--jira-command`, preserving AT3 zero-egress
in `freefall.meeting`). Provides:
- Upcoming meeting list for the MacBook app and `/panel` ("Up Next")
- Automatic active-meeting matching on session start (titles + attendee roster)
- Concise meeting context fed into action extraction, fact-checking, and coaching
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CalendarAttendee:
    name: str
    email: str = ""
    organizer: bool = False


@dataclass(frozen=True)
class CalendarEvent:
    id: str
    title: str
    start: str
    end: str
    attendees: list[CalendarAttendee] = field(default_factory=list)
    attendee_count: int = 0
    conference_url: str = ""
    location: str = ""
    is_now: bool = False
    minutes_until: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "start": self.start,
            "end": self.end,
            "attendees": [asdict(a) for a in self.attendees],
            "attendee_count": self.attendee_count or len(self.attendees),
            "conference_url": self.conference_url,
            "location": self.location,
            "is_now": self.is_now,
            "minutes_until": self.minutes_until,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CalendarEvent | None:
        title = str(raw.get("title") or "").strip()
        if not title:
            return None
        atts: list[CalendarAttendee] = []
        for item in raw.get("attendees") or []:
            if isinstance(item, dict) and str(item.get("name") or "").strip():
                atts.append(
                    CalendarAttendee(
                        name=str(item["name"]).strip(),
                        email=str(item.get("email") or "").strip(),
                        organizer=bool(item.get("organizer", False)),
                    )
                )
        return cls(
            id=str(raw.get("id") or title)[:96],
            title=title,
            start=str(raw.get("start") or ""),
            end=str(raw.get("end") or ""),
            attendees=atts,
            attendee_count=int(raw.get("attendee_count") or len(atts)),
            conference_url=str(raw.get("conference_url") or ""),
            location=str(raw.get("location") or ""),
            is_now=bool(raw.get("is_now", False)),
            minutes_until=int(raw.get("minutes_until") or 0),
        )


def write_session_meta(session_dir: Path, event: CalendarEvent) -> None:
    """Persist lightweight session metadata (`session_meta.json`, chmod 600) for Past Meetings."""
    path = session_dir / "session_meta.json"
    payload = {
        "title": event.title,
        "calendar_id": event.id,
        "start": event.start,
        "end": event.end,
        "attendees": [a.name for a in event.attendees],
    }
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
        fh.flush()
    os.chmod(path, 0o600)


def read_session_meta(session_dir: Path) -> dict[str, Any]:
    path = session_dir / "session_meta.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


class CalendarProvider:
    """Caches upcoming Outlook events from an optional helper command and tracks the active meeting."""

    def __init__(
        self,
        command: list[str] | None = None,
        *,
        fetcher: Callable[[], list[CalendarEvent]] | None = None,
        cache_ttl_s: float = 60.0,
    ):
        self.command = list(command or [])
        self._fetcher = fetcher
        self.cache_ttl_s = float(cache_ttl_s)
        self._lock = threading.RLock()
        self._cached: list[CalendarEvent] = []
        self._cached_at: float = 0.0
        self._last_error: str = ""
        self._active: CalendarEvent | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.command or self._fetcher is not None)

    def _run_command(self) -> list[CalendarEvent]:
        if self._fetcher is not None:
            return list(self._fetcher())
        if not self.command:
            return []
        res = subprocess.run(
            self.command,
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
        )
        stdout = (res.stdout or "").strip()
        if res.returncode != 0 and not stdout:
            raise RuntimeError((res.stderr or f"calendar command exited {res.returncode}").strip())
        data = json.loads(stdout)
        if isinstance(data, dict) and data.get("error") and not data.get("events"):
            raise RuntimeError(str(data["error"]))
        raw_events = data.get("events") if isinstance(data, dict) else []
        events: list[CalendarEvent] = []
        if isinstance(raw_events, list):
            for item in raw_events:
                if isinstance(item, dict):
                    ev = CalendarEvent.from_dict(item)
                    if ev is not None:
                        events.append(ev)
        return events

    def upcoming(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            stale = (now - self._cached_at) >= self.cache_ttl_s or self._cached_at == 0.0
            if self.enabled and (force or stale):
                try:
                    self._cached = self._run_command()
                    self._cached_at = now
                    self._last_error = ""
                except Exception as exc:
                    self._last_error = str(exc)
                    log.warning("calendar fetch failed: %s", exc)
            return {
                "enabled": self.enabled,
                "events": [e.to_dict() for e in self._cached],
                "active": self._active.to_dict() if self._active else None,
                "error": self._last_error,
            }

    def auto_match_active(self, *, window_minutes: int = 12) -> CalendarEvent | None:
        """Bind the currently occurring meeting or one starting within `window_minutes`."""
        if not self.enabled:
            return None
        self.upcoming(force=True)
        with self._lock:
            for ev in self._cached:
                if ev.is_now or (-15 <= ev.minutes_until <= window_minutes):
                    self._active = ev
                    return ev
            self._active = None
            return None

    def set_active_by_id(self, event_id: str) -> CalendarEvent | None:
        target = (event_id or "").strip()
        with self._lock:
            if not target:
                self._active = None
                return None
            for ev in self._cached:
                if ev.id == target:
                    self._active = ev
                    return ev
            return None

    def active_event(self) -> CalendarEvent | None:
        with self._lock:
            return self._active

    def attendee_names(self) -> list[str]:
        with self._lock:
            if self._active is None:
                return []
            return [a.name for a in self._active.attendees]

    def context_prompt(self) -> str:
        """Concise calendar context string for extraction, fact-checking, and coaching."""
        with self._lock:
            lines: list[str] = []
            if self._active is not None:
                names = ", ".join(a.name for a in self._active.attendees[:12])
                lines.append(f"Current calendar meeting: {self._active.title}")
                if names:
                    lines.append(f"Expected attendees: {names}")
            upcoming_next = [e for e in self._cached if not e.is_now and e.minutes_until >= 0][:2]
            if upcoming_next:
                nxt = "; ".join(f"{e.title} (in {e.minutes_until}m)" for e in upcoming_next)
                lines.append(f"Upcoming on Matt's calendar: {nxt}")
            return "\n".join(lines)
