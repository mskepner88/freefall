"""End-of-meeting markdown recap generator (`summary.md`, mode 0600)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable

import httpx

from .egress import guarded_client
from .queue import ActionItem

log = logging.getLogger(__name__)

_SUMMARY_SYSTEM = (
    "You write a concise, scannable meeting recap in Markdown using only the provided transcript and actions. "
    "Use three headings: '## Decisions', '## Action Items', and '## Open Questions'. "
    "Keep bullets brief and factual. Do not invent facts or attendees."
)


def _fallback_summary(notes_lines: list[str], actions: list[ActionItem]) -> str:
    lines = ["# Meeting Recap", "", "## Decisions", "", "- (Auto-recap unavailable; see notes.md)", ""]
    lines.extend(["## Action Items", ""])
    if actions:
        for a in actions:
            owner = f" ({a.owner})" if a.owner else ""
            lines.append(f"- #{a.id} [{a.kind} / {a.state}] {a.title}{owner}")
    else:
        lines.append("- None recorded")
    lines.extend(["", "## Open Questions", "", "- None recorded", ""])
    return "\n".join(lines)


def generate_meeting_summary(
    notes_lines: list[str],
    actions: Iterable[ActionItem],
    *,
    llm_base_url: str,
    llm_model: str,
    llm_key: str | None = None,
    reasoning_effort: str = "none",
    timeout_s: float | httpx.Timeout = 30.0,
) -> str:
    """Generate a concise markdown recap via the local LLM (with offline fallback)."""
    action_list = list(actions)
    if not notes_lines and not action_list:
        return _fallback_summary(notes_lines, action_list)

    prompt_parts = ["Transcript notes:", "\n".join(notes_lines[-200:])]
    if action_list:
        prompt_parts.append("\nActions:")
        for a in action_list:
            prompt_parts.append(f"- #{a.id} ({a.kind}, {a.state}): {a.title} -- {a.details}")
    user_content = "\n".join(prompt_parts)

    headers = {"content-type": "application/json"}
    if llm_key:
        headers["authorization"] = f"Bearer {llm_key}"
    payload: dict[str, object] = {
        "model": llm_model,
        "temperature": 0,
        "stream": False,
        "messages": [
            {"role": "system", "content": _SUMMARY_SYSTEM},
            {"role": "user", "content": user_content},
        ],
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort

    try:
        base = llm_base_url.rstrip("/")
        with guarded_client([base], timeout=timeout_s) as client:
            resp = client.post(f"{base}/chat/completions", headers=headers, json=payload)
        if resp.status_code >= 400:
            log.warning("meeting summary HTTP %s; using fallback recap", resp.status_code)
            return _fallback_summary(notes_lines, action_list)
        content = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        if not content:
            return _fallback_summary(notes_lines, action_list)
        if not content.startswith("#"):
            content = "# Meeting Recap\n\n" + content
        return content.rstrip() + "\n"
    except Exception as exc:
        log.warning("meeting summary generation failed (%s); using fallback recap", exc)
        return _fallback_summary(notes_lines, action_list)


def write_summary_file(session_dir: Path, content: str) -> Path:
    path = Path(session_dir) / "summary.md"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
        fh.flush()
    os.chmod(path, 0o600)
    return path
