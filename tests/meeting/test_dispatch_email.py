"""AT8: email drafts (.eml with X-Unsent: 1, static scan for no mail sending, client opens & posts done)."""

from __future__ import annotations

from pathlib import Path

from freefall.meeting.client import MeetingClient
from freefall.meeting.config import MeetingConfig
from freefall.meeting.server import MeetingServer

from .conftest import VALID_TOKEN


def test_at8_static_scan_no_mail_sending_in_meeting_package():
    meeting_dir = Path(__file__).resolve().parents[2] / "src" / "freefall" / "meeting"
    forbidden = ("smtplib", "sendmail", "osascript", "send message")
    hits: list[str] = []
    for py_file in sorted(meeting_dir.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8").lower()
        for word in forbidden:
            if word in text:
                hits.append(f"{py_file.name}: contains {word!r}")
    assert hits == []


def test_at8_email_eml_draft_and_client_open_posts_done(tmp_path):
    cfg = MeetingConfig(
        host="127.0.0.1",
        port=0,
        stt="fake:hi",
        notes_dir=str(tmp_path / "meetings"),
    )
    opened_paths: list[Path] = []

    with MeetingServer(cfg, token=VALID_TOKEN) as srv:
        item = srv.brain.queue.propose(
            "email",
            "Follow up on timeline",
            "Hi Alice,\nHere are the dates we discussed.",
            to=["alice@example.com"],
        )
        assert item.state == "draft_ready"
        assert item.draft_path is not None
        eml_text = Path(item.draft_path).read_text(encoding="utf-8")
        assert "X-Unsent: 1" in eml_text
        assert "To: alice@example.com" in eml_text
        assert "Subject: Follow up on timeline" in eml_text

        # Approve transitions email to approved (brain does not send).
        srv.brain.queue.approve(item.id, by_user=True)
        assert srv.brain.queue.get(item.id).state == "approved"

        client_cfg = MeetingConfig(server=srv.base_url)
        client = MeetingClient(
            client_cfg,
            token=VALID_TOKEN,
            open_panel=False,
            draft_opener=lambda p: opened_paths.append(p),
            draft_dir=tmp_path / "client-drafts",
        )
        opened_ids = client.poll_approved_emails_once()
        assert opened_ids == [item.id]
        assert len(opened_paths) == 1
        assert "X-Unsent: 1" in opened_paths[0].read_text(encoding="utf-8")
        assert srv.brain.queue.get(item.id).state == "done"
