#!/bin/bash
# Ad-hoc checks for checkpoint 4 examples.
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HERE/../.venv/bin/python"; M="$HERE/../migrate.py"
W="$HERE/work"; rm -rf "$W"; mkdir -p "$W"; cd "$W"
run(){ echo "== $1"; (cd $1 && $PY $M rules.json d $2; echo "exit $?"; find d -type f | sort); }
mkdir -p e1/d/services/api e1/d/services/worker; echo 'a: 1' > e1/d/services/api/config.yaml; echo 'a: 2' > e1/d/services/worker/config.yaml
echo '{"f":{"type":"path_rename","scope":"file","path_pattern":"services/$name/config.yaml","new_path":"configs/$name.yaml"}}' > e1/rules.json; run e1
mkdir -p e2/d/services/api e2/d/services/worker; printf 'service:\n  name: api-gateway\n' > e2/d/services/api/config.yaml; printf 'service:\n  name: background-worker\n' > e2/d/services/worker/config.yaml
echo '{"n":{"type":"content_rename","scope":"file","file_pattern":"services/*/config.yaml","variables":{"svc":"service.name"},"new_path":"${svc}.yaml"}}' > e2/rules.json; run e2
mkdir -p e3/d/environments/staging e3/d/environments/production; for e in staging production; do for f in app db; do echo "x: 1" > e3/d/environments/$e/$f.yaml; done; done
echo '{"c":{"type":"relocate_files","scope":"file","source_pattern":"environments/$env/*.yaml","destination":"configs/${env}/"}}' > e3/rules.json; run e3
mkdir -p e4/d/temp; printf 'app: myapp\nenvironment: development\n' > e4/d/temp/app.yaml
echo '{"set_production":{"type":"replace_value","key":"environment","value":"production"},"rename_configs":{"type":"path_rename","scope":"file","path_pattern":"temp/*.yaml","new_path":"configs/*.yaml"}}' > e4/rules.json; run e4; cat e4/d/configs/app.yaml
mkdir -p e5/d; printf 'timeout: 30\n' > e5/d/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > e5/d/app.yaml; echo '{"yaml":{"pattern":"extends"}}' > e5/inh.json
echo '{"m":{"type":"relocate_files","scope":"file","source_pattern":"base.yaml","destination":"common/"}}' > e5/rules.json; run e5 "--inheritance inh.json"; cat e5/d/app.yaml
mkdir -p e6/d; printf 'extends: base.yaml\napp: myapp\nenvironment: production\n' > e6/d/app.yaml; printf 'timeout: 30\n' > e6/d/base.yaml
echo '{"m":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"env":"environment"},"new_path":"deploy/${env}.yaml"}}' > e6/rules.json; echo '{"yaml":{"pattern":"extends"}}' > e6/inh.json; run e6 "--inheritance inh.json"; cat e6/d/deploy/production.yaml
mkdir -p e7/d/services/api/deploy e7/d/services/worker/deploy; for s in api worker; do for e in staging production; do echo "x: 1" > e7/d/services/$s/deploy/$e.yaml; done; done
echo '{"f":{"type":"path_rename","scope":"file","path_pattern":"services/*/deploy/$env.yaml","new_path":"deployments/${env}.yaml"}}' > e7/rules.json; run e7
mkdir -p e8/d/services; printf 'service:\n  name: api\naws:\n  region: us-west-2\n' > e8/d/services/app.yaml; printf 'service:\n  name: worker\naws:\n  region: eu-west-1\n' > e8/d/services/worker.yaml
echo '{"o":{"type":"content_rename","scope":"file","file_pattern":"services/*.yaml","variables":{"region":"aws.region","name":"service.name"},"new_path":"${region}/${name}.yaml"}}' > e8/rules.json; run e8
mkdir -p e10/d; echo '{"rename_services":{"type":"content_rename","scope":"file","file_pattern":"*.{yaml","variables":{},"new_path":"x.yaml"}}' > e10/rules.json; run e10
mkdir -p e9/d; printf 'timeout: 30\n' > e9/d/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > e9/d/app.yaml; echo '{"yaml":{"pattern":"extends"}}' > e9/inh.json
echo '{"add_environment":{"type":"merge_data","glob":"app.yaml","data":{"environment":"production"}},"move_to_deploy":{"type":"content_rename","scope":"file","file_pattern":"*.yaml","variables":{"env":"environment"},"new_path":"deploy/${env}.yaml"}}' > e9/rules.json; run e9 "--inheritance inh.json"; cat e9/d/deploy/production.yaml
mkdir -p r3/d; printf 'timeout: 30\n' > r3/d/base.yaml; printf 'extends: base.yaml\napp: myapp\n' > r3/d/app.yaml; echo '{"yaml":{"pattern":"extends"}}' > r3/inh.json; echo '{}' > r3/rules.json; run r3 "--inheritance inh.json"; cat r3/d/app.yaml
mkdir -p r4/d/a r4/d/b; printf '{"x": 1}\n' > r4/d/a/base.json; printf '{\n  "extends": "../a/base.json",\n  "y": 2\n}\n' > r4/d/b/c.json; echo '{"json":{"pattern":"extends"}}' > r4/inh.json
echo '{"a":{"type":"relocate_files","scope":"file","source_pattern":"*/*.json","destination":"flat/"}}' > r4/rules.json; run r4 "--inheritance inh.json"; cat r4/d/flat/c.json
