#!/usr/bin/env bash
# MITOSIS lab · start the dashboard controller inside the nested guest (detached).
set -euo pipefail
cd "$HOME/mitosis"
# shellcheck disable=SC1091
source ./env
pkill -f 'mitosis-src/demo/server.py' 2>/dev/null || true
sleep 0.3
nohup setsid ./venv/bin/python -u "$HOME/mitosis-src/demo/server.py" --port 4747 \
  > "$HOME/mitosis/dashboard.log" 2>&1 < /dev/null &
echo $! > "$HOME/mitosis/dashboard.pid"
sleep 1
echo "started pid $(cat "$HOME/mitosis/dashboard.pid")"
