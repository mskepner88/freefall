#!/bin/sh
# Install or remove the user-level LaunchAgent for the Freefall Meeting brain on Mac Studio.
# Keeps `freefall meeting serve` running quietly on 127.0.0.1:8790 with parakeet:v3 preloaded.
#
# Usage (run on Mac Studio):
#   scripts/meeting-studio-launchagent.sh install    # reads token from ~/.config/freefall/meeting.token (0600)
#   scripts/meeting-studio-launchagent.sh uninstall
#   scripts/meeting-studio-launchagent.sh status
set -eu

LABEL="com.freefall.meeting-brain"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TOKEN_FILE="$HOME/.config/freefall/meeting.token"
WRAPPER="$HOME/.config/freefall/run-meeting-brain.sh"
LOG_OUT="$HOME/Library/Logs/freefall-meeting-brain.log"
MODEL="${FREEFALL_MEETING_LLM_MODEL:-gemma4:26b-mlx}"
STT="${FREEFALL_MEETING_STT:-mlx-whisper}"
PORT="${FREEFALL_MEETING_PORT:-8790}"
JIRA_PROJECT="${FREEFALL_MEETING_JIRA_PROJECT:-H5}"
JIRA_ENV_FILE="$HOME/.config/freefall/jira.env"
CALENDAR_ENV_FILE="$HOME/.config/freefall/calendar.env"
CEREBRAS_ENV_FILE="$HOME/.config/freefall/cerebras.env"

case "${1:-status}" in
  install)
    if [ ! -f "$TOKEN_FILE" ]; then
      echo "error: create $TOKEN_FILE (chmod 600) with your 32+ char shared token first." >&2
      echo "  mkdir -p ~/.config/freefall && chmod 700 ~/.config/freefall" >&2
      echo "  python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > $TOKEN_FILE && chmod 600 $TOKEN_FILE" >&2
      exit 1
    fi
    chmod 600 "$TOKEN_FILE"
    mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$(dirname "$WRAPPER")"

    JIRA_EXPORTS=""
    if [ -f "$JIRA_ENV_FILE" ]; then
      chmod 600 "$JIRA_ENV_FILE"
      JIRA_EXPORTS="export FREEFALL_MEETING_JIRA_PROJECT=\"$JIRA_PROJECT\"
export FREEFALL_MEETING_JIRA_COMMAND='[\"$REPO_DIR/.venv/bin/python\",\"$REPO_DIR/scripts/meeting-jira-create.py\",\"--project\",\"{project}\",\"--title\",\"{title}\",\"--details\",\"{details}\"]'"
    fi

    CALENDAR_EXPORTS=""
    if [ -f "$CALENDAR_ENV_FILE" ]; then
      chmod 600 "$CALENDAR_ENV_FILE"
      CALENDAR_EXPORTS="export FREEFALL_MEETING_CALENDAR_COMMAND='[\"$REPO_DIR/.venv/bin/python\",\"$REPO_DIR/scripts/meeting-outlook-calendar.py\"]'"
    fi

    LLM_EXPORTS=""
    LLM_FLAGS="--llm-url http://127.0.0.1:11434/v1 --llm-model \"$MODEL\" --reasoning-effort none"
    if [ -f "$CEREBRAS_ENV_FILE" ]; then
      chmod 600 "$CEREBRAS_ENV_FILE"
      LLM_EXPORTS=". \"$CEREBRAS_ENV_FILE\"
export CEREBRAS_API_KEY"
      LLM_FLAGS="--llm-url https://api.cerebras.ai/v1 --llm-model \"\${CEREBRAS_CHAT_MODEL:-gpt-oss-120b}\" --llm-key-env CEREBRAS_API_KEY --reasoning-effort low --polish"
    fi

    cat > "$WRAPPER" <<EOF
#!/bin/sh
set -eu
export FREEFALL_MEETING_TOKEN="\$(tr -d '\r\n' < "$TOKEN_FILE")"
$JIRA_EXPORTS
$CALENDAR_EXPORTS
$LLM_EXPORTS
exec "$REPO_DIR/.venv/bin/freefall" meeting serve \\
  --host 127.0.0.1 \\
  --port "$PORT" \\
  --stt "$STT" \\
  $LLM_FLAGS \\
  --speaker-id \\
  --factcheck
EOF
    chmod 700 "$WRAPPER"

    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$WRAPPER</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG_OUT</string>
    <key>StandardErrorPath</key>
    <string>$LOG_OUT</string>
</dict>
</plist>
EOF
    launchctl unload "$PLIST" 2>/dev/null || true
    launchctl load -w "$PLIST"
    echo "installed and started $LABEL (log: $LOG_OUT)"
    ;;
  uninstall)
    launchctl unload "$PLIST" 2>/dev/null || true
    rm -f "$PLIST" "$WRAPPER"
    echo "unloaded and removed $LABEL"
    ;;
  status)
    launchctl list | grep "$LABEL" || echo "$LABEL is not loaded"
    ;;
  *)
    echo "usage: $0 {install|uninstall|status}" >&2
    exit 2
    ;;
esac
