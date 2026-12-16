"""AT6: coding dispatcher (argv per CLI, draft PR only, worktree isolation, empty repo refusal)."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from freefall.meeting.config import MeetingConfig
from freefall.meeting.dispatch import DispatchError, build_coding_argv, build_coding_task, dispatch_coding
from freefall.meeting.queue import ActionQueue


def _init_temp_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)
    return repo


def test_at6_argv_per_cli_and_task_rules():
    task = build_coding_task("Fix pagination", "Avoid off-by-one")
    assert "--draft" in task
    assert "gh pr merge" not in task.lower()

    for cli in ("claude", "codex", "cursor-agent"):
        argv = build_coding_argv(cli, task)
        assert isinstance(argv, list)
        assert all(isinstance(part, str) for part in argv)
        assert argv[0] == cli
        assert task in argv


def test_at6_auto_start_false_worktree_and_fake_cli(tmp_path):
    repo = _init_temp_git_repo(tmp_path / "repo")
    marker = tmp_path / "cli_ran.txt"
    fake_cli = tmp_path / "fake-claude.sh"
    fake_cli.write_text(
        f"#!/bin/sh\n"
        f"pwd > {marker}\n"
        f"git rev-parse --abbrev-ref HEAD >> {marker}\n"
        f"printf '%s\\n' \"$@\" >> {marker}\n"
        f"echo 'fake coding ok'\n",
        encoding="utf-8",
    )
    os.chmod(fake_cli, stat.S_IRWXU)

    cfg = MeetingConfig(coding_cli="claude", coding_repo=str(repo), auto_start_coding=False)
    sess = tmp_path / "sess"
    q = ActionQueue(sess, config=cfg, coding_cli_binary=str(fake_cli))
    try:
        item = q.propose("coding", "Refactor helper", "Clean up utils")
        # auto_start_coding=False keeps it proposed and does not run the script.
        assert item.state == "proposed"
        assert not marker.exists()

        q.approve(item.id)
        assert q.wait_idle(timeout=15.0)
        done = q.get(item.id)
        assert done.state == "done"
        assert done.branch is not None and done.branch.startswith("meeting/")
        assert done.worktree_path is not None and Path(done.worktree_path).is_dir()
        assert done.log_path is not None and Path(done.log_path).is_file()

        lines = marker.read_text(encoding="utf-8").splitlines()
        assert Path(lines[0]).resolve() == Path(done.worktree_path).resolve()
        assert lines[1].startswith("meeting/")
        assert "--draft" in "\n".join(lines[2:])
    finally:
        q.shutdown()


def test_at6_empty_repo_fails_clearly(tmp_path):
    with pytest.raises(DispatchError, match="coding_repo"):
        dispatch_coding(
            tmp_path / "sess",
            1,
            "Fix bug",
            "Details",
            coding_cli="claude",
            coding_repo="",
        )
