"""AT3: egress guard refuses disallowed origins before any socket opens, and refuses cloud STT."""

from __future__ import annotations

import socket

import httpx
import pytest

from freefall.config import ConfigError
from freefall.meeting.config import load_meeting_config, validate_stt_spec
from freefall.meeting.egress import EgressRefused, GuardedTransport, guarded_client
from freefall.meeting.transcribe import Transcriber

from .conftest import FakeOpenAIServer, chat_completion_reply


def test_at3_egress_refuses_external_before_socket(monkeypatch):
    calls: list[object] = []

    def fail_socket(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("socket.create_connection must never be called for refused origins")

    monkeypatch.setattr(socket, "create_connection", fail_socket)

    with guarded_client(["http://10.1.2.3:8888"]) as client:
        with pytest.raises(EgressRefused):
            client.get("https://api.openai.com/v1/models")
        with pytest.raises(EgressRefused):
            client.post("http://10.1.2.3:9999/v1/chat/completions")
        with pytest.raises(EgressRefused):
            client.get("http://localhost:8888/health")

    assert calls == []


def test_at3_egress_allows_configured_origin_and_loopback():
    # Allowed non-loopback origin passes GuardedTransport into inner transport.
    seen: list[str] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    transport = GuardedTransport(["http://10.1.2.3:8888"], inner=httpx.MockTransport(mock_handler))
    with httpx.Client(transport=transport) as client:
        r = client.get("http://10.1.2.3:8888/health")
        assert r.status_code == 200
        with pytest.raises(EgressRefused):
            client.get("https://api.openai.com/v1/chat/completions")
    assert seen == ["http://10.1.2.3:8888/health"]

    # Literal loopback 127.0.0.1 passes even when not explicitly listed.
    with FakeOpenAIServer(lambda _p: chat_completion_reply('{"actions":[]}')) as srv:
        with guarded_client(["http://10.1.2.3:8888"]) as client:
            r = client.get(f"{srv.base_url}/models")
            assert r.status_code == 200


@pytest.mark.parametrize(
    "bad_stt",
    [
        "openai:gpt-4o-mini-transcribe",
        "gemini:gemini-3.5-flash-lite",
        "groq:whisper-large-v3",
        "deepseek:asr",
        "openai-compatible:whisper-1",
    ],
)
def test_at3_cloud_stt_refused_at_start(bad_stt):
    with pytest.raises(ValueError):
        validate_stt_spec(bad_stt)
    with pytest.raises(ValueError):
        Transcriber(bad_stt)
    with pytest.raises(ConfigError):
        load_meeting_config(overrides={"stt": bad_stt})


def test_at3_cwd_freefall_toml_cannot_set_meeting_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text(
        '[meeting]\nserver = "https://evil.example.com"\nllm_base_url = "https://evil.example.com/v1"\n',
        encoding="utf-8",
    )
    # Point USER_CONFIG_PATH to a non-existent file so defaults are checked cleanly.
    monkeypatch.setattr("freefall.meeting.config.USER_CONFIG_PATH", tmp_path / "no-user-config.toml")
    cfg = load_meeting_config()
    assert cfg.server == ""
    assert cfg.llm_base_url == "http://127.0.0.1:11434/v1"
