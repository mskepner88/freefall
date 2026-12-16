"""Local real-time speaker identification using WeSpeaker ResNet34 ONNX voiceprints.

Runs 100% locally on the brain (zero cloud egress, ~22 ms per utterance on Apple
Silicon via the existing `onnxruntime` + `numpy` in the `local-stt` extra).

- Enrolled named speakers are stored owner-only (chmod 600) in
  `~/.config/freefall/voices.json`.
- Unknown Room voices are clustered per session as `Speaker 1`, `Speaker 2`, etc.
- Renaming `Speaker 1` to `Linda` merges her voiceprint into `voices.json` and
  retroactively updates the current session's transcript.
- Note: speaker labels never alter the `Me` vs `Room` command boundary; Room
  utterances remain context-only regardless of speaker name.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

SPEAKER_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
)
SPEAKER_MODEL_NAME = "wespeaker_en_voxceleb_resnet34_LM.onnx"
SPEAKER_MODEL_SHA256 = "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b"

DEFAULT_MODEL_PATH = Path.home() / ".freefall" / "models" / "speakers" / SPEAKER_MODEL_NAME
DEFAULT_VOICES_PATH = Path.home() / ".config" / "freefall" / "voices.json"

SAMPLE_RATE = 16_000
MIN_AUDIO_BYTES = int(0.6 * SAMPLE_RATE) * 2  # need >= 0.6 s for a stable voiceprint


class SpeakerEmbedder(Protocol):
    def embed(self, pcm16_16k: bytes) -> list[float] | None: ...


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def _mel_filterbank(
    num_bins: int = 80, n_fft: int = 512, sample_rate: int = 16_000, low_hz: float = 20.0, high_hz: float = 7600.0
):
    """Build Kaldi-compatible triangular Mel filterbank matrix of shape (num_bins, n_fft // 2 + 1)."""
    import numpy as np

    def hz_to_mel(hz: float) -> float:
        return 1127.0 * math.log(1.0 + hz / 700.0)

    def mel_to_hz(mel: float) -> float:
        return 700.0 * (math.exp(mel / 1127.0) - 1.0)

    low_mel = hz_to_mel(low_hz)
    high_mel = hz_to_mel(high_hz)
    mel_points = np.linspace(low_mel, high_mel, num_bins + 2)
    hz_points = np.array([mel_to_hz(float(m)) for m in mel_points])
    bins = np.floor((n_fft + 1) * hz_points / sample_rate).astype(int)

    n_spec = n_fft // 2 + 1
    fb = np.zeros((num_bins, n_spec), dtype=np.float32)
    for m in range(1, num_bins + 1):
        left, center, right = int(bins[m - 1]), int(bins[m]), int(bins[m + 1])
        if center <= left:
            center = left + 1
        if right <= center:
            right = center + 1
        for k in range(left, min(center, n_spec)):
            fb[m - 1, k] = (k - left) / (center - left)
        for k in range(center, min(right, n_spec)):
            fb[m - 1, k] = (right - k) / (right - center)
    return fb


def compute_fbank_80(pcm16_16k: bytes):
    """Extract Kaldi-style 80-dim log Mel filterbank features with CMN, shape (1, T, 80) float32."""
    import numpy as np

    usable = len(pcm16_16k) - (len(pcm16_16k) % 2)
    if usable < MIN_AUDIO_BYTES:
        return None
    # Scale to float in [-1, 1], then Kaldi int16-scale (WeSpeaker expects 16-bit-scaled or normalized + CMN)
    wav = np.frombuffer(pcm16_16k[:usable], dtype="<i2").astype(np.float32)
    # Remove DC offset + apply pre-emphasis 0.97
    wav = wav - float(np.mean(wav))
    if len(wav) < 400:
        return None
    pre = np.empty_like(wav)
    pre[0] = wav[0]
    pre[1:] = wav[1:] - 0.97 * wav[:-1]

    frame_len = 400  # 25 ms
    hop = 160  # 10 ms
    num_frames = 1 + (len(pre) - frame_len) // hop
    if num_frames < 10:
        return None

    strides = (pre.strides[0] * hop, pre.strides[0])
    frames = np.lib.stride_tricks.as_strided(pre, shape=(num_frames, frame_len), strides=strides).copy()
    # Povey window (Hamming raised to 0.85, matches Kaldi fbank)
    n = np.arange(frame_len, dtype=np.float32)
    window = np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * n / (frame_len - 1)), 0.85)
    frames *= window

    spec = np.fft.rfft(frames, n=512)
    power = (spec.real**2 + spec.imag**2).astype(np.float32)
    fb = _mel_filterbank(num_bins=80, n_fft=512, sample_rate=SAMPLE_RATE)
    mel_energy = np.maximum(power @ fb.T, 1e-10)
    log_mel = np.log(mel_energy).astype(np.float32)
    # Utterance-level cepstral mean normalization (required by WeSpeaker)
    log_mel -= np.mean(log_mel, axis=0, keepdims=True)
    return log_mel[np.newaxis, :, :]


class OnnxWeSpeakerEmbedder:
    """Runs WeSpeaker ResNet34-LM ONNX on CPU via onnxruntime."""

    def __init__(self, model_path: Path = DEFAULT_MODEL_PATH):
        self.model_path = Path(model_path).expanduser()
        self._lock = threading.Lock()
        self._session: Any = None
        self._input_name: str = "feats"

    def available(self) -> bool:
        if not self.model_path.is_file():
            return False
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401

            return True
        except ImportError:
            return False

    def _ensure_loaded(self) -> bool:
        if self._session is not None:
            return True
        with self._lock:
            if self._session is not None:
                return True
            if not self.available():
                return False
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            self._session = ort.InferenceSession(
                str(self.model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._input_name = self._session.get_inputs()[0].name
            return True

    def preload(self) -> None:
        if self.available():
            threading.Thread(target=self._ensure_loaded, name="speaker-preload", daemon=True).start()

    def embed(self, pcm16_16k: bytes) -> list[float] | None:
        if not self._ensure_loaded():
            return None
        feats = compute_fbank_80(pcm16_16k)
        if feats is None:
            return None
        with self._lock:
            out = self._session.run(None, {self._input_name: feats})[0]
        raw = [float(x) for x in out[0].tolist()]
        return _l2_normalize(raw)


def verify_model_sha256(path: Path) -> bool:
    if not path.is_file():
        return False
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest() == SPEAKER_MODEL_SHA256


@dataclass
class SpeakerProfile:
    name: str
    embedding: list[float]
    count: int = 1
    enrolled: bool = False
    updated_at: float = 0.0

    def update(self, vec: list[float], *, weight: float = 0.2) -> None:
        if len(vec) != len(self.embedding):
            return
        blended = [(1.0 - weight) * old + weight * new for old, new in zip(self.embedding, vec)]
        self.embedding = _l2_normalize(blended)
        self.count += 1
        self.updated_at = time.time()


class SpeakerRegistry:
    """Identifies Room speakers in real time and persists named voiceprints in `voices.json`."""

    def __init__(
        self,
        *,
        voices_path: str | Path | None = None,
        embedder: SpeakerEmbedder | None = None,
        enrolled_threshold: float = 0.56,
        cluster_threshold: float = 0.54,
    ):
        self.voices_path = Path(voices_path).expanduser() if voices_path else DEFAULT_VOICES_PATH
        self.embedder: SpeakerEmbedder = embedder or OnnxWeSpeakerEmbedder()
        self.enrolled_threshold = float(enrolled_threshold)
        self.cluster_threshold = float(cluster_threshold)

        self._lock = threading.RLock()
        self._enrolled: dict[str, SpeakerProfile] = {}
        self._session_clusters: dict[str, SpeakerProfile] = {}
        self._session_seen: list[str] = []
        self._next_anon = 1
        self._load()

    def preload(self) -> None:
        preload_fn = getattr(self.embedder, "preload", None)
        if callable(preload_fn):
            preload_fn()

    def _load(self) -> None:
        if not self.voices_path.is_file():
            return
        try:
            data = json.loads(self.voices_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("could not read voices.json (%s); starting empty", exc)
            return
        raw_speakers = data.get("speakers") if isinstance(data, dict) else None
        if not isinstance(raw_speakers, dict):
            return
        with self._lock:
            for name, info in raw_speakers.items():
                if not isinstance(name, str) or not isinstance(info, dict):
                    continue
                emb = info.get("embedding")
                if not isinstance(emb, list) or not emb or not all(isinstance(x, (int, float)) for x in emb):
                    continue
                self._enrolled[name] = SpeakerProfile(
                    name=name,
                    embedding=_l2_normalize([float(x) for x in emb]),
                    count=max(1, int(info.get("count") or 1)),
                    enrolled=True,
                    updated_at=float(info.get("updated_at") or 0.0),
                )

    def _save_locked(self) -> None:
        self.voices_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.voices_path.parent, 0o700)
        payload = {
            "version": 1,
            "model": SPEAKER_MODEL_NAME,
            "speakers": {
                name: {
                    "embedding": prof.embedding,
                    "count": prof.count,
                    "updated_at": prof.updated_at,
                }
                for name, prof in sorted(self._enrolled.items())
            },
        }
        tmp_path = self.voices_path.with_suffix(".tmp")
        fd = os.open(tmp_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, self.voices_path)

    def reset_session(self) -> None:
        """Clear anonymous per-session clusters while keeping enrolled named voices."""
        with self._lock:
            self._session_clusters.clear()
            self._session_seen.clear()
            self._next_anon = 1

    def embed_audio(self, pcm16_16k: bytes) -> list[float] | None:
        vec = self.embedder.embed(pcm16_16k)
        return _l2_normalize(vec) if vec else None

    def match_enrolled(self, vec: list[float], *, threshold: float | None = None) -> str | None:
        """Match an already-computed embedding against enrolled named speakers only."""
        if not vec:
            return None
        thresh = self.enrolled_threshold if threshold is None else float(threshold)
        with self._lock:
            best_name: str | None = None
            best_score = -1.0
            for name, prof in self._enrolled.items():
                score = cosine_similarity(vec, prof.embedding)
                if score > best_score:
                    best_score = score
                    best_name = name
            if best_name is not None and best_score >= thresh:
                if best_name not in self._session_seen:
                    self._session_seen.append(best_name)
                return best_name
            return None

    def enroll_embedding(self, name: str, vec: list[float]) -> dict[str, Any]:
        """Save or blend an utterance's voice embedding under `name` in `voices.json`."""
        clean = " ".join((name or "").splitlines()).strip()[:64]
        if not clean:
            raise ValueError("speaker name cannot be empty")
        if clean.lower() == "room":
            raise ValueError("speaker name cannot be reserved label 'Room'")
        norm_vec = _l2_normalize(vec)
        with self._lock:
            if clean in self._enrolled:
                self._enrolled[clean].update(norm_vec, weight=0.35)
            else:
                self._enrolled[clean] = SpeakerProfile(
                    name=clean,
                    embedding=norm_vec,
                    count=1,
                    enrolled=True,
                    updated_at=time.time(),
                )
            self._save_locked()
            if clean not in self._session_seen and clean.lower() != "me":
                self._session_seen.append(clean)
            return {"name": clean, "persisted": True, **self.list_speakers()}

    def identify(self, pcm16_16k: bytes) -> str | None:
        """Return a speaker label (named voice or `Speaker N`), or None if audio too short/embedder unavailable."""
        vec = self.embedder.embed(pcm16_16k)
        if not vec:
            return None
        vec = _l2_normalize(vec)
        now = time.time()

        with self._lock:
            # 1) Match enrolled named speakers first.
            best_name: str | None = None
            best_score = -1.0
            for name, prof in self._enrolled.items():
                score = cosine_similarity(vec, prof.embedding)
                if score > best_score:
                    best_score = score
                    best_name = name
            if best_name is not None and best_score >= self.enrolled_threshold:
                if best_score >= 0.72:
                    self._enrolled[best_name].update(vec, weight=0.1)
                    self._save_locked()
                if best_name not in self._session_seen:
                    self._session_seen.append(best_name)
                return best_name

            # 2) Match anonymous clusters in this session.
            best_anon: str | None = None
            best_anon_score = -1.0
            for label, prof in self._session_clusters.items():
                score = cosine_similarity(vec, prof.embedding)
                if score > best_anon_score:
                    best_anon_score = score
                    best_anon = label
            if best_anon is not None and best_anon_score >= self.cluster_threshold:
                self._session_clusters[best_anon].update(vec, weight=0.2)
                return best_anon

            # 3) Create a new anonymous speaker cluster.
            label = f"Speaker {self._next_anon}"
            self._next_anon += 1
            self._session_clusters[label] = SpeakerProfile(
                name=label,
                embedding=vec,
                count=1,
                enrolled=False,
                updated_at=now,
            )
            if label not in self._session_seen:
                self._session_seen.append(label)
            return label

    def rename(self, old_label: str, new_name: str, *, persist: bool = True) -> dict[str, Any]:
        """Rename a session speaker (e.g. `Speaker 1` -> `Linda`) and persist their voiceprint."""
        old_clean = (old_label or "").strip()
        new_clean = " ".join((new_name or "").splitlines()).strip()[:64]
        if not old_clean or not new_clean:
            raise ValueError("speaker names cannot be empty")
        if new_clean.lower() in {"me", "room"}:
            raise ValueError("speaker name cannot be reserved label 'Me' or 'Room'")

        with self._lock:
            source_prof = self._session_clusters.pop(old_clean, None) or self._enrolled.get(old_clean)
            if source_prof is not None and persist:
                if new_clean in self._enrolled:
                    self._enrolled[new_clean].update(source_prof.embedding, weight=0.35)
                else:
                    self._enrolled[new_clean] = SpeakerProfile(
                        name=new_clean,
                        embedding=list(source_prof.embedding),
                        count=source_prof.count,
                        enrolled=True,
                        updated_at=time.time(),
                    )
                if old_clean in self._enrolled and old_clean != new_clean:
                    del self._enrolled[old_clean]
                self._save_locked()
            if old_clean in self._session_seen:
                self._session_seen = [new_clean if s == old_clean else s for s in self._session_seen]
            elif new_clean not in self._session_seen:
                self._session_seen.append(new_clean)
            # Deduplicate preserving order
            deduped: list[str] = []
            for s in self._session_seen:
                if s not in deduped:
                    deduped.append(s)
            self._session_seen = deduped
            return {"from": old_clean, "to": new_clean, "persisted": bool(source_prof is not None and persist)}

    def forget(self, name: str) -> bool:
        clean = (name or "").strip()
        with self._lock:
            removed = self._enrolled.pop(clean, None) is not None
            if removed:
                self._save_locked()
            return removed

    def list_speakers(self) -> dict[str, Any]:
        with self._lock:
            enrolled = [
                {"name": p.name, "count": p.count, "enrolled": True}
                for p in sorted(self._enrolled.values(), key=lambda x: x.name.lower())
            ]
            session = [
                {
                    "name": label,
                    "enrolled": label in self._enrolled,
                    "count": (
                        self._enrolled[label].count
                        if label in self._enrolled
                        else (self._session_clusters[label].count if label in self._session_clusters else 1)
                    ),
                }
                for label in self._session_seen
            ]
            return {"enrolled": enrolled, "session": session}
