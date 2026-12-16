"""AT12: owner-only commands (Me + wake word or ptt=1; Room can never command, approve, or reject)."""

from __future__ import annotations

import json
import sys

from freefall.meeting.config import MeetingConfig
from freefall.meeting.extract import classify_segment
from freefall.meeting.server import MeetingBrain
from freefall.meeting.transcribe import Segment

from .conftest import FakeOpenAIServer, chat_completion_reply


def test_at12_owner_only_commands_and_room_isolation(tmp_path):
    def responder(payload):
        user_msg = payload["messages"][-1]["content"]
        if "COMMAND:" in user_msg and "login bug" in user_msg.lower():
            return chat_completion_reply(
                json.dumps(
                    {
                        "actions": [
                            {
                                "kind": "jira",
                                "title": "Fix login bug",
                                "details": "Filed from owner voice command",
                                "owner": "Me",
                                "to": None,
                            }
                        ]
                    }
                )
            )
        if "refactor helper" in user_msg.lower():
            return chat_completion_reply(
                json.dumps(
                    {
                        "actions": [
                            {
                                "kind": "coding",
                                "title": "Refactor helper",
                                "details": "Context proposal",
                                "owner": None,
                                "to": None,
                            }
                        ]
                    }
                )
            )
        return chat_completion_reply(json.dumps({"actions": []}))

    with FakeOpenAIServer(responder) as llm:
        cfg = MeetingConfig(
            stt="fake:ok",
            llm_base_url=llm.base_url,
            llm_model="fake-local",
            notes_dir=str(tmp_path / "meetings"),
            jira_command=[sys.executable, "-c", "pass"],
        )
        brain = MeetingBrain(cfg)
        try:
            # 1) Seed a waiting action (email draft) to verify Room cannot approve it.
            waiting = brain.queue.propose("email", "Share agenda", "Draft agenda", to=["team@example.com"])
            assert waiting.state == "draft_ready"

            # 2) Room "freefall send the email" and Room "go ahead" (even with ptt=True) change NOTHING.
            m_room1 = classify_segment(Segment(t=1.0, source="room", text="freefall send the email"))
            m_room2 = classify_segment(Segment(t=2.0, source="room", text="go ahead", ptt=True))
            assert m_room1.is_command is False and m_room1.directive == "none"
            assert m_room2.is_command is False and m_room2.directive == "none"

            assert brain.process_segment(Segment(t=1.0, source="room", text="freefall send the email")) == []
            assert brain.process_segment(Segment(t=2.0, source="room", text="go ahead", ptt=True)) == []
            assert brain.queue.get(waiting.id).state == "draft_ready"
            assert len(llm.requests) == 0

            # 3) Me line WITH wake word triggers immediate command extraction -> jira action.
            created = brain.process_segment(
                Segment(t=5.0, source="me", text="Freefall, file a Jira card for the login bug")
            )
            assert len(created) == 1
            jira_action = created[0]
            assert jira_action.kind == "jira"
            assert jira_action.from_command is True
            assert jira_action.state == "draft_ready"

            # 4) Me "Freefall, go ahead" approves the newest waiting action (jira_action).
            brain.process_segment(Segment(t=8.0, source="me", text="Freefall, go ahead"))
            assert brain.queue.wait_idle(timeout=5.0)
            assert brain.queue.get(jira_action.id).state == "done"

            # 5) Me line WITHOUT wake word and ptt=False yields only proposals (not a command).
            no_ww_seg = Segment(t=10.0, source="me", text="We should refactor helper someday", ptt=False)
            assert classify_segment(no_ww_seg).is_command is False
            brain.process_segment(no_ww_seg)
            proposed = brain.run_extraction_once()
            assert len(proposed) == 1
            assert proposed[0].from_command is False
            assert proposed[0].state == "proposed"

            # 6) Me line with ptt=True WITHOUT wake word counts as a command ("go ahead" / "cancel that").
            ptt_cancel = Segment(t=12.0, source="me", text="cancel that", ptt=True)
            match_ptt = classify_segment(ptt_cancel)
            assert match_ptt.is_command is True
            assert match_ptt.directive == "reject"
            brain.process_segment(ptt_cancel)
            assert brain.queue.get(proposed[0].id).state == "rejected"

            # 7) ptt=True with non-approval text counts as a command too.
            ptt_cmd = Segment(t=14.0, source="me", text="File a Jira card for the login bug", ptt=True)
            assert classify_segment(ptt_cmd).is_command is True
            assert classify_segment(ptt_cmd).directive == "command"

            # 8) ASR often splits "Freefall" into "Free fall" or "Free-fall".
            split_ww = classify_segment(Segment(t=16.0, source="me", text="Free fall, file a Jira card"))
            assert split_ww.is_command is True
            assert split_ww.directive == "command"
            assert split_ww.command_text == "file a Jira card"

            split_approve = classify_segment(Segment(t=17.0, source="me", text="Free-fall, go ahead"))
            assert split_approve.is_command is True
            assert split_approve.directive == "approve"
        finally:
            brain.stop_workers()
