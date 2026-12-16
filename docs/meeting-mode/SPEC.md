# Spec: Meeting mode

Goal: run Freefall during a Zoom (or any) call as a quiet assistant in the room. It keeps running timestamped notes,
pulls out action items with a local model, and queues each action for background work, while the meeting goes on.
It never touches the mouse or keyboard, and nothing leaves the Mac except calls to the configured local model endpoint.

## Scope

New package `src/freefall/meeting/` plus a `freefall meeting` CLI subcommand, a small loopback panel, docs and tests.
Python only. No changes to the Swift app in this pass (a native panel is a follow-up). Do not change upstream behavior
outside meeting mode, except the acting lock in step 7.

## Design

1. **Config** (`meeting/config.py`): a `MeetingConfig` dataclass read from the user config's `[meeting]` table and
   `FREEFALL_MEETING_*` environment variables (environment wins). A working-directory config may not set any meeting key.
   Fields and defaults:
   - `llm_base_url = "http://dgx-spark.taild79e65.ts.net:8888/v1"` (OpenAI-compatible; the Spark), `llm_model = "Inkling-2-Mini"`, `llm_key_env = ""` (optional env var name, never a value)
   - `stt = "whisper-local"`; allowed: `whisper-local[:model]`, `whisper:small`, `whisper:turbo`, `parakeet:v3`, `canary:180m-flash`, `fake:<text>` (tests)
   - `notes_dir = ~/Documents/Freefall Meetings`, `chunk_seconds = 20`, `extract_every_seconds = 60`, `context_minutes = 10`
   - `audio = "mac"` (mic + system), or `"mic"`, `"blackhole"`, `"fake:<path.wav>"`
   - `coding_cli = "claude"` (one of `claude`, `codex`, `cursor-agent`), `coding_repo = ""` (path to a local git clone), `auto_start_coding = false`
   - `jira_command = []` (argv template, e.g. `["acli","jira","workitem","create","--project","{project}","--summary","{title}","--description","{details}"]`), `jira_project = ""`
   - `panel = true`, `panel_port = 0` (random)
2. **Egress guard** (`meeting/egress.py`): every HTTP call meeting mode makes goes through one `httpx` client whose transport
   refuses any request whose scheme+host+port is not the configured `llm_base_url` origin or a literal loopback address
   (127.0.0.0/8, ::1). A refusal raises `EgressRefused` and is logged; it is never retried elsewhere. At start, a cloud
   speech-to-text spec (`openai:`, `gemini:`, `groq:`, `deepseek:` and anything not in the allowed list) is refused with a
   clear message. Subprocesses started after approval (coding CLIs, Jira command, opening a mail draft) are the user's
   explicit action and are outside this guard; the panel says so next to the Approve button.
3. **Audio** (`meeting/audio.py`): `AudioSource` protocol yielding `(source, t_start, pcm16_mono_16k)` chunks, where
   source is `"me"` (microphone) or `"room"` (system audio).
   - `MacAudioSource`: system audio through ScreenCaptureKit (`SCStream` with `capturesAudio = True`,
     `excludesCurrentProcessAudio = True`, no video output added beyond the minimum the API needs, macOS 13+) via the
     existing `pyobjc-framework-ScreenCaptureKit` dependency; microphone through `sounddevice` (the existing `voice` extra).
     Resample to 16 kHz mono PCM16. Imported lazily and only on macOS.
   - `BlackHoleSource`: fallback when ScreenCaptureKit audio is unavailable: reads a `sounddevice` input whose name
     contains "BlackHole" (user routes Zoom output to a Multi-Output Device), plus the mic.
   - `MicSource` (mic only) and `FakeSource` (reads WAV files, fast, for tests; `fake:a.wav` = room, `fake:a.wav,b.wav` = room and me).
4. **Transcription** (`meeting/transcribe.py`): reuse `freefall.audio.stt.make_stt` with the meeting stt spec. Skip silent
   chunks with the existing VAD (`freefall.audio.vad`) when available. Produces `Segment(t, source, text)`.
5. **Notes** (`meeting/notes.py`): one session folder `<notes_dir>/YYYY-MM-DD-HHMM/` (mode 0700) containing
   `notes.md` (mode 0600). Header `# Meeting YYYY-MM-DD HH:MM`, then one line per segment appended and flushed at once:
   `[HH:MM:SS] Me: text` or `[HH:MM:SS] Room: text` (wall-clock local time). When an action is queued, also append
   `[HH:MM:SS] ACTION #n (kind): title`. Nothing is written to `runs/` beyond event names and counts (no transcript text).
6. **Action extraction** (`meeting/extract.py`): every `extract_every_seconds`, send the last `context_minutes` of transcript
   to `<llm_base_url>/chat/completions` (non-streaming, temperature 0) through the egress client, asking for JSON:
   `{"actions":[{"kind":"coding|jira|email|note","title":str,"details":str,"owner":str|null,"to":[str]|null}]}`.
   Accept JSON inside a code fence. Drop malformed items, dedupe against existing actions by normalized title, cap 5 new
   actions per call. Network errors or timeouts (30 s) are logged and the next tick tries again; the meeting never stops.
7. **Never act** (`freefall/safety/meeting_lock.py`): a process-wide `MeetingLock` with `activate()`, `release()`, `active()`.
   While active:
   - `freefall.act.executor.Executor.execute` returns an error result (`"refused: meeting mode never acts"`) for every command and calls nothing on its backend;
   - `freefall.act.backend.make_input_backend(live=True)` raises `RuntimeError`;
   - `freefall.server.session` refuses switching to `drive` or `background` (only `guide` and `dry-run`).
   The meeting package must not import `freefall.act`, `freefall.point` or `freefall.brain.loop`.
8. **Queue** (`meeting/queue.py`): `ActionQueue` persisted as `actions.jsonl` in the session folder (append-only events,
   rebuilt on load). States: `proposed -> approved -> running -> done | failed`, `proposed -> rejected`, and
   `draft_ready` for drafts. A background worker (thread pool, max 2) runs approved actions. Coding actions are
   auto-approved only if `auto_start_coding` is true; Jira and email are never auto-approved; `note` items are just recorded.
9. **Dispatchers** (`meeting/dispatch.py`), all with argv lists (never `shell=True`), a trimmed environment and a timeout:
   - **Coding:** create a git worktree of `coding_repo` on a new branch `meeting/<yyyymmdd>-<slug>` under the session folder, then run
     `claude -p <task>`, `codex exec <task>` or `cursor-agent -p <task>` there. The task text is the action title and details plus:
     "Work only on this branch. When done, push this branch and open a DRAFT pull request with gh pr create --draft. Never merge,
     never push to the default branch." Output is saved to `coding-<n>.log`. Refuse if `coding_repo` is empty or not a git repo.
     The dispatcher itself never runs `git push` to the default branch or `gh pr merge`.
   - **Jira:** always write `jira-<n>.md` (title, details, project) and set `draft_ready`. On approval, if `jira_command` is set,
     run it with `{title}`, `{details}`, `{project}` filled in; otherwise stay `draft_ready` and show "copy" in the panel.
   - **Email:** always write `email-<n>.eml` with `X-Unsent: 1` (Mail and Outlook open it as an unsent compose window),
     To from the action, Subject from the title, body from the details, and set `draft_ready`. On approval, open it with
     `open <file>` (macOS) / `xdg-open` (Linux) so the user reviews and sends it themselves. No SMTP, no `smtplib`,
     no AppleScript "send", no mail API anywhere in the package.
10. **Panel** (`meeting/panel.py`): a tiny HTTP server on 127.0.0.1 (never 0.0.0.0) using the standard library, random port
    unless set, and a random 32-byte token. The URL with the token is printed and opened in the browser. Page lists actions
    (newest first) with kind, title, state and an Approve / Reject button (one tap), auto-refreshing every 3 s. Every request
    needs the token; POSTs also need header `X-Freefall-Panel: 1`. Endpoints: `GET /`, `GET /actions`, `POST /actions/<id>/approve`, `POST /actions/<id>/reject`.
11. **CLI:** `freefall meeting start [--audio SPEC] [--stt SPEC] [--llm-url URL] [--llm-model NAME] [--notes-dir DIR] [--no-panel] [--once]`.
    `--once` processes the fake/WAV input to the end, runs one extraction, waits for running actions, prints the session
    folder and exits (for tests). Ctrl-C stops cleanly: final extraction, notes footer `[HH:MM:SS] Meeting ended`, lock released.
    `freefall meeting check` probes the stt server and the model endpoint and prints what will leave the Mac (only the model URL).
12. **Docs:** `docs/meeting-mode/README.md` with setup and run steps for macOS, including permissions (Microphone, Screen Recording;
    not Accessibility), whisper.cpp server on 127.0.0.1:8178, BlackHole fallback, config example, and a "not tested on macOS" note.

## Acceptance tests (pytest, must pass on Linux; files under tests/meeting/)

- **AT1 notes:** FakeSource + `fake:` stt over two short generated WAVs -> `notes.md` exists with mode 0600, header, and lines matching `^[dd:dd:dd] (Me|Room): ` in time order.
- **AT2 extract:** a fake OpenAI-compatible server on 127.0.0.1 returns 3 actions (coding, jira, email) -> 3 queued actions with correct kinds; a second identical reply adds 0 (dedupe); a fenced JSON reply parses; garbage reply adds 0 and does not raise.
- **AT3 egress:** with `llm_base_url=http://10.1.2.3:8888/v1`, a request to `https://api.openai.com/v1/chat/completions` raises `EgressRefused` without any socket connect (patch `socket.create_connection` to fail the test if called); requests to the configured origin and to 127.0.0.1 are allowed; `stt=openai:gpt-4o-mini-transcribe` is refused at start.
- **AT4 never act:** (a) static scan: no module in `src/freefall/meeting/` imports `freefall.act`, `freefall.point` or `freefall.brain.loop`; (b) with the lock active, `Executor.execute` on a click and a type command returns the refusal and a mock backend records zero calls; (c) `make_input_backend(live=True)` raises; (d) a session refuses mode `drive` and `background` while active; (e) after release, (b) behaves as before.
- **AT5 queue:** propose -> approve -> running -> done with a fake runner; reject; failure path; reload from `actions.jsonl` restores states.
- **AT6 coding:** argv for each CLI is a list whose task contains "--draft" instructions and no "merge"; with `auto_start_coding=false` a coding action stays `proposed` until approved; with a temp git repo and a fake CLI script, approval creates a worktree on `meeting/...` and runs the script there; empty `coding_repo` fails with a clear message.
- **AT7 jira:** draft file written and state `draft_ready`; approve with no command keeps `draft_ready` and runs nothing; approve with a fake command runs it once with fields filled.
- **AT8 email:** `.eml` has `X-Unsent: 1`, To, Subject; approve calls the opener (mocked) once; static scan finds no `smtplib`, `sendmail`, `send message` or `osascript` in `src/freefall/meeting/`.
- **AT9 panel:** server address is 127.0.0.1; GET without token -> 403; POST approve with token but no header -> 403; with both -> 200 and state changes.
- **AT10 CLI:** `freefall meeting start --audio fake:<wav> --stt fake:hello --llm-url http://127.0.0.1:<port>/v1 --no-panel --once` exits 0 and the session folder has notes and actions.
- **AT11 no regressions:** the existing suite has no new failures compared with the baseline on the same box.

## Out of scope / honest limits

- ScreenCaptureKit and microphone capture, the browser panel on macOS, and the real claude/codex/cursor-agent/acli CLIs cannot be exercised on the Linux build box. They are written against the documented APIs and covered only by fakes.
- No Swift app changes; no speaker diarization beyond Me vs Room.
- No real meeting, Healio, Wyanoke or patient content in fixtures. Use synthetic text only.
