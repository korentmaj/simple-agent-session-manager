# Cell colors — design

## Goal

Let the user tag any session card with one of 8 curated colors, so cards can be
grouped/recognised at a glance (by project, priority, whatever the user wants).
The color is chosen from a **paintbrush button** in each card's action row and
persists across restarts.

## Why a button, not right-click

The dashboard is mostly used inside VS Code's embedded Simple Browser, which
intercepts right-click at the host level (the page can't reliably
`preventDefault()` the `contextmenu` event there). So the trigger is a normal
button, which works identically everywhere. No right-click handling is added.

## Scope

In scope:
- A paintbrush icon button in `.actions`, next to Pin and Archive (always visible).
- Clicking it opens a small color popover anchored to the button: 8 preset
  swatches + a "clear" option.
- Picking a color tints the card; picking "clear" removes the tint.
- Color persists server-side in `dashboard_state.json` and survives restart.
- Works for both Claude and Codex cards.

Out of scope (explicitly dropped during brainstorming):
- Right-click / context menu.
- Copy-path / copy-session-id actions.
- Custom color picker (only the 8 presets).
- Filtering by color.

## Palette

8 base hues, stored **by name** (not hex) so the hex can be retuned later
without migrating saved state. Names: `coral, amber, green, teal, blue, violet,
pink, slate`.

Each card color is derived from one base hue via `color-mix`, so it adapts to
light/dark theme automatically:
- border  = `color-mix(in srgb, <hue> 60%, var(--border))`
- background = `color-mix(in srgb, <hue> 14%, var(--card-bg))`

(Exact percentages tuned during implementation against both themes.)

A single JS constant `CELL_COLORS` maps `name -> base hue` and is the one source
of truth for both the popover swatches and the applied card styles.

## Status still wins

Custom color must never bury an urgent session:
- The left status ring (waiting/working/finished) keeps its own color untouched.
- The `waiting` pulse border still overrides the custom border.
- Pinned border styling is unaffected (pin is orthogonal to color).

Applied as inline styles on the `li` in `buildCard`, set only when the session
has a stored color; cleared sessions get no inline override.

## Persistence (extends existing mechanism)

`dashboard_state.json` already stores `{pinned, archived}` server-side. Add a
third key:

```json
{ "pinned": [...], "archived": [...], "colors": { "<session_id>": "blue" } }
```

Server (`server.py`):
- `load_state` returns `colors` (dict of id -> name string; ignore non-string
  values, best-effort like the existing lists).
- `save_state` writes `colors`.
- `update_state` gains a third action `"color"`: sets
  `state["colors"][sid] = name`, or deletes the key when name is falsy/"clear".
  Validate `name` against the known palette names server-side; unknown -> treated
  as clear.

Client (JS in `server.py`):
- `loadState` reads `d.colors` into a `colors` map (plain object or Map).
- `setColor(id, name)` updates the local map, POSTs `{action:"color", id, name}`
  to `/api/state`, then re-renders (same pattern as `togglePin`/`toggleArchive`).
- `buildCard` reads `colors[s.session_id]` and applies the inline border/bg if set.

The `/api/state` POST handler must accept the new action and pass `name` through
to `update_state`.

## UI details

- Paintbrush button: reuse `iconBtn(svg, title, cls, onClick)`; add a
  `paintbrush` entry to `ICONS`. Title: "Color". Highlight (e.g. add a class)
  when the card currently has a color, mirroring how `.icon-btn.pinned` works.
- Popover: a small absolutely-positioned element appended to the card's actions
  (or body), showing a row/grid of 8 swatch dots + a "clear" dot (e.g. a circle
  with a slash). Each swatch shows its base hue.
- Open/close: clicking the paintbrush toggles it; it closes on outside-click,
  `Esc`, and on selection. Only one popover open at a time.
- `stopPropagation` on the button and popover clicks so they don't trigger the
  card's resume/answer click.

## Testing

This is a single-file server with embedded HTML/JS and no existing JS test
harness. Verify by:
- Python: unit-test `update_state` / `load_state` / `save_state` round-trips for
  the new `color` action (set, change, clear, unknown-name -> clear), including
  that the file on disk contains the `colors` key. Reuse a temp `SASM_CONFIG`.
- Manual: load the dashboard, click the paintbrush on a card, pick each color,
  confirm border+tint apply and persist across a server restart; confirm "clear"
  removes it; confirm status ring and waiting pulse still show; check both light
  and dark themes.
