"""Local speech-to-text transcription wrapper for the meeting-mode brain.

Supports Freefall's built-in on-device backends (`whisper-local`, `parakeet:v3`,
`whisper:turbo`, etc.), `fake:<text>` for tests, and on-device Apple Silicon
`mlx-whisper[:repo]` (default `mlx-community/whisper-large-v3-turbo`) with
dynamic `initial_prompt` vocabulary conditioning.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from typing import Literal

from ..audio import local_speech
from ..audio.stt import make_stt
from ..config import Config, split_spec
from .audio import TARGET_RATE, Chunk
from .config import validate_stt_spec

log = logging.getLogger(__name__)

DEFAULT_MLX_WHISPER_REPO = "mlx-community/whisper-large-v3-turbo"

_HALLUCINATION_PHRASES = frozenset(
    {
        "thank you.",
        "thank you",
        "thanks for watching.",
        "thanks for watching!",
        "thanks for watching",
        "subscribe",
        "you",
        "bye.",
        "bye",
        "...",
    }
)


@dataclass(frozen=True)
class Segment:
    t: float
    source: Literal["me", "room"]
    text: str
    ptt: bool = False
    speaker: str | None = None


class Transcriber:
    """Wraps local/on-device STT backends restricted strictly to local/fake specs."""

    def __init__(self, stt_spec: str, base_config: Config | None = None):
        self.spec = validate_stt_spec(stt_spec)
        vendor, rest = split_spec(self.spec)
        self._is_mlx = vendor == "mlx-whisper"
        self._mlx_repo = rest.strip() if (self._is_mlx and rest.strip()) else DEFAULT_MLX_WHISPER_REPO
        self._mlx_lock = threading.Lock()
        self._stt = None
        if not self._is_mlx:
            cfg = base_config if base_config is not None else Config()
            self._stt = make_stt(self.spec, cfg)

    @property
    def name(self) -> str:
        if self._is_mlx:
            return f"mlx-whisper:{self._mlx_repo}"
        return getattr(self._stt, "name", self.spec)

    def preload(self) -> None:
        """Warm up an on-device STT model in the background so the first chunk is fast."""
        if self._is_mlx:
            threading.Thread(target=self._warmup_mlx, name="mlx-whisper-preload", daemon=True).start()
            return
        if local_speech.is_local(self.spec) and local_speech.installed(self.spec):
            local_speech.preload(self.spec)

    def _warmup_mlx(self) -> None:
        try:
            import mlx_whisper
            import numpy as np

            silence = np.zeros(TARGET_RATE // 2, dtype=np.float32)
            with self._mlx_lock:
                mlx_whisper.transcribe(
                    silence,
                    path_or_hf_repo=self._mlx_repo,
                    language="en",
                    condition_on_previous_text=False,
                )
        except Exception as exc:
            log.warning("mlx-whisper preload failed: %s", exc)

    def _transcribe_mlx(self, pcm16: bytes, *, prompt: str = "") -> str:
        import mlx_whisper
        import numpy as np

        usable = len(pcm16) - (len(pcm16) % 2)
        if usable < 640:
            return ""
        audio_f32 = np.frombuffer(pcm16[:usable], dtype="<i2").astype(np.float32) / 32768.0
        kwargs: dict[str, object] = {
            "path_or_hf_repo": self._mlx_repo,
            "language": "en",
            "condition_on_previous_text": False,
        }
        clean_prompt = (prompt or "").strip()
        if clean_prompt:
            kwargs["initial_prompt"] = clean_prompt[:450]
        with self._mlx_lock:
            result = mlx_whisper.transcribe(audio_f32, **kwargs)
        text = str(result.get("text") or "").strip() if isinstance(result, dict) else ""
        if text.lower() in _HALLUCINATION_PHRASES:
            return ""
        return text

    async def transcribe_async(self, chunk: Chunk, *, prompt: str = "") -> Segment | None:
        if not chunk.pcm16_mono_16k:
            return None
        if self._is_mlx:
            text = self._transcribe_mlx(chunk.pcm16_mono_16k, prompt=prompt)
        else:
            assert self._stt is not None
            text = (await self._stt.transcribe(chunk.pcm16_mono_16k, TARGET_RATE) or "").strip()
        if not text:
            return None
        return Segment(t=chunk.t_start, source=chunk.source, text=text, ptt=chunk.ptt)

    def transcribe(self, chunk: Chunk, *, prompt: str = "") -> Segment | None:
        """Synchronously transcribe one 16 kHz mono PCM16 chunk, returning None if empty."""
        if self._is_mlx:
            if not chunk.pcm16_mono_16k:
                return None
            text = self._transcribe_mlx(chunk.pcm16_mono_16k, prompt=prompt)
            if not text:
                return None
            return Segment(t=chunk.t_start, source=chunk.source, text=text, ptt=chunk.ptt)
        return asyncio.run(self.transcribe_async(chunk, prompt=prompt))
