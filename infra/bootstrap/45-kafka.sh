#!/usr/bin/env bash
# Apache Kafka 4.3.2 (Apache-2.0) — ADR-027, broker du scenario F-PLATFORM-NET.
# Mode KRaft, un seul noeud : aucun ZooKeeper, aucun demon Docker. Retenu a la
# place de Redpanda, introuvable depuis le banc. Exige un JRE 17+.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; . "$DIR/lib.sh"
URL="$(node -e "console.log(require('$LOCK').artifacts.kafka.url)")"
tofu_fetch kafka "$URL" "$BENCH_HOME/opt/kafka.tgz" "${1:-0}"
tar -xzf "$BENCH_HOME/opt/kafka.tgz" -C "$BENCH_HOME/opt"
command -v java >/dev/null || die "aucun JRE (java) : Kafka 4.3.2 exige Java 17+"
[ -x "$BENCH_HOME/opt/kafka_2.13-4.3.2/bin/kafka-server-start.sh" ] && log "kafka 4.3.2 pret sous $BENCH_HOME/opt"
