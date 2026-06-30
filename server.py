#!/usr/bin/env python3
"""
Simple Agent Session Manager
============================

A tiny, dependency-free, fully-local dashboard that shows all of your active
Claude Code sessions at a glance — which ones are waiting for your input, which
are still working, and which have finished — scoped to the repository you're
working in.

It reads Claude Code's own session transcripts (``~/.claude/projects/**/*.jsonl``)
read-only. Nothing is sent anywhere: the server binds to localhost only, refuses
non-local requests, and has zero third-party dependencies.

Run:
    python server.py

Then open http://localhost:3456 (or bind it to a VS Code keybinding — see README).

Configuration:
    Optional. Edit `config.ini` next to this file (it's fully commented), or set
    any key via an environment variable named SASM_<KEY> (uppercase), e.g.
    SASM_PORT=8080. Precedence: env var > config.ini > built-in default.

Copyright (C) 2026 Maj Korent

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It is distributed WITHOUT ANY WARRANTY; see the GNU General Public
License for details: <https://www.gnu.org/licenses/>.

License: GPL-3.0-or-later
"""

from __future__ import annotations

import configparser
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ── configuration ─────────────────────────────────────────────────────────────

CLAUDE_DIR   = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_DIR / "projects"

# Codex (OpenAI) writes one rollout transcript per session under a date tree.
# Used by the `codex` CLI and the Codex VS Code extension (`~/.codex`).
CODEX_DIR          = Path.home() / ".codex"
CODEX_SESSIONS_DIR = CODEX_DIR / "sessions"

# Built-in defaults. Every key can be set in `config.ini` ([dashboard] section,
# next to this file) or overridden by an env var SASM_<KEY> (uppercase).
# Precedence: env var  >  config file  >  these defaults.
_DEFAULTS = {
    "host": "127.0.0.1", "port": "3456", "hours_back": "24", "poll_interval_secs": "2",
    "theme": "auto", "title": "Simple Agent Session Manager", "context_limit": "200000", "default_filter": "",
    "show_finished": "true", "max_sessions_per_repo": "5", "preview_chars": "240",
    "notify": "true", "notify_poll_secs": "4", "notify_on": "waiting", "notify_sound": "false",
    "editor": "code", "terminal": "auto", "open_target": "terminal",
    "answer_permission": "acceptEdits", "answer_timeout_secs": "240",
    "sources": "claude",
}


def _parse_sources(raw: str) -> set:
    """Parse the comma-separated `sources` setting into a normalized set.

    Recognized: 'claude', 'codex'. Falls back to {'claude'} if nothing valid is
    given, so the dashboard never ends up with no source to read.
    """
    vals = {x.strip().lower() for x in (raw or "").split(",") if x.strip()}
    vals &= {"claude", "codex"}
    return vals or {"claude"}


def _load_config():
    parser = configparser.ConfigParser()
    parser["dashboard"] = dict(_DEFAULTS)
    path = os.environ.get("SASM_CONFIG") or str(Path(__file__).with_name("config.ini"))
    try:
        if os.path.exists(path):
            parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error):
        pass
    section = parser["dashboard"]
    for key in _DEFAULTS:                       # env vars win over the file
        env = os.environ.get("SASM_" + key.upper())
        if env is not None:
            section[key] = env
    return section


C = _load_config()

HOST           = C.get("host", "127.0.0.1")
PORT           = C.getint("port", 3456)
HOURS_BACK     = C.getfloat("hours_back", 24)
POLL_MS        = int(C.getfloat("poll_interval_secs", 2) * 1000)
THEME          = C.get("theme", "auto").strip().lower()
TITLE          = C.get("title", "Simple Agent Session Manager")
CONTEXT_LIMIT  = C.getint("context_limit", 200000)
DEFAULT_FILTER = C.get("default_filter", "").strip().lower()
SHOW_FINISHED  = C.getboolean("show_finished", True)
MAX_PER_DIR    = C.getint("max_sessions_per_repo", 5)
PREVIEW_CHARS  = C.getint("preview_chars", 240)
NOTIFY_ENABLED = C.getboolean("notify", True)
NOTIFY_POLL    = C.getfloat("notify_poll_secs", 4)
NOTIFY_ON      = {x.strip() for x in C.get("notify_on", "waiting").split(",") if x.strip()}
NOTIFY_SOUND   = C.getboolean("notify_sound", False)
EDITOR         = C.get("editor", "code")
TERMINAL       = C.get("terminal", "auto").strip().lower()
OPEN_TARGET    = C.get("open_target", "terminal").strip().lower()
ANSWER_PERMISSION = C.get("answer_permission", "acceptEdits")
ANSWER_TIMEOUT    = C.getfloat("answer_timeout_secs", 240)
SOURCES        = _parse_sources(C.get("sources", "claude"))

# Bumps whenever this file changes; an already-open page auto-reloads when it
# notices the server is newer, so you never stare at a stale UI again.
try:
    VERSION = str(int(os.path.getmtime(__file__)))
except OSError:
    VERSION = "0"

# Incremented when settings are saved from the UI, so open pages auto-reload
# and pick up the new config.
_CONFIG_GEN = 0

# Which config keys the settings UI may change live (port/host need a restart).
LIVE_KEYS = [
    "theme", "title", "default_filter", "context_limit", "hours_back",
    "poll_interval_secs", "show_finished", "max_sessions_per_repo", "preview_chars",
    "notify", "notify_poll_secs", "notify_on", "notify_sound",
    "editor", "terminal", "open_target", "answer_permission", "answer_timeout_secs",
    "sources",
]


def page_version() -> str:
    """Version token the front-end watches; changes on file edit OR settings save."""
    return f"{VERSION}.{_CONFIG_GEN}"


def reload_config() -> None:
    """Re-read config.ini into the live globals (everything except host/port)."""
    global C, HOURS_BACK, POLL_MS, THEME, TITLE, CONTEXT_LIMIT, DEFAULT_FILTER, SHOW_FINISHED
    global MAX_PER_DIR, PREVIEW_CHARS, NOTIFY_ENABLED, NOTIFY_POLL, NOTIFY_ON, NOTIFY_SOUND
    global EDITOR, TERMINAL, OPEN_TARGET, ANSWER_PERMISSION, ANSWER_TIMEOUT, SOURCES
    C = _load_config()
    HOURS_BACK     = C.getfloat("hours_back", 24)
    POLL_MS        = int(C.getfloat("poll_interval_secs", 2) * 1000)
    THEME          = C.get("theme", "auto").strip().lower()
    TITLE          = C.get("title", "Simple Agent Session Manager")
    CONTEXT_LIMIT  = C.getint("context_limit", 200000)
    DEFAULT_FILTER = C.get("default_filter", "").strip().lower()
    SHOW_FINISHED  = C.getboolean("show_finished", True)
    MAX_PER_DIR    = C.getint("max_sessions_per_repo", 5)
    PREVIEW_CHARS  = C.getint("preview_chars", 240)
    NOTIFY_ENABLED = C.getboolean("notify", True)
    NOTIFY_POLL    = C.getfloat("notify_poll_secs", 4)
    NOTIFY_ON      = {x.strip() for x in C.get("notify_on", "waiting").split(",") if x.strip()}
    NOTIFY_SOUND   = C.getboolean("notify_sound", False)
    EDITOR         = C.get("editor", "code")
    TERMINAL       = C.get("terminal", "auto").strip().lower()
    OPEN_TARGET    = C.get("open_target", "terminal").strip().lower()
    ANSWER_PERMISSION = C.get("answer_permission", "acceptEdits")
    ANSWER_TIMEOUT    = C.getfloat("answer_timeout_secs", 240)
    SOURCES        = _parse_sources(C.get("sources", "claude"))


def save_config(updates: dict) -> bool:
    """Write key=value updates into config.ini, preserving its comments."""
    updates = {k: str(v).replace("\n", " ").replace("\r", " ")
               for k, v in updates.items() if k in _DEFAULTS}
    if not updates:
        return False
    path = os.environ.get("SASM_CONFIG") or str(Path(__file__).with_name("config.ini"))
    try:
        if os.path.exists(path):
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        else:
            lines = ["[dashboard]"]
        seen = set()
        for i, line in enumerate(lines):
            m = re.match(r"^(\s*)([A-Za-z0-9_]+)(\s*=)(.*)$", line)
            if m and m.group(2) in updates:
                lines[i] = f"{m.group(1)}{m.group(2)} = {updates[m.group(2)]}"
                seen.add(m.group(2))
        for key in (k for k in updates if k not in seen):
            lines.append(f"{key} = {updates[key]}")
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


# ── pin / archive state (persisted server-side) ───────────────────────────────
# Kept on disk next to config.ini so it survives the browser losing localStorage
# (VS Code's embedded browser wipes it on restart) and outlives the 24h/per-repo
# window the session list is otherwise capped to.
_STATE_LOCK = threading.Lock()

# Names of the curated per-card colors (see CELL_COLORS in the client). Stored by
# name, not hex, so the actual shades can be retuned without migrating saved state.
CELL_COLOR_NAMES = {"coral", "amber", "green", "teal", "blue", "violet", "pink", "slate"}


def _state_path() -> str:
    cfg = os.environ.get("SASM_CONFIG") or str(Path(__file__).with_name("config.ini"))
    return str(Path(cfg).with_name("dashboard_state.json"))


def load_state() -> dict:
    """Read the persisted {pinned, archived} id lists (best effort, never raises)."""
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    pinned   = [i for i in (data.get("pinned")   or []) if isinstance(i, str)]
    archived = [i for i in (data.get("archived") or []) if isinstance(i, str)]
    raw_colors = data.get("colors") if isinstance(data.get("colors"), dict) else {}
    colors = {k: v for k, v in raw_colors.items()
              if isinstance(k, str) and v in CELL_COLOR_NAMES}
    return {"pinned": pinned, "archived": archived, "colors": colors}


def save_state(state: dict) -> bool:
    path = _state_path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"pinned": state["pinned"], "archived": state["archived"],
                       "colors": state.get("colors", {})}, fh)
        os.replace(tmp, path)               # atomic on POSIX and Windows
        return True
    except OSError:
        return False


def update_state(action: str, sid: str, on: bool, name: str = "") -> dict | None:
    """Mutate one session's pinned/archived/color state and persist it.

    pin/archive toggle the id in a list via `on`. color sets state["colors"][sid]
    to `name` (one of CELL_COLOR_NAMES), or clears it when `name` isn't a known
    color (covers "clear" and any junk).
    """
    if action not in ("pin", "archive", "color") or not sid:
        return None
    with _STATE_LOCK:
        state = load_state()
        if action == "color":
            if name in CELL_COLOR_NAMES:
                state["colors"][sid] = name
            else:
                state["colors"].pop(sid, None)
        else:
            lst = state["pinned" if action == "pin" else "archived"]
            if on and sid not in lst:
                lst.append(sid)
            elif not on and sid in lst:
                lst.remove(sid)
        save_state(state)
        return state


QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}
# Beyond this many seconds without a write, a mid-tool/in-progress session is
# treated as settled (so a crashed-mid-tool session doesn't show "working" forever).
STALE_WORKING_SECS = 900

# Per-transcript summaries are cached by file mtime so the 2s poll only re-parses
# files that actually changed — full reads stay cheap even with large transcripts.
_SUMMARY_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()


# ── transcript reading ──────────────────────────────────────────────────────

def _extract_text(content) -> str:
    """Concatenate the text blocks of a message (full, untruncated)."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(parts).strip()
    return ""


def _looks_like_question(content, text: str) -> bool:
    """Heuristic: did the agent stop to ASK the user something (vs. just finish)?"""
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use" \
                    and block.get("name") in QUESTION_TOOLS:
                return True
    return text.rstrip().endswith("?")


def _tool_names(content) -> list:
    """Names of tool_use blocks in a message's content."""
    if not isinstance(content, list):
        return []
    return [b.get("name") for b in content
            if isinstance(b, dict) and b.get("type") == "tool_use"]


def _extract_questions(content) -> list:
    """Pull structured AskUserQuestion choices out of an assistant message, if any.

    Returns a list of {question, header, multiSelect, options:[{label, description}]}.
    """
    if not isinstance(content, list):
        return []
    out = []
    for block in content:
        if not (isinstance(block, dict) and block.get("type") == "tool_use"):
            continue
        if block.get("name") != "AskUserQuestion":
            continue
        for q in (block.get("input") or {}).get("questions", []):
            if not isinstance(q, dict):
                continue
            opts = [{"label": o.get("label", ""), "description": o.get("description", "")}
                    for o in q.get("options", []) if isinstance(o, dict)]
            out.append({
                "question": q.get("question", ""),
                "header": q.get("header", ""),
                "multiSelect": bool(q.get("multiSelect")),
                "options": opts,
            })
    return out


def summarize(path: Path) -> dict:
    """Full parse of one transcript → metadata, status signal, and usage stats."""
    cwd = branch = title = session_id = None
    first_ts = last_ts = None
    last_role = None
    preview = ""
    is_question = False
    pending_tool = False    # last assistant turn is mid-tool (stop_reason=tool_use) → working
    pending_question = False  # last assistant turn is an AskUserQuestion/ExitPlanMode → waiting
    questions = []          # structured AskUserQuestion choices from the last turn
    context_tokens = 0      # size of the model's context on the last turn
    total_tokens = 0        # cumulative non-cached input+output across turns
    msg_count = 0

    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except ValueError:
                continue

            if cwd is None and obj.get("cwd"):
                cwd = obj["cwd"]
            if branch is None and obj.get("gitBranch"):
                branch = obj["gitBranch"]
            if title is None and obj.get("aiTitle"):
                title = obj["aiTitle"]
            if session_id is None and obj.get("sessionId"):
                session_id = obj["sessionId"]

            message = obj.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role", "")
            if role not in ("assistant", "user"):
                continue

            stamp = obj.get("timestamp", "")
            if stamp:
                try:
                    dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if first_ts is None:
                        first_ts = dt
                    last_ts = dt
                except ValueError:
                    pass

            msg_count += 1
            last_role = role

            if role == "assistant":
                content = message.get("content", "")
                text = _extract_text(content)
                if text:
                    preview = text
                stop = message.get("stop_reason")
                tools = _tool_names(content)
                pending_question = any(t in QUESTION_TOOLS for t in tools)
                # stop_reason "tool_use" means the turn continues with a tool → still working
                # (every mid-turn chunk carries it; only the final chunk is "end_turn").
                pending_tool = (not pending_question) and (
                    stop == "tool_use" or any(t not in QUESTION_TOOLS for t in tools))
                is_question = pending_question or text.rstrip().endswith("?")
                questions = _extract_questions(content)
                usage = message.get("usage") or {}
                inp = usage.get("input_tokens", 0) or 0
                out = usage.get("output_tokens", 0) or 0
                cache_r = usage.get("cache_read_input_tokens", 0) or 0
                cache_c = usage.get("cache_creation_input_tokens", 0) or 0
                if inp or cache_r or cache_c:
                    context_tokens = inp + cache_r + cache_c
                total_tokens += inp + out
            else:                     # a user prompt or a tool_result supersedes the above
                is_question = False
                pending_question = False
                pending_tool = False
                questions = []

    return {
        "cwd": cwd, "branch": branch, "title": title, "session_id": session_id,
        "first_ts": first_ts, "last_ts": last_ts, "last_role": last_role,
        "preview": preview[:PREVIEW_CHARS], "is_question": is_question,
        "pending_tool": pending_tool, "pending_question": pending_question,
        "questions": questions,
        "context_tokens": context_tokens, "total_tokens": total_tokens,
        "msg_count": msg_count,
    }


def get_summary(path: Path, summarizer=None):
    """Cached wrapper around a summarizer; re-parses only when the file changed.

    *summarizer* picks the per-source parser (Claude `summarize` by default,
    `summarize_codex` for Codex rollouts). Claude and Codex transcripts live in
    separate directories, so caching both by absolute path never collides.
    """
    if summarizer is None:
        summarizer = summarize
    key = str(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    with _CACHE_LOCK:
        cached = _SUMMARY_CACHE.get(key)
        if cached and cached[0] == mtime:
            return cached[1]
    summary = summarizer(path)
    with _CACHE_LOCK:
        _SUMMARY_CACHE[key] = (mtime, summary)
    return summary


# ── Codex source (read-only) ──────────────────────────────────────────────────
#
# Codex (the `codex` CLI and the Codex VS Code extension) records one rollout
# transcript per session under ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl.
# Each line is {timestamp, type, payload}. We map its schema onto the same
# summary dict the Claude parser returns, so the rest of the server treats both
# sources uniformly. Codex sessions are surfaced read-only (no resume/answer).

def _codex_text(content) -> str:
    """Concatenate the text of a Codex message's content blocks."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") in ("input_text", "output_text")]
        return "\n".join(p for p in parts if p).strip()
    return ""


def _codex_thread_names() -> dict:
    """Map Codex session id → human thread name from session_index.jsonl (best effort)."""
    out = {}
    try:
        with open(CODEX_DIR / "session_index.jsonl", "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("id") and obj.get("thread_name"):
                    out[obj["id"]] = obj["thread_name"]
    except OSError:
        pass
    return out


def summarize_codex(path: Path) -> dict:
    """Full parse of one Codex rollout → the same shape `summarize()` returns.

    Status signals mirror the Claude parser: the assistant's terminal text marks
    a finished/waiting turn, an open tool call marks active work, and a trailing
    user message marks a turn the agent hasn't answered yet. Bookkeeping lines
    (token_count, turn_context, reasoning) never change the status.
    """
    cwd = branch = session_id = None
    first_ts = last_ts = None
    last_role = None
    preview = ""
    first_user_text = ""
    is_question = False
    pending_tool = False         # an assistant tool call is the most recent action
    msg_count = 0
    context_tokens = total_tokens = 0
    context_limit = 0
    open_calls = set()           # tool call_ids still awaiting their *_output

    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            typ = obj.get("type")
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                payload = {}

            stamp = obj.get("timestamp", "")
            if stamp:
                try:
                    dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if first_ts is None:
                        first_ts = dt
                    last_ts = dt
                except ValueError:
                    pass

            if typ == "session_meta":
                cwd = cwd or payload.get("cwd")
                session_id = session_id or payload.get("id")
                git = payload.get("git") or {}
                branch = branch or git.get("branch")
                continue

            if typ == "turn_context":
                cwd = cwd or payload.get("cwd")
                continue

            if typ == "event_msg":
                pt = payload.get("type")
                if pt == "token_count":
                    info = payload.get("info") or {}
                    last = info.get("last_token_usage") or {}
                    tot = info.get("total_token_usage") or {}
                    if last.get("input_tokens"):
                        context_tokens = last.get("input_tokens") or 0
                    if tot.get("total_tokens"):
                        total_tokens = tot.get("total_tokens") or 0
                    if info.get("model_context_window"):
                        context_limit = info.get("model_context_window") or 0
                elif pt == "agent_message":
                    # Assistant's terminal text for a turn. Counted via the paired
                    # response_item:message below, so only update status/preview here.
                    msg = (payload.get("message") or "").strip()
                    if msg:
                        preview = msg
                        is_question = msg.rstrip().endswith("?")
                    last_role = "assistant"
                    pending_tool = False
                elif pt == "turn_aborted":
                    pending_tool = False
                continue

            if typ != "response_item":
                continue

            pt = payload.get("type")
            if pt == "message":
                role = payload.get("role")
                if role not in ("user", "assistant"):
                    continue           # developer/system context injections aren't turns
                text = _codex_text(payload.get("content"))
                msg_count += 1
                last_role = role
                pending_tool = False
                if role == "assistant":
                    if text:
                        preview = text
                    is_question = text.rstrip().endswith("?")
                else:
                    is_question = False
                    if not first_user_text and text and text[:1] not in ("#", "<"):
                        first_user_text = text
            elif pt in ("function_call", "custom_tool_call"):
                cid = payload.get("call_id")
                if cid:
                    open_calls.add(cid)
                last_role = "assistant"
                pending_tool = True
                is_question = False
            elif pt in ("function_call_output", "custom_tool_call_output"):
                open_calls.discard(payload.get("call_id"))
                last_role = "assistant"
                pending_tool = True       # mid-turn: agent will act again after the result
            # reasoning / ghost_snapshot / images → ignored for status

    title = ""
    if first_user_text:
        title = first_user_text.splitlines()[0][:80].strip()

    return {
        "cwd": cwd, "branch": branch, "title": title, "session_id": session_id,
        "first_ts": first_ts, "last_ts": last_ts, "last_role": last_role,
        "preview": preview[:PREVIEW_CHARS], "is_question": is_question,
        "pending_tool": pending_tool, "pending_question": False,
        "questions": [],
        "context_tokens": context_tokens, "total_tokens": total_tokens,
        "context_limit": context_limit,
        "msg_count": msg_count,
    }


# ── path helpers ──────────────────────────────────────────────────────────────

_WORKTREE_MARKER = "/.claude/worktrees/"


def _slash(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/")


def repo_root_of(cwd: str) -> str:
    """Fold a git-worktree path back into its parent repository path."""
    norm = _slash(cwd)
    idx = norm.lower().find(_WORKTREE_MARKER)
    return norm[:idx] if idx != -1 else norm


def repo_name_of(cwd: str) -> str:
    root = repo_root_of(cwd)
    return root.split("/")[-1] or "?"


def is_worktree(cwd: str) -> bool:
    return _WORKTREE_MARKER in _slash(cwd).lower()


# ── session gathering ─────────────────────────────────────────────────────────

def _build_session(info: dict, mtime: datetime, now: datetime,
                   fallback_id: str, agent: str, force: bool = False):
    """Turn a parsed summary into a session card dict, or None if it's filtered out.

    Status classification is identical across sources; Codex simply never sets
    `pending_question` (it has no structured question tool).
    """
    last_ts = info["last_ts"] or mtime
    age = (now - mtime).total_seconds()          # seconds since the last write
    if info.get("pending_question"):
        status = "waiting"                       # asked you something → needs you
    elif info.get("pending_tool") and age < STALE_WORKING_SECS:
        status = "working"                       # mid-tool / mid-turn → actively working
    elif info["last_role"] == "assistant":
        status = "waiting" if info["is_question"] else "finished"
    elif info["last_role"] == "user":
        status = "working" if age < STALE_WORKING_SECS else "finished"
    else:
        status = "idle"

    if status == "finished" and not SHOW_FINISHED and not force:
        return None       # pinned/archived sessions show even when finished is hidden

    duration = 0
    if info["first_ts"] and info["last_ts"]:
        duration = max(0, (info["last_ts"] - info["first_ts"]).total_seconds())

    return {
        "cwd":            info["cwd"],
        "root":           os.path.normpath(repo_root_of(info["cwd"])),
        "repo":           repo_name_of(info["cwd"]),
        "branch":         info["branch"] or "",
        "title":          info["title"] or repo_name_of(info["cwd"]),
        "worktree":       is_worktree(info["cwd"]),
        "status":         status,
        "agent":          agent,
        "preview":        info["preview"],
        "mtime":          last_ts.timestamp(),
        "session_id":     info["session_id"] or fallback_id,
        "context_tokens": info["context_tokens"],
        "total_tokens":   info["total_tokens"],
        "context_limit":  info.get("context_limit", 0) or 0,
        "duration_secs":  int(duration),
        "msg_count":      info["msg_count"],
        "questions":      info.get("questions", []),
    }


def _gather_claude(now: datetime, cutoff: datetime) -> list[dict]:
    sessions: list[dict] = []
    if not PROJECTS_DIR.exists():
        return sessions

    for project_dir in PROJECTS_DIR.iterdir():
        if not project_dir.is_dir():
            continue
        try:
            transcripts = sorted(project_dir.glob("*.jsonl"),
                                 key=lambda f: f.stat().st_mtime, reverse=True)
        except OSError:
            continue

        for transcript in transcripts[:MAX_PER_DIR]:
            try:
                mtime = datetime.fromtimestamp(transcript.stat().st_mtime, tz=timezone.utc)
            except OSError:
                continue
            if mtime < cutoff:
                break  # the rest are older still (list is sorted)

            try:
                info = get_summary(transcript)
            except OSError:
                continue
            if not info or not info["cwd"] or info["last_role"] is None:
                continue

            card = _build_session(info, mtime, now, transcript.stem, "claude")
            if card:
                sessions.append(card)
    return sessions


def _gather_codex(now: datetime, cutoff: datetime) -> list[dict]:
    """Read Codex rollouts (read-only). Newest first, capped per repo like Claude."""
    sessions: list[dict] = []
    if not CODEX_SESSIONS_DIR.exists():
        return sessions

    files = []
    try:
        for path in CODEX_SESSIONS_DIR.rglob("rollout-*.jsonl"):
            try:
                files.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return sessions
    files.sort(reverse=True)             # newest first across the whole date tree

    names = _codex_thread_names()
    per_repo: dict[str, int] = {}
    for mtime_raw, path in files:
        mtime = datetime.fromtimestamp(mtime_raw, tz=timezone.utc)
        if mtime < cutoff:
            break                        # the rest are older still (sorted)

        try:
            info = get_summary(path, summarize_codex)
        except OSError:
            continue
        if not info or not info["cwd"] or info["last_role"] is None:
            continue

        root = os.path.normpath(repo_root_of(info["cwd"]))
        if per_repo.get(root, 0) >= MAX_PER_DIR:
            continue                     # already have enough recent sessions for this repo

        if info.get("session_id") in names:
            info = {**info, "title": names[info["session_id"]]}
        card = _build_session(info, mtime, now, path.stem, "codex")
        if card:
            per_repo[root] = per_repo.get(root, 0) + 1
            sessions.append(card)
    return sessions


def _gather_forced(now: datetime, wanted: set[str], have: set[str]) -> list[dict]:
    """Build cards for pinned/archived ids that the recency window dropped.

    Without this, a pinned session ages out of the 24h / per-repo window and
    silently disappears while its id lingers in the saved state — the archive
    view goes empty even though the count says otherwise. We look the transcript
    back up by id and force-include it, ignoring the cutoff and per-repo cap.
    """
    missing = {i for i in wanted if i not in have}
    if not missing:
        return []
    extra: list[dict] = []

    # Claude: the transcript filename stem *is* the session id, so it's a cheap
    # direct lookup across the project dirs.
    if "claude" in SOURCES and PROJECTS_DIR.exists():
        for sid in list(missing):
            if not _ID_RE.fullmatch(sid):
                continue
            for project_dir in PROJECTS_DIR.iterdir():
                if not project_dir.is_dir():
                    continue
                cand = project_dir / (sid + ".jsonl")
                if not cand.exists():
                    continue
                try:
                    mtime = datetime.fromtimestamp(cand.stat().st_mtime, tz=timezone.utc)
                    info = get_summary(cand)
                except OSError:
                    info = None
                if info and info["cwd"] and info["last_role"] is not None:
                    card = _build_session(info, mtime, now, cand.stem, "claude", force=True)
                    if card:
                        extra.append(card)
                        missing.discard(sid)
                break

    # Codex: the id isn't the filename, so scan rollouts (newest first) until the
    # wanted ids are found. Summaries are mtime-cached, so repeat polls stay cheap.
    if missing and "codex" in SOURCES and CODEX_SESSIONS_DIR.exists():
        try:
            files = sorted(CODEX_SESSIONS_DIR.rglob("rollout-*.jsonl"),
                           key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            files = []
        names = _codex_thread_names()
        for path in files:
            if not missing:
                break
            try:
                info = get_summary(path, summarize_codex)
            except OSError:
                continue
            if not info or not info["cwd"] or info["last_role"] is None:
                continue
            sid = info.get("session_id") or path.stem
            if sid not in missing:
                continue
            if info.get("session_id") in names:
                info = {**info, "title": names[info["session_id"]]}
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            card = _build_session(info, mtime, now, path.stem, "codex", force=True)
            if card:
                extra.append(card)
            missing.discard(sid)
    return extra


def gather_sessions() -> list[dict]:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=HOURS_BACK)
    sessions: list[dict] = []

    if "claude" in SOURCES:
        sessions += _gather_claude(now, cutoff)
    if "codex" in SOURCES:
        sessions += _gather_codex(now, cutoff)

    # Pinned/archived sessions must persist even once they fall outside the
    # recency window, otherwise pins vanish and the archive shows empty.
    state = load_state()
    wanted = set(state["pinned"]) | set(state["archived"])
    if wanted:
        have = {s["session_id"] for s in sessions}
        sessions += _gather_forced(now, wanted, have)

    priority = {"working": 0, "waiting": 1, "finished": 2, "idle": 3}
    sessions.sort(key=lambda s: (priority.get(s["status"], 9), -s["mtime"]))
    return sessions


def resolve_active(sessions, repos, root: str, repo: str):
    """Decide which repository the dashboard is currently scoped to."""
    candidate = None
    if repo and "${" not in repo:
        candidate = repo
    elif root and "${" not in root:
        candidate = os.path.basename(os.path.normpath(root))
    if not candidate:
        return None
    for known in repos:                       # canonicalise casing
        if known.lower() == candidate.lower():
            return known
    return candidate                          # repo with no recent sessions


# ── safe "open in editor" ─────────────────────────────────────────────────────

def open_in_editor(path: str, allowed: set[str]) -> bool:
    """Open *path* in the configured editor — only if it is a known session cwd."""
    key = os.path.normcase(os.path.normpath(path))
    if key not in allowed:
        return False                          # allow-list guard against injection
    exe = shutil.which(EDITOR)
    if not exe:
        return False
    try:
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            subprocess.Popen(["cmd", "/c", exe, path],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.Popen([exe, path])
        return True
    except OSError:
        return False


def allowed_cwds(sessions) -> set[str]:
    """Every path the Open button is permitted to launch (session dirs + repo roots)."""
    allowed = set()
    for s in sessions:
        allowed.add(os.path.normcase(os.path.normpath(s["cwd"])))
        allowed.add(os.path.normcase(os.path.normpath(s["root"])))
    return allowed


_ID_RE = re.compile(r"[A-Za-z0-9._-]+")

# Track the resume windows we spawn so a second click re-focuses instead of
# launching a duplicate (which would interleave the transcript).
_OPENED: dict[str, tuple] = {}      # session_id -> (Popen, window_title)
_OPENED_LOCK = threading.Lock()


def _focus_window_by_title(title: str) -> bool:
    """Bring an existing console window with the given title to the foreground (Windows)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value == title:
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(_cb, 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)            # SW_RESTORE (un-minimise)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def open_session_in_terminal(session_id: str, workdir: str, repo: str = "") -> bool:
    """Resume a session in a terminal — re-focusing an already-open window if possible.

    *session_id* is validated against a strict character class and *workdir* comes
    from the trusted session list, so no untrusted text reaches a shell.
    """
    if not _ID_RE.fullmatch(session_id):
        return False
    claude = shutil.which("claude")
    if not claude:
        return False

    # Re-focus an existing live window for this session instead of duplicating it.
    with _OPENED_LOCK:
        existing = _OPENED.get(session_id)
    if existing and existing[0].poll() is None and _focus_window_by_title(existing[1]):
        return True

    title = f"Claude - {repo or 'session'} - {session_id[:8]}"
    try:
        if os.name == "nt":
            cl = claude.replace("'", "''")
            inner = f"& '{cl}' --resume '{session_id}'"
            wt = shutil.which("wt") if TERMINAL in ("auto", "wt") else None
            if (TERMINAL == "wt" or (TERMINAL == "auto" and wt)) and wt:
                # Windows Terminal — opens a titled tab in the existing wt window.
                proc = subprocess.Popen(
                    [wt, "-w", "0", "nt", "-d", workdir, "--title", title,
                     "powershell", "-NoLogo", "-NoProfile", "-NoExit", "-Command", inner])
            else:
                wd = workdir.replace("'", "''")      # PowerShell single-quote escape
                ti = title.replace("'", "''")
                command = (f"$Host.UI.RawUI.WindowTitle = '{ti}'; "
                           f"Set-Location -LiteralPath '{wd}'; {inner}")
                proc = subprocess.Popen(
                    ["powershell", "-NoLogo", "-NoProfile", "-NoExit", "-Command", command],
                    creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
                )
        elif sys.platform == "darwin":
            inner = f"cd {shlex.quote(workdir)} && {shlex.quote(claude)} --resume {shlex.quote(session_id)}"
            script = f'tell application "Terminal" to do script {json.dumps(inner)}\n' \
                     'tell application "Terminal" to activate'
            proc = subprocess.Popen(["osascript", "-e", script])
        else:  # Linux / *nix — best effort across common terminals
            inner = f"cd {shlex.quote(workdir)} && {shlex.quote(claude)} --resume {shlex.quote(session_id)}; exec $SHELL"
            proc = None
            for term in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm"):
                if not shutil.which(term):
                    continue
                if term == "gnome-terminal":
                    proc = subprocess.Popen([term, "--", "bash", "-lc", inner])
                else:
                    proc = subprocess.Popen([term, "-e", f"bash -lc {shlex.quote(inner)}"])
                break
            if proc is None:
                return False
        with _OPENED_LOCK:
            _OPENED[session_id] = (proc, title)
        return True
    except OSError:
        return False


def find_session(sessions, session_id: str):
    return next((s for s in sessions if s["session_id"] == session_id), None)


# ── answering a waiting session (headless resume) ─────────────────────────────

_ANSWERING = set()
_ANSWERING_LOCK = threading.Lock()


def answer_session(session_id: str, text: str) -> dict:
    """Send *text* into a waiting session via `claude --resume <id> -p` (same transcript)."""
    if not _ID_RE.fullmatch(session_id or ""):
        return {"ok": False, "error": "invalid session id"}
    if not (text or "").strip():
        return {"ok": False, "error": "empty answer"}
    claude = shutil.which("claude")
    if not claude:
        return {"ok": False, "error": "claude CLI not found on PATH"}

    match = find_session(gather_sessions(), session_id)
    if not match:
        return {"ok": False, "error": "unknown session"}
    if match.get("agent", "claude") != "claude":
        return {"ok": False, "error": "this source is read-only"}
    workdir = match["cwd"] if os.path.isdir(match["cwd"]) else match["root"]

    with _ANSWERING_LOCK:
        if session_id in _ANSWERING:
            return {"ok": False, "error": "already answering this session"}
        _ANSWERING.add(session_id)
    try:
        proc = subprocess.run(
            [claude, "--resume", session_id, "-p", text,
             "--output-format", "json", "--permission-mode", ANSWER_PERMISSION],
            cwd=workdir, capture_output=True, text=True, timeout=ANSWER_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timed out waiting for the agent"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        with _ANSWERING_LOCK:
            _ANSWERING.discard(session_id)

    reply, aborted = "", proc.returncode != 0
    try:
        data = json.loads(proc.stdout)
        reply = (data.get("result") or "").strip()
        if data.get("is_error"):
            aborted = True
    except (ValueError, TypeError):
        reply = (proc.stdout or proc.stderr or "").strip()

    fresh = find_session(gather_sessions(), session_id) or {}   # cache re-reads (file changed)
    return {
        "ok": not aborted,
        "aborted": aborted,
        "reply": reply[:2000],
        "questions": fresh.get("questions", []),
        "status": fresh.get("status", ""),
        "preview": fresh.get("preview", ""),
    }


# ── desktop notifications on "needs you" transitions ──────────────────────────

_TOAST_PS = r"""
$ErrorActionPreference='SilentlyContinue'
[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null
[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]|Out-Null
$xml=New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast activationType='protocol' launch='http://localhost:%PORT%/'><visual><binding template='ToastGeneric'><text></text><text></text></binding></visual>%AUDIO%</toast>")
$t=$xml.GetElementsByTagName('text')
$t.Item(0).AppendChild($xml.CreateTextNode($env:CD_NOTIF_TITLE))|Out-Null
$t.Item(1).AppendChild($xml.CreateTextNode($env:CD_NOTIF_BODY))|Out-Null
$toast=New-Object Windows.UI.Notifications.ToastNotification $xml
$appId='{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
"""


def notify(title: str, body: str) -> None:
    """Fire a native desktop notification. Title/body pass via env (no injection)."""
    env = {**os.environ, "CD_NOTIF_TITLE": title, "CD_NOTIF_BODY": body}
    audio = "" if NOTIFY_SOUND else "<audio silent='true'/>"
    try:
        if os.name == "nt":
            script = _TOAST_PS.replace("%PORT%", str(PORT)).replace("%AUDIO%", audio)
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                              "-Command", script], env=env,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif sys.platform == "darwin":
            subprocess.Popen(["osascript", "-e",
                              f"display notification {json.dumps(body)} with title {json.dumps(title)}"])
        elif shutil.which("notify-send"):
            subprocess.Popen(["notify-send", title, body])
    except OSError:
        pass


def notification_watcher():
    """Poll sessions and toast whenever one newly flips to a notify-worthy state.

    Reads NOTIFY_* globals each loop so settings changes apply live.
    """
    prev, first = {}, True
    while True:
        try:
            sessions = {s["session_id"]: s for s in gather_sessions()}
            if not first and NOTIFY_ENABLED:
                for sid, s in sessions.items():
                    st = s["status"]
                    if st in NOTIFY_ON and prev.get(sid) != st:
                        head = "Claude needs your answer" if st == "waiting" else "Claude finished"
                        notify(head, f"{s.get('repo', '?')}: {s.get('title', '')}")
            prev = {sid: s["status"] for sid, s in sessions.items()}
            first = False
        except Exception:
            pass
        time.sleep(max(1.0, NOTIFY_POLL))


# ── HTTP server ───────────────────────────────────────────────────────────────

class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ClaudeDashboard"

    def _local_only(self) -> bool:
        """Reject requests whose Host header is not loopback (DNS-rebinding guard)."""
        host = self.headers.get("Host", "")
        hostname = host.rsplit(":", 1)[0]
        return hostname in ("127.0.0.1", "localhost", "[::1]", "::1")

    def do_GET(self):
        if not self._local_only():
            return self._send(403, "text/plain", b"forbidden")

        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/":
            ui = json.dumps({
                "pollMs": POLL_MS, "theme": THEME, "title": TITLE,
                "contextLimit": CONTEXT_LIMIT, "defaultFilter": DEFAULT_FILTER,
                "openTarget": OPEN_TARGET, "sourcesMulti": len(SOURCES) > 1,
                "cfg": {k: C.get(k, _DEFAULTS.get(k, "")) for k in LIVE_KEYS},
            })
            page = PAGE.replace("__VERSION__", page_version()).replace("__CONFIG__", ui)
            return self._send(200, "text/html; charset=utf-8", page.encode("utf-8"))

        if parsed.path == "/api/sessions":
            return self._api_sessions(query)

        if parsed.path == "/api/state":
            return self._send(200, "application/json; charset=utf-8",
                              json.dumps(load_state()).encode("utf-8"))

        if parsed.path == "/open":
            return self._open(query)

        return self._send(404, "text/plain", b"not found")

    def do_POST(self):
        if not self._local_only():
            return self._send(403, "text/plain", b"forbidden")
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/answer":
            return self._answer()
        if parsed.path == "/config":
            return self._save_config()
        if parsed.path == "/api/state":
            return self._save_state()
        return self._send(404, "text/plain", b"not found")

    def _save_state(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = {}
        state = update_state(body.get("action", ""), body.get("id", ""),
                             bool(body.get("on", False)),
                             str(body.get("name", "") or ""))
        if state is None:
            return self._send(400, "application/json; charset=utf-8",
                              json.dumps({"ok": False}).encode("utf-8"))
        self._send(200, "application/json; charset=utf-8",
                   json.dumps({"ok": True, **state}).encode("utf-8"))

    def _save_config(self):
        global _CONFIG_GEN
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = {}
        updates = body.get("updates", body)
        if not isinstance(updates, dict):
            updates = {}
        ok = save_config(updates)
        if ok:
            reload_config()
            _CONFIG_GEN += 1
        self._send(200 if ok else 400, "application/json; charset=utf-8",
                   json.dumps({"ok": ok, "version": page_version()}).encode("utf-8"))

    def _answer(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = {}
        result = answer_session(body.get("id", ""), body.get("text", ""))
        code = 400 if result.get("error") else 200
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(result).encode("utf-8"))

    def _api_sessions(self, query):
        sessions = gather_sessions()
        repos = sorted({s["repo"] for s in sessions}, key=str.lower)
        active = resolve_active(
            sessions, repos,
            query.get("root", [""])[0],
            query.get("repo", [""])[0],
        )
        shown = [s for s in sessions if active is None or s["repo"].lower() == active.lower()]
        payload = {
            "active": active,
            "repos": repos,
            "now": datetime.now(timezone.utc).timestamp(),
            "version": page_version(),
            "sessions": shown,
        }
        self._send(200, "application/json; charset=utf-8",
                   json.dumps(payload).encode("utf-8"))

    def _open(self, query):
        sessions = gather_sessions()
        session_id = query.get("id", [""])[0]
        path = query.get("path", [""])[0]

        if session_id:                       # resume the session in a new terminal
            match = find_session(sessions, session_id)
            ok = False
            if match and match.get("agent", "claude") == "claude":   # Codex is read-only
                workdir = match["cwd"] if os.path.isdir(match["cwd"]) else match["root"]
                ok = open_session_in_terminal(session_id, workdir, match["repo"])
        elif path:                           # legacy: just focus the repo window
            ok = open_in_editor(path, allowed_cwds(sessions))
        else:
            ok = False

        self._send(200 if ok else 400, "application/json",
                   json.dumps({"ok": ok}).encode("utf-8"))

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass  # quiet


# ── front-end (single self-contained page, no external resources) ──────────────

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Simple Agent Session Manager</title>
<style>
  :root {
    --bg:        #F0EEE6;
    --surface:   #FFFFFF;
    --surface-2: #FAF9F4;
    --border:    #E4E1D6;
    --text:      #1F1E1D;
    --text-dim:  #84837B;
    --accent:    #C45F3C;
    --accent-h:  #AD4F30;
    --waiting:   #C58220;
    --working:   #4F9D69;
    --done:      #A6A399;
    --shadow:    0 1px 2px rgba(40,38,33,.06), 0 4px 16px rgba(40,38,33,.05);
    --radius:    13px;
    --font-sans: ui-sans-serif, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --font-serif: "Tiempos Headline", Georgia, "Times New Roman", serif;
  }
  /* Dark palette — applied when JS sets data-theme="dark" (config theme=dark, or
     theme=auto + the OS is in dark mode). Light is the :root default above. */
  :root[data-theme="dark"] {
    --bg:        #262624;
    --surface:   #30302E;
    --surface-2: #2B2B29;
    --border:    #403E39;
    --text:      #F4F3ED;
    --text-dim:  #A29F95;
    --accent:    #D97757;
    --accent-h:  #E48B6D;
    --waiting:   #E0A23C;
    --working:   #6FBF87;
    --done:      #6C6960;
    --shadow:    0 1px 2px rgba(0,0,0,.25), 0 6px 20px rgba(0,0,0,.22);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html { color-scheme: light dark; }
  body {
    font-family: var(--font-sans);
    background: var(--bg);
    color: var(--text);
    -webkit-font-smoothing: antialiased;
    padding: 22px 18px 40px;
    max-width: 720px;
    margin: 0 auto;
  }
  header { margin-bottom: 18px; }
  .top {
    display: flex; align-items: baseline;
    justify-content: space-between; gap: 12px;
  }
  h1 {
    font-family: var(--font-serif);
    font-weight: 500;
    font-size: 25px;
    letter-spacing: -.01em;
  }
  .live {
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 11.5px; color: var(--text-dim);
    text-transform: uppercase; letter-spacing: .08em;
  }
  .live .dot {
    width: 7px; height: 7px; border-radius: 50%;
    background: var(--working);
    box-shadow: 0 0 0 0 rgba(79,157,105,.5);
    animation: pulse 2.4s infinite;
  }
  @keyframes pulse {
    0%   { box-shadow: 0 0 0 0 rgba(79,157,105,.45); }
    70%  { box-shadow: 0 0 0 6px rgba(79,157,105,0); }
    100% { box-shadow: 0 0 0 0 rgba(79,157,105,0); }
  }
  .controls {
    display: flex; align-items: center; gap: 14px;
    margin-top: 14px; flex-wrap: wrap;
  }
  .select-wrap { position: relative; }
  select {
    appearance: none; -webkit-appearance: none;
    font-family: var(--font-sans); font-size: 13.5px; font-weight: 500;
    color: var(--text);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 8px 34px 8px 13px;
    cursor: pointer;
    box-shadow: var(--shadow);
    transition: border-color .15s;
  }
  select:hover { border-color: var(--accent); }
  select:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
  .select-wrap::after {
    content: ""; position: absolute; right: 13px; top: 50%;
    width: 8px; height: 8px; pointer-events: none;
    border-right: 1.6px solid var(--text-dim);
    border-bottom: 1.6px solid var(--text-dim);
    transform: translateY(-70%) rotate(45deg);
  }
  .filters { display: flex; gap: 6px; flex-wrap: wrap; }
  .filter-chip {
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 12px; font-weight: 500; color: var(--text-dim);
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 20px; padding: 5px 11px; cursor: pointer;
    transition: border-color .14s, color .14s, background .14s;
    user-select: none;
  }
  .filter-chip:hover { border-color: var(--accent); color: var(--text); }
  .filter-chip.active {
    color: var(--text); border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 12%, var(--surface));
  }
  .filter-chip b { color: var(--text); font-weight: 700; }
  .filter-chip .s-dot {
    display: inline-block; width: 7px; height: 7px;
    border-radius: 50%; vertical-align: middle;
  }
  .s-dot.waiting  { background: var(--waiting); }
  .s-dot.working  { background: var(--working); }
  .s-dot.finished { background: var(--done); }

  ul.sessions { list-style: none; display: flex; flex-direction: column; gap: 9px; }
  li.card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
    padding: 14px 15px;
    display: flex; align-items: center; gap: 13px;
    cursor: pointer;
    position: relative; overflow: hidden;
    transition: transform .12s ease, border-color .12s ease;
  }
  li.card:hover { transform: translateY(-1px); border-color: var(--accent); }

  /* Sessions that need YOU are emphasised (no left bar — just a soft tint). */
  li.card.waiting {
    border-color: color-mix(in srgb, var(--waiting) 50%, var(--border));
    background: color-mix(in srgb, var(--waiting) 6%, var(--surface));
  }
  li.card.waiting .title { font-weight: 700; }
  li.card.finished { opacity: .9; }
  li.card.pinned { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); }

  .status-ico {
    flex-shrink: 0; width: 22px; height: 22px;
    display: flex; align-items: center; justify-content: center;
  }
  .status-ico .ring {
    width: 11px; height: 11px; border-radius: 50%;
    border: 2px solid var(--done);
  }
  .card.waiting .status-ico .ring {
    border-color: var(--waiting); background: var(--waiting);
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--waiting) 60%, transparent);
    animation: ping 1.8s ease-out infinite;
  }
  @keyframes ping {
    0%   { box-shadow: 0 0 0 0 color-mix(in srgb, var(--waiting) 55%, transparent); }
    70%  { box-shadow: 0 0 0 7px transparent; }
    100% { box-shadow: 0 0 0 0 transparent; }
  }
  .card.working .status-ico .ring {
    border-color: var(--working); border-right-color: transparent;
    animation: spin 1s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .card.finished .status-ico .ring { border-color: var(--done); }

  .body { flex: 1; min-width: 0; }
  .title-row { display: flex; align-items: center; gap: 8px; }
  .title {
    font-size: 14px; font-weight: 600; color: var(--text);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .branch {
    flex-shrink: 0; font-size: 10.5px; color: var(--text-dim);
    background: var(--surface-2); border: 1px solid var(--border);
    padding: 1px 7px; border-radius: 20px;
    font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  }
  .agent-badge {
    flex-shrink: 0; font-size: 9.5px; font-weight: 700; letter-spacing: .04em;
    text-transform: uppercase; padding: 1px 6px; border-radius: 20px;
    border: 1px solid var(--border); color: var(--text-dim);
    background: var(--surface-2);
  }
  .agent-badge.codex { color: #10a37f; border-color: #10a37f55; background: #10a37f1a; }
  .meta { font-size: 12px; margin-top: 3px; color: var(--text-dim); }
  .meta .label { font-weight: 600; }
  .label.waiting  { color: var(--waiting); }
  .label.working  { color: var(--working); }
  .label.finished { color: var(--text-dim); }
  .preview {
    font-size: 12px; color: var(--text-dim); margin-top: 5px;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
    overflow: hidden; line-height: 1.45; opacity: .85;
  }
  /* per-session stats: context bar · tokens · duration · messages */
  .stats {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    margin-top: 7px; font-size: 11px; color: var(--text-dim);
    font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  }
  .stat { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
  .stat .k { opacity: .65; }
  .ctx { display: inline-flex; align-items: center; gap: 6px; }
  .ctxbar {
    width: 54px; height: 5px; border-radius: 3px;
    background: var(--surface-2); border: 1px solid var(--border);
    overflow: hidden;
  }
  .ctxbar > i {
    display: block; height: 100%; border-radius: 3px;
    background: var(--accent);
  }
  .open-btn {
    flex-shrink: 0; font-family: var(--font-sans);
    font-size: 12.5px; font-weight: 600;
    color: #fff; background: var(--accent);
    border: none; border-radius: 8px; padding: 7px 14px;
    cursor: pointer; transition: background .14s;
  }
  .open-btn:hover { background: var(--accent-h); }
  .open-btn.ok { background: var(--working); }

  .empty {
    text-align: center; color: var(--text-dim);
    padding: 60px 20px; font-size: 13.5px; line-height: 1.6;
  }
  .empty .big { font-family: var(--font-serif); font-size: 18px; color: var(--text); display: block; margin-bottom: 6px; }
  .repo-empty code {
    font-family: ui-monospace, Consolas, monospace; font-size: 12px;
    background: var(--surface-2); padding: 1px 6px; border-radius: 5px;
  }

  /* right-side controls: action icons + primary button */
  .actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
  .icon-btn {
    width: 28px; height: 28px; padding: 0; border-radius: 7px;
    display: inline-flex; align-items: center; justify-content: center;
    background: transparent; border: 1px solid transparent; cursor: pointer;
    color: var(--text-dim); transition: background .14s, color .14s, border-color .14s;
  }
  .icon-btn:hover { background: var(--surface-2); color: var(--text); border-color: var(--border); }
  .icon-btn svg { width: 15px; height: 15px; display: block; }
  .icon-btn.pinned { color: var(--accent); }
  .icon-btn.colored { color: var(--text); }

  /* color picker popover (positioned on <body>, anchored to the paintbrush) */
  .color-pop {
    position: fixed; z-index: 60;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 11px; box-shadow: 0 12px 34px rgba(0,0,0,.28);
    padding: 9px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 7px;
  }
  .color-pop .sw {
    width: 22px; height: 22px; border-radius: 7px; padding: 0; cursor: pointer;
    border: 1.5px solid color-mix(in srgb, #000 14%, transparent);
    display: flex; align-items: center; justify-content: center;
  }
  .color-pop .sw.clear {
    background: var(--surface-2); color: var(--text-dim);
    border-color: var(--border); font-size: 12px; line-height: 1;
  }
  .color-pop .sw.sel { outline: 2px solid var(--text); outline-offset: 1.5px; }
  .answer-btn { background: var(--waiting); }
  .answer-btn:hover { background: color-mix(in srgb, var(--waiting) 85%, #000); }

  /* answer modal */
  .overlay {
    position: fixed; inset: 0; z-index: 50;
    background: color-mix(in srgb, #000 45%, transparent);
    backdrop-filter: blur(2px);
    display: flex; align-items: center; justify-content: center; padding: 18px;
  }
  .modal {
    width: 100%; max-width: 560px; max-height: 88vh; overflow: hidden;
    display: flex; flex-direction: column;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 15px; box-shadow: 0 18px 60px rgba(0,0,0,.35);
  }
  .modal-head {
    padding: 16px 18px 12px; border-bottom: 1px solid var(--border);
    display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
  }
  .modal-head .m-title { font-family: var(--font-serif); font-size: 17px; }
  .modal-head .m-sub { font-size: 12px; color: var(--text-dim); margin-top: 3px; }
  .modal-close { font-size: 18px; line-height: 1; }
  .modal-body { padding: 14px 18px; overflow-y: auto; }
  .q-block { margin-bottom: 16px; }
  .q-head {
    font-size: 11px; text-transform: uppercase; letter-spacing: .07em;
    color: var(--text-dim); margin-bottom: 4px;
  }
  .q-text { font-size: 14px; font-weight: 600; margin-bottom: 9px; line-height: 1.4; }
  .opt {
    display: block; width: 100%; text-align: left; cursor: pointer;
    background: var(--surface-2); border: 1px solid var(--border);
    border-radius: 9px; padding: 9px 12px; margin-bottom: 7px;
    transition: border-color .12s, background .12s;
  }
  .opt:hover { border-color: var(--accent); }
  .opt.sel { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--surface)); }
  .opt .ol { font-size: 13px; font-weight: 600; color: var(--text); }
  .opt .od { font-size: 12px; color: var(--text-dim); margin-top: 2px; line-height: 1.4; }
  .answer-text {
    width: 100%; min-height: 76px; resize: vertical;
    font-family: var(--font-sans); font-size: 13.5px; color: var(--text);
    background: var(--surface-2); border: 1px solid var(--border);
    border-radius: 10px; padding: 10px 12px; margin-top: 4px;
  }
  .answer-text:focus { outline: 2px solid var(--accent); outline-offset: 0; border-color: var(--accent); }
  .reply {
    background: var(--surface-2); border: 1px solid var(--border);
    border-radius: 10px; padding: 11px 13px; margin-bottom: 14px;
    font-size: 13px; line-height: 1.5; white-space: pre-wrap;
    max-height: 240px; overflow-y: auto;
  }
  .reply .who { font-size: 11px; color: var(--text-dim); margin-bottom: 5px; text-transform: uppercase; letter-spacing: .06em; }
  .modal-foot {
    padding: 12px 18px; border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
  }
  .modal-foot .hint { font-size: 11px; color: var(--text-dim); }
  .send-btn {
    font-family: var(--font-sans); font-size: 13.5px; font-weight: 600;
    color: #fff; background: var(--accent); border: none;
    border-radius: 9px; padding: 9px 18px; cursor: pointer;
  }
  .send-btn:hover { background: var(--accent-h); }
  .send-btn:disabled { opacity: .5; cursor: default; }
  .spinner {
    width: 15px; height: 15px; border-radius: 50%; display: inline-block;
    border: 2px solid color-mix(in srgb, #fff 40%, transparent); border-top-color: #fff;
    animation: spin .8s linear infinite; vertical-align: -2px; margin-right: 7px;
  }

  /* header right cluster + settings form */
  .head-right { display: flex; align-items: center; gap: 10px; }
  .settings-grid { display: grid; grid-template-columns: 1fr auto; gap: 11px 14px; align-items: center; }
  .settings-grid > label { font-size: 13px; color: var(--text); }
  .settings-grid .ctl { justify-self: end; }
  .settings-grid select,
  .settings-grid input[type="number"],
  .settings-grid input[type="text"] {
    font-family: var(--font-sans); font-size: 13px; color: var(--text);
    background: var(--surface-2); border: 1px solid var(--border);
    border-radius: 7px; padding: 5px 9px; min-width: 130px;
  }
  .settings-grid input[type="text"] { min-width: 190px; }
  .settings-grid select:focus,
  .settings-grid input:focus { outline: 2px solid var(--accent); outline-offset: 0; border-color: var(--accent); }
  .set-multi { display: flex; gap: 12px; }
  .set-multi label { display: flex; align-items: center; gap: 5px; font-size: 12.5px; color: var(--text-dim); }
  .switch { width: 38px; height: 22px; appearance: none; -webkit-appearance: none;
    background: var(--border); border-radius: 11px; position: relative; cursor: pointer; transition: background .15s; }
  .switch:checked { background: var(--accent); }
  .switch::after { content: ""; position: absolute; top: 2px; left: 2px; width: 18px; height: 18px;
    border-radius: 50%; background: #fff; transition: left .15s; }
  .switch:checked::after { left: 18px; }
  .set-note { font-size: 11px; color: var(--text-dim); margin-top: 12px; line-height: 1.5; }
</style>
</head>
<body>
<header>
  <div class="top">
    <h1>Simple Agent Session Manager</h1>
    <div class="head-right">
      <span class="live"><span class="dot"></span> live</span>
      <button id="gear-btn" class="icon-btn" title="Settings" aria-label="Settings"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg></button>
    </div>
  </div>
  <div class="controls">
    <div class="select-wrap">
      <select id="repo-select" aria-label="Filter by repository"></select>
    </div>
    <div class="filters" id="filters"></div>
  </div>
</header>
<ul class="sessions" id="list"></ul>
<div id="modal-root"></div>

<script>
"use strict";
const PAGE_VERSION = "__VERSION__";   // baked in at load; auto-reload if server is newer
const UI = __CONFIG__;                // settings injected from config.ini
const params = new URLSearchParams(location.search);

// title / branding
document.title = UI.title || "Simple Agent Session Manager";
document.addEventListener("DOMContentLoaded", () => {
  const h1 = document.querySelector("h1"); if (h1) h1.textContent = UI.title || "Simple Agent Session Manager";
});

// theme: auto follows the OS; light/dark force it
function applyTheme() {
  const t = (UI.theme === "light" || UI.theme === "dark")
    ? UI.theme
    : (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.documentElement.setAttribute("data-theme", t);
}
applyTheme();
try { matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme); } catch {}

function rootParam() {
  const r = params.get("root") || "";
  return r.includes("${") ? "" : r;   // ignore unsubstituted VS Code variable
}

// repo + status filters persist in the URL so a manual choice survives reloads
let repoOverride = params.get("repo") || "";
let statusFilter = params.get("filter") || UI.defaultFilter || "";   // "" | working | waiting | finished
let showArchived = false;
let lastSig = "";                                 // skip re-render when nothing changed
let modalOpen = false;

// ── pin / archive state (persisted server-side so it survives restarts) ───────
// The browser used to keep this in localStorage, but VS Code's embedded browser
// wipes that on restart and the server also dropped pinned/archived sessions once
// they aged out of the 24h window. State now lives on disk next to config.ini.
let pinned   = new Set();
let archived = new Set();
let colors   = {};                               // session_id -> color name
async function loadState() {
  try {
    const r = await fetch("/api/state");
    if (!r.ok) return;
    const d = await r.json();
    pinned   = new Set(d.pinned   || []);
    archived = new Set(d.archived || []);
    colors   = d.colors || {};
  } catch {}
}

// Curated per-card colors: name -> base hue. The card's border and background
// tint are mixed from this hue against the theme, so they adapt to light/dark.
// Stored by name server-side, so these shades can change without migrating state.
const CELL_COLORS = {
  coral:  "#D7553F", amber:  "#D08B2C", green: "#5C9A4E", teal: "#3E9E92",
  blue:   "#4C7BD0", violet: "#8268CE", pink:  "#CB5C95", slate: "#6F7E92",
};
function cardBorderColor(hue) { return `color-mix(in srgb, ${hue} 60%, var(--border))`; }
function cardTintColor(hue)   { return `color-mix(in srgb, ${hue} 14%, var(--surface))`; }
function persistState(action, id, on) {
  fetch("/api/state", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, id, on }),
  }).catch(() => {});                            // optimistic: UI already updated
}
function togglePin(id) {
  const on = !pinned.has(id);
  on ? pinned.add(id) : pinned.delete(id);
  persistState("pin", id, on); lastSig = ""; refresh();
}
function toggleArchive(id) {
  const on = !archived.has(id);
  on ? archived.add(id) : archived.delete(id);
  persistState("archive", id, on); lastSig = ""; refresh();
}
function setColor(id, name) {
  if (name) colors[id] = name; else delete colors[id];
  fetch("/api/state", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "color", id, name: name || "" }),
  }).catch(() => {});                            // optimistic: UI already updated
  closeColorPop(); lastSig = ""; refresh();
}

// ── color picker popover ──────────────────────────────────────────────────────
let _colorPop = null;
function closeColorPop() { if (_colorPop) { _colorPop.remove(); _colorPop = null; } }
function openColorPop(btn, s) {
  if (_colorPop) { closeColorPop(); return; }     // second click on the brush closes it
  const cur = colors[s.session_id];
  const pop = document.createElement("div");
  pop.className = "color-pop";
  pop.addEventListener("click", (e) => e.stopPropagation());
  for (const [name, hue] of Object.entries(CELL_COLORS)) {
    const sw = document.createElement("button");
    sw.className = "sw" + (cur === name ? " sel" : "");
    sw.style.background = hue; sw.title = name;
    sw.addEventListener("click", () => setColor(s.session_id, name));
    pop.appendChild(sw);
  }
  const clr = document.createElement("button");
  clr.className = "sw clear" + (cur ? "" : " sel");
  clr.title = "Clear color"; clr.textContent = "✕";
  clr.addEventListener("click", () => setColor(s.session_id, ""));
  pop.appendChild(clr);

  document.body.appendChild(pop);                 // on body: card has overflow:hidden
  const r = btn.getBoundingClientRect();
  const pr = pop.getBoundingClientRect();
  let left = Math.max(8, r.right - pr.width);
  let top  = r.bottom + 6;
  if (top + pr.height > window.innerHeight - 8) top = r.top - pr.height - 6;
  pop.style.left = left + "px";
  pop.style.top  = top + "px";
  _colorPop = pop;
}
document.addEventListener("click", () => closeColorPop());   // brush/swatch clicks stopPropagation
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeColorPop(); });
window.addEventListener("scroll", () => closeColorPop(), true);

const ICONS = {
  pin: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></svg>',
  archive: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></svg>',
  unarchive: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8 5.7 4.3A1 1 0 0 1 6.5 4h11a1 1 0 0 1 .8.4L21 8"/><path d="M21 8v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8z"/><path d="m9 13 3-3 3 3"/><path d="M12 10v6"/></svg>',
  paintbrush: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m14.6 17.9-10.7-2.9"/><path d="M18.4 2.6a1 1 0 1 1 3 3L17.4 9.6a.5.5 0 0 0 0 .7l.9.95a2.4 2.4 0 0 1 0 3.4l-.9.94a.5.5 0 0 1-.71 0L8.35 9.35a.5.5 0 0 1 0-.71l.95-.94a2.4 2.4 0 0 1 3.4 0l.95.94a.5.5 0 0 0 .7 0z"/><path d="M9 8c-1.8 2.7-4 3.46-6.58 3.95a.5.5 0 0 0-.3.82l7.32 8.88a1 1 0 0 0 1.18.2C12.74 20.4 16 16.8 16 15"/></svg>',
};
function iconBtn(svg, title, cls, onClick) {
  const b = document.createElement("button");
  b.className = "icon-btn" + (cls ? " " + cls : "");
  b.title = title; b.innerHTML = svg;
  b.addEventListener("click", (e) => { e.stopPropagation(); onClick(); });
  return b;
}

const CONTEXT_LIMIT = UI.contextLimit || 200000;   // reference for the context bar fill

function relTime(mtime, now) {
  const s = Math.max(0, now - mtime);
  if (s < 50)      return "just now";
  if (s < 3600)    return Math.round(s / 60) + "m ago";
  if (s < 86400)   return Math.round(s / 3600) + "h ago";
  return Math.round(s / 86400) + "d ago";
}

function fmtNum(n) {
  if (!n) return "0";
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return Math.round(n / 1e3) + "k";
  return String(n);
}

function fmtDur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60)    return s + "s";
  if (s < 3600)  return Math.round(s / 60) + "m";
  if (s < 86400) { const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
                   return m ? h + "h " + m + "m" : h + "h"; }
  return Math.floor(s / 86400) + "d " + Math.round((s % 86400) / 3600) + "h";
}

const STATUS_LABEL = {
  waiting:  "needs your answer",
  working:  "working…",
  finished: "finished",
  idle:     "idle",
};

function statChip(key, value) {
  const span = document.createElement("span");
  span.className = "stat";
  const k = document.createElement("span"); k.className = "k"; k.textContent = key;
  const v = document.createElement("span"); v.textContent = value;
  span.appendChild(k); span.appendChild(v);
  return span;
}

function buildCard(s, now) {
  const isCodex = s.agent === "codex";    // Codex sessions are surfaced read-only
  const li = document.createElement("li");
  li.className = "card " + s.status + (isCodex ? " readonly" : "");
  li.title = isCodex
    ? "Codex session (read-only)"
    : (s.status === "waiting" ? "Answer this session" : "Resume this session in a terminal");

  const ico = document.createElement("div");
  ico.className = "status-ico";
  const ring = document.createElement("div");
  ring.className = "ring";
  ico.appendChild(ring);

  const body = document.createElement("div");
  body.className = "body";

  const titleRow = document.createElement("div");
  titleRow.className = "title-row";
  const title = document.createElement("span");
  title.className = "title";
  title.textContent = s.title;            // textContent ⇒ no HTML injection
  titleRow.appendChild(title);
  if (isCodex || UI.sourcesMulti) {       // badge the source when more than one is shown
    const badge = document.createElement("span");
    badge.className = "agent-badge" + (isCodex ? " codex" : "");
    badge.textContent = isCodex ? "Codex" : "Claude";
    titleRow.appendChild(badge);
  }
  if (s.branch && s.branch !== "main" && s.branch !== "master") {
    const br = document.createElement("span");
    br.className = "branch";
    br.textContent = s.branch;
    titleRow.appendChild(br);
  }

  const meta = document.createElement("div");
  meta.className = "meta";
  const label = document.createElement("span");
  label.className = "label " + s.status;
  label.textContent = STATUS_LABEL[s.status] || s.status;
  meta.appendChild(label);
  meta.appendChild(document.createTextNode("  ·  " + relTime(s.mtime, now)
      + (s.worktree ? "  ·  worktree" : "")));

  body.appendChild(titleRow);
  body.appendChild(meta);
  if (s.preview) {
    const p = document.createElement("div");
    p.className = "preview";
    p.textContent = s.preview;
    body.appendChild(p);
  }

  // stats: context bar · tokens · duration · messages
  const stats = document.createElement("div");
  stats.className = "stats";
  if (s.context_tokens) {
    const ctx = document.createElement("span");
    ctx.className = "ctx";
    ctx.title = s.context_tokens.toLocaleString() + " tokens in context";
    const bar = document.createElement("span"); bar.className = "ctxbar";
    const fill = document.createElement("i");
    const limit = s.context_limit || CONTEXT_LIMIT;   // Codex reports its own window
    fill.style.width = Math.min(100, (s.context_tokens / limit) * 100) + "%";
    bar.appendChild(fill);
    const lbl = document.createElement("span"); lbl.textContent = fmtNum(s.context_tokens) + " ctx";
    ctx.appendChild(bar); ctx.appendChild(lbl);
    stats.appendChild(ctx);
  }
  if (s.total_tokens)  stats.appendChild(statChip("", fmtNum(s.total_tokens) + " tok"));
  if (s.duration_secs) stats.appendChild(statChip("", fmtDur(s.duration_secs)));
  if (s.msg_count)     stats.appendChild(statChip("", s.msg_count + " msg"));
  if (stats.children.length) body.appendChild(stats);

  const isWaiting = s.status === "waiting";

  const isPinned = pinned.has(s.session_id);
  const isArch = archived.has(s.session_id);
  const actions = document.createElement("div");
  actions.className = "actions";
  actions.appendChild(iconBtn(ICONS.pin, isPinned ? "Unpin" : "Pin",
      isPinned ? "pinned" : "", () => togglePin(s.session_id)));
  actions.appendChild(iconBtn(isArch ? ICONS.unarchive : ICONS.archive,
      isArch ? "Unarchive" : "Archive", "", () => toggleArchive(s.session_id)));
  const colName = colors[s.session_id];
  const brushBtn = iconBtn(ICONS.paintbrush, "Color", colName ? "colored" : "",
      () => openColorPop(brushBtn, s));
  if (colName && CELL_COLORS[colName]) brushBtn.style.color = CELL_COLORS[colName];
  actions.appendChild(brushBtn);

  // Codex is read-only: keep pin/archive, drop Resume/Answer and the card click.
  if (!isCodex) {
    const primary = document.createElement("button");
    primary.className = "open-btn" + (isWaiting ? " answer-btn" : "");
    primary.textContent = isWaiting ? "Answer here" : "Resume";

    const resume = () => {
      primary.textContent = "Opening…";
      const url = UI.openTarget === "window"
        ? "/open?path=" + encodeURIComponent(s.root || s.cwd)
        : "/open?id=" + encodeURIComponent(s.session_id);
      fetch(url)
        .then(r => r.json())
        .then(res => {
          primary.textContent = res.ok ? "Opened" : "Failed";
          primary.classList.toggle("ok", res.ok);
          setTimeout(() => { primary.textContent = "Resume"; primary.classList.remove("ok"); }, 1800);
        })
        .catch(() => { primary.textContent = "Error";
                       setTimeout(() => { primary.textContent = "Resume"; }, 1800); });
    };
    const primaryAction = isWaiting ? () => openAnswerModal(s) : resume;
    primary.addEventListener("click", (e) => { e.stopPropagation(); primaryAction(); });
    actions.appendChild(primary);
    li.addEventListener("click", primaryAction);
  }

  if (isPinned) li.classList.add("pinned");

  // Custom color: tint border + background, but let the urgent "waiting" look win.
  if (colName && CELL_COLORS[colName] && s.status !== "waiting") {
    li.style.borderColor = cardBorderColor(CELL_COLORS[colName]);
    li.style.background  = cardTintColor(CELL_COLORS[colName]);
  }

  li.appendChild(ico);
  li.appendChild(body);
  li.appendChild(actions);
  return li;
}

// ── answer modal ──────────────────────────────────────────────────────────────

function openAnswerModal(s) {
  modalOpen = true;
  const root = document.getElementById("modal-root");
  const selected = (s.questions || []).map(() => new Set());

  const overlay = document.createElement("div");
  overlay.className = "overlay";
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeModal(); });

  const modal = document.createElement("div");
  modal.className = "modal";

  const head = document.createElement("div");
  head.className = "modal-head";
  const htxt = document.createElement("div");
  const mt = document.createElement("div"); mt.className = "m-title"; mt.textContent = s.title;
  const ms = document.createElement("div"); ms.className = "m-sub";
  ms.textContent = s.repo + (s.branch && s.branch !== "main" ? "  ·  " + s.branch : "");
  htxt.appendChild(mt); htxt.appendChild(ms);
  const close = iconBtn("✕", "Close", "modal-close", closeModal);
  close.classList.add("modal-close");
  head.appendChild(htxt); head.appendChild(close);

  const bodyEl = document.createElement("div");
  bodyEl.className = "modal-body";

  function renderQuestions() {
    bodyEl.innerHTML = "";
    const qs = s.questions || [];
    if (qs.length) {
      qs.forEach((q, qi) => {
        const block = document.createElement("div"); block.className = "q-block";
        if (q.header) { const h = document.createElement("div"); h.className = "q-head"; h.textContent = q.header; block.appendChild(h); }
        if (q.question) { const t = document.createElement("div"); t.className = "q-text"; t.textContent = q.question; block.appendChild(t); }
        (q.options || []).forEach(o => {
          const opt = document.createElement("button"); opt.className = "opt";
          const ol = document.createElement("div"); ol.className = "ol"; ol.textContent = o.label;
          opt.appendChild(ol);
          if (o.description) { const od = document.createElement("div"); od.className = "od"; od.textContent = o.description; opt.appendChild(od); }
          opt.addEventListener("click", () => {
            if (!q.multiSelect) { selected[qi].clear(); block.querySelectorAll(".opt").forEach(x => x.classList.remove("sel")); }
            if (selected[qi].has(o.label)) { selected[qi].delete(o.label); opt.classList.remove("sel"); }
            else { selected[qi].add(o.label); opt.classList.add("sel"); }
          });
          block.appendChild(opt);
        });
        bodyEl.appendChild(block);
      });
    } else {
      const t = document.createElement("div"); t.className = "q-text";
      t.textContent = s.preview || "The agent is waiting for your input.";
      bodyEl.appendChild(t);
    }
    const ta = document.createElement("textarea");
    ta.className = "answer-text"; ta.id = "answer-text";
    ta.placeholder = (s.questions && s.questions.length) ? "Add a note, or just pick options above…" : "Type your answer…";
    bodyEl.appendChild(ta);
  }
  renderQuestions();

  const foot = document.createElement("div");
  foot.className = "modal-foot";
  const hint = document.createElement("div"); hint.className = "hint";
  hint.textContent = "Sends via claude --resume";
  const send = document.createElement("button"); send.className = "send-btn"; send.textContent = "Send";
  foot.appendChild(hint); foot.appendChild(send);

  function compose() {
    const parts = [];
    (s.questions || []).forEach((q, qi) => {
      const picks = [...selected[qi]];
      if (picks.length) parts.push((q.header ? q.header + ": " : "") + picks.join(", "));
    });
    const note = (document.getElementById("answer-text") || {}).value || "";
    if (note.trim()) parts.push(note.trim());
    return parts.join("\n");
  }

  send.addEventListener("click", () => {
    const text = compose();
    if (!text) { hint.textContent = "Pick an option or type something first."; return; }
    send.disabled = true;
    send.innerHTML = '<span class="spinner"></span>Sending…';
    hint.textContent = "Agent is working — this can take a moment.";
    fetch("/answer", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: s.session_id, text }),
    }).then(r => r.json()).then(res => {
      send.disabled = false; send.textContent = "Send";
      if (res.error) { hint.textContent = "Error: " + res.error; return; }
      const rep = document.createElement("div"); rep.className = "reply";
      const who = document.createElement("div"); who.className = "who"; who.textContent = "Claude";
      rep.appendChild(who);
      rep.appendChild(document.createTextNode(res.reply || "(no text reply)"));
      bodyEl.insertBefore(rep, bodyEl.firstChild);
      if (res.aborted) {
        hint.textContent = "The agent needs to run tools — open it in a terminal to continue.";
        send.textContent = "Resume in terminal";
        send.onclick = () => { fetch("/open?id=" + encodeURIComponent(s.session_id)); closeModal(); };
        return;
      }
      // continue the loop with whatever it asked next
      s.questions = res.questions || [];
      s.preview = res.preview || s.preview;
      selected.length = 0; (s.questions || []).forEach(() => selected.push(new Set()));
      renderQuestions();
      hint.textContent = res.status === "waiting" ? "Another question — answer below." : "Done. You can close this.";
    }).catch(() => { send.disabled = false; send.textContent = "Send"; hint.textContent = "Network error."; });
  });

  modal.appendChild(head); modal.appendChild(bodyEl); modal.appendChild(foot);
  overlay.appendChild(modal);
  root.appendChild(overlay);
  const ta = document.getElementById("answer-text"); if (ta) ta.focus();
}

function closeModal() {
  modalOpen = false;
  document.getElementById("modal-root").innerHTML = "";
  lastSig = ""; refresh();
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && modalOpen) closeModal(); });

// ── settings panel (gear) ─────────────────────────────────────────────────────

const SETTINGS_FIELDS = [
  { k: "theme", label: "Theme", type: "select", opts: [["auto","auto"],["light","light"],["dark","dark"]] },
  { k: "sources", label: "Session sources", type: "multi", opts: ["claude","codex"] },
  { k: "default_filter", label: "Default filter", type: "select", opts: [["","all"],["working","working"],["waiting","need you"],["finished","finished"]] },
  { k: "open_target", label: "Resume opens", type: "select", opts: [["terminal","new terminal"],["window","focus editor window"]] },
  { k: "terminal", label: "Terminal", type: "select", opts: [["auto","auto"],["powershell","powershell"],["wt","windows terminal"]] },
  { k: "answer_permission", label: "Answer permission", type: "select", opts: [["default","default (safe)"],["acceptEdits","accept edits"],["bypassPermissions","bypass (careful)"]] },
  { k: "notify", label: "Desktop notifications", type: "bool" },
  { k: "notify_sound", label: "Notification sound", type: "bool" },
  { k: "notify_on", label: "Notify on", type: "multi", opts: ["waiting","finished"] },
  { k: "show_finished", label: "Show finished sessions", type: "bool" },
  { k: "poll_interval_secs", label: "Refresh interval (s)", type: "number" },
  { k: "hours_back", label: "Show sessions from last (h)", type: "number" },
  { k: "context_limit", label: "Context bar scale (tokens)", type: "number" },
  { k: "preview_chars", label: "Preview length (chars)", type: "number" },
  { k: "max_sessions_per_repo", label: "Sessions per repo", type: "number" },
  { k: "title", label: "Dashboard title", type: "text" },
];

function isTrue(v) { return ["true","1","yes","on"].includes(String(v).toLowerCase()); }

function openSettings() {
  modalOpen = true;
  const cfg = UI.cfg || {};
  const overlay = document.createElement("div");
  overlay.className = "overlay";
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeModal(); });
  const modal = document.createElement("div");
  modal.className = "modal";

  const head = document.createElement("div"); head.className = "modal-head";
  const ht = document.createElement("div");
  const mt = document.createElement("div"); mt.className = "m-title"; mt.textContent = "Settings";
  const ms = document.createElement("div"); ms.className = "m-sub"; ms.textContent = "Saved to config.ini — applies live";
  ht.appendChild(mt); ht.appendChild(ms);
  const close = iconBtn("✕", "Close", "modal-close", closeModal); close.classList.add("modal-close");
  head.appendChild(ht); head.appendChild(close);

  const bodyEl = document.createElement("div"); bodyEl.className = "modal-body";
  const grid = document.createElement("div"); grid.className = "settings-grid";
  const controls = {};
  SETTINGS_FIELDS.forEach(f => {
    const lab = document.createElement("label"); lab.textContent = f.label; grid.appendChild(lab);
    const wrap = document.createElement("div"); wrap.className = "ctl";
    let ctl;
    if (f.type === "select") {
      ctl = document.createElement("select");
      f.opts.forEach(([val, txt]) => { const o = document.createElement("option"); o.value = val; o.textContent = txt; ctl.appendChild(o); });
      ctl.value = cfg[f.k] != null ? String(cfg[f.k]) : "";
    } else if (f.type === "bool") {
      ctl = document.createElement("input"); ctl.type = "checkbox"; ctl.className = "switch"; ctl.checked = isTrue(cfg[f.k]);
    } else if (f.type === "multi") {
      ctl = document.createElement("div"); ctl.className = "set-multi"; ctl._boxes = [];
      const cur = String(cfg[f.k] || "").split(",").map(x => x.trim());
      f.opts.forEach(opt => {
        const l = document.createElement("label");
        const cb = document.createElement("input"); cb.type = "checkbox"; cb.value = opt; cb.checked = cur.includes(opt);
        const MULTI_LABELS = { waiting: "need you", claude: "Claude Code", codex: "Codex" };
        l.appendChild(cb); l.appendChild(document.createTextNode(MULTI_LABELS[opt] || opt));
        ctl.appendChild(l); ctl._boxes.push(cb);
      });
    } else if (f.type === "number") {
      ctl = document.createElement("input"); ctl.type = "number"; ctl.value = cfg[f.k] != null ? cfg[f.k] : "";
    } else {
      ctl = document.createElement("input"); ctl.type = "text"; ctl.value = cfg[f.k] != null ? cfg[f.k] : "";
    }
    controls[f.k] = ctl; wrap.appendChild(ctl); grid.appendChild(wrap);
  });
  bodyEl.appendChild(grid);
  const note = document.createElement("div"); note.className = "set-note";
  note.textContent = "Port and host aren't editable here — change them in config.ini and restart the server.";
  bodyEl.appendChild(note);

  const foot = document.createElement("div"); foot.className = "modal-foot";
  const hint = document.createElement("div"); hint.className = "hint"; hint.textContent = "Changes save to config.ini";
  const save = document.createElement("button"); save.className = "send-btn"; save.textContent = "Save";
  foot.appendChild(hint); foot.appendChild(save);

  save.addEventListener("click", () => {
    const updates = {};
    SETTINGS_FIELDS.forEach(f => {
      const c = controls[f.k];
      if (f.type === "bool") updates[f.k] = c.checked ? "true" : "false";
      else if (f.type === "multi") updates[f.k] = c._boxes.filter(b => b.checked).map(b => b.value).join(",");
      else updates[f.k] = String(c.value).trim();
    });
    save.disabled = true; save.textContent = "Saving…";
    fetch("/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ updates }) })
      .then(r => r.json()).then(res => {
        if (res.ok) { hint.textContent = "Saved — reloading…"; setTimeout(() => { modalOpen = false; location.reload(); }, 400); }
        else { save.disabled = false; save.textContent = "Save"; hint.textContent = "Save failed."; }
      }).catch(() => { save.disabled = false; save.textContent = "Save"; hint.textContent = "Network error."; });
  });

  modal.appendChild(head); modal.appendChild(bodyEl); modal.appendChild(foot);
  overlay.appendChild(modal);
  document.getElementById("modal-root").appendChild(overlay);
}
document.getElementById("gear-btn").addEventListener("click", openSettings);

function setFilter(value) {
  statusFilter = (statusFilter === value) ? "" : value;   // click active chip → clear
  const p = new URLSearchParams(location.search);
  if (statusFilter) p.set("filter", statusFilter); else p.delete("filter");
  history.replaceState(null, "", location.pathname + (p.toString() ? "?" + p : ""));
  refresh();
}

function buildFilters(sessions) {
  const counts = { working: 0, waiting: 0, finished: 0 };
  sessions.forEach(s => {
    if (archived.has(s.session_id)) return;
    if (counts[s.status] !== undefined) counts[s.status]++;
  });
  const el = document.getElementById("filters");
  el.innerHTML = "";

  const mk = (value, word, count) => {
    const chip = document.createElement("button");
    chip.className = "filter-chip" + (statusFilter === value ? " active" : "");
    if (value) {
      const dot = document.createElement("span");
      dot.className = "s-dot " + value;
      chip.appendChild(dot);
    }
    const b = document.createElement("b");
    b.textContent = count;
    chip.appendChild(b);
    chip.appendChild(document.createTextNode(" " + word));
    chip.addEventListener("click", () => setFilter(value));
    return chip;
  };

  const total = sessions.filter(s => !archived.has(s.session_id)).length;
  el.appendChild(mk("", "all", total));
  el.appendChild(mk("working",  "working",  counts.working));
  el.appendChild(mk("waiting",  "need you", counts.waiting));
  el.appendChild(mk("finished", "finished", counts.finished));

  // Count only archived sessions actually present, so the chip never claims
  // more than the archive view can show (the old bug: count stuck, view empty).
  const archivedCount = sessions.filter(s => archived.has(s.session_id)).length;
  if (archivedCount) {
    const chip = document.createElement("button");
    chip.className = "filter-chip" + (showArchived ? " active" : "");
    const b = document.createElement("b"); b.textContent = archivedCount;
    chip.appendChild(b);
    chip.appendChild(document.createTextNode(" archived"));
    chip.addEventListener("click", () => { showArchived = !showArchived; lastSig = ""; refresh(); });
    el.appendChild(chip);
  }
}

function buildSelect(repos, active) {
  const sel = document.getElementById("repo-select");
  if (sel.dataset.sig === JSON.stringify([repos, active])) return; // avoid rebuild flicker
  sel.dataset.sig = JSON.stringify([repos, active]);
  sel.innerHTML = "";
  const all = document.createElement("option");
  all.value = ""; all.textContent = "All repositories";
  sel.appendChild(all);
  repos.forEach(r => {
    const o = document.createElement("option");
    o.value = r; o.textContent = r;
    sel.appendChild(o);
  });
  sel.value = active || "";
}

document.getElementById("repo-select").addEventListener("change", (e) => {
  repoOverride = e.target.value;
  const p = new URLSearchParams(location.search);
  if (repoOverride) p.set("repo", repoOverride); else p.delete("repo");
  history.replaceState(null, "", location.pathname + (p.toString() ? "?" + p : ""));
  refresh();
});

function apiUrl() {
  const p = new URLSearchParams();
  const root = rootParam();
  if (repoOverride) p.set("repo", repoOverride);
  else if (root) p.set("root", root);
  return "/api/sessions" + (p.toString() ? "?" + p : "");
}

function render(data) {
  if (modalOpen) return;                       // don't disturb the open answer modal
  buildSelect(data.repos, data.active);
  buildFilters(data.sessions);

  let shown = data.sessions.filter(s =>
    showArchived ? archived.has(s.session_id) : !archived.has(s.session_id));
  if (statusFilter) shown = shown.filter(s => s.status === statusFilter);
  shown = [...shown].sort((a, b) =>      // pinned float to the very top (stable)
    (pinned.has(b.session_id) ? 1 : 0) - (pinned.has(a.session_id) ? 1 : 0));

  const sig = JSON.stringify([
    statusFilter, showArchived, repoOverride, [...pinned], [...archived],
    shown.map(s => [s.session_id, s.status, Math.round(s.mtime), s.msg_count]),
  ]);
  if (sig === lastSig) return;                 // nothing changed → no DOM work (light on CPU/RAM)
  lastSig = sig;

  const list = document.getElementById("list");
  list.innerHTML = "";

  if (!shown.length) {
    const li = document.createElement("li");
    li.className = "empty";
    const big = document.createElement("span");
    big.className = "big";
    if (showArchived) {
      big.textContent = "No archived sessions";
      li.appendChild(big);
    } else if (statusFilter) {
      big.textContent = "Nothing " + (statusFilter === "waiting" ? "needs you" : statusFilter);
      li.appendChild(big);
      li.appendChild(document.createTextNode("No sessions match this filter right now."));
    } else if (data.active) {
      big.textContent = "No active sessions in " + data.active;
      li.appendChild(big);
      li.appendChild(document.createTextNode("Nothing from the last 24h in this repository."));
    } else {
      big.textContent = "No active sessions";
      li.appendChild(big);
      li.appendChild(document.createTextNode("Start Claude Code in a project and it will show up here."));
    }
    list.appendChild(li);
    return;
  }
  shown.forEach(s => list.appendChild(buildCard(s, data.now)));
}

function refresh() {
  fetch(apiUrl())
    .then(r => r.json())
    .then(data => {
      if (data.version && PAGE_VERSION !== "__VERSION__" && data.version !== PAGE_VERSION) {
        location.reload();          // server was updated — pull the new UI
        return;
      }
      render(data);
    })
    .catch(() => {});
}

// Polling pauses when the tab is hidden — zero CPU/network while you're away.
let _pollTimer = null;
function startPolling() {
  if (_pollTimer) return;
  refresh();
  _pollTimer = setInterval(refresh, UI.pollMs || 2000);
}
function stopPolling() {
  if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null; }
}
document.addEventListener("visibilitychange", () => {
  document.hidden ? stopPolling() : startPolling();
});
loadState().then(startPolling);                  // load pins/archives before first render
</script>
</body>
</html>"""


# ── entrypoint ────────────────────────────────────────────────────────────────

def main() -> int:
    if not PROJECTS_DIR.exists():
        print(f"warning: {PROJECTS_DIR} not found — is Claude Code installed?",
              file=sys.stderr)
    httpd = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    # Always run the watcher; it checks NOTIFY_ENABLED each loop so the toggle is live.
    threading.Thread(target=notification_watcher, daemon=True).start()
    print(f"Simple Agent Session Manager  ->  http://{HOST}:{PORT}")
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
