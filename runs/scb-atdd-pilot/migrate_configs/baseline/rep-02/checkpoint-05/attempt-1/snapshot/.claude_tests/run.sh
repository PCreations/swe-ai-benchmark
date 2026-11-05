#!/bin/bash
# Ad-hoc checks for checkpoint 3 examples.
PY=/Users/pierrec/scb-atdd-work/scb-atdd-pilot/active/.venv/bin/python
M=/Users/pierrec/scb-atdd-work/scb-atdd-pilot/active/migrate.py
W=$(mktemp -d "$TMPDIR/ck3.XXXXXX")
cd "$W" || exit 1

echo "== ex2"
mkdir e2 && cat > e2/config.yaml <<'EOF'
users:
  - name: alice
    status: active
    role: basic
  - name: bob
    status: inactive
    role: basic
EOF
echo '{"p":{"type":"pattern_replace","key_pattern":"users[?status=active].role","value":"premium"}}' > r2.json
$PY $M r2.json e2; cat e2/config.yaml

echo "== ex4/5/11/12"
mkdir e5 && cat > e5/config.json <<'EOF'
{
  "primary_endpoint": "unused",
  "backup": "x",
  "servers": [{"host": "api.example.com", "port": 8080}],
  "services": [
    {"name": "api", "env": "production", "type": "api", "replicas": 1},
    {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
    {"name": "api", "env": "staging", "type": "api", "replicas": 1}
  ]
}
EOF
cat > r5.json <<'EOF'
{"a":{"type":"pattern_replace","key_pattern":"services[?env=production&type=api].replicas","value":5},
 "b":{"type":"template_string","key":"primary_endpoint","variables":{"host":"servers[0].host","port":"servers[0].port"},"template":"http://${host}:${port}"},
 "c":{"type":"template_string","key":"backup","variables":{"host":"servers[5].host"},"template":"${host}"},
 "d":{"type":"pattern_replace","key_pattern":"services[?type=database].replicas","value":9},
 "e":{"type":"conditional_replace","key":"services[*].name","value":"API","condition":{"current_value_equals":"api"}}}
EOF
$PY $M r5.json e5; cat e5/config.json

echo "== ex8/9"
mkdir e9 && printf 'timeout = 30\n' > e9/base.toml && printf '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n' > e9/app.toml
printf 'timeout: 30\nregion: us-west-2\n' > e9/root.yaml
printf 'extends: root.yaml\nretry: 3\n' > e9/base.yaml
printf 'extends: base.yaml\napp: myapp\ntimeout: 60\n' > e9/app.yaml
echo '{"toml":{"pattern":"import.base"},"yaml":{"pattern":"extends"},"json":{"pattern":"extends"}}' > inh.json
echo '{}' > r0.json
$PY $M r0.json e9 --inheritance inh.json
for f in e9/*; do echo "--- $f"; cat "$f"; done

echo "== ex10"
mkdir e10
echo '{"services":[{"name":"api","enabled":true,"host":"localhost"},{"name":"worker","enabled":false,"host":"localhost"}]}' > e10/base.json
printf '{\n  "extends": "base.json",\n  "app": "myapp"\n}\n' > e10/app.json
echo '{"u":{"type":"pattern_replace","key_pattern":"services[?enabled=true].host","value":"prod.example.com"}}' > r10.json
$PY $M r10.json e10 --inheritance inh.json; cat e10/app.json

echo "== circular"
mkdir c && printf 'extends: base.yaml\na: 1\n' > c/app.yaml && printf 'extends: app.yaml\nb: 1\n' > c/base.yaml
$PY $M r0.json c --inheritance inh.json; echo "exit $?"
echo "== invalid inh"
echo 'nope' > bad.json; $PY $M r0.json c --inheritance bad.json; echo "exit $?"
echo "== missing parent"
mkdir m && printf 'extends: missing.yaml\na: 1\n' > m/app.yaml
$PY $M r0.json m --inheritance inh.json; echo "exit $?"; cat m/app.yaml
echo "== bad parent"
mkdir bp && printf 'extends: ../broken.yaml\na: 1\n' > bp/app.yaml && printf 'a: [\n' > broken.yaml
$PY $M r0.json bp --inheritance inh.json; echo "exit $?"
