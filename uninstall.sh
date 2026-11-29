#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DAEMON_NAME=${SCRIPT_DIR##*/}
SERVICE_PATH="/service/$DAEMON_NAME"

if [ -e "$SERVICE_PATH" ] || [ -L "$SERVICE_PATH" ]; then
    if [ ! -L "$SERVICE_PATH" ]; then
        echo "Service path is not a symlink; refusing to remove it: $SERVICE_PATH" >&2
        exit 1
    fi
    LINK_TARGET=$(readlink "$SERVICE_PATH")
    if [ "$LINK_TARGET" != "$SCRIPT_DIR/service" ]; then
        echo "Service link points somewhere else; refusing to remove it: $SERVICE_PATH -> $LINK_TARGET" >&2
        exit 1
    fi
    if ! command -v svc >/dev/null 2>&1; then
        echo "Venus OS service command 'svc' was not found; leaving service installed" >&2
        exit 1
    fi
    svc -dx "$SERVICE_PATH"
    rm -f "$SERVICE_PATH"
fi

RC_LOCAL=/data/rc.local
INSTALL_LINE="$SCRIPT_DIR/install.sh"
if [ -f "$RC_LOCAL" ] && grep -Fqx "$INSTALL_LINE" "$RC_LOCAL"; then
    TEMP_FILE=$(mktemp "$RC_LOCAL.XXXXXX")
    grep -Fvx "$INSTALL_LINE" "$RC_LOCAL" > "$TEMP_FILE" || true
    chmod 755 "$TEMP_FILE"
    mv "$TEMP_FILE" "$RC_LOCAL"
fi

echo "Uninstalled $DAEMON_NAME"
