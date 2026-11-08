#!/bin/bash
# Scenario checks for checkpoint 5 (spec examples)
PY=${PY:-.venv/bin/python}
T=$(mktemp -d "${TMPDIR:-/tmp}/cp5.XXXXXX")
run() { echo "== $1"; shift; "$PY" migrate.py "$@"; echo "exit=$?"; }
mk() { mkdir -p $T/$1/c; echo "$2" > $T/$1/r.json; }
mk e1 '{"require_database":{"type":"require_keys","scope":"validation","keys":["database.host","database.port"]}}'
printf 'database:\n  host: localhost\ntimeout: 30\n' > $T/e1/c/app.yaml; run e1 $T/e1/r.json $T/e1/c
mk e2 '{"check_timeout_type":{"type":"validate_type","scope":"validation","key":"timeout","expected_type":"number"}}'
printf 'timeout: "30"\nregion: us-west-2\n' > $T/e2/c/app.yaml; run e2 $T/e2/r.json $T/e2/c
mk e3 '{"validate_environment":{"type":"validate_value","scope":"validation","key":"environment","constraint":{"enum":["development","staging","production"]}}}'
printf 'environment: testing\n' > $T/e3/c/app.yaml; run e3 $T/e3/r.json $T/e3/c
mk e4 '{"validate_timeout":{"type":"validate_value","scope":"validation","key":"timeout","constraint":{"min":10,"max":300}}}'
printf 'timeout: 500\n' > $T/e4/c/app.yaml; run e4 $T/e4/r.json $T/e4/c
mk e5 '{"unique_service_names":{"type":"unique_array_values","scope":"validation","array_path":"services","field":"name"}}'
printf 'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: 8081\n  - name: api\n    port: 8082\n' > $T/e5/c/app.yaml; run e5 $T/e5/r.json $T/e5/c
mk e6 '{"require_environment":{"type":"require_keys","scope":"validation","keys":["environment"]},"validate_env_values":{"type":"validate_value","scope":"validation","key":"environment","constraint":{"enum":["development","production"]}}}'
printf 'timeout: 30\n' > $T/e6/c/app.yaml; printf 'environment: testing\n' > $T/e6/c/worker.yaml; run e6 $T/e6/r.json $T/e6/c
mk e7 '{"require_environment":{"type":"require_keys","scope":"validation","keys":["environment"]},"set_region":{"type":"replace_value","key":"region","value":"us-west-2"}}'
printf 'environment: production\nregion: us-east-1\n' > $T/e7/c/app.yaml; run e7 $T/e7/r.json $T/e7/c; cat $T/e7/c/app.yaml
mk e8 '{"require_timeout":{"type":"require_keys","scope":"validation","keys":["timeout"]}}'
echo '{"yaml":{"pattern":"extends"}}' > $T/inh.json
printf 'timeout: 30\n' > $T/e8/c/base.yaml; printf 'extends: base.yaml\nenvironment: production\n' > $T/e8/c/app.yaml; run e8 $T/e8/r.json $T/e8/c --inheritance $T/inh.json; cat $T/e8/c/app.yaml
mk e9 '{"validate_port":{"type":"validate_type","scope":"validation","key":"port","expected_type":"number"},"set_environment":{"type":"replace_value","key":"environment","value":"production"}}'
printf 'port: "8080"\nenvironment: development\n' > $T/e9/c/app.yaml; run e9 $T/e9/r.json $T/e9/c; cat $T/e9/c/app.yaml
mk e10 '{"validate_service_name":{"type":"validate_value","scope":"validation","key":"service.name","constraint":{"pattern":"^[a-z][a-z0-9-]*$"}}}'
printf 'service:\n  name: MyService123\n' > $T/e10/c/app.yaml; run e10 $T/e10/r.json $T/e10/c
mk e11 '{"validate_endpoint_types":{"type":"validate_type","scope":"validation","key":"services[*].port","expected_type":"number"}}'
printf 'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n' > $T/e11/c/app.yaml; run e11 $T/e11/r.json $T/e11/c
mk e12 '{"validate_name_length":{"type":"validate_value","scope":"validation","key":"app.name","constraint":{"length_min":3,"length_max":20}}}'
printf 'app:\n  name: ab\n' > $T/e12/c/app.yaml; run e12 $T/e12/r.json $T/e12/c
mk e13 '{"r":{"type":"require_keys","scope":"validation","keys":["services[*].port"]}}'
printf 'services:\n  - name: api\n    port: 8080\n  - name: worker\n' > $T/e13/c/app.yaml; run e13 $T/e13/r.json $T/e13/c
