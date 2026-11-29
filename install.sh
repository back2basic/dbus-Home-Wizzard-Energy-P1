#!/bin/bash
set -euo pipefail

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}"  )" &> /dev/null && pwd  )
DAEMON_NAME=${SCRIPT_DIR##*/}
SERVICE_LINK="/service/$DAEMON_NAME"

# set permissions for script files
chmod a+x "$SCRIPT_DIR/restart.sh"
chmod 744 "$SCRIPT_DIR/restart.sh"

chmod a+x "$SCRIPT_DIR/uninstall.sh"
chmod 744 "$SCRIPT_DIR/uninstall.sh"

chmod a+x "$SCRIPT_DIR/service/run"
chmod 755 "$SCRIPT_DIR/service/run"

# Register the service idempotently.
if [ -L "$SERVICE_LINK" ]; then
    LINK_TARGET=$(readlink "$SERVICE_LINK")
    if [ "$LINK_TARGET" != "$SCRIPT_DIR/service" ]; then
        echo "Service link already points somewhere else: $SERVICE_LINK -> $LINK_TARGET" >&2
        exit 1
    fi
elif [ -e "$SERVICE_LINK" ]; then
    echo "Service path already exists and is not a symlink: $SERVICE_LINK" >&2
    exit 1
else
    ln -s "$SCRIPT_DIR/service" "$SERVICE_LINK"
fi



# add install-script to rc.local to be ready for firmware update
filename=/data/rc.local
if [ ! -f "$filename" ]
then
    touch "$filename"
    chmod 755 "$filename"
    echo "#!/bin/bash" >> "$filename"
    echo >> "$filename"
fi

grep -qxF "$SCRIPT_DIR/install.sh" "$filename" || echo "$SCRIPT_DIR/install.sh" >> "$filename"
