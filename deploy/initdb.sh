#!/bin/sh
# Runs once, when the PostgreSQL volume is first created (docker-entrypoint-initdb.d).
# The web app gets its own role that owns the database but is neither superuser nor BYPASSRLS, so
# row-level security applies to it (docs/OPERATIONS.md "Database roles"). POSTGRES_USER stays the
# superuser for backups and restores.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE "$APP_DB_USER" LOGIN PASSWORD '$APP_DB_PASSWORD' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
ALTER DATABASE "$POSTGRES_DB" OWNER TO "$APP_DB_USER";
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c "ALTER SCHEMA public OWNER TO \"$APP_DB_USER\";"
