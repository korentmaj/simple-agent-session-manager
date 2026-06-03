#!/bin/sh
# Simple Agent Session Manager — installer for macOS / Linux
# POSIX-sh compatible. Does NOT require root.
# Usage: sh install.sh [--port PORT] [--sources claude,codex]
#
# Does NOT modify any system files or VS Code config — prints snippets to paste.

set -e

PORT=3456
SOURCES_ARG=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --port)    PORT="$2"; shift 2 ;;
        --sources) SOURCES_ARG="$2"; shift 2 ;;
        *)         echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVER_PY="$REPO_DIR/server.py"

# ─── banner ───────────────────────────────────────────────────────────────────

echo ""
echo "  Simple Agent Session Manager - local installer"
echo "  100% local, no dependencies, Claude Code only."
echo ""

# ─── verify server.py present ─────────────────────────────────────────────────

if [ ! -f "$SERVER_PY" ]; then
    echo "ERROR: server.py not found at $SERVER_PY" >&2
    echo "       Run this script from inside the cloned repository." >&2
    exit 1
fi

echo "[1/5] Repository: $REPO_DIR"

# ─── check python3 ────────────────────────────────────────────────────────────

echo "[2/5] Checking prerequisites..."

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

# ─── source picker helpers ────────────────────────────────────────────────────

# Normalize a raw sources string: keep only "claude"/"codex" tokens, dedupe,
# rejoin with commas.  Writes result to stdout.
_normalize_sources() {
    _raw="$1"
    _has_claude=0
    _has_codex=0
    # Split on commas; IFS trick works in POSIX sh
    _IFS_SAVE="$IFS"
    IFS=","
    for _tok in $_raw; do
        IFS="$_IFS_SAVE"
        # trim leading/trailing spaces
        _tok="$(printf '%s' "$_tok" | tr -d ' ')"
        case "$_tok" in
            claude) _has_claude=1 ;;
            codex)  _has_codex=1  ;;
        esac
        IFS=","
    done
    IFS="$_IFS_SAVE"
    _result=""
    if [ "$_has_claude" = "1" ]; then _result="claude"; fi
    if [ "$_has_codex" = "1" ]; then
        if [ -n "$_result" ]; then _result="${_result},codex"; else _result="codex"; fi
    fi
    printf '%s' "$_result"
}

choose_sources() {
    # Resolution order:
    #   1. --sources CLI arg (if valid)
    #   2. non-interactive default → claude
    #   3. interactive picker

    if [ -n "$SOURCES_ARG" ]; then
        _normalized="$(_normalize_sources "$SOURCES_ARG")"
        if [ -n "$_normalized" ]; then
            CHOSEN_SOURCES="$_normalized"
            return
        fi
        echo "      WARNING: --sources '$SOURCES_ARG' contained no valid tokens (claude/codex); prompting." >&2
    fi

    if [ ! -t 0 ]; then
        CHOSEN_SOURCES="claude"
        echo "      (non-interactive terminal — defaulting sources to: claude)"
        return
    fi

    # ── interactive picker ──────────────────────────────────────────────────
    _codex_label="Codex"
    if [ -d "$HOME/.codex/sessions" ]; then
        _codex_label="Codex  (detected)"
    fi

    _claude_on=1
    _codex_on=0
    _cursor=0   # 0 = Claude Code row, 1 = Codex row

    # Try raw mode; fall back to numbered prompt if stty fails
    _old_stty=""
    if _old_stty="$(stty -g 2>/dev/null)"; then
        # Set up cleanup trap so terminal is ALWAYS restored
        trap 'stty "$_old_stty" 2>/dev/null; trap - INT TERM EXIT' INT TERM EXIT

        stty -echo -icanon time 0 min 1 2>/dev/null || {
            # stty set failed — fall back
            stty "$_old_stty" 2>/dev/null
            trap - INT TERM EXIT
            _old_stty=""
        }
    fi

    if [ -z "$_old_stty" ]; then
        # ── numbered fallback ──────────────────────────────────────────────
        echo ""
        echo "      Which agent session sources should the dashboard track?"
        echo "        1) Claude Code only"
        echo "        2) Codex only"
        echo "        3) Both Claude Code and Codex"
        printf "      Choice [default: 3]: "
        read -r _choice
        case "$_choice" in
            1) CHOSEN_SOURCES="claude" ;;
            2) CHOSEN_SOURCES="codex"  ;;
            *) CHOSEN_SOURCES="claude,codex" ;;
        esac
        return
    fi

    # ── arrow-key picker (raw mode active) ────────────────────────────────
    _draw_picker() {
        if [ "$_cursor" = "0" ]; then _c0=">"; else _c0=" "; fi
        if [ "$_cursor" = "1" ]; then _c1=">"; else _c1=" "; fi
        if [ "$_claude_on" = "1" ]; then _b0="[x]"; else _b0="[ ]"; fi
        if [ "$_codex_on"  = "1" ]; then _b1="[x]"; else _b1="[ ]"; fi
        printf '  %s %s Claude Code\033[K\n' "$_c0" "$_b0"
        printf '  %s %s %s\033[K\n'          "$_c1" "$_b1" "$_codex_label"
    }

    echo ""
    echo "      Which agent session sources should the dashboard track?"
    echo "      (arrow keys move, Space toggles, Enter confirms)"
    echo ""
    _draw_picker

    _picker_done=0
    while [ "$_picker_done" = "0" ]; do
        # Read one byte
        _key="$(dd bs=1 count=1 2>/dev/null)"
        _ord="$(printf '%s' "$_key" | od -An -tu1 | tr -d ' ')"

        if [ "$_ord" = "27" ]; then
            # ESC — might be start of escape sequence
            _k2="$(dd bs=1 count=1 2>/dev/null)"
            if [ "$_k2" = "[" ]; then
                _k3="$(dd bs=1 count=1 2>/dev/null)"
                case "$_k3" in
                    A)  # up arrow
                        if [ "$_cursor" = "1" ]; then _cursor=0; fi ;;
                    B)  # down arrow
                        if [ "$_cursor" = "0" ]; then _cursor=1; fi ;;
                esac
            fi
        else
            case "$_ord" in
                32)  # Space — toggle current item
                    if [ "$_cursor" = "0" ]; then
                        if [ "$_claude_on" = "1" ]; then _claude_on=0; else _claude_on=1; fi
                    else
                        if [ "$_codex_on"  = "1" ]; then _codex_on=0;  else _codex_on=1;  fi
                    fi ;;
                10|13|"")  # Enter — CR(13), LF(10), or an LF stripped to "" by $()
                    if [ "$_claude_on" = "1" ] || [ "$_codex_on" = "1" ]; then
                        _picker_done=1
                    fi ;;
            esac
        fi

        if [ "$_picker_done" = "0" ]; then
            # Redraw: move up 2 lines, redraw
            printf '\033[2A'
            _draw_picker
        fi
    done

    # Move cursor below the picker, restore terminal
    printf '\n'
    stty "$_old_stty" 2>/dev/null
    trap - INT TERM EXIT

    # Build result
    CHOSEN_SOURCES=""
    if [ "$_claude_on" = "1" ]; then CHOSEN_SOURCES="claude"; fi
    if [ "$_codex_on"  = "1" ]; then
        if [ -n "$CHOSEN_SOURCES" ]; then CHOSEN_SOURCES="${CHOSEN_SOURCES},codex"; else CHOSEN_SOURCES="codex"; fi
    fi
}

write_config_sources() {
    _cfg="$REPO_DIR/config.ini"
    _tmp="${_cfg}.tmp.$$"

    if [ -f "$_cfg" ]; then
        if grep -qE '^[[:space:]]*sources[[:space:]]*=' "$_cfg" 2>/dev/null; then
            # Replace existing sources line
            awk -v val="$CHOSEN_SOURCES" '
                /^[[:space:]]*sources[[:space:]]*=/ { print "sources = " val; next }
                { print }
            ' "$_cfg" > "$_tmp" && mv "$_tmp" "$_cfg"
        elif grep -qF '[dashboard]' "$_cfg" 2>/dev/null; then
            # Insert after [dashboard] header
            awk -v val="$CHOSEN_SOURCES" '
                /^\[dashboard\]/ { print; print "sources = " val; next }
                { print }
            ' "$_cfg" > "$_tmp" && mv "$_tmp" "$_cfg"
        else
            # Append a [dashboard] section
            printf '\n[dashboard]\nsources = %s\n' "$CHOSEN_SOURCES" >> "$_cfg"
        fi
    else
        # Create fresh config.ini
        printf '[dashboard]\nsources = %s\n' "$CHOSEN_SOURCES" > "$_cfg"
    fi

    echo "      Sources: $CHOSEN_SOURCES  (saved to config.ini)"
}

# ─── VS Code keybinding snippet ───────────────────────────────────────────────

echo ""
echo "[3/5] Choose agent session sources"
choose_sources
write_config_sources
echo ""
echo "[4/5] VS Code keybinding snippet"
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

echo "[5/5] Autostart guidance"
echo ""

OS="$(uname -s)"

if [ "$OS" = "Darwin" ]; then
    PLIST_DIR="$HOME/Library/LaunchAgents"
    PLIST_FILE="$PLIST_DIR/com.user.simple-agent-session-manager.plist"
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
  <key>Label</key>             <string>com.user.simple-agent-session-manager</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(command -v python3)</string>
    <string>${SERVER_PY}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>SASM_PORT</key><string>${PORT}</string>
  </dict>
  <key>RunAtLoad</key>         <true/>
  <key>KeepAlive</key>         <false/>
  <key>StandardOutPath</key>   <string>/tmp/simple-agent-session-manager.log</string>
  <key>StandardErrorPath</key> <string>/tmp/simple-agent-session-manager.err</string>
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
    UNIT_FILE="$SYSTEMD_DIR/simple-agent-session-manager.service"
    echo "      Linux — create a systemd --user service:"
    echo ""
    echo "      mkdir -p $SYSTEMD_DIR"
    echo "      cat > $UNIT_FILE << 'EOF'"
    cat <<UNIT
[Unit]
Description=Simple Agent Session Manager
After=network.target

[Service]
Type=simple
ExecStart=$(command -v python3) ${SERVER_PY}
Environment=SASM_PORT=${PORT}
Restart=on-failure

[Install]
WantedBy=default.target
UNIT
    echo "      EOF"
    echo ""
    echo "      Then enable and start it:"
    echo "        systemctl --user daemon-reload"
    echo "        systemctl --user enable --now simple-agent-session-manager"
    echo ""
    echo "      Status:  systemctl --user status simple-agent-session-manager"
fi

# ─── start the server now ─────────────────────────────────────────────────────

echo ""
echo "Starting the server now (nohup, background)..."
SASM_PORT="$PORT" nohup python3 "$SERVER_PY" >> /tmp/simple-agent-session-manager.log 2>&1 &
SERVER_PID=$!
echo "Server started (PID $SERVER_PID). Log: /tmp/simple-agent-session-manager.log"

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
