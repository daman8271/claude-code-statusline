# claude-code-statusline

Drop-in status lines for [Claude Code](https://claude.com/claude-code). Pick a variant, copy one file, point your settings at it — done. Pure Python 3 stdlib, no dependencies, nothing personal hardcoded.

## The variants

### `variants/minimal.py` — one quiet line

No bars, no colors except a subtle terminal dim. Model name at normal intensity, everything after it dimmed:

```
Opus 4.8 · 221k/1000k (22%) · 5h 34%
```

With an optional motto configured, it's right-aligned to the terminal edge:

```
Opus 4.8 · 221k/1000k (22%) · 5h 34%                              "ship it"
```

### `variants/classic.py` — informative multi-segment line

The everything-at-a-glance variant: model, per-cell colored context health bar, session cost, duration, and rate-limit usage.

```
Opus 4.8 ▕██████▌░░░░░░░░▏ 22% · $1.43 · 1h30m · 5h 34%
```

### `variants/gamified.py` — your session as an RPG

Persistent XP, levels, and streaks that survive across sessions (state lives in `~/.claude/`). Context window rendered as a health bar that ramps green → yellow → red as you burn tokens.

```
⚔ Lv12 ▸ Opus 4.8 ▕██████████▌░░░░░░░░░▏ HP 78% · 221k/1000k ✦ 1,240 XP · 🔥 6 day streak
```

> Exact renders may differ slightly by variant version — pipe `tests/payload-full.json` through any variant to see yours.

## Install

1. Copy a variant anywhere, e.g.:

   ```sh
   cp variants/minimal.py ~/.claude/statusline.py
   ```

2. Wire it up in `~/.claude/settings.json`:

   ```json
   {
     "statusLine": {
       "type": "command",
       "command": "python3 /path/to/statusline.py",
       "refreshInterval": 2
     }
   }
   ```

That's it. Claude Code pipes a JSON payload to the command on every refresh; the script prints the status line to stdout.

## Configuration

Nothing personal is hardcoded in any variant. All personalization lives in an optional `~/.claude/statusline-config.json`:

```json
{
  "motto": "ship it",
  "motto_color": "#BF00FF",
  "motto_margin": 4,
  "pins": ["~/notes/todo.md"],
  "bar_labels": true,
  "danger_threshold": 80
}
```

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `motto` | string | `""` (hidden) | Short text right-aligned at the terminal's right edge |
| `motto_color` | string | `"#BF00FF"` | `#RRGGBB` truecolor for the motto |
| `motto_margin` | int | `4` | Columns between the motto and the right edge |
| `pins` | list | `[]` | Extra files/notes surfaced in the status line (variant-dependent) |
| `bar_labels` | bool | `true` | Show text labels next to bars (variant-dependent) |
| `danger_threshold` | int | `80` | Context-usage % at which the bar goes red |

Missing file, missing keys, or invalid JSON all degrade gracefully — every variant renders something sensible with zero config.

## How it works

**Width detection via `/proc`.** Claude Code spawns the status-line command fully detached from the terminal: piped stdio, no `/dev/tty`, no `COLUMNS`. To right-align text and size bars correctly, the variants walk up `/proc/<pid>/stat` from their parent until they find the `claude` process, decode its controlling tty number into `/dev/pts/N`, and read the real terminal width from that — re-probed on every refresh, so it tracks window resizes (tmux pane width is also handled).

**Truecolor health-bar ramp.** Bar variants color each cell individually along a green → yellow → red 24-bit gradient as context usage climbs, instead of switching the whole bar at fixed thresholds — so the bar itself shows *how close* you are, not just which bucket you're in.

**Persistent game state.** The gamified variant keeps XP, level, and streak data in a small JSON state file under `~/.claude/`, updated on each refresh — sessions end, the character sheet doesn't. Rate-limit readings are also cached cross-session so the `5h` percentage shows from the very first refresh, before the API has reported it.

**Graceful degradation.** `echo '{}' | python3 variant.py` exits 0 and prints something usable. Missing payload fields fall back: context usage can be recovered from the session transcript, the window size inferred from the model id.

### Requirements

- Linux (the width trick reads `/proc`)
- Python 3 — stdlib only, no pip installs
- A terminal with truecolor support for the colored variants (virtually all modern terminals)

## Testing

```sh
bash test.sh
```

For every `variants/*.py` this byte-compiles the script, then pipes both a realistic full payload ([`tests/payload-full.json`](tests/payload-full.json)) and an empty `{}` payload ([`tests/payload-empty.json`](tests/payload-empty.json)) through it with an isolated `$HOME`, asserting exit 0 and non-empty output. A PASS/FAIL table is printed per variant.

## License

[MIT](LICENSE) © 2026 daman8271
