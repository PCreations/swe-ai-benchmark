#!/bin/sh
# Auto-lock, manual lock, erase mode, change-key advisory, integrity guard.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="$ROOT/.venv/bin/python"
M="$ROOT/pwd_manager.py"
HOME="$ROOT/tests/.home_lock"
export HOME
rm -rf "$HOME"; mkdir -p "$HOME"

printf 'longpass1\nlongpass1\nq\n' | "$P" "$M" >/dev/null
echo "--- idle lock at menu, then manual lock"
(printf 'longpass1\n'; sleep 2.5; printf 'bad\nlongpass1\nL\nlongpass1\nq\n') | "$P" "$M" -a 1 | tail -24
echo "--- -k"
"$P" "$M" -k; echo "exit=$?"
echo "--- guard"
mv "$HOME/.vault/config.json" "$HOME/c.json"
printf 'x\n' | "$P" "$M"; echo "exit=$?"
mv "$HOME/c.json" "$HOME/.vault/config.json"
echo "--- erase (maybe, then Enter)"
printf 'maybe\n\n' | "$P" "$M" -e; echo "exit=$?"; ls "$HOME/.vault"
echo "--- erase (y)"
printf 'y\n' | "$P" "$M" -e; echo "exit=$?"; ls "$HOME/.vault"
rm -rf "$HOME"
