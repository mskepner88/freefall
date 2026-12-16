"""AT5: action queue lifecycle (propose/approve/running/done, reject, failure, reload)."""

from __future__ import annotations

import threading

from freefall.meeting.queue import ActionItem, ActionQueue


def test_at5_queue_lifecycle_and_reload(tmp_path):
    started = threading.Event()
    proceed = threading.Event()
    seen_states: list[str] = []

    def fake_runner(item: ActionItem):
        seen_states.append(item.state)
        if item.title == "Should fail":
            raise RuntimeError("boom")
        started.set()
        proceed.wait(timeout=5.0)

    q = ActionQueue(tmp_path / "sess", runner=fake_runner)
    try:
        # 1) propose -> approve -> running -> done
        a1 = q.propose("coding", "Build widget", "Add unit tests")
        assert a1.state == "proposed"
        q.approve(a1.id)
        assert started.wait(timeout=5.0)
        assert q.get(a1.id).state == "running"
        proceed.set()
        assert q.wait_idle(timeout=5.0)
        assert q.get(a1.id).state == "done"

        # 2) reject
        a2 = q.propose("coding", "Skip feature", "Not needed")
        q.reject(a2.id)
        assert q.get(a2.id).state == "rejected"

        # 3) failure
        a3 = q.propose("coding", "Should fail", "Triggers exception")
        q.approve(a3.id)
        assert q.wait_idle(timeout=5.0)
        assert q.get(a3.id).state == "failed"
        assert "boom" in (q.get(a3.id).error or "")
    finally:
        q.shutdown()

    # 4) Reload from append-only actions.jsonl
    q2 = ActionQueue(tmp_path / "sess")
    try:
        reloaded = {a.id: a for a in q2.list_actions()}
        assert reloaded[a1.id].state == "done"
        assert reloaded[a2.id].state == "rejected"
        assert reloaded[a3.id].state == "failed"
        assert "boom" in (reloaded[a3.id].error or "")
    finally:
        q2.shutdown()
