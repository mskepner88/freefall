"""Thin laptop client for meeting mode.

Captures local audio chunks, streams them only to the configured brain server
through the egress guard, opens the live approval panel in the browser once,
and polls for approved email drafts to open locally as unsent compose windows.
Never injects mouse or keyboard input (`MeetingLock` active for the whole run).
"""

from __future__ import annotations

import logging
import os
import select
import socket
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
from .audio import AudioSource, Chunk, PushToTalkState, make_audio_source, pcm16_rms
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


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def build_ssh_tunnel_argv(ssh_host: str, local_port: int, remote_port: int) -> list[str]:
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-N",
        "-L",
        f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
        ssh_host,
    ]


class SSHTunnel:
    """Manages an encrypted `ssh -N -L` loopback tunnel to a remote brain host."""

    def __init__(self, ssh_host: str, *, remote_port: int = 8790, local_port: int = 0, connect_timeout_s: float = 8.0):
        if not (ssh_host or "").strip():
            raise ValueError("ssh_host cannot be empty")
        self.ssh_host = ssh_host.strip()
        self.remote_port = int(remote_port)
        self.local_port = int(local_port) if local_port > 0 else _pick_free_loopback_port()
        self.connect_timeout_s = float(connect_timeout_s)
        self._proc: subprocess.Popen[bytes] | None = None

    @property
    def server_url(self) -> str:
        return f"http://127.0.0.1:{self.local_port}"

    def start(self) -> str:
        argv = build_ssh_tunnel_argv(self.ssh_host, self.local_port, self.remote_port)
        self._proc = subprocess.Popen(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + self.connect_timeout_s
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                err = (self._proc.stderr.read().decode("utf-8", errors="replace") if self._proc.stderr else "").strip()
                raise RuntimeError(f"SSH tunnel to {self.ssh_host} exited early: {err or self._proc.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", self.local_port), timeout=0.25):
                    return self.server_url
            except OSError:
                time.sleep(0.1)
        self.close()
        raise RuntimeError(f"timed out waiting for SSH tunnel to {self.ssh_host} on 127.0.0.1:{self.local_port}")

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
        finally:
            self._proc = None

    def __enter__(self) -> SSHTunnel:
        self.start()
        return self

    def __exit__(self, *args) -> None:
        self.close()


class TerminalPTTListener:
    """Optional terminal key listener (Space/p toggles PTT, q quits). Needs no macOS Input Monitoring."""

    def __init__(self, ptt_state: PushToTalkState, *, on_quit: Callable[[], None] | None = None):
        self.ptt_state = ptt_state
        self._on_quit = on_quit
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._saved_termios: Any = None
        self._fd: int | None = None

    def start(self) -> bool:
        if sys.platform == "win32" or not sys.stdin.isatty():
            return False
        try:
            import termios
            import tty

            self._fd = sys.stdin.fileno()
            self._saved_termios = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
        except Exception:
            self._fd = None
            self._saved_termios = None
            return False

        print("[meeting] Silent PTT ready: press Space or 'p' to toggle owner command mode, 'q' to quit.", flush=True)
        self._thread = threading.Thread(target=self._loop, name="meeting-ptt", daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        assert self._fd is not None
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([self._fd], [], [], 0.2)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                ch = os.read(self._fd, 1).decode("utf-8", errors="ignore")
            except OSError:
                return
            if ch in (" ", "p", "P"):
                now = self.ptt_state.toggle()
                label = "ON (next mic chunk is an owner command)" if now else "OFF"
                print(f"[meeting] PTT {label}", flush=True)
            elif ch in ("q", "Q"):
                if self._on_quit is not None:
                    self._on_quit()
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._fd is not None and self._saved_termios is not None:
            try:
                import termios

                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved_termios)
            except Exception:
                pass
            self._fd = None
            self._saved_termios = None

    def __enter__(self) -> TerminalPTTListener:
        self.start()
        return self

    def __exit__(self, *args) -> None:
        self.stop()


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
        silence_rms: float | None = None,
        ptt_state: PushToTalkState | None = None,
        enable_terminal_ptt: bool = False,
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
        self.silence_rms = float(config.silence_rms if silence_rms is None else silence_rms)
        self.ptt_state = ptt_state or PushToTalkState()
        self.enable_terminal_ptt = bool(enable_terminal_ptt)

        self._stop_event = threading.Event()
        self._opened_ids: set[int] = set()
        self._opened_lock = threading.Lock()
        self.chunks_sent = 0
        self.chunks_dropped = 0
        self.chunks_silent_skipped = 0

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _post_chunk(self, client: httpx.Client, chunk: Chunk, captured_mono: float) -> bool:
        if time.monotonic() - captured_mono > MAX_CHUNK_AGE_S:
            self.chunks_dropped += 1
            return False
        if self.silence_rms > 0 and not chunk.ptt and pcm16_rms(chunk.pcm16_mono_16k) < self.silence_rms:
            self.chunks_silent_skipped += 1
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
                self.config.audio,
                chunk_seconds=float(self.config.chunk_seconds),
                ptt_state=self.ptt_state,
            )
            poll_thread = threading.Thread(target=self._poll_loop, name="meeting-email-poll", daemon=True)
            if not once:
                poll_thread.start()
            ptt_listener = TerminalPTTListener(self.ptt_state, on_quit=self.stop) if self.enable_terminal_ptt else None
            if ptt_listener is not None:
                ptt_listener.start()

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
                if ptt_listener is not None:
                    ptt_listener.stop()
                if not once:
                    poll_thread.join(timeout=2.0)
        return 0
