"""Shared synthetic fixtures for meeting-mode acceptance tests."""

from __future__ import annotations

import json
import struct
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import pytest

from freefall.safety.meeting_lock import MeetingLock

VALID_TOKEN = "meeting-test-token-0123456789abcdefghijklmnopqrstuvwxyz"


@pytest.fixture(autouse=True)
def _reset_meeting_lock():
    """Ensure every test starts and ends with MeetingLock released."""
    MeetingLock.reset()
    yield
    MeetingLock.reset()


def write_synthetic_wav(path: Path, *, duration_s: float = 1.0, rate: int = 16000) -> Path:
    """Create a tiny synthetic 16-bit mono PCM WAV file (silence/low tone)."""
    n_samples = int(duration_s * rate)
    pcm = struct.pack(f"<{n_samples}h", *([100, -100] * (n_samples // 2)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return path


class FakeOpenAIServer:
    """Loopback-only fake OpenAI `/v1/chat/completions` server for deterministic tests."""

    def __init__(self, responder: Callable[[dict[str, Any]], tuple[int, Any]]):
        self.responder = responder
        self.requests: list[dict[str, Any]] = []
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._httpd is not None
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> FakeOpenAIServer:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": "fake-local"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
                outer.requests.append(payload)
                status, result = outer.responder(payload)
                if isinstance(result, (dict, list)):
                    body = json.dumps(result).encode("utf-8")
                elif isinstance(result, str):
                    body = result.encode("utf-8")
                else:
                    body = bytes(result)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None


def chat_completion_reply(content: str) -> tuple[int, dict[str, Any]]:
    return 200, {"choices": [{"message": {"role": "assistant", "content": content}}]}


def slow_chat_responder(delay_s: float, content: str):
    def _respond(_payload: dict[str, Any]):
        time.sleep(delay_s)
        return chat_completion_reply(content)

    return _respond
