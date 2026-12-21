#!/bin/sh
# Run the external stock-sync watcher from trujillo-server (Hetzner).
set -eu
WATCH_DIR="/home/emilio/depotru-watch"
export DEPOTRU_WATCH_ENV_FILE="${WATCH_DIR}/alerts.env"
export DEPOTRU_WATCH_STATE_FILE="${WATCH_DIR}/state.json"
export DEPOTRU_WATCH_SSH_KEY="/home/emilio/.ssh/depotru-external-watch"
export DEPOTRU_WATCH_KNOWN_HOSTS="/home/emilio/.ssh/known_hosts"
export DEPOTRU_WATCH_SSH_TARGET="root@100.73.243.43"
export DEPOTRU_WATCH_SSH_PORT="2222"
exec /usr/bin/python3 "${WATCH_DIR}/sync_watch_external.py" "$@"
