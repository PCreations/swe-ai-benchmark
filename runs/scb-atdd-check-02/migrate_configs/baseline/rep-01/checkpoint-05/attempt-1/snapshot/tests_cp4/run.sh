#!/bin/bash
# Scenario checks for checkpoint 4 (spec examples)
PY=${PY:-.venv/bin/python}
T=$(mktemp -d "${TMPDIR:-/tmp}/cp4.XXXXXX")
run() { echo "== $1"; shift; "$PY" migrate.py "$@"; echo "exit=$?"; }
tree() { (cd "$1" && find . -type f | sort); }
INH=$T/inh.json; echo '{"yaml":{"pattern":"extends"}}' > $INH

mkdir -p $T/e1/c/services/{api,worker}; echo 'a: 1' > $T/e1/c/services/api/config.yaml; echo 'a: 2' > $T/e1/c/services/worker/config.yaml
echo '{"f":{"type":"path_rename","scope":"file","path_pattern":"services/$name/config.yaml","new_path":"configs/$name.yaml"}}' > $T/e1/r.json
run e1 $T/e1/r.json $T/e1/c; tree $T/e1/c; ls $T/e1/c

mkdir -p $T/e2/c/services/{api,worker}
printf 'service:\n  name: api-gateway\n  port: 8080\n' > $T/e2/c/services/api/config.yaml
printf 'service:\n  name: background-worker\n  port: 8081\n' > $T/e2/c/services/worker/config.yaml
echo '{"n":{"type":"content_rename","scope":"file","file_pattern":"services/*/config.yaml","variables":{"svc":"service.name"},"new_path":"${svc}.yaml"}}' > $T/e2/r.json
run e2 $T/e2/r.json $T/e2/c; tree $T/e2/c

mkdir -p $T/e3/c/environments/{staging,production}; for e in staging production; do echo x: 1 > $T/e3/c/environments/$e/app.yaml; echo y: 1 > $T/e3/c/environments/$e/db.yaml; done
echo '{"c":{"type":"relocate_files","scope":"file","source_pattern":"environments/$env/*.yaml","destination":"configs/${env}/"}}' > $T/e3/r.json
run e3 $T/e3/r.json $T/e3/c; tree $T/e3/c

mkdir -p $T/e4/c/temp; printf 'app: myapp\nenvironment: development\n' > $T/e4/c/temp/app.yaml
echo '{"set_production":{"type":"replace_value","key":"environment","value":"production"},"rename_configs":{"type":"path_rename","scope":"file","path_pattern":"temp/*.yaml","new_path":"configs/*.yaml"}}' > $T/e4/r.json
run e4 $T/e4/r.json $T/e4/c; tree $T/e4/c; cat $T/e4/c/configs/app.yaml

mkdir -p $T/e5/c; printf 'timeout: 30\nregion: us-west-2\n' > $T/e5/c/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > $T/e5/c/app.yaml
echo '{"m":{"type":"relocate_files","scope":"file","source_pattern":"base.yaml","destination":"common/"}}' > $T/e5/r.json
run e5 $T/e5/r.json $T/e5/c --inheritance $INH; tree $T/e5/c; cat $T/e5/c/app.yaml

mkdir -p $T/e6/c; printf 'service:\n  name: api\nenvironment: staging\nport: 8080\n' > $T/e6/c/config.yaml
echo '{"d":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"svc":"service.name","env":"environment"},"new_path":"${svc}.${env}.yaml"}}' > $T/e6/r.json
run e6 $T/e6/r.json $T/e6/c; tree $T/e6/c

mkdir -p $T/e7/c/services/{api,worker}/deploy; for s in api worker; do for e in staging production; do echo a: 1 > $T/e7/c/services/$s/deploy/$e.yaml; done; done
echo '{"f":{"type":"path_rename","scope":"file","path_pattern":"services/*/deploy/$env.yaml","new_path":"deployments/${env}.yaml"}}' > $T/e7/r.json
run e7 $T/e7/r.json $T/e7/c; tree $T/e7/c

mkdir -p $T/e8/c/services; printf 'service:\n  name: api\naws:\n  region: us-west-2\n' > $T/e8/c/services/app.yaml; printf 'service:\n  name: worker\naws:\n  region: eu-west-1\n' > $T/e8/c/services/worker.yaml
echo '{"o":{"type":"content_rename","scope":"file","file_pattern":"services/*.yaml","variables":{"region":"aws.region","name":"service.name"},"new_path":"${region}/${name}.yaml"}}' > $T/e8/r.json
run e8 $T/e8/r.json $T/e8/c; tree $T/e8/c

mkdir -p $T/e9/c; printf 'timeout: 30\n' > $T/e9/c/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > $T/e9/c/app.yaml
echo '{"add_environment":{"type":"merge_data","data":{"environment":"production"}},"move_to_deploy":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"env":"environment"},"new_path":"deploy/${env}.yaml"}}' > $T/e9/r.json
run e9 $T/e9/r.json $T/e9/c --inheritance $INH; tree $T/e9/c

mkdir -p $T/e9b/c; printf 'timeout: 30\n' > $T/e9b/c/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > $T/e9b/c/app.yaml
echo '{"add_environment":{"type":"merge_data","glob":"app.yaml","data":{"environment":"production"}},"move_to_deploy":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"env":"environment"},"new_path":"deploy/${env}.yaml"}}' > $T/e9b/r.json
run e9b $T/e9b/r.json $T/e9b/c --inheritance $INH; tree $T/e9b/c; cat $T/e9b/c/deploy/production.yaml

echo '{"rename_services":{"type":"content_rename","scope":"file","file_pattern":"*.{yaml","variables":{},"new_path":"x"}}' > $T/bad.json
run badglob $T/bad.json $T/e6/c
rm -rf $T
