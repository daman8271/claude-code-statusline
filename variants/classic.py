#!/usr/bin/env python3
"""
Claude Code status line — classic variant.

The original pre-gamification look: a single-color orange context bar, a
threshold-colored (green/yellow/red) 5h plan bar, and the session cost
right-aligned at the terminal's edge — that cost readout is this
variant's signature. Renders, e.g.:

    Opus 4.8 [high] [█████▒▒▒▒▒▒▒▒] 38%  76k/200k tokens   5h [███▒▒▒▒▒▒▒] 34% · resets 2h05m        $1.27
    ⟳ 2 agents · Explore, code-reviewer

The optional second line lists agents spawned in this session that have
not yet returned (parsed from the transcript JSONL).

The 5h bar reuses the cross-session rate-limit cache
(~/.claude/statusline-ratelimit.json) so it shows from the first refresh
of a new session, before the API has reported rate_limits.

Optional config (~/.claude/statusline-config.json):
    {"motto": "ship it", "motto_color": "#BF00FF", "motto_margin": 4}
A non-empty motto sits at the far right edge (cost right-aligned just
before it). Hidden by default.

Data source: the JSON Claude Code pipes to the statusLine command on
stdin. Degrades gracefully — `echo '{}' | python3 classic.py` exits 0.
"""

import sys
import json
import os
import re
import time
import unicodedata

BAR_WIDTH = 13
FIVE_HOUR_BAR_WIDTH = 10
FILLED = "█"  # █  full block
EMPTY = "▒"   # ▒  medium shade

ORANGE = "\033[38;2;255;135;0m"   # the classic single-color context bar
GREEN = "\033[38;2;0;200;0m"
YELLOW = "\033[38;2;230;200;0m"
RED = "\033[38;2;230;40;40m"
TRACK = "\033[38;2;70;70;70m"     # dim gray: the empty part of a bar
RESET = "\033[0m"

# --- running-agents line ---------------------------------------------------
AGENT_TOOLS = ("Agent", "Task")     # spawn tools we treat as "an agent"
SPINNER = "⟳"
# Only scan the tail of the transcript so a multi-MB session stays fast.
TAIL_BYTES = 4 * 1024 * 1024
# Last-seen 5h rate-limit reading. Claude Code only sends rate_limits after the
# first API response, so we cache it to show the bar at the start of a new
# session. The 5h limit is account-wide, so a cached reading stays valid.
RATELIMIT_CACHE = os.path.expanduser("~/.claude/statusline-ratelimit.json")
CONFIG_FILE = os.path.expanduser("~/.claude/statusline-config.json")


# --- bars --------------------------------------------------------------------

def solid_bar(ratio, width, color):
    """Classic bar: every filled cell the same color, gray track for the rest."""
    ratio = max(0.0, min(1.0, ratio))
    filled = max(0, min(width, round(ratio * width)))
    return color + FILLED * filled + TRACK + EMPTY * (width - filled) + RESET


def threshold_color(pct):
    """Green below 50%, yellow below 80%, red at/above — the classic ramp."""
    if pct < 50:
        return GREEN
    if pct < 80:
        return YELLOW
    return RED


# --- context usage -------------------------------------------------------------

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


# --- running agents -------------------------------------------------------------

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
    transcript that don't yet have a matching tool_result. Returns a list of
    subagent_type strings, in spawn order."""
    if not path:
        return []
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
    return [spawned[tid] for tid in order if tid not in finished]


def fmt_agents_line(running):
    """Second status line: live agents (⟳). '' when there's nothing to show."""
    if not running:
        return ""
    counts = {}
    seq = []
    for a in running:
        if a not in counts:
            seq.append(a)
        counts[a] = counts.get(a, 0) + 1
    parts = [a if counts[a] == 1 else f"{a} ×{counts[a]}" for a in seq]
    n = len(running)
    label = "agent" if n == 1 else "agents"
    return f"{SPINNER} {n} {label} · {', '.join(parts)}"


# --- 5h rate limit (cross-session cache) ----------------------------------------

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


def five_hour_segment(data, width=FIVE_HOUR_BAR_WIDTH):
    """'5h [███▒▒▒▒▒▒▒] 34% · resets 2h' — whole bar one threshold color
    (green/yellow/red). Shows even at the start of a new session via the
    cross-session cache."""
    fh = get_five_hour(data)
    if not isinstance(fh, dict) or fh.get("used_percentage") is None:
        return ""
    try:
        pct = max(0.0, min(100.0, float(fh["used_percentage"])))
    except (TypeError, ValueError):
        return ""
    bar = solid_bar(pct / 100.0, width, threshold_color(pct))
    seg = f"5h [{bar}] {round(pct)}%"
    reset_txt = fmt_reset(fh.get("resets_at"))
    if reset_txt:
        seg += f" · {reset_txt}"
    return seg


# --- model / effort / cost -------------------------------------------------------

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


def cost_segment(data):
    """The signature far-right item: '$0.34' from cost.total_cost_usd."""
    cost = data.get("cost")
    if not isinstance(cost, dict):
        return ""
    val = cost.get("total_cost_usd")
    if val is None:
        return ""
    try:
        val = float(val)
    except (TypeError, ValueError):
        return ""
    return f"${val:.2f}"


# --- terminal width / right alignment ----------------------------------------------

ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def visible_len(s):
    """Display width: strip ANSI escapes, count wide chars (CJK, emoji) as 2,
    zero-width chars (joiners, variation selectors, combining marks) as 0."""
    s = ANSI_RE.sub("", s)
    width = 0
    for ch in s:
        # ZWSP, ZWJ, variation selectors, combining marks: zero columns.
        if ord(ch) in (0x200B, 0x200D, 0xFE0E, 0xFE0F) or unicodedata.combining(ch):
            continue
        if unicodedata.east_asian_width(ch) in ("W", "F") or 0x1F000 <= ord(ch) <= 0x1FAFF:
            width += 2
        else:
            width += 1
    return width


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
    """Pad `line` so `right` ends `margin` columns in from the terminal's right
    edge. Falls back to a single space (just-appended) when there isn't room."""
    if not right:
        return line
    pad = terminal_width() - visible_len(line) - visible_len(right) - margin
    return line + (" " * pad if pad >= 1 else " ") + right


# --- optional motto config ------------------------------------------------------------

def load_config():
    """~/.claude/statusline-config.json as a dict, {} when absent/invalid."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def hex_color(hexstr, default="#BF00FF"):
    """'#RRGGBB' -> a bold truecolor ANSI escape."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(hexstr or "").strip())
    if not m:
        m = re.fullmatch(r"#?([0-9a-fA-F]{6})", default)
    h = m.group(1)
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"\033[1;38;2;{r};{g};{b}m"


def right_edge(line, data):
    """Right-align the signature cost segment; if a motto is configured it
    takes the far edge (per motto_margin) with the cost just before it."""
    right = cost_segment(data)
    margin = 1
    cfg = load_config()
    motto = str(cfg.get("motto", "") or "")
    if motto:
        color = hex_color(cfg.get("motto_color"), "#BF00FF")
        try:
            margin = max(1, int(cfg.get("motto_margin", 4)))
        except (TypeError, ValueError):
            margin = 4
        styled = f"{color}{motto}{RESET}"
        right = f"{right}   {styled}" if right else styled
    return right_align(line, right, margin=margin)


# --- main ---------------------------------------------------------------------------

def render(data):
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

    # Assemble: "Opus 4.8 [high] [█████▒▒▒▒▒▒▒▒] 38%  76k/200k tokens"
    head = [model_display]
    if effort:
        head.append(f"[{str(effort).lower()}]")
    head.append(f"[{solid_bar(ratio, BAR_WIDTH, ORANGE)}]")
    head.append(f"{pct}%")
    out = " ".join(head) + f"  {fmt_k(used)}/{fmt_k(window)} tokens"

    # 5-hour plan-usage bar, same data /usage shows.
    limit_seg = five_hour_segment(data)
    if limit_seg:
        out += f"   {limit_seg}"

    # Signature: session cost at the right edge (motto beyond it if set).
    out = right_edge(out, data)

    # Second line: live agents (spawned, not yet returned).
    agents_line = fmt_agents_line(
        running_agents_from_transcript(data.get("transcript_path", "")))
    if agents_line:
        out += "\n" + agents_line

    return out


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        sys.stdout.write(render(data))
    except Exception:
        sys.stdout.write("Claude")  # never crash the status line


if __name__ == "__main__":
    main()
