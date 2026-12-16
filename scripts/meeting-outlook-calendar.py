#!/usr/bin/env python3
"""Read-only Outlook calendar fetcher for Freefall Meeting Mode.

Reads credentials from `~/.config/freefall/calendar.env` (chmod 600):
  OUTLOOK_CALENDAR_HOST_URL=http://127.0.0.1:8768
  OUTLOOK_CALENDAR_HOST_TOKEN=...
  OUTLOOK_CALENDAR_OWNER=you@example.com

Fetches a short-lived Graph access token from the local MSAL host helper and
calls Microsoft Graph `GET /v1.0/me/calendarView` (read-only) for the next
`--hours` hours (default 36), printing JSON `{"events": [...]}` to stdout.
Never mutates calendar events or sends invites.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ENV_PATH = Path.home() / ".config" / "freefall" / "calendar.env"
GRAPH_BASE = "https://graph.microsoft.com/v1.0"
_JOIN_URL_RE = re.compile(
    r"https?://(?:[\w.-]+\.)?(?:zoom\.us|teams\.microsoft\.com|meet\.google\.com)[^\s<>\"')]+",
    re.IGNORECASE,
)


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _get_json(url: str, headers: dict[str, str], timeout: float = 15.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise RuntimeError("expected JSON object")
            return data
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        try:
            err_obj = json.loads(body)
            if isinstance(err_obj, dict) and err_obj.get("error"):
                raise RuntimeError(str(err_obj["error"])) from None
        except json.JSONDecodeError:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {body[:160] or exc.reason}") from None


def _parse_iso_utc(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if "." in s:
        head, tail = s.split(".", 1)
        tz_pos = max(tail.find("+"), tail.find("-"))
        if tz_pos >= 0:
            frac = tail[:tz_pos][:6]
            s = f"{head}.{frac}{tail[tz_pos:]}"
        else:
            s = f"{head}.{tail[:6]}+00:00"
    elif "+" not in s[10:] and "-" not in s[10:]:
        s = s + "+00:00"
    try:
        return datetime.fromisoformat(s).astimezone(timezone.utc)
    except ValueError:
        return None


def _extract_join_url(ev: dict[str, Any]) -> str:
    online = ev.get("onlineMeeting")
    if isinstance(online, dict) and isinstance(online.get("joinUrl"), str) and online["joinUrl"].strip():
        return online["joinUrl"].strip()
    for candidate in (
        (ev.get("location") or {}).get("displayName") if isinstance(ev.get("location"), dict) else "",
        ev.get("bodyPreview") or "",
    ):
        if isinstance(candidate, str):
            m = _JOIN_URL_RE.search(candidate)
            if m:
                return m.group(0)
    return ""


def fetch_events(hours: int = 36) -> list[dict[str, Any]]:
    env = _load_env_file(ENV_PATH)
    host_url = (os.environ.get("OUTLOOK_CALENDAR_HOST_URL") or env.get("OUTLOOK_CALENDAR_HOST_URL") or "").rstrip("/")
    host_token = os.environ.get("OUTLOOK_CALENDAR_HOST_TOKEN") or env.get("OUTLOOK_CALENDAR_HOST_TOKEN") or ""
    owner = (os.environ.get("OUTLOOK_CALENDAR_OWNER") or env.get("OUTLOOK_CALENDAR_OWNER") or "").strip().lower()
    if not host_url or not owner:
        raise RuntimeError(f"missing OUTLOOK_CALENDAR_HOST_URL or OUTLOOK_CALENDAR_OWNER in {ENV_PATH}")

    tok_params = urllib.parse.urlencode({"owner": owner})
    tok_headers = {"Accept": "application/json"}
    if host_token:
        tok_headers["X-Dave-Token"] = host_token
    tok_data = _get_json(f"{host_url}/v1/token?{tok_params}", tok_headers, timeout=12.0)
    access_token = str(tok_data.get("access_token") or "")
    if not access_token:
        raise RuntimeError("Outlook calendar host returned no access_token")

    now = datetime.now(timezone.utc)
    start_dt = now - timedelta(minutes=30)
    end_dt = now + timedelta(hours=max(1, min(hours, 168)))
    qs = urllib.parse.urlencode(
        {
            "startDateTime": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endDateTime": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "$top": "25",
            "$orderby": "start/dateTime",
            "$select": "id,subject,start,end,location,onlineMeeting,bodyPreview,attendees,organizer,isCancelled,isAllDay",
        }
    )
    graph_headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "Prefer": 'outlook.timezone="UTC"',
    }
    raw = _get_json(f"{GRAPH_BASE}/me/calendarView?{qs}", graph_headers, timeout=15.0)
    items = raw.get("value") if isinstance(raw.get("value"), list) else []

    events: list[dict[str, Any]] = []
    for ev in items:
        if not isinstance(ev, dict) or ev.get("isCancelled") or ev.get("isAllDay"):
            continue
        start_iso = ((ev.get("start") or {}).get("dateTime") or "").strip()
        end_iso = ((ev.get("end") or {}).get("dateTime") or "").strip()
        s_dt = _parse_iso_utc(start_iso)
        e_dt = _parse_iso_utc(end_iso)
        if s_dt is None or e_dt is None or e_dt <= now:
            continue

        org_email = ""
        org = ev.get("organizer")
        if isinstance(org, dict) and isinstance(org.get("emailAddress"), dict):
            org_email = str(org["emailAddress"].get("address") or "").strip().lower()

        attendees: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for att in ev.get("attendees") or []:
            if not isinstance(att, dict):
                continue
            ea = att.get("emailAddress") if isinstance(att.get("emailAddress"), dict) else {}
            name = str(ea.get("name") or "").strip()
            addr = str(ea.get("address") or "").strip().lower()
            if not name and addr:
                name = addr.split("@", 1)[0]
            if not name or name.lower() in seen_names:
                continue
            # Skip conference rooms / declined attendees
            if att.get("type") == "resource":
                continue
            status = (att.get("status") or {}).get("response") if isinstance(att.get("status"), dict) else ""
            if status == "declined":
                continue
            seen_names.add(name.lower())
            attendees.append(
                {
                    "name": name,
                    "email": addr,
                    "organizer": bool(addr and addr == org_email),
                }
            )

        minutes_until = int(round((s_dt - now).total_seconds() / 60.0))
        is_now = s_dt <= now < e_dt
        loc = (ev.get("location") or {}).get("displayName") if isinstance(ev.get("location"), dict) else ""
        events.append(
            {
                "id": str(ev.get("id") or "")[:96],
                "title": str(ev.get("subject") or "Untitled Meeting").strip(),
                "start": s_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": e_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "location": str(loc or "").strip(),
                "conference_url": _extract_join_url(ev),
                "attendees": attendees[:20],
                "attendee_count": len(attendees),
                "is_now": is_now,
                "minutes_until": minutes_until,
            }
        )
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch upcoming Outlook calendar events (read-only)")
    parser.add_argument("--hours", type=int, default=36)
    args = parser.parse_args()
    try:
        events = fetch_events(hours=args.hours)
    except Exception as exc:
        print(json.dumps({"events": [], "error": str(exc)}))
        return 1
    print(json.dumps({"events": events}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
