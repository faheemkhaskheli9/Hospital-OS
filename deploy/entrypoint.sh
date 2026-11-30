#!/bin/sh
# Applies migrations first when RUN_MIGRATIONS=1 (the web service sets it; one-off commands do not).
set -e
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    python manage.py migrate --noinput
fi
exec "$@"
