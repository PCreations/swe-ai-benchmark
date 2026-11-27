#!/usr/bin/env bash
# Arrete Kafka puis PostgreSQL (symetrique de up.sh). Idempotent. Les donnees
# (cluster PostgreSQL, journaux Kafka sous $BENCH_HOME/run/kafka) sont gardees.
#   --keep-postgres : n'arrete que Kafka.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/env.sh"

pids="$(sf_kafka_pids)"
if [ -n "$pids" ]; then
  sf_log "kafka : arret des pid $(echo $pids)"
  kill -TERM $pids 2>/dev/null || true
  for i in $(seq 1 60); do [ -z "$(sf_kafka_pids)" ] && break; sleep 0.5; done
  if [ -n "$(sf_kafka_pids)" ]; then sf_log "kafka : SIGKILL"; kill -KILL $(sf_kafka_pids) 2>/dev/null || true; sleep 1; fi
else
  sf_log "kafka : aucun processus"
fi
rm -f "$SF_KAFKA_PID"

if [ "${1:-}" != "--keep-postgres" ]; then
  if pg_lsclusters -h | awk -v v="$SF_PG_VERSION" -v c="$SF_PG_CLUSTER" '$1==v && $2==c && $4=="online"{f=1} END{exit !f}'; then
    sf_log "postgresql $SF_PG_VERSION/$SF_PG_CLUSTER : arret"
    pg_ctlcluster "$SF_PG_VERSION" "$SF_PG_CLUSTER" stop -m fast
  else
    sf_log "postgresql : deja arrete"
  fi
fi
sf_log "arrete"
