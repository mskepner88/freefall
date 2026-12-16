"""Rolling timestamped meeting notes stored under `<notes_dir>/YYYY-MM-DD-HHMM/notes.md`.

Session folders are created mode 0700 and `notes.md` mode 0600.
No transcript text is ever written to Freefall's `runs/` folder.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .transcribe import Segment


def format_timestamp(seconds: float) -> str:
    """Format elapsed seconds (or epoch seconds if >= 1e9) as HH:MM:SS."""
    if seconds >= 1_000_000_000:
        return time.strftime("%H:%M:%S", time.localtime(seconds))
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _clean_single_line(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def _create_session_dir(base_dir: Path, started_at: datetime) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    stem = started_at.strftime("%Y-%m-%d-%H%M")
    candidate = base_dir / stem
    suffix = 2
    while candidate.exists():
        candidate = base_dir / f"{stem}-{suffix}"
        suffix += 1
    candidate.mkdir(mode=0o700, parents=False, exist_ok=False)
    os.chmod(candidate, 0o700)
    return candidate


class MeetingNotes:
    """Append-only, immediately flushed markdown notes for one meeting session."""

    def __init__(
        self,
        notes_dir: str | Path,
        *,
        session_dir: str | Path | None = None,
        started_at: datetime | None = None,
    ):
        self._lock = threading.RLock()
        self._started_at = started_at or datetime.now()
        self._start_mono = time.monotonic()
        self._closed = False
        self._segments: list[Segment] = []

        if session_dir is not None:
            self.session_dir = Path(session_dir).expanduser()
            self.session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.session_dir, 0o700)
        else:
            self.session_dir = _create_session_dir(Path(notes_dir).expanduser(), self._started_at)

        self.notes_path = self.session_dir / "notes.md"
        if not self.notes_path.exists():
            fd = os.open(self.notes_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"# Meeting {self._started_at.strftime('%Y-%m-%d %H:%M')}\n\n")
                fh.flush()
            os.chmod(self.notes_path, 0o600)

    def _elapsed(self, t: float | None) -> float:
        if t is not None:
            return t
        return max(0.0, time.monotonic() - self._start_mono)

    def _append_line(self, line: str) -> None:
        with self._lock:
            fd = os.open(self.notes_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()

    def append_segment(self, segment: Segment) -> str:
        clean = _clean_single_line(segment.text)
        if not clean:
            return ""
        if segment.speaker:
            label = _clean_single_line(segment.speaker)
        elif segment.source == "me":
            label = "Me"
        else:
            label = "Room"
        line = f"[{format_timestamp(segment.t)}] {label}: {clean}"
        with self._lock:
            self._segments.append(segment)
            self._append_line(line)
        return line

    def rename_speaker(self, old_label: str, new_name: str) -> int:
        """Retroactively rename a speaker label in `notes.md` and in-memory segments."""
        old_clean = _clean_single_line(old_label)
        new_clean = _clean_single_line(new_name)
        if not old_clean or not new_clean or old_clean == new_clean:
            return 0
        old_token = f"] {old_clean}: "
        new_token = f"] {new_clean}: "
        replaced = 0
        with self._lock:
            updated_segments: list[Segment] = []
            for seg in self._segments:
                if seg.source == "room" and (seg.speaker or "Room") == old_clean:
                    updated_segments.append(replace(seg, speaker=new_clean))
                else:
                    updated_segments.append(seg)
            self._segments = updated_segments

            if self.notes_path.is_file():
                lines = self.notes_path.read_text(encoding="utf-8").splitlines()
                new_lines: list[str] = []
                for ln in lines:
                    if old_token in ln:
                        new_lines.append(ln.replace(old_token, new_token, 1))
                        replaced += 1
                    else:
                        new_lines.append(ln)
                if replaced > 0:
                    tmp = self.notes_path.with_suffix(".tmp")
                    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write("\n".join(new_lines) + "\n")
                        fh.flush()
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, self.notes_path)
        return replaced

    def relabel_line(self, exact_line: str, new_speaker: str) -> str | None:
        """Relabel a single `[HH:MM:SS] Speaker: text` line in `notes.md` and in-memory segments."""
        target = _clean_single_line(exact_line)
        new_clean = _clean_single_line(new_speaker)
        if not target or not new_clean or "] " not in target:
            return None
        prefix, rest = target.split("] ", 1)
        if ": " not in rest:
            return None
        _old_speaker, body = rest.split(": ", 1)
        updated_line = f"{prefix}] {new_clean}: {body}"
        if updated_line == target:
            return updated_line
        with self._lock:
            matched = False
            if self.notes_path.is_file():
                lines = self.notes_path.read_text(encoding="utf-8").splitlines()
                new_lines: list[str] = []
                for ln in lines:
                    if not matched and ln.strip() == target:
                        new_lines.append(updated_line)
                        matched = True
                    else:
                        new_lines.append(ln)
                if matched:
                    tmp = self.notes_path.with_suffix(".tmp")
                    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write("\n".join(new_lines) + "\n")
                        fh.flush()
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, self.notes_path)
            if not matched:
                return None
            # Also update matching in-memory segment so future extraction/factcheck sees the right name
            updated_segments: list[Segment] = []
            seg_done = False
            for seg in self._segments:
                if not seg_done and _clean_single_line(seg.text) == body:
                    updated_segments.append(replace(seg, speaker=new_clean))
                    seg_done = True
                else:
                    updated_segments.append(seg)
            self._segments = updated_segments
            return updated_line

    def append_action(self, action_id: int, kind: str, title: str, t: float | None = None) -> str:
        clean_title = _clean_single_line(title)
        line = f"[{format_timestamp(self._elapsed(t))}] ACTION #{action_id} ({kind}): {clean_title}"
        self._append_line(line)
        return line

    def close(self, t: float | None = None) -> str:
        with self._lock:
            if self._closed:
                return ""
            self._closed = True
            line = f"[{format_timestamp(self._elapsed(t))}] Meeting ended"
            self._append_line(line)
            return line

    def tail(self, limit: int = 200) -> list[str]:
        with self._lock:
            if not self.notes_path.is_file():
                return []
            lines = self.notes_path.read_text(encoding="utf-8").splitlines()
            return lines[-limit:] if limit > 0 else []

    def recent_segments(self, context_minutes: float) -> list[Segment]:
        window_s = max(0.0, float(context_minutes) * 60.0)
        with self._lock:
            if not self._segments:
                return []
            latest_t = max(s.t for s in self._segments)
            cutoff = latest_t - window_s
            return [s for s in self._segments if s.t >= cutoff]

    def segment_count(self) -> int:
        with self._lock:
            return len(self._segments)
