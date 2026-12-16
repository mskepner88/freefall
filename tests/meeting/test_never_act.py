"""AT4: meeting mode never acts (static import scan + runtime MeetingLock enforcement)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

from freefall.act.backend import make_input_backend
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.safety.meeting_lock import REFUSAL_MESSAGE, MeetingLock
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame

FORBIDDEN_IMPORTS = ("freefall.act", "freefall.point", "freefall.brain.loop")


def test_at4a_static_scan_meeting_package_imports():
    meeting_dir = Path(__file__).resolve().parents[2] / "src" / "freefall" / "meeting"
    py_files = sorted(meeting_dir.rglob("*.py"))
    assert py_files, "expected src/freefall/meeting/*.py files"

    offenders: list[str] = []
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in FORBIDDEN_IMPORTS:
                        if alias.name == bad or alias.name.startswith(bad + "."):
                            offenders.append(f"{py_file.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                # Resolve relative imports from freefall.meeting -> freefall.<mod>
                if node.level == 2:
                    full = f"freefall.{mod}" if mod else "freefall"
                elif node.level == 1:
                    full = f"freefall.meeting.{mod}" if mod else "freefall.meeting"
                else:
                    full = mod
                for bad in FORBIDDEN_IMPORTS:
                    if full == bad or full.startswith(bad + "."):
                        offenders.append(f"{py_file.name}: from {full} import ...")
                if full == "freefall":
                    for alias in node.names:
                        if alias.name in ("act", "point"):
                            offenders.append(f"{py_file.name}: from freefall import {alias.name}")
                if full == "freefall.brain":
                    for alias in node.names:
                        if alias.name == "loop":
                            offenders.append(f"{py_file.name}: from freefall.brain import loop")
    assert offenders == []


def test_at4bcde_meeting_lock_blocks_executor_backend_and_session():
    backend = DryRunBackend()
    executor = Executor(backend, SessionClock(), live=False)
    frame = Frame(
        jpeg=b"",
        width=1280,
        height=800,
        t=0.0,
        display=DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=1280.0, height_pt=800.0, scale=2.0),
    )
    click_cmd = parse_line("click 100 200")
    type_cmd = parse_line('type "hello"')
    assert isinstance(click_cmd, Command)
    assert isinstance(type_cmd, Command)

    MeetingLock.activate()
    try:
        # (b) Executor refuses click and type, zero calls to backend.
        res_click = asyncio.run(executor.execute(click_cmd, frame=frame))
        res_type = asyncio.run(executor.execute(type_cmd, frame=frame))
        assert res_click.error == REFUSAL_MESSAGE
        assert res_type.error == REFUSAL_MESSAGE
        assert res_click.injected is False
        assert res_type.injected is False
        assert backend.posted == []

        # (c) make_input_backend(live=True) raises RuntimeError.
        with pytest.raises(RuntimeError, match="meeting mode never acts"):
            make_input_backend(live=True)

        # (d) Session refuses drive and background modes.
        async def _check_session():
            sent: list[str] = []

            class DummyWS:
                async def send(self, msg):
                    sent.append(msg)

            sess = Session(Config(), DummyWS())
            sess.owner = True
            with pytest.raises(ValueError, match="meeting mode never acts"):
                await sess.create({"modes": ["dry-run", "drive", "background"], "mode": "drive", "drive_consent": True})
            with pytest.raises(ValueError, match="meeting mode never acts"):
                await sess.create({"modes": ["dry-run", "drive", "background"], "mode": "background"})
            # dry-run still works cleanly.
            await sess.create({"modes": ["dry-run", "drive", "background"], "mode": "dry-run"})
            with pytest.raises(ValueError, match="meeting mode never acts"):
                sess.validate_mode("drive")
            with pytest.raises(ValueError, match="meeting mode never acts"):
                sess.validate_mode("background")

        asyncio.run(_check_session())
    finally:
        MeetingLock.release()

    # (e) After release, Executor works as before.
    assert not MeetingLock.active()
    res_after_click = asyncio.run(executor.execute(click_cmd, frame=frame))
    res_after_type = asyncio.run(executor.execute(type_cmd, frame=frame))
    assert res_after_click.error is None
    assert res_after_type.error is None
    assert len(backend.posted) > 0
