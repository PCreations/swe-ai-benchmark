"""Acceptance tests for checkpoint 5: validation rules (scope: "validation")."""
import json

import pytest


def load_yaml(text):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(text)


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def vf(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def write_inh(workspace, cfg=None):
    p = workspace.root / "inheritance.json"
    p.write_text(json.dumps(cfg or {"yaml": {"pattern": "extends"}}), encoding="utf-8")
    return p


def sort_events(events):
    return sorted(events, key=lambda e: json.dumps(e, sort_keys=True))


def snapshot(workspace):
    return {
        p.relative_to(workspace.configs).as_posix(): p.read_bytes()
        for p in workspace.configs.rglob("*")
        if p.is_file()
    }


def V(rtype, **kw):
    d = {"type": rtype, "scope": "validation"}
    d.update(kw)
    return d


# ============================================================ spec examples


def test_cp5_example1_require_keys(run, workspace):
    workspace.write_rules(
        {"require_database": V("require_keys", keys=["database.host", "database.port"])}
    )
    workspace.write_file("app.yaml", "database:\n  host: localhost\ntimeout: 30\n")
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "require_database", "missing required key: database.port")
    ]
    assert snapshot(workspace) == before


def test_cp5_example2_validate_type(run, workspace):
    workspace.write_rules(
        {"check_timeout_type": V("validate_type", key="timeout", expected_type="number")}
    )
    workspace.write_file("app.yaml", 'timeout: "30"\nregion: us-west-2\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf(
            "app.yaml",
            "check_timeout_type",
            "expected type number at key 'timeout', got string",
        )
    ]


def test_cp5_example3_enum(run, workspace):
    workspace.write_rules(
        {
            "validate_environment": V(
                "validate_value",
                key="environment",
                constraint={"enum": ["development", "staging", "production"]},
            )
        }
    )
    workspace.write_file("app.yaml", "environment: testing\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf(
            "app.yaml",
            "validate_environment",
            "value 'testing' at key 'environment' not in allowed values: "
            "[development, staging, production]",
        )
    ]


def test_cp5_example4_max(run, workspace):
    workspace.write_rules(
        {
            "validate_timeout": V(
                "validate_value", key="timeout", constraint={"min": 10, "max": 300}
            )
        }
    )
    workspace.write_file("app.yaml", "timeout: 500\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300")
    ]


def test_cp5_example5_unique_array_values(run, workspace):
    workspace.write_rules(
        {
            "unique_service_names": V(
                "unique_array_values", array_path="services", field="name"
            )
        }
    )
    workspace.write_file(
        "app.yaml",
        "services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: 8081\n"
        "  - name: api\n    port: 8082\n",
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf(
            "app.yaml",
            "unique_service_names",
            "duplicate values for field 'name' in array at 'services': api",
        )
    ]


def test_cp5_example6_multiple_files_multiple_failures(run, workspace):
    workspace.write_rules(
        {
            "require_environment": V("require_keys", keys=["environment"]),
            "validate_env_values": V(
                "validate_value",
                key="environment",
                constraint={"enum": ["development", "production"]},
            ),
        }
    )
    workspace.write_file("app.yaml", "timeout: 30\n")
    workspace.write_file("worker.yaml", "environment: testing\n")
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "require_environment", "missing required key: environment"),
        vf(
            "worker.yaml",
            "validate_env_values",
            "value 'testing' at key 'environment' not in allowed values: "
            "[development, production]",
        ),
    ]
    assert snapshot(workspace) == before


def test_cp5_example7_validation_passes_transformations_apply(run, workspace):
    workspace.write_rules(
        {
            "require_environment": V("require_keys", keys=["environment"]),
            "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
        }
    )
    f = workspace.write_file("app.yaml", "environment: production\nregion: us-east-1\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.yaml", ["set_region"])]
    assert load_yaml(f.read_text()) == {"environment": "production", "region": "us-west-2"}


def test_cp5_example8_validation_with_inheritance(run, workspace):
    workspace.write_rules({"require_timeout": V("require_keys", keys=["timeout"])})
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", "timeout: 30\n")
    f = workspace.write_file("app.yaml", "extends: base.yaml\nenvironment: production\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.yaml", [])]
    assert load_yaml(f.read_text()) == {"environment": "production", "timeout": 30}


def test_cp5_example9_failure_prevents_all_changes(run, workspace):
    workspace.write_rules(
        {
            "validate_port": V("validate_type", key="port", expected_type="number"),
            "set_environment": {
                "type": "replace_value",
                "key": "environment",
                "value": "production",
            },
        }
    )
    workspace.write_file("app.yaml", 'port: "8080"\nenvironment: development\n')
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "validate_port", "expected type number at key 'port', got string")
    ]
    assert snapshot(workspace) == before


def test_cp5_example10_pattern(run, workspace):
    workspace.write_rules(
        {
            "validate_service_name": V(
                "validate_value",
                key="service.name",
                constraint={"pattern": "^[a-z][a-z0-9-]*$"},
            )
        }
    )
    workspace.write_file("app.yaml", "service:\n  name: MyService123\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf(
            "app.yaml",
            "validate_service_name",
            "value 'MyService123' at key 'service.name' does not match pattern: "
            "^[a-z][a-z0-9-]*$",
        )
    ]


def test_cp5_example11_array_wildcard_type(run, workspace):
    workspace.write_rules(
        {
            "validate_endpoint_types": V(
                "validate_type", key="services[*].port", expected_type="number"
            )
        }
    )
    workspace.write_file(
        "app.yaml",
        'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n',
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf(
            "app.yaml",
            "validate_endpoint_types",
            "expected type number at key 'services[1].port', got string",
        )
    ]


def test_cp5_example12_length_min(run, workspace):
    workspace.write_rules(
        {
            "validate_name_length": V(
                "validate_value",
                key="app.name",
                constraint={"length_min": 3, "length_max": 20},
            )
        }
    )
    workspace.write_file("app.yaml", "app:\n  name: ab\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf(
            "app.yaml",
            "validate_name_length",
            "value at key 'app.name' length 2 is less than min length: 3",
        )
    ]


# ============================================================ additional behavior


def test_require_keys_all_missing_keys_reported(run, workspace):
    workspace.write_rules(
        {"req": V("require_keys", keys=["database.host", "database.port", "timeout"])}
    )
    workspace.write_file("app.json", json.dumps({"other": 1}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    errors = sorted(e["error"] for e in r.events)
    assert all(e["event"] == "validation_failed" for e in r.events)
    assert all(e["file"] == "app.json" and e["rule"] == "req" for e in r.events)
    assert "missing required key: timeout" in errors
    assert "missing required key: database.host" in errors


def test_require_keys_null_value_counts_as_present(run, workspace):
    workspace.write_rules({"req": V("require_keys", keys=["a.b"])})
    workspace.write_file("app.json", json.dumps({"a": {"b": None}}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_validation_only_rules_pass_no_events(run, workspace):
    workspace.write_rules(
        {
            "req": V("require_keys", keys=["timeout"]),
            "typ": V("validate_type", key="timeout", expected_type="number"),
        }
    )
    f = workspace.write_file("app.yaml", "timeout: 30\n")
    before = f.read_bytes()
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []
    assert f.read_bytes() == before


@pytest.mark.parametrize(
    "value,expected,actual",
    [
        ("hello", "number", "string"),
        (1, "string", "number"),
        (1.5, "string", "number"),
        (True, "number", "boolean"),
        (False, "string", "boolean"),
        ([1, 2], "object", "array"),
        ({"a": 1}, "array", "object"),
        (None, "string", "null"),
        ("x", "null", "string"),
    ],
)
def test_validate_type_mismatch_reports_actual_type(run, workspace, value, expected, actual):
    workspace.write_rules({"t": V("validate_type", key="k", expected_type=expected)})
    workspace.write_file("app.json", json.dumps({"k": value}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.json", "t", "expected type %s at key 'k', got %s" % (expected, actual))
    ]


@pytest.mark.parametrize(
    "value,expected",
    [
        ("s", "string"),
        (3, "number"),
        (3.25, "number"),
        (True, "boolean"),
        ([], "array"),
        ({}, "object"),
        (None, "null"),
    ],
)
def test_validate_type_match_passes(run, workspace, value, expected):
    workspace.write_rules({"t": V("validate_type", key="k", expected_type=expected)})
    workspace.write_file("app.json", json.dumps({"k": value}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_boolean_is_not_number(run, workspace):
    workspace.write_rules({"t": V("validate_type", key="flag", expected_type="number")})
    workspace.write_file("app.yaml", "flag: true\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "t", "expected type number at key 'flag', got boolean")
    ]


def test_validate_type_skips_missing_key(run, workspace):
    workspace.write_rules(
        {
            "t": V("validate_type", key="timeout", expected_type="number"),
            "v": V("validate_value", key="env", constraint={"enum": ["prod"]}),
            "u": V("unique_array_values", array_path="services", field="name"),
        }
    )
    workspace.write_file("app.yaml", "region: us\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_validate_value_min_violation(run, workspace):
    workspace.write_rules(
        {"v": V("validate_value", key="timeout", constraint={"min": 10, "max": 300})}
    )
    workspace.write_file("app.json", json.dumps({"timeout": 5}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert len(r.events) == 1
    e = r.events[0]
    assert e["event"] == "validation_failed" and e["rule"] == "v" and e["file"] == "app.json"
    assert "5" in e["error"] and "timeout" in e["error"] and "10" in e["error"]


def test_validate_value_bounds_inclusive(run, workspace):
    workspace.write_rules(
        {"v": V("validate_value", key="timeout", constraint={"min": 10, "max": 300})}
    )
    workspace.write_file("a.json", json.dumps({"timeout": 10}))
    workspace.write_file("b.json", json.dumps({"timeout": 300}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_validate_value_length_max_and_arrays(run, workspace):
    workspace.write_rules(
        {
            "v": V(
                "validate_value",
                key="items",
                constraint={"length_min": 1, "length_max": 2},
            )
        }
    )
    workspace.write_file("ok.json", json.dumps({"items": [1, 2]}))
    workspace.write_file("bad.json", json.dumps({"items": [1, 2, 3]}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert len(r.events) == 1
    e = r.events[0]
    assert e["event"] == "validation_failed" and e["file"] == "bad.json" and e["rule"] == "v"
    assert "items" in e["error"] and "3" in e["error"] and "2" in e["error"]


def test_validate_value_pattern_converts_to_string(run, workspace):
    workspace.write_rules(
        {"v": V("validate_value", key="port", constraint={"pattern": "^[0-9]{4}$"})}
    )
    workspace.write_file("ok.json", json.dumps({"port": 8080}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_validate_value_all_constraints_pass(run, workspace):
    workspace.write_rules(
        {
            "v": V(
                "validate_value",
                key="name",
                constraint={
                    "enum": ["alpha", "beta"],
                    "pattern": "^[a-z]+$",
                    "length_min": 3,
                    "length_max": 10,
                },
            )
        }
    )
    workspace.write_file("app.yaml", "name: alpha\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_validate_value_and_logic_one_fails(run, workspace):
    workspace.write_rules(
        {
            "v": V(
                "validate_value",
                key="name",
                constraint={"pattern": "^[a-z]+$", "length_min": 3},
            )
        }
    )
    workspace.write_file("app.yaml", "name: Abcdef\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "v", "value 'Abcdef' at key 'name' does not match pattern: ^[a-z]+$")
    ]


def test_unique_array_values_no_duplicates_passes(run, workspace):
    workspace.write_rules(
        {"u": V("unique_array_values", array_path="services", field="name")}
    )
    workspace.write_file(
        "app.json", json.dumps({"services": [{"name": "a"}, {"name": "b"}]})
    )
    workspace.write_file("empty.json", json.dumps({"services": []}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_unique_array_values_nested_path(run, workspace):
    workspace.write_rules(
        {"u": V("unique_array_values", array_path="app.endpoints", field="id")}
    )
    workspace.write_file(
        "app.json",
        json.dumps({"app": {"endpoints": [{"id": "x"}, {"id": "y"}, {"id": "x"}]}}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.json", "u", "duplicate values for field 'id' in array at 'app.endpoints': x")
    ]


def test_validation_errors_lexicographic_rule_order(run, workspace):
    workspace.write_rules(
        {
            "z_type": V("validate_type", key="port", expected_type="number"),
            "a_req": V("require_keys", keys=["environment"]),
            "m_enum": V("validate_value", key="region", constraint={"enum": ["eu"]}),
        }
    )
    workspace.write_file("app.yaml", 'port: "80"\nregion: us\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert [e["rule"] for e in r.events] == ["a_req", "m_enum", "z_type"]
    assert all(e["event"] == "validation_failed" for e in r.events)


def test_validation_failure_in_one_file_blocks_other_files(run, workspace):
    workspace.write_rules(
        {
            "req": V("require_keys", keys=["environment"]),
            "set_region": {"type": "replace_value", "key": "region", "value": "eu"},
        }
    )
    workspace.write_file("good.yaml", "environment: prod\nregion: us\n")
    workspace.write_file("sub/bad.yaml", "region: us\n")
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [vf("sub/bad.yaml", "req", "missing required key: environment")]
    assert snapshot(workspace) == before


def test_validation_failure_blocks_relocation(run, workspace):
    workspace.write_rules(
        {
            "req": V("require_keys", keys=["environment"]),
            "move": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "*.yaml",
                "destination": "moved/",
            },
        }
    )
    workspace.write_file("app.yaml", "region: us\n")
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [vf("app.yaml", "req", "missing required key: environment")]
    assert snapshot(workspace) == before


def test_validation_runs_before_transformations(run, workspace):
    # The transformation would fix the value, but validation sees the original.
    workspace.write_rules(
        {
            "fix_port": {"type": "replace_value", "key": "port", "value": 8080},
            "validate_port": V("validate_type", key="port", expected_type="number"),
        }
    )
    workspace.write_file("app.yaml", 'port: "8080"\n')
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.yaml", "validate_port", "expected type number at key 'port', got string")
    ]
    assert snapshot(workspace) == before


def test_validation_with_inheritance_failure_uses_parent_value(run, workspace):
    workspace.write_rules(
        {"t": V("validate_type", key="timeout", expected_type="number")}
    )
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", 'timeout: "thirty"\n')
    workspace.write_file("app.yaml", "extends: base.yaml\nenv: prod\n")
    before = snapshot(workspace)
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 1
    events = r.events
    assert all(e["event"] == "validation_failed" for e in events)
    assert vf(
        "app.yaml", "t", "expected type number at key 'timeout', got string"
    ) in events
    assert snapshot(workspace) == before


def test_validation_json_and_toml_files(run, workspace):
    workspace.write_rules({"req": V("require_keys", keys=["database.port"])})
    workspace.write_file("a.json", json.dumps({"database": {"host": "h"}}))
    workspace.write_file("b.toml", '[database]\nhost = "h"\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert sort_events(r.events) == sort_events(
        [
            vf("a.json", "req", "missing required key: database.port"),
            vf("b.toml", "req", "missing required key: database.port"),
        ]
    )


def test_wildcard_value_constraint_reports_index(run, workspace):
    workspace.write_rules(
        {
            "v": V(
                "validate_value",
                key="services[*].port",
                constraint={"max": 9000},
            )
        }
    )
    workspace.write_file(
        "app.json",
        json.dumps({"services": [{"port": 80}, {"port": 9500}, {"port": 100}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert r.events == [
        vf("app.json", "v", "value 9500 at key 'services[1].port' exceeds max: 9000")
    ]


def test_wildcard_multiple_failures_all_reported(run, workspace):
    workspace.write_rules(
        {"t": V("validate_type", key="services[*].port", expected_type="number")}
    )
    workspace.write_file(
        "app.json",
        json.dumps({"services": [{"port": "1"}, {"port": 2}, {"port": "3"}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert sort_events(r.events) == sort_events(
        [
            vf("app.json", "t", "expected type number at key 'services[0].port', got string"),
            vf("app.json", "t", "expected type number at key 'services[2].port', got string"),
        ]
    )
