"""Action dispatchers for meeting mode: coding (git worktree + CLI), Jira, and email drafts.

All subprocess invocations use argv lists only (never `shell=True`), a trimmed
environment, and explicit timeouts. Email actions only write unsent `.eml`
drafts (`X-Unsent: 1`); nothing in this package ever transmits outbound mail.
Coding dispatchers open draft PRs only and never merge branches or PRs.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from .config import validate_coding_cli

CODING_TIMEOUT_S = 600.0
JIRA_TIMEOUT_S = 60.0

_SAFE_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "SSH_AUTH_SOCK",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GH_CONFIG_DIR",
    }
)

_JIRA_PLACEHOLDER_RE = re.compile(r"\{(title|details|project)\}")


class DispatchError(RuntimeError):
    """Raised when a dispatcher cannot run or exits non-zero."""


def trimmed_env() -> dict[str, str]:
    """Return a minimal environment without meeting tokens or unrelated secrets."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    slug = slug[:max_len].strip("-")
    return slug or "task"


def _write_private_text(path: Path, content: str) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
        fh.flush()
    os.chmod(path, 0o600)
    return path


def build_coding_task(title: str, details: str) -> str:
    body = f"{title.strip()}\n\n{details.strip()}".strip()
    instructions = (
        "Work only on this branch. When done, push this branch and open a DRAFT pull request "
        "with gh pr create --draft. Never merge, never push to the default branch."
    )
    return f"{body}\n\n{instructions}"


def build_coding_argv(cli: str, task: str, *, binary: str | None = None) -> list[str]:
    """Build the subprocess argv list for the selected coding CLI."""
    kind = validate_coding_cli(cli)
    exe = binary or kind
    if kind == "claude":
        return [exe, "-p", task]
    if kind == "codex":
        return [exe, "exec", task]
    if kind == "cursor-agent":
        return [exe, "-p", task]
    raise DispatchError(f"unsupported coding_cli {cli!r}")


def _verify_git_repo(repo_path: Path, env: dict[str, str]) -> None:
    if not repo_path.is_dir():
        raise DispatchError(f"coding_repo does not exist or is not a directory: {repo_path}")
    res = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--git-dir"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )
    if res.returncode != 0:
        raise DispatchError(f"coding_repo is not a git repository: {repo_path} ({res.stderr.strip()})")


def _branch_exists(repo_path: Path, branch: str, env: dict[str, str]) -> bool:
    res = subprocess.run(
        ["git", "-C", str(repo_path), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )
    return res.returncode == 0


def dispatch_coding(
    session_dir: Path,
    action_id: int,
    title: str,
    details: str,
    *,
    coding_cli: str,
    coding_repo: str,
    cli_binary: str | None = None,
    timeout_s: float = CODING_TIMEOUT_S,
) -> dict[str, str]:
    """Create a fresh git worktree on `meeting/<yyyymmdd>-<slug>` and run the coding CLI there."""
    if not (coding_repo or "").strip():
        raise DispatchError("coding_repo is not configured; refusing to run coding action")
    env = trimmed_env()
    repo_path = Path(coding_repo).expanduser().resolve()
    _verify_git_repo(repo_path, env)

    day = datetime.now().strftime("%Y%m%d")
    slug = slugify(title)
    branch = f"meeting/{day}-{slug}"
    if _branch_exists(repo_path, branch, env):
        branch = f"{branch}-{action_id}"

    worktree_dir = Path(session_dir) / "worktrees" / f"action-{action_id}-{slug}"
    worktree_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    wt_res = subprocess.run(
        ["git", "-C", str(repo_path), "worktree", "add", "-b", branch, str(worktree_dir)],
        shell=False,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    if wt_res.returncode != 0:
        raise DispatchError(f"failed to create git worktree on {branch}: {wt_res.stderr.strip()}")

    task = build_coding_task(title, details)
    argv = build_coding_argv(coding_cli, task, binary=cli_binary)
    log_path = Path(session_dir) / f"coding-{action_id}.log"

    try:
        proc = subprocess.run(
            argv,
            cwd=str(worktree_dir),
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _write_private_text(log_path, f"argv: {argv!r}\nerror: {exc}\n")
        raise DispatchError(f"coding CLI failed to run: {exc}") from exc

    log_body = (
        f"branch: {branch}\n"
        f"worktree: {worktree_dir}\n"
        f"returncode: {proc.returncode}\n\n"
        f"--- stdout ---\n{proc.stdout}\n"
        f"--- stderr ---\n{proc.stderr}\n"
    )
    _write_private_text(log_path, log_body)

    if proc.returncode != 0:
        raise DispatchError(f"coding CLI exited with status {proc.returncode} (see {log_path.name})")

    return {
        "branch": branch,
        "worktree": str(worktree_dir),
        "log": str(log_path),
    }


def write_jira_draft(
    session_dir: Path,
    action_id: int,
    title: str,
    details: str,
    *,
    project: str = "",
    owner: str | None = None,
) -> Path:
    """Write `jira-<id>.md` into the session folder."""
    lines = [
        f"# Jira Draft #{action_id}: {title.strip()}",
        "",
        f"- **Project:** {project.strip() or '(unset)'}",
        f"- **Owner:** {owner or '(unassigned)'}",
        "",
        "## Details",
        "",
        details.strip() or "(no details)",
        "",
    ]
    return _write_private_text(Path(session_dir) / f"jira-{action_id}.md", "\n".join(lines))


def format_jira_argv(
    template: list[str],
    *,
    title: str,
    details: str,
    project: str,
) -> list[str]:
    values = {"title": title, "details": details, "project": project}
    return [_JIRA_PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], part) for part in template]


def dispatch_jira(
    session_dir: Path,
    action_id: int,
    title: str,
    details: str,
    *,
    jira_command: list[str],
    project: str = "",
    timeout_s: float = JIRA_TIMEOUT_S,
) -> dict[str, str]:
    """Run the configured Jira command argv if set, else stay `draft_ready`."""
    if not jira_command:
        return {"status": "draft_ready"}

    argv = format_jira_argv(jira_command, title=title, details=details, project=project)
    env = trimmed_env()
    log_path = Path(session_dir) / f"jira-{action_id}.log"
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _write_private_text(log_path, f"argv: {argv!r}\nerror: {exc}\n")
        raise DispatchError(f"jira command failed to run: {exc}") from exc

    log_body = f"returncode: {proc.returncode}\n\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n"
    _write_private_text(log_path, log_body)

    if proc.returncode != 0:
        raise DispatchError(f"jira command exited with status {proc.returncode} (see {log_path.name})")

    first_line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
    return {"status": "done", "log": str(log_path), "output": first_line}


def write_email_draft(
    session_dir: Path,
    action_id: int,
    title: str,
    details: str,
    *,
    to: list[str] | None = None,
) -> Path:
    """Write an unsent RFC822 `.eml` draft (`X-Unsent: 1`). Never transmits mail."""
    msg = EmailMessage()
    msg["X-Unsent"] = "1"
    msg["To"] = ", ".join(to) if to else ""
    msg["Subject"] = title.strip()
    msg.set_content((details or "").strip() + "\n")
    return _write_private_text(Path(session_dir) / f"email-{action_id}.eml", msg.as_string())
