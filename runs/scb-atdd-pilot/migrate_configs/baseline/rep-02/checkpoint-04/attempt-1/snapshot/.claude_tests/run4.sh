#!/bin/bash
PY=/Users/pierrec/scb-atdd-work/scb-atdd-pilot/active/.venv/bin/python
M=/Users/pierrec/scb-atdd-work/scb-atdd-pilot/active/migrate.py
W=$(mktemp -d "$TMPDIR/ck4.XXXXXX"); cd "$W" || exit 1
show(){ (cd $1 && find . -type f | sort | while read f; do echo "--- $f"; cat "$f"; done); }
echo '{"yaml":{"pattern":"extends"}}' > inh.json
echo "== ex1"; mkdir -p e1/services/api e1/services/worker; echo 'a: 1' > e1/services/api/config.yaml; echo 'a: 2' > e1/services/worker/config.yaml
echo '{"f":{"type":"path_rename","scope":"file","path_pattern":"services/$name/config.yaml","new_path":"configs/$name.yaml"}}' > r1.json
$PY $M r1.json e1; find e1
echo "== ex2"; mkdir -p e2/services/api e2/services/worker
printf 'service:\n  name: api-gateway\n  port: 8080\n' > e2/services/api/config.yaml
printf 'service:\n  name: background-worker\n' > e2/services/worker/config.yaml
echo '{"n":{"type":"content_rename","scope":"file","file_pattern":"services/*/config.yaml","variables":{"svc":"service.name"},"new_path":"${svc}.yaml"}}' > r2.json
$PY $M r2.json e2; find e2
echo "== ex3"; mkdir -p e3/environments/staging e3/environments/production
for e in staging production; do for f in app db; do echo "x: 1" > e3/environments/$e/$f.yaml; done; done
echo '{"c":{"type":"relocate_files","scope":"file","source_pattern":"environments/$env/*.yaml","destination":"configs/${env}/"}}' > r3.json
$PY $M r3.json e3; find e3
echo "== ex4"; mkdir -p e4/temp; printf 'app: myapp\nenvironment: development\n' > e4/temp/app.yaml
echo '{"set_production":{"type":"replace_value","key":"environment","value":"production"},"rename_configs":{"type":"path_rename","scope":"file","path_pattern":"temp/*.yaml","new_path":"configs/*.yaml"}}' > r4.json
$PY $M r4.json e4; show e4
echo "== ex5"; mkdir e5; printf 'timeout: 30\nregion: us-west-2\n' > e5/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > e5/app.yaml
cp -r e5 e5b
echo '{"m":{"type":"relocate_files","scope":"file","source_pattern":"base.yaml","destination":"common/"}}' > r5.json
$PY $M r5.json e5 --inheritance inh.json; show e5
echo "-- no inh"; $PY $M r5.json e5b; show e5b
echo "== ex6"; mkdir e6; printf 'service:\n  name: api\nenvironment: staging\nport: 8080\n' > e6/config.yaml
echo '{"d":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"svc":"service.name","env":"environment"},"new_path":"${svc}.${env}.yaml"}}' > r6.json
$PY $M r6.json e6; find e6
echo "== ex7"; mkdir -p e7/services/api/deploy e7/services/worker/deploy
for s in api worker; do for e in staging production; do echo "x: 1" > e7/services/$s/deploy/$e.yaml; done; done
echo '{"f":{"type":"path_rename","scope":"file","path_pattern":"services/*/deploy/$env.yaml","new_path":"deployments/${env}.yaml"}}' > r7.json
$PY $M r7.json e7; echo "exit $?"; find e7 | wc -l
echo "== ex8"; mkdir -p e8/services
printf 'service:\n  name: api\naws:\n  region: us-west-2\n' > e8/services/app.yaml
printf 'service:\n  name: worker\naws:\n  region: eu-west-1\n' > e8/services/worker.yaml
echo '{"o":{"type":"content_rename","scope":"file","file_pattern":"services/*.yaml","variables":{"region":"aws.region","name":"service.name"},"new_path":"${region}/${name}.yaml"}}' > r8.json
$PY $M r8.json e8; find e8
echo "== ex9"; mkdir e9; printf 'timeout: 30\n' > e9/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > e9/app.yaml
echo '{"add_environment":{"type":"merge_data","data":{"environment":"production"}},"move_to_deploy":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"env":"environment"},"new_path":"deploy/${env}.yaml"}}' > r9.json
$PY $M r9.json e9 --inheritance inh.json; show e9
echo "== badglob"; echo '{"rename_services":{"type":"content_rename","scope":"file","file_pattern":"*.{yaml","variables":{},"new_path":"x.yaml"}}' > rb.json
$PY $M rb.json e9; echo "exit $?"
echo "== referencing+referenced move"; mkdir e10; printf 'a: 1\n' > e10/base.yaml; printf 'extends: base.yaml\n' > e10/app.yaml
echo '{"a":{"type":"relocate_files","scope":"file","source_pattern":"*.yaml","destination":"x/y/"}}' > r10.json
$PY $M r10.json e10 --inheritance inh.json; show e10
