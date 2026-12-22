#!/bin/sh
# Usage: preflight.sh <seats_dir> <workspace_dir> [claude_config_dir]
# Run before dispatch.sh. Refuses to start while anything from a practice run
# is still where a seat can read it. It only reports; it never deletes.
# Added after the submitted run, which did not have this check
# (see "Known limits" in FACTORY.md).
set -u

if [ $# -lt 2 ]; then
  echo "usage: preflight.sh <seats_dir> <workspace_dir> [claude_config_dir]" >&2
  exit 64
fi
seats=$1
work=$2
config=${3:-$HOME/.claude-darkfactory}
bad=0
fail() { echo "FAIL  $1"; bad=1; }
pass() { echo "ok    $1"; }

[ -d "$seats" ] || { echo "error: no such folder: $seats" >&2; exit 66; }
[ -d "$work" ] || { echo "error: no such folder: $work" >&2; exit 66; }
[ -d "$config" ] || { echo "error: no such folder: $config" >&2; exit 66; }

# 1. Every seat folder starts empty.
for seat in "$seats"/*/; do
  [ -d "$seat" ] || { fail "no seat folders in $seats"; break; }
  n=$(find "$seat" -type f ! -name .DS_Store | wc -l | tr -d ' ')
  if [ "$n" -eq 0 ]; then pass "$(basename "$seat"): empty"
  else fail "$(basename "$seat"): $n leftover file(s) in $seat"; fi
done

# 2. No practice repository next to the result repository.
found=0
for dir in "$work"/toy* "$work"/practice*; do
  [ -d "$dir" ] || continue
  fail "practice repository in reach: $dir"
  found=1
done
[ "$found" -eq 0 ] && pass "no practice repository in $work"

# 3. No personal instructions, saved sessions or memory for the seats.
clean=1
for item in CLAUDE.md projects skills; do
  [ -e "$config/$item" ] && { fail "seats would load $config/$item"; clean=0; }
done
[ "$clean" -eq 1 ] && pass "config folder has no instructions, sessions or skills"

if [ "$bad" -ne 0 ]; then
  echo "Not ready: move these out of the seats' reach, then run this again."
  exit 1
fi
echo "Ready to dispatch."
