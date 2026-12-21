#!/bin/sh
# The model cache lives in a bind-mounted host directory, which Docker creates
# as root. Hand the directory to the service user and drop privileges.
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${HF_HOME:-/models}"
    chown docling:docling "${HF_HOME:-/models}" 2>/dev/null || true
    exec setpriv --reuid=docling --regid=docling --clear-groups "$@"
fi

exec "$@"
