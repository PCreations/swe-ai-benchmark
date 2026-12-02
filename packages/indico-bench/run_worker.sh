#!/bin/sh
# Starts one worker of a parallel batch: sh run_worker.sh <list prefix> <worker> <workers>
prefix=$1; i=$2; n=$3
cd "$(dirname "$0")"
deny=/srv/bench/ws:/srv/bench/cfg:/srv/bench/home:/srv/bench/tmp:/srv/qa
for j in $(seq 1 "$n"); do [ "$j" = "$i" ] || deny=$deny:/srv/bw$j:/srv/qw$j; done
BENCH_ROOT=/srv/bw$i BENCH_QA_ROOT=/srv/qw$i BENCH_PORT=$((18080 + 10 * i)) BENCH_DENY=$deny \
  nohup python3 -m bench.runner2 batch runs/$prefix-w$i.json >> /home/user/bench-data/$prefix-w$i.log 2>&1 &
