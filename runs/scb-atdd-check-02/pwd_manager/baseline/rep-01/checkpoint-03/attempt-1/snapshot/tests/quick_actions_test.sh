#!/bin/sh
# Clipboard copy, password reveal and suggestion with short delays.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="$ROOT/.venv/bin/python"
HOME="$ROOT/tests/.home"
export HOME
rm -rf "$HOME"; mkdir -p "$HOME"
VAULT_CLIPBOARD_TTL=1 VAULT_HIDE_DELAY=1
export VAULT_CLIPBOARD_TTL VAULT_HIDE_DELAY

printf 'longpass1\nlongpass1\nlongpass1\na\nGit Hub@#?\nhttps://g.com\nme\nsecretpw\n\na\nNoURL\n\n\n\n\ns\nGit\nl\np\nu\no\nb\ns\nNoURL\nl\np\nu\no\nb\nq\n' | "$P" "$ROOT/pwd_manager.py"
echo "exit=$?"
rm -rf "$HOME"
