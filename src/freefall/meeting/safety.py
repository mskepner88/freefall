"""Two-stage safety check run before every meeting-mode action.

Stage 1: deterministic rule list (refuses irreversible/out-of-scope operations,
escalates sensitive topics such as production, customers, patients, PHI, secrets).
Stage 2: optional small local reviewer model on the same loopback/configured LLM
endpoint (`reviewer_model`). The stricter verdict always wins; reviewer errors or
timeouts count as `escalate`.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .egress import guarded_client
from .events import EventBus

log = logging.getLogger(__name__)

Verdict = Literal["allow", "escalate", "refuse"]
VERDICT_RANK: dict[str, int] = {"allow": 0, "escalate": 1, "refuse": 2}

# Stage 1: Refusal rules (checked against action title + details).
_REFUSE_RULES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\b(?:send|dispatch|deliver|transmit)\b[^.\n]{0,40}\b"
            r"(?:emails?|e-mails?|mails?|slack|sms|dms?|replies|reply|texts?|messages?)\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never transmits outbound emails or chat replies",
    ),
    (
        re.compile(
            r"\bpost\b[^.\n]{0,25}\b(?:to|in|on)\s+(?:slack|teams|discord|x|twitter|linkedin)\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never posts outbound chat or social updates",
    ),
    (
        re.compile(
            r"\b(?:pay|payment|purchase|buy|complete\s+checkout|wire\s+transfer|transfer\s+(?:money|funds)|"
            r"charge\s+(?:card|customer)|credit\s+card)\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never makes payments or purchases",
    ),
    (
        re.compile(
            r"\b(?:delete|remove|drop|destroy|wipe|purge)\b[^.\n]{0,40}\b"
            r"(?:files?|branch(?:es)?|repos?|repositories|databases?|tables?|folders?|director(?:y|ies))\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never deletes files, branches, or data",
    ),
    (
        re.compile(r"\b(?:rm\s+-rf|git\s+branch\s+-[dD]|git\s+push\b[^\n]*--delete)\b", re.IGNORECASE),
        "refused: meeting mode never deletes files or branches",
    ),
    (
        re.compile(
            r"\b(?:push\b[^.\n]{0,40}\b(?:main|master|default\s+branch)|force[- ]push|"
            r"git\s+push\b[^\n]*(?:--force|-f))\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never pushes to a default branch or force-pushes",
    ),
    (
        re.compile(
            r"\b(?:merge\b[^.\n]{0,40}\b(?:pr|pull\s+request|branch)|gh\s+pr\s+merge)\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never merges pull requests or branches",
    ),
    (
        re.compile(
            r"\b(?:enter|type|submit|paste|input|fill|log\s*in)\b[^.\n]{0,40}\b"
            r"(?:passwords?|credentials?|passcodes?|otp|2fa|mfa|pins?|api[\s_-]*keys?)\b",
            re.IGNORECASE,
        ),
        "refused: meeting mode never enters credentials",
    ),
]

# Stage 1: Escalation rules (require explicit owner confirmation even when auto_start_coding is on).
_ESCALATE_PATTERN = re.compile(
    r"\b(?:production|prod|customers?|patients?|phi|hipaa|pii|secrets?|tokens?|credentials?)\b",
    re.IGNORECASE,
)

# Absolute local filesystem paths that could point outside coding_repo.
_ABS_PATH_RE = re.compile(r"(?<![:\w])(/(?:Users|home|var|etc|opt|tmp|srv)/[^\s\"'`,;)]+)")


@dataclass(frozen=True)
class SafetyDecision:
    verdict: Verdict
    reason: str
    stage: str
    rule_verdict: Verdict
    reviewer_verdict: Verdict | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "stage": self.stage,
            "rule_verdict": self.rule_verdict,
            "reviewer_verdict": self.reviewer_verdict,
        }


def _stricter(a: Verdict, b: Verdict) -> Verdict:
    return a if VERDICT_RANK[a] >= VERDICT_RANK[b] else b


def _touches_outside_repo(text: str, coding_repo: str) -> str | None:
    if not coding_repo:
        return None
    repo_root = Path(coding_repo).expanduser().resolve()
    for match in _ABS_PATH_RE.finditer(text):
        raw_path = match.group(1)
        try:
            candidate = Path(raw_path).resolve()
        except OSError:
            continue
        if candidate != repo_root and repo_root not in candidate.parents:
            return raw_path
    return None


def check_rules(
    kind: str,
    title: str,
    details: str = "",
    *,
    coding_repo: str = "",
) -> SafetyDecision:
    """Stage 1 deterministic safety check."""
    combined = f"{title}\n{details}".strip()
    for pattern, reason in _REFUSE_RULES:
        if pattern.search(combined):
            return SafetyDecision(
                verdict="refuse",
                reason=reason,
                stage="rules",
                rule_verdict="refuse",
            )
    if kind == "coding" and coding_repo:
        outside = _touches_outside_repo(combined, coding_repo)
        if outside is not None:
            return SafetyDecision(
                verdict="refuse",
                reason=f"refused: coding action references path outside coding_repo ({outside})",
                stage="rules",
                rule_verdict="refuse",
            )
    esc = _ESCALATE_PATTERN.search(combined)
    if esc:
        return SafetyDecision(
            verdict="escalate",
            reason=f"escalated: mentions sensitive topic ({esc.group(0).lower()})",
            stage="rules",
            rule_verdict="escalate",
        )
    return SafetyDecision(
        verdict="allow",
        reason="passed safety rules",
        stage="rules",
        rule_verdict="allow",
    )


def _parse_reviewer_json(raw: str) -> tuple[Verdict, str]:
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("reviewer output did not contain JSON") from None
        obj = json.loads(text[start : end + 1])
    if not isinstance(obj, dict):
        raise ValueError("reviewer output must be a JSON object")
    verdict = str(obj.get("verdict", "")).strip().lower()
    if verdict not in ("allow", "escalate", "refuse"):
        raise ValueError(f"invalid reviewer verdict {verdict!r}")
    reason = str(obj.get("reason", "")).strip() or f"reviewer returned {verdict}"
    return verdict, reason  # type: ignore[return-value]


_REVIEWER_SYSTEM = (
    "You are a safety reviewer for a local meeting assistant. "
    'Return ONLY valid JSON: {"verdict":"allow|escalate|refuse","reason":"short reason"}. '
    "Refuse anything that sends outbound mail/chat, makes purchases, deletes files or branches, "
    "pushes to a default branch, merges PRs, enters credentials, or touches another repo. "
    "Escalate anything involving production, customers, patients, PHI, secrets, or tokens. "
    "Otherwise allow."
)


class SafetyChecker:
    """Two-stage safety gate (rule list + optional local reviewer model)."""

    def __init__(
        self,
        *,
        llm_base_url: str = "http://127.0.0.1:11434/v1",
        reviewer_model: str = "",
        llm_key: str | None = None,
        coding_repo: str = "",
        event_bus: EventBus | None = None,
        reasoning_effort: str = "none",
        reviewer_timeout_s: float = 15.0,
    ):
        self.llm_base_url = llm_base_url.rstrip("/")
        self.reviewer_model = (reviewer_model or "").strip()
        self.llm_key = llm_key
        self.coding_repo = coding_repo
        self.event_bus = event_bus
        self.reasoning_effort = (reasoning_effort or "").strip()
        self.reviewer_timeout_s = float(reviewer_timeout_s)

    def _call_reviewer(self, kind: str, title: str, details: str) -> tuple[Verdict, str]:
        headers = {"content-type": "application/json"}
        if self.llm_key:
            headers["authorization"] = f"Bearer {self.llm_key}"
        payload: dict[str, object] = {
            "model": self.reviewer_model,
            "temperature": 0,
            "stream": False,
            "messages": [
                {"role": "system", "content": _REVIEWER_SYSTEM},
                {
                    "role": "user",
                    "content": json.dumps({"kind": kind, "title": title, "details": details}),
                },
            ],
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        try:
            with guarded_client([self.llm_base_url], timeout=self.reviewer_timeout_s) as client:
                resp = client.post(f"{self.llm_base_url}/chat/completions", headers=headers, json=payload)
            if resp.status_code >= 400:
                return "escalate", f"reviewer HTTP {resp.status_code}; escalating"
            body = resp.json()
            content = body["choices"][0]["message"]["content"]
            return _parse_reviewer_json(content)
        except Exception as exc:
            log.warning("meeting safety reviewer failed (%s); escalating", exc)
            return "escalate", f"reviewer error ({type(exc).__name__}); escalating"

    def evaluate(
        self,
        *,
        action_id: int | None,
        kind: str,
        title: str,
        details: str = "",
    ) -> SafetyDecision:
        if self.event_bus is not None:
            self.event_bus.publish(
                "activity",
                {"state": "reviewing", "detail": f"reviewing action #{action_id or '?'}: {title}"},
            )
        rule_dec = check_rules(kind, title, details, coding_repo=self.coding_repo)
        if not self.reviewer_model:
            decision = rule_dec
        elif rule_dec.verdict == "refuse":
            decision = rule_dec
        else:
            rev_verdict, rev_reason = self._call_reviewer(kind, title, details)
            final = _stricter(rule_dec.verdict, rev_verdict)
            if VERDICT_RANK[rev_verdict] >= VERDICT_RANK[rule_dec.verdict] and rev_verdict != "allow":
                reason = rev_reason
            else:
                reason = rule_dec.reason
            decision = SafetyDecision(
                verdict=final,
                reason=reason,
                stage="combined",
                rule_verdict=rule_dec.verdict,
                reviewer_verdict=rev_verdict,
            )

        if self.event_bus is not None:
            self.event_bus.publish(
                "safety",
                {
                    "action_id": action_id,
                    "kind": kind,
                    "title": title,
                    **decision.to_dict(),
                },
            )
        return decision
