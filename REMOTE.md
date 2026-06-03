# Remote workspaces (VS Code Remote-SSH)

Short answer: **yes, it works on a remote machine** — you just run the server on
the machine where Claude Code actually runs, not on your laptop.

## Why you can't just use your local instance

With Remote-SSH the VS Code window is local, but Claude Code runs on the
**remote** host. Its session transcripts are written to `~/.claude/projects` on
the **remote**, not on your laptop.

This tool reads transcripts from the machine it runs on. Your local instance
only sees local sessions, so it won't show anything happening on the remote.
The fix is simple: run a second instance on the remote.

## Setup (once, on the remote)

Over SSH (the integrated terminal in your Remote-SSH window is already on the
remote):

```bash
git clone https://github.com/korentmaj/simple-agent-session-manager ~/.sasm
python3 ~/.sasm/server.py
```

No dependencies, so this runs on a bare Linux box. Leave it running (see
"Keep it running" below).

## Viewing it

VS Code automatically forwards ports opened on the remote. Open the **PORTS**
tab; if `3456` isn't listed, click *Forward a Port* and add `3456`.

Then either:

- open <http://localhost:3456> in your local browser, or
- press `Ctrl+Alt+D` inside the Remote-SSH window — the Simple Browser hits the
  forwarded port, so the same keybinding shows the **remote** sessions.

The `Ctrl+Alt+D` keybinding from the main README works unchanged; in a remote
window `localhost:3456` resolves to the forwarded remote server.

### Without VS Code (plain SSH)

Forward the port yourself and open it locally:

```bash
ssh -L 3456:localhost:3456 you@remote
# then open http://localhost:3456 on your laptop
```

## Keep it running on the remote

`./install.sh` prints a ready-made `systemd --user` unit (Linux) so the server
starts on login and restarts on failure. Or just background it:

```bash
nohup python3 ~/.sasm/server.py >/tmp/sasm.log 2>&1 &
```

## Caveats

- **Notifications** need a desktop session. On a headless Linux remote there's
  nothing to pop a toast on — the watcher uses `notify-send` if it's installed,
  otherwise it stays quiet. Watch the dashboard view instead.
- **Resume / Open** acts on the **remote** side: it opens a terminal (or focuses
  an editor window) on the remote host, since that's where the session lives. In
  a Remote-SSH workflow that's usually exactly what you want. On a headless
  remote with no terminal emulator, Resume just no-ops.
- **Local and remote are separate.** Each server sees only its own machine. Run
  one instance per machine; pick which one to look at by which port you open.

## Multiple machines at once

Run an instance on each host. Forward a different local port per host
(`SASM_PORT` or `--port` equivalent via config), e.g. remote A on `3456` and
remote B on `3457`, and open whichever you want. A single dashboard that
aggregates several machines into one view isn't built in yet — open an issue if
you'd use it.
