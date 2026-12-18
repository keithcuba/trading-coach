#!/usr/bin/env bash
# Throwaway Postgres 16 cluster for tests. Never use for real data.
#
#   scripts/test-db.sh start <dbname>   # start cluster (if needed), recreate <dbname>, print its URL
#   scripts/test-db.sh stop             # stop the cluster and delete its data dir
#
# Env: PG_BIN (default /usr/lib/postgresql/16/bin), TEST_PG_DIR (default /tmp/tc-web-pg),
#      TEST_PG_PORT (default 54329).
set -euo pipefail

PG_BIN="${PG_BIN:-/usr/lib/postgresql/16/bin}"
DIR="${TEST_PG_DIR:-/tmp/tc-web-pg}"
PORT="${TEST_PG_PORT:-54329}"
DATA="$DIR/data"

# Postgres refuses to run as root; drop to the postgres user when we are root.
as_pg() {
  if [ "$(id -u)" = "0" ]; then runuser -u postgres -- "$@"; else "$@"; fi
}

cmd="${1:-}"
case "$cmd" in
  start)
    db="${2:?usage: test-db.sh start <dbname>}"
    if [ ! -f "$DATA/PG_VERSION" ]; then
      mkdir -p "$DIR"
      [ "$(id -u)" = "0" ] && chown postgres "$DIR"
      as_pg "$PG_BIN/initdb" -D "$DATA" -U postgres -A trust --no-sync -E UTF8 >/dev/null
    fi
    if ! as_pg "$PG_BIN/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
      as_pg "$PG_BIN/pg_ctl" -D "$DATA" -l "$DIR/log" -w \
        -o "-p $PORT -k $DIR -c listen_addresses=127.0.0.1 -c fsync=off" start >/dev/null
    fi
    psql_() { PGOPTIONS="-c client_min_messages=warning" "$PG_BIN/psql" -h 127.0.0.1 -p "$PORT" -U postgres -v ON_ERROR_STOP=1 -q "$@"; }
    psql_ -d postgres -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" -c "CREATE DATABASE \"$db\""
    echo "postgres://postgres@127.0.0.1:$PORT/$db"
    ;;
  stop)
    if [ -f "$DATA/PG_VERSION" ]; then
      as_pg "$PG_BIN/pg_ctl" -D "$DATA" -m fast stop >/dev/null 2>&1 || true
    fi
    rm -rf "$DIR"
    ;;
  *)
    echo "usage: test-db.sh start <dbname> | stop" >&2
    exit 2
    ;;
esac
