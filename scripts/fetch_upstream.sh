#!/usr/bin/env bash
# Clone the pinned upstream repositories into ./upstream at the commits recorded
# in configs/upstream.lock.yaml. Idempotent; never modifies upstream content.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/configs/upstream.lock.yaml"
DEST="$ROOT/upstream"
mkdir -p "$DEST"

read_field() {  # read_field <section> <key>
  awk -v sec="$1:" -v key="$2:" '
    $1 == sec {in_sec=1; next}
    /^[^ #]/ {in_sec=0}
    in_sec && $1 == key {print $2; exit}
  ' "$LOCK"
}

for section in runner problems; do
  name="$(read_field "$section" name)"
  url="$(read_field "$section" url)"
  commit="$(read_field "$section" commit)"
  target="$DEST/$name"
  if [ ! -d "$target/.git" ]; then
    git clone --quiet "$url" "$target"
  fi
  git -C "$target" fetch --quiet origin
  git -C "$target" -c advice.detachedHead=false checkout --quiet "$commit"
  echo "$name pinned at $(git -C "$target" rev-parse HEAD)"
done
