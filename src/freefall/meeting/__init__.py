"""Meeting mode: two-machine quiet meeting assistant (laptop client + brain server).

This package never injects OS input and never imports `freefall.act`,
`freefall.point`, or `freefall.brain.loop`.
"""

from __future__ import annotations

from .config import MeetingConfig, load_meeting_config, validate_stt_spec
from .egress import EgressRefused, async_guarded_client, guarded_client

__all__ = [
    "EgressRefused",
    "MeetingConfig",
    "async_guarded_client",
    "guarded_client",
    "load_meeting_config",
    "validate_stt_spec",
]
