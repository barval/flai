#!/bin/sh
# The weights live in a bind-mounted host directory, which Docker creates as
# root. Hand the directory itself to the service user (not its contents: the
# cache subdirectories are created by that user afterwards) and drop privileges.
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${VOICE_ISOLATOR_MODELS:-/models}"
    chown isolator:isolator "${VOICE_ISOLATOR_MODELS:-/models}" 2>/dev/null || true
    exec setpriv --reuid=isolator --regid=isolator --clear-groups python /app/app.py
fi

exec python /app/app.py
