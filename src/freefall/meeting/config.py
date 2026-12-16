"""Configuration for meeting mode (`[meeting]` table in user config + FREEFALL_MEETING_* env).

A working-directory config (`./freefall.toml`) may never set any meeting key.
Shared tokens and API keys are referenced by environment variable name only,
never stored directly in config files.
"""

from __future__ import annotations

import json
import os
import shlex
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from ..config import ConfigError, split_spec

USER_CONFIG_PATH = Path.home() / ".config" / "freefall" / "config.toml"

ALLOWED_CODING_CLIS = frozenset({"claude", "codex", "cursor-agent"})
ALLOWED_ON_DEVICE_STT = frozenset({"whisper:small", "whisper:turbo", "parakeet:v3", "canary:180m-flash"})
MIN_TOKEN_LEN = 32


def validate_stt_spec(spec: str) -> str:
    """Validate that an STT spec stays local (or is the test fake).

    Allowed: `whisper-local[:model]`, `whisper:small`, `whisper:turbo`,
    `parakeet:v3`, `canary:180m-flash`, `fake:<text>`.
    Cloud speech-to-text specs (`openai:`, `gemini:`, `groq:`, `deepseek:`, etc.)
    are always refused.
    """
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("meeting stt spec cannot be empty")
    raw = spec.strip()
    vendor, rest = split_spec(raw)
    if vendor in ("whisper-local", "mlx-whisper"):
        return raw
    if vendor == "fake":
        return raw
    normalized = f"{vendor}:{rest}" if rest else vendor
    if normalized in ALLOWED_ON_DEVICE_STT:
        return normalized
    raise ValueError(
        f"refused stt spec {spec!r}: meeting mode only allows local speech-to-text "
        "(whisper-local[:model], whisper:small, whisper:turbo, parakeet:v3, canary:180m-flash) "
        "or fake:<text>"
    )


def validate_coding_cli(cli: str) -> str:
    value = (cli or "").strip().lower()
    if value not in ALLOWED_CODING_CLIS:
        raise ValueError(f"coding_cli must be one of {', '.join(sorted(ALLOWED_CODING_CLIS))}, got {cli!r}")
    return value


@dataclass
class MeetingConfig:
    # Brain: model & transcription
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str = "qwen3:30b"
    llm_key_env: str = ""
    reasoning_effort: str = "none"
    reviewer_model: str = ""
    stt: str = "whisper-local"

    # Brain: notes & extraction
    notes_dir: str = str(Path.home() / "FreefallMeetings")
    extract_every_seconds: int = 60
    context_minutes: int = 10
    wake_word: str = "freefall"
    speaker_id: bool = False
    voices_path: str = ""
    factcheck: bool = False
    polish: bool = False
    vocabulary_path: str = ""
    coach_mode: str = "off"
    calendar_command: list[str] = field(default_factory=list)

    # Brain: server bind
    host: str = ""
    port: int = 8790

    # Shared auth (env var name holding 32+ char token; never a literal token)
    token_env: str = "FREEFALL_MEETING_TOKEN"

    # Laptop: client settings
    server: str = ""
    ssh_host: str = ""
    ssh_remote_port: int = 8790
    audio: str = "mac"
    chunk_seconds: int = 10
    silence_rms: float = 50.0

    # Brain: dispatchers
    coding_cli: str = "claude"
    coding_repo: str = ""
    auto_start_coding: bool = False
    jira_command: list[str] = field(default_factory=list)
    jira_project: str = ""

    def resolved_notes_dir(self) -> Path:
        return Path(self.notes_dir).expanduser()

    def resolve_token(self) -> str:
        """Read the shared bearer token from `self.token_env` and verify length >= 32."""
        env_name = (self.token_env or "").strip()
        if not env_name:
            raise ValueError("token_env cannot be empty")
        token = os.environ.get(env_name, "")
        if len(token) < MIN_TOKEN_LEN or not token.strip():
            raise ValueError(
                f"meeting token in ${env_name} must be at least {MIN_TOKEN_LEN} characters; "
                f"generate one with: python3 -c 'import secrets; print(secrets.token_urlsafe(32))'"
            )
        return token

    def resolve_llm_key(self) -> str | None:
        env_name = (self.llm_key_env or "").strip()
        if not env_name:
            return None
        value = os.environ.get(env_name, "")
        return value or None


def _checked_value(key: str, current: Any, value: Any) -> Any:
    if isinstance(current, bool):
        if not isinstance(value, bool):
            raise ConfigError(f"meeting.{key} must be a boolean, got {value!r}")
        return value
    if isinstance(current, int):
        if not isinstance(value, int) or isinstance(value, bool):
            raise ConfigError(f"meeting.{key} must be an integer, got {value!r}")
        return value
    if isinstance(current, float):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ConfigError(f"meeting.{key} must be a number, got {value!r}")
        return float(value)
    if isinstance(current, str):
        if not isinstance(value, str):
            raise ConfigError(f"meeting.{key} must be a string, got {value!r}")
        return value
    if isinstance(current, list):
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ConfigError(f"meeting.{key} must be a list of strings, got {value!r}")
        return list(value)
    return value


def _coerce_env(current: Any, raw: str, env_name: str) -> Any:
    if isinstance(current, bool):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(current, int):
        try:
            return int(raw.strip())
        except ValueError:
            raise ConfigError(f"{env_name} must be an integer, got {raw!r}") from None
    if isinstance(current, float):
        try:
            return float(raw.strip())
        except ValueError:
            raise ConfigError(f"{env_name} must be a number, got {raw!r}") from None
    if isinstance(current, list):
        stripped = raw.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ConfigError(f"{env_name} is not valid JSON list: {exc}") from None
            if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
                raise ConfigError(f"{env_name} JSON value must be a list of strings")
            return parsed
        return shlex.split(stripped)
    return raw


def _apply_table(cfg: MeetingConfig, table: dict[str, Any]) -> None:
    valid_names = {f.name for f in fields(cfg)}
    for raw_key, value in table.items():
        key = str(raw_key).replace("-", "_")
        if key in {"token", "llm_key", "api_key"}:
            raise ConfigError(
                f"meeting.{key} is not allowed in config files; set token_env or llm_key_env to an env var name"
            )
        if key not in valid_names:
            raise ConfigError(f"unknown meeting config key {raw_key!r}")
        setattr(cfg, key, _checked_value(key, getattr(cfg, key), value))


def load_meeting_config(
    path: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> MeetingConfig:
    """Load MeetingConfig from user config `[meeting]` table, `FREEFALL_MEETING_*` env, and overrides.

    Never reads `./freefall.toml` from the current working directory.
    """
    cfg = MeetingConfig()
    cfg_path = Path(path).expanduser() if path is not None else USER_CONFIG_PATH
    if cfg_path.is_file():
        try:
            data = tomllib.loads(cfg_path.read_bytes().decode("utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot read config {cfg_path}: {exc}") from exc
        table = data.get("meeting")
        if table is not None:
            if not isinstance(table, dict):
                raise ConfigError(f"[meeting] in {cfg_path} must be a table")
            _apply_table(cfg, table)
    elif path is not None:
        raise ConfigError(f"cannot read config {cfg_path}: file not found")

    # Environment variables always override the config file.
    for f in fields(cfg):
        env_name = f"FREEFALL_MEETING_{f.name.upper()}"
        raw = os.environ.get(env_name)
        if raw is not None:
            setattr(cfg, f.name, _coerce_env(getattr(cfg, f.name), raw, env_name))

    # Explicit CLI overrides win last.
    if overrides:
        clean = {k: v for k, v in overrides.items() if v is not None}
        _apply_table(cfg, clean)

    # Validate invariants.
    try:
        cfg.stt = validate_stt_spec(cfg.stt)
        cfg.coding_cli = validate_coding_cli(cfg.coding_cli)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc

    if not 0 <= cfg.port <= 65535:
        raise ConfigError(f"meeting.port must be between 0 and 65535, got {cfg.port}")
    if cfg.extract_every_seconds < 1:
        raise ConfigError(f"meeting.extract_every_seconds must be >= 1, got {cfg.extract_every_seconds}")
    if cfg.context_minutes < 1:
        raise ConfigError(f"meeting.context_minutes must be >= 1, got {cfg.context_minutes}")
    if cfg.chunk_seconds < 1:
        raise ConfigError(f"meeting.chunk_seconds must be >= 1, got {cfg.chunk_seconds}")
    if cfg.silence_rms < 0:
        raise ConfigError(f"meeting.silence_rms must be >= 0, got {cfg.silence_rms}")
    if not 1 <= cfg.ssh_remote_port <= 65535:
        raise ConfigError(f"meeting.ssh_remote_port must be between 1 and 65535, got {cfg.ssh_remote_port}")
    if not cfg.notes_dir.strip():
        raise ConfigError("meeting.notes_dir cannot be empty")
    if not cfg.token_env.strip():
        raise ConfigError("meeting.token_env cannot be empty")
    return cfg
