# Shared variables for up.sh / down.sh (source this file).
SF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SF_ROOT="$(cd "$SF_DIR/../.." && pwd)"
export BENCH_HOME="${BENCH_HOME:-$SF_ROOT/.bench/home}"
# Same paths as tools/svc.mjs: a Kafka started here is adopted by `bench svc`.
SF_KAFKA_HOME="$BENCH_HOME/opt/kafka_2.13-4.3.2"
SF_KAFKA_DIR="$BENCH_HOME/run/kafka"
SF_KAFKA_CFG="$SF_KAFKA_DIR/server.properties"
SF_KAFKA_DATA="$SF_KAFKA_DIR/data"
SF_KAFKA_PID="$BENCH_HOME/run/kafka.pid"
SF_KAFKA_LOG="$BENCH_HOME/run/kafka.log"
SF_PG_VERSION="${SF_PG_VERSION:-16}"
SF_PG_CLUSTER="${SF_PG_CLUSTER:-main}"
export PGHOST="${PGHOST:-/var/run/postgresql}"
export PGUSER="${PGUSER:-$(id -un)}"
export KAFKA_BROKERS="${KAFKA_BROKERS:-127.0.0.1:9092}"
SF_KAFKA_PORT="${KAFKA_BROKERS##*:}"

sf_log() { printf '[sans-filet] %s\n' "$*" >&2; }
sf_die() { printf '[sans-filet] FAILED: %s\n' "$*" >&2; exit 1; }
sf_port_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
sf_kafka_pids() { pgrep -f "kafka\.Kafka .*$SF_KAFKA_CFG" 2>/dev/null || true; }
# Runs a command as the `postgres` system user (PGUSER must not leak into it).
sf_as_postgres() { if [ "$(id -un)" = postgres ]; then PGUSER=postgres "$@"; else su postgres -c "PGUSER=postgres $(printf '%q ' "$@")"; fi; }
