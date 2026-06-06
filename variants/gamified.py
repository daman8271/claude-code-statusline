#!/usr/bin/env python3
"""
Gamified Claude Code status line — an RPG HUD for your session.

Renders two lines (colors shown here as plain text):

  Opus 4.8 [xhigh] MP [██████▒▒▒▒▒▒▒] 47%  470k / 1000k tokens   STA [███▒▒▒▒▒▒▒] 31% · resets 2h04m        "your motto"
  Lv.7 ▰▰▰▱▱ 42%   🔥5   ⚔ 12   🏆🦉💰   ✨ Night Owl unlocked!   ⟳ 2 agents · Explore, code-reviewer   @showcase

Line 1: model + effort level, a "MP" context-window health bar and a "STA"
5-hour rate-limit bar (each cell tinted on a green→yellow→red truecolor ramp,
so the tip reddens as the bar fills), an optional motto pinned to the right
edge, and a pulsing "💀 DANGER" boss-mode warning when either bar nears max.

Line 2: persistent XP/level (quadratic RPG curve, 1 XP per 1k tokens of each
session's context high-water), daily streak 🔥, agent frag counter ⚔ (sub-
agents completed this session), achievement trophies 🏆 (fresh unlocks flash
for 5 minutes), live running sub-agents ⟳, and pinned showcase agents @.

Data source: the JSON Claude Code pipes to the statusLine command on stdin
(model, effort, context_window, rate_limits, cost). Falls back to the
transcript / settings.json when a field is absent, so it degrades gracefully
across versions. Never crashes: `echo '{}' | python3 gamified.py` still
renders a sensible line. Stdlib only.

State files (all under ~/.claude/):
  statusline-game.json       persistent XP / streak / achievements
  statusline-ratelimit.json  cross-session cache of the last 5h reading
  statusline-config.json     optional personalization (see below)

Optional config, ~/.claude/statusline-config.json (all keys optional; see
statusline-config.example.json in the repo root):
  motto             str   right-edge motto text (default "" = hidden)
  motto_color       str   hex color for the motto (default "#BF00FF")
  motto_margin      int   columns between motto and right edge (default 4)
  pins              list  showcase agent names always shown on line 2
                          (default []; legacy fallback: one name per line in
                          ~/.claude/statusline-pinned-agents.txt)
  bar_labels        obj   {"context": "MP", "limit": "STA"} bar prefixes
  danger_threshold  num   fill ratio that triggers boss mode (default 0.9)

Install (settings.json):
  "statusLine": {"type": "command",
                 "command": "python3 /path/to/gamified.py",
                 "refreshInterval": 2}
"""

import sys
import json
import os
import re
import time
import unicodedata

BAR_WIDTH = 13
FILLED = "█"  # █  full block
EMPTY = "▒"   # ▒  medium shade

# --- running-agents line ---------------------------------------------------
AGENT_TOOLS = ("Agent", "Task")     # spawn tools we treat as "an agent"
SPINNER = "⟳"
TRACK = "\033[38;2;70;70;70m"       # dim gray: the empty part of a bar
RESET = "\033[0m"
# Only scan the tail of the transcript so a multi-MB session stays fast.
TAIL_BYTES = 4 * 1024 * 1024
# Legacy pin source: one agent name per line (blank/`#` lines ignored). The
# `pins` list in the config file takes precedence when present.
PIN_FILE = os.path.expanduser("~/.claude/statusline-pinned-agents.txt")
# Last-seen 5h rate-limit reading. Claude Code only sends rate_limits after the
# first API response, so we cache it to show the bar at the start of a new
# session. The 5h limit is account-wide, so a cached reading stays valid.
RATELIMIT_CACHE = os.path.expanduser("~/.claude/statusline-ratelimit.json")
# Persistent gamification state (XP, streak, achievements), shared by all
# sessions on this box, same pattern as the rate-limit cache.
GAME_FILE = os.path.expanduser("~/.claude/statusline-game.json")
XP_PER_TOKEN = 1 / 1000.0  # 1 XP per 1k tokens of session context high-water
# Optional personalization (motto, pins, labels...). All keys optional.
CONFIG_FILE = os.path.expanduser("~/.claude/statusline-config.json")
DEFAULT_CONFIG = {
    "motto": "",                 # "" -> no motto shown
    "motto_color": "#BF00FF",    # electric purple
    "motto_margin": 4,           # columns in from the right edge
    "pins": [],                  # showcase agents, e.g. ["my-reviewer"]
    "bar_labels": {"context": "MP", "limit": "STA"},
    "danger_threshold": 0.9,     # bar fill ratio that triggers boss mode
}


def load_config():
    """DEFAULT_CONFIG overlaid with ~/.claude/statusline-config.json. Bad or
    missing file -> pure defaults; unknown keys are ignored harmlessly."""
    cfg = {k: (dict(v) if isinstance(v, dict) else v)
           for k, v in DEFAULT_CONFIG.items()}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, json.JSONDecodeError):
        return cfg
    if isinstance(user, dict):
        for k, v in user.items():
            if k == "bar_labels" and isinstance(v, dict):
                cfg["bar_labels"].update(
                    {lk: str(lv) for lk, lv in v.items() if isinstance(lv, str)})
            elif k in cfg:
                cfg[k] = v
    return cfg


def hex_to_sgr(hex_color, fallback="\033[1;38;2;191;0;255m"):
    """'#BF00FF' -> bold truecolor SGR prefix. Bad input -> fallback purple."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(hex_color or "").strip())
    if not m:
        return fallback
    r, g, b = (int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    return f"\033[1;38;2;{r};{g};{b}m"


def health_color(p):
    """Game-health-bar ramp at p in [0,1]: hue 120° (green) -> 0° (red) at
    full saturation, i.e. green -> yellow -> red without muddy browns."""
    p = max(0.0, min(1.0, p))
    if p < 0.5:
        r, g = round(510 * p), 255
    else:
        r, g = 255, round(510 * (1.0 - p))
    return f"\033[38;2;{r};{g};0m"


def health_bar(ratio, width):
    """Game-style bar: every filled cell is tinted by its own position on the
    green->yellow->red ramp, so the tip turns redder as the bar fills."""
    ratio = max(0.0, min(1.0, ratio))
    filled = max(0, min(width, round(ratio * width)))
    cells = "".join(health_color((i + 0.5) / width) + FILLED for i in range(filled))
    return cells + TRACK + EMPTY * (width - filled) + RESET


def sum_usage(usage):
    """Full context occupancy = prompt (incl. cache) + output."""
    if not isinstance(usage, dict):
        return 0
    return (
        usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("output_tokens", 0)
    )


def last_usage_from_transcript(path):
    """Fallback: last assistant message.usage in the JSONL transcript."""
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return None
    last = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        usage = entry.get("usage")
        if usage is None:
            msg = entry.get("message")
            if isinstance(msg, dict):
                usage = msg.get("usage")
        if isinstance(usage, dict) and "input_tokens" in usage:
            last = usage
    return last


def _read_tail(path, max_bytes=TAIL_BYTES):
    """Return the last max_bytes of a file as decoded lines (drop a leading
    partial line). Keeps the scan fast even on huge transcripts."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()  # discard the partial first line
            data = f.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()


def running_agents_from_transcript(path):
    """Currently-running agents = Agent/Task tool_use blocks in this session's
    transcript that don't yet have a matching tool_result. Returns
    (running subagent_type list in spawn order, completed-agent frag count)."""
    if not path:
        return [], 0
    spawned = {}      # tool_use_id -> subagent_type
    order = []        # preserve spawn order
    finished = set()  # tool_use_ids that have a tool_result
    for line in _read_tail(path):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = entry.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            btype = b.get("type")
            if btype == "tool_use" and b.get("name") in AGENT_TOOLS:
                tid = b.get("id")
                if tid and tid not in spawned:
                    inp = b.get("input", {}) if isinstance(b.get("input"), dict) else {}
                    spawned[tid] = inp.get("subagent_type") or inp.get("description") or "agent"
                    order.append(tid)
            elif btype == "tool_result":
                rid = b.get("tool_use_id")
                if rid:
                    finished.add(rid)
    running = [spawned[tid] for tid in order if tid not in finished]
    frags = sum(1 for tid in order if tid in finished)
    return running, frags


def pinned_agents(cfg):
    """Showcase agents that always appear: config `pins` first, else the
    legacy one-name-per-line PIN_FILE."""
    pins = cfg.get("pins")
    if isinstance(pins, list) and pins:
        return [str(p).strip() for p in pins if str(p).strip()]
    try:
        with open(PIN_FILE, encoding="utf-8") as f:
            return [ln.strip() for ln in f
                    if ln.strip() and not ln.strip().startswith("#")]
    except OSError:
        return []


def fmt_agents_line(running, pinned):
    """Agents segment: live agents (⟳) and/or pinned showcase agents (@).
    '' when there's nothing to show."""
    segments = []
    if running:
        counts = {}
        seq = []
        for a in running:
            if a not in counts:
                seq.append(a)
            counts[a] = counts.get(a, 0) + 1
        parts = [a if counts[a] == 1 else f"{a} ×{counts[a]}" for a in seq]
        n = len(running)
        label = "agent" if n == 1 else "agents"
        segments.append(f"{SPINNER} {n} {label} · {', '.join(parts)}")
    if pinned:
        segments.append("  ".join(f"@{p}" for p in pinned))
    return "   ".join(segments)


# --- gamification: XP/levels, daily streak, achievements ---------------------
# (key, icon, name, unlock-test) -- tests run against a small context dict.
ACHIEVEMENTS = [
    ("night_owl",   "🦉", "Night Owl",         lambda c: 2 <= c["hour"] < 5),
    ("marathon",    "🏃", "Marathon",           lambda c: c["duration_ms"] >= 5 * 3600 * 1000),
    ("millionaire", "💰", "Token Millionaire",  lambda c: c["xp"] >= 1000),
    ("first_blood", "⚔",  "First Blood",        lambda c: c["frags"] >= 1),
    ("boss_slayer", "💀", "Boss Slayer",        lambda c: c["ratio"] >= 0.95),
    ("week_warrior", "📅", "Week Warrior",      lambda c: c["streak"] >= 7),
]


def load_game():
    try:
        with open(GAME_FILE, encoding="utf-8") as f:
            st = json.load(f)
            return st if isinstance(st, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_game(st):
    try:
        with open(GAME_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except OSError:
        pass


def level_for_xp(xp):
    """Quadratic RPG curve: total XP needed to *reach* level L is 25*(L-1)^2.
    Returns (level, progress-to-next in [0,1])."""
    lvl = 1 + int((max(0.0, xp) / 25.0) ** 0.5)
    base, nxt = 25.0 * (lvl - 1) ** 2, 25.0 * lvl ** 2
    prog = (xp - base) / (nxt - base) if nxt > base else 0.0
    return lvl, max(0.0, min(1.0, prog))


def update_game(data, used, frags, ratio):
    """Advance the persistent game state (XP from context high-water, daily
    streak, achievement unlocks). Writes GAME_FILE only when something moved."""
    st = load_game()
    changed = False
    # XP: each session banks its context high-water once, 1 XP per 1k tokens.
    sid = str(data.get("session_id") or data.get("transcript_path") or "?")
    sessions = st.setdefault("sessions", {})
    if used > sessions.get(sid, 0):
        st["xp"] = st.get("xp", 0.0) + (used - sessions.get(sid, 0)) * XP_PER_TOKEN
        sessions[sid] = used
        changed = True
    if len(sessions) > 100:  # keep the state file small
        for k in list(sessions)[:-50]:
            del sessions[k]
        changed = True
    # Daily streak, Duolingo rules: consecutive calendar days keep it alive.
    today = time.strftime("%Y-%m-%d")
    if st.get("last_day") != today:
        yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
        st["streak"] = st.get("streak", 0) + 1 if st.get("last_day") == yesterday else 1
        st["last_day"] = today
        changed = True
    # Achievements: test the locked ones against the current context.
    cost = data.get("cost") if isinstance(data.get("cost"), dict) else {}
    ctx = {
        "hour": time.localtime().tm_hour,
        "duration_ms": cost.get("total_duration_ms") or 0,
        "xp": st.get("xp", 0.0),
        "frags": frags,
        "streak": st.get("streak", 0),
        "ratio": ratio,
    }
    ach = st.setdefault("ach", {})
    for key, _icon, _name, test in ACHIEVEMENTS:
        if key not in ach:
            try:
                if test(ctx):
                    ach[key] = time.time()
                    changed = True
            except Exception:
                pass
    if changed:
        save_game(st)
    return st


def fmt_game_line(st, frags, accent):
    """'Lv.7 ▰▰▰▱▱ 42%   🔥5   ⚔ 12   🏆🦉💰   ✨ Night Owl unlocked!'"""
    lvl, prog = level_for_xp(st.get("xp", 0.0))
    cells = 5
    fill = max(0, min(cells, round(prog * cells)))
    seg = [f"Lv.{lvl} {accent}{'▰' * fill}{RESET}{TRACK}{'▱' * (cells - fill)}{RESET} {round(prog * 100)}%"]
    if st.get("streak"):
        seg.append(f"🔥{st['streak']}")
    if frags:
        seg.append(f"⚔ {frags}")
    ach = st.get("ach", {})
    icons = "".join(icon for key, icon, _n, _t in ACHIEVEMENTS if key in ach)
    if icons:
        seg.append(f"🏆{icons}")
    now = time.time()
    for key, _icon, name, _t in ACHIEVEMENTS:  # fresh unlocks flash 5 min
        if key in ach and now - ach[key] < 300:
            seg.append(f"✨ {name} unlocked!")
    return "   ".join(seg)


def effort_from_settings():
    """Fallback effort source: ~/.claude/settings.json -> effortLevel."""
    try:
        with open(os.path.expanduser("~/.claude/settings.json"), "r", encoding="utf-8") as f:
            return json.load(f).get("effortLevel")
    except (OSError, json.JSONDecodeError):
        return None


def clean_model_name(display, model_id):
    """'Opus 4.8 (1M context)' -> 'Opus 4.8'. Strip a trailing parenthetical."""
    name = (display or "").strip()
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()
    if name:
        return name
    return (model_id or "Claude").split("[")[0].strip() or "Claude"


def fmt_k(n):
    return f"{round(n / 1000)}k"


def fmt_reset(resets_at):
    """'resets 1h54m' / 'resets 47m' from an epoch-seconds timestamp."""
    try:
        mins = max(0, int((float(resets_at) - time.time()) // 60))
    except (TypeError, ValueError):
        return ""
    h, m = divmod(mins, 60)
    if h:
        return f"resets {h}h{m:02d}m" if m else f"resets {h}h"
    return f"resets {m}m"


def _cache_five_hour(fh):
    """Persist the latest 5h reading so a new session can show it immediately."""
    try:
        with open(RATELIMIT_CACHE, "w", encoding="utf-8") as f:
            json.dump({"used_percentage": fh.get("used_percentage"),
                       "resets_at": fh.get("resets_at")}, f)
    except OSError:
        pass


def _cached_five_hour():
    """Last cached 5h reading, but only while its window hasn't reset yet."""
    try:
        with open(RATELIMIT_CACHE, encoding="utf-8") as f:
            fh = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    resets_at = fh.get("resets_at")
    try:
        if resets_at is not None and float(resets_at) <= time.time():
            return None  # window already reset -> don't show a stale percentage
    except (TypeError, ValueError):
        return None
    return fh if isinstance(fh, dict) and fh.get("used_percentage") is not None else None


def get_five_hour(data):
    """Live 5h limit from the payload (cached for later), else the last cached
    reading. The 5h limit is account-wide, so the cache stays valid across
    sessions -- this is what makes the bar appear at the start of a new one."""
    rl = data.get("rate_limits")
    fh = rl.get("five_hour") if isinstance(rl, dict) else None
    if isinstance(fh, dict) and fh.get("used_percentage") is not None:
        _cache_five_hour(fh)
        return fh
    return _cached_five_hour()


def five_hour_segment(data, label, width=10):
    """'STA [███▒▒▒▒▒▒▒] 19% · resets 2h' from the account 5h limit. Shows even
    at the start of a new session via the cross-session cache."""
    fh = get_five_hour(data)
    if not isinstance(fh, dict) or fh.get("used_percentage") is None:
        return ""
    try:
        pct = max(0.0, min(100.0, float(fh["used_percentage"])))
    except (TypeError, ValueError):
        return ""
    seg = f"{label} [{health_bar(pct / 100.0, width)}] {round(pct)}%"
    reset_txt = fmt_reset(fh.get("resets_at"))
    if reset_txt:
        seg += f" · {reset_txt}"
    return seg


ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def visible_len(s):
    """Display width: ANSI escapes count zero, wide chars (emoji/CJK) two."""
    s = ANSI_RE.sub("", s)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def terminal_width(default=120):
    """Columns of this session's terminal, probed live on every refresh so it
    tracks window resizes. Claude Code runs the status line fully detached
    from the tty (piped fds, no /dev/tty, no COLUMNS), so after the cheap
    probes the reliable source is the controlling pts of the parent claude
    process itself -- walk up /proc to find it."""
    cols = os.environ.get("COLUMNS")
    if cols and cols.isdigit():
        return int(cols)
    for fd in (1, 2, 0):
        try:
            c = os.get_terminal_size(fd).columns
            if c > 0:
                return c
        except OSError:
            pass
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
        try:
            c = os.get_terminal_size(fd).columns
        finally:
            os.close(fd)
        if c > 0:
            return c
    except OSError:
        pass
    # Walk up to the claude process and read its controlling pts size.
    try:
        pid = os.getppid()
        for _ in range(10):
            if pid <= 1:
                break
            with open(f"/proc/{pid}/stat") as f:
                parts = f.read().rsplit(")", 1)[1].split()
            tty_nr = int(parts[4])
            if tty_nr > 0:
                major = (tty_nr >> 8) & 0xFFF
                minor = (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)
                if major == 136:  # unix98 pty slave -> /dev/pts/N
                    fd = os.open(f"/dev/pts/{minor}", os.O_RDONLY)
                    try:
                        c = os.get_terminal_size(fd).columns
                    finally:
                        os.close(fd)
                    if c > 0:
                        return c
            pid = int(parts[1])
    except (OSError, ValueError, IndexError):
        pass
    # Inside tmux the pane width is authoritative.
    if os.environ.get("TMUX"):
        try:
            import subprocess
            out = subprocess.run(
                ["tmux", "display-message", "-p", "#{pane_width}"],
                capture_output=True, text=True, timeout=1).stdout.strip()
            if out.isdigit() and int(out) > 0:
                return int(out)
        except Exception:
            pass
    return default


def right_align(line, right, margin=1):
    """Pad `line` so `right` ends at the terminal's right edge. Falls back to a
    single space (just-appended) when there isn't room."""
    if not right:
        return line
    pad = terminal_width() - visible_len(line) - visible_len(right) - margin
    return line + (" " * pad if pad >= 1 else " ") + right


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {}
    cfg = load_config()
    labels = cfg.get("bar_labels") or {}

    model = data.get("model", {}) if isinstance(data.get("model"), dict) else {}
    model_display = clean_model_name(model.get("display_name"), model.get("id", ""))

    # --- effort: input.effort.level, else settings.json effortLevel ---
    effort = None
    eff = data.get("effort")
    if isinstance(eff, dict):
        effort = eff.get("level")
    if not effort:
        effort = effort_from_settings()

    # --- context usage: prefer the authoritative context_window block ---
    cw = data.get("context_window", {}) if isinstance(data.get("context_window"), dict) else {}
    window = cw.get("context_window_size") or 0
    used = 0
    if isinstance(cw.get("current_usage"), dict):
        used = sum_usage(cw["current_usage"])

    # Fallback 1: parse the transcript.
    if used == 0:
        used = sum_usage(last_usage_from_transcript(data.get("transcript_path", "")))

    # Window fallback: 1M for the [1m] / large-context model, else 200k.
    if not window:
        combined = f"{model.get('id', '')} {model.get('display_name', '')}".lower()
        if "1m" in combined or data.get("exceeds_200k_tokens") or used > 200_000:
            window = 1_000_000
        else:
            window = 200_000

    # Fallback 2: derive tokens from used_percentage if we still have nothing.
    if used == 0 and cw.get("used_percentage") is not None:
        used = int(round(cw["used_percentage"] / 100.0 * window))

    ratio = max(0.0, min(1.0, used / window)) if window else 0.0
    pct = round(ratio * 100)

    # Assemble: "Opus 4.8 [xhigh] MP [bar] 5%  52k / 1000k tokens"
    head = [model_display]
    if effort:
        head.append(f"[{str(effort).lower()}]")
    ctx_label = labels.get("context", "MP")
    head.append(f"{ctx_label} [{health_bar(ratio, BAR_WIDTH)}]" if ctx_label
                else f"[{health_bar(ratio, BAR_WIDTH)}]")
    head.append(f"{pct}%")
    out = " ".join(head) + f"  {fmt_k(used)} / {fmt_k(window)} tokens"

    # 5-hour plan-usage bar, same data /usage shows: "STA [███▒▒▒] 19% · resets 2h"
    limit_seg = five_hour_segment(data, labels.get("limit", "STA") or "5h")
    if limit_seg:
        out += f"   {limit_seg}"

    # Boss mode: context or the 5h limit nearly maxed -> pulsing skull warning
    # (self-animated by the 2s refresh, plus ANSI blink where supported).
    try:
        danger = float(cfg.get("danger_threshold", 0.9))
    except (TypeError, ValueError):
        danger = 0.9
    fh = get_five_hour(data)
    try:
        pct5 = float(fh.get("used_percentage")) if isinstance(fh, dict) else 0.0
    except (TypeError, ValueError):
        pct5 = 0.0
    if ratio >= danger or pct5 >= danger * 100:
        hot = int(time.time()) % 4 < 2
        style = "\033[1;5;38;2;255;0;0m" if hot else "\033[1;38;2;160;0;0m"
        out += f"   {style}💀 DANGER{RESET}"

    # Far-right edge of line 1: the configured motto, nudged a few columns in
    # from the corner.
    motto = str(cfg.get("motto") or "")
    if motto:
        accent = hex_to_sgr(cfg.get("motto_color"))
        try:
            margin = int(cfg.get("motto_margin", 4))
        except (TypeError, ValueError):
            margin = 4
        out = right_align(out, f"{accent}{motto}{RESET}", margin=margin)

    # Second line: level/XP, streak, frags, achievements, then live agents
    # (spawned, not yet returned) + pinned showcase.
    running, frags = running_agents_from_transcript(data.get("transcript_path", ""))
    state = update_game(data, used, frags, ratio)
    segs = [fmt_game_line(state, frags, hex_to_sgr(cfg.get("motto_color")))]
    agents_line = fmt_agents_line(running, pinned_agents(cfg))
    if agents_line:
        segs.append(agents_line)
    out += "\n" + "   ".join(segs)

    sys.stdout.write(out)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # A status line must never break the host UI: degrade to a stub.
        sys.stdout.write("Claude")
        sys.exit(0)
