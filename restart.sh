#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DAEMON_NAME=${SCRIPT_DIR##*/}
SERVICE_PATH="/service/$DAEMON_NAME"

if [ ! -e "$SERVICE_PATH" ] && [ ! -L "$SERVICE_PATH" ]; then
    echo "Service is not installed: $SERVICE_PATH" >&2
    exit 1
fi

if ! command -v svc >/dev/null 2>&1; then
    echo "Venus OS service command 'svc' was not found" >&2
    exit 1
fi

exec svc -t "$SERVICE_PATH"
