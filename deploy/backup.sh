#!/bin/sh
# Daily database dump (docs/OPERATIONS.md "Back up"). Run from the host, in the directory with
# docker-compose.yml, e.g. from cron: 15 2 * * * cd /srv/hospitalos && deploy/backup.sh
# Keeps BACKUP_KEEP_DAYS (default 14) days of dumps locally; copy BACKUP_DIR off the host, encrypted.
set -eu
BACKUP_DIR="${BACKUP_DIR:-./backups}"
KEEP="${BACKUP_KEEP_DAYS:-14}"
mkdir -p "$BACKUP_DIR"
file="$BACKUP_DIR/hospitalos-$(date +%F-%H%M).dump"
docker compose exec -T db sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$file.part"
mv "$file.part" "$file"
find "$BACKUP_DIR" -name 'hospitalos-*.dump' -mtime +"$KEEP" -delete
echo "Backup written: $file"
