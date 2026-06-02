#!/bin/sh
# Claude Sessions Dashboard — installer for macOS / Linux
# POSIX-sh compatible. Does NOT require root.
# Usage: sh install.sh [--port PORT]
#
# Does NOT modify any system files or VS Code config — prints snippets to paste.

set -e

PORT=3456
while [ "$#" -gt 0 ]; do
    case "$1" in
        --port) PORT="$2"; shift 2 ;;
        *)      echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVER_PY="$REPO_DIR/server.py"

# ─── banner ───────────────────────────────────────────────────────────────────

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║        Claude Sessions Dashboard  —  local installer         ║"
echo "║  100 % local · no dependencies · Claude Code only           ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# ─── verify server.py present ─────────────────────────────────────────────────

if [ ! -f "$SERVER_PY" ]; then
    echo "ERROR: server.py not found at $SERVER_PY" >&2
    echo "       Run this script from inside the cloned repository." >&2
    exit 1
fi

echo "[1/4] Repository: $REPO_DIR"

# ─── check python3 ────────────────────────────────────────────────────────────

echo "[2/4] Checking prerequisites..."

if command -v python3 >/dev/null 2>&1; then
    PY_VERSION=$(python3 --version 2>&1)
    echo "      python3 : found  ($PY_VERSION)"
else
    echo ""
    echo "ERROR: 'python3' was not found on your PATH." >&2
    echo "       macOS  : brew install python  (https://brew.sh)" >&2
    echo "       Linux  : sudo apt install python3  (or equivalent)" >&2
    echo ""
    exit 1
fi

if command -v claude >/dev/null 2>&1; then
    CLAUDE_VERSION=$(claude --version 2>&1 || true)
    echo "      claude  : found  ($CLAUDE_VERSION)"
else
    echo ""
    echo "WARNING: 'claude' CLI not found. The dashboard is only useful with"
    echo "         Claude Code installed: https://claude.ai/claude-code"
    echo "         Continuing anyway..."
    echo ""
fi

# ─── VS Code keybinding snippet ───────────────────────────────────────────────

echo ""
echo "[3/4] VS Code keybinding snippet"
echo "      Add this to keybindings.json (Cmd/Ctrl+Shift+P → 'Open Keyboard"
echo "      Shortcuts (JSON)' — the {} icon in the top-right):"
echo ""
cat <<SNIPPET
  {
    "key": "ctrl+alt+d",
    "command": "simpleBrowser.show",
    "args": "http://localhost:${PORT}/?root=\${workspaceFolder}"
  }
SNIPPET
echo ""

# ─── autostart guidance ───────────────────────────────────────────────────────

echo "[4/4] Autostart guidance"
echo ""

OS="$(uname -s)"

if [ "$OS" = "Darwin" ]; then
    PLIST_DIR="$HOME/Library/LaunchAgents"
    PLIST_FILE="$PLIST_DIR/com.user.claude-dashboard.plist"
    echo "      macOS — create a launchd user agent:"
    echo ""
    echo "      mkdir -p $PLIST_DIR"
    echo "      cat > $PLIST_FILE << 'EOF'"
    cat <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>             <string>com.user.claude-dashboard</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(command -v python3)</string>
    <string>${SERVER_PY}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>CLAUDE_DASHBOARD_PORT</key><string>${PORT}</string>
  </dict>
  <key>RunAtLoad</key>         <true/>
  <key>KeepAlive</key>         <false/>
  <key>StandardOutPath</key>   <string>/tmp/claude-dashboard.log</string>
  <key>StandardErrorPath</key> <string>/tmp/claude-dashboard.err</string>
</dict>
</plist>
PLIST
    echo "      EOF"
    echo ""
    echo "      Then load it:"
    echo "        launchctl load $PLIST_FILE"
    echo ""
    echo "      To unload:  launchctl unload $PLIST_FILE"
else
    # Linux
    SYSTEMD_DIR="$HOME/.config/systemd/user"
    UNIT_FILE="$SYSTEMD_DIR/claude-dashboard.service"
    echo "      Linux — create a systemd --user service:"
    echo ""
    echo "      mkdir -p $SYSTEMD_DIR"
    echo "      cat > $UNIT_FILE << 'EOF'"
    cat <<UNIT
[Unit]
Description=Claude Sessions Dashboard
After=network.target

[Service]
Type=simple
ExecStart=$(command -v python3) ${SERVER_PY}
Environment=CLAUDE_DASHBOARD_PORT=${PORT}
Restart=on-failure

[Install]
WantedBy=default.target
UNIT
    echo "      EOF"
    echo ""
    echo "      Then enable and start it:"
    echo "        systemctl --user daemon-reload"
    echo "        systemctl --user enable --now claude-dashboard"
    echo ""
    echo "      Status:  systemctl --user status claude-dashboard"
fi

# ─── start the server now ─────────────────────────────────────────────────────

echo ""
echo "Starting the server now (nohup, background)..."
CLAUDE_DASHBOARD_PORT="$PORT" nohup python3 "$SERVER_PY" >> /tmp/claude-dashboard.log 2>&1 &
SERVER_PID=$!
echo "Server started (PID $SERVER_PID). Log: /tmp/claude-dashboard.log"

# ─── done ─────────────────────────────────────────────────────────────────────

echo ""
echo "══════════════════════════════════════════════════════════════"
echo "  Done — next steps"
echo "══════════════════════════════════════════════════════════════"
echo ""
echo "  1. Open   http://localhost:${PORT}   in your browser — it's running now."
echo ""
echo "  2. Paste the keybinding snippet above into VS Code's keybindings.json"
echo "     so Ctrl+Alt+D opens the dashboard scoped to the current repo."
echo ""
echo "  3. Follow the autostart steps above so it survives a reboot."
echo ""
echo "  That's it. No dependencies, no cloud, no telemetry."
echo ""
