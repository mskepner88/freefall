"""Tests for real-time fact checking, Cue-style earbuds coach, and Outlook calendar context."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from freefall.meeting.calendar_ctx import CalendarAttendee, CalendarEvent, CalendarProvider
from freefall.meeting.coach import EarCoach, FactChecker
from freefall.meeting.config import MeetingConfig
from freefall.meeting.extract import ActionExtractor
from freefall.meeting.safety import SafetyChecker
from freefall.meeting.server import MeetingBrain, MeetingServer
from freefall.meeting.transcribe import Segment, Transcriber

from .conftest import VALID_TOKEN, FakeOpenAIServer, chat_completion_reply


def test_factcheck_coach_and_calendar_end_to_end(tmp_path: Path):
    def respond(payload):
        sys_msg = payload["messages"][0]["content"].lower()
        if "fact checker" in sys_msg:
            return chat_completion_reply(
                json.dumps(
                    {
                        "verdict": "correction",
                        "claim": "Lincoln was the first president",
                        "check": "George Washington was the first US president; Abraham Lincoln was the 16th.",
                        "whisper": "Washington was first. Lincoln was the sixteenth.",
                        "confidence": "high",
                    }
                )
            )
        if "producer whispering" in sys_msg:
            return chat_completion_reply("Ask how that affects the Q3 launch date.")
        return chat_completion_reply(json.dumps({"actions": []}))

    fake_events = [
        CalendarEvent(
            id="ev-linda-1",
            title="Linda Meeting",
            start="2026-12-16T16:00:00Z",
            end="2026-12-16T16:30:00Z",
            attendees=[
                CalendarAttendee(name="Linda Baker", email="linda@example.com"),
                CalendarAttendee(name="Chuck Smith", email="chuck@example.com"),
            ],
            attendee_count=2,
            conference_url="https://example.com/zoom/123",
            is_now=True,
            minutes_until=0,
        )
    ]

    with FakeOpenAIServer(respond) as llm:
        cfg = MeetingConfig(
            host="127.0.0.1",
            port=0,
            notes_dir=str(tmp_path / "meetings"),
            llm_base_url=llm.base_url,
            llm_model="fake-local",
            reviewer_model="fake-local",
            extract_every_seconds=3600,
            factcheck=True,
            coach_mode="fact",
        )
        cal = CalendarProvider(fetcher=lambda: fake_events)
        brain = MeetingBrain(
            cfg,
            transcriber=Transcriber("fake:ok"),
            extractor=ActionExtractor(llm_base_url=llm.base_url, llm_model="fake-local", llm_key=""),
            safety_checker=SafetyChecker(llm_base_url=llm.base_url, reviewer_model="fake-local", llm_key=""),
            calendar_provider=cal,
            fact_checker=FactChecker(llm_base_url=llm.base_url, llm_model="fake-local", llm_key=""),
            coach=EarCoach(llm_base_url=llm.base_url, llm_model="fake-local", llm_key="", mode="fact", cooldown_s=0.0),
        )

        with MeetingServer(cfg, token=VALID_TOKEN, brain=brain) as srv:
            headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

            # 1) Start new session -> auto-binds "Linda Meeting" from calendar
            new_resp = httpx.post(f"{srv.base_url}/session/new", headers=headers)
            assert new_resp.status_code == 200
            assert new_resp.json()["title"] == "Linda Meeting"

            # Calendar upcoming + suggested speaker names work
            cal_resp = httpx.get(f"{srv.base_url}/calendar/upcoming", headers=headers).json()
            assert cal_resp["enabled"] is True
            assert cal_resp["active"]["title"] == "Linda Meeting"
            sp_resp = httpx.get(f"{srv.base_url}/speakers", headers=headers).json()
            assert "Linda Baker" in sp_resp["suggested_names"]

            # 2) Ingest a wrong factual claim -> triggers FactCheck card + Cue whisper
            brain.process_segment(
                Segment(
                    t=5.0, source="room", text="Remember Lincoln was the first president of the US", speaker="Chuck"
                )
            )
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200

            fc_data = httpx.get(f"{srv.base_url}/factchecks", headers=headers).json()
            assert fc_data["enabled"] is True
            assert len(fc_data["factchecks"]) == 1
            fc = fc_data["factchecks"][0]
            assert fc["verdict"] == "correction"
            assert "Washington" in fc["check"]

            coach_data = httpx.get(f"{srv.base_url}/coach", headers=headers).json()
            assert coach_data["mode"] == "fact"
            assert len(coach_data["cues"]) == 1
            assert "Washington was first" in coach_data["cues"][0]["text"]

            # 3) Switch coach mode to "ask" and trigger an on-demand whisper nudge
            mode_resp = httpx.post(f"{srv.base_url}/coach/mode", headers=headers, json={"mode": "ask"})
            assert mode_resp.status_code == 200
            assert mode_resp.json()["mode"] == "ask"

            nudge_resp = httpx.post(f"{srv.base_url}/coach/nudge", headers=headers, json={})
            assert nudge_resp.status_code == 200
            assert "Q3 launch date" in nudge_resp.json()["cue"]["text"]

            # 4) Session list reflects the Outlook meeting title
            sessions = httpx.get(f"{srv.base_url}/sessions", headers=headers).json()["sessions"]
            assert any(s["title"] == "Linda Meeting" for s in sessions)
