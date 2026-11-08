#!/bin/sh
# Exercises CLI flags, custom paths and JSON import/export.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="$ROOT/.venv/bin/python"
HOME="$ROOT/tests/.home3"; export HOME
rm -rf "$HOME"; mkdir -p "$HOME"
M="$ROOT/pwd_manager.py"
printf 'longpass1\nlongpass1\nlongpass1\nq\n' | "$P" "$M" -t 3 -p -2 -a 100; echo "exit=$?"
grep -A4 settings "$HOME/.vault/config.json"
cat > "$HOME/in.json" <<'J'
[{"name":"A","url":"u","login":"l","password":"p1","notes":"n\nm","category":"Work"},
 {"name":"B","url":"","login":"","password":"p2","notes":"","category":""},
 {"name":"C","category":"Work"}]
J
printf 'longpass1\nx\n\n' | "$P" "$M" -i "$HOME/in.json"; echo "exit=$?"
printf 'longpass1\ny\n' | "$P" "$M" -i "$HOME/in.json"; echo "exit=$?"
printf 'longpass1\n' | "$P" "$M" -x "$HOME/out/o.json"; echo "exit=$?"
cat "$HOME/out/o.json"
echo '[1]' > "$HOME/bad.json"
printf 'longpass1\n' | "$P" "$M" -i "$HOME/bad.json"; echo "exit=$?"
printf 'longpass1\n' | "$P" "$M" -i "$HOME/nope.json"; echo "exit=$?"
echo '[' > "$HOME/bad2.json"
printf 'longpass1\n' | "$P" "$M" -i "$HOME/bad2.json"; echo "exit=$?"
"$P" "$M" -x o.csv -f csv; echo "exit=$?"
# auto-lock: idle longer than 1s re-prompts for the master key
(printf 'longpass1\n'; sleep 2; printf 'all\nlongpass1\nq\n') | "$P" "$M" -a 1 | tail -6
printf 'longpass1\nlongpass1\nlongpass1\nq\n' | "$P" "$M" -v "$HOME/a/b/v.enc"; echo "exit=$?"
ls "$HOME/a/b" "$HOME/.vault"
rm -rf "$HOME"
