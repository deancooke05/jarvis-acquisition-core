#!/bin/sh
set -eu

if [ ! -f /app/config/profiles/seed_profiles.yaml ]; then
    cp -R /app/defaults/profiles/. /app/config/profiles/
fi

if [ ! -f /app/config/knowledge/hardware.yaml ]; then
    cp -R /app/defaults/knowledge/. /app/config/knowledge/
fi

exec "$@"
