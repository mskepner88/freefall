#!/usr/bin/env python3
"""Create a Jira Cloud issue from an approved Freefall Meeting action.

Reads JIRA_BASE_URL, JIRA_EMAIL, and JIRA_API_TOKEN from ~/.config/freefall/jira.env
(chmod 600) or the process environment. Never stores credentials in config or logs.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ENV_FILE = Path.home() / ".config" / "freefall" / "jira.env"


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, sep, val = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        out[key] = val
    return out


def _adf_description(text: str) -> dict[str, object]:
    paragraphs = []
    for block in (text or "").splitlines():
        line = block.strip()
        if line:
            paragraphs.append({"type": "paragraph", "content": [{"type": "text", "text": line}]})
    if not paragraphs:
        paragraphs.append(
            {"type": "paragraph", "content": [{"type": "text", "text": "Created from Freefall Meeting."}]}
        )
    return {"type": "doc", "version": 1, "content": paragraphs}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Create a Jira Cloud issue for Freefall Meeting.")
    p.add_argument("--project", required=True, help="Jira project key, e.g. H5")
    p.add_argument("--title", required=True, help="Issue summary/title")
    p.add_argument("--details", default="", help="Issue description text")
    p.add_argument("--issuetype", default="Task", help="Jira issue type (default Task)")
    p.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Path to 0600 Jira env file")
    args = p.parse_args(argv)

    file_env = _load_env_file(Path(args.env_file).expanduser())
    base_url = (os.environ.get("JIRA_BASE_URL") or file_env.get("JIRA_BASE_URL") or "").strip().rstrip("/")
    email = (os.environ.get("JIRA_EMAIL") or file_env.get("JIRA_EMAIL") or "").strip()
    token = (os.environ.get("JIRA_API_TOKEN") or file_env.get("JIRA_API_TOKEN") or "").strip()

    if not base_url or not email or not token:
        print(
            f"error: missing JIRA_BASE_URL, JIRA_EMAIL, or JIRA_API_TOKEN (checked env and {args.env_file})",
            file=sys.stderr,
        )
        return 2

    project = args.project.strip().upper()
    summary = " ".join(args.title.splitlines()).strip()[:250]
    if not project or not summary:
        print("error: --project and --title must be non-empty", file=sys.stderr)
        return 2

    payload = {
        "fields": {
            "project": {"key": project},
            "summary": summary,
            "description": _adf_description(args.details),
            "issuetype": {"name": args.issuetype.strip() or "Task"},
        }
    }
    auth_b64 = base64.b64encode(f"{email}:{token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        f"{base_url}/rest/api/3/issue",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Basic {auth_b64}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        print(f"error: Jira HTTP {exc.code}: {err_body}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"error: Jira request failed: {exc}", file=sys.stderr)
        return 1

    key = body.get("key", "")
    url = f"{base_url}/browse/{key}" if key else base_url
    print(f"Created {key}: {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
