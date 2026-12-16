# Security review of upstream Freefall (static, before running anything)

Reviewed: walidboulanouar/freefall at commit 3072660 (v0.2.0, 2026-12-16), forked as mskepner88/freefall.
Method: static reading of the source on a Linux build box. The installer, the app and the brain were **not** run on any Mac.
The Python test suite was run on the Linux box only, for a baseline.

## Verdict

No malware, hidden telemetry, obfuscated code or install-time network scripts were found. The code is unusually
defensive for a two-day-old project: exact dependency pins, an opt-in update check that cannot install anything
unsigned, a loopback-only MCP server with a bearer token, and no `eval`/`exec`/`shell=True`.

**It is not safe to run on a work MacBook with its defaults.** By default it streams the whole screen to OpenRouter
(Google model), sends safety-check frames to OpenAI, sends voice to OpenAI, and Live mode sends voice and screen to
Google. It is also not sandboxed and can control any app once granted Accessibility and Apple Events.

It is acceptable on the work MacBook only under all of these conditions:

1. Build from source at a reviewed commit of the fork (`scripts/install.sh`), never the upstream unsigned DMG, and never pull upstream changes without a fresh review.
2. Use meeting mode only (this branch). It never acts. The MacBook sends audio only to the brain on the Mac Studio over Tailscale; the Studio sends transcript text only to a model on itself (loopback).
3. Use local speech-to-text (`whisper-local` on 127.0.0.1, or the on-device `whisper:turbo`/`parakeet:v3` models). No API keys saved in the app.
4. Grant only Microphone and Screen Recording (needed for system audio). Do not grant Accessibility, Input Monitoring or Automation for meeting mode.
5. Leave "Check for Updates" off and confirmations on.
6. Confirm with Healio IT/security that a self-built, ad-hoc-signed app with Screen Recording and Microphone access is allowed on a managed work Mac, and that keeping call audio, transcripts and notes on the Mac Studio (Dave's machine) is acceptable (open decision).

## Red flags (plain words)

| # | Severity | Finding | Where |
|---|---|---|---|
| 1 | High (for work use) | Cloud by default: planner `openrouter:google/gemini-3.1-flash-lite`, decider `openai:gpt-6-luna`, speech-to-text `openai:gpt-4o-mini-transcribe`, Live `gemini-live:gemini-4-live`. Whole-screen frames, voice and accessibility text leave the Mac. | src/freefall/config.py:180, :181, :246, :258; README.md:430-447 |
| 2 | High (for work use) | Not sandboxed, with Apple Events automation and microphone entitlements. Once Accessibility is granted it can drive any app. Background mode acts by default in the app. | app/Resources/Freefall.entitlements:7-12; README.md:115, :453 |
| 3 | Medium | Confirmations before sending, deleting, paying and entering credentials can be turned off globally. | src/freefall/config.py:218; README.md:454 |
| 4 | Medium | Unsigned: local builds are ad-hoc signed; release DMGs are Developer-ID signed only when the maintainer's CI secrets exist. The upstream DMG needs a Gatekeeper override. | app/scripts/bundle.sh:72, :86, :92; .github/workflows/release.yml:37 |
| 5 | Medium | The app starts whatever Python path is written in `~/Library/Application Support/Freefall/brain.json`. Any process running as the user can repoint it and inherit the app's Screen Recording and Microphone grants. | app/Sources/FreefallClient/BrainProcess.swift:46-49; scripts/install.sh:82-83 |
| 6 | Medium | Run logs store prompts, typed text and model output in plain text under `runs/` (owner-only, mode 0600). Meeting content would land there too. | src/freefall/telemetry.py:1-6, :31-36 |
| 7 | Low | Optional local signing (`FREEFALL_LOCAL_SIGN=1`) creates a separate keychain with no auto-lock and keeps its password in a plain file. Off unless that variable is set. | app/scripts/local-identity.sh:21-48; app/scripts/bundle.sh:36-46 |
| 8 | Low | The ChatGPT-plan provider launches the Codex CLI under the user's ChatGPT sign-in, so screen data would go to OpenAI through that account if chosen. | src/freefall/providers/chatgpt.py:451 |
| 9 | Low | Less-known third-party hosts, used only if selected: api.typesafe.ai (Jev decider) and dashscope-intl.aliyuncs.com (Alibaba Qwen Live, Singapore). | src/freefall/decide/jev.py:51, :114; src/freefall/live/qwen.py:15 |
| 10 | Low | The update feed still points at the upstream repo. The check is opt-in and `update_keys.json` has no keys, so nothing can be verified or installed today, but if upstream adds keys and the check is turned on, the fork would offer upstream builds. | src/freefall/update.py:45; src/freefall/update_keys.json |
| 11 | Low | Source installs pull pinned versions from PyPI without hash checking (`pip install -e`). The hash lock is used only for the DMG brain. | scripts/install.sh:71-75; scripts/brain-lock.txt |
| 12 | Info | Project-risk signals: created 2026-12-15, ~12.3k stars and ~2.2k forks in about 30 hours, 43 commits (27 from the single maintainer, many very large squashed commits), marketing-heavy description. Treat as unproven; pin to reviewed SHAs. | git history; GitHub repo metadata |

## Checked and fine

- **Install-time code:** `scripts/install.sh` has no curl|sh, no sudo, and installs only into `.venv` in the clone, then writes `brain.json` (scripts/install.sh:14-84). There is no `setup.py` and no post-install hook (setuptools backend, pyproject.toml:1-3). The Swift package has no external dependencies. The Rust clients use crates.io only, enforced by cargo-deny (clients/deny.toml).
- **Network egress (complete host list from the source):** api.openai.com, api.anthropic.com, generativelanguage.googleapis.com, openrouter.ai, api.deepseek.com, ai-gateway.vercel.sh, api.typesafe.ai, dashscope-intl.aliyuncs.com (model providers, only the configured ones); huggingface.co (on-device speech model download, pinned revision plus SHA-256, src/freefall/audio/local_speech.py:243-277); api.github.com, github.com, objects/release-assets.githubusercontent.com (opt-in update check, src/freefall/update.py:56); localhost servers (Ollama, LM Studio, vLLM, whisper). Nothing else.
- **Callers cannot redirect data:** MCP callers and clients may pick only providers the user configured or loopback servers (src/freefall/safety/egress.py:82-94). A config file in the working directory may not set keys, endpoints or the decider (src/freefall/config.py:75-90). whisper-local refuses any non-loopback URL (src/freefall/audio/stt.py:223-245).
- **Keychain:** the app saves provider API keys in the login Keychain under its own service `ai.freefall.app`; the CLI only checks whether an item exists, without reading the value (src/freefall/cli.py:280-325). It does not read other apps' credential files (src/freefall/accounts.py:1-20).
- **Telemetry:** none remote. Local JSONL only (src/freefall/telemetry.py:1).
- **Auto-update:** opt-in check that only tells; downloads require an Ed25519-signed manifest and SHA-256 match, from GitHub hosts only (src/freefall/update.py:1-20, :279-293, :515). With no keys shipped, it refuses.
- **Listeners:** brain websocket binds 127.0.0.1 (src/freefall/cli.py:1351); MCP HTTP binds 127.0.0.1 and requires a 32+ character bearer token (src/freefall/mcp/__init__.py:26-29, :114).
- **Dependencies:** all exact pins (pyproject.toml), all well-known package names; no typosquats spotted. CI actions are pinned by commit SHA.
- **Code execution:** no `eval`, `exec`, `os.system`, `shell=True` or pickle in `src/`.

## Permissions it requests

| Permission | Why upstream asks | Needed for meeting mode? |
|---|---|---|
| Microphone | push-to-talk voice (Info.plist:37) | Yes (your side of the call) |
| Screen Recording | screen frames (Info.plist:35) | Yes: macOS gates ScreenCaptureKit system audio behind it. Meeting mode captures audio only, no frames. |
| Accessibility | press buttons and type (Info.plist:41) | No |
| Input Monitoring | listen-only event tap for the Esc-Esc kill switch (src/freefall/act/interrupt.py:3) | No |
| Automation (Apple Events) | control apps (Info.plist:39) | No (email drafts open through Launch Services, not Apple Events) |
