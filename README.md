# Simple Agent Session Manager

A tiny, dependency-free dashboard + TUI that shows all of your active
[Claude Code](https://claude.com/claude-code) sessions at a glance — which ones
are **waiting for your input**, which are **still working**, and which are
**done** — automatically scoped to the repository you're working in.

If you run several Claude Code sessions across several projects at once, it's
easy to lose track of which one is blocked on you. This gives you one calm,
always-up-to-date view.

```
Claude Sessions                                            ● live

[ All repositories ▾ ]   17 all   ● 1 working   ● 4 need you   ● 12 finished

◔  Wire audio playback to recordings   claude/quiet-nights
   working…  ·  just now
   ███░░░░ 58k ctx · 142k tok · 12m · 37 msg

●  Add event labels + remove DevBar                        [ Resume ]
   needs your answer  ·  3m ago  ·  worktree
   ████░░░ 76k ctx · 230k tok · 1h 39m · 92 msg
```

## Why this exists

I built this for myself. I used to use the GitHub Copilot Chat extension in VS
Code and genuinely liked it — then they completely fucked it up. What I loved
was being able to *see* the state of each session at a glance and actually
respond to it through a dead-simple UI without hunting through terminals.

This is that, rebuilt simple: I can see which session is working, which one
needs me, and answer right there. Claude Code stores everything in local
transcripts anyway — this just reads them and puts a calm little view on top.

Other people have almost certainly built something like this already. I just
figured, shit, why not share mine. It's intentionally tiny: no dependencies,
no setup ceremony, no cloud anything. It's Claude-only — specifically Claude
Code (the `claude` CLI and the VS Code extension) — because that's what I use.

If you want to turn it into a proper VS Code extension, go for it. PRs are
welcome, and per the GPL, any improvements you distribute have to stay open.

- **Repo-scoped** — pass your editor's workspace folder and it shows only that
  repo's sessions. Git worktrees fold back into their parent repository.
- **Live** — polls every 2 seconds, no flicker, no manual refresh.
- **Status at a glance** — *working* / *needs your answer* / *finished*, plus the
  session's AI-generated title, git branch, and last message preview. Active
  sessions sort to the top.
- **Per-session stats** — context size, total tokens used, duration, and message
  count, read straight from the transcript's usage data.
- **Filter** — one-click chips to show only *working*, only *needs you*, or only
  *finished*.
- **Answer without leaving the dashboard** — for sessions that need you, the
  **Answer here** button opens a popup showing the agent's question and its
  suggested options; pick options and/or type a reply and it's sent straight
  into the session (`claude --resume <id> -p …`), continuing the same
  transcript. Multi-step questions are supported.
- **Desktop notifications** — a native toast fires the moment any session flips
  to *needs your answer*, even when the dashboard isn't focused.
- **Pin & archive** — pin important sessions to the top; archive the ones you're
  done with to hide them (both remembered locally in your browser).
- **One click to jump back** — for working/finished sessions the **Resume**
  button opens a new terminal that resumes that exact session via
  `claude --resume <id>`. Click it again and it re-focuses the window it already
  opened instead of launching a duplicate.
- **Terminal UI too** — prefer the keyboard? `python tui.py` gives the same view
  in your terminal (see [Terminal UI](#terminal-ui-tui)).
- **100% local & private** — reads Claude Code's transcripts read-only, binds to
  `localhost` only, has **zero third-party dependencies** (Python standard
  library only), and sends nothing anywhere.

## Requirements

- Python 3.8+
- [Claude Code](https://claude.com/claude-code) with the `claude` CLI on your
  `PATH` (the **Resume** button calls `claude --resume`).

## Quick start

```bash
python server.py
```

Then open <http://localhost:3456>.

To scope it to one repository, pass that repo's path as `root`:

```
http://localhost:3456/?root=/absolute/path/to/your/repo
```

…or just pick a repository from the dropdown.

## VS Code integration (recommended)

Bind a key that opens the dashboard, scoped to the current window's repo, in
VS Code's built-in Simple Browser. Add to your `keybindings.json`:

```jsonc
{
  "key": "ctrl+alt+d",
  "command": "simpleBrowser.show",
  "args": "http://localhost:3456/?root=${workspaceFolder}"
}
```

Now `Ctrl+Alt+D` in any window opens the dashboard filtered to that window's
repository. (`${workspaceFolder}` is substituted by VS Code; if your version
doesn't substitute it, the dropdown still works.)

### Keep it running

Run `python server.py` once and leave it; one instance serves every VS Code
window. To start it automatically at login:

- **Windows (easiest)** — run the installer once:
  ```powershell
  .\install.ps1
  ```
  It registers a hidden **Task Scheduler** job (`ClaudeSessionsDashboard`) that
  starts the server at every logon and auto-restarts it if it ever stops. Remove
  it with `schtasks /delete /tn ClaudeSessionsDashboard /f`.
- **macOS / Linux** — run `./install.sh`; it starts the server and prints a
  ready-to-use `launchd` plist (macOS) or `systemd --user` unit (Linux) for
  autostart.

## Terminal UI (TUI)

Prefer to stay in the terminal? `tui.py` is a keyboard-driven view of the same
data — no browser, same zero dependencies.

```bash
python tui.py                       # live view, all repos
python tui.py --repo sleepyfy       # scope to one repo
python tui.py --root /path/to/repo  # scope by workspace path
python tui.py --once                # print one frame and exit (scripts/pipes)
```

Key bindings:

| Key            | Action                                             |
| -------------- | -------------------------------------------------- |
| `↑` / `↓`      | Move the cursor                                    |
| `Enter`        | Resume the selected session in a new terminal      |
| `1`–`9`, `0`   | Quick-resume by number                             |
| `w` / `a` / `f`| Filter: working / needs-you / finished (toggle)    |
| `0` / `Esc`    | Clear the filter                                   |
| `r`            | Refresh now                                        |
| `q` / `Ctrl-C` | Quit (restores the terminal)                       |

Requires a real TTY for colors and key input; `--once` is the safe
non-interactive mode for pipes.

## Configuration

Configuration is optional — sensible defaults work out of the box.

To customise, create a `claude-dashboard.ini` file in the same directory as
`server.py`. A fully-annotated template is provided; every key is documented
with its allowed values and when you'd want to change it.

**Override precedence:** environment variable > `claude-dashboard.ini` > built-in default.

Any setting can be overridden at runtime via an environment variable named
`CLAUDE_DASHBOARD_<KEY>` (uppercase), e.g.:

```bash
CLAUDE_DASHBOARD_PORT=8080 python server.py
```

### Key settings

| Group | Key | Default | Notes |
| --- | --- | --- | --- |
| **Server** | `host` | `127.0.0.1` | Bind address. Keep loopback — local use only. |
| | `port` | `3456` | TCP port. |
| | `hours_back` | `24` | Hide sessions older than N hours. |
| | `poll_interval_secs` | `2` | Browser refresh interval (seconds). |
| **Appearance** | `theme` | `auto` | `auto` \| `light` \| `dark` |
| | `title` | `Claude Sessions` | Dashboard header text. |
| | `context_limit` | `200000` | Token scale for the context bar — set to your model's window. |
| | `default_filter` | *(blank)* | Initial filter: blank \| `working` \| `waiting` \| `finished` |
| **Sessions** | `show_finished` | `true` | Include finished sessions in the list. |
| | `max_sessions_per_repo` | `5` | Most-recent sessions read per project folder. |
| | `preview_chars` | `240` | Characters of last-message preview per card. |
| **Notifications** | `notify` | `true` | Desktop toast on status transitions. |
| | `notify_on` | `waiting` | Comma list of transitions: `waiting`, `finished`. |
| | `notify_sound` | `false` | Play a sound with the notification. |
| **Resume / Answer** | `editor` | `code` | CLI command for the window-focus action. |
| | `terminal` | `auto` | `auto` \| `powershell` \| `wt` |
| | `open_target` | `terminal` | Resume button target: `terminal` \| `window` |
| | `answer_permission` | `acceptEdits` | `default` \| `acceptEdits` \| `bypassPermissions` |
| | `answer_timeout_secs` | `240` | Seconds to wait for the agent after an answer. |

## How it works

Claude Code stores each session as a JSON-lines transcript under
`~/.claude/projects/<encoded-path>/<session-id>.jsonl`. The dashboard reads the
**start** of each recent transcript for its working directory, git branch, and
title, and the **end** for the latest message — which tells it whether Claude is
waiting on you (last message was Claude's) or working (last message was yours,
very recent). Files are read with a small head/tail window, never in full, so
it stays fast even with large transcripts.

## Security

This is a local developer tool, designed to be safe to leave running:

- **Loopback only** — binds to `127.0.0.1`; never exposed on the network.
- **DNS-rebinding guard** — rejects any request whose `Host` header isn't
  loopback, so a malicious web page can't reach it through your browser.
- **Resume is allow-listed** — the **Resume** endpoint only accepts a session ID
  that matches a currently-listed session; the ID is additionally validated
  against a strict character class, and the working directory comes from the
  trusted session list. No untrusted text is ever passed to a shell.
- **No injection surface** — all session text is rendered via DOM
  `textContent`, never interpolated into HTML.
- **No network, no telemetry, no dependencies.**

It is intended for `localhost` use by a single user. Don't put it behind a
reverse proxy or expose the port.

> **Note on resuming:** Claude Code writes one transcript per session. If you
> resume a session that is *still open* in another terminal and then type in
> both, the two transcripts interleave. Resume a session from one place at a
> time, or use `claude --resume <id> --fork-session` to branch a copy.

## License

[GNU GPL-3.0-or-later](LICENSE) © 2026 Maj Korent

This is **copyleft**: anyone may use, run, and share it freely, but any
distributed modified version must also be released as open source under the
GPL. Improvements stay open for everyone.
