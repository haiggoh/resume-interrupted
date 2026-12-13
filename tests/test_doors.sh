#!/bin/sh
# test_doors.sh — every door listed in README "Requirements and floor" must probe WORKS or
# REASON at the base floor (never CRASH, never SILENT). Run: sh tests/test_doors.sh
# The probe classifier (floor-sandbox.sh): WORKS = exit 0 + stdout; REASON = non-zero +
# a stderr line naming the dependency or an install command; SILENT/CRASH fail here.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
fail=0
STEPS=$(mktemp)
T=$(mktemp -d)
trap 'rm -f "$STEPS"; rm -rf "$T"' EXIT
printf 'true\n' > "$STEPS"

probe() { # <name> <cmd>
  name=$1; cmd=$2
  out=$(floor-sandbox.sh macos "$STEPS" --probe "$cmd" 2>/dev/null | tail -1)
  case $out in
    WORKS*|REASON*) printf 'ok   %s: %s\n' "$name" "$out" ;;
    *) printf 'FAIL %s: %s\n' "$name" "$out"; fail=1 ;;
  esac
}

# the hook door (hooks.json SessionStart): base floor -> ONE reason on stdout, exit 0
# (no DOOR_SESSION pin: each probe run is its own session — a pinned key would leave its
# once-per-session marker in /tmp and every later run would read SILENT)
probe hook-door "printf '%s' '{\"session_id\":\"floor-doors\"}' | sh '$ROOT/bin/interrupted' --hook"
# the CLI door (README + SKILL.md document this route): base floor, no TTY -> ONE reason on stderr
probe cli-door "sh '$ROOT/bin/interrupted' --help"

# Installed-route door: reached through a SYMLINK with a readlink-less PATH, the chase must
# fall back to `ls -l` (joyia-keyswitch 0.5.2 measured the CRASH here). Through the symlink
# the door must print the same REASON as the direct route, never CRASH.
ln -s "$ROOT/bin/interrupted" "$T/interrupted-link"
probe via-symlink "sh '$T/interrupted-link' --help"

# Broken-install guard: a wrapper copy whose ROOT has no lib/door must print ONE reason
# (REASON, `needs door-kit:` — matches floor-sandbox's classifier regex), never the raw
# source crash (CRASH). Planted negative for the kit guard.
mkdir -p "$T/broken"
cp "$ROOT/bin/interrupted" "$T/broken/interrupted"
probe broken-install "sh '$T/broken/interrupted' --help"

rm -f "$STEPS"
if [ "$fail" -eq 0 ]; then
  echo "all doors WORKS/REASON at the base floor"
fi
exit "$fail"
