# claude-code-statusline

Drop-in status lines for [Claude Code](https://claude.com/claude-code). Pick a variant, copy one file, point your settings at it — done. Pure Python 3 stdlib, no dependencies, nothing personal hardcoded.

## The variants

### `variants/minimal.py` — one quiet line

No bars, no game, no color beyond a subtle terminal dim. Model name at normal intensity, everything after the `·` dimmed:

```
Opus 4.8 · 221k/1000k (22%) · 5h 34%
```

With an optional motto configured, it's right-aligned to the terminal edge:

```
Opus 4.8 · 221k/1000k (22%) · 5h 34%                                "ship it"
```

### `variants/classic.py` — the informative one

Model, an orange context bar, a threshold-colored 5-hour rate-limit bar (green < 50%, yellow < 80%, red ≥ 80%), and the session cost right-aligned at the terminal edge — that cost readout is this variant's signature:

```
Opus 4.8 [███▒▒▒▒▒▒▒▒▒▒] 22%  221k/1000k tokens   5h [███▒▒▒▒▒▒▒] 34% · resets 2h05m            $1.43
```

An optional second line lists sub-agents still running, parsed from the session transcript:

```
⟳ 2 agents · Explore ×2, code-reviewer
```

### `variants/gamified.py` — an RPG HUD for your session

Two lines. Line 1: model, an **MP** context-window health bar and a **STA** 5-hour stamina bar — each cell tinted on a green → yellow → red truecolor ramp, so the tip of the bar reddens as it fills — plus a pulsing `💀 DANGER` boss-mode warning when either bar nears max. Line 2: your persistent character sheet — XP and level (quadratic RPG curve, 1 XP per 1k tokens of context high-water), daily streak 🔥, agent frag counter ⚔, achievement trophies 🏆, and live running sub-agents ⟳:

```
Opus 4.8 MP [██████▒▒▒▒▒▒▒] 47%  470k / 1000k tokens   STA [███▒▒▒▒▒▒▒] 31% · resets 2h04m      "your motto"
Lv.7 ▰▰▰▱▱ 42%   🔥5   ⚔ 12   🏆🦉💰   ✨ Night Owl unlocked!   ⟳ 2 agents · Explore, code-reviewer
```

Sessions end; the character sheet doesn't — XP, streaks, and achievements persist in `~/.claude/statusline-game.json`.

> Try them without installing: `python3 variants/gamified.py < tests/payload-full.json`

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

Nothing personal is hardcoded in any variant — mottos, pins, labels, and thresholds all live in an optional `~/.claude/statusline-config.json` (see [`statusline-config.example.json`](statusline-config.example.json)):

```json
{
  "motto": "ship it",
  "motto_color": "#BF00FF",
  "motto_margin": 4,
  "pins": ["Explore", "code-reviewer"],
  "bar_labels": {"context": "MP", "limit": "STA"},
  "danger_threshold": 0.9
}
```

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `motto` | str | `""` (hidden) | Short text pinned to the terminal's right edge |
| `motto_color` | str | `"#BF00FF"` | `#RRGGBB` truecolor for the motto |
| `motto_margin` | int | `4` | Columns between the motto and the right edge |
| `pins` | list | `[]` | Showcase agent names always shown on the gamified second line |
| `bar_labels` | obj | `{"context": "MP", "limit": "STA"}` | Prefix labels for the gamified bars |
| `danger_threshold` | num | `0.9` | Bar fill ratio that triggers gamified boss mode |

All keys are optional; every variant degrades gracefully — missing file, missing keys, or invalid JSON still render a sensible line with zero config.

## How it works

**Width detection via `/proc`.** Claude Code spawns the status-line command fully detached from the terminal: piped stdio, no `/dev/tty`, no `COLUMNS`. To right-align the motto/cost and size bars correctly, the variants walk up `/proc/<pid>/stat` from their parent until they find the `claude` process, decode its controlling tty number into `/dev/pts/N`, and read the real terminal width from that — re-probed on every refresh, so it tracks live window resizes (tmux pane width is also handled).

**Truecolor health-bar ramp.** The gamified variant colors each bar cell individually along a green → yellow → red 24-bit gradient as usage climbs — the bar's tip shows *how close* you are, not just which bucket you're in. Classic keeps the original look: single-color context bar, whole-bar threshold coloring for the 5h limit.

**Persistent game state.** The gamified variant keeps XP, level, streaks, and achievements in `~/.claude/statusline-game.json`, updated on each refresh. All variants also cache the last 5-hour rate-limit reading (`~/.claude/statusline-ratelimit.json`) — the limit is account-wide, so the `5h` percentage shows from the very first refresh of a new session, before the API has reported it.

**Graceful degradation.** `echo '{}' | python3 variant.py` exits 0 and prints something usable. Missing payload fields fall back: context usage is recovered from the session transcript, the window size inferred from the model id (1M vs 200k), and the scripts never crash the status line.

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
