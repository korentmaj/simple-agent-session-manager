#!/usr/bin/env python3
"""
Simple Agent Session Manager — TUI
==================================

A terminal-UI (TUI) front-end for Simple Agent Session Manager.
Reads the same session data as the web dashboard (server.py) and shows it
as a live, colour-coded list that refreshes every 2 seconds.

Keyboard controls:
  ↑ / ↓          Move selection up / down
  Enter           Resume selected session in a new terminal window
  1-9, 0          Quick-resume session N (0 = session 10)
  w               Filter: only "working" sessions
  a               Filter: only "waiting" (needs your input) sessions
  f               Filter: only "finished" sessions
  Esc / 0         Clear filter — show all sessions
  r               Force refresh now
  q / Ctrl-C      Quit cleanly (restores terminal state)

CLI flags:
  --repo NAME     Scope to a specific repository name
  --root PATH     Scope by repo root directory (resolve_active selects canonical name)
  --once          Render a single frame and exit immediately (good for smoke-tests)

Copyright (C) 2026 Maj Korent

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It is distributed WITHOUT ANY WARRANTY; see the GNU General Public
License for details: <https://www.gnu.org/licenses/>.

License: GPL-3.0-or-later
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import time
import threading
from datetime import datetime, timezone

# ── force UTF-8 output on Windows to allow Unicode box/block characters ───────
# We wrap stdout only when it is NOT already a UTF-8 stream (e.g. Windows cp1252).
if os.name == "nt" and hasattr(sys.stdout, "buffer"):
    try:
        sys.stdout = io.TextIOWrapper(
            sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True
        )
    except Exception:
        pass  # if wrapping fails, we fall through to ASCII-safe glyphs

# ── locate server.py in the same directory as this file ───────────────────────
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# Import backend functions — server.py only starts the HTTP server under
# `if __name__ == "__main__"`, so this import is safe.
import server  # noqa: E402
from server import gather_sessions, resolve_active, open_session_in_terminal  # noqa: E402


# ── formatting helpers (mirrors server.py's JS fmtNum / fmtDur / relTime) ─────

# Share the dashboard's configured context window (config.ini).
CONTEXT_LIMIT = getattr(server, "CONTEXT_LIMIT", 200_000)


def fmt_num(n: int) -> str:
    """Format a large integer as e.g. 12k, 1.4M."""
    if not n:
        return "0"
    if n >= 1_000_000:
        s = f"{n / 1_000_000:.1f}"   # e.g. "1.1" or "2.0"
        s = s.rstrip("0").rstrip(".")  # "1.1" → "1.1", "2.0" → "2"
        return s + "M"
    if n >= 1_000:
        return f"{round(n / 1_000)}k"
    return str(n)


def fmt_dur(secs: int) -> str:
    """Format a duration in seconds as e.g. 45s, 12m, 2h 5m, 3d 4h."""
    s = max(0, round(secs))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{round(s / 60)}m"
    if s < 86400:
        h = s // 3600
        m = round((s % 3600) / 60)
        return f"{h}h {m}m" if m else f"{h}h"
    d = s // 86400
    h = round((s % 86400) / 3600)
    return f"{d}d {h}h"


def rel_time(mtime: float, now: float) -> str:
    """Human-readable relative time, e.g. 'just now', '5m ago'."""
    s = max(0, now - mtime)
    if s < 50:
        return "just now"
    if s < 3600:
        return f"{round(s / 60)}m ago"
    if s < 86400:
        return f"{round(s / 3600)}h ago"
    return f"{round(s / 86400)}d ago"


def ctx_bar(tokens: int, width: int = 10, limit: int = 0) -> str:
    """Render a mini ASCII progress bar for context usage.

    *limit* lets a session override the scale (Codex reports its own context
    window); 0 falls back to the global CONTEXT_LIMIT.
    """
    if not tokens:
        return " " * width
    scale = limit or CONTEXT_LIMIT
    filled = min(width, round((tokens / scale) * width))
    return "█" * filled + "░" * (width - filled)


# ── ANSI colour helpers ────────────────────────────────────────────────────────
# We check sys.stdout.isatty() once at startup and degrade gracefully.

_IS_TTY = sys.stdout.isatty()

# Basic ANSI codes used throughout
_RESET  = "\x1b[0m"
_BOLD   = "\x1b[1m"
_DIM    = "\x1b[2m"

# 256-colour foreground: \x1b[38;5;<n>m
_GREEN  = "\x1b[38;5;71m"   # muted green  — working
_AMBER  = "\x1b[38;5;214m"  # amber/orange — waiting (needs input)
_GREY   = "\x1b[38;5;244m"  # medium grey  — finished / dim text
_CYAN   = "\x1b[38;5;38m"   # header accent
_WHITE  = "\x1b[38;5;255m"  # bright white
_YELLOW = "\x1b[38;5;220m"  # highlight number labels

# Background for the selected row
_BG_SEL = "\x1b[48;5;237m"  # dark grey selection background

# Cursor / screen control
_CURSOR_HOME      = "\x1b[H"       # move cursor to (1,1)
_CURSOR_TOP_CLEAR = "\x1b[H\x1b[J" # move to top and erase screen below
_HIDE_CURSOR      = "\x1b[?25l"
_SHOW_CURSOR      = "\x1b[?25h"
_CLEAR_LINE       = "\x1b[2K"      # erase entire current line


def _c(*codes: str) -> str:
    """Return colour codes only when stdout is a real TTY."""
    if not _IS_TTY:
        return ""
    return "".join(codes)


# Status styling: (glyph, colour-code, label)
_STATUS_STYLE: dict[str, tuple[str, str, str]] = {
    "working":  ("⟳", _GREEN,  "working…"),
    "waiting":  ("●", _AMBER,  "needs your input"),
    "finished": ("✓", _GREY,   "finished"),
    "idle":     ("·", _GREY,   "idle"),
}


# ── terminal width ─────────────────────────────────────────────────────────────

def _term_width() -> int:
    try:
        return max(60, os.get_terminal_size().columns)
    except OSError:
        return 100


# ── render one frame ──────────────────────────────────────────────────────────

def _render_frame(sessions: list[dict], cursor: int, status_filter: str,
                  active_repo: str | None, now: float, first_frame: bool) -> str:
    """Build the complete TUI frame as a single string."""
    W = _term_width()
    lines: list[str] = []

    def ln(text: str = "") -> None:
        lines.append(text)

    # ── header ─────────────────────────────────────────────────────────────────
    filter_label = {
        "working":  " [filter: working]",
        "waiting":  " [filter: waiting — needs you]",
        "finished": " [filter: finished]",
    }.get(status_filter, "")
    repo_label = f"  repo: {active_repo}" if active_repo else ""
    header = (f"{_c(_CYAN, _BOLD)}Simple Agent Session Manager{_c(_RESET)}"
              f"{_c(_GREY)}{filter_label}{repo_label}{_c(_RESET)}")
    ln(header)
    ln(_c(_GREY) + "─" * min(W, 72) + _c(_RESET))

    # ── session list ───────────────────────────────────────────────────────────
    # Apply filter
    if status_filter:
        shown = [s for s in sessions if s["status"] == status_filter]
    else:
        shown = list(sessions)

    if not shown:
        ln(_c(_GREY) + "  (no sessions match this filter)" + _c(_RESET))
    else:
        for idx, s in enumerate(shown):
            is_selected = (idx == cursor)
            _render_session_row(lines, idx, s, is_selected, W, now)

    # ── footer ────────────────────────────────────────────────────────────────
    ln()
    ln(_c(_GREY) + "─" * min(W, 72) + _c(_RESET))
    keys = ("↑↓ move  Enter/1-9 resume  "
            "w=working  a=waiting  f=finished  0/Esc=all  "
            "r=refresh  q=quit")
    ln(_c(_DIM) + keys[: W - 1] + _c(_RESET))

    return "\n".join(lines)


def _render_session_row(lines: list[str], idx: int, s: dict,
                        is_selected: bool, W: int, now: float) -> None:
    """Append lines for a single session row."""
    status = s.get("status", "idle")
    glyph, colour, label = _STATUS_STYLE.get(status, ("·", _GREY, status))

    sel_bg  = _c(_BG_SEL) if is_selected else ""
    sel_end = _c(_RESET)  if is_selected else ""

    # ── row 1: number · glyph · title · branch · time ────────────────────────
    number   = str(idx + 1) if idx < 9 else ("0" if idx == 9 else " ")
    num_str  = f"{_c(_YELLOW)}{number}{_c(_RESET)}"
    glyph_str = f"{_c(colour)}{glyph}{_c(_RESET)}"

    title    = s.get("title") or s.get("repo") or "?"
    branch   = s.get("branch") or ""
    show_branch = branch and branch not in ("main", "master")
    branch_str = (f" {_c(_GREY)}[{branch}]{_c(_RESET)}" if show_branch else "")

    rtime    = rel_time(s["mtime"], now)
    repo     = s.get("repo", "")
    worktree = "  ⎇ worktree" if s.get("worktree") else ""

    # Tag non-Claude sources (e.g. Codex, which is read-only) so the list is legible.
    is_codex = s.get("agent", "claude") != "claude"
    tag      = f"{_c(_CYAN)}codex{_c(_GREY)}  " if is_codex else ""
    tag_raw  = "codex  " if is_codex else ""

    # Reserve space: " N ⟳ " = 5 chars prefix, repo+time right-aligned
    right    = f"{_c(_GREY)}{tag}{repo}  {rtime}{worktree}{_c(_RESET)}"
    right_raw= f"{tag_raw}{repo}  {rtime}{worktree}"

    max_title = max(8, W - 6 - len(right_raw) - (len(branch) + 3 if show_branch else 0))
    if len(title) > max_title:
        title = title[: max_title - 1] + "…"

    title_str = f"{_c(colour if status == 'waiting' else _WHITE)}"
    if status == "waiting":
        title_str += f"{_c(_BOLD)}{title}{_c(_RESET)}"
    else:
        title_str += f"{title}{_c(_RESET)}"

    row1 = f" {sel_bg}{num_str} {glyph_str} {title_str}{branch_str}  {right}{sel_end}"
    lines.append(row1)

    # ── row 2: status label · stats ──────────────────────────────────────────
    ctx    = s.get("context_tokens", 0)
    total  = s.get("total_tokens",   0)
    dur    = s.get("duration_secs",  0)
    msgs   = s.get("msg_count",      0)

    bar    = ctx_bar(ctx, width=8, limit=s.get("context_limit", 0)) if ctx else ""
    stats_parts: list[str] = []
    if ctx:
        stats_parts.append(f"{bar} {fmt_num(ctx)} ctx")
    if total:
        stats_parts.append(f"{fmt_num(total)} tok")
    if dur:
        stats_parts.append(fmt_dur(dur))
    if msgs:
        stats_parts.append(f"{msgs} msg")
    stats_str = "  ·  ".join(stats_parts)

    label_col = colour
    row2 = (f"   {sel_bg}   {_c(label_col)}{label:<22}{_c(_GREY)}{stats_str}{_c(_RESET)}{sel_end}")
    lines.append(row2)

    # Thin separator between sessions (not after last)
    lines.append(_c(_GREY) + "   " + "·" * min(W - 4, 68) + _c(_RESET))


# ── non-blocking key read ─────────────────────────────────────────────────────

if os.name == "nt":
    # Windows: use msvcrt — completely non-blocking
    import msvcrt  # type: ignore

    def _kbhit() -> bool:
        return bool(msvcrt.kbhit())

    def _getch() -> str:
        """Read one character; handle escape sequences for arrow keys."""
        ch = msvcrt.getwch()
        # Arrow keys on Windows: first char is '\x00' or '\xe0', then a code byte
        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            if code == "H":   # up arrow
                return "UP"
            if code == "P":   # down arrow
                return "DOWN"
            return ""  # ignore other special keys
        return ch

else:
    # POSIX: use select + tty cbreak mode (set up in _setup_terminal)
    import select
    import tty
    import termios

    def _kbhit() -> bool:
        r, _, _ = select.select([sys.stdin], [], [], 0)
        return bool(r)

    def _getch() -> str:
        """Read one character; handle ANSI escape sequences for arrow keys."""
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            # Peek ahead for [ A/B (cursor up/down)
            r, _, _ = select.select([sys.stdin], [], [], 0.05)
            if r:
                seq = sys.stdin.read(1)
                if seq == "[":
                    r2, _, _ = select.select([sys.stdin], [], [], 0.05)
                    if r2:
                        code = sys.stdin.read(1)
                        if code == "A":
                            return "UP"
                        if code == "B":
                            return "DOWN"
                        return ""
                # Bare Esc (no bracket) — treat as clear-filter
                return "ESC"
            return "ESC"
        return ch


# ── terminal setup / teardown ────────────────────────────────────────────────

_old_settings = None  # POSIX only — saved termios state


def _setup_terminal() -> None:
    """Hide cursor; on POSIX, switch stdin to cbreak mode."""
    global _old_settings
    if _IS_TTY:
        sys.stdout.write(_HIDE_CURSOR)
        sys.stdout.flush()
    if os.name != "nt" and sys.stdin.isatty():
        try:
            _old_settings = termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(sys.stdin.fileno())
        except Exception:
            pass


def _restore_terminal() -> None:
    """Show cursor; on POSIX, restore the original termios state."""
    global _old_settings
    if _IS_TTY:
        sys.stdout.write(_SHOW_CURSOR)
        sys.stdout.flush()
    if os.name != "nt" and _old_settings is not None:
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _old_settings)
        except Exception:
            pass


# ── main loop ─────────────────────────────────────────────────────────────────

def _draw(sessions: list[dict], cursor: int, status_filter: str,
          active_repo: str | None, now: float, first_frame: bool) -> None:
    """Paint the frame to stdout, using cursor-home to avoid flicker."""
    frame = _render_frame(sessions, cursor, status_filter, active_repo, now, first_frame)
    if _IS_TTY:
        # Move cursor to top-left, then erase from there to end of screen
        out = _CURSOR_TOP_CLEAR + frame
    else:
        out = frame
    sys.stdout.write(out)
    sys.stdout.flush()


def run(args: argparse.Namespace) -> None:
    """Main entry point — either a single-frame render or the interactive loop."""

    # ── single-frame mode (--once) ────────────────────────────────────────────
    if args.once:
        sessions = gather_sessions()
        repos = sorted({s["repo"] for s in sessions}, key=str.lower)
        active = resolve_active(sessions, repos, args.root or "", args.repo or "")
        shown = [s for s in sessions if active is None or s["repo"].lower() == active.lower()]
        now = time.time()
        frame = _render_frame(shown, 0, "", active, now, True)
        sys.stdout.write(frame + "\n")
        sys.stdout.flush()
        return

    # ── interactive live loop ─────────────────────────────────────────────────
    _setup_terminal()
    try:
        _interactive_loop(args)
    finally:
        _restore_terminal()
        if _IS_TTY:
            # Move below the rendered content so the shell prompt appears cleanly
            sys.stdout.write("\n")
            sys.stdout.flush()


def _interactive_loop(args: argparse.Namespace) -> None:
    """Run the live refresh + key-handling loop."""
    status_filter = ""
    cursor = 0
    first_frame = True

    # ── background data fetch ─────────────────────────────────────────────────
    # We store the latest session list in a shared mutable container so the
    # refresh thread and the main (key-reading) thread don't race on assignments.
    _state: dict = {
        "sessions": [],
        "active": None,
        "now": time.time(),
        "dirty": True,   # True → repaint needed
    }
    _lock = threading.Lock()

    def _refresh() -> None:
        sessions = gather_sessions()
        repos = sorted({s["repo"] for s in sessions}, key=str.lower)
        active = resolve_active(sessions, repos, args.root or "", args.repo or "")
        shown = [s for s in sessions
                 if active is None or s["repo"].lower() == active.lower()]
        with _lock:
            _state["sessions"] = shown
            _state["active"]   = active
            _state["now"]      = time.time()
            _state["dirty"]    = True

    def _bg_thread() -> None:
        while _state.get("running", True):
            try:
                _refresh()
            except Exception:
                pass
            # Sleep in small increments so we can exit promptly
            for _ in range(20):
                if not _state.get("running", True):
                    return
                time.sleep(0.1)

    _state["running"] = True
    t = threading.Thread(target=_bg_thread, daemon=True)
    t.start()

    POLL_INTERVAL = 0.05  # seconds — keyboard poll interval

    try:
        while True:
            with _lock:
                sessions   = _state["sessions"]
                active     = _state["active"]
                now        = _state["now"]
                dirty      = _state["dirty"]
                _state["dirty"] = False

            if status_filter:
                visible = [s for s in sessions if s["status"] == status_filter]
            else:
                visible = sessions

            # Clamp cursor to valid range
            if visible:
                cursor = max(0, min(cursor, len(visible) - 1))
            else:
                cursor = 0

            if dirty or first_frame:
                _draw(visible, cursor, status_filter, active, now, first_frame)
                first_frame = False

            # ── keyboard handling ─────────────────────────────────────────────
            if _IS_TTY and _kbhit():
                key = _getch()

                if key in ("q", "Q", "\x03"):   # q or Ctrl-C
                    break

                elif key == "UP":
                    cursor = max(0, cursor - 1)
                    with _lock:
                        _state["dirty"] = True

                elif key == "DOWN":
                    if visible:
                        cursor = min(len(visible) - 1, cursor + 1)
                    with _lock:
                        _state["dirty"] = True

                elif key in ("\r", "\n"):        # Enter — resume selected session
                    if visible and 0 <= cursor < len(visible):
                        _resume(visible[cursor])
                    with _lock:
                        _state["dirty"] = True

                elif key.isdigit():
                    # 1-9 → index 0-8; 0 → index 9
                    n = int(key)
                    if n == 0:
                        # 0 alone clears the filter (fall through below too)
                        if status_filter:
                            status_filter = ""
                            cursor = 0
                            with _lock:
                                _state["dirty"] = True
                        else:
                            # If no filter, treat 0 as session 10
                            target = 9
                            if visible and target < len(visible):
                                _resume(visible[target])
                    else:
                        target = n - 1
                        if visible and target < len(visible):
                            _resume(visible[target])

                elif key in ("w", "W"):
                    status_filter = "" if status_filter == "working" else "working"
                    cursor = 0
                    with _lock:
                        _state["dirty"] = True

                elif key in ("a", "A"):
                    status_filter = "" if status_filter == "waiting" else "waiting"
                    cursor = 0
                    with _lock:
                        _state["dirty"] = True

                elif key in ("f", "F"):
                    status_filter = "" if status_filter == "finished" else "finished"
                    cursor = 0
                    with _lock:
                        _state["dirty"] = True

                elif key in ("ESC", "\x1b"):
                    status_filter = ""
                    cursor = 0
                    with _lock:
                        _state["dirty"] = True

                elif key in ("r", "R"):
                    # Force immediate refresh
                    try:
                        _refresh()
                    except Exception:
                        pass
                    with _lock:
                        _state["dirty"] = True

            time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        pass
    finally:
        _state["running"] = False


def _resume(session: dict) -> None:
    """Resume a session in a new terminal window (fire-and-forget)."""
    if session.get("agent", "claude") != "claude":
        return  # non-Claude sources (e.g. Codex) are read-only — nothing to resume
    sid  = session["session_id"]
    cwd  = session.get("cwd", "")
    root = session.get("root", "")
    repo = session.get("repo", "")
    workdir = cwd if os.path.isdir(cwd) else root
    # Run in a background thread so the TUI doesn't freeze while the process spawns
    threading.Thread(
        target=open_session_in_terminal,
        args=(sid, workdir, repo),
        daemon=True,
    ).start()


# ── CLI entry point ────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(
        prog="tui.py",
        description="Terminal UI for Simple Agent Session Manager.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--repo", metavar="NAME",
                        help="Scope to a specific repository name.")
    parser.add_argument("--root", metavar="PATH",
                        help="Scope by repo root directory path.")
    parser.add_argument("--once", action="store_true",
                        help="Render a single frame and exit immediately.")
    args = parser.parse_args()
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
