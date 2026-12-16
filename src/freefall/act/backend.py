"""Choose the OS input backend: dry-run records events, live posts them."""

from __future__ import annotations

import sys

from ..safety.meeting_lock import REFUSAL_MESSAGE as MEETING_REFUSAL, MeetingLock
from .quartz import DryRunBackend


def live_backend():
    if MeetingLock.active():
        raise RuntimeError(MEETING_REFUSAL)
    if sys.platform == "win32":
        from .windows import WindowsBackend

        return WindowsBackend()
    from .quartz import QuartzBackend

    return QuartzBackend()


def make_input_backend(live: bool):
    if live and MeetingLock.active():
        raise RuntimeError(MEETING_REFUSAL)
    return live_backend() if live else DryRunBackend()
