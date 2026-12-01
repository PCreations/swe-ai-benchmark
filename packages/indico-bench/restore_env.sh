#!/bin/sh
# Restores what a container restart loses: the Docker daemon, the compose services, and the QA host name.
# Usage: sh restore_env.sh   (idempotent)
grep -q indico-qa.test /etc/hosts || echo "172.17.0.1 indico-qa.test" >> /etc/hosts
# The first dockerd start after a container restart often fails ("timeout waiting for containerd"): try twice.
for attempt in 1 2; do
  docker info >/dev/null 2>&1 && break
  rm -f /var/run/docker.pid
  nohup dockerd >/tmp/dockerd.log 2>&1 &
  for i in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
done
cd "$(dirname "$0")" && BENCH_ROOT=/srv/bench docker compose up -d
for i in $(seq 1 30); do psql "postgresql://bench:bench@/postgres?host=/srv/bench/pgsock" -tc "select 1" >/dev/null 2>&1 && break; sleep 2; done
psql "postgresql://bench:bench@/postgres?host=/srv/bench/pgsock" -tc "select 'postgres ok'"
for d in ws cfg home tmp; do ls -A /srv/bench/$d 2>/dev/null | sed "s|^|leftover in /srv/bench/$d: |"; done
