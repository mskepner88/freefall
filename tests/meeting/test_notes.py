"""AT1: rolling notes from FakeSource + fake: STT."""

from __future__ import annotations

import os
import re
import stat

from freefall.meeting.audio import FakeSource
from freefall.meeting.notes import MeetingNotes
from freefall.meeting.transcribe import Transcriber

from .conftest import write_synthetic_wav


def test_at1_notes_format_permissions_and_ordering(tmp_path):
    me_wav = write_synthetic_wav(tmp_path / "me.wav", duration_s=2.0)
    room_wav = write_synthetic_wav(tmp_path / "room.wav", duration_s=2.0)

    source = FakeSource(me_wav=me_wav, room_wav=room_wav, chunk_seconds=1.0)
    transcriber = Transcriber("fake:hello from test")
    notes = MeetingNotes(tmp_path / "meetings")

    for chunk in source.iter_chunks():
        seg = transcriber.transcribe(chunk)
        assert seg is not None
        notes.append_segment(seg)

    notes.append_action(1, "jira", "Track test follow-up", t=3.0)
    notes.close(t=4.0)

    # Check permissions on session folder (0700) and notes.md (0600).
    dir_mode = stat.S_IMODE(os.stat(notes.session_dir).st_mode)
    file_mode = stat.S_IMODE(os.stat(notes.notes_path).st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600

    lines = notes.notes_path.read_text(encoding="utf-8").splitlines()
    assert re.match(r"^# Meeting \d{4}-\d{2}-\d{2} \d{2}:\d{2}$", lines[0])

    speaker_lines = [ln for ln in lines if re.match(r"^\[\d\d:\d\d:\d\d\] (Me|Room): ", ln)]
    assert len(speaker_lines) == 4
    # Interleaved chronologically: t=0 Me, t=0 Room, t=1 Me, t=1 Room.
    assert speaker_lines[0].startswith("[00:00:00] Me: ")
    assert speaker_lines[1].startswith("[00:00:00] Room: ")
    assert speaker_lines[2].startswith("[00:00:01] Me: ")
    assert speaker_lines[3].startswith("[00:00:01] Room: ")

    assert any(ln == "[00:00:03] ACTION #1 (jira): Track test follow-up" for ln in lines)
    assert lines[-1] == "[00:00:04] Meeting ended"


def test_at1_empty_transcription_skipped(tmp_path):
    me_wav = write_synthetic_wav(tmp_path / "me.wav", duration_s=1.0)
    source = FakeSource(me_wav=me_wav, chunk_seconds=1.0)
    transcriber = Transcriber("fake:")
    chunks = list(source.iter_chunks())
    assert len(chunks) == 1
    assert transcriber.transcribe(chunks[0]) is None
