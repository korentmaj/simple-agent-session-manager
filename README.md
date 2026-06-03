<p align="center">
  <img src="assets/banner.gif" alt="Simple Agent Session Manager" width="720">
</p>

# Simple Agent Session Manager

A small local dashboard (and a TUI) for keeping track of your
[Claude Code](https://claude.com/claude-code) and
[Codex](https://developers.openai.com/codex) sessions. When you've got a few
running across different projects, it shows you which ones are working, which
finished, and which are sitting there waiting for an answer - scoped to whatever
repo you're in.

<p align="center">
  <img src="assets/screenshot.png" alt="Screenshot of the dashboard" width="760">
</p>

## Why this exists

I built this for myself. I used to use the GitHub Copilot Chat extension in VS
Code and genuinely liked it - then they completely fucked it up. The thing I
missed most was just seeing the state of each session and being able to answer
it without digging through a pile of terminals.

So this is that, kept simple. Claude Code already writes everything to local
transcripts; this just reads them and puts a small view on top. Other people
have probably built something like it - I figured, shit, why not share mine.

It started Claude-only and that's still the core (it works with the `claude`
CLI and the VS Code extension). [Codex](https://developers.openai.com/codex)
sessions are supported too, read-only: Codex writes its own transcripts to
`~/.codex/sessions`, so the same view reads them and shows live status and
stats - it just doesn't resume or answer them (Claude does both). You pick which
sources to show when you install, or later in the settings panel. If you want to
turn it into a real VS Code extension, go for it - PRs welcome, and per the GPL
anything you ship has to stay open.

## What it does

- Lists every active session, sorted with the ones that need you up top.
- Answer a session's question straight from the browser. Your reply goes in via
  `claude --resume`, in the same conversation. Multi-step questions work too.
- Fires a desktop notification the moment a session needs you.
- Resume any session in a fresh terminal with one click.
- Pin the ones you care about, archive the rest.
- Shows per-session stats: context size, tokens used, runtime, message count.
- Has a keyboard-driven TUI if you'd rather stay in the terminal.
- Shows Claude Code and/or Codex sessions in one list, each tagged by source
  (Codex is read-only — status and stats, no resume/answer).
- Works over VS Code Remote-SSH too — run it on the remote box (see [REMOTE.md](REMOTE.md)).
- Reads your transcripts read-only. No network, no telemetry, no dependencies.

## Requirements

Python 3.8+ and [Claude Code](https://claude.com/claude-code) with the `claude`
CLI on your `PATH`. That's it - the server is pure standard library.

For Codex sessions, nothing extra is required: if you use Codex (the `codex` CLI
or the VS Code extension) it already writes transcripts to `~/.codex/sessions`,
and the dashboard just reads them. Enable it at install time or in settings.

## Quick start

```bash
python server.py
```

Open <http://localhost:3456>. Pick a repo from the dropdown, or pass one in the
URL: `http://localhost:3456/?root=/path/to/your/repo`.

### Open it from VS Code

Add this to your `keybindings.json` and `Ctrl+Alt+D` opens the dashboard scoped
to the current window's repo (in VS Code's built-in Simple Browser):

```jsonc
{
  "key": "ctrl+alt+d",
  "command": "simpleBrowser.show",
  "args": "http://localhost:3456/?root=${workspaceFolder}"
}
```

### Run it on startup

One instance serves every window, so you only need it running once. Both
installers open with a small checkbox picker (arrow keys + space) so you choose
which sources to track — Claude Code, Codex, or both — and write that to
`config.ini`. Skip it with `-Sources claude,codex` (PowerShell) or
`--sources claude,codex` (shell).

- **Windows:** `./install.ps1` registers a hidden Task Scheduler job that starts
  the server at login and restarts it if it dies. Remove it with
  `schtasks /delete /tn SimpleAgentSessionManager /f`.
- **macOS / Linux:** `./install.sh` starts it and prints a ready-made `launchd`
  or `systemd --user` snippet.

### Remote / SSH workspaces

Working over VS Code Remote-SSH? It works there too — run the server on the
remote machine (that's where Claude Code writes its transcripts) and let VS Code
forward port 3456. `Ctrl+Alt+D` in the remote window then shows the remote
sessions. Full guide: **[REMOTE.md](REMOTE.md)**.

## Terminal UI

```bash
python tui.py                       # live view
python tui.py --repo myproject      # scope to one repo
python tui.py --once                # one frame, then exit
```

Arrows move, `Enter` resumes, `1`–`9` quick-resume, `w`/`a`/`f` filter by
working / needs-you / finished, `r` refreshes, `q` quits. Needs a real terminal;
`--once` is the safe mode for pipes.

## Configuration

Optional. The defaults are fine. To change anything, edit `config.ini`
(next to `server.py`) - it's fully commented. Twenty-ish knobs: port, theme,
which sources to show (Claude / Codex), which transitions notify you, what the
Resume button does, the answer permission mode, and so on. The source toggles
are also in the in-app settings panel (the gear icon).

Any key can also be set with an environment variable, which wins over the file:

```bash
SASM_PORT=8080 SASM_THEME=dark python server.py
```

## Security

It's a local tool and meant to be safe to leave running:

- Binds to `127.0.0.1` only, and rejects requests whose `Host` header isn't
  loopback (so a random web page can't poke it through your browser).
- Resume/answer only accept a session ID that's already in the list, validated
  against a strict pattern. Nothing untrusted reaches a shell.
- Session text is rendered as text, never as HTML.

Keep it on `localhost`. Don't put it behind a proxy or expose the port.

One caveat on answering: Claude Code keeps one transcript per session, so if a
session is still open in a terminal and you also answer it here, the two can
interleave. Answer from one place at a time (or use `--fork-session`).

## License

[GNU GPL-3.0-or-later](LICENSE) © 2026 Maj Korent.

Copyleft: use it, run it, share it freely, but if you distribute a modified
version it has to stay open source too.
