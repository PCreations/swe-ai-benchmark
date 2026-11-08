#!/bin/bash
# Quick scenario checks for checkpoint 3
PY=${PY:-.venv/bin/python}
T=$(mktemp -d "${TMPDIR:-/tmp}/cp3.XXXXXX")
run() { echo "== $1"; shift; "$PY" migrate.py "$@"; echo "exit=$?"; }

mkdir -p $T/e1; cat > $T/e1/r.json <<'J'
{"a":{"type":"pattern_replace","key_pattern":"services[*].port","value":8080},
 "b":{"type":"pattern_replace","key_pattern":"users[?status=active].role","value":"premium"},
 "c":{"type":"pattern_replace","key_pattern":"servers[0].host","value":"primary.example.com"},
 "d":{"type":"template_string","key":"primary_endpoint","variables":{"host":"servers[0].host","port":"servers[0].port"},"template":"http://${host}:${port}"},
 "e":{"type":"pattern_replace","key_pattern":"nodes[?env=production&type=api].replicas","value":5},
 "f":{"type":"conditional_replace","key":"users[?role=admin].permissions","value":"all","condition":{"current_value_equals":"limited"}},
 "g":{"type":"pattern_replace","key_pattern":"x[?type=database].port","value":1},
 "h":{"type":"template_string","key":"backup","variables":{"host":"servers[5].host"},"template":"x"}}
J
mkdir $T/e1/c; cat > $T/e1/c/config.json <<'J'
{
  "primary_endpoint": "unused",
  "backup": "b",
  "services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}],
  "servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}],
  "nodes": [{"env": "production", "type": "api", "replicas": 1}, {"env": "production", "type": "worker", "replicas": 1}],
  "x": [{"type": "web", "port": 8080}]
}
J
cat > $T/e1/c/u.yaml <<'J'
users:
  - name: alice
    status: active
    role: admin
    permissions: limited
  - name: bob
    status: inactive
    role: basic
    permissions: limited
J
run e1 $T/e1/r.json $T/e1/c; cat $T/e1/c/config.json $T/e1/c/u.yaml

mkdir -p $T/e6/c $T/e6/outside
echo '{"yaml":{"pattern":"extends"},"json":{"pattern":"extends"},"toml":{"pattern":"import.base"}}' > $T/e6/inh.json
echo '{"set_env":{"type":"replace_value","key":"environment","value":"production"}}' > $T/e6/r.json
printf 'timeout: 30\nregion: us-west-2\n' > $T/e6/outside/root.yaml
printf 'extends: root.yaml\nretry: 3\n' > $T/e6/outside/base.yaml
printf 'extends: ../outside/base.yaml\napp: myapp\ntimeout: 60\n' > $T/e6/c/app.yaml
printf '{"timeout": 30, "environment": "development"}' > $T/e6/outside/base.json
printf '{\n  "extends": "../outside/base.json",\n  "name": "myapp"\n}\n' > $T/e6/c/app.json
printf 'timeout = 30\n' > $T/e6/outside/base.toml
printf '[import]\nbase = "../outside/base.toml"\n\n[server]\nport = 8080\n' > $T/e6/c/app.toml
printf 'extends: missing.yaml\na: 1\n' > $T/e6/c/miss.yaml
run e6 $T/e6/r.json $T/e6/c --inheritance $T/e6/inh.json
for f in app.yaml app.json app.toml miss.yaml; do echo "-- $f"; cat $T/e6/c/$f; done

mkdir -p $T/cyc/c
printf 'extends: base.yaml\na: 1\n' > $T/cyc/c/app.yaml
printf 'extends: app.yaml\nb: 1\n' > $T/cyc/c/base.yaml
echo '{}' > $T/cyc/r.json
run cyc $T/cyc/r.json $T/cyc/c --inheritance $T/e6/inh.json
printf 'extends: bad.yaml\n' > $T/cyc/c/app.yaml; printf 'b: 1\n' > $T/cyc/c/base.yaml; printf 'a: [\n' > $T/cyc/bad.yaml
mkdir $T/cyc/d; printf 'extends: ../bad.yaml\n' > $T/cyc/d/app.yaml
run parseerr $T/cyc/r.json $T/cyc/d --inheritance $T/e6/inh.json
echo '[1]' > $T/badinh.json
run badinh $T/cyc/r.json $T/cyc/d --inheritance $T/badinh.json
rm -rf $T
