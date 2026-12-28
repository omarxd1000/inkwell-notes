#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${INKWELL_PORT:-8787}"
URL="http://127.0.0.1:${PORT}"

if ! curl -sf "${URL}/api/health" >/dev/null 2>&1; then
  nohup python3 "${APP_DIR}/server.py" --port="${PORT}" >/tmp/inkwell-notes.log 2>&1 &
  for _ in $(seq 1 30); do
    if curl -sf "${URL}/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 0.1
  done
fi

if command -v brave-browser >/dev/null 2>&1; then
  setsid brave-browser --app="${URL}" --class=InkwellNotes --window-size=1280,820 >/dev/null 2>&1 </dev/null &
elif command -v xdg-open >/dev/null 2>&1; then
  setsid xdg-open "${URL}" >/dev/null 2>&1 </dev/null &
else
  echo "Open ${URL} in your browser."
fi
