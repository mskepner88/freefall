"""Brain HTTP + SSE server and live approval panel for meeting mode.

Security invariants:
- Binds ONLY to a literal loopback IP (127.0.0.0/8, ::1) or Tailscale IP
  (100.64.0.0/10, fd7a:115c:a1e0::/48). Refuses 0.0.0.0, ::, LAN IPs, and names.
- Requires a 32+ character shared bearer token; refuses to start without one.
- Every endpoint checks the token with constant-time comparison.
- `GET /panel?token=...` sets an HttpOnly, SameSite=Strict cookie and redirects
  to `/panel`. Cookie-authenticated state changes require `X-Freefall-Panel: 1`.
- Activates `MeetingLock` for the server's entire lifetime.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import math
import queue
import socket
import threading
import time
from dataclasses import replace
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from ..safety.meeting_lock import MeetingLock
from .audio import Chunk
from .calendar_ctx import CalendarProvider, read_session_meta, write_session_meta
from .coach import COACH_MODES, EarCoach, FactChecker
from .config import MIN_TOKEN_LEN, MeetingConfig
from .events import EventBus
from .extract import ActionExtractor, classify_segment, is_probable_echo
from .notes import MeetingNotes, format_timestamp
from .panel_html import PANEL_HTML as _PANEL_HTML
from .polish import TranscriptPolisher, load_vocabulary
from .queue import ActionQueue
from .safety import SafetyChecker
from .speakers import SpeakerRegistry
from .summary import generate_meeting_summary, write_summary_file
from .transcribe import Segment, Transcriber

log = logging.getLogger(__name__)

TAILSCALE_V4 = ipaddress.IPv4Network("100.64.0.0/10")
TAILSCALE_V6 = ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
MAX_AUDIO_BYTES = 2 * 1024 * 1024  # 2 MB
COOKIE_NAME = "freefall_meeting_session"
PANEL_HEADER = "X-Freefall-Panel"


def validate_bind_host(host: str) -> str:
    """Allow only literal loopback or Tailscale IP addresses; refuse everything else."""
    raw = (host or "").strip()
    if not raw:
        raise ValueError("meeting serve requires --host / meeting.host (literal Tailscale or loopback IP)")
    bare = raw.strip("[]")
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        raise ValueError(
            f"refused bind host {host!r}: must be a literal loopback or Tailscale IP address (never a hostname)"
        ) from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        raise ValueError(f"refused bind host {host!r}: wildcard bind (0.0.0.0 / ::) is not allowed")
    if ip.is_loopback:
        return str(ip)
    if isinstance(ip, ipaddress.IPv4Address) and ip in TAILSCALE_V4:
        return str(ip)
    if isinstance(ip, ipaddress.IPv6Address) and ip in TAILSCALE_V6:
        return str(ip)
    raise ValueError(
        f"refused bind host {host!r}: only loopback (127.0.0.0/8, ::1) or Tailscale "
        "(100.64.0.0/10, fd7a:115c:a1e0::/48) addresses are permitted"
    )


def validate_token(token: str) -> str:
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LEN or not token.strip():
        raise ValueError(f"meeting server token must be at least {MIN_TOKEN_LEN} characters")
    return token


class MeetingBrain:
    """Coordinates transcription, rolling notes, owner-only commands, extraction, safety, and queue."""

    def __init__(
        self,
        config: MeetingConfig,
        *,
        transcriber: Transcriber | None = None,
        extractor: ActionExtractor | None = None,
        safety_checker: SafetyChecker | None = None,
        event_bus: EventBus | None = None,
        speaker_registry: SpeakerRegistry | None = None,
        calendar_provider: CalendarProvider | None = None,
        fact_checker: FactChecker | None = None,
        coach: EarCoach | None = None,
        session_dir: str | Path | None = None,
        coding_cli_binary: str | None = None,
    ):
        self.config = config
        self._coding_cli_binary = coding_cli_binary
        self.event_bus = event_bus or EventBus()
        self.transcriber = transcriber or Transcriber(config.stt)
        self.speaker_registry: SpeakerRegistry | None = speaker_registry
        if self.speaker_registry is None and config.speaker_id:
            self.speaker_registry = SpeakerRegistry(voices_path=config.voices_path or None)
        self.notes = MeetingNotes(config.resolved_notes_dir(), session_dir=session_dir)
        self.calendar = calendar_provider or CalendarProvider(config.calendar_command)
        self.factcheck_enabled = bool(config.factcheck or fact_checker is not None)
        self.polish_enabled = bool(config.polish)
        self.vocabulary_path = config.vocabulary_path or None
        self.polisher = TranscriptPolisher(
            llm_base_url=config.llm_base_url,
            llm_model=config.llm_model,
            llm_key=config.resolve_llm_key() or "",
            reasoning_effort=config.reasoning_effort,
        )
        self._line_embeddings: dict[str, list[float]] = {}
        self._last_room_mono: float = 0.0
        self._last_line_text: str = ""
        self.fact_checker = fact_checker or FactChecker(
            llm_base_url=config.llm_base_url,
            llm_model=config.llm_model,
            llm_key=config.resolve_llm_key() or "",
            reasoning_effort=config.reasoning_effort,
            session_dir=self.notes.session_dir,
        )
        self.coach = coach or EarCoach(
            llm_base_url=config.llm_base_url,
            llm_model=config.llm_model,
            llm_key=config.resolve_llm_key() or "",
            mode=config.coach_mode,
            reasoning_effort=config.reasoning_effort,
        )
        self.safety_checker = safety_checker or SafetyChecker(
            llm_base_url=config.llm_base_url,
            reviewer_model=config.reviewer_model,
            llm_key=config.resolve_llm_key(),
            coding_repo=config.coding_repo,
            event_bus=self.event_bus,
            reasoning_effort=config.reasoning_effort,
        )
        self.extractor = extractor or ActionExtractor(
            llm_base_url=config.llm_base_url,
            llm_model=config.llm_model,
            llm_key=config.resolve_llm_key(),
            wake_word=config.wake_word,
            reasoning_effort=config.reasoning_effort,
        )
        self.queue = ActionQueue(
            self.notes.session_dir,
            config=config,
            event_bus=self.event_bus,
            safety_checker=self.safety_checker,
            on_action_created=self._on_action_created,
            coding_cli_binary=coding_cli_binary,
        )
        for existing in self.queue.list_actions(newest_first=False):
            self.extractor.remember_title(existing.title)

        self._audio_q: queue.Queue[tuple[Chunk, bool] | None] = queue.Queue()
        self._coach_q: queue.Queue[Segment | None] = queue.Queue()
        self._state_lock = threading.RLock()
        self._extract_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pending_audio = 0
        self._pending_coach = 0
        self._extracting = False
        self._unextracted_segments = 0
        self._pending_commands: list[tuple[Segment, str]] = []
        self._idle_cond = threading.Condition(self._state_lock)

        self._audio_thread = threading.Thread(target=self._audio_worker, name="meeting-audio", daemon=True)
        self._extract_thread = threading.Thread(target=self._extract_timer_loop, name="meeting-extract", daemon=True)
        self._coach_thread = threading.Thread(target=self._coach_worker, name="meeting-coach", daemon=True)
        self._started = False

    def _on_action_created(self, item) -> None:
        self.notes.append_action(item.id, item.kind, item.title)

    def start_workers(self) -> None:
        if self._started:
            return
        self._started = True
        self.transcriber.preload()
        if self.speaker_registry is not None:
            self.speaker_registry.preload()
        self._audio_thread.start()
        self._extract_thread.start()
        self._coach_thread.start()

    def start_new_session(self) -> dict[str, Any]:
        """Finish any previous session with segments and roll over to a fresh timestamped folder."""
        self.flush(timeout=15.0)
        had_segments = self.notes.segment_count() > 0
        had_actions = bool(self.queue.list_actions(newest_first=False))
        if had_segments:
            self.notes.close()
            if not (self.notes.session_dir / "summary.md").is_file():
                try:
                    self.generate_summary(timeout=httpx.Timeout(10.0, connect=1.0))
                except Exception as exc:
                    log.warning("session rollover summary failed: %s", exc)

        old_empty_dir: Path | None = None
        with self._state_lock:
            old_notes = self.notes
            old_queue = self.queue
            old_queue.shutdown(wait=True)
            if not had_segments and not had_actions:
                old_empty_dir = old_notes.session_dir

            self.notes = MeetingNotes(self.config.resolved_notes_dir())
            self.extractor = ActionExtractor(
                llm_base_url=self.config.llm_base_url,
                llm_model=self.config.llm_model,
                llm_key=self.config.resolve_llm_key(),
                wake_word=self.config.wake_word,
                reasoning_effort=self.config.reasoning_effort,
            )
            self.queue = ActionQueue(
                self.notes.session_dir,
                config=self.config,
                event_bus=self.event_bus,
                safety_checker=self.safety_checker,
                on_action_created=self._on_action_created,
                coding_cli_binary=self._coding_cli_binary,
            )
            self._unextracted_segments = 0
            self._pending_commands.clear()
            if self.speaker_registry is not None:
                self.speaker_registry.reset_session()
            self._line_embeddings.clear()
            self._last_room_mono = 0.0
            self._last_line_text = ""
            self.fact_checker.reset_session(session_dir=self.notes.session_dir)
            self.coach.reset_session()
            sid = self.notes.session_dir.name
            new_dir = self.notes.session_dir

        matched_ev = self.calendar.auto_match_active()
        if matched_ev is not None:
            write_session_meta(new_dir, matched_ev)

        if old_empty_dir is not None and old_empty_dir != new_dir:
            try:
                for child in old_empty_dir.iterdir():
                    if child.is_file() and child.name in ("notes.md", "actions.jsonl", "session_meta.json"):
                        child.unlink(missing_ok=True)
                old_empty_dir.rmdir()
            except OSError:
                pass

        self.event_bus.publish("session", {"session": sid, "title": matched_ev.title if matched_ev else ""})
        return {
            "session": sid,
            "notes_dir": str(new_dir),
            "title": matched_ev.title if matched_ev else "",
            "calendar": matched_ev.to_dict() if matched_ev else None,
        }

    def finish_session(self) -> dict[str, Any]:
        """Flush pending audio/extraction, mark `Meeting ended`, and generate `summary.md`."""
        self.flush(timeout=20.0)
        self.notes.close()
        summary = ""
        if self.notes.segment_count() > 0:
            summary = self.generate_summary(timeout=httpx.Timeout(20.0, connect=1.0))
        return {"session": self.notes.session_dir.name, "summary": summary}

    def _session_preview(self, notes_file: Path, summary_file: Path) -> tuple[str, int]:
        line_count = 0
        first_transcript = ""
        if notes_file.is_file():
            for raw in notes_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = raw.strip()
                if s.startswith("[") and "] " in s:
                    after = s.split("] ", 1)[1].strip()
                    if after.lower().startswith("meeting ended"):
                        continue
                    line_count += 1
                    if not first_transcript:
                        first_transcript = after.split(": ", 1)[1] if ": " in after else after
        preview = ""
        if summary_file.is_file():
            for raw in summary_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = raw.strip()
                if not s or s.startswith("#"):
                    continue
                cleaned = s.lstrip("*-•0123456789.) ").replace("**", "").strip()
                if cleaned:
                    preview = cleaned
                    break
        if not preview:
            preview = first_transcript
        if len(preview) > 96:
            preview = preview[:93].rstrip() + "..."
        return preview, line_count

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        base = self.config.resolved_notes_dir()
        if not base.is_dir():
            return []
        current_name = self.notes.session_dir.name
        rows: list[dict[str, Any]] = []
        for entry in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            notes_file = entry / "notes.md"
            summary_file = entry / "summary.md"
            journal_file = entry / "actions.jsonl"
            if not notes_file.is_file() and entry.name != current_name:
                continue
            action_count = 0
            if journal_file.is_file():
                for ln in journal_file.read_text(encoding="utf-8").splitlines():
                    if '"op": "create"' in ln or '"op":"create"' in ln:
                        action_count += 1
            preview, line_count = self._session_preview(notes_file, summary_file)
            if entry.name != current_name and line_count == 0 and not summary_file.is_file() and action_count == 0:
                continue
            meta = read_session_meta(entry)
            rows.append(
                {
                    "id": entry.name,
                    "title": str(meta.get("title") or ""),
                    "attendees": meta.get("attendees") if isinstance(meta.get("attendees"), list) else [],
                    "current": entry.name == current_name,
                    "has_notes": notes_file.is_file(),
                    "has_summary": summary_file.is_file(),
                    "action_count": action_count,
                    "line_count": line_count,
                    "preview": preview,
                    "bytes": notes_file.stat().st_size if notes_file.is_file() else 0,
                }
            )
            if len(rows) >= limit:
                break
        return rows

    def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        clean = (session_id or "").strip()
        if not clean or "/" in clean or "\\" in clean or clean in (".", "..") or ".." in clean:
            return None
        base = self.config.resolved_notes_dir().resolve()
        target = (base / clean).resolve()
        if target.parent != base or not target.is_dir():
            return None
        notes_file = target / "notes.md"
        summary_file = target / "summary.md"
        notes_text = notes_file.read_text(encoding="utf-8") if notes_file.is_file() else ""
        summary_text = summary_file.read_text(encoding="utf-8") if summary_file.is_file() else ""
        meta = read_session_meta(target)
        factchecks: list[dict[str, Any]] = []
        fc_file = target / "factchecks.jsonl"
        if fc_file.is_file():
            for ln in fc_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        factchecks.append(obj)
                except json.JSONDecodeError:
                    continue
        return {
            "id": clean,
            "title": str(meta.get("title") or ""),
            "attendees": meta.get("attendees") if isinstance(meta.get("attendees"), list) else [],
            "notes": notes_text,
            "summary": summary_text,
            "factchecks": factchecks,
            "current": clean == self.notes.session_dir.name,
        }

    def set_active_calendar_event(self, event_id: str) -> dict[str, Any]:
        ev = self.calendar.set_active_by_id(event_id)
        if ev is not None:
            write_session_meta(self.notes.session_dir, ev)
        payload = self.calendar.upcoming(force=False)
        self.event_bus.publish("calendar", payload)
        return payload

    def set_coach_mode(self, mode: str) -> dict[str, Any]:
        new_mode = self.coach.set_mode(mode)
        payload = {"mode": new_mode, "modes": list(COACH_MODES)}
        self.event_bus.publish("coach", payload)
        return payload

    def nudge_coach(self, mode_override: str | None = None) -> dict[str, Any]:
        recent = self.notes.recent_segments(self.config.context_minutes)
        effective_mode = (mode_override or self.coach.mode).strip().lower()
        if effective_mode == "off":
            effective_mode = "ask"
        cue = self.coach.suggest(
            recent,
            calendar_context=self.calendar.context_prompt(),
            mode_override=effective_mode,
            force=True,
        )
        if cue is not None:
            self.event_bus.publish("cue", cue.to_dict())
            return {"cue": cue.to_dict()}
        return {"cue": None}

    def rename_speaker(self, old_label: str, new_name: str) -> dict[str, Any]:
        if self.speaker_registry is None:
            self.speaker_registry = SpeakerRegistry(voices_path=self.config.voices_path or None)
        res = self.speaker_registry.rename(old_label, new_name, persist=True)
        replaced = self.notes.rename_speaker(res["from"], res["to"])
        res["replaced_lines"] = replaced
        speakers_state = self.speaker_registry.list_speakers()
        self.event_bus.publish("speakers", {"renamed": res, **speakers_state})
        return {**res, **speakers_state}

    def forget_speaker(self, name: str) -> dict[str, Any]:
        clean = (name or "").strip()
        if self.speaker_registry is None:
            return {"removed": False, "name": clean, "enrolled": [], "session": []}
        removed = self.speaker_registry.forget(clean)
        speakers_state = self.speaker_registry.list_speakers()
        self.event_bus.publish("speakers", {"forgotten": clean, **speakers_state})
        return {"removed": removed, "name": clean, **speakers_state}

    def tag_line_speaker(self, line: str, speaker: str, *, remember_voice: bool = True) -> dict[str, Any]:
        """Relabel one transcript line live and optionally enroll its stored audio voiceprint."""
        clean_speaker = " ".join((speaker or "").splitlines()).strip()[:64]
        if not clean_speaker:
            raise ValueError("speaker name cannot be empty")
        if clean_speaker.lower() == "room":
            raise ValueError("speaker name cannot be reserved label 'Room'")

        updated_line = self.notes.relabel_line(line, clean_speaker)
        if updated_line is None:
            raise ValueError("transcript line not found in current session")

        persisted = False
        with self._state_lock:
            emb = self._line_embeddings.pop(line.strip(), None)
            if emb is not None:
                self._line_embeddings[updated_line] = emb
        if remember_voice and emb is not None:
            if self.speaker_registry is None:
                self.speaker_registry = SpeakerRegistry(voices_path=self.config.voices_path or None)
            self.speaker_registry.enroll_embedding(clean_speaker, emb)
            persisted = True

        speakers_state = (
            self.speaker_registry.list_speakers()
            if self.speaker_registry is not None
            else {"enrolled": [], "session": []}
        )
        res = {"line": updated_line, "speaker": clean_speaker, "persisted": persisted, **speakers_state}
        self.event_bus.publish("speakers", {"renamed": {"from": "", "to": clean_speaker}, **speakers_state})
        return res

    def _build_stt_prompt(self) -> str:
        parts: list[str] = []
        ev = self.calendar.active_event()
        if ev is not None:
            parts.append(ev.title)
            if ev.attendees:
                parts.append(", ".join(a.name for a in ev.attendees[:10]))
        vocab = load_vocabulary(self.vocabulary_path)
        if vocab:
            parts.append(", ".join(vocab[:35]))
        if self._last_line_text:
            parts.append(self._last_line_text[-140:])
        return ". ".join(p for p in parts if p).strip()[:450]

    def generate_summary(self, *, timeout: float | httpx.Timeout = 30.0) -> str:
        """Generate and persist `summary.md` in the session directory."""
        self.event_bus.publish("activity", {"state": "summarizing", "detail": "generating meeting recap"})
        try:
            content = generate_meeting_summary(
                self.notes.tail(200),
                self.queue.list_actions(newest_first=False),
                llm_base_url=self.config.llm_base_url,
                llm_model=self.config.llm_model,
                llm_key=self.config.resolve_llm_key(),
                reasoning_effort=self.config.reasoning_effort,
                timeout_s=timeout,
            )
            write_summary_file(self.notes.session_dir, content)
            return content
        finally:
            self.event_bus.publish("activity", {"state": "idle", "detail": ""})

    def read_summary(self) -> str:
        path = self.notes.session_dir / "summary.md"
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return ""

    def stop_workers(self) -> None:
        self._stop_event.set()
        if self._started:
            self._audio_q.put(None)
            self._coach_q.put(None)
            self._audio_thread.join(timeout=5.0)
            self._extract_thread.join(timeout=5.0)
            self._coach_thread.join(timeout=5.0)
        self.queue.shutdown(wait=True)
        self.notes.close()
        if self.notes.segment_count() > 0 and not (self.notes.session_dir / "summary.md").is_file():
            try:
                self.generate_summary(timeout=httpx.Timeout(10.0, connect=1.0))
            except Exception as exc:
                log.warning("end-of-meeting recap failed: %s", exc)
        self.event_bus.close()

    def enqueue_audio(self, chunk: Chunk, *, partial: bool = False) -> None:
        with self._state_lock:
            self._pending_audio += 1
        self._audio_q.put((chunk, partial))

    def _audio_worker(self) -> None:
        while True:
            item = self._audio_q.get()
            if item is None:
                self._audio_q.task_done()
                return
            chunk, is_partial = item
            try:
                stt_prompt = self._build_stt_prompt()
                if is_partial:
                    seg = self.transcriber.transcribe(chunk, prompt=stt_prompt)
                    if seg is not None:
                        label = "Me (speaking)" if seg.source == "me" else "Room (speaking)"
                        self.event_bus.publish(
                            "partial",
                            {
                                "t": seg.t,
                                "source": seg.source,
                                "text": seg.text,
                                "line": f"[{format_timestamp(seg.t)}] {label}: {seg.text}",
                            },
                        )
                else:
                    self.event_bus.publish("activity", {"state": "transcribing", "detail": f"{chunk.source} chunk"})
                    seg = self.transcriber.transcribe(chunk, prompt=stt_prompt)
                    if seg is not None:
                        if self.polish_enabled:
                            polished = self.polisher.polish(
                                seg.text,
                                calendar_context=self.calendar.context_prompt(),
                                vocabulary=load_vocabulary(self.vocabulary_path),
                                previous_line=self._last_line_text,
                            )
                            if polished:
                                seg = replace(seg, text=polished)
                        emb_vec: list[float] | None = None
                        if self.speaker_registry is not None:
                            try:
                                if seg.source == "room":
                                    self._last_room_mono = time.monotonic()
                                    emb_vec = self.speaker_registry.embed_audio(chunk.pcm16_mono_16k)
                                    sp = self.speaker_registry.identify(chunk.pcm16_mono_16k)
                                    if sp:
                                        seg = replace(seg, speaker=sp)
                                else:
                                    emb_vec = self.speaker_registry.embed_audio(chunk.pcm16_mono_16k)
                                    # When only a single mic channel is active (no Room audio in last 30s),
                                    # match enrolled colleagues' voiceprints automatically.
                                    if emb_vec and (time.monotonic() - self._last_room_mono) > 30.0:
                                        matched = self.speaker_registry.match_enrolled(emb_vec, threshold=0.62)
                                        if matched and matched.lower() != "me":
                                            seg = replace(seg, speaker=matched)
                            except Exception as exc:
                                log.warning("speaker identification failed: %s", exc)
                        self._last_line_text = seg.text
                        self.process_segment(seg, embedding=emb_vec)
            except Exception as exc:
                log.warning("meeting audio transcription failed: %s", exc)
            finally:
                if not is_partial:
                    self.event_bus.publish("activity", {"state": "idle", "detail": ""})
                with self._idle_cond:
                    self._pending_audio = max(0, self._pending_audio - 1)
                    if self._pending_audio == 0:
                        self._idle_cond.notify_all()
                self._audio_q.task_done()

    def process_segment(self, segment: Segment, *, embedding: list[float] | None = None) -> list[Any]:
        """Record a transcribed segment, enforce owner-only commands, and return any newly queued actions."""
        recent_before = self.notes.recent_segments(1.0)
        line = self.notes.append_segment(segment)
        if not line:
            return []
        if embedding is not None:
            with self._state_lock:
                self._line_embeddings[line] = embedding
                if len(self._line_embeddings) > 300:
                    oldest = next(iter(self._line_embeddings))
                    self._line_embeddings.pop(oldest, None)
        self.event_bus.publish(
            "segment",
            {
                "t": segment.t,
                "source": segment.source,
                "speaker": segment.speaker,
                "text": segment.text,
                "ptt": segment.ptt,
                "line": line,
            },
        )
        if is_probable_echo(segment, recent_before):
            self.event_bus.publish(
                "safety",
                {
                    "action_id": None,
                    "kind": "echo",
                    "title": segment.text[:80],
                    "verdict": "refuse",
                    "reason": "ignored probable speaker echo from Room audio",
                    "stage": "echo",
                    "rule_verdict": "refuse",
                    "reviewer_verdict": None,
                },
            )
            return []
        match = classify_segment(segment, wake_word=self.config.wake_word)
        if match.directive == "approve":
            waiting = self.queue.newest_waiting()
            if waiting is not None:
                try:
                    self.queue.approve(waiting.id, by_user=True)
                except (PermissionError, ValueError, KeyError) as exc:
                    log.warning("voice approve failed for action #%s: %s", waiting.id, exc)
            return []
        if match.directive == "reject":
            waiting = self.queue.newest_waiting()
            if waiting is not None:
                try:
                    self.queue.reject(waiting.id, reason="rejected by owner command")
                except (ValueError, KeyError) as exc:
                    log.warning("voice reject failed for action #%s: %s", waiting.id, exc)
            return []
        if match.directive == "command":
            with self._state_lock:
                self._pending_commands.append((segment, match.command_text))
                self._unextracted_segments += 1
            return self.run_extraction_once()

        with self._state_lock:
            self._unextracted_segments += 1
        if self._started and (self.factcheck_enabled or self.coach.mode != "off"):
            with self._state_lock:
                self._pending_coach += 1
            self._coach_q.put(segment)
        return []

    def _coach_worker(self) -> None:
        while True:
            seg = self._coach_q.get()
            if seg is None:
                self._coach_q.task_done()
                return
            try:
                recent = self.notes.recent_segments(self.config.context_minutes)
                cal_ctx = self.calendar.context_prompt()
                emitted_whisper = False
                if self.factcheck_enabled:
                    fc = self.fact_checker.check(recent, seg, calendar_context=cal_ctx)
                    if fc is not None:
                        self.event_bus.publish("factcheck", fc.to_dict())
                        if self.coach.mode != "off" and fc.verdict in ("correction", "contradiction") and fc.whisper:
                            cue = self.coach.record_cue(fc.whisper, mode="fact", kind="fact")
                            if cue is not None:
                                self.event_bus.publish("cue", cue.to_dict())
                                emitted_whisper = True
                if (
                    not emitted_whisper
                    and self.coach.mode in ("ask", "serious", "funny", "story")
                    and seg.source == "room"
                ):
                    cue = self.coach.suggest(recent, calendar_context=cal_ctx, force=False)
                    if cue is not None:
                        self.event_bus.publish("cue", cue.to_dict())
            except Exception as exc:
                log.debug("coach/factcheck worker error: %s", exc)
            finally:
                with self._idle_cond:
                    self._pending_coach = max(0, self._pending_coach - 1)
                    if self._pending_coach == 0:
                        self._idle_cond.notify_all()
                self._coach_q.task_done()

    def run_extraction_once(self) -> list[Any]:
        """Run one extraction cycle over recent context and any pending owner commands."""
        with self._extract_lock:
            with self._state_lock:
                if self._unextracted_segments == 0 and not self._pending_commands:
                    return []
                commands = list(self._pending_commands)
                self._pending_commands.clear()
                self._unextracted_segments = 0
                self._extracting = True
            created = []
            try:
                self.event_bus.publish("activity", {"state": "extracting", "detail": "extracting action items"})
                recent = self.notes.recent_segments(self.config.context_minutes)
                extracted = self.extractor.extract(recent, commands=commands)
                for act in extracted:
                    item = self.queue.propose(
                        act.kind,
                        act.title,
                        act.details,
                        owner=act.owner,
                        to=act.to,
                        from_command=act.from_command,
                    )
                    created.append(item)
            finally:
                self.event_bus.publish("activity", {"state": "idle", "detail": ""})
                with self._idle_cond:
                    self._extracting = False
                    self._idle_cond.notify_all()
            return created

    def _extract_timer_loop(self) -> None:
        interval = max(1.0, float(self.config.extract_every_seconds))
        while not self._stop_event.wait(timeout=interval):
            try:
                self.run_extraction_once()
            except Exception as exc:
                log.warning("periodic action extraction error: %s", exc)

    def flush(self, timeout: float = 30.0) -> bool:
        """Drain pending audio, run extraction on new segments, and wait for queue workers."""
        deadline = time.monotonic() + timeout
        with self._idle_cond:
            while self._pending_audio > 0 or self._pending_coach > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._idle_cond.wait(timeout=rem)
        self.run_extraction_once()
        rem = max(0.1, deadline - time.monotonic())
        return self.queue.wait_idle(timeout=rem)

    def is_idle(self) -> bool:
        with self._state_lock:
            return (
                self._pending_audio == 0
                and self._pending_coach == 0
                and not self._extracting
                and self._unextracted_segments == 0
                and self.queue.is_idle()
            )

    def health_payload(self) -> dict[str, Any]:
        active_ev = self.calendar.active_event()
        with self._state_lock:
            return {
                "ok": True,
                "idle": self.is_idle(),
                "session": self.notes.session_dir.name,
                "session_title": active_ev.title if active_ev else "",
                "speaker_id": self.speaker_registry is not None,
                "factcheck": self.factcheck_enabled,
                "coach_mode": self.coach.mode,
                "calendar_enabled": self.calendar.enabled,
                "pending_audio": self._pending_audio,
                "active_workers": self.queue.active_workers(),
                "extracting": self._extracting,
            }


class _DualStackThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, brain: MeetingBrain, token: str, heartbeat_s: float):
        host, _ = server_address
        ip = ipaddress.ip_address(host)
        self.address_family = socket.AF_INET6 if isinstance(ip, ipaddress.IPv6Address) else socket.AF_INET
        self.brain = brain
        self.token = token
        self.heartbeat_s = heartbeat_s
        super().__init__(server_address, handler_cls)


class _MeetingRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _DualStackThreadingHTTPServer

    def log_message(self, format: str, *args) -> None:
        # Never log raw query strings (which may include ?token= on /panel).
        log.debug("meeting-http %s %s", self.command, urlsplit(self.path).path)

    def _send_json(self, status: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if int(status) >= 400:
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if int(status) >= 400:
            self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _bearer_valid(self) -> bool:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return False
        candidate = auth[7:]
        return hmac.compare_digest(candidate, self.server.token)

    def _cookie_valid(self) -> bool:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(COOKIE_NAME)
        if morsel is None:
            return False
        return hmac.compare_digest(morsel.value, self.server.token)

    def _authenticate(self, *, mutating: bool = False) -> bool:
        if self._bearer_valid():
            return True
        if self._cookie_valid():
            if mutating and self.headers.get(PANEL_HEADER) != "1":
                self._send_json(HTTPStatus.FORBIDDEN, {"error": f"missing {PANEL_HEADER}: 1 header"})
                return False
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return False

    def _parse_action_route(self, path: str) -> tuple[int, str] | None:
        parts = [p for p in path.split("/") if p]
        if len(parts) == 3 and parts[0] == "actions":
            try:
                return int(parts[1]), parts[2]
            except ValueError:
                return None
        return None

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/panel":
            query_tokens = qs.get("token")
            if query_tokens:
                tok = query_tokens[0]
                if not hmac.compare_digest(tok, self.server.token):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid token"})
                    return
                view = (qs.get("view") or [""])[0].strip().lower()
                location = f"/panel#{view}" if view in ("history", "voices") else "/panel"
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", location)
                self.send_header("Set-Cookie", f"{COOKIE_NAME}={self.server.token}; HttpOnly; SameSite=Strict; Path=/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not self._authenticate(mutating=False):
                return
            self._send_bytes(HTTPStatus.OK, _PANEL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if not self._authenticate(mutating=False):
            return

        if path == "/health":
            self._send_json(HTTPStatus.OK, self.server.brain.health_payload())
            return

        if path == "/actions":
            items = [a.to_dict() for a in self.server.brain.queue.list_actions(newest_first=True)]
            self._send_json(HTTPStatus.OK, {"actions": items})
            return

        if path == "/notes":
            self._send_json(HTTPStatus.OK, {"lines": self.server.brain.notes.tail(200)})
            return

        if path == "/summary":
            self._send_json(HTTPStatus.OK, {"summary": self.server.brain.read_summary()})
            return

        if path == "/sessions":
            self._send_json(HTTPStatus.OK, {"sessions": self.server.brain.list_sessions()})
            return

        if path.startswith("/sessions/"):
            sid = unquote(path[len("/sessions/") :])
            detail = self.server.brain.get_session_detail(sid)
            if detail is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "session not found"})
                return
            self._send_json(HTTPStatus.OK, detail)
            return

        if path == "/speakers":
            reg = self.server.brain.speaker_registry
            data = reg.list_speakers() if reg is not None else {"enrolled": [], "session": []}
            self._send_json(
                HTTPStatus.OK,
                {
                    "enabled": reg is not None,
                    "suggested_names": self.server.brain.calendar.attendee_names(),
                    **data,
                },
            )
            return

        if path == "/calendar/upcoming":
            refresh = (qs.get("refresh") or ["0"])[0].strip().lower() in ("1", "true", "yes")
            self._send_json(HTTPStatus.OK, self.server.brain.calendar.upcoming(force=refresh))
            return

        if path == "/factchecks":
            items = [fc.to_dict() for fc in self.server.brain.fact_checker.list_items()]
            self._send_json(
                HTTPStatus.OK,
                {"enabled": self.server.brain.factcheck_enabled, "factchecks": items},
            )
            return

        if path == "/coach":
            cues = [c.to_dict() for c in self.server.brain.coach.list_cues()]
            self._send_json(
                HTTPStatus.OK,
                {
                    "mode": self.server.brain.coach.mode,
                    "modes": list(COACH_MODES),
                    "cues": cues,
                },
            )
            return

        if path == "/events":
            self._handle_sse(qs)
            return

        route = self._parse_action_route(path)
        if route is not None and route[1] == "draft":
            action_id, _ = route
            item = self.server.brain.queue.get(action_id)
            if item is None or not item.draft_path:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "draft not found"})
                return
            draft_file = Path(item.draft_path)
            if not draft_file.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "draft file missing"})
                return
            ctype = "message/rfc822" if draft_file.suffix == ".eml" else "text/markdown; charset=utf-8"
            self._send_bytes(HTTPStatus.OK, draft_file.read_bytes(), ctype)
            return

        if route is not None and route[1] == "log":
            action_id, _ = route
            item = self.server.brain.queue.get(action_id)
            if item is None or not item.log_path:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "log not found"})
                return
            log_file = Path(item.log_path)
            if not log_file.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "log file missing"})
                return
            self._send_bytes(HTTPStatus.OK, log_file.read_bytes(), "text/plain; charset=utf-8")
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _handle_sse(self, qs: dict[str, list[str]]) -> None:
        qs_last = qs.get("last_event_id")
        raw_last = self.headers.get("Last-Event-ID") or (qs_last[0] if qs_last else None)
        last_id: int | None = None
        if raw_last is not None:
            try:
                last_id = int(str(raw_last).strip())
            except ValueError:
                last_id = None

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        replay, sub_q = self.server.brain.event_bus.subscribe(last_event_id=last_id)
        try:
            for ev in replay:
                self.wfile.write(ev.to_sse())
            self.wfile.flush()
            while True:
                try:
                    live_ev = sub_q.get(timeout=self.server.heartbeat_s)
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    continue
                if live_ev is None:
                    break
                self.wfile.write(live_ev.to_sse())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.brain.event_bus.unsubscribe(sub_q)
            self.close_connection = True

    def do_POST(self) -> None:
        if not self._authenticate(mutating=True):
            return

        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/audio":
            self._handle_audio(qs)
            return

        if path == "/flush":
            ok = self.server.brain.flush(timeout=30.0)
            self._send_json(HTTPStatus.OK, {"ok": ok, **self.server.brain.health_payload()})
            return

        if path == "/summary":
            text = self.server.brain.generate_summary()
            self._send_json(HTTPStatus.OK, {"summary": text})
            return

        if path == "/session/new":
            info = self.server.brain.start_new_session()
            self._send_json(HTTPStatus.OK, info)
            return

        if path == "/session/end":
            info = self.server.brain.finish_session()
            self._send_json(HTTPStatus.OK, info)
            return

        if path == "/speakers/rename":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 8192:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid rename body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "body must be JSON object"})
                return
            old_lbl = payload.get("from")
            new_lbl = payload.get("to")
            if not isinstance(old_lbl, str) or not isinstance(new_lbl, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "fields 'from' and 'to' must be strings"})
                return
            try:
                res = self.server.brain.rename_speaker(old_lbl, new_lbl)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/calendar/active":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 4096:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            event_id = payload.get("event_id") if isinstance(payload, dict) else None
            if not isinstance(event_id, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'event_id' must be a string"})
                return
            self._send_json(HTTPStatus.OK, self.server.brain.set_active_calendar_event(event_id))
            return

        if path == "/coach/mode":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 2048:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            mode_val = payload.get("mode") if isinstance(payload, dict) else None
            if not isinstance(mode_val, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'mode' must be a string"})
                return
            try:
                res = self.server.brain.set_coach_mode(mode_val)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/coach/nudge":
            mode_override: str | None = None
            raw_len = int(self.headers.get("Content-Length") or 0)
            if 0 < raw_len <= 2048:
                try:
                    payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
                    if isinstance(payload, dict) and isinstance(payload.get("mode"), str):
                        mode_override = payload["mode"]
                except (UnicodeDecodeError, json.JSONDecodeError):
                    pass
            res = self.server.brain.nudge_coach(mode_override=mode_override)
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/notes/tag-line":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 16384:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "body must be JSON object"})
                return
            line_val = payload.get("line")
            speaker_val = payload.get("speaker")
            remember = bool(payload.get("remember_voice", True))
            if not isinstance(line_val, str) or not isinstance(speaker_val, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "fields 'line' and 'speaker' must be strings"})
                return
            try:
                res = self.server.brain.tag_line_speaker(line_val, speaker_val, remember_voice=remember)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/speakers/forget":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 4096:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            name = payload.get("name") if isinstance(payload, dict) else None
            if not isinstance(name, str) or not name.strip():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'name' must be a non-empty string"})
                return
            res = self.server.brain.forget_speaker(name)
            self._send_json(HTTPStatus.OK, res)
            return

        route = self._parse_action_route(path)
        if route is not None:
            action_id, op = route
            try:
                if op == "approve":
                    item = self.server.brain.queue.approve(action_id, by_user=True)
                elif op == "reject":
                    item = self.server.brain.queue.reject(action_id)
                elif op == "done":
                    item = self.server.brain.queue.mark_done(action_id)
                elif op == "edit":
                    raw_len = int(self.headers.get("Content-Length") or 0)
                    if raw_len <= 0 or raw_len > 65536:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid edit body size"})
                        return
                    try:
                        payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                        return
                    if not isinstance(payload, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "edit body must be a JSON object"})
                        return
                    title = payload.get("title")
                    details = payload.get("details")
                    to_val = payload.get("to")
                    if title is not None and not isinstance(title, str):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "title must be a string"})
                        return
                    if details is not None and not isinstance(details, str):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "details must be a string"})
                        return
                    if to_val is not None and (
                        not isinstance(to_val, list) or not all(isinstance(x, str) for x in to_val)
                    ):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "to must be a list of strings"})
                        return
                    item = self.server.brain.queue.edit(action_id, title=title, details=details, to=to_val)
                    self.server.brain.extractor.remember_title(item.title)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown action operation"})
                    return
            except KeyError:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown action #{action_id}"})
                return
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            note = ""
            if op == "approve" and item.kind == "jira" and item.state == "draft_ready":
                note = "No jira_command configured on brain; draft saved locally (use Copy Draft or configure jira_command)."
            resp_body: dict[str, Any] = {"action": item.to_dict()}
            if note:
                resp_body["note"] = note
            self._send_json(HTTPStatus.OK, resp_body)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _handle_audio(self, qs: dict[str, list[str]]) -> None:
        source = (qs.get("source") or [""])[0].strip().lower()
        if source not in ("me", "room"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "source must be 'me' or 'room'"})
            return
        raw_t = (qs.get("t") or ["0"])[0]
        try:
            t_val = float(raw_t)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid timestamp t"})
            return
        if not math.isfinite(t_val) or t_val < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "timestamp t must be finite and non-negative"})
            return
        ptt_raw = (qs.get("ptt") or ["0"])[0].strip().lower()
        ptt = ptt_raw in ("1", "true", "yes")
        partial_raw = (qs.get("partial") or ["0"])[0].strip().lower()
        is_partial = partial_raw in ("1", "true", "yes")

        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
            return
        try:
            content_len = int(raw_len)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            return
        if content_len < 0 or content_len > MAX_AUDIO_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": f"audio chunk exceeds {MAX_AUDIO_BYTES} bytes"}
            )
            return

        body = self.rfile.read(content_len) if content_len > 0 else b""
        chunk = Chunk(source=source, t_start=t_val, pcm16_mono_16k=body, ptt=ptt)  # type: ignore[arg-type]
        self.server.brain.enqueue_audio(chunk, partial=is_partial)
        self._send_json(HTTPStatus.ACCEPTED, {"queued": True})


class MeetingServer:
    """Lifecycle wrapper for the threaded meeting-mode brain HTTP server."""

    def __init__(
        self,
        config: MeetingConfig,
        *,
        token: str,
        brain: MeetingBrain | None = None,
        heartbeat_s: float = 15.0,
    ):
        self.host = validate_bind_host(config.host)
        self.token = validate_token(token)
        self.config = config
        self.brain = brain or MeetingBrain(config)
        self.heartbeat_s = float(heartbeat_s)
        self._httpd: _DualStackThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock_held = False

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.config.port

    @property
    def base_url(self) -> str:
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host_fmt}:{self.port}"

    def start(self, *, background: bool = False) -> None:
        if self._httpd is not None:
            return
        MeetingLock.activate()
        self._lock_held = True
        try:
            self.brain.start_workers()
            self._httpd = _DualStackThreadingHTTPServer(
                (self.host, self.config.port),
                _MeetingRequestHandler,
                brain=self.brain,
                token=self.token,
                heartbeat_s=self.heartbeat_s,
            )
            if background:
                self._thread = threading.Thread(
                    target=self._httpd.serve_forever,
                    kwargs={"poll_interval": 0.2},
                    name="meeting-http-server",
                    daemon=True,
                )
                self._thread.start()
            else:
                self._httpd.serve_forever(poll_interval=0.2)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            finally:
                self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.brain.stop_workers()
        if self._lock_held:
            self._lock_held = False
            MeetingLock.release()

    def __enter__(self) -> MeetingServer:
        self.start(background=True)
        return self

    def __exit__(self, *args) -> None:
        self.stop()
