"""AT13: live view SSE `/events` auth, replay, live push within 2 s, and Last-Event-ID resume."""

from __future__ import annotations

import json
import threading
import time

import httpx

from freefall.meeting.config import MeetingConfig
from freefall.meeting.server import MeetingServer

from .conftest import VALID_TOKEN


def _read_sse_events(resp: httpx.Response, count: int) -> list[dict]:
    events: list[dict] = []
    cur: dict[str, str] = {}
    for line in resp.iter_lines():
        if line == "":
            if cur:
                events.append(
                    {
                        "id": int(cur["id"]) if "id" in cur else None,
                        "event": cur.get("event", ""),
                        "data": json.loads(cur["data"]) if "data" in cur else {},
                    }
                )
                cur = {}
                if len(events) >= count:
                    break
            continue
        if line.startswith(":"):
            continue
        key, _, val = line.partition(":")
        cur[key.strip()] = val.strip()
    return events


def test_at13_sse_auth_replay_live_push_and_last_event_id(tmp_path):
    cfg = MeetingConfig(host="127.0.0.1", port=0, stt="fake:ok", notes_dir=str(tmp_path / "m"))
    with MeetingServer(cfg, token=VALID_TOKEN, heartbeat_s=5.0) as srv:
        # 1) Without token -> 401
        with httpx.Client(trust_env=False) as http:
            assert http.get(f"{srv.base_url}/events").status_code == 401

        # Seed initial events before connecting.
        ev1 = srv.brain.event_bus.publish("activity", {"state": "idle", "detail": "ready"})
        ev2 = srv.brain.event_bus.publish(
            "segment", {"t": 0.0, "source": "me", "text": "hi", "line": "[00:00:00] Me: hi"}
        )

        # 2) Connect with token -> receives replayed events, then live action event within 2 s.
        received: list[dict] = []
        t_change: list[float] = []
        t_recv: list[float] = []
        headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

        def trigger_action():
            time.sleep(0.2)
            t_change.append(time.monotonic())
            srv.brain.queue.propose("note", "Live SSE check", "Appears quickly")

        trig = threading.Thread(target=trigger_action, daemon=True)
        trig.start()

        with httpx.Client(trust_env=False, timeout=5.0) as http:
            with http.stream("GET", f"{srv.base_url}/events", headers=headers) as resp:
                assert resp.status_code == 200
                # Expect 2 replayed events + safety/activity/action events from propose()
                for line_ev in _read_sse_events(resp, count=5):
                    received.append(line_ev)
                    if line_ev["event"] == "action" and line_ev["data"].get("title") == "Live SSE check":
                        t_recv.append(time.monotonic())
                        break

        trig.join(timeout=3.0)
        ids = [e["id"] for e in received]
        assert ev1.id in ids and ev2.id in ids
        assert t_recv and t_change
        assert (t_recv[0] - t_change[0]) < 2.0

        # 3) Last-Event-ID replays ONLY events newer than ev2.id.
        with httpx.Client(trust_env=False, timeout=5.0) as http:
            resume_headers = {**headers, "Last-Event-ID": str(ev2.id)}
            with http.stream("GET", f"{srv.base_url}/events", headers=resume_headers) as resp:
                assert resp.status_code == 200
                resumed = _read_sse_events(resp, count=2)
        assert all(e["id"] > ev2.id for e in resumed)
