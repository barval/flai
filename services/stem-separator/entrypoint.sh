#!/bin/sh
# The weights live in a bind-mounted host directory, which Docker creates as
# root. Hand the directory itself to the service user (not its contents: the
# cache subdirectories are created by that user afterwards) and drop privileges.
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${TORCH_HOME:-/models}"
    chown stems:stems "${TORCH_HOME:-/models}" 2>/dev/null || true
    exec setpriv --reuid=stems --regid=stems --clear-groups python /app/app.py
fi

exec python /app/app.py
