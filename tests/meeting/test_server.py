"""AT9: brain server bind validation, bearer auth, short token refusal, and panel cookie CSRF."""

from __future__ import annotations

import httpx
import pytest

from freefall.meeting.config import MeetingConfig
from freefall.meeting.server import MAX_AUDIO_BYTES, MeetingServer, validate_bind_host

from .conftest import VALID_TOKEN


@pytest.mark.parametrize("bad_host", ["0.0.0.0", "::", "192.168.1.5", "10.0.0.5", "example.com", "localhost", ""])
def test_at9_bind_host_refuses_unsafe_hosts(bad_host):
    with pytest.raises(ValueError):
        validate_bind_host(bad_host)


@pytest.mark.parametrize("good_host", ["127.0.0.1", "::1", "100.91.1.5", "100.123.110.22", "fd7a:115c:a1e0::1"])
def test_at9_bind_host_accepts_loopback_and_tailscale(good_host):
    assert validate_bind_host(good_host)


def test_at9_short_token_refused_at_start(tmp_path):
    cfg = MeetingConfig(host="127.0.0.1", port=0, stt="fake:ok", notes_dir=str(tmp_path / "m"))
    with pytest.raises(ValueError, match="32"):
        MeetingServer(cfg, token="too-short-token")


def test_at9_auth_cookie_and_csrf_enforcement(tmp_path):
    cfg = MeetingConfig(host="127.0.0.1", port=0, stt="fake:ok", notes_dir=str(tmp_path / "m"))
    with MeetingServer(cfg, token=VALID_TOKEN) as srv:
        item = srv.brain.queue.propose("coding", "Cleanup tests", "Tidy up fixtures")
        with httpx.Client(trust_env=False, follow_redirects=False) as http:
            # No token -> 401
            assert http.get(f"{srv.base_url}/health").status_code == 401
            assert http.get(f"{srv.base_url}/actions").status_code == 401
            assert http.post(f"{srv.base_url}/actions/{item.id}/reject").status_code == 401

            # Wrong token -> 401
            bad_h = {"Authorization": "Bearer wrong-token-01234567890123456789012345"}
            assert http.get(f"{srv.base_url}/health", headers=bad_h).status_code == 401
            assert http.get(f"{srv.base_url}/panel?token=wrong").status_code == 401

            # Valid bearer works
            ok_h = {"Authorization": f"Bearer {VALID_TOKEN}"}
            assert http.get(f"{srv.base_url}/health", headers=ok_h).status_code == 200

            # Audio > 2 MB -> 413
            oversized = b"\x00" * (MAX_AUDIO_BYTES + 1)
            r_big = http.post(f"{srv.base_url}/audio?source=me&t=0", headers=ok_h, content=oversized)
            assert r_big.status_code == 413

            # Panel bootstrap sets HttpOnly, SameSite=Strict cookie and redirects to /panel
            r_boot = http.get(f"{srv.base_url}/panel?token={VALID_TOKEN}")
            assert r_boot.status_code == 302
            assert r_boot.headers["location"] == "/panel"
            set_cookie = r_boot.headers.get("set-cookie", "")
            assert "HttpOnly" in set_cookie
            assert "SameSite=Strict" in set_cookie

            # Follow with cookie: GET /panel succeeds
            assert http.get(f"{srv.base_url}/panel").status_code == 200

            # Cookie POST without X-Freefall-Panel -> 403
            r_csrf = http.post(f"{srv.base_url}/actions/{item.id}/reject")
            assert r_csrf.status_code == 403

            # Cookie POST with X-Freefall-Panel: 1 -> 200
            r_ok = http.post(f"{srv.base_url}/actions/{item.id}/reject", headers={"X-Freefall-Panel": "1"})
            assert r_ok.status_code == 200
            assert r_ok.json()["action"]["state"] == "rejected"


def test_at9_serve_sigterm_exits_cleanly(tmp_path):
    import os
    import signal
    import subprocess
    import sys
    import time

    env = {**os.environ, "FREEFALL_MEETING_TOKEN": VALID_TOKEN}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "freefall.cli",
            "meeting",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--stt",
            "fake:ok",
            "--notes-dir",
            str(tmp_path / "m"),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert "meeting brain listening on" in line
        time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=5.0)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
