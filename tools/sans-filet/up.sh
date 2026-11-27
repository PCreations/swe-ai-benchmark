#!/usr/bin/env bash
# Starts PostgreSQL and Kafka (KRaft, single node) for the F-PLATFORM-NET gate.
# Idempotent: can be re-run at any time, including after a container restart
# (stale pidfiles, stopped cluster). Uses neither Garage nor Temporal.
# Stdout: the `export` lines to evaluate (`eval "$(tools/sans-filet/up.sh)"`).
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/env.sh"

# ── PostgreSQL ───────────────────────────────────────────────────────────────
command -v pg_ctlcluster >/dev/null || sf_die "pg_ctlcluster not found (package postgresql-common)"
if ! pg_lsclusters -h | awk -v v="$SF_PG_VERSION" -v c="$SF_PG_CLUSTER" '$1==v && $2==c && $4=="online"{f=1} END{exit !f}'; then
  sf_log "postgresql $SF_PG_VERSION/$SF_PG_CLUSTER: starting"
  pg_ctlcluster "$SF_PG_VERSION" "$SF_PG_CLUSTER" start || true
fi
for i in $(seq 1 60); do
  sf_as_postgres psql -tAqX -c 'select 1' postgres >/dev/null 2>&1 && break
  [ "$i" = 60 ] && sf_die "postgresql does not answer (see /var/log/postgresql/)"
  sleep 0.5
done
# The gate talks to PostgreSQL as a superuser over the unix socket (peer auth)
# under the name of the system user: that role must exist.
if [ "$PGUSER" != postgres ]; then
  sf_as_postgres psql -tAqX -v ON_ERROR_STOP=1 postgres >/dev/null <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$PGUSER') THEN
    CREATE ROLE "$PGUSER" LOGIN SUPERUSER;
  END IF;
END \$\$;
SQL
fi
PGVER="$(psql -tAqX -d postgres -c 'show server_version')" || sf_die "psql over socket $PGHOST as $PGUSER was refused"
PGPORT_EFF="$(psql -tAqX -d postgres -c 'show port')"
sf_log "postgresql $PGVER is up (socket $PGHOST, port $PGPORT_EFF, superuser $PGUSER)"

# ── Kafka ────────────────────────────────────────────────────────────────────
if [ ! -x "$SF_KAFKA_HOME/bin/kafka-server-start.sh" ]; then
  sf_log "kafka missing: installing with infra/bootstrap/45-kafka.sh (checksum verified against docs/toolchain.json)"
  bash "$SF_ROOT/infra/bootstrap/45-kafka.sh" >&2
fi
command -v java >/dev/null || sf_die "no JRE: Kafka 4.3.2 requires Java 17+"
mkdir -p "$SF_KAFKA_DIR"
if [ ! -f "$SF_KAFKA_CFG" ]; then
  sed "s|^log\.dirs=.*$|log.dirs=$SF_KAFKA_DATA|" "$SF_KAFKA_HOME/config/server.properties" > "$SF_KAFKA_CFG"
  sf_log "kafka configuration written: $SF_KAFKA_CFG"
fi
if [ ! -f "$SF_KAFKA_DATA/meta.properties" ]; then
  id="$("$SF_KAFKA_HOME/bin/kafka-storage.sh" random-uuid 2>/dev/null | tail -n 1 | tr -d '[:space:]')"
  "$SF_KAFKA_HOME/bin/kafka-storage.sh" format --standalone -t "$id" -c "$SF_KAFKA_CFG" >&2
fi
if [ -z "$(sf_kafka_pids)" ]; then
  sf_port_open "$SF_KAFKA_PORT" && sf_die "port $SF_KAFKA_PORT is held by a process that is not the bench Kafka"
  sf_log "kafka: starting (log $SF_KAFKA_LOG)"
  KAFKA_HEAP_OPTS="${KAFKA_HEAP_OPTS:--Xmx1g -Xms256m}" LOG_DIR="$SF_KAFKA_DIR/logs" \
    setsid nohup "$SF_KAFKA_HOME/bin/kafka-server-start.sh" "$SF_KAFKA_CFG" >>"$SF_KAFKA_LOG" 2>&1 </dev/null &
  echo $! > "$SF_KAFKA_PID"
fi
# Ready = the broker answers a metadata request, not merely an open port.
for i in $(seq 1 120); do
  if sf_port_open "$SF_KAFKA_PORT" && "$SF_KAFKA_HOME/bin/kafka-topics.sh" --bootstrap-server "$KAFKA_BROKERS" --list >/dev/null 2>&1; then break; fi
  [ -z "$(sf_kafka_pids)" ] && sf_die "kafka exited during startup: tail $SF_KAFKA_LOG"
  [ "$i" = 120 ] && sf_die "kafka does not answer on $KAFKA_BROKERS after 120 s: tail $SF_KAFKA_LOG"
  sleep 1
done
sf_log "kafka 4.3.2 is up on $KAFKA_BROKERS (pid $(sf_kafka_pids | tr '\n' ' '))"

cat <<OUT
export PGHOST=$PGHOST
export PGUSER=$PGUSER
export KAFKA_BROKERS=$KAFKA_BROKERS
export BENCH_HOME=$BENCH_HOME
OUT
