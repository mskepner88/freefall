"""Tests for local speaker identification (voiceprints) and per-meeting session history."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx
import pytest

from freefall.meeting.audio import Chunk
from freefall.meeting.config import MeetingConfig
from freefall.meeting.extract import ActionExtractor
from freefall.meeting.safety import SafetyChecker
from freefall.meeting.server import COOKIE_NAME, PANEL_HEADER, MeetingBrain, MeetingServer
from freefall.meeting.speakers import SpeakerRegistry
from freefall.meeting.transcribe import Segment, Transcriber

from .conftest import VALID_TOKEN, FakeOpenAIServer, chat_completion_reply


class _DeterministicEmbedder:
    """Maps audio bytes starting with b'A' or b'B' to orthogonal unit vectors."""

    def embed(self, pcm16_16k: bytes) -> list[float] | None:
        if len(pcm16_16k) < 4:
            return None
        tag = pcm16_16k[0]
        if tag == ord("A"):
            return [0.99, 0.14, 0.0, 0.0]
        if tag == ord("B"):
            return [0.0, 0.0, 0.99, 0.14]
        if tag == ord("a"):  # slight variation of speaker A
            return [0.96, 0.28, 0.0, 0.0]
        return [0.0, 0.99, 0.0, 0.14]


def test_speaker_registry_cluster_rename_persist_and_forget(tmp_path: Path):
    voices_file = tmp_path / "voices.json"
    reg = SpeakerRegistry(voices_path=voices_file, embedder=_DeterministicEmbedder())

    assert reg.identify(b"A" * 100) == "Speaker 1"
    assert reg.identify(b"a" * 100) == "Speaker 1"
    assert reg.identify(b"B" * 100) == "Speaker 2"

    # Reserved labels are rejected
    with pytest.raises(ValueError, match="reserved"):
        reg.rename("Speaker 1", "Me")
    with pytest.raises(ValueError, match="reserved"):
        reg.rename("Speaker 1", "Room")

    res = reg.rename("Speaker 1", "Linda")
    assert res["from"] == "Speaker 1"
    assert res["to"] == "Linda"
    assert res["persisted"] is True
    assert voices_file.is_file()
    assert stat.S_IMODE(os.stat(voices_file).st_mode) == 0o600

    # New session clears anonymous clusters but keeps Linda
    reg.reset_session()
    assert reg.identify(b"a" * 100) == "Linda"
    assert reg.identify(b"B" * 100) == "Speaker 1"  # anonymous counter restarted

    # Fresh registry instance reloads Linda from voices.json
    reg2 = SpeakerRegistry(voices_path=voices_file, embedder=_DeterministicEmbedder())
    assert reg2.identify(b"A" * 100) == "Linda"

    assert reg2.forget("Linda") is True
    assert reg2.forget("Linda") is False
    assert reg2.identify(b"A" * 100) == "Speaker 1"


def test_speaker_rename_retroactive_notes_and_room_cannot_approve(tmp_path: Path):
    def respond(payload):
        sys_msg = payload["messages"][0]["content"]
        if "safety reviewer" in sys_msg.lower():
            return chat_completion_reply(json.dumps({"verdict": "allow", "reason": "safe"}))
        return chat_completion_reply(json.dumps({"actions": []}))

    with FakeOpenAIServer(respond) as llm:
        voices_file = tmp_path / "voices.json"
        registry = SpeakerRegistry(voices_path=voices_file, embedder=_DeterministicEmbedder())
        cfg = MeetingConfig(
            host="127.0.0.1",
            port=0,
            notes_dir=str(tmp_path / "meetings"),
            llm_base_url=llm.base_url,
            llm_model="fake-local",
            reviewer_model="fake-local",
            extract_every_seconds=3600,
            speaker_id=True,
            voices_path=str(voices_file),
        )
        brain = MeetingBrain(
            cfg,
            transcriber=Transcriber("fake:We should ship the Q3 report"),
            extractor=ActionExtractor(llm_base_url=llm.base_url, llm_model="fake-local", llm_key=""),
            safety_checker=SafetyChecker(llm_base_url=llm.base_url, reviewer_model="fake-local", llm_key=""),
            speaker_registry=registry,
        )

        with MeetingServer(cfg, token=VALID_TOKEN, brain=brain) as srv:
            headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

            # Upload two Room chunks from Speaker A and Speaker B
            r1 = httpx.post(f"{srv.base_url}/audio?source=room&t=1.0", content=b"A" * 128000, headers=headers)
            assert r1.status_code == 202
            r2 = httpx.post(f"{srv.base_url}/audio?source=room&t=2.0", content=b"B" * 128000, headers=headers)
            assert r2.status_code == 202
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200

            notes_before = httpx.get(f"{srv.base_url}/notes", headers=headers).json()["lines"]
            assert any("Speaker 1: We should ship the Q3 report" in ln for ln in notes_before)
            assert any("Speaker 2: We should ship the Q3 report" in ln for ln in notes_before)

            # Cookie auth without X-Freefall-Panel header must be rejected on /speakers/rename
            panel_resp = httpx.get(f"{srv.base_url}/panel?token={VALID_TOKEN}&view=history", follow_redirects=False)
            assert panel_resp.status_code == 302
            assert panel_resp.headers["location"] == "/panel#history"
            cookie_val = panel_resp.cookies[COOKIE_NAME]

            csrf_fail = httpx.post(
                f"{srv.base_url}/speakers/rename",
                cookies={COOKIE_NAME: cookie_val},
                json={"from": "Speaker 1", "to": "Linda"},
            )
            assert csrf_fail.status_code == 403

            # With X-Freefall-Panel: 1, rename succeeds and rewrites notes.md retroactively
            rename_ok = httpx.post(
                f"{srv.base_url}/speakers/rename",
                cookies={COOKIE_NAME: cookie_val},
                headers={PANEL_HEADER: "1"},
                json={"from": "Speaker 1", "to": "Linda"},
            )
            assert rename_ok.status_code == 200
            body = rename_ok.json()
            assert body["to"] == "Linda"
            assert body["replaced_lines"] >= 1

            notes_after = httpx.get(f"{srv.base_url}/notes", headers=headers).json()["lines"]
            assert any("Linda: We should ship the Q3 report" in ln for ln in notes_after)
            assert not any("Speaker 1:" in ln for ln in notes_after)
            assert any("Speaker 2:" in ln for ln in notes_after)

            # Critical invariant: a named Room speaker ("Linda") still CANNOT approve actions
            waiting = brain.queue.propose("jira", "Update onboarding copy", "Details")
            brain.queue.wait_idle(timeout=5.0)
            brain.process_segment(Segment(t=10.0, source="room", text="Freefall, go ahead", speaker="Linda"))
            after_room_cmd = brain.queue.get(waiting.id)
            assert after_room_cmd is not None
            assert after_room_cmd.state in ("proposed", "draft_ready")


def test_session_rollover_end_and_history_endpoints(tmp_path: Path):
    def respond(payload):
        sys_msg = payload["messages"][0]["content"]
        if "meeting assistant" in sys_msg.lower() or "recap" in sys_msg.lower():
            return chat_completion_reply("## Summary\n- Discussed Q3 roadmap with Linda.")
        return chat_completion_reply(json.dumps({"actions": []}))

    with FakeOpenAIServer(respond) as llm:
        voices_file = tmp_path / "voices.json"
        registry = SpeakerRegistry(voices_path=voices_file, embedder=_DeterministicEmbedder())
        cfg = MeetingConfig(
            host="127.0.0.1",
            port=0,
            notes_dir=str(tmp_path / "meetings"),
            llm_base_url=llm.base_url,
            llm_model="fake-local",
            reviewer_model="fake-local",
            extract_every_seconds=3600,
            speaker_id=True,
            voices_path=str(voices_file),
        )
        brain = MeetingBrain(
            cfg,
            transcriber=Transcriber("fake:Roadmap review"),
            extractor=ActionExtractor(llm_base_url=llm.base_url, llm_model="fake-local", llm_key=""),
            safety_checker=SafetyChecker(llm_base_url=llm.base_url, reviewer_model="fake-local", llm_key=""),
            speaker_registry=registry,
        )

        with MeetingServer(cfg, token=VALID_TOKEN, brain=brain) as srv:
            headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

            health1 = httpx.get(f"{srv.base_url}/health", headers=headers).json()
            assert health1["speaker_id"] is True
            session1 = health1["session"]

            # Record one segment & enroll Linda in session 1
            brain.enqueue_audio(Chunk(source="room", t_start=1.0, pcm16_mono_16k=b"A" * 32000))
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200
            assert (
                httpx.post(
                    f"{srv.base_url}/speakers/rename",
                    headers=headers,
                    json={"from": "Speaker 1", "to": "Linda"},
                ).status_code
                == 200
            )

            # End session 1 -> closes notes and writes summary.md
            end1 = httpx.post(f"{srv.base_url}/session/end", headers=headers)
            assert end1.status_code == 200
            assert "Q3 roadmap" in end1.json()["summary"]

            # Start session 2 -> fresh folder, empty notes, Linda still recognized
            new2 = httpx.post(f"{srv.base_url}/session/new", headers=headers)
            assert new2.status_code == 200
            session2 = new2.json()["session"]
            assert session2 != session1

            brain.enqueue_audio(Chunk(source="room", t_start=1.0, pcm16_mono_16k=b"a" * 32000))
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200
            notes2 = httpx.get(f"{srv.base_url}/notes", headers=headers).json()["lines"]
            assert any("Linda: Roadmap review" in ln for ln in notes2)

            # GET /sessions returns both sessions with preview and line_count
            sessions = httpx.get(f"{srv.base_url}/sessions", headers=headers).json()["sessions"]
            by_id = {s["id"]: s for s in sessions}
            assert session1 in by_id
            assert session2 in by_id
            assert by_id[session1]["line_count"] >= 1
            assert "Q3 roadmap" in by_id[session1]["preview"]

            # Merging another voice into existing Linda works and updates enrolled list
            brain.enqueue_audio(Chunk(source="room", t_start=2.0, pcm16_mono_16k=b"B" * 32000))
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200
            merge_resp = httpx.post(
                f"{srv.base_url}/speakers/rename",
                headers=headers,
                json={"from": "Speaker 1", "to": "Linda"},
            )
            assert merge_resp.status_code == 200
            assert any(e["name"] == "Linda" for e in merge_resp.json()["enrolled"])

            # Forgetting Linda removes her from enrolled and returns updated state
            forget_resp = httpx.post(
                f"{srv.base_url}/speakers/forget",
                headers=headers,
                json={"name": "Linda"},
            )
            assert forget_resp.status_code == 200
            assert forget_resp.json()["removed"] is True
            assert forget_resp.json()["enrolled"] == []

            # view=voices redirects cleanly to /panel#voices
            voices_redir = httpx.get(f"{srv.base_url}/panel?token={VALID_TOKEN}&view=voices", follow_redirects=False)
            assert voices_redir.status_code == 302
            assert voices_redir.headers["location"] == "/panel#voices"

            # GET /sessions/<id> returns notes + summary
            detail1 = httpx.get(f"{srv.base_url}/sessions/{session1}", headers=headers)
            assert detail1.status_code == 200
            assert "Meeting ended" in detail1.json()["notes"]
            assert "Q3 roadmap" in detail1.json()["summary"]

            # Path traversal attempts are refused with 404
            assert httpx.get(f"{srv.base_url}/sessions/..%2Fetc", headers=headers).status_code == 404
            assert httpx.get(f"{srv.base_url}/sessions/nonexistent-session", headers=headers).status_code == 404


def test_tag_line_learns_voice_and_polishes_transcript(tmp_path: Path):
    def respond(payload):
        sys_msg = payload["messages"][0]["content"].lower()
        if "clean up raw live speech-to-text" in sys_msg:
            return chat_completion_reply("We should go directly into the Xuron SSO site for CMEsquared.")
        return chat_completion_reply(json.dumps({"actions": []}))

    with FakeOpenAIServer(respond) as llm:
        voices_file = tmp_path / "voices.json"
        registry = SpeakerRegistry(voices_path=voices_file, embedder=_DeterministicEmbedder())
        cfg = MeetingConfig(
            host="127.0.0.1",
            port=0,
            notes_dir=str(tmp_path / "meetings"),
            llm_base_url=llm.base_url,
            llm_model="fake-local",
            reviewer_model="fake-local",
            extract_every_seconds=3600,
            speaker_id=True,
            polish=True,
            voices_path=str(voices_file),
        )
        brain = MeetingBrain(
            cfg,
            transcriber=Transcriber("fake:go directly into the Zeran SSO site for seeing me square"),
            extractor=ActionExtractor(llm_base_url=llm.base_url, llm_model="fake-local", llm_key=""),
            safety_checker=SafetyChecker(llm_base_url=llm.base_url, reviewer_model="fake-local", llm_key=""),
            speaker_registry=registry,
        )

        with MeetingServer(cfg, token=VALID_TOKEN, brain=brain) as srv:
            headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

            # Utterance arrives on Me channel (mic-only conference room / laptop speakers)
            brain.enqueue_audio(Chunk(source="me", t_start=1.0, pcm16_mono_16k=b"B" * 128000))
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200

            notes = httpx.get(f"{srv.base_url}/notes", headers=headers).json()["lines"]
            me_line = next(ln for ln in notes if "Xuron SSO site for CMEsquared" in ln)
            assert "] Me: " in me_line

            # Tag that single line as "Ian Nott" and learn his voiceprint
            tag_resp = httpx.post(
                f"{srv.base_url}/notes/tag-line",
                headers=headers,
                json={"line": me_line, "speaker": "Ian Nott", "remember_voice": True},
            )
            assert tag_resp.status_code == 200
            assert tag_resp.json()["persisted"] is True

            # Verify line was updated in notes.md
            notes_after = httpx.get(f"{srv.base_url}/notes", headers=headers).json()["lines"]
            assert any(
                "] Ian Nott: We should go directly into the Xuron SSO site for CMEsquared." in ln for ln in notes_after
            )

            # Next mic-only utterance from Ian's voice (b"B") auto-tags as Ian Nott!
            brain.enqueue_audio(Chunk(source="me", t_start=5.0, pcm16_mono_16k=b"B" * 128000))
            assert httpx.post(f"{srv.base_url}/flush", headers=headers).status_code == 200
            notes_auto = httpx.get(f"{srv.base_url}/notes", headers=headers).json()["lines"]
            ian_lines = [ln for ln in notes_auto if "] Ian Nott: " in ln]
            assert len(ian_lines) == 2
