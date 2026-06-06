#!/usr/bin/env python3
"""
Claude Code status line — minimal variant.

One quiet line, no bars, no colors except a subtle terminal dim:

    Opus 4.8 · 52k/1000k (5%) · 5h 34%

Model name renders at normal intensity; everything after it is dimmed.
The 5h percentage reuses the cross-session rate-limit cache
(~/.claude/statusline-ratelimit.json) so it shows from the first refresh
of a new session, before the API has reported rate_limits.

Optional config (~/.claude/statusline-config.json):
    {"motto": "ship it", "motto_color": "#BF00FF", "motto_margin": 4}
A non-empty motto is right-aligned `motto_margin` columns in from the
terminal's right edge, e.g.:

    Opus 4.8 · 52k/1000k (5%) · 5h 34%                      "ship it"

Data source: the JSON Claude Code pipes to the statusLine command on
stdin. Degrades gracefully — `echo '{}' | python3 minimal.py` exits 0.
"""

import sys
import json
import os
import re
import time
import unicodedata

DIM = "\033[2m"
RESET = "\033[0m"

# Last-seen 5h rate-limit reading. Claude Code only sends rate_limits after the
# first API response, so we cache it to show the percentage at the start of a
# new session. The 5h limit is account-wide, so a cached reading stays valid.
RATELIMIT_CACHE = os.path.expanduser("~/.claude/statusline-ratelimit.json")
CONFIG_FILE = os.path.expanduser("~/.claude/statusline-config.json")


# --- context usage ----------------------------------------------------------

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


# --- 5h rate limit (cross-session cache) ------------------------------------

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
    sessions -- this is what makes it appear at the start of a new one."""
    rl = data.get("rate_limits")
    fh = rl.get("five_hour") if isinstance(rl, dict) else None
    if isinstance(fh, dict) and fh.get("used_percentage") is not None:
        _cache_five_hour(fh)
        return fh
    return _cached_five_hour()


def five_hour_segment(data):
    """'5h 34%' from the account 5h limit, '' when unknown."""
    fh = get_five_hour(data)
    if not isinstance(fh, dict) or fh.get("used_percentage") is None:
        return ""
    try:
        pct = max(0.0, min(100.0, float(fh["used_percentage"])))
    except (TypeError, ValueError):
        return ""
    return f"5h {round(pct)}%"


# --- model / formatting -------------------------------------------------------

def clean_model_name(display, model_id):
    """'Opus 4.8 (1M context)' -> 'Opus 4.8'. Strip a trailing parenthetical."""
    name = (display or "").strip()
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()
    if name:
        return name
    return (model_id or "Claude").split("[")[0].strip() or "Claude"


def fmt_k(n):
    return f"{round(n / 1000)}k"


# --- terminal width / right alignment ----------------------------------------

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


# --- optional motto config ----------------------------------------------------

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


def motto_right(line):
    """Right-align the configured motto (hidden by default)."""
    cfg = load_config()
    motto = str(cfg.get("motto", "") or "")
    if not motto:
        return line
    color = hex_color(cfg.get("motto_color"), "#BF00FF")
    try:
        margin = int(cfg.get("motto_margin", 4))
    except (TypeError, ValueError):
        margin = 4
    return right_align(line, f"{color}{motto}{RESET}", margin=max(1, margin))


# --- main ----------------------------------------------------------------------

def render(data):
    model = data.get("model", {}) if isinstance(data.get("model"), dict) else {}
    model_display = clean_model_name(model.get("display_name"), model.get("id", ""))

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

    pct = round(max(0.0, min(1.0, used / window)) * 100) if window else 0

    # Assemble: "Opus 4.8 · 52k/1000k (5%) · 5h 34%" — model normal, rest dim.
    parts = [f"{fmt_k(used)}/{fmt_k(window)} ({pct}%)"]
    fh = five_hour_segment(data)
    if fh:
        parts.append(fh)
    out = f"{model_display} {DIM}· " + " · ".join(parts) + RESET

    return motto_right(out)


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
