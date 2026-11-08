#!/bin/sh
# Smoke test: runs the password manager with piped input in an isolated HOME.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="$ROOT/.venv/bin/python"
HOME="$ROOT/tests/.home"
export HOME
rm -rf "$HOME"; mkdir -p "$HOME"

printf 'short\nshort\nlongpass1\nlongpass2\nlongpass1\nlongpass1\nlongpass1\na\nGitHub\nhttps://github.com\nme@x.com\nsecretpw\nline1\nline2\n\na\nGitLab\nhttps://gitlab.com\nme\npw2\n\nall\nGit\n2\nb\ns\n1\ns\nzzz\ns\n\nq\n' | "$P" "$ROOT/pwd_manager.py"
echo "exit=$?"
ls "$HOME/.vault"
echo "plaintext password hits: $(grep -c secretpw "$HOME"/.vault/* | tr '\n' ' ')"
printf 'bad\nbad\nbad\n' | "$P" "$ROOT/pwd_manager.py"; echo "exit=$?"
rm "$HOME/.vault/config.json"; printf 'x\n' | "$P" "$ROOT/pwd_manager.py"; echo "exit=$?"
rm -rf "$HOME"
