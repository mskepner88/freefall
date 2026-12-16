"""AT7: Jira dispatcher (draft_ready, approve without command runs nothing, fake command runs once)."""

from __future__ import annotations

import os
import stat

from freefall.meeting.config import MeetingConfig
from freefall.meeting.queue import ActionQueue


def test_at7_jira_draft_without_command_and_with_fake_command(tmp_path):
    # 1) Without jira_command: writes jira-1.md, stays draft_ready on approve, runs nothing.
    cfg_no_cmd = MeetingConfig(jira_project="ENG", jira_command=[])
    q1 = ActionQueue(tmp_path / "sess1", config=cfg_no_cmd)
    try:
        item = q1.propose("jira", "Fix timeout", "Add retry backoff", owner="Sam")
        assert item.state == "draft_ready"
        assert item.draft_path is not None
        draft_text = (tmp_path / "sess1" / f"jira-{item.id}.md").read_text(encoding="utf-8")
        assert "Fix timeout" in draft_text
        assert "ENG" in draft_text

        q1.approve(item.id)
        assert q1.wait_idle(timeout=5.0)
        assert q1.get(item.id).state == "draft_ready"
    finally:
        q1.shutdown()

    # 2) With a fake command: runs once with substituted fields and transitions to done.
    out_file = tmp_path / "jira_args.txt"
    fake_jira = tmp_path / "fake-jira.sh"
    fake_jira.write_text(
        f"#!/bin/sh\nfor arg in \"$@\"; do printf '%s\\n' \"$arg\" >> {out_file}; done\necho 'created ENG-42'\n",
        encoding="utf-8",
    )
    os.chmod(fake_jira, stat.S_IRWXU)

    cfg_cmd = MeetingConfig(
        jira_project="ENG",
        jira_command=[str(fake_jira), "--project", "{project}", "--title", "{title}", "--desc", "{details}"],
    )
    q2 = ActionQueue(tmp_path / "sess2", config=cfg_cmd)
    try:
        item2 = q2.propose("jira", "Add cache metric", "Track hit rate")
        assert item2.state == "draft_ready"
        assert not out_file.exists()

        q2.approve(item2.id)
        assert q2.wait_idle(timeout=5.0)
        assert q2.get(item2.id).state == "done"

        recorded = out_file.read_text(encoding="utf-8").splitlines()
        assert recorded == ["--project", "ENG", "--title", "Add cache metric", "--desc", "Track hit rate"]
    finally:
        q2.shutdown()
