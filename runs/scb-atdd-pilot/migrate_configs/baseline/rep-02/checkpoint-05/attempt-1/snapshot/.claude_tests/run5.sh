#!/bin/bash
# usage: run5.sh ; runs spec examples for checkpoint 5
PY=${PY:-.venv/bin/python}
T=$(pwd)/.claude_tests/tmp5; rm -rf $T; mkdir -p $T
run() { # name rules yaml-files...
  name=$1; rules=$2; shift 2
  d=$T/$name; mkdir -p $d/cfg; echo "$rules" > $d/rules.json
  while [ $# -gt 0 ]; do printf '%s' "$2" > $d/cfg/$1; shift 2; done
  echo "== $name"; $PY migrate.py $d/rules.json $d/cfg $EXTRA; echo "exit=$?"
}
run ex1 '{"r":{"type":"require_keys","scope":"validation","keys":["database.host","database.port"]}}' app.yaml $'database:\n  host: localhost\ntimeout: 30\n'
run ex2 '{"c":{"type":"validate_type","scope":"validation","key":"timeout","expected_type":"number"}}' app.yaml $'timeout: "30"\n'
run ex3 '{"v":{"type":"validate_value","scope":"validation","key":"environment","constraint":{"enum":["development","staging","production"]}}}' app.yaml $'environment: testing\n'
run ex4 '{"v":{"type":"validate_value","scope":"validation","key":"timeout","constraint":{"min":10,"max":300}}}' app.yaml $'timeout: 500\n'
run ex5 '{"u":{"type":"unique_array_values","scope":"validation","array_path":"services","field":"name"}}' app.yaml $'services:\n  - name: api\n  - name: worker\n  - name: api\n'
run ex6 '{"require_environment":{"type":"require_keys","scope":"validation","keys":["environment"]},"validate_env_values":{"type":"validate_value","scope":"validation","key":"environment","constraint":{"enum":["development","production"]}}}' app.yaml $'timeout: 30\n' worker.yaml $'environment: testing\n'
run ex7 '{"require_environment":{"type":"require_keys","scope":"validation","keys":["environment"]},"set_region":{"type":"replace_value","key":"region","value":"us-west-2"}}' app.yaml $'environment: production\nregion: us-east-1\n'; cat $T/ex7/cfg/app.yaml
run ex9 '{"validate_port":{"type":"validate_type","scope":"validation","key":"port","expected_type":"number"},"set_environment":{"type":"replace_value","key":"environment","value":"production"}}' app.yaml $'port: "8080"\nenvironment: development\n'; cat $T/ex9/cfg/app.yaml
run ex10 '{"v":{"type":"validate_value","scope":"validation","key":"service.name","constraint":{"pattern":"^[a-z][a-z0-9-]*$"}}}' app.yaml $'service:\n  name: MyService123\n'
run ex11 '{"v":{"type":"validate_type","scope":"validation","key":"services[*].port","expected_type":"number"}}' app.yaml $'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n'
run ex12 '{"v":{"type":"validate_value","scope":"validation","key":"app.name","constraint":{"length_min":3,"length_max":20}}}' app.yaml $'app:\n  name: ab\n'
echo '{"yaml":{"pattern":"extends"}}' > $T/inh.json
EXTRA="--inheritance $T/inh.json" run ex8 '{"r":{"type":"require_keys","scope":"validation","keys":["timeout"]}}' base.yaml $'timeout: 30\n' app.yaml $'extends: base.yaml\nenvironment: production\n'
rm -rf $T
