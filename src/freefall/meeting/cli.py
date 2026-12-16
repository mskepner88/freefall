"""CLI subcommands for `freefall meeting` (`serve`, `client`, `check`, `start`)."""

from __future__ import annotations

import asyncio
import secrets
import signal
import sys
import threading

import httpx

from ..audio.stt import LOCAL_VENDOR, probe_local
from ..config import Config, ConfigError, split_spec
from ..safety.meeting_lock import MeetingLock
from .client import MeetingClient, SSHTunnel
from .config import MeetingConfig, load_meeting_config
from .egress import EgressRefused, guarded_client, is_literal_loopback, normalize_origin
from .server import MeetingServer, validate_bind_host


def add_meeting_parser(subparsers) -> None:
    m = subparsers.add_parser("meeting", help="quiet meeting assistant (never acts)")
    msub = m.add_subparsers(dest="meeting_cmd", required=True)

    # freefall meeting serve
    sv = msub.add_parser("serve", help="run the meeting-mode brain server (Mac Studio)")
    sv.add_argument("--config", help="explicit user TOML config path")
    sv.add_argument("--host", help="literal Tailscale or loopback IP to bind")
    sv.add_argument("--port", type=int, help="TCP port (default 8790)")
    sv.add_argument("--stt", help="local speech-to-text spec (default whisper-local)")
    sv.add_argument("--llm-url", dest="llm_base_url", help="local OpenAI-compatible LLM base URL")
    sv.add_argument("--llm-model", help="model name for action extraction")
    sv.add_argument("--reasoning-effort", help="reasoning_effort sent to local LLM (default: none)")
    sv.add_argument("--reviewer-model", help="optional small local safety reviewer model")
    sv.add_argument("--notes-dir", help="folder for meeting notes (default ~/FreefallMeetings)")
    sv.add_argument("--coding-cli", choices=["claude", "codex", "cursor-agent"], help="coding CLI for coding actions")
    sv.add_argument("--coding-repo", help="local git repo clone for coding worktrees")
    sv.add_argument("--auto-start-coding", action="store_true", default=None, help="auto-start non-escalated coding")
    sv.add_argument(
        "--speaker-id", action="store_true", default=None, help="enable local ONNX Room speaker voiceprints"
    )
    sv.add_argument(
        "--voices-path", help="path to persistent speaker voiceprints JSON (default ~/.config/freefall/voices.json)"
    )
    sv.add_argument("--factcheck", action="store_true", default=None, help="enable real-time local fact checking")
    sv.add_argument(
        "--polish", action="store_true", default=None, help="enable Wispr-Flow-style live transcript cleanup"
    )
    sv.add_argument("--vocabulary-path", help="path to glossary file of domain terms/names for STT & polish")
    sv.add_argument("--llm-key-env", help="env var name holding optional LLM API key (e.g. CEREBRAS_API_KEY)")
    sv.add_argument(
        "--coach-mode",
        choices=["off", "fact", "ask", "serious", "funny", "story"],
        help="initial Cue-style earpiece coach mode (default off)",
    )
    sv.add_argument(
        "--calendar-command",
        nargs="+",
        help="read-only helper command printing upcoming calendar events JSON",
    )
    sv.add_argument("--jira-project", help="default Jira project key, e.g. H5")
    sv.add_argument(
        "--jira-command",
        nargs="+",
        help="argv template executed on Jira approval (placeholders: {project}, {title}, {details})",
    )
    sv.add_argument("--extract-every", dest="extract_every_seconds", type=int, help="extraction cadence in seconds")
    sv.set_defaults(func=cmd_meeting_serve)

    # freefall meeting client
    cl = msub.add_parser("client", help="run the thin laptop audio client (MacBook)")
    cl.add_argument("--config", help="explicit user TOML config path")
    cl.add_argument("--server", help="brain URL over Tailscale, e.g. http://100.91.1.5:8790")
    cl.add_argument("--ssh", dest="ssh_host", help="SSH host for automatic loopback tunnel, e.g. mskepner@100.91.1.5")
    cl.add_argument("--ssh-remote-port", type=int, help="remote brain loopback port on --ssh host (default 8790)")
    cl.add_argument("--audio", help="audio source: mac | mic | blackhole | fake:<a.wav>[,<b.wav>]")
    cl.add_argument("--chunk-seconds", type=int, help="audio chunk size in seconds (default 10)")
    cl.add_argument("--silence-rms", type=float, help="skip non-PTT chunks quieter than this RMS (0 = disable)")
    cl.add_argument("--ptt", action="store_true", help="enable terminal Space/p push-to-talk toggle")
    cl.add_argument("--no-panel", action="store_true", help="do not open the live approval panel in the browser")
    cl.add_argument("--once", action="store_true", help="send all WAV chunks, wait until brain is idle, and exit")
    cl.set_defaults(func=cmd_meeting_client)

    # freefall meeting check
    ck = msub.add_parser("check", help="print what leaves this machine and probe configured endpoints")
    ck.add_argument("--config", help="explicit user TOML config path")
    ck.add_argument("--server", help="brain URL to probe (laptop)")
    ck.add_argument("--stt", help="STT spec to check (brain)")
    ck.add_argument("--llm-url", dest="llm_base_url", help="LLM base URL to probe (brain)")
    ck.set_defaults(func=cmd_meeting_check)

    # freefall meeting start (single-machine mode)
    st = msub.add_parser("start", help="run brain on 127.0.0.1 and client in one process (solo/tests)")
    st.add_argument("--config", help="explicit user TOML config path")
    st.add_argument("--port", type=int, default=0, help="loopback port (0 = ephemeral)")
    st.add_argument("--audio", help="audio source: mac | mic | blackhole | fake:<a.wav>[,<b.wav>]")
    st.add_argument("--stt", help="local speech-to-text spec (default whisper-local)")
    st.add_argument("--llm-url", dest="llm_base_url", help="local OpenAI-compatible LLM base URL")
    st.add_argument("--llm-model", help="model name for action extraction")
    st.add_argument("--reasoning-effort", help="reasoning_effort sent to local LLM (default: none)")
    st.add_argument("--reviewer-model", help="optional small local safety reviewer model")
    st.add_argument("--notes-dir", help="folder for meeting notes")
    st.add_argument("--silence-rms", type=float, help="skip non-PTT chunks quieter than this RMS (0 = disable)")
    st.add_argument("--ptt", action="store_true", help="enable terminal Space/p push-to-talk toggle")
    st.add_argument("--no-panel", action="store_true", help="do not open the live approval panel in the browser")
    st.add_argument("--once", action="store_true", help="send all WAV chunks, wait until idle, and exit")
    st.set_defaults(func=cmd_meeting_start)


def _overrides_from_args(args, names: tuple[str, ...]) -> dict[str, object]:
    return {name: getattr(args, name, None) for name in names if getattr(args, name, None) is not None}


def _install_stop_handlers(stop_fn) -> None:
    if threading.current_thread() is not threading.main_thread():
        return
    stopping = threading.Event()

    def _handler(_signum, _frame):
        if stopping.is_set():
            return
        stopping.set()
        # Run shutdown off the main thread so HTTPServer.shutdown() never deadlocks serve_forever().
        threading.Thread(target=stop_fn, name="meeting-signal-stop", daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handler)
        except (OSError, ValueError):
            pass


def cmd_meeting_serve(args) -> int:
    overrides = _overrides_from_args(
        args,
        (
            "host",
            "port",
            "stt",
            "llm_base_url",
            "llm_model",
            "llm_key_env",
            "reasoning_effort",
            "reviewer_model",
            "notes_dir",
            "coding_cli",
            "coding_repo",
            "auto_start_coding",
            "speaker_id",
            "voices_path",
            "factcheck",
            "polish",
            "vocabulary_path",
            "coach_mode",
            "calendar_command",
            "jira_project",
            "jira_command",
            "extract_every_seconds",
        ),
    )
    cfg = load_meeting_config(getattr(args, "config", None), overrides=overrides)
    try:
        validate_bind_host(cfg.host)
        token = cfg.resolve_token()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    server = MeetingServer(cfg, token=token)
    _install_stop_handlers(server.stop)
    print(
        f"meeting brain listening on {server.base_url} "
        f"(stt={cfg.stt}, llm={cfg.llm_base_url}, model={cfg.llm_model}, notes={server.brain.notes.session_dir})",
        flush=True,
    )
    try:
        server.start(background=False)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def cmd_meeting_client(args) -> int:
    overrides = _overrides_from_args(
        args,
        ("server", "ssh_host", "ssh_remote_port", "audio", "chunk_seconds", "silence_rms"),
    )
    cfg = load_meeting_config(getattr(args, "config", None), overrides=overrides)
    try:
        token = cfg.resolve_token()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    tunnel: SSHTunnel | None = None
    try:
        if cfg.ssh_host:
            tunnel = SSHTunnel(cfg.ssh_host, remote_port=cfg.ssh_remote_port)
            cfg.server = tunnel.start()
            print(
                f"[meeting] SSH tunnel active: {cfg.server} (remote {cfg.ssh_host}:127.0.0.1:{cfg.ssh_remote_port})",
                flush=True,
            )
        client = MeetingClient(
            cfg,
            token=token,
            open_panel=not getattr(args, "no_panel", False),
            enable_terminal_ptt=bool(getattr(args, "ptt", False)),
        )
    except (ValueError, RuntimeError) as exc:
        if tunnel is not None:
            tunnel.close()
        print(f"error: {exc}", file=sys.stderr)
        return 2

    _install_stop_handlers(client.stop)
    try:
        return client.run(once=bool(getattr(args, "once", False)))
    except KeyboardInterrupt:
        client.stop()
        return 0
    finally:
        if tunnel is not None:
            tunnel.close()


def _probe_http(url: str, *, allowed: list[str], headers: dict[str, str] | None = None) -> str:
    try:
        with guarded_client(allowed, timeout=2.0) as http:
            resp = http.get(url, headers=headers or {})
        return f"reachable (HTTP {resp.status_code})"
    except EgressRefused as exc:
        return f"REFUSED ({exc})"
    except httpx.TransportError as exc:
        return f"unreachable ({type(exc).__name__})"


def cmd_meeting_check(args) -> int:
    overrides = _overrides_from_args(args, ("server", "stt", "llm_base_url"))
    try:
        cfg = load_meeting_config(getattr(args, "config", None), overrides=overrides)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print("Freefall meeting mode check (never acts; mouse/keyboard locked while running)")
    print(f"  token env: ${cfg.token_env} ({'set, valid length' if _token_ok(cfg) else 'MISSING or < 32 chars'})")

    if cfg.server:
        try:
            scheme, host, port = normalize_origin(cfg.server)
            dest = f"{scheme}://{host}:{port}"
        except ValueError as exc:
            dest = f"INVALID ({exc})"
        print(f"  laptop egress: audio chunks -> {dest} ONLY")
        if not dest.startswith("INVALID"):
            headers = {"Authorization": f"Bearer {cfg.resolve_token()}"} if _token_ok(cfg) else {}
            status = _probe_http(f"{cfg.server.rstrip('/')}/health", allowed=[cfg.server], headers=headers)
            print(f"    brain /health: {status}")
    else:
        print("  laptop egress: (meeting.server not configured)")

    try:
        scheme, host, port = normalize_origin(cfg.llm_base_url)
        loc = "loopback (stays on this machine)" if is_literal_loopback(host) else "configured remote"
        print(f"  brain LLM egress: transcript text -> {scheme}://{host}:{port} ({loc})")
        llm_status = _probe_http(f"{cfg.llm_base_url.rstrip('/')}/models", allowed=[cfg.llm_base_url])
        print(f"    LLM /models: {llm_status}")
    except ValueError as exc:
        print(f"  brain LLM egress: INVALID ({exc})")

    vendor, _ = split_spec(cfg.stt)
    if vendor == LOCAL_VENDOR:
        base_cfg = Config()
        stt_url = base_cfg.base_url_unchecked(LOCAL_VENDOR)
        stt_status = asyncio.run(probe_local(stt_url, timeout_s=1.5))
        print(f"  brain STT: {cfg.stt} -> {stt_url} (loopback only): {stt_status}")
    else:
        print(f"  brain STT: {cfg.stt} (on-device / fake; zero network egress)")

    if cfg.host:
        try:
            validated = validate_bind_host(cfg.host)
            print(f"  brain bind host: {validated}:{cfg.port} (allowed)")
        except ValueError as exc:
            print(f"  brain bind host: REFUSED ({exc})")
    return 0


def _token_ok(cfg: MeetingConfig) -> bool:
    try:
        cfg.resolve_token()
        return True
    except ValueError:
        return False


def cmd_meeting_start(args) -> int:
    overrides = _overrides_from_args(
        args,
        ("audio", "stt", "llm_base_url", "llm_model", "reasoning_effort", "reviewer_model", "notes_dir", "silence_rms"),
    )
    overrides["host"] = "127.0.0.1"
    overrides["port"] = getattr(args, "port", 0)
    cfg = load_meeting_config(getattr(args, "config", None), overrides=overrides)
    try:
        token = cfg.resolve_token()
    except ValueError:
        # Single-machine solo/test mode: generate an ephemeral in-memory token.
        token = secrets.token_urlsafe(32)

    with MeetingLock.held():
        server = MeetingServer(cfg, token=token)
        server.start(background=True)
        try:
            cfg.server = server.base_url
            client = MeetingClient(
                cfg,
                token=token,
                open_panel=not getattr(args, "no_panel", False),
                enable_terminal_ptt=bool(getattr(args, "ptt", False)),
            )
            _install_stop_handlers(client.stop)
            return client.run(once=bool(getattr(args, "once", False)))
        except KeyboardInterrupt:
            return 0
        finally:
            server.stop()
