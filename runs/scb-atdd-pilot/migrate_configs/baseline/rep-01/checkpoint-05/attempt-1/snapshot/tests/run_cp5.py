"""Checks for checkpoint 5 validation examples."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_examples import run

V = "validation"
cases = [
 ("ex1", {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"},
  {"require_database": {"type": "require_keys", "scope": V, "keys": ["database.host", "database.port"]}}, None),
 ("ex2", {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'},
  {"check_timeout_type": {"type": "validate_type", "scope": V, "key": "timeout", "expected_type": "number"}}, None),
 ("ex3", {"app.yaml": "environment: testing\n"},
  {"validate_environment": {"type": "validate_value", "scope": V, "key": "environment", "constraint": {"enum": ["development", "staging", "production"]}}}, None),
 ("ex4", {"app.yaml": "timeout: 500\n"},
  {"validate_timeout": {"type": "validate_value", "scope": V, "key": "timeout", "constraint": {"min": 10, "max": 300}}}, None),
 ("ex5", {"app.yaml": "services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: 8081\n  - name: api\n    port: 8082\n"},
  {"unique_service_names": {"type": "unique_array_values", "scope": V, "array_path": "services", "field": "name"}}, None),
 ("ex6", {"app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"},
  {"require_environment": {"type": "require_keys", "scope": V, "keys": ["environment"]},
   "validate_env_values": {"type": "validate_value", "scope": V, "key": "environment", "constraint": {"enum": ["development", "production"]}}}, None),
 ("ex7", {"app.yaml": "environment: production\nregion: us-east-1\n"},
  {"require_environment": {"type": "require_keys", "scope": V, "keys": ["environment"]},
   "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}, None),
 ("ex8", {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\nenvironment: production\n"},
  {"require_timeout": {"type": "require_keys", "scope": V, "keys": ["timeout"]}}, {"yaml": {"pattern": "extends"}}),
 ("ex9", {"app.yaml": 'port: "8080"\nenvironment: development\n'},
  {"validate_port": {"type": "validate_type", "scope": V, "key": "port", "expected_type": "number"},
   "set_environment": {"type": "replace_value", "key": "environment", "value": "production"}}, None),
 ("ex10", {"app.yaml": "service:\n  name: MyService123\n"},
  {"validate_service_name": {"type": "validate_value", "scope": V, "key": "service.name", "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}}}, None),
 ("ex11", {"app.yaml": 'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n'},
  {"validate_endpoint_types": {"type": "validate_type", "scope": V, "key": "services[*].port", "expected_type": "number"}}, None),
 ("ex12", {"app.yaml": "app:\n  name: ab\n"},
  {"validate_name_length": {"type": "validate_value", "scope": V, "key": "app.name", "constraint": {"length_min": 3, "length_max": 20}}}, None),
]
for title, files, rules, inh in cases:
    files = {"cfg/" + k: v for k, v in files.items()}
    r, out = run(files, rules, inh)
    print("=====", title, "rc=%d" % r.returncode)
    print(r.stdout + r.stderr, end="")
    for k in files:
        if out[k] != files[k]:
            print("--- %s changed:\n%s" % (k, out[k]), end="")
