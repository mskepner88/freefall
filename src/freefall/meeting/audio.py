"""Audio capture sources for the meeting-mode laptop client.

Yields `Chunk(source, t_start, pcm16_mono_16k, ptt)` where `source` is `"me"`
(owner microphone) or `"room"` (system audio from Zoom/call participants).
"""

from __future__ import annotations

import array
import math
import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Literal

from ..audio.sources import read_wav, resample

TARGET_RATE = 16000
SAMPLE_WIDTH = 2  # 16-bit signed little-endian mono


def pcm16_rms(pcm: bytes) -> float:
    """Compute RMS amplitude (0..32768) of mono PCM16LE bytes."""
    usable = len(pcm) - (len(pcm) % SAMPLE_WIDTH)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[:usable])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return math.sqrt(mean_sq)


class PushToTalkState:
    """Thread-safe push-to-talk toggle shared between terminal UI and live audio capture."""

    def __init__(self, initial: bool = False):
        self._lock = threading.Lock()
        self._active = bool(initial)

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def set(self, value: bool) -> bool:
        with self._lock:
            self._active = bool(value)
            return self._active

    def toggle(self) -> bool:
        with self._lock:
            self._active = not self._active
            return self._active


@dataclass(frozen=True)
class Chunk:
    source: Literal["me", "room"]
    t_start: float
    pcm16_mono_16k: bytes
    ptt: bool = False


class AudioSource:
    """Base interface for meeting audio sources."""

    def iter_chunks(self) -> Iterator[Chunk]:
        raise NotImplementedError

    def __iter__(self) -> Iterator[Chunk]:
        return self.iter_chunks()

    def close(self) -> None:
        pass

    def __enter__(self) -> AudioSource:
        return self

    def __exit__(self, *args) -> None:
        self.close()


class FakeSource(AudioSource):
    """Fast WAV-backed audio source for tests and offline replay.

    Accepts one WAV file (`me`) or two WAV files (`me`, `room`), resampling
    each to 16 kHz mono PCM16 and slicing into `chunk_seconds` chunks in
    chronological order without real-time sleeping.
    """

    def __init__(
        self,
        me_wav: str | Path | None = None,
        room_wav: str | Path | None = None,
        *,
        chunk_seconds: float = 10.0,
        ptt: bool = False,
    ):
        if me_wav is None and room_wav is None:
            raise ValueError("FakeSource requires at least one WAV file")
        if chunk_seconds <= 0:
            raise ValueError("chunk_seconds must be positive")
        self.me_wav = Path(me_wav).expanduser() if me_wav is not None else None
        self.room_wav = Path(room_wav).expanduser() if room_wav is not None else None
        self.chunk_seconds = float(chunk_seconds)
        self.ptt = ptt

    def _chunks_for(self, path: Path, source: Literal["me", "room"]) -> list[Chunk]:
        pcm, rate = read_wav(path)
        pcm_16k = resample(pcm, rate, TARGET_RATE)
        step = max(SAMPLE_WIDTH, int(self.chunk_seconds * TARGET_RATE) * SAMPLE_WIDTH)
        out: list[Chunk] = []
        for offset in range(0, len(pcm_16k), step):
            part = pcm_16k[offset : offset + step]
            if not part:
                continue
            t_start = (offset // SAMPLE_WIDTH) / TARGET_RATE
            out.append(
                Chunk(source=source, t_start=t_start, pcm16_mono_16k=part, ptt=self.ptt if source == "me" else False)
            )
        return out

    def iter_chunks(self) -> Iterator[Chunk]:
        items: list[tuple[float, int, Chunk]] = []
        if self.me_wav is not None:
            for ch in self._chunks_for(self.me_wav, "me"):
                items.append((ch.t_start, 0, ch))
        if self.room_wav is not None:
            for ch in self._chunks_for(self.room_wav, "room"):
                items.append((ch.t_start, 1, ch))
        items.sort(key=lambda item: (item[0], item[1]))
        for _, _, ch in items:
            yield ch


class MicSource(AudioSource):
    """Microphone-only capture via sounddevice (optional `voice` extra)."""

    def __init__(
        self,
        *,
        chunk_seconds: float = 10.0,
        device: int | str | None = None,
        ptt_state: PushToTalkState | None = None,
    ):
        self.chunk_seconds = float(chunk_seconds)
        self.device = device
        self.ptt_state = ptt_state
        self._stop = threading.Event()

    def close(self) -> None:
        self._stop.set()

    def iter_chunks(self) -> Iterator[Chunk]:  # pragma: no cover - requires audio hardware
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError("mic audio requires the voice extra: pip install 'freefall[voice]'") from exc

        q: queue.Queue[bytes] = queue.Queue()
        chunk_bytes = int(self.chunk_seconds * TARGET_RATE) * SAMPLE_WIDTH
        buf = bytearray()
        t0 = time.monotonic()
        chunk_start = 0.0

        def cb(indata, frames, time_info, status):
            q.put(bytes(indata))

        with sd.RawInputStream(
            samplerate=TARGET_RATE,
            channels=1,
            dtype="int16",
            device=self.device,
            callback=cb,
        ):
            while not self._stop.is_set():
                try:
                    data = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if not buf:
                    chunk_start = max(0.0, time.monotonic() - t0)
                buf.extend(data)
                if len(buf) >= chunk_bytes:
                    ptt = self.ptt_state.active if self.ptt_state is not None else False
                    yield Chunk(source="me", t_start=chunk_start, pcm16_mono_16k=bytes(buf[:chunk_bytes]), ptt=ptt)
                    del buf[:chunk_bytes]
                    chunk_start = max(0.0, time.monotonic() - t0)
            if buf:
                ptt = self.ptt_state.active if self.ptt_state is not None else False
                yield Chunk(source="me", t_start=chunk_start, pcm16_mono_16k=bytes(buf), ptt=ptt)


class BlackHoleSource(AudioSource):
    """Fallback dual capture: default microphone (`me`) + BlackHole virtual input (`room`)."""

    def __init__(
        self,
        *,
        chunk_seconds: float = 10.0,
        mic_device: int | str | None = None,
        ptt_state: PushToTalkState | None = None,
    ):
        self.chunk_seconds = float(chunk_seconds)
        self.mic_device = mic_device
        self.ptt_state = ptt_state
        self._stop = threading.Event()

    def close(self) -> None:
        self._stop.set()

    @staticmethod
    def _find_blackhole_device(sd_mod) -> tuple[int, int]:
        for idx, dev in enumerate(sd_mod.query_devices()):
            name = str(dev.get("name", ""))
            if "blackhole" in name.lower() and int(dev.get("max_input_channels", 0)) > 0:
                rate = int(dev.get("default_samplerate") or TARGET_RATE)
                return idx, rate
        raise RuntimeError(
            "no BlackHole audio input device found; install BlackHole 2ch and create a Multi-Output Device"
        )

    def iter_chunks(self) -> Iterator[Chunk]:  # pragma: no cover - requires audio hardware
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError("blackhole audio requires the voice extra: pip install 'freefall[voice]'") from exc

        bh_idx, bh_rate = self._find_blackhole_device(sd)
        out_q: queue.Queue[Chunk] = queue.Queue()
        t0 = time.monotonic()
        chunk_bytes_me = int(self.chunk_seconds * TARGET_RATE) * SAMPLE_WIDTH
        chunk_bytes_room = int(self.chunk_seconds * bh_rate) * SAMPLE_WIDTH
        me_buf = bytearray()
        room_buf = bytearray()
        me_start = [0.0]
        room_start = [0.0]

        def me_cb(indata, frames, time_info, status):
            if not me_buf:
                me_start[0] = max(0.0, time.monotonic() - t0)
            me_buf.extend(bytes(indata))
            if len(me_buf) >= chunk_bytes_me:
                ptt = self.ptt_state.active if self.ptt_state is not None else False
                out_q.put(
                    Chunk(source="me", t_start=me_start[0], pcm16_mono_16k=bytes(me_buf[:chunk_bytes_me]), ptt=ptt)
                )
                del me_buf[:chunk_bytes_me]
                me_start[0] = max(0.0, time.monotonic() - t0)

        def room_cb(indata, frames, time_info, status):
            if not room_buf:
                room_start[0] = max(0.0, time.monotonic() - t0)
            room_buf.extend(bytes(indata))
            if len(room_buf) >= chunk_bytes_room:
                raw = bytes(room_buf[:chunk_bytes_room])
                del room_buf[:chunk_bytes_room]
                pcm16 = resample(raw, bh_rate, TARGET_RATE)
                out_q.put(Chunk(source="room", t_start=room_start[0], pcm16_mono_16k=pcm16))
                room_start[0] = max(0.0, time.monotonic() - t0)

        with (
            sd.RawInputStream(
                samplerate=TARGET_RATE, channels=1, dtype="int16", device=self.mic_device, callback=me_cb
            ),
            sd.RawInputStream(samplerate=bh_rate, channels=1, dtype="int16", device=bh_idx, callback=room_cb),
        ):
            while not self._stop.is_set():
                try:
                    yield out_q.get(timeout=0.25)
                except queue.Empty:
                    continue


def _float32_to_pcm16(raw: bytes, channels: int = 1) -> bytes:
    """Convert interleaved float32 samples (-1.0..1.0) into mono PCM16LE bytes."""
    floats = array.array("f")
    floats.frombytes(raw[: len(raw) - (len(raw) % 4)])
    if channels <= 1:
        ints = array.array("h", (max(-32768, min(32767, int(v * 32767.0))) for v in floats))
        return ints.tobytes()
    out = array.array("h")
    for i in range(0, len(floats) - (len(floats) % channels), channels):
        avg = sum(floats[i : i + channels]) / channels
        out.append(max(-32768, min(32767, int(avg * 32767.0))))
    return out.tobytes()


class MacAudioSource(AudioSource):
    """macOS 13+ dual capture: ScreenCaptureKit system audio (`room`) + mic (`me`).

    Captures audio only (`capturesAudio=True`, `excludesCurrentProcessAudio=True`).
    Video frames are never stored or transmitted. All macOS imports are lazy.
    """

    def __init__(
        self,
        *,
        chunk_seconds: float = 10.0,
        mic_device: int | str | None = None,
        ptt_state: PushToTalkState | None = None,
    ):
        if sys.platform != "darwin":
            raise RuntimeError("MacAudioSource is only available on macOS 13+")
        self.chunk_seconds = float(chunk_seconds)
        self.mic_device = mic_device
        self.ptt_state = ptt_state
        self._stop = threading.Event()

    def close(self) -> None:
        self._stop.set()

    def iter_chunks(self) -> Iterator[Chunk]:  # pragma: no cover - macOS ScreenCaptureKit only
        try:
            import CoreMedia
            import Foundation
            import objc
            import ScreenCaptureKit as SCK
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError(
                "MacAudioSource requires macOS ScreenCaptureKit bindings and sounddevice "
                "(pip install 'freefall[voice]')"
            ) from exc

        out_q: queue.Queue[Chunk] = queue.Queue()
        t0 = time.monotonic()
        chunk_bytes = int(self.chunk_seconds * TARGET_RATE) * SAMPLE_WIDTH
        me_buf = bytearray()
        room_buf = bytearray()
        me_start = [0.0]
        room_start = [0.0]

        def me_cb(indata, frames, time_info, status):
            if not me_buf:
                me_start[0] = max(0.0, time.monotonic() - t0)
            me_buf.extend(bytes(indata))
            if len(me_buf) >= chunk_bytes:
                ptt = self.ptt_state.active if self.ptt_state is not None else False
                out_q.put(Chunk(source="me", t_start=me_start[0], pcm16_mono_16k=bytes(me_buf[:chunk_bytes]), ptt=ptt))
                del me_buf[:chunk_bytes]
                me_start[0] = max(0.0, time.monotonic() - t0)

        done_content = threading.Event()
        content_holder: list[Any] = [None, None]

        def on_content(content, error):
            content_holder[0] = content
            content_holder[1] = error
            done_content.set()

        SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, False, on_content
        )
        if not done_content.wait(timeout=10.0) or content_holder[0] is None:
            raise RuntimeError(
                f"ScreenCaptureKit shareable content unavailable ({content_holder[1]}); "
                "grant Screen Recording permission or use --audio blackhole"
            )
        displays = content_holder[0].displays()
        if not displays:
            raise RuntimeError("ScreenCaptureKit reported no displays")

        content_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(displays[0], [])
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setCapturesAudio_(True)
        cfg.setExcludesCurrentProcessAudio_(True)
        cfg.setSampleRate_(TARGET_RATE)
        cfg.setChannelCount_(1)
        # ScreenCaptureKit requires a display filter; keep video minimal and discard frames.
        cfg.setWidth_(2)
        cfg.setHeight_(2)
        cfg.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, 1))

        audio_type = getattr(SCK, "SCStreamOutputTypeAudio", 1)

        class _AudioDelegate(Foundation.NSObject):
            def stream_didOutputSampleBuffer_ofType_(self, stream, sample_buffer, output_type):
                if output_type != audio_type:
                    return
                block = CoreMedia.CMSampleBufferGetDataBuffer(sample_buffer)
                if block is None:
                    return
                length = CoreMedia.CMBlockBufferGetDataLength(block)
                if not length:
                    return
                status, raw = CoreMedia.CMBlockBufferCopyDataBytes(block, 0, length, None)
                if status != 0 or not raw:
                    return
                pcm16 = _float32_to_pcm16(bytes(raw), channels=1)
                if not room_buf:
                    room_start[0] = max(0.0, time.monotonic() - t0)
                room_buf.extend(pcm16)
                if len(room_buf) >= chunk_bytes:
                    out_q.put(Chunk(source="room", t_start=room_start[0], pcm16_mono_16k=bytes(room_buf[:chunk_bytes])))
                    del room_buf[:chunk_bytes]
                    room_start[0] = max(0.0, time.monotonic() - t0)

        delegate = _AudioDelegate.alloc().init()
        stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(content_filter, cfg, None)
        queue_label = objc.nil
        ok, err = stream.addStreamOutput_type_sampleHandlerQueue_error_(delegate, audio_type, queue_label, None)
        if not ok:
            raise RuntimeError(f"failed to attach ScreenCaptureKit audio output: {err}")

        started = threading.Event()
        start_err: list[object] = [None]

        def on_start(error):
            start_err[0] = error
            started.set()

        stream.startCaptureWithCompletionHandler_(on_start)
        if not started.wait(timeout=10.0) or start_err[0] is not None:
            raise RuntimeError(f"failed to start ScreenCaptureKit audio capture: {start_err[0]}")

        try:
            with sd.RawInputStream(
                samplerate=TARGET_RATE, channels=1, dtype="int16", device=self.mic_device, callback=me_cb
            ):
                while not self._stop.is_set():
                    try:
                        yield out_q.get(timeout=0.25)
                    except queue.Empty:
                        continue
        finally:
            stopped = threading.Event()
            stream.stopCaptureWithCompletionHandler_(lambda _err: stopped.set())
            stopped.wait(timeout=5.0)


def make_audio_source(
    spec: str,
    *,
    chunk_seconds: float = 10.0,
    ptt_state: PushToTalkState | None = None,
) -> AudioSource:
    """Construct an AudioSource from a spec: mac | mic | blackhole | fake:<a.wav>[,<b.wav>]."""
    raw = (spec or "").strip()
    lower = raw.lower()
    if lower == "mac":
        return MacAudioSource(chunk_seconds=chunk_seconds, ptt_state=ptt_state)
    if lower == "mic":
        return MicSource(chunk_seconds=chunk_seconds, ptt_state=ptt_state)
    if lower == "blackhole":
        return BlackHoleSource(chunk_seconds=chunk_seconds, ptt_state=ptt_state)
    if lower.startswith("fake:"):
        rest = raw[5:].strip()
        parts = [p.strip() for p in rest.split(",") if p.strip()]
        if not parts or len(parts) > 2:
            raise ValueError(f"fake audio spec must be fake:<me.wav>[,<room.wav>], got {spec!r}")
        me_wav = parts[0]
        room_wav = parts[1] if len(parts) == 2 else None
        return FakeSource(me_wav=me_wav, room_wav=room_wav, chunk_seconds=chunk_seconds)
    raise ValueError(f"unknown meeting audio source {spec!r} (expected mac, mic, blackhole, or fake:<wav>)")
