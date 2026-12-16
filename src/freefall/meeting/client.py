"""Thin laptop client for meeting mode.

Captures local audio chunks, streams them only to the configured brain server
through the egress guard, opens the live approval panel in the browser once,
and polls for approved email drafts to open locally as unsent compose windows.
Never injects mouse or keyboard input (`MeetingLock` active for the whole run).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

from ..safety.meeting_lock import MeetingLock
from .audio import AudioSource, Chunk, make_audio_source
from .config import MIN_TOKEN_LEN, MeetingConfig
from .egress import EgressRefused, guarded_client, normalize_origin

log = logging.getLogger(__name__)

MAX_CHUNK_AGE_S = 120.0
DEFAULT_POLL_INTERVAL_S = 3.0
RETRY_BACKOFFS = (0.2, 0.5, 1.0)


def default_open_draft(path: Path) -> None:
    """Open an unsent `.eml` draft locally via OS Launch Services (never transmits mail)."""
    cmd = ["open", str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)]
    subprocess.run(cmd, shell=False, check=True, timeout=15)


class MeetingClient:
    """Laptop audio streamer + local email draft opener."""

    def __init__(
        self,
        config: MeetingConfig,
        *,
        token: str,
        audio_source: AudioSource | None = None,
        open_panel: bool = True,
        panel_opener: Callable[[str], Any] | None = None,
        draft_opener: Callable[[Path], None] | None = None,
        draft_dir: str | Path | None = None,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    ):
        if not (config.server or "").strip():
            raise ValueError("meeting client requires --server / meeting.server URL")
        normalize_origin(config.server)
        if not isinstance(token, str) or len(token) < MIN_TOKEN_LEN or not token.strip():
            raise ValueError(f"meeting client token must be at least {MIN_TOKEN_LEN} characters")

        self.config = config
        self.server_url = config.server.rstrip("/")
        self.token = token
        self._audio_source = audio_source
        self.open_panel = open_panel
        self._panel_opener = panel_opener or webbrowser.open
        self._draft_opener = draft_opener or default_open_draft
        self.draft_dir = Path(draft_dir).expanduser() if draft_dir else Path.home() / ".freefall" / "meeting-drafts"
        self.poll_interval_s = float(poll_interval_s)

        self._stop_event = threading.Event()
        self._opened_ids: set[int] = set()
        self._opened_lock = threading.Lock()
        self.chunks_sent = 0
        self.chunks_dropped = 0

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _post_chunk(self, client: httpx.Client, chunk: Chunk, captured_mono: float) -> bool:
        if time.monotonic() - captured_mono > MAX_CHUNK_AGE_S:
            self.chunks_dropped += 1
            return False

        url = f"{self.server_url}/audio?source={chunk.source}&t={chunk.t_start:.3f}&ptt={1 if chunk.ptt else 0}"
        headers = {**self._auth_headers(), "Content-Type": "application/octet-stream"}

        for attempt in range(len(RETRY_BACKOFFS) + 1):
            if time.monotonic() - captured_mono > MAX_CHUNK_AGE_S:
                self.chunks_dropped += 1
                return False
            try:
                resp = client.post(url, headers=headers, content=chunk.pcm16_mono_16k)
                if 200 <= resp.status_code < 300:
                    self.chunks_sent += 1
                    return True
                if resp.status_code < 500:
                    log.warning("brain rejected audio chunk (HTTP %s): %s", resp.status_code, resp.text[:200])
                    return False
            except EgressRefused:
                raise
            except httpx.TransportError as exc:
                log.warning("audio chunk post failed (attempt %d): %s", attempt + 1, exc)
            if attempt < len(RETRY_BACKOFFS):
                time.sleep(RETRY_BACKOFFS[attempt])
        self.chunks_dropped += 1
        return False

    def poll_approved_emails_once(self, client: httpx.Client | None = None) -> list[int]:
        """Fetch `/actions`, open any approved email drafts locally, and POST `/actions/<id>/done`."""
        opened_now: list[int] = []
        close_after = client is None
        http = client or guarded_client([self.server_url], timeout=30.0)
        try:
            resp = http.get(f"{self.server_url}/actions", headers=self._auth_headers())
            if resp.status_code != 200:
                return opened_now
            actions = resp.json().get("actions") or []
            for act in actions:
                if act.get("kind") != "email" or act.get("state") != "approved":
                    continue
                aid = int(act["id"])
                with self._opened_lock:
                    if aid in self._opened_ids:
                        continue
                    self._opened_ids.add(aid)
                draft_resp = http.get(f"{self.server_url}/actions/{aid}/draft", headers=self._auth_headers())
                if draft_resp.status_code != 200:
                    with self._opened_lock:
                        self._opened_ids.discard(aid)
                    continue
                self.draft_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(self.draft_dir, 0o700)
                draft_path = self.draft_dir / f"email-{aid}.eml"
                fd = os.open(draft_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(draft_resp.content)
                os.chmod(draft_path, 0o600)
                try:
                    self._draft_opener(draft_path)
                except Exception as exc:
                    log.warning("failed to open email draft #%d locally: %s", aid, exc)
                    with self._opened_lock:
                        self._opened_ids.discard(aid)
                    continue
                done_resp = http.post(f"{self.server_url}/actions/{aid}/done", headers=self._auth_headers())
                if done_resp.status_code == 200:
                    opened_now.append(aid)
        except EgressRefused:
            raise
        except Exception as exc:
            log.warning("email draft poll failed: %s", exc)
        finally:
            if close_after:
                http.close()
        return opened_now

    def _poll_loop(self) -> None:
        with guarded_client([self.server_url], timeout=30.0) as poll_http:
            while not self._stop_event.wait(timeout=self.poll_interval_s):
                self.poll_approved_emails_once(poll_http)

    def _wait_server_idle(self, client: httpx.Client, timeout: float = 30.0) -> bool:
        try:
            client.post(f"{self.server_url}/flush", headers=self._auth_headers())
        except Exception as exc:
            log.warning("flush request failed: %s", exc)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.poll_approved_emails_once(client)
            try:
                resp = client.get(f"{self.server_url}/health", headers=self._auth_headers())
                if resp.status_code == 200 and resp.json().get("idle") is True:
                    self.poll_approved_emails_once(client)
                    return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def stop(self) -> None:
        self._stop_event.set()
        if self._audio_source is not None:
            self._audio_source.close()

    def run(self, *, once: bool = False, idle_timeout_s: float = 30.0) -> int:
        """Run the meeting client until interrupted or (with `once=True`) until the brain is idle."""
        with MeetingLock.held():
            if self.open_panel:
                panel_url = f"{self.server_url}/panel?token={quote(self.token, safe='')}"
                try:
                    self._panel_opener(panel_url)
                except Exception as exc:
                    log.warning("could not open approval panel in browser: %s", exc)

            source = self._audio_source or make_audio_source(
                self.config.audio, chunk_seconds=float(self.config.chunk_seconds)
            )
            poll_thread = threading.Thread(target=self._poll_loop, name="meeting-email-poll", daemon=True)
            if not once:
                poll_thread.start()

            try:
                with guarded_client([self.server_url], timeout=30.0) as http, source:
                    for chunk in source.iter_chunks():
                        if self._stop_event.is_set():
                            break
                        self._post_chunk(http, chunk, time.monotonic())
                    if once:
                        self._wait_server_idle(http, timeout=idle_timeout_s)
            finally:
                self._stop_event.set()
                if not once:
                    poll_thread.join(timeout=2.0)
        return 0
