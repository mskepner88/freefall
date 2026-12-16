"""Wispr-Flow-style real-time transcript cleanup using the configured LLM.

Removes stutters and filler repetitions ("Aga again", "I'm I'm"), fixes
phonetic mishearings of proper nouns using the active Outlook meeting title,
attendee names, and personal vocabulary glossary, and restores clean
punctuation while strictly preserving the speaker's exact meaning.

All requests go through `guarded_client([llm_base_url])`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from .egress import guarded_client

log = logging.getLogger(__name__)

DEFAULT_VOCABULARY_PATH = Path.home() / ".config" / "freefall" / "vocabulary.txt"

_POLISH_SYSTEM = """You clean up raw live speech-to-text transcripts for readability, like Wispr Flow.
Rules:
1. Fix obvious speech-recognition phonetic errors using the meeting title, attendees, and vocabulary glossary (for example: "Zeran" -> "Xuron", "seeing me square" -> "CMEsquared").
2. Remove stutters and false-start word repetitions ("Aga again" -> "Again", "I'm I'm" -> "I'm").
3. Add clean punctuation and capitalization.
4. NEVER summarize, rephrase into third person, invent facts, or drop substantive content. Keep the speaker's voice and wording intact.
5. Return ONLY the cleaned single-line utterance text with no quotes, labels, or explanations."""


def load_vocabulary(path: str | Path | None = None) -> list[str]:
    p = Path(path).expanduser() if path else DEFAULT_VOCABULARY_PATH
    if not p.is_file():
        return []
    terms: list[str] = []
    for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        for part in line.split(","):
            term = part.strip()
            if term and term not in terms:
                terms.append(term)
    return terms[:80]


class TranscriptPolisher:
    """Fast LLM utterance cleaner that improves ASR readability without changing meaning."""

    def __init__(
        self,
        *,
        llm_base_url: str,
        llm_model: str,
        llm_key: str = "",
        reasoning_effort: str = "none",
        timeout_s: float = 4.0,
    ):
        self.llm_base_url = llm_base_url.rstrip("/")
        self.llm_model = llm_model
        self.llm_key = llm_key
        self.reasoning_effort = (reasoning_effort or "").strip().lower()
        self.timeout_s = float(timeout_s)

    def polish(
        self,
        raw_text: str,
        *,
        calendar_context: str = "",
        vocabulary: list[str] | None = None,
        previous_line: str = "",
    ) -> str:
        clean_in = " ".join((raw_text or "").splitlines()).strip()
        if len(clean_in.split()) < 3:
            return clean_in

        parts: list[str] = []
        if calendar_context:
            parts.append(f"Meeting context:\n{calendar_context}")
        if vocabulary:
            parts.append("Key terms & names: " + ", ".join(vocabulary[:50]))
        if previous_line:
            parts.append(f"Previous line: {previous_line}")
        parts.append(f"Raw utterance: {clean_in}")

        payload: dict[str, Any] = {
            "model": self.llm_model,
            "messages": [
                {"role": "system", "content": _POLISH_SYSTEM},
                {"role": "user", "content": "\n\n".join(parts)},
            ],
            "temperature": 0.0,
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
                content = resp.json()["choices"][0]["message"].get("content") or ""
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            log.debug("transcript polish skipped: %s", exc)
            return clean_in

        cleaned = " ".join(content.splitlines()).strip().strip('"')
        if not cleaned:
            return clean_in
        # Sanity guard: never allow runaway hallucination or truncation.
        in_len = max(1, len(clean_in))
        if len(cleaned) > in_len * 1.9 + 25 or len(cleaned) < in_len * 0.35:
            return clean_in
        return cleaned
