#!/bin/bash
# Usage: tests_cp5/run.sh  -- runs spec examples
PY="$(cd "$(dirname "$0")/.." && pwd)/.venv/bin/python"
M="$(cd "$(dirname "$0")/.." && pwd)/migrate.py"
T=$(mktemp -d "${TMPDIR:-/tmp}/cp5.XXXX")
run() { # name rules files...
  local name=$1; shift; local d=$T/$name; mkdir -p $d/cfg
  echo "$1" > $d/rules.json; shift
  while [ $# -gt 0 ]; do printf '%s\n' "$2" > $d/cfg/$1; shift 2; done
  echo "== $name"; (cd $d && $PY $M rules.json cfg $INH; echo "exit $?")
}
run ex1 '{"require_database":{"type":"require_keys","scope":"validation","keys":["database.host","database.port"]}}' app.yaml $'database:\n  host: localhost\ntimeout: 30'
run ex2 '{"c":{"type":"validate_type","scope":"validation","key":"timeout","expected_type":"number"}}' app.yaml $'timeout: "30"'
run ex3 '{"v":{"type":"validate_value","scope":"validation","key":"environment","constraint":{"enum":["development","staging","production"]}}}' app.yaml 'environment: testing'
run ex4 '{"v":{"type":"validate_value","scope":"validation","key":"timeout","constraint":{"min":10,"max":300}}}' app.yaml 'timeout: 500'
run ex5 '{"u":{"type":"unique_array_values","scope":"validation","array_path":"services","field":"name"}}' app.yaml $'services:\n  - name: api\n  - name: worker\n  - name: api'
run ex6 '{"require_environment":{"type":"require_keys","scope":"validation","keys":["environment"]},"validate_env_values":{"type":"validate_value","scope":"validation","key":"environment","constraint":{"enum":["development","production"]}}}' app.yaml 'timeout: 30' worker.yaml 'environment: testing'
run ex7 '{"require_environment":{"type":"require_keys","scope":"validation","keys":["environment"]},"set_region":{"type":"replace_value","key":"region","value":"us-west-2"}}' app.yaml $'environment: production\nregion: us-east-1'
cat $T/ex7/cfg/app.yaml
echo '{"yaml":{"pattern":"extends"}}' > $T/inh.json
INH="--inheritance $T/inh.json" run ex8 '{"r":{"type":"require_keys","scope":"validation","keys":["timeout"]}}' base.yaml 'timeout: 30' app.yaml $'extends: base.yaml\nenvironment: production'
run ex9 '{"validate_port":{"type":"validate_type","scope":"validation","key":"port","expected_type":"number"},"s":{"type":"replace_value","key":"environment","value":"production"}}' app.yaml $'port: "8080"\nenvironment: development'
cat $T/ex9/cfg/app.yaml
run ex10 '{"v":{"type":"validate_value","scope":"validation","key":"service.name","constraint":{"pattern":"^[a-z][a-z0-9-]*$"}}}' app.yaml $'service:\n  name: MyService123'
run ex11 '{"v":{"type":"validate_type","scope":"validation","key":"services[*].port","expected_type":"number"}}' app.yaml $'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"'
run ex12 '{"v":{"type":"validate_value","scope":"validation","key":"app.name","constraint":{"length_min":3,"length_max":20}}}' app.yaml $'app:\n  name: ab'
run req_arr '{"v":{"type":"require_keys","scope":"validation","keys":["services[*].port"]}}' app.json '{"services":[{"port":1},{"name":"x"}]}'
rm -rf $T
