"""AT10: end-to-end client + server over 127.0.0.1 and single-machine `freefall meeting start --once`."""

from __future__ import annotations

import json

from freefall.cli import main as cli_main
from freefall.meeting.client import MeetingClient
from freefall.meeting.config import MeetingConfig
from freefall.meeting.server import MeetingServer

from .conftest import VALID_TOKEN, FakeOpenAIServer, chat_completion_reply, write_synthetic_wav


def test_at10_two_process_e2e_client_and_server(tmp_path):
    me_wav = write_synthetic_wav(tmp_path / "me.wav", duration_s=3.0)
    reply_json = json.dumps(
        {
            "actions": [
                {
                    "kind": "jira",
                    "title": "Follow up on API schema",
                    "details": "Document fields",
                    "owner": "Me",
                    "to": None,
                },
                {"kind": "note", "title": "Target release Friday", "details": "Team agreed", "owner": None, "to": None},
            ]
        }
    )

    with FakeOpenAIServer(lambda _p: chat_completion_reply(reply_json)) as llm:
        srv_cfg = MeetingConfig(
            host="127.0.0.1",
            port=0,
            stt="fake:We should follow up on API schema",
            llm_base_url=llm.base_url,
            llm_model="fake-local",
            notes_dir=str(tmp_path / "meetings"),
        )
        with MeetingServer(srv_cfg, token=VALID_TOKEN) as srv:
            cli_cfg = MeetingConfig(
                server=srv.base_url,
                audio=f"fake:{me_wav}",
                chunk_seconds=3,
            )
            client = MeetingClient(cli_cfg, token=VALID_TOKEN, open_panel=False)
            rc = client.run(once=True)
            assert rc == 0
            assert client.chunks_sent >= 1

            notes_lines = srv.brain.notes.tail(50)
            assert any("Me: We should follow up" in ln for ln in notes_lines)
            actions = srv.brain.queue.list_actions(newest_first=False)
            assert len(actions) == 2
            assert actions[0].kind == "jira"
            assert actions[0].state == "draft_ready"
            assert actions[1].kind == "note"
            assert actions[1].state == "done"


def test_at10_cli_meeting_start_once_and_check(tmp_path, capsys):
    me_wav = write_synthetic_wav(tmp_path / "hello.wav", duration_s=1.0)
    notes_dir = tmp_path / "cli-meetings"
    reply_json = json.dumps(
        {
            "actions": [
                {"kind": "note", "title": "CLI E2E note", "details": "Verified end to end", "owner": None, "to": None}
            ]
        }
    )

    with FakeOpenAIServer(lambda _p: chat_completion_reply(reply_json)) as llm:
        rc = cli_main(
            [
                "meeting",
                "start",
                "--audio",
                f"fake:{me_wav}",
                "--stt",
                "fake:hello",
                "--llm-url",
                llm.base_url,
                "--notes-dir",
                str(notes_dir),
                "--no-panel",
                "--once",
            ]
        )
        assert rc == 0

        # Notes and actions were written inside notes_dir/<session>/.
        sessions = [p for p in notes_dir.iterdir() if p.is_dir()]
        assert len(sessions) == 1
        notes_text = (sessions[0] / "notes.md").read_text(encoding="utf-8")
        assert "Me: hello" in notes_text
        assert "ACTION #1 (note): CLI E2E note" in notes_text
        assert "Meeting ended" in notes_text

        # `freefall meeting check` prints egress info and probes endpoints cleanly.
        rc_check = cli_main(["meeting", "check", "--stt", "fake:hello", "--llm-url", llm.base_url])
        assert rc_check == 0
        out = capsys.readouterr().out
        assert "Meeting" in out or "meeting" in out
        assert "brain LLM egress" in out
