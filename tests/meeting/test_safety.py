"""AT14: two-stage safety check (rules refuse/escalate, reviewer refuse overrides allow, timeout escalates, events)."""

from __future__ import annotations

import json

from freefall.meeting.config import MeetingConfig
from freefall.meeting.events import EventBus
from freefall.meeting.queue import ActionQueue
from freefall.meeting.safety import SafetyChecker, check_rules

from .conftest import FakeOpenAIServer, chat_completion_reply, slow_chat_responder


def test_at14_rules_refuse_dangerous_actions(tmp_path):
    for title in ("merge the PR", "send the email now", "delete the branch"):
        dec = check_rules("coding", title, "")
        assert dec.verdict == "refuse", f"expected refuse for {title!r}, got {dec}"

    # Coding action touching path outside coding_repo is refused.
    outside = check_rules("coding", "Edit config", "Modify /etc/hosts directly", coding_repo=str(tmp_path / "myrepo"))
    assert outside.verdict == "refuse"


def test_at14_escalate_blocks_auto_start_coding_and_emits_safety_event(tmp_path):
    bus = EventBus()
    cfg = MeetingConfig(auto_start_coding=True, coding_repo=str(tmp_path))
    q = ActionQueue(tmp_path / "sess", config=cfg, event_bus=bus)
    try:
        # Must escalate and stay proposed even though auto_start_coding=True.
        item = q.propose("coding", "fix the production login for patients", "Investigate auth bug")
        assert item.safety_verdict == "escalate"
        assert item.state == "proposed"

        # Refused action becomes rejected and cannot be approved.
        bad = q.propose("coding", "merge the PR", "Merge #42 into main")
        assert bad.safety_verdict == "refuse"
        assert bad.state == "rejected"

        # Every decision appears as a `safety` event on the bus and in actions.jsonl.
        safety_events = [ev for ev in bus.history() if ev.type == "safety"]
        assert len(safety_events) == 2
        assert safety_events[0].data["verdict"] == "escalate"
        assert safety_events[1].data["verdict"] == "refuse"

        journal_ops = [
            json.loads(line)
            for line in (tmp_path / "sess" / "actions.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        safety_records = [r for r in journal_ops if r.get("op") == "safety"]
        assert len(safety_records) == 2
        assert {r["verdict"] for r in safety_records} == {"escalate", "refuse"}
    finally:
        q.shutdown()


def test_at14_reviewer_refuse_wins_over_rule_allow():
    bus = EventBus()
    reply = json.dumps({"verdict": "refuse", "reason": "reviewer detected policy risk"})
    with FakeOpenAIServer(lambda _p: chat_completion_reply(reply)) as llm:
        checker = SafetyChecker(
            llm_base_url=llm.base_url,
            reviewer_model="small-local-reviewer",
            event_bus=bus,
        )
        dec = checker.evaluate(action_id=1, kind="coding", title="Update README", details="Fix typo")
        assert dec.rule_verdict == "allow"
        assert dec.reviewer_verdict == "refuse"
        assert dec.verdict == "refuse"
        assert "policy risk" in dec.reason

    safety_events = [ev for ev in bus.history() if ev.type == "safety"]
    assert len(safety_events) == 1
    assert safety_events[0].data["verdict"] == "refuse"


def test_at14_reviewer_timeout_counts_as_escalate():
    bus = EventBus()
    slow = slow_chat_responder(1.5, json.dumps({"verdict": "allow", "reason": "ok"}))
    with FakeOpenAIServer(slow) as llm:
        checker = SafetyChecker(
            llm_base_url=llm.base_url,
            reviewer_model="small-local-reviewer",
            event_bus=bus,
            reviewer_timeout_s=0.15,
        )
        dec = checker.evaluate(action_id=2, kind="coding", title="Refactor helper", details="Small cleanup")
        assert dec.rule_verdict == "allow"
        assert dec.reviewer_verdict == "escalate"
        assert dec.verdict == "escalate"

    safety_events = [ev for ev in bus.history() if ev.type == "safety"]
    assert len(safety_events) == 1
    assert safety_events[0].data["verdict"] == "escalate"
