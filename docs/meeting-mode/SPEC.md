# Spec: Meeting mode (two machines)

Goal: run Freefall during a Zoom (or any) call as a quiet assistant in the room. It keeps running timestamped notes,
pulls out action items with a local model, and queues each action for background work while the meeting goes on.
It never touches the mouse or keyboard.

## Architecture

- **Laptop (thin client, the MacBook):** `freefall meeting client`. Captures microphone and system audio (Zoom),
  streams audio chunks to the brain, opens the approval panel, and opens approved email drafts locally. Never acts.
- **Brain (the Mac Studio):** `freefall meeting serve`. Receives audio, transcribes locally, keeps the rolling notes,
  extracts action items with a model on the same machine (loopback by default), runs the background queue and
  dispatchers, and serves the panel and API.
- **Link:** HTTP over Tailscale (WireGuard-encrypted). The brain binds only to a Tailscale address (100.64.0.0/10 or
  fd7a:115c:a1e0::/48) or loopback, never 0.0.0.0, and every request needs a bearer token.
- **What leaves each machine:** the laptop sends audio only to the configured brain URL. The brain sends transcript
  text only to the configured model endpoint (default loopback on the brain). Nothing else, except subprocesses the
  user approves (coding CLIs, a Jira command) which are the user's explicit action.

## Scope

New package `src/freefall/meeting/`, a `freefall meeting` CLI subcommand (`serve`, `client`, `check`, `start`), docs and tests.
Python only, standard library HTTP server and `httpx` client (both already available). No Swift app changes in this pass.
Do not change upstream behavior outside meeting mode, except the acting lock in item 7.

## Design

1. **Config** (`meeting/config.py`): `MeetingConfig` dataclass from the user config's `[meeting]` table and `FREEFALL_MEETING_*`
   environment variables (environment wins). A working-directory config may not set any meeting key. Fields and defaults:
   - brain: `llm_base_url = "http://127.0.0.1:11434/v1"` (OpenAI-compatible; Ollama on the brain; LM Studio is `:1234`, mlx_lm.server `:8080`),
     `llm_model = "qwen3:30b"`, `llm_key_env = ""` (optional env var name, never a value)
   - brain: `stt = "whisper-local"`; allowed: `whisper-local[:model]`, `whisper:small`, `whisper:turbo`, `parakeet:v3`, `canary:180m-flash`, `fake:<text>` (tests)
   - brain: `notes_dir = ~/FreefallMeetings`, `extract_every_seconds = 60`, `context_minutes = 10`
   - brain: `host = ""` (required for serve; e.g. the brain's Tailscale IP), `port = 8790`
   - both: `token_env = "FREEFALL_MEETING_TOKEN"` (name of the env var holding a 32+ character shared token; never stored in config)
   - laptop: `server = ""` (e.g. `http://100.91.1.5:8790`), `audio = "mac"` (mic + system), or `"mic"`, `"blackhole"`, `"fake:<a.wav>[,<b.wav>]"`, `chunk_seconds = 10`
   - brain: `coding_cli = "claude"` (one of `claude`, `codex`, `cursor-agent`), `coding_repo = ""` (local git clone on the brain), `auto_start_coding = false`
   - brain: `jira_command = []` (argv template with `{title}`, `{details}`, `{project}`), `jira_project = ""`
2. **Egress guard** (`meeting/egress.py`): `guarded_client(allowed_origins)` returns an `httpx` client whose transport refuses any
   request whose scheme+host+port is not in the allowed set and not a literal loopback address (127.0.0.0/8, ::1), raising
   `EgressRefused` before any socket opens. The brain allows only the `llm_base_url` origin (+ loopback stt); the laptop
   allows only the `server` origin. A cloud speech-to-text spec (`openai:`, `gemini:`, `groq:`, `deepseek:`, anything not in
   the allowed list) is refused at start.
3. **Audio** (`meeting/audio.py`, laptop): `AudioSource` yields `Chunk(source, t_start, pcm16_mono_16k)`, source `"me"` (mic) or `"room"` (system).
   - `MacAudioSource`: system audio via ScreenCaptureKit (`SCStream`, `capturesAudio=True`, `excludesCurrentProcessAudio=True`,
     macOS 13+) through the existing `pyobjc-framework-ScreenCaptureKit` dependency; mic via `sounddevice` (existing `voice` extra).
     Resample to 16 kHz mono PCM16. Lazy imports, macOS only.
   - `BlackHoleSource`: fallback, reads a `sounddevice` input whose name contains "BlackHole" plus the mic.
   - `MicSource` (mic only) and `FakeSource` (WAV files, fast, for tests).
4. **Transcription** (`meeting/transcribe.py`, brain): reuse `freefall.audio.stt.make_stt` with the meeting spec; produce `Segment(t, source, text)`; skip empty text.
5. **Notes** (`meeting/notes.py`, brain): session folder `<notes_dir>/YYYY-MM-DD-HHMM/` (mode 0700) with `notes.md` (mode 0600):
   header `# Meeting YYYY-MM-DD HH:MM`, then one flushed line per segment: `[HH:MM:SS] Me: text` / `[HH:MM:SS] Room: text`;
   queued actions add `[HH:MM:SS] ACTION #n (kind): title`; stop adds `[HH:MM:SS] Meeting ended`. No transcript text in `runs/`.
6. **Action extraction** (`meeting/extract.py`, brain): every `extract_every_seconds`, POST the last `context_minutes` of transcript to
   `<llm_base_url>/chat/completions` (non-streaming, temperature 0, 60 s timeout) through the guarded client, asking for JSON
   `{"actions":[{"kind":"coding|jira|email|note","title":str,"details":str,"owner":str|null,"to":[str]|null}]}`.
   Accept fenced JSON; drop malformed items; dedupe by normalized title; at most 5 new per call. Errors are logged; the meeting continues.
   **Only the owner gives commands:** transcript lines are labeled `Me` (laptop mic) or `Room` (system audio, everyone else).
   `Room` lines are context only. A *command* is a `Me` line that starts with the wake word (`wake_word = "freefall"`, case-insensitive,
   leading punctuation ignored) or arrives while push-to-talk is held (client sends `ptt=1` on the chunk). Commands are sent to the model
   as commands; everything else only yields *proposed* actions. "go ahead" / "approve that" as a command approves the newest action that
   is waiting for approval; "cancel that" rejects it. No Room line can approve, reject or start anything.
7. **Never act** (`freefall/safety/meeting_lock.py`): process-wide `MeetingLock` (`activate()`, `release()`, `active()`), activated by
   both `serve` and `client` for their whole run. While active: `freefall.act.executor.Executor.execute` returns an error result
   `"refused: meeting mode never acts"` and calls nothing on its backend; `freefall.act.backend.make_input_backend(live=True)`
   raises `RuntimeError`; `freefall.server.session` refuses `drive` and `background` modes. The meeting package must not import
   `freefall.act`, `freefall.point` or `freefall.brain.loop`.
8. **Queue** (`meeting/queue.py`, brain): `ActionQueue` persisted as append-only `actions.jsonl` in the session folder, rebuilt on load.
   States `proposed -> approved -> running -> done | failed`, `proposed -> rejected`, and `draft_ready`. Worker pool of 2 runs
   approved actions. Coding is auto-approved only when `auto_start_coding`; Jira and email never; `note` is recorded only.
9. **Dispatchers** (`meeting/dispatch.py`, brain), argv lists only (never `shell=True`), trimmed env, timeouts:
   - **Coding:** new git worktree of `coding_repo` on branch `meeting/<yyyymmdd>-<slug>` under the session folder, then
     `claude -p <task>` / `codex exec <task>` / `cursor-agent -p <task>` there. Task = title + details + "Work only on this branch.
     When done, push this branch and open a DRAFT pull request with gh pr create --draft. Never merge, never push to the default
     branch." Log to `coding-<n>.log`. Refuse when `coding_repo` is empty or not a git repo. The dispatcher never runs `gh pr merge`.
   - **Jira:** write `jira-<n>.md`, state `draft_ready`. On approval run `jira_command` if set (fields filled), else stay `draft_ready`.
   - **Email:** write `email-<n>.eml` with `X-Unsent: 1`, To, Subject, body; state `draft_ready`. Approval marks it `approved`;
     the laptop client downloads it (`GET /actions/<id>/draft`) and opens it locally (`open` on macOS, `xdg-open` on Linux) as an
     unsent compose window, then reports `done`. No SMTP, `smtplib`, AppleScript send or mail API anywhere in the package.
10. **Brain server** (`meeting/server.py`): standard-library threaded HTTP server.
    - Bind check: `host` must be a literal IP in 100.64.0.0/10, fd7a:115c:a1e0::/48 or loopback; anything else (0.0.0.0, ::, LAN, names) is refused.
    - Auth: every endpoint needs `Authorization: Bearer <token>` (constant-time compare), except `GET /panel?token=...`, which sets an
      HttpOnly, SameSite=Strict cookie and redirects to `/panel`; cookie requests that change state also need `X-Freefall-Panel: 1`. Missing token -> 401.
      Serve refuses to start without a 32+ character token.
    - Endpoints: `POST /audio?source=me|room&t=<secs>` (raw PCM16 mono 16 kHz body, max 2 MB) -> 202, transcribed on a worker thread;
      `GET /actions`; `POST /actions/<id>/approve`; `POST /actions/<id>/reject`; `POST /actions/<id>/done`; `GET /actions/<id>/draft`;
      `GET /notes` (last 200 lines); `GET /panel` (small HTML page listing actions newest first with kind, title, state and
      one-tap Approve / Reject buttons, refreshing every 3 s); `GET /health`.
11. **Laptop client** (`meeting/client.py`): reads chunks from the audio source and POSTs them through the guarded client (retries with backoff,
    drops chunks older than 2 minutes); opens `<server>/panel?token=...` in the browser once; polls `/actions` every 3 s and opens
    approved email drafts locally, then POSTs `done`.
12. **CLI:** `freefall meeting serve [--host IP] [--port N] [--stt SPEC] [--llm-url URL] [--llm-model NAME] [--notes-dir DIR]`;
    `freefall meeting client --server URL [--audio SPEC] [--no-panel] [--once]` (`--once`: send all fake/WAV audio, wait until the server's
    queue is idle, exit); `freefall meeting check` (on either machine: prints what leaves this machine and probes the configured endpoints);
    `freefall meeting start` runs serve on 127.0.0.1 and client in one process (single-machine mode, for tests and solo use).
13. **Docs:** `docs/meeting-mode/README.md`: how to run on both machines (install, token, permissions: laptop Microphone + Screen Recording only;
    brain needs no TCC permissions), local Whisper server on the brain at 127.0.0.1:8178, model server on the brain, BlackHole fallback,
    config examples, and a clear "macOS pieces not tested" note.

14. **Live view** (`meeting/events.py` + server): an in-process event bus. The brain publishes `segment`, `action` (new or state change),
    `activity` (what the brain is doing now: transcribing, extracting, running action #n, reviewing), and `safety` events. `GET /events`
    is a Server-Sent Events stream (same auth as other endpoints, heartbeat every 15 s, last 200 events replayed on connect with
    `Last-Event-ID` support). `/panel` becomes the live view: current activity line, live transcript tail, queue, finished actions and
    approvals, updated from `/events` without polling. The laptop client opens it in a small browser window; it can be screen-shared.
15. **Safety check before every action** (`meeting/safety.py`): before any dispatcher runs, (a) a rule list refuses or escalates:
    refuse anything that would send an email or message, make a payment or purchase, delete files or branches, push to a default
    branch, merge a PR, enter credentials, or touch a repo outside `coding_repo`; escalate (needs a spoken "go ahead" or a panel tap even
    when `auto_start_coding` is on) anything mentioning production, customers, patients, PHI, secrets or tokens; then (b) an optional
    small local reviewer model (`reviewer_model`, same loopback endpoint, empty = off) answers `{"verdict":"allow|escalate|refuse","reason":str}`.
    The stricter of the two wins; reviewer errors count as `escalate`. Every decision is a `safety` event and is written to `actions.jsonl`.
    (Skydive's activation-probe classifier is not reproducible with local models and is not attempted.)

## Skydive demo feature map

Source: the OpenAI "Skydive" launch transcript. Mapped to this two-machine design (MacBook client, Mac Studio brain).

| Demonstrated feature | Decision | Reason |
|---|---|---|
| Always-listening voice control, "Hey Skydive" | **In** (items 6, 11) | Wake word or push-to-talk from the owner's mic only; Room audio is context. |
| Tells commands from background conversation | **In** (item 6) | Done with Me/Room labels plus wake word, not model guesswork; more predictable on a work call. |
| Live notes while people talk | **In** (items 4-5) | Core of meeting mode. |
| Drafting an email, then waiting for "go ahead and send it" | **In, changed** (items 9, 15) | Emails are drafts opened on the MacBook; Freefall never sends. "Go ahead" approves the draft step only. |
| Higher-level tasks end to end while you steer | **In** (items 8-9, 15) | Background coding (draft PRs) and Jira drafts, steered by approve/reject/cancel. |
| Two-stage safety check before actions | **In, changed** (item 15) | Rule list plus small local reviewer; the activation probe is not reproducible. |
| Seeing what it is doing as it works | **In** (item 14) | Live view over Tailscale with activity, queue and approvals. |
| Drawing ideas live in Excalidraw while people talk | **Phase 2 (next PR)** | Live Mermaid/Excalidraw diagrams from the transcript with voice edits ("make that red", "bigger", "remove that"); needs a vendored renderer and a diagram-edit grammar. Follow-up issue. |
| Drawing anywhere on the screen (labels, winning move, ideas) | **Phase 2 (next PR)** | Transparent click-through overlay on the MacBook (AppKit) driven by brain draw events; macOS-only, needs native code. Follow-up issue. |
| Write in red / bigger / get rid of that (on-screen ink) | **Phase 2** | Same overlay plus the diagram edit grammar. |
| Using any app: Gmail, Illustrator, Premiere, Photo Booth, Finder video scrubbing, unseen apps | **Phase 2, design only** | Needs a MacBook screen stream to the brain and a click relay back, which conflicts with "never act during a call". Interfaces below; not built. |
| Hanging up / ending the call for you | **Not a goal** | Acting in Zoom during a call is out of scope by rule. |
| 300+ clicks per minute "fastest" mode | **Not a goal** | Speed for its own sake; local models on the Studio cannot and need not match it. |
| Playing games (2048) live | **Not a goal** | No value for meetings. |
| Webcam scenes (rock-paper-scissors, labels over people, auto photo) | **Not a goal** | Camera understanding is out of scope for meeting notes. |
| No retention / no training on audio and video | **In, local** | Everything stays on the owner's machines; notes are kept on purpose, audio chunks are not stored. |

## Phase 2 interfaces (design only, not built in this PR)

- `ScreenStream` (laptop -> brain): `POST /screen` JPEG frames at most 2 fps from one chosen app window (ScreenCaptureKit window filter), only while the user has turned on "Share screen with brain" in the live view; never during meeting mode by default.
- `ActionRelay` (brain -> laptop): the brain sends upstream Freefall command lines (`click #N`, `type "..."`, `press cmd+s`) over `/events` as `relay` events; the laptop executes them with the existing `freefall.act` executor only when the MeetingLock is off, the user enabled Drive for that session, and each risky line passed item 15 and a tap.
- `DrawLayer` (brain -> laptop): `draw` events (`{"op":"ink|text|box|arrow|clear","points":[...],"color":str,"size":int,"id":str}`) rendered by a transparent, click-through, always-on-top overlay window; `clear` by id or all. Never takes input focus.
- `Diagram` (brain -> laptop): `diagram` events carrying full Mermaid source plus a version; voice edits are commands mapped to ops (`recolor`, `resize`, `remove`, `add`, `connect`) applied to a node-id model on the brain, then re-emitted.

## Acceptance tests (pytest, must pass on Linux; files under tests/meeting/)

- **AT1 notes:** FakeSource + `fake:` stt -> `notes.md` mode 0600, header, lines matching `^\[\d\d:\d\d:\d\d\] (Me|Room): ` in order.
- **AT2 extract:** fake OpenAI-compatible server on 127.0.0.1 returns coding, jira and email actions -> 3 queued with right kinds; same reply again adds 0; fenced JSON parses; garbage adds 0 without raising.
- **AT3 egress:** client allowed `http://10.1.2.3:8888`: a request to `https://api.openai.com/...` raises `EgressRefused` and `socket.create_connection` is never called; allowed origin and 127.0.0.1 pass; `stt=openai:gpt-4o-mini-transcribe` refused at start.
- **AT4 never act:** (a) static scan of `src/freefall/meeting/` imports; (b) lock active: `Executor.execute` on click and type returns the refusal, mock backend gets zero calls; (c) `make_input_backend(live=True)` raises; (d) session refuses `drive`/`background`; (e) after release, (b) works as before.
- **AT5 queue:** propose/approve/running/done with a fake runner; reject; failure; reload from `actions.jsonl`.
- **AT6 coding:** argv per CLI is a list, task mentions `--draft`, never "merge" as a command; `auto_start_coding=false` keeps it `proposed`; temp git repo + fake CLI script: approval makes a worktree on `meeting/...` and runs there; empty repo setting fails clearly.
- **AT7 jira:** draft written, `draft_ready`; approve without command runs nothing; with a fake command runs once with fields.
- **AT8 email:** `.eml` has `X-Unsent: 1`, To, Subject; static scan finds no `smtplib`, `sendmail`, `osascript` or "send message" in `src/freefall/meeting/`; client opens an approved draft via a mocked opener and posts done.
- **AT9 server:** bind refuses `0.0.0.0`, `192.168.1.5`, `example.com`; accepts `127.0.0.1` and `100.91.1.5` (validation only); no token -> 401; wrong token -> 401; panel cookie POST without `X-Freefall-Panel` -> 403; short token refused at start.
- **AT10 end to end:** serve on 127.0.0.1 (fake stt, fake model server) + `client --audio fake:<wav> --once`: notes and actions exist on the server side; `freefall meeting start --audio fake:<wav> --stt fake:hello --llm-url http://127.0.0.1:<port>/v1 --no-panel --once` exits 0.
- **AT12 owner-only commands:** a Room line "freefall send the email" and a Room "go ahead" change nothing; a Me line "Freefall, file a Jira card for the login bug" yields a jira action; Me "go ahead" approves the newest waiting action; a Me line without the wake word yields only proposals; ptt=1 without the wake word counts as a command.
- **AT13 live view:** connecting to `/events` with the token receives replayed events then a new `action` event within 2 s of a queue change; without token -> 401; `Last-Event-ID` replays only newer events.
- **AT14 safety:** rules refuse "merge the PR", "send the email now" and "delete the branch" actions; escalate "fix the production login for patients" even with `auto_start_coding=true`; a fake reviewer returning refuse wins over rule allow; reviewer timeout -> escalate; every decision appears as a `safety` event.
- **AT11 no regressions:** the existing suite has no new failures against the baseline on the same box.

## Out of scope / honest limits

- ScreenCaptureKit and mic capture, the browser panel on macOS, the Tailscale link between real machines, and the real claude/codex/cursor-agent/acli CLIs cannot be exercised on the Linux build box; they are written against documented APIs and covered by fakes only.
- No Swift app changes; no diarization beyond Me vs Room. Synthetic fixtures only (no meeting, Healio, Wyanoke or patient content).
