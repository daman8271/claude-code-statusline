#!/usr/bin/env bash
# Test harness for claude-code-statusline variants.
#
# For every variants/*.py:
#   1. py_compile  — must compile cleanly
#   2. pipe tests/payload-full.json  through it with an isolated $HOME
#   3. pipe tests/payload-empty.json through it with an isolated $HOME
# Each run must exit 0 and produce non-empty stdout.
#
# Prints a per-variant PASS/FAIL table; exits nonzero if anything fails.
set -u

cd "$(dirname "$0")"

PAYLOAD_FULL=tests/payload-full.json
PAYLOAD_EMPTY=tests/payload-empty.json

for f in "$PAYLOAD_FULL" "$PAYLOAD_EMPTY"; do
    if [ ! -f "$f" ]; then
        echo "missing test payload: $f" >&2
        exit 1
    fi
done

shopt -s nullglob
variants=(variants/*.py)
shopt -u nullglob

if [ ${#variants[@]} -eq 0 ]; then
    echo "No variants found in variants/ — nothing to test (OK)."
    exit 0
fi

failures=0
rows=()

run_payload() {
    # $1 = variant, $2 = payload file, $3 = label; echoes "ok" or failure reason
    local out rc tmp_home
    tmp_home=$(mktemp -d)
    out=$(HOME="$tmp_home" python3 "$1" < "$2" 2>/dev/null)
    rc=$?
    rm -rf "$tmp_home"
    if [ $rc -ne 0 ]; then
        echo "exit $rc on $3"
    elif [ -z "$out" ]; then
        echo "empty output on $3"
    else
        echo "ok"
    fi
}

for variant in "${variants[@]}"; do
    name=$(basename "$variant")
    status=PASS
    detail="-"

    if ! python3 -m py_compile "$variant" 2>/dev/null; then
        status=FAIL
        detail="py_compile failed"
    else
        r=$(run_payload "$variant" "$PAYLOAD_FULL" "full payload")
        if [ "$r" != "ok" ]; then
            status=FAIL
            detail="$r"
        else
            r=$(run_payload "$variant" "$PAYLOAD_EMPTY" "empty payload")
            if [ "$r" != "ok" ]; then
                status=FAIL
                detail="$r"
            fi
        fi
    fi

    [ "$status" = "FAIL" ] && failures=$((failures + 1))
    rows+=("$(printf '%-24s %-6s %s' "$name" "$status" "$detail")")
done

echo
printf '%-24s %-6s %s\n' "VARIANT" "RESULT" "DETAIL"
printf '%-24s %-6s %s\n' "-------" "------" "------"
for row in "${rows[@]}"; do
    echo "$row"
done
echo

if [ $failures -gt 0 ]; then
    echo "$failures variant(s) FAILED"
    exit 1
fi
echo "All ${#variants[@]} variant(s) passed."
