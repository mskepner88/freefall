"""Tests for Tier 1 and Tier 2 meeting-mode upgrades."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import httpx

from freefall.meeting.audio import AudioSource, Chunk, PushToTalkState, pcm16_rms
from freefall.meeting.client import MeetingClient, build_ssh_tunnel_argv
from freefall.meeting.config import MeetingConfig
from freefall.meeting.extract import ActionExtractor, is_probable_echo
from freefall.meeting.server import MeetingBrain, MeetingServer
from freefall.meeting.transcribe import Segment

from .conftest import VALID_TOKEN, FakeOpenAIServer, chat_completion_reply


class _StaticChunks(AudioSource):
    def __init__(self, chunks: list[Chunk]):
        self._chunks = chunks

    def iter_chunks(self):
        yield from self._chunks


def test_tier1_prompt_dedupe_and_reasoning_effort():
    reply1 = json.dumps(
        {"actions": [{"kind": "email", "title": "Email Alice", "details": "Share dates", "to": ["a@example.com"]}]}
    )
    reply2 = json.dumps({"actions": []})
    idx = {"i": 0}

    def responder(_payload):
        res = reply1 if idx["i"] == 0 else reply2
        idx["i"] += 1
        return chat_completion_reply(res)

    with FakeOpenAIServer(responder) as llm:
        ext = ActionExtractor(llm_base_url=llm.base_url, llm_model="gemma4:26b-mlx", reasoning_effort="none")
        segs = [Segment(t=0.0, source="me", text="Draft an email to Alice.")]
        first = ext.extract(segs)
        assert len(first) == 1
        assert llm.requests[0]["reasoning_effort"] == "none"

        ext.extract(segs)
        prompt2 = llm.requests[1]["messages"][-1]["content"]
        assert "Already queued actions" in prompt2
        assert "- Email Alice" in prompt2


def test_tier1_silence_gating_skips_quiet_non_ptt_chunks(tmp_path):
    silent = b"\x00\x00" * 1600
    loud = b"\xe8\x03\x18\xfc" * 800  # +1000 / -1000 alternating
    assert pcm16_rms(silent) == 0.0
    assert pcm16_rms(loud) >= 999.0

    cfg = MeetingConfig(host="127.0.0.1", port=0, stt="fake:ok", notes_dir=str(tmp_path / "m"))
    with MeetingServer(cfg, token=VALID_TOKEN) as srv:
        chunks = [
            Chunk(source="me", t_start=0.0, pcm16_mono_16k=silent, ptt=False),
            Chunk(source="me", t_start=1.0, pcm16_mono_16k=silent, ptt=True),
            Chunk(source="me", t_start=2.0, pcm16_mono_16k=loud, ptt=False),
        ]
        client = MeetingClient(
            MeetingConfig(server=srv.base_url, silence_rms=50.0),
            token=VALID_TOKEN,
            audio_source=_StaticChunks(chunks),
            open_panel=False,
        )
        assert client.run(once=True) == 0
        assert client.chunks_silent_skipped == 1
        assert client.chunks_sent == 2


def test_tier1_ssh_tunnel_argv_format():
    argv = build_ssh_tunnel_argv("mskepner@100.91.1.5", 18790, 8790)
    assert isinstance(argv, list)
    assert argv[0] == "ssh"
    assert "-N" in argv
    assert "127.0.0.1:18790:127.0.0.1:8790" in argv
    assert argv[-1] == "mskepner@100.91.1.5"


def test_tier1_summary_endpoint_and_shutdown_file(tmp_path):
    summary_md = "## Decisions\n- Ship Friday\n\n## Action Items\n- #1 Draft recap\n\n## Open Questions\n- None\n"
    with FakeOpenAIServer(lambda _p: chat_completion_reply(summary_md)) as llm:
        cfg = MeetingConfig(
            host="127.0.0.1",
            port=0,
            stt="fake:ok",
            llm_base_url=llm.base_url,
            llm_model="gemma4:26b-mlx",
            notes_dir=str(tmp_path / "m"),
        )
        with MeetingServer(cfg, token=VALID_TOKEN) as srv:
            srv.brain.process_segment(Segment(t=1.0, source="me", text="Let us ship Friday."))
            h = {"Authorization": f"Bearer {VALID_TOKEN}"}
            with httpx.Client(trust_env=False) as http:
                r_post = http.post(f"{srv.base_url}/summary", headers=h)
                assert r_post.status_code == 200
                assert "Ship Friday" in r_post.json()["summary"]

                r_get = http.get(f"{srv.base_url}/summary", headers=h)
                assert r_get.status_code == 200
                assert "Ship Friday" in r_get.json()["summary"]

            summary_path = srv.brain.notes.session_dir / "summary.md"
            assert summary_path.is_file()
            assert stat.S_IMODE(os.stat(summary_path).st_mode) == 0o600
            assert llm.requests[-1]["reasoning_effort"] == "none"


def test_tier2_panel_edit_rechecks_safety_and_serves_logs(tmp_path):
    cfg = MeetingConfig(
        host="127.0.0.1",
        port=0,
        stt="fake:ok",
        notes_dir=str(tmp_path / "m"),
        jira_command=[sys.executable, "-c", "print('jira-cli-output-ok')"],
    )
    with MeetingServer(cfg, token=VALID_TOKEN) as srv:
        email = srv.brain.queue.propose("email", "Initial subject", "Initial body", to=["a@example.com"])
        jira = srv.brain.queue.propose("jira", "Track latency", "Log p95")

        with httpx.Client(trust_env=False, follow_redirects=False) as http:
            # Bootstrap panel cookie
            r_boot = http.get(f"{srv.base_url}/panel?token={VALID_TOKEN}")
            assert r_boot.status_code == 302
            panel_html = http.get(f"{srv.base_url}/panel").text
            assert "Preview Draft" in panel_html and "Edit" in panel_html and "Recap" in panel_html

            # Cookie POST /edit without X-Freefall-Panel -> 403
            r_csrf = http.post(f"{srv.base_url}/actions/{email.id}/edit", json={"title": "Updated"})
            assert r_csrf.status_code == 403

            # Cookie POST /edit with X-Freefall-Panel: 1 updates title, recipients, and rewrites .eml
            r_edit = http.post(
                f"{srv.base_url}/actions/{email.id}/edit",
                headers={"X-Freefall-Panel": "1"},
                json={"title": "Updated timeline", "details": "New body text", "to": ["bob@example.com"]},
            )
            assert r_edit.status_code == 200
            updated = r_edit.json()["action"]
            assert updated["title"] == "Updated timeline"
            assert updated["to"] == ["bob@example.com"]
            eml_text = Path(updated["draft_path"]).read_text(encoding="utf-8")
            assert "X-Unsent: 1" in eml_text
            assert "To: bob@example.com" in eml_text
            assert "Subject: Updated timeline" in eml_text

            # Editing into a dangerous command cannot bypass safety -> transitions to rejected!
            r_bad = http.post(
                f"{srv.base_url}/actions/{email.id}/edit",
                headers={"X-Freefall-Panel": "1"},
                json={"title": "Send the email now", "details": "Transmit immediately"},
            )
            assert r_bad.status_code == 200
            assert r_bad.json()["action"]["state"] == "rejected"
            assert r_bad.json()["action"]["safety_verdict"] == "refuse"

            # Approve Jira -> wait idle -> GET /actions/<id>/log serves output and action.output captures first line
            r_app = http.post(f"{srv.base_url}/actions/{jira.id}/approve", headers={"X-Freefall-Panel": "1"})
            assert r_app.status_code == 200
            assert srv.brain.queue.wait_idle(timeout=5.0)
            assert srv.brain.queue.get(jira.id).output == "jira-cli-output-ok"
            r_log = http.get(f"{srv.base_url}/actions/{jira.id}/log")
            assert r_log.status_code == 200
            assert "jira-cli-output-ok" in r_log.text


def test_realtime_partial_audio_emits_sse_without_polluting_notes(tmp_path):
    cfg = MeetingConfig(host="127.0.0.1", port=0, stt="fake:live partial words", notes_dir=str(tmp_path / "m"))
    with MeetingServer(cfg, token=VALID_TOKEN) as srv:
        h = {"Authorization": f"Bearer {VALID_TOKEN}"}
        pcm = b"\xe8\x03\x18\xfc" * 8000  # 1.0 s of 16 kHz mono PCM16
        with httpx.Client(trust_env=False) as http:
            r = http.post(f"{srv.base_url}/audio?source=me&t=1.0&partial=1", headers=h, content=pcm)
            assert r.status_code == 202
            srv.brain.flush(timeout=5.0)
            # Partial appeared as a `partial` SSE event, NOT in notes.md!
            partial_evs = [ev for ev in srv.brain.event_bus.history() if ev.type == "partial"]
            assert len(partial_evs) == 1
            assert "live partial" in partial_evs[0].data["text"]
            assert srv.brain.notes.segment_count() == 0


def test_tier2_ptt_state_and_echo_guard(tmp_path):
    ptt = PushToTalkState()
    assert ptt.active is False
    assert ptt.toggle() is True
    assert ptt.active is True
    assert ptt.set(False) is False

    # Echo guard: Room says "Freefall, go ahead", Me mic hears bleed 1s later -> suppressed!
    room_seg = Segment(t=10.0, source="room", text="Freefall, go ahead.")
    bleed_seg = Segment(t=11.0, source="me", text="Free fall, go ahead.", ptt=False)
    ptt_seg = Segment(t=11.0, source="me", text="Free fall, go ahead.", ptt=True)
    distinct_seg = Segment(t=11.0, source="me", text="Freefall, file a Jira card for cache metrics.", ptt=False)

    assert is_probable_echo(bleed_seg, [room_seg]) is True
    assert is_probable_echo(ptt_seg, [room_seg]) is False
    assert is_probable_echo(distinct_seg, [room_seg]) is False

    cfg = MeetingConfig(stt="fake:ok", notes_dir=str(tmp_path / "m"))
    brain = MeetingBrain(cfg)
    try:
        item = brain.queue.propose("email", "Share notes", "Draft notes", to=["a@example.com"])
        assert item.state == "draft_ready"

        brain.process_segment(room_seg)
        brain.process_segment(bleed_seg)
        # Bleed must NOT approve the waiting action!
        assert brain.queue.get(item.id).state == "draft_ready"
        echo_events = [ev for ev in brain.event_bus.history() if ev.type == "safety" and ev.data.get("stage") == "echo"]
        assert len(echo_events) == 1

        # Explicit PTT overrides echo guard and approves it.
        brain.process_segment(ptt_seg)
        assert brain.queue.get(item.id).state == "approved"
    finally:
        brain.stop_workers()
