"""AT2: action extraction over local OpenAI-compatible endpoint."""

from __future__ import annotations

import json

from freefall.meeting.extract import ActionExtractor, parse_actions_json
from freefall.meeting.transcribe import Segment

from .conftest import FakeOpenAIServer, chat_completion_reply


def test_at2_extract_dedupe_fenced_and_garbage():
    replies = [
        # 1) Coding, Jira, Email -> 3 actions
        chat_completion_reply(
            json.dumps(
                {
                    "actions": [
                        {
                            "kind": "coding",
                            "title": "Fix parser bug",
                            "details": "Handle empty lines",
                            "owner": "Me",
                            "to": None,
                        },
                        {
                            "kind": "jira",
                            "title": "Add timeout metric",
                            "details": "Track p99",
                            "owner": "Alex",
                            "to": None,
                        },
                        {
                            "kind": "email",
                            "title": "Recap notes",
                            "details": "Share dates",
                            "owner": "Me",
                            "to": ["a@example.com"],
                        },
                    ]
                }
            )
        ),
        # 2) Exact duplicate reply -> 0 new actions
        chat_completion_reply(
            json.dumps(
                {
                    "actions": [
                        {"kind": "coding", "title": "  fix   parser bug ", "details": "dup", "owner": None, "to": None},
                        {"kind": "jira", "title": "Add timeout metric", "details": "dup", "owner": None, "to": None},
                        {
                            "kind": "email",
                            "title": "Recap notes",
                            "details": "dup",
                            "owner": None,
                            "to": ["a@example.com"],
                        },
                    ]
                }
            )
        ),
        # 3) Fenced JSON with one malformed item + one valid item -> 1 new action
        chat_completion_reply(
            '```json\n{"actions": [{"kind": "bogus", "title": "Skip"}, {"kind": "note", "title": "Key decision", "details": "Ship Friday"}]}\n```'
        ),
        # 4) Garbage -> 0 new actions, never raises
        chat_completion_reply("not valid json at all {{{{"),
        # 5) More than 5 valid items -> capped at 5
        chat_completion_reply(
            json.dumps({"actions": [{"kind": "note", "title": f"Item {i}", "details": "d"} for i in range(8)]})
        ),
    ]
    idx = {"i": 0}

    def responder(_payload):
        res = replies[idx["i"]]
        idx["i"] += 1
        return res

    segs = [Segment(t=0.0, source="me", text="Let us fix the parser bug and recap by email.")]
    with FakeOpenAIServer(responder) as srv:
        ext = ActionExtractor(llm_base_url=srv.base_url, llm_model="fake-local")

        first = ext.extract(segs)
        assert [a.kind for a in first] == ["coding", "jira", "email"]

        second = ext.extract(segs)
        assert second == []

        third = ext.extract(segs)
        assert len(third) == 1
        assert third[0].kind == "note"
        assert third[0].title == "Key decision"

        fourth = ext.extract(segs)
        assert fourth == []

        fifth = ext.extract(segs)
        assert len(fifth) == 5


def test_at2_parse_actions_drops_malformed():
    raw = json.dumps(
        {
            "actions": [
                "not-a-dict",
                {"kind": "coding", "title": "", "details": "empty title"},
                {"kind": "coding", "title": "Bad details", "details": 123},
                {"kind": "email", "title": "Bad to", "details": "ok", "to": "not-a-list"},
                {"kind": "jira", "title": "Good card", "details": "details"},
            ]
        }
    )
    items = parse_actions_json(raw)
    assert len(items) == 1
    assert items[0].title == "Good card"
