"""Local speech-to-text transcription wrapper for the meeting-mode brain."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal

from ..audio import local_speech
from ..audio.stt import make_stt
from ..config import Config
from .audio import TARGET_RATE, Chunk
from .config import validate_stt_spec


@dataclass(frozen=True)
class Segment:
    t: float
    source: Literal["me", "room"]
    text: str
    ptt: bool = False
    speaker: str | None = None


class Transcriber:
    """Wraps `freefall.audio.stt.make_stt` restricted strictly to local/fake STT specs."""

    def __init__(self, stt_spec: str, base_config: Config | None = None):
        self.spec = validate_stt_spec(stt_spec)
        cfg = base_config if base_config is not None else Config()
        self._stt = make_stt(self.spec, cfg)

    @property
    def name(self) -> str:
        return getattr(self._stt, "name", self.spec)

    def preload(self) -> None:
        """Warm up an on-device ONNX STT model in the background so the first chunk is fast."""
        if local_speech.is_local(self.spec) and local_speech.installed(self.spec):
            local_speech.preload(self.spec)

    async def transcribe_async(self, chunk: Chunk) -> Segment | None:
        if not chunk.pcm16_mono_16k:
            return None
        text = (await self._stt.transcribe(chunk.pcm16_mono_16k, TARGET_RATE) or "").strip()
        if not text:
            return None
        return Segment(t=chunk.t_start, source=chunk.source, text=text, ptt=chunk.ptt)

    def transcribe(self, chunk: Chunk) -> Segment | None:
        """Synchronously transcribe one 16 kHz mono PCM16 chunk, returning None if empty."""
        return asyncio.run(self.transcribe_async(chunk))
