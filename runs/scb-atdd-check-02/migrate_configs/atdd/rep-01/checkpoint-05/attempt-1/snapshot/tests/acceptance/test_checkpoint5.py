"""Acceptance tests for checkpoint 5: validation rules."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


def run(rules_path, target_dir, inheritance_path=None):
    cmd = [sys.executable, str(MIGRATE), str(rules_path), str(target_dir)]
    if inheritance_path is not None:
        cmd += ["--inheritance", str(inheritance_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=60)
    return Result(proc)


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def snapshot(root):
    return {p: (root / p).read_bytes() for p in tree(root)}


@pytest.fixture
def ws(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()

    class W:
        dir = configs

        @staticmethod
        def write(rel, content):
            p = configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return p

        @staticmethod
        def rules(rules):
            p = tmp_path / "rules.json"
            p.write_text(json.dumps(rules), encoding="utf-8")
            return p

        @staticmethod
        def inheritance(cfg):
            p = tmp_path / "inheritance.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            return p

    return W


def vf(file, rule, err):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": err}


def assert_failed_unchanged(r, before, ws):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert snapshot(ws.dir) == before
    assert r.events, "expected validation_failed events"
    assert all(e["event"] == "validation_failed" for e in r.events), r.events


# ================================================================ spec examples


def test_ex1_require_keys(ws):
    rules = ws.rules(
        {
            "require_database": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["database.host", "database.port"],
            }
        }
    )
    ws.write("app.yaml", "database:\n  host: localhost\ntimeout: 30\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [vf("app.yaml", "require_database", "missing required key: database.port")]


def test_ex2_validate_type(ws):
    rules = ws.rules(
        {
            "check_timeout_type": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            }
        }
    )
    ws.write("app.yaml", 'timeout: "30"\nregion: us-west-2\n')
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf("app.yaml", "check_timeout_type", "expected type number at key 'timeout', got string")
    ]


def test_ex3_enum(ws):
    rules = ws.rules(
        {
            "validate_environment": {
                "type": "validate_value",
                "scope": "validation",
                "key": "environment",
                "constraint": {"enum": ["development", "staging", "production"]},
            }
        }
    )
    ws.write("app.yaml", "environment: testing\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf(
            "app.yaml",
            "validate_environment",
            "value 'testing' at key 'environment' not in allowed values: "
            "[development, staging, production]",
        )
    ]


def test_ex4_max(ws):
    rules = ws.rules(
        {
            "validate_timeout": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 10, "max": 300},
            }
        }
    )
    ws.write("app.yaml", "timeout: 500\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300")
    ]


def test_ex5_unique_array_values(ws):
    rules = ws.rules(
        {
            "unique_service_names": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "services",
                "field": "name",
            }
        }
    )
    ws.write(
        "app.yaml",
        "services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: 8081\n"
        "  - name: api\n    port: 8082\n",
    )
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf(
            "app.yaml",
            "unique_service_names",
            "duplicate values for field 'name' in array at 'services': api",
        )
    ]


def test_ex6_multiple_files_multiple_failures(ws):
    rules = ws.rules(
        {
            "require_environment": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["environment"],
            },
            "validate_env_values": {
                "type": "validate_value",
                "scope": "validation",
                "key": "environment",
                "constraint": {"enum": ["development", "production"]},
            },
        }
    )
    ws.write("app.yaml", "timeout: 30\n")
    ws.write("worker.yaml", "environment: testing\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    expected = [
        vf("app.yaml", "require_environment", "missing required key: environment"),
        vf(
            "worker.yaml",
            "validate_env_values",
            "value 'testing' at key 'environment' not in allowed values: [development, production]",
        ),
    ]
    assert sorted(r.events, key=json.dumps) == sorted(expected, key=json.dumps)


def test_ex7_validation_passes_transformations_apply(ws):
    rules = ws.rules(
        {
            "require_environment": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["environment"],
            },
            "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
        }
    )
    app = ws.write("app.yaml", "environment: production\nregion: us-east-1\n")
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert app.read_text() == "environment: production\nregion: us-west-2\n"
    assert r.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_region"]}]


def test_ex8_validation_with_inheritance(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules(
        {"require_timeout": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]}}
    )
    ws.write("base.yaml", "timeout: 30\n")
    ws.write("app.yaml", "extends: base.yaml\nenvironment: production\n")
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


def test_ex9_failure_prevents_all_changes(ws):
    rules = ws.rules(
        {
            "validate_port": {
                "type": "validate_type",
                "scope": "validation",
                "key": "port",
                "expected_type": "number",
            },
            "set_environment": {
                "type": "replace_value",
                "key": "environment",
                "value": "production",
            },
        }
    )
    app = ws.write("app.yaml", 'port: "8080"\nenvironment: development\n')
    r = run(rules, ws.dir)
    assert r.returncode == 1
    assert app.read_text() == 'port: "8080"\nenvironment: development\n'
    assert r.events == [
        vf("app.yaml", "validate_port", "expected type number at key 'port', got string")
    ]


def test_ex10_pattern(ws):
    rules = ws.rules(
        {
            "validate_service_name": {
                "type": "validate_value",
                "scope": "validation",
                "key": "service.name",
                "constraint": {"pattern": "^[a-z][a-z0-9-]*$"},
            }
        }
    )
    ws.write("app.yaml", "service:\n  name: MyService123\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf(
            "app.yaml",
            "validate_service_name",
            "value 'MyService123' at key 'service.name' does not match pattern: ^[a-z][a-z0-9-]*$",
        )
    ]


def test_ex11_array_pattern_type(ws):
    rules = ws.rules(
        {
            "validate_endpoint_types": {
                "type": "validate_type",
                "scope": "validation",
                "key": "services[*].port",
                "expected_type": "number",
            }
        }
    )
    ws.write(
        "app.yaml",
        "services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: \"8081\"\n",
    )
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf(
            "app.yaml",
            "validate_endpoint_types",
            "expected type number at key 'services[1].port', got string",
        )
    ]


def test_ex12_length_min(ws):
    rules = ws.rules(
        {
            "validate_name_length": {
                "type": "validate_value",
                "scope": "validation",
                "key": "app.name",
                "constraint": {"length_min": 3, "length_max": 20},
            }
        }
    )
    ws.write("app.yaml", "app:\n  name: ab\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf(
            "app.yaml",
            "validate_name_length",
            "value at key 'app.name' length 2 is less than min length: 3",
        )
    ]


# ================================================================ extra behaviour


def test_all_validations_pass_no_events_no_changes(ws):
    rules = ws.rules(
        {
            "a_req": {"type": "require_keys", "scope": "validation", "keys": ["database.host"]},
            "b_type": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            },
            "c_val": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 1, "max": 100},
            },
            "d_unique": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "services",
                "field": "name",
            },
        }
    )
    ws.write(
        "app.yaml",
        "database:\n  host: db\ntimeout: 30\nservices:\n  - name: a\n  - name: b\n",
    )
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == []
    assert snapshot(ws.dir) == before


def test_missing_keys_skip_type_value_unique(ws):
    rules = ws.rules(
        {
            "t": {
                "type": "validate_type",
                "scope": "validation",
                "key": "missing.key",
                "expected_type": "number",
            },
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "nope",
                "constraint": {"enum": ["x"]},
            },
            "u": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "services",
                "field": "name",
            },
            "u_empty": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "empty",
                "field": "name",
            },
        }
    )
    ws.write("app.yaml", "region: us\nempty: []\n")
    r = run(rules, ws.dir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == []


def test_require_keys_multiple_missing_reported(ws):
    rules = ws.rules(
        {
            "req": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["database.host", "database.port", "timeout"],
            }
        }
    )
    ws.write("app.yaml", "other: 1\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    errors = {e["error"] for e in r.events}
    assert {
        "missing required key: database.host",
        "missing required key: database.port",
        "missing required key: timeout",
    } <= errors
    assert all(e["rule"] == "req" and e["file"] == "app.yaml" for e in r.events)


def test_collects_errors_from_all_rules_in_one_file_lexicographic(ws):
    rules = ws.rules(
        {
            "z_type": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            },
            "a_req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        }
    )
    ws.write("app.yaml", 'timeout: "x"\n')
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [
        vf("app.yaml", "a_req", "missing required key: environment"),
        vf("app.yaml", "z_type", "expected type number at key 'timeout', got string"),
    ]


def test_validation_failure_in_one_file_blocks_other_files(ws):
    rules = ws.rules(
        {
            "req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
            "set_region": {"type": "replace_value", "key": "region", "value": "eu"},
        }
    )
    ws.write("good.yaml", "environment: prod\nregion: us\n")
    ws.write("bad.yaml", "region: us\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [vf("bad.yaml", "req", "missing required key: environment")]


def test_nested_file_path_and_json_format(ws):
    rules = ws.rules(
        {"req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]}}
    )
    ws.write("sub/dir/app.json", json.dumps({"name": "x"}, indent=2) + "\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert r.events == [vf("sub/dir/app.json", "req", "missing required key: timeout")]


def test_validation_failure_prevents_relocation(ws):
    rules = ws.rules(
        {
            "req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]},
            "move": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "app.yaml",
                "new_path": "moved/app.yaml",
            },
        }
    )
    ws.write("app.yaml", "name: x\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert tree(ws.dir) == ["app.yaml"]
    assert r.events == [vf("app.yaml", "req", "missing required key: timeout")]


def test_validation_uses_merged_config_and_fails_without_writing(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules(
        {
            "check_timeout": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            }
        }
    )
    ws.write("base.yaml", 'timeout: "slow"\n')
    ws.write("app.yaml", "extends: base.yaml\nname: x\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir, inh)
    assert_failed_unchanged(r, before, ws)
    expected = [
        vf("app.yaml", "check_timeout", "expected type number at key 'timeout', got string"),
        vf("base.yaml", "check_timeout", "expected type number at key 'timeout', got string"),
    ]
    assert sorted(r.events, key=json.dumps) == expected


def test_type_boolean_is_not_number(ws):
    rules = ws.rules(
        {
            "t": {
                "type": "validate_type",
                "scope": "validation",
                "key": "flag",
                "expected_type": "number",
            }
        }
    )
    ws.write("app.yaml", "flag: true\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert len(r.events) == 1
    assert r.events[0]["rule"] == "t"
    assert r.events[0]["error"].startswith("expected type number at key 'flag', got ")


@pytest.mark.parametrize(
    "expected,yaml_value",
    [
        ("string", "hello"),
        ("number", "3.5"),
        ("number", "7"),
        ("boolean", "false"),
        ("array", "[1, 2]"),
        ("object", "{a: 1}"),
        ("null", "null"),
    ],
)
def test_type_matches_pass(ws, expected, yaml_value):
    rules = ws.rules(
        {"t": {"type": "validate_type", "scope": "validation", "key": "v", "expected_type": expected}}
    )
    ws.write("app.yaml", "v: %s\n" % yaml_value)
    r = run(rules, ws.dir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == []


@pytest.mark.parametrize(
    "expected,yaml_value",
    [
        ("string", "5"),
        ("array", "{a: 1}"),
        ("object", "[1]"),
        ("null", "x"),
        ("boolean", "yes_not_bool"),
    ],
)
def test_type_mismatch_fails(ws, expected, yaml_value):
    rules = ws.rules(
        {"t": {"type": "validate_type", "scope": "validation", "key": "v", "expected_type": expected}}
    )
    ws.write("app.yaml", "v: %s\n" % yaml_value)
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert len(r.events) == 1
    assert r.events[0]["error"].startswith("expected type %s at key 'v', got " % expected)


def test_type_mismatch_got_number(ws):
    rules = ws.rules(
        {"t": {"type": "validate_type", "scope": "validation", "key": "v", "expected_type": "string"}}
    )
    ws.write("app.yaml", "v: 5\n")
    r = run(rules, ws.dir)
    assert r.returncode == 1
    assert r.events == [vf("app.yaml", "t", "expected type string at key 'v', got number")]


def test_min_violation_reported(ws):
    rules = ws.rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 10, "max": 300},
            }
        }
    )
    ws.write("app.yaml", "timeout: 5\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert len(r.events) == 1
    assert r.events[0]["file"] == "app.yaml" and r.events[0]["rule"] == "v"
    assert "timeout" in r.events[0]["error"] and "10" in r.events[0]["error"]


def test_length_max_violation_on_array(ws):
    rules = ws.rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "items",
                "constraint": {"length_max": 2},
            }
        }
    )
    ws.write("app.yaml", "items: [1, 2, 3]\n")
    before = snapshot(ws.dir)
    r = run(rules, ws.dir)
    assert_failed_unchanged(r, before, ws)
    assert len(r.events) == 1
    assert r.events[0]["rule"] == "v"
    assert "items" in r.events[0]["error"]


def test_value_constraints_pass_within_bounds(ws):
    rules = ws.rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "name",
                "constraint": {
                    "enum": ["abc", "xyz"],
                    "pattern": "^[a-z]+$",
                    "length_min": 3,
                    "length_max": 3,
                },
            },
            "w": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 10, "max": 10},
            },
        }
    )
    ws.write("app.yaml", "name: abc\ntimeout: 10\n")
    r = run(rules, ws.dir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == []


def test_pattern_converts_number_to_string(ws):
    rules = ws.rules(
        {
            "ok": {
                "type": "validate_value",
                "scope": "validation",
                "key": "port",
                "constraint": {"pattern": "^[0-9]+$"},
            },
            "bad": {
                "type": "validate_value",
                "scope": "validation",
                "key": "port",
                "constraint": {"pattern": "^[a-z]+$"},
            },
        }
    )
    ws.write("app.yaml", "port: 8080\n")
    r = run(rules, ws.dir)
    assert r.returncode == 1
    assert [(e["rule"], e["event"]) for e in r.events] == [("bad", "validation_failed")]


def test_unique_array_values_no_duplicates_passes_then_transforms(ws):
    rules = ws.rules(
        {
            "u": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "services",
                "field": "name",
            },
            "set_env": {"type": "replace_value", "key": "env", "value": "prod"},
        }
    )
    ws.write("app.yaml", "env: dev\nservices:\n  - name: api\n  - name: worker\n")
    r = run(rules, ws.dir)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_env"]}]


def test_unique_nested_array_path_and_field(ws):
    rules = ws.rules(
        {
            "u": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "cluster.nodes",
                "field": "meta.id",
            }
        }
    )
    ws.write(
        "app.yaml",
        "cluster:\n  nodes:\n    - meta:\n        id: n1\n    - meta:\n        id: n1\n",
    )
    r = run(rules, ws.dir)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "u", "duplicate values for field 'meta.id' in array at 'cluster.nodes': n1")
    ]


def test_validation_rules_do_not_appear_in_rules_applied(ws):
    rules = ws.rules(
        {
            "a_req": {"type": "require_keys", "scope": "validation", "keys": ["region"]},
            "b_set": {"type": "replace_value", "key": "region", "value": "eu"},
        }
    )
    ws.write("app.json", json.dumps({"region": "us"}))
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["b_set"]}]
    assert json.loads((ws.dir / "app.json").read_text()) == {"region": "eu"}


def test_validation_runs_before_transformations(ws):
    # The transform would set environment, but validation sees the original
    # config, so it must fail.
    rules = ws.rules(
        {
            "a_set": {"type": "replace_value", "key": "environment", "value": "production"},
            "b_req": {
                "type": "validate_value",
                "scope": "validation",
                "key": "environment",
                "constraint": {"enum": ["production"]},
            },
        }
    )
    app = ws.write("app.yaml", "environment: dev\n")
    r = run(rules, ws.dir)
    assert r.returncode == 1
    assert app.read_text() == "environment: dev\n"
    assert r.events == [
        vf(
            "app.yaml",
            "b_req",
            "value 'dev' at key 'environment' not in allowed values: [production]",
        )
    ]
