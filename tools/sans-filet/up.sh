#!/usr/bin/env bash
# Demarre PostgreSQL et Kafka (KRaft, un noeud) pour la porte F-PLATFORM-NET.
# Idempotent : relancable a tout moment, y compris apres un redemarrage du
# conteneur (pidfiles perimes, cluster arrete). N'utilise ni Garage ni Temporal.
# Sortie standard : les `export` a evaluer (`eval "$(tools/sans-filet/up.sh)"`).
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/env.sh"

# ── PostgreSQL ───────────────────────────────────────────────────────────────
command -v pg_ctlcluster >/dev/null || sf_die "pg_ctlcluster absent (paquet postgresql-common)"
if ! pg_lsclusters -h | awk -v v="$SF_PG_VERSION" -v c="$SF_PG_CLUSTER" '$1==v && $2==c && $4=="online"{f=1} END{exit !f}'; then
  sf_log "postgresql $SF_PG_VERSION/$SF_PG_CLUSTER : demarrage"
  pg_ctlcluster "$SF_PG_VERSION" "$SF_PG_CLUSTER" start || true
fi
for i in $(seq 1 60); do
  sf_as_postgres psql -tAqX -c 'select 1' postgres >/dev/null 2>&1 && break
  [ "$i" = 60 ] && sf_die "postgresql ne repond pas (voir /var/log/postgresql/)"
  sleep 0.5
done
# La porte parle a PostgreSQL en superutilisateur par le socket (peer) sous le
# nom de l'utilisateur systeme : ce role doit exister.
if [ "$PGUSER" != postgres ]; then
  sf_as_postgres psql -tAqX -v ON_ERROR_STOP=1 postgres >/dev/null <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$PGUSER') THEN
    CREATE ROLE "$PGUSER" LOGIN SUPERUSER;
  END IF;
END \$\$;
SQL
fi
# max_connections : chaque service candidat tient une session psql, la porte en
# ouvre de breves ; 100 (defaut) suffit a 6 portes paralleles (mesure).
PGVER="$(psql -tAqX -d postgres -c 'show server_version')" || sf_die "psql par le socket $PGHOST en tant que $PGUSER refuse"
PGPORT_EFF="$(psql -tAqX -d postgres -c 'show port')"
sf_log "postgresql $PGVER en marche (socket $PGHOST, port $PGPORT_EFF, superutilisateur $PGUSER)"

# ── Kafka ────────────────────────────────────────────────────────────────────
if [ ! -x "$SF_KAFKA_HOME/bin/kafka-server-start.sh" ]; then
  sf_log "kafka absent : installation par infra/bootstrap/45-kafka.sh (empreinte verifiee contre docs/toolchain.json)"
  bash "$SF_ROOT/infra/bootstrap/45-kafka.sh" >&2
fi
command -v java >/dev/null || sf_die "aucun JRE : Kafka 4.3.2 exige Java 17+"
mkdir -p "$SF_KAFKA_DIR"
if [ ! -f "$SF_KAFKA_CFG" ]; then
  sed "s|^log\.dirs=.*$|log.dirs=$SF_KAFKA_DATA|" "$SF_KAFKA_HOME/config/server.properties" > "$SF_KAFKA_CFG"
  sf_log "configuration kafka fabriquee : $SF_KAFKA_CFG"
fi
if [ ! -f "$SF_KAFKA_DATA/meta.properties" ]; then
  id="$("$SF_KAFKA_HOME/bin/kafka-storage.sh" random-uuid 2>/dev/null | tail -n 1 | tr -d '[:space:]')"
  "$SF_KAFKA_HOME/bin/kafka-storage.sh" format --standalone -t "$id" -c "$SF_KAFKA_CFG" >&2
fi
if [ -z "$(sf_kafka_pids)" ]; then
  sf_port_open "$SF_KAFKA_PORT" && sf_die "le port $SF_KAFKA_PORT est tenu par un autre processus que le Kafka du banc"
  sf_log "kafka : demarrage (journal $SF_KAFKA_LOG)"
  KAFKA_HEAP_OPTS="${KAFKA_HEAP_OPTS:--Xmx1g -Xms256m}" LOG_DIR="$SF_KAFKA_DIR/logs" \
    setsid nohup "$SF_KAFKA_HOME/bin/kafka-server-start.sh" "$SF_KAFKA_CFG" >>"$SF_KAFKA_LOG" 2>&1 </dev/null &
  echo $! > "$SF_KAFKA_PID"
fi
# Pret = le broker repond a une requete de metadonnees, pas seulement un port ouvert.
for i in $(seq 1 120); do
  if sf_port_open "$SF_KAFKA_PORT" && "$SF_KAFKA_HOME/bin/kafka-topics.sh" --bootstrap-server "$KAFKA_BROKERS" --list >/dev/null 2>&1; then break; fi
  [ -z "$(sf_kafka_pids)" ] && sf_die "kafka s'est arrete au demarrage : tail $SF_KAFKA_LOG"
  [ "$i" = 120 ] && sf_die "kafka ne repond pas sur $KAFKA_BROKERS apres 120 s : tail $SF_KAFKA_LOG"
  sleep 1
done
sf_log "kafka 4.3.2 en marche sur $KAFKA_BROKERS (pid $(sf_kafka_pids | tr '\n' ' '))"

cat <<OUT
export PGHOST=$PGHOST
export PGUSER=$PGUSER
export KAFKA_BROKERS=$KAFKA_BROKERS
export BENCH_HOME=$BENCH_HOME
OUT
