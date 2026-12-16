# Freefall Meeting Mode (Two Machines)

Run Freefall during a Zoom or video call as a quiet assistant in the room. It records timestamped rolling notes, extracts action items with a local model, checks every action through a two-stage safety gate, and queues approved work in the background.

**Meeting mode never touches the mouse or keyboard.** Both `serve` and `client` hold `MeetingLock` for their entire run, refusing OS input execution, live input backends, and `drive` / `background` session modes.

## Architecture

- **MacBook (thin client):** `freefall meeting client` captures microphone (`Me`) and system audio (`Room`), streams raw 16 kHz mono PCM16 chunks over Tailscale to the brain, opens the live approval panel in the browser, and opens approved email drafts locally as unsent compose windows.
- **Mac Studio (brain):** `freefall meeting serve` binds only to a Tailscale IP (`100.64.0.0/10` or `fd7a:115c:a1e0::/48`) or loopback (`127.0.0.1` / `::1`), transcribes locally, writes private rolling notes (`0700` folder, `0600` files), runs local action extraction and safety review, manages the persistent action queue, and serves the live SSE panel.
- **Data boundary:** Audio leaves the MacBook only to the configured brain URL. Transcript text leaves the brain only to the configured local model endpoint (loopback by default). Nothing is written to `runs/`.

## 1. Install from source (both machines)

Build from a reviewed commit of your fork rather than an upstream unsigned DMG:

```bash
git clone https://github.com/mskepner88/freefall.git
cd freefall
git checkout forge/meeting-mode

# Brain (Mac Studio): core dependencies
python3 -m venv .venv
.venv/bin/pip install -e .

# Laptop (MacBook): add the voice extra for sounddevice mic capture
.venv/bin/pip install -e '.[voice]'
```

## 2. Generate the shared bearer token

Every HTTP and SSE endpoint on the brain requires a 32+ character bearer token. Never put the token inside `config.toml`; store it in an environment variable (`FREEFALL_MEETING_TOKEN` by default) on both machines:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Export the same value in both shells (or inject via your secret manager):

```bash
export FREEFALL_MEETING_TOKEN="paste-your-32-plus-char-token-here"
```

## 3. Permissions (TCC)

- **MacBook (laptop client):**
  - **Microphone:** Required (captures your voice labeled `Me`).
  - **Screen Recording:** Required when using `--audio mac` (macOS gates ScreenCaptureKit system audio behind Screen Recording; meeting mode captures audio only and discards video).
  - **Do NOT grant** Accessibility, Input Monitoring, or Automation (Apple Events) for meeting mode.
- **Mac Studio (brain):**
  - **No macOS TCC permissions are needed.** The brain receives audio over Tailscale and never captures the screen or injects input.

## 4. Local services on the brain (Mac Studio)

### Local Whisper server (`127.0.0.1:8178`)

Start a loopback-only OpenAI-compatible Whisper server (such as `whisper-server` from `whisper.cpp` or `faster-whisper-server`) listening on `127.0.0.1:8178`:

```bash
# Example with whisper.cpp server bound to loopback only:
whisper-server --host 127.0.0.1 --port 8178 -m /path/to/ggml-base.en.bin
```

Alternatively, install the `local-stt` extra on Python 3.12 or 3.13 and set `stt = "whisper:turbo"` or `stt = "parakeet:v3"` for in-process on-device transcription. Cloud STT specs (`openai:`, `gemini:`, `groq:`, `deepseek:`) are refused at startup.

### Local model server (`127.0.0.1:11434/v1`)

Meeting mode calls any OpenAI-compatible `/chat/completions` endpoint bound to loopback by default:

- **Ollama:** `http://127.0.0.1:11434/v1` (default)
- **LM Studio:** `http://127.0.0.1:1234/v1`
- **mlx_lm.server:** `http://127.0.0.1:8080/v1`

Verify your model is served on loopback before starting the brain.

## 5. Configuration examples

Meeting mode reads only the `[meeting]` table in `~/.config/freefall/config.toml` (or an explicit `--config PATH`), plus `FREEFALL_MEETING_*` environment variables (environment wins). A `./freefall.toml` in the working directory is never allowed to set meeting keys.

### Brain (`~/.config/freefall/config.toml` on Mac Studio)

```toml
[meeting]
host = "100.91.1.5"
port = 8790
token_env = "FREEFALL_MEETING_TOKEN"

stt = "whisper-local"
llm_base_url = "http://127.0.0.1:11434/v1"
llm_model = "qwen3:30b"
# Optional small local model for stage-2 safety review (empty = rule list only):
reviewer_model = ""

notes_dir = "~/FreefallMeetings"
extract_every_seconds = 60
context_minutes = 10
wake_word = "freefall"

coding_cli = "claude" # claude | codex | cursor-agent
coding_repo = "~/projects/your-repo"
auto_start_coding = false

jira_project = "ENG"
# Optional argv template executed only after explicit approval:
jira_command = []
```

### Laptop (`~/.config/freefall/config.toml` on MacBook)

```toml
[meeting]
server = "http://100.91.1.5:8790"
token_env = "FREEFALL_MEETING_TOKEN"
audio = "mac" # mac | mic | blackhole | fake:<me.wav>[,<room.wav>]
chunk_seconds = 10
```

## 6. Running a meeting

### Verify egress and connectivity first

Run on either machine to print exactly what leaves that machine and probe configured endpoints:

```bash
.venv/bin/freefall meeting check
```

### Start the brain (Mac Studio)

```bash
export FREEFALL_MEETING_TOKEN="..."
.venv/bin/freefall meeting serve
```

> **Shared Mac Studio / Tailscale ACL note:** If Tailscale ACLs restrict port `8790` on the Mac Studio (or if you prefer not to expose port `8790` to other tailnet nodes), bind the brain to `127.0.0.1` on the Studio and pass `--ssh` on the MacBook client so it manages the encrypted loopback tunnel automatically:
>
> ```bash
> # On Mac Studio:
> FREEFALL_MEETING_TOKEN="..." .venv/bin/freefall meeting serve --host 127.0.0.1 --port 8790 --stt parakeet:v3 --llm-model gemma4:26b-mlx
>
> # On MacBook (single command, optional --ptt for silent Spacebar push-to-talk):
> FREEFALL_MEETING_TOKEN="..." .venv/bin/freefall meeting client --ssh <user>@100.91.1.5 --audio mac --ptt
> ```

### Start the client (MacBook)

#### Option 1: Pure-Swift Menu-Bar App (`FreefallMeeting.app`, recommended)

Build and launch the standalone macOS menu-bar app (zero Python needed on the MacBook; never requests Accessibility, Input Monitoring, or Apple Events):

```bash
cd meeting-app
scripts/bundle.sh
open build/FreefallMeeting.app
```

- Open **Settings** from the menu-bar icon, paste (or generate) your 32+ character shared token (saved to macOS Keychain), and pick **SSH Tunnel** (`<user>@100.91.1.5:8790`) or **Direct Tailscale URL**.
- Press `Option+Shift+M` (or click **Start Meeting**) to start/stop recording; a Wispr Flow–style floating pill appears at the bottom of the screen with live mic levels, elapsed time, **Command (PTT)** (`Option+Shift+Space`), and one-click **Panel** access.
- To keep the brain running quietly in the background on Mac Studio, use `scripts/meeting-studio-launchagent.sh install`.

#### Option 2: Python CLI client

```bash
export FREEFALL_MEETING_TOKEN="..."
.venv/bin/freefall meeting client
```

The client opens the live view (`http://<brain-tailscale-ip>:8790/panel`) in your browser once. The panel sets an `HttpOnly`, `SameSite=Strict` session cookie and connects to `/events` over Server-Sent Events to show live activity, rolling transcript lines, queued actions, safety decisions, and one-tap **Approve** / **Reject** controls.

### Single-machine mode (solo use and offline tests)

```bash
.venv/bin/freefall meeting start --audio mac
```

## 7. Owner-only voice commands and safety

- Transcript lines are labeled `Me` (your mic) or `Room` (system audio).
- `Room` lines are context only and can never issue commands, approve, reject, or start anything.
- Prefix a `Me` request with the wake word (default `"Freefall, file a Jira card for the login bug"`) or hold push-to-talk (`ptt=1`) to issue a command.
- Say `"Freefall, go ahead"` or `"Freefall, approve that"` (or tap **Approve** in the panel) to approve the newest waiting action. Say `"Freefall, cancel that"` to reject it.
- Before any action runs, the two-stage safety check refuses outbound mail/chat transmission, purchases, file/branch deletion, pushes to default branches, PR merges, credential entry, or paths outside `coding_repo`, and escalates actions mentioning production, customers, patients, PHI, secrets, or tokens.
- Approved email actions open as unsent `.eml` compose windows (`X-Unsent: 1`) on your MacBook; Freefall never sends email.
- Approved coding actions run in a new git worktree on `meeting/<yyyymmdd>-<slug>` and are instructed to open a draft PR only (`gh pr create --draft`), never merge.

## 8. BlackHole fallback (if ScreenCaptureKit audio is unavailable)

If you prefer not to grant Screen Recording permission or run into a ScreenCaptureKit issue:

1. Install **BlackHole 2ch** (`brew install blackhole-2ch`).
2. Open **Audio MIDI Setup**, create a **Multi-Output Device** combining your speakers/headphones and **BlackHole 2ch**, and select it as Zoom's speaker output.
3. Run the laptop client with `--audio blackhole` (or set `audio = "blackhole"` in `[meeting]`).

## macOS pieces not tested

The automated pytest suite (`tests/meeting/`) verifies all core logic, egress enforcement, acting lock, queue persistence, dispatchers, HTTP/SSE auth, owner-only commands, safety checks, and end-to-end flows using synthetic WAV fixtures, fake STT, and local loopback HTTP servers. The following macOS and live-network pieces were written against documented APIs and are covered by fakes only (not exercised live in automated tests):

- ScreenCaptureKit live system-audio capture (`MacAudioSource`) and live `sounddevice` microphone/BlackHole capture (`MicSource`, `BlackHoleSource`).
- Opening the live approval panel and `.eml` compose windows via macOS Launch Services (`open`).
- Real two-machine Tailscale transport between the MacBook and Mac Studio.
- Real `claude`, `codex`, `cursor-agent`, and Jira CLI invocations against live repositories and issue trackers.
