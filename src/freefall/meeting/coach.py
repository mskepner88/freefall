"""Real-time local fact checking and Cue-style earpiece coaching.

Combines:
- **FactChecker**: watches finalized meeting utterances for concrete verifiable
  claims (dates, numbers, names, technical facts, or contradictions with earlier
  statements / calendar schedule) and surfaces high-signal cards (`correction`,
  `contradiction`, `caveat`, `verified`) over SSE.
- **EarCoach**: Cue/Zodonna-inspired producer-in-one-ear that whispers a single
  short line (<18 words) to your earbuds (Powerbeats / open-ear headset) at
  natural pauses or on demand.

All inference runs strictly through `guarded_client([llm_base_url])` (AT3 safe).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

from .egress import guarded_client
from .transcribe import Segment

log = logging.getLogger(__name__)

COACH_MODES = ("off", "fact", "ask", "serious", "funny", "story")
FACT_VERDICTS = ("correction", "contradiction", "caveat", "verified")

_FACTCHECK_SYSTEM = """You are a fast, disciplined real-time fact checker listening to a live meeting.
Evaluate ONLY the latest utterance(s) in context of the recent conversation and optional calendar info.

Rules:
1. Only respond when a CONCRETE, CHECKABLE factual claim was just made (numbers, dates, history, geography, software/engineering specs, product facts, schedule conflicts, or a clear contradiction with an earlier statement in the meeting).
2. Ignore opinions, plans, brainstorming, small talk, or vague statements. When nothing checkable was said, return {"verdict": "none"}.
3. Never speculate on medical dosing, legal advice, or financial advice unless elementary and unambiguous.
4. Be concise and accurate.
5. For "correction" or "contradiction", include a natural under-18-word "whisper" line the user could casually say out loud (no quotes, no stage directions).

Respond ONLY with valid JSON:
{
  "verdict": "correction" | "contradiction" | "caveat" | "verified" | "none",
  "claim": "brief quote of the specific claim (under 18 words)",
  "check": "concise factual correction, verification, or nuance (1-2 sentences)",
  "whisper": "optional under-18-word natural spoken line for an earpiece",
  "confidence": "high" | "medium"
}
"""

_COACH_MODE_RULES = {
    "fact": (
        "A concrete claim was just made or someone asked to verify something. "
        "If it is clearly wrong, give the correction as one natural line the wearer can say out loud. "
        "Reply SILENT if nothing checkable was wrong or if unsure."
    ),
    "ask": "Give the wearer one sharp, specific follow-up question that moves this exact conversation forward.",
    "serious": "Give one sincere, executive-level observation or clarifying point tied to what was just said.",
    "funny": "Give one dry, witty remark grounded in what was just said. Never zany or generic.",
    "story": "Give one short story opening tied to the topic that the wearer can start in one breath.",
}

_COACH_SYSTEM = """You are a quiet producer whispering in one ear during a live conversation.
Other people cannot hear you. Give the wearer ONE short line they could say next.

Rules:
- Write the exact line the wearer would say. No quotes. No labels. No "you could say". No stage directions.
- Strictly under 18 words.
- Ground it in specific details from the conversation or meeting context. Never generic icebreakers.
- If you have nothing genuinely valuable to add, reply with exactly: SILENT
"""


@dataclass(frozen=True)
class FactCheckItem:
    id: int
    t: float
    speaker: str
    verdict: str
    claim: str
    check: str
    whisper: str = ""
    confidence: str = "high"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CoachCue:
    id: int
    t: float
    mode: str
    kind: str  # "fact" | "coach" | "calendar"
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def clean_whisper_line(raw: str) -> str:
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    first = lines[0].strip('"').strip("'").strip()
    token = first.strip(".").upper()
    if token in {"SILENT", "SILENCE", "(SILENT)", "[SILENT]", "NONE"}:
        return ""
    words = first.split()
    if len(words) > 22:
        first = " ".join(words[:22]).rstrip(",;:")
    return first


def _norm_claim_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()[:96]


def _format_transcript(segments: list[Segment]) -> str:
    lines: list[str] = []
    for seg in segments[-16:]:
        label = "Me" if seg.source == "me" else (seg.speaker or "Room")
        lines.append(f"{label}: {seg.text}")
    return "\n".join(lines)


class FactChecker:
    """Evaluates recent meeting segments for verifiable claims and contradictions."""

    def __init__(
        self,
        *,
        llm_base_url: str,
        llm_model: str,
        llm_key: str = "",
        reasoning_effort: str = "none",
        timeout_s: float = 12.0,
        session_dir: Path | None = None,
    ):
        self.llm_base_url = llm_base_url.rstrip("/")
        self.llm_model = llm_model
        self.llm_key = llm_key
        self.reasoning_effort = (reasoning_effort or "").strip().lower()
        self.timeout_s = float(timeout_s)
        self._lock = threading.RLock()
        self._items: list[FactCheckItem] = []
        self._seen_claims: set[str] = set()
        self._next_id = 1
        self._session_dir = session_dir

    def reset_session(self, session_dir: Path | None = None) -> None:
        with self._lock:
            self._items.clear()
            self._seen_claims.clear()
            self._next_id = 1
            self._session_dir = session_dir

    def list_items(self) -> list[FactCheckItem]:
        with self._lock:
            return list(reversed(self._items))

    def _persist_locked(self, item: FactCheckItem) -> None:
        if self._session_dir is None:
            return
        path = self._session_dir / "factchecks.jsonl"
        line = json.dumps(item.to_dict(), ensure_ascii=False) + "\n"
        try:
            fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
            os.chmod(path, 0o600)
        except OSError as exc:
            log.debug("could not persist factcheck: %s", exc)

    def check(
        self,
        recent_segments: list[Segment],
        latest: Segment,
        *,
        calendar_context: str = "",
    ) -> FactCheckItem | None:
        # Skip ultra-short filler utterances (< 5 words)
        if len(latest.text.split()) < 5:
            return None

        speaker = "Me" if latest.source == "me" else (latest.speaker or "Room")
        parts: list[str] = []
        if calendar_context:
            parts.append(f"Meeting context:\n{calendar_context}")
        parts.append(f"Recent transcript:\n{_format_transcript(recent_segments)}")
        parts.append(f"Latest utterance to check ({speaker}): {latest.text}")
        user_prompt = "\n\n".join(parts)

        payload: dict[str, Any] = {
            "model": self.llm_model,
            "messages": [
                {"role": "system", "content": _FACTCHECK_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort

        headers = {"Content-Type": "application/json"}
        if self.llm_key:
            headers["Authorization"] = f"Bearer {self.llm_key}"

        try:
            with guarded_client([self.llm_base_url], timeout=self.timeout_s) as client:
                resp = client.post(f"{self.llm_base_url}/chat/completions", json=payload, headers=headers)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
            parsed = json.loads(_strip_json_fences(content))
        except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValueError) as exc:
            log.debug("factcheck call skipped/failed: %s", exc)
            return None

        if not isinstance(parsed, dict):
            return None
        verdict = str(parsed.get("verdict") or "none").strip().lower()
        if verdict not in FACT_VERDICTS:
            return None
        claim = str(parsed.get("claim") or "").strip()
        check_text = str(parsed.get("check") or "").strip()
        if not claim or not check_text:
            return None
        confidence = str(parsed.get("confidence") or "medium").strip().lower()
        if confidence not in ("high", "medium"):
            return None
        # Only surface high-confidence "verified" cards to avoid clutter
        if verdict == "verified" and confidence != "high":
            return None

        whisper = clean_whisper_line(str(parsed.get("whisper") or ""))
        key = _norm_claim_key(claim)
        with self._lock:
            if key in self._seen_claims:
                return None
            self._seen_claims.add(key)
            item = FactCheckItem(
                id=self._next_id,
                t=latest.t,
                speaker=speaker,
                verdict=verdict,
                claim=claim[:220],
                check=check_text[:500],
                whisper=whisper,
                confidence=confidence,
            )
            self._next_id += 1
            self._items.append(item)
            self._persist_locked(item)
            return item


class EarCoach:
    """Cue/Zodonna-style earpiece coach generating short whispered lines."""

    def __init__(
        self,
        *,
        llm_base_url: str,
        llm_model: str,
        llm_key: str = "",
        mode: str = "off",
        reasoning_effort: str = "none",
        cooldown_s: float = 20.0,
        timeout_s: float = 10.0,
    ):
        self.llm_base_url = llm_base_url.rstrip("/")
        self.llm_model = llm_model
        self.llm_key = llm_key
        self.reasoning_effort = (reasoning_effort or "").strip().lower()
        self.cooldown_s = float(cooldown_s)
        self.timeout_s = float(timeout_s)
        self._lock = threading.RLock()
        self._mode = mode if mode in COACH_MODES else "off"
        self._last_cue_mono = 0.0
        self._cues: list[CoachCue] = []
        self._next_id = 1

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def set_mode(self, mode: str) -> str:
        clean = (mode or "off").strip().lower()
        if clean not in COACH_MODES:
            raise ValueError(f"unsupported coach mode {mode!r}; expected one of {COACH_MODES}")
        with self._lock:
            self._mode = clean
            return self._mode

    def reset_session(self) -> None:
        with self._lock:
            self._cues.clear()
            self._next_id = 1
            self._last_cue_mono = 0.0

    def list_cues(self, limit: int = 20) -> list[CoachCue]:
        with self._lock:
            return list(reversed(self._cues[-limit:]))

    def record_cue(self, text: str, *, mode: str, kind: str = "coach") -> CoachCue | None:
        cleaned = clean_whisper_line(text)
        if not cleaned:
            return None
        with self._lock:
            cue = CoachCue(
                id=self._next_id,
                t=time.time(),
                mode=mode,
                kind=kind,
                text=cleaned,
            )
            self._next_id += 1
            self._last_cue_mono = time.monotonic()
            self._cues.append(cue)
            return cue

    def suggest(
        self,
        recent_segments: list[Segment],
        *,
        calendar_context: str = "",
        mode_override: str | None = None,
        force: bool = False,
    ) -> CoachCue | None:
        with self._lock:
            active_mode = (mode_override or self._mode).strip().lower()
            if active_mode == "off" or active_mode not in _COACH_MODE_RULES:
                return None
            if not force and (time.monotonic() - self._last_cue_mono) < self.cooldown_s:
                return None
        if not recent_segments:
            return None

        sys_prompt = f"{_COACH_SYSTEM}\nMode: {active_mode}.\n{_COACH_MODE_RULES[active_mode]}"
        parts: list[str] = []
        if calendar_context:
            parts.append(f"Meeting context:\n{calendar_context}")
        parts.append(f"Recent conversation:\n{_format_transcript(recent_segments)}")
        parts.append("Give one whispered line (under 18 words) or SILENT:")
        user_prompt = "\n\n".join(parts)

        payload: dict[str, Any] = {
            "model": self.llm_model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.4 if active_mode in ("funny", "story") else 0.15,
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort

        headers = {"Content-Type": "application/json"}
        if self.llm_key:
            headers["Authorization"] = f"Bearer {self.llm_key}"

        try:
            with guarded_client([self.llm_base_url], timeout=self.timeout_s) as client:
                resp = client.post(f"{self.llm_base_url}/chat/completions", json=payload, headers=headers)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            log.debug("coach call failed: %s", exc)
            return None

        return self.record_cue(content, mode=active_mode, kind="fact" if active_mode == "fact" else "coach")
