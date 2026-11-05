"""Checkpoint 5 smoke tests. Run: .venv/bin/python tests/test_cp5.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cp3 import read, run  # noqa: E402
from test_cp4 import events, setup  # noqa: E402

V = "validation"


def fail(rules, tree, inh=None):
    d = setup(rules, tree, inh)
    args = ["r.json", "c"] + (["--inheritance", "inh.json"] if inh else [])
    code, out, err = run(d, *args)
    return d, code, events(out)


def ev(f, r, e):
    return {"event": "validation_failed", "file": f, "rule": r, "error": e}


def test_require_keys():
    _, code, evs = fail({"require_database": {"type": "require_keys", "scope": V,
                                              "keys": ["database.host", "database.port"]}},
                        {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"})
    assert code == 1
    assert evs == [ev("app.yaml", "require_database", "missing required key: database.port")]


def test_type():
    _, code, evs = fail({"c": {"type": "validate_type", "scope": V, "key": "timeout", "expected_type": "number"}},
                        {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'})
    assert code == 1
    assert evs == [ev("app.yaml", "c", "expected type number at key 'timeout', got string")]


def test_enum_and_multi_files():
    _, code, evs = fail({"require_environment": {"type": "require_keys", "scope": V, "keys": ["environment"]},
                         "validate_env_values": {"type": "validate_value", "scope": V, "key": "environment",
                                                 "constraint": {"enum": ["development", "production"]}}},
                        {"app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"})
    assert code == 1
    assert evs == [ev("app.yaml", "require_environment", "missing required key: environment"),
                   ev("worker.yaml", "validate_env_values",
                      "value 'testing' at key 'environment' not in allowed values: [development, production]")]


def test_max_pattern_length():
    _, code, evs = fail({"a": {"type": "validate_value", "scope": V, "key": "timeout",
                               "constraint": {"min": 10, "max": 300}},
                         "b": {"type": "validate_value", "scope": V, "key": "service.name",
                               "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}},
                         "c": {"type": "validate_value", "scope": V, "key": "app.name",
                               "constraint": {"length_min": 3, "length_max": 20}}},
                        {"app.yaml": "timeout: 500\nservice:\n  name: MyService123\napp:\n  name: ab\n"})
    assert code == 1
    assert evs == [ev("app.yaml", "a", "value 500 at key 'timeout' exceeds max: 300"),
                   ev("app.yaml", "b", "value 'MyService123' at key 'service.name' does not match pattern: "
                                       "^[a-z][a-z0-9-]*$"),
                   ev("app.yaml", "c", "value at key 'app.name' length 2 is less than min length: 3")]


def test_unique_and_array_type():
    _, code, evs = fail({"u": {"type": "unique_array_values", "scope": V, "array_path": "services", "field": "name"},
                         "t": {"type": "validate_type", "scope": V, "key": "services[*].port",
                               "expected_type": "number"}},
                        {"app.yaml": "services:\n  - name: api\n    port: 8080\n  - name: worker\n"
                                     "    port: \"8081\"\n  - name: api\n    port: 8082\n"})
    assert code == 1
    assert evs == [ev("app.yaml", "t", "expected type number at key 'services[1].port', got string"),
                   ev("app.yaml", "u", "duplicate values for field 'name' in array at 'services': api")]


def test_pass_then_transform():
    d, code, evs = fail({"require_environment": {"type": "require_keys", "scope": V, "keys": ["environment"]},
                         "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}},
                        {"app.yaml": "environment: production\nregion: us-east-1\n"})
    assert code == 0
    assert evs == [{"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_region"]}]
    assert read(d, "c/app.yaml") == "environment: production\nregion: us-west-2\n"


def test_failure_no_changes():
    d, code, evs = fail({"validate_port": {"type": "validate_type", "scope": V, "key": "port",
                                           "expected_type": "number"},
                         "set_environment": {"type": "replace_value", "key": "environment", "value": "production"}},
                        {"app.yaml": 'port: "8080"\nenvironment: development\n'})
    assert code == 1
    assert evs == [ev("app.yaml", "validate_port", "expected type number at key 'port', got string")]
    assert read(d, "c/app.yaml") == 'port: "8080"\nenvironment: development\n'


def test_inheritance():
    d, code, evs = fail({"r": {"type": "require_keys", "scope": V, "keys": ["timeout"]}},
                        {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\nenvironment: production\n"},
                        inh={"yaml": {"pattern": "extends"}})
    assert code == 0, evs
    assert evs == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
