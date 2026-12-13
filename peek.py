#!/usr/bin/env python3
"""Look at what the other Claude Code sessions are doing.

    python peek.py                  # every live session, newest first
    python peek.py 685b909b         # the last messages of that session
    python peek.py 685b909b -n 40   # ...more of them
    python peek.py --repo SayWhat   # only sessions in matching repos
    python peek.py --hours 6        # list window (default 48 h)

Every agent on this machine writes its transcript under ~/.claude/projects,
whichever shell or tool started it, so this reads the pool they already share
rather than adding a channel between them.  Read-only by design: answering
another session is what the dashboard's Answer button is for.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Standalone on purpose: the viewer server (:3456) is retired and its gather parsed
# every transcript of the last hours_back fully (1 min 45 s at 720 h). Copied from
# server.py: the Claude homes, text extraction and status rules. Only file tails are read.
PROJECTS_DIR = Path.home() / ".claude" / "projects"
CSWAP_SESSIONS_DIR = Path.home() / ".claude-swap-backup" / "sessions"
QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}
STALE_WORKING_SECS = 900          # mid-tool longer than this without a write = settled
MAX_PER_DIR = 40                  # = max_sessions_per_repo in config.ini
LIST_TAIL = 256 * 1024            # bytes read per transcript for the list
SHOW_TAIL = 4 * 1024 * 1024       # bytes read for show_session (plenty for -n 40)
_WORKTREE_MARKER = "/.claude/worktrees/"

MAX_LINE = 500
VAULT_PROJECTS = Path.home() / "Documents" / "MajVault" / "01_Projects"
ALIASES = {"Monitoor": ["monitooor"], "Oskrba-za-starejse": ["pomocnik", "pomočnik"]}
NOT_A_TOPIC = {"Maj"}                                # Maj's own name is in every transcript
GENERIC_CWDS = {"wminus2026", "c:", "looka", "desktop", "documents", "projects"}


def _iter_project_dirs():
    """Every project dir across ~/.claude and the claude-swap homes."""
    homes = [PROJECTS_DIR]
    try:
        homes += [p / "projects" for p in sorted(CSWAP_SESSIONS_DIR.iterdir())
                  if (p / "projects").is_dir()]
    except OSError:
        pass
    seen = set()
    for root in homes:
        real = os.path.normcase(os.path.realpath(root))   # swap homes are junctions to ~/.claude/projects
        if real in seen:
            continue
        seen.add(real)
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir():
                    yield e.path
            except OSError:
                continue


def _extract_text(content) -> str:
    """Concatenate the text blocks of a message (full, untruncated)."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text").strip()
    return ""


def _repo_name_of(cwd: str) -> str:
    """Repo folder name; a git-worktree path folds back into its parent repo."""
    norm = (cwd or "").replace("\\", "/").rstrip("/")
    idx = norm.lower().find(_WORKTREE_MARKER)
    root = norm[:idx] if idx != -1 else norm
    return root.split("/")[-1] or "?"


def _tail_lines(path: str, nbytes: int) -> list[bytes]:
    """Non-empty lines in the last *nbytes* of a file; the cut-off first line is dropped."""
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        start = max(0, size - nbytes)
        fh.seek(start)
        data = fh.read()
    lines = data.split(b"\n")
    if start:
        lines = lines[1:]
    return [ln for ln in lines if ln.strip()]


def _summarize_tail(path: str, nbytes: int = LIST_TAIL) -> dict:
    """Fold the tail of a transcript with server._feed's rules (no token stats).
    cwd / sessionId: first seen, like the server; the first 64 KB give the launch cwd
    (later records carry the shell's cwd after a `cd`, which made the repo column flap)."""
    st = {"cwd": None, "session_id": None, "last_ts": None, "last_role": None,
          "preview": "", "is_question": False, "pending_tool": False, "pending_question": False}
    with open(path, "rb") as fh:
        head = fh.read(64 * 1024).split(b"\n")[:-1]     # last piece may be cut off
    for raw in head + _tail_lines(path, nbytes):
        try:
            obj = json.loads(raw.decode("utf-8", errors="ignore"))
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if st["cwd"] is None and obj.get("cwd"):
            st["cwd"] = obj["cwd"]
        if st["session_id"] is None and obj.get("sessionId"):
            st["session_id"] = obj["sessionId"]
        message = obj.get("message")
        if not isinstance(message, dict) or message.get("role") not in ("assistant", "user"):
            continue
        role = message["role"]
        stamp = obj.get("timestamp", "")
        if stamp:
            try:
                st["last_ts"] = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                pass
        st["last_role"] = role
        if role == "assistant":
            content = message.get("content", "")
            text = _extract_text(content)
            if text:
                st["preview"] = text
            tools = ([b.get("name") for b in content
                      if isinstance(b, dict) and b.get("type") == "tool_use"]
                     if isinstance(content, list) else [])
            st["pending_question"] = any(t in QUESTION_TOOLS for t in tools)
            # stop_reason "tool_use" = the turn continues with a tool → still working
            st["pending_tool"] = (not st["pending_question"]) and (
                message.get("stop_reason") == "tool_use" or any(t not in QUESTION_TOOLS for t in tools))
            st["is_question"] = st["pending_question"] or text.rstrip().endswith("?")
        else:                 # a user prompt or a tool_result supersedes the above
            st["is_question"] = st["pending_question"] = st["pending_tool"] = False
    return st


def _status(info: dict, age: float) -> str:
    """server._build_session's rules; *age* = seconds since the file was last written."""
    if info["pending_question"]:
        return "waiting"
    if info["pending_tool"] and age < STALE_WORKING_SECS:
        return "working"
    if info["last_role"] == "assistant":
        return "waiting" if info["is_question"] else "finished"
    if info["last_role"] == "user":
        return "working" if age < STALE_WORKING_SECS else "finished"
    return "idle"


def gather_sessions(hours: float) -> list[dict]:
    """Transcripts written in the last *hours*, filtered by mtime before any is opened."""
    now = datetime.now(timezone.utc).timestamp()
    cutoff = now - hours * 3600
    sessions = []
    for d in _iter_project_dirs():
        try:
            with os.scandir(d) as it:   # DirEntry.stat() comes with the listing on Windows
                found = [(e.stat().st_mtime, e.path, e.name[:-6]) for e in it
                         if e.name.lower().endswith(".jsonl")]
        except OSError:
            continue
        fresh = sorted((f for f in found if f[0] >= cutoff), reverse=True)[:MAX_PER_DIR]
        for mtime, path, stem in fresh:
            try:
                info = _summarize_tail(path)
            except OSError:
                continue
            if not info["cwd"] or info["last_role"] is None:
                continue
            last = info["last_ts"].timestamp() if info["last_ts"] else mtime
            sessions.append({"session_id": info["session_id"] or stem, "path": path,
                             "repo": _repo_name_of(info["cwd"]), "preview": info["preview"],
                             "status": _status(info, now - mtime), "mtime": last})
    priority = {"working": 0, "waiting": 1, "finished": 2, "idle": 3}
    sessions.sort(key=lambda s: (priority.get(s["status"], 9), -s["mtime"]))
    return sessions


def _project_names() -> dict[str, list[str]]:
    if not VAULT_PROJECTS.is_dir():
        return {}
    return {p.name: [p.name.lower(), p.name.lower().replace("-", " ")] + ALIASES.get(p.name, [])
            for p in VAULT_PROJECTS.iterdir() if p.is_dir() and p.name not in NOT_A_TOPIC}


def guess_project(text: str, names: dict[str, list[str]]) -> str:
    """Project named most often in a transcript; '?' unless it clearly wins.
    ponytail: word count over the transcript tail, swap for a stored project tag if it misfires."""
    text = text.lower()
    hits = sorted(((sum(text.count(k) for k in set(keys)), n) for n, keys in names.items()), reverse=True)
    if not hits or hits[0][0] < 20:
        return "?"
    if len(hits) > 1 and hits[0][0] < 2 * hits[1][0]:
        return "?"
    return hits[0][1]


def _project_of(s: dict, names: dict[str, list[str]]) -> str:
    """Repo name when the cwd is a real repo, else '~<guess>' read from the transcript."""
    repo = s["repo"].lower()
    if repo not in GENERIC_CWDS and not repo.startswith("scratch"):
        return s["repo"]
    path = Path(s["path"]) if s.get("path") else _find_transcript(s["session_id"][:8])
    if not path:
        return "?"
    with path.open("rb") as fh:                      # last 2 MB is enough and stays fast
        fh.seek(max(0, path.stat().st_size - 2_000_000))
        tail = fh.read().decode("utf-8", errors="replace")
    return "~" + guess_project(tail, names)


def _fmt_age(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.0f}m"
    return f"{seconds / 3600:.1f}h"


def list_sessions(repo_filter: str, hours: float = 48) -> int:
    sessions = gather_sessions(hours)
    if repo_filter:
        needle = repo_filter.lower()
        sessions = [s for s in sessions if needle in s["repo"].lower()]
    if not sessions:
        print("no sessions found", file=sys.stderr)
        return 1

    now = datetime.now(timezone.utc).timestamp()
    names = _project_names()
    print(f"{len(sessions)} sessions\n")
    for s in sessions:
        age = _fmt_age(max(0.0, now - s.get("mtime", now)))
        preview = " ".join((s.get("preview") or "").split())[:90]
        live = s.get("status") in ("working", "waiting")   # only scan transcripts that matter
        proj = _project_of(s, names) if live else ""
        print(f"  {s['session_id'][:8]}  {s.get('status',''):<9} {s['repo'][:24]:<24} "
              f"{proj[:20]:<20} {age:>6}  {preview}")
    print("\nproject: repo name, or ~guess from the transcript, ~? = unclear: check before naming it")
    print("look inside one with:  python peek.py <first 8 chars>")
    return 0


def _find_transcript(prefix: str) -> Path | None:
    matches = [Path(f) for d in _iter_project_dirs()
               for f in Path(d).glob(f"{prefix}*.jsonl")]
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def show_session(prefix: str, count: int) -> int:
    path = _find_transcript(prefix)
    if not path:
        print(f"no transcript matching {prefix!r}", file=sys.stderr)
        return 1

    turns = []
    for line in _tail_lines(str(path), SHOW_TAIL):   # ponytail: "N turns" counts the last 4 MB only
        try:
            rec = json.loads(line.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        role = rec.get("type")
        if role not in ("user", "assistant"):
            continue
        text = _extract_text((rec.get("message") or {}).get("content"))
        text = " ".join((text or "").split())
        if text:
            turns.append((role, rec.get("timestamp", ""), text))

    print(f"{path.parent.name}  ·  {path.stem[:8]}  ·  {len(turns)} turns\n")
    for role, ts, text in turns[-count:]:
        stamp = ts[11:19] if len(ts) >= 19 else ""
        tag = "user " if role == "user" else "agent"
        print(f"[{stamp}] {tag}  {text[:MAX_LINE]}")
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # cp1252 console crashes on č/š/ž in previews
    ap = argparse.ArgumentParser(description="Read what other Claude sessions are doing.")
    ap.add_argument("session", nargs="?", help="session id (first 8 chars is enough)")
    ap.add_argument("-n", "--count", type=int, default=15, help="messages to show (default 15)")
    ap.add_argument("--repo", default="", help="filter the list by repo name")
    ap.add_argument("--hours", type=float, default=48, help="list window in hours (default 48)")
    args = ap.parse_args()

    if args.session:
        return show_session(args.session, args.count)
    return list_sessions(args.repo, args.hours)


def _selftest() -> None:
    names = {"SayWhat": ["saywhat"], "Monitoor": ["monitoor", "monitooor"]}
    assert guess_project("saywhat " * 50 + "monitooor " * 5, names) == "SayWhat"
    assert guess_project("saywhat " * 30 + "monitooor " * 20, names) == "?"   # no clear winner
    assert guess_project("saywhat " * 5, names) == "?"                        # too little evidence

    def rec(role, content, stop=None):
        msg = {"role": role, "content": content}
        if stop:
            msg["stop_reason"] = stop
        return json.dumps({"type": role, "cwd": "C:/x/SayWhat", "sessionId": "abc",
                           "timestamp": "2026-12-13T10:00:00Z", "message": msg})
    tool = [{"type": "tool_use", "name": "Bash", "input": {}}]
    ask = [{"type": "tool_use", "name": "AskUserQuestion", "input": {}}]
    cases = [  # (lines, seconds since last write, expected status)
        ([rec("user", "go"), rec("assistant", tool, "tool_use")], 60, "working"),
        ([rec("user", "go"), rec("assistant", tool, "tool_use")], 2000, "finished"),
        ([rec("user", "go"), rec("assistant", ask, "tool_use")], 2000, "waiting"),
        ([rec("user", "go"), rec("assistant", "done.", "end_turn")], 60, "finished"),
        ([rec("user", "go"), rec("assistant", "ship it?", "end_turn")], 60, "waiting"),
        ([rec("assistant", "hi?"), rec("user", "go")], 60, "working"),
        ([json.dumps({"type": "summary"})], 60, "idle"),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "t.jsonl")
        for lines, age, want in cases:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            got = _status(_summarize_tail(p), age)
            assert got == want, (want, got, lines[-1][:80])
        # tail read drops the cut-off first line: a '?' turn half in the window must not count
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(rec("assistant", "x" * 400 + " really?") + "\n" + rec("user", "go") + "\n")
        lines = _tail_lines(p, len(rec("user", "go")) + 50)
        assert len(lines) == 1 and json.loads(lines[0])["type"] == "user", lines
        assert _status(_summarize_tail(p, 300), 2000) == "finished"
        assert _summarize_tail(p, 300)["session_id"] == "abc"
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        raise SystemExit(_selftest())
    raise SystemExit(main())
