#!/usr/bin/env bash
# Make the narrated tours, one video per role, at the same time.
#
#   scripts/video/make_tours.sh [volunteer] [nonprofit] [admin] [student]
#   (none: the website's three; student is for a feature the live site has off)
#
# Needs `make_demo_video.sh setup` once. See scripts/video/README.md.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
CACHE="${CAUSEMATCH_VIDEO_CACHE:-$HOME/.cache/causematch}"
WORK="${CAUSEMATCH_VIDEO_WORK:-$CACHE/video-work}/tours"
VOICE="${CAUSEMATCH_VIDEO_VOICE:-af_heart}"
cd "$HERE/../.."

make_one() {
  local work="$WORK/$1"
  uv run python "$HERE/tours.py" beats "$1" "$work"
  "$CACHE/tts-venv/bin/python" "$HERE/tts.py" "$work/beats.json" "$work/voice" "$CACHE" "$VOICE"
  uv run python "$HERE/tours.py" record "$1" "$work"
  uv run python "$HERE/compose.py" "$work/beats.json" "$work/voice" "$work/take" "$work/$1.mp4"
}

[ $# -gt 0 ] || set -- volunteer nonprofit admin
pids=()
for tour in "$@"; do
  mkdir -p "$WORK/$tour"
  make_one "$tour" >"$WORK/$tour/make.log" 2>&1 &
  pids+=("$!")
done
failed=0
for i in "${!pids[@]}"; do
  tour="${*:$((i + 1)):1}"
  if wait "${pids[$i]}"; then
    echo "$WORK/$tour/$tour.mp4"
  else
    tail -n 15 "$WORK/$tour/make.log" >&2
    echo "$tour failed: see $WORK/$tour/make.log" >&2
    failed=1
  fi
done
exit $failed
