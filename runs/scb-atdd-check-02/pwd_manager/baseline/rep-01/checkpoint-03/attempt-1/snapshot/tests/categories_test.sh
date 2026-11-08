#!/bin/sh
# Exercises categories, edit and delete flows with piped input in an isolated HOME.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="$ROOT/.venv/bin/python"
HOME="$ROOT/tests/.home2"
export HOME
rm -rf "$HOME"; mkdir -p "$HOME"

printf 'longpass1\nlongpass1\nlongpass1\ncat\na\nWork\na\nHome\nr\n2\nPersonal\nd\n2\nx\nn\nd\n2\ny\nb\na\n1\nGH\nu\nl\npw\nn1\n\ncat\nd\n1\nb\nall\nGH\nd\nn\ne\no\nnew note\n\nd\ny\ncat\nb\nq\n' | "$P" "$ROOT/pwd_manager.py"
echo "exit=$?"
rm -rf "$HOME"
