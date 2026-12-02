#!/bin/sh
# Runs worker lists in parallel: sh run_parallel.sh <list prefix> <workers>   (lists: runs/<prefix>-w<i>.json)
# Each worker has its own roots (/srv/bw<i>, /srv/qw<i>) and port; its sessions cannot read the other workers' roots.
prefix=$1; n=$2
cd "$(dirname "$0")"
for i in $(seq 1 "$n"); do
  mkdir -p /srv/bw$i/ws /srv/bw$i/cfg /srv/bw$i/home /srv/bw$i/tmp /srv/qw$i/ws /srv/qw$i/cfg /srv/qw$i/home /srv/qw$i/tmp
  deny=/srv/bench/ws:/srv/bench/cfg:/srv/bench/home:/srv/bench/tmp:/srv/qa
  for j in $(seq 1 "$n"); do [ "$j" = "$i" ] || deny=$deny:/srv/bw$j:/srv/qw$j; done
  BENCH_ROOT=/srv/bw$i BENCH_QA_ROOT=/srv/qw$i BENCH_PORT=$((18080 + 10 * i)) BENCH_DENY=$deny \
    nohup python3 -m bench.runner2 batch runs/$prefix-w$i.json >> /home/user/bench-data/$prefix-w$i.log 2>&1 &
done
