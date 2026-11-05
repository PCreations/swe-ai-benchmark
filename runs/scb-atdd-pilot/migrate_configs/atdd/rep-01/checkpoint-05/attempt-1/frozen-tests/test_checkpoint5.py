"""Acceptance tests for checkpoint 5: validation rules (scope: "validation")."""

import json

from conftest import _run, load_toml, load_yaml


def _fail(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def _updated(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def _migrate_inh(workspace, inheritance):
    inh = workspace.root / "inheritance.json"
    inh.write_text(json.dumps(inheritance), encoding="utf-8")
    return _run([workspace.rules, workspace.configs, "--inheritance", inh])


def _only_validation(events):
    return all(e.get("event") == "validation_failed" for e in events)


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_require_keys(workspace):
    workspace.write_rules(
        {
            "require_database": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["database.host", "database.port"],
            }
        }
    )
    before = "database:\n  host: localhost\ntimeout: 30\n"
    workspace.write("app.yaml", before)
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("app.yaml", "require_database", "missing required key: database.port")
    ]
    assert workspace.read("app.yaml") == before


def test_example2_validate_type(workspace):
    workspace.write_rules(
        {
            "check_timeout_type": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            }
        }
    )
    workspace.write("app.yaml", 'timeout: "30"\nregion: us-west-2\n')
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "check_timeout_type",
            "expected type number at key 'timeout', got string",
        )
    ]


def test_example3_enum(workspace):
    workspace.write_rules(
        {
            "validate_environment": {
                "type": "validate_value",
                "scope": "validation",
                "key": "environment",
                "constraint": {"enum": ["development", "staging", "production"]},
            }
        }
    )
    workspace.write("app.yaml", "environment: testing\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "validate_environment",
            "value 'testing' at key 'environment' not in allowed values: "
            "[development, staging, production]",
        )
    ]


def test_example4_max(workspace):
    workspace.write_rules(
        {
            "validate_timeout": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 10, "max": 300},
            }
        }
    )
    workspace.write("app.yaml", "timeout: 500\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300")
    ]


def test_example5_unique_array_values(workspace):
    workspace.write_rules(
        {
            "unique_service_names": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "services",
                "field": "name",
            }
        }
    )
    workspace.write(
        "app.yaml",
        "services:\n"
        "  - name: api\n    port: 8080\n"
        "  - name: worker\n    port: 8081\n"
        "  - name: api\n    port: 8082\n",
    )
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "unique_service_names",
            "duplicate values for field 'name' in array at 'services': api",
        )
    ]


def test_example6_multiple_files_multiple_failures(workspace):
    workspace.write_rules(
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
    workspace.write("app.yaml", "timeout: 30\n")
    workspace.write("worker.yaml", "environment: testing\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("app.yaml", "require_environment", "missing required key: environment"),
        _fail(
            "worker.yaml",
            "validate_env_values",
            "value 'testing' at key 'environment' not in allowed values: "
            "[development, production]",
        ),
    ]


def test_example7_validation_passes_transformations_apply(workspace):
    workspace.write_rules(
        {
            "require_environment": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["environment"],
            },
            "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
        }
    )
    workspace.write("app.yaml", "environment: production\nregion: us-east-1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_updated("app.yaml", ["set_region"])]
    assert load_yaml(workspace.read("app.yaml")) == {
        "environment": "production",
        "region": "us-west-2",
    }


def test_example8_validation_with_inheritance(workspace):
    workspace.write_rules(
        {
            "require_timeout": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["timeout"],
            }
        }
    )
    workspace.write("base.yaml", "timeout: 30\n")
    workspace.write("app.yaml", "extends: base.yaml\nenvironment: production\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == [_updated("app.yaml", [])]
    assert load_yaml(workspace.read("app.yaml")) == {
        "environment": "production",
        "timeout": 30,
    }


def test_example9_validation_failure_prevents_changes(workspace):
    workspace.write_rules(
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
    before = 'port: "8080"\nenvironment: development\n'
    workspace.write("app.yaml", before)
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "validate_port",
            "expected type number at key 'port', got string",
        )
    ]
    assert workspace.read("app.yaml") == before


def test_example10_pattern(workspace):
    workspace.write_rules(
        {
            "validate_service_name": {
                "type": "validate_value",
                "scope": "validation",
                "key": "service.name",
                "constraint": {"pattern": "^[a-z][a-z0-9-]*$"},
            }
        }
    )
    workspace.write("app.yaml", "service:\n  name: MyService123\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "validate_service_name",
            "value 'MyService123' at key 'service.name' does not match pattern: "
            "^[a-z][a-z0-9-]*$",
        )
    ]


def test_example11_array_wildcard_type(workspace):
    workspace.write_rules(
        {
            "validate_endpoint_types": {
                "type": "validate_type",
                "scope": "validation",
                "key": "services[*].port",
                "expected_type": "number",
            }
        }
    )
    workspace.write(
        "app.yaml",
        "services:\n"
        "  - name: api\n    port: 8080\n"
        '  - name: worker\n    port: "8081"\n',
    )
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "validate_endpoint_types",
            "expected type number at key 'services[1].port', got string",
        )
    ]


def test_example12_length_min(workspace):
    workspace.write_rules(
        {
            "validate_name_length": {
                "type": "validate_value",
                "scope": "validation",
                "key": "app.name",
                "constraint": {"length_min": 3, "length_max": 20},
            }
        }
    )
    workspace.write("app.yaml", "app:\n  name: ab\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "validate_name_length",
            "value at key 'app.name' length 2 is less than min length: 3",
        )
    ]


# ---------------------------------------------------------------------------
# Additional behaviour
# ---------------------------------------------------------------------------


def test_require_keys_reports_each_missing_key(workspace):
    workspace.write_rules(
        {
            "req": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["database.host", "database.port", "timeout"],
            }
        }
    )
    workspace.write("app.json", json.dumps({"database": {"port": 5432}}))
    r = workspace.migrate()
    assert r.returncode == 1
    assert sorted(e["error"] for e in r.events) == [
        "missing required key: database.host",
        "missing required key: timeout",
    ]
    assert all(e["file"] == "app.json" and e["rule"] == "req" for e in r.events)


def test_validation_passes_no_events_no_changes(workspace):
    workspace.write_rules(
        {
            "req": {"type": "require_keys", "scope": "validation", "keys": ["a.b"]},
            "typ": {
                "type": "validate_type",
                "scope": "validation",
                "key": "a.b",
                "expected_type": "number",
            },
        }
    )
    before = json.dumps({"a": {"b": 1}}, indent=2) + "\n"
    workspace.write("app.json", before)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("app.json") == before


def test_validate_type_all_types_pass(workspace):
    types = {
        "s": "string",
        "i": "number",
        "f": "number",
        "b": "boolean",
        "arr": "array",
        "obj": "object",
        "n": "null",
    }
    workspace.write_rules(
        {
            "t_" + k: {
                "type": "validate_type",
                "scope": "validation",
                "key": k,
                "expected_type": t,
            }
            for k, t in types.items()
        }
    )
    workspace.write(
        "app.json",
        json.dumps(
            {"s": "x", "i": 3, "f": 1.5, "b": True, "arr": [1], "obj": {"k": 1}, "n": None}
        ),
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_validate_type_mismatch_type_names(workspace):
    workspace.write_rules(
        {
            "a_rule": {
                "type": "validate_type",
                "scope": "validation",
                "key": "num",
                "expected_type": "string",
            },
            "b_rule": {
                "type": "validate_type",
                "scope": "validation",
                "key": "arr",
                "expected_type": "object",
            },
            "c_rule": {
                "type": "validate_type",
                "scope": "validation",
                "key": "obj",
                "expected_type": "array",
            },
            "d_rule": {
                "type": "validate_type",
                "scope": "validation",
                "key": "nul",
                "expected_type": "string",
            },
            "e_rule": {
                "type": "validate_type",
                "scope": "validation",
                "key": "flag",
                "expected_type": "number",
            },
        }
    )
    workspace.write(
        "app.json",
        json.dumps({"num": 5, "arr": [1], "obj": {"x": 1}, "nul": None, "flag": True}),
    )
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("app.json", "a_rule", "expected type string at key 'num', got number"),
        _fail("app.json", "b_rule", "expected type object at key 'arr', got array"),
        _fail("app.json", "c_rule", "expected type array at key 'obj', got object"),
        _fail("app.json", "d_rule", "expected type string at key 'nul', got null"),
        _fail("app.json", "e_rule", "expected type number at key 'flag', got boolean"),
    ]


def test_validate_type_missing_key_skipped(workspace):
    workspace.write_rules(
        {
            "t": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            },
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "environment",
                "constraint": {"enum": ["prod"]},
            },
            "u": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "services",
                "field": "name",
            },
        }
    )
    workspace.write("app.yaml", "other: 1\nservices: []\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_rules_applied_in_lexicographic_order(workspace):
    workspace.write_rules(
        {
            "zeta": {"type": "require_keys", "scope": "validation", "keys": ["z"]},
            "alpha": {"type": "require_keys", "scope": "validation", "keys": ["a"]},
            "mid": {"type": "require_keys", "scope": "validation", "keys": ["m"]},
        }
    )
    workspace.write("app.yaml", "x: 1\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert [e["rule"] for e in r.events] == ["alpha", "mid", "zeta"]
    assert [e["error"] for e in r.events] == [
        "missing required key: a",
        "missing required key: m",
        "missing required key: z",
    ]


def test_collects_errors_across_all_files_and_formats(workspace):
    workspace.write_rules(
        {
            "req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]},
            "set": {"type": "replace_value", "key": "region", "value": "eu"},
        }
    )
    workspace.write("a.json", json.dumps({"region": "us"}))
    workspace.write("b.toml", 'region = "us"\n')
    workspace.write("c.yaml", "region: us\ntimeout: 3\n")
    workspace.write("sub/d.yaml", "region: us\n")
    before = {p: workspace.read(p) for p in ["a.json", "b.toml", "c.yaml", "sub/d.yaml"]}
    r = workspace.migrate()
    assert r.returncode == 1
    assert _only_validation(r.events)
    assert sorted((e["file"], e["rule"], e["error"]) for e in r.events) == [
        ("a.json", "req", "missing required key: timeout"),
        ("b.toml", "req", "missing required key: timeout"),
        ("sub/d.yaml", "req", "missing required key: timeout"),
    ]
    for p, text in before.items():
        assert workspace.read(p) == text


def test_validation_failure_blocks_relocation(workspace):
    workspace.write_rules(
        {
            "req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]},
            "move": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            },
        }
    )
    workspace.write("services/api/config.yaml", "port: 8080\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("services/api/config.yaml", "req", "missing required key: timeout")
    ]
    assert (workspace.configs / "services/api/config.yaml").is_file()
    assert not (workspace.configs / "configs/api.yaml").exists()


def test_validation_passes_relocation_applies(workspace):
    workspace.write_rules(
        {
            "req": {"type": "require_keys", "scope": "validation", "keys": ["port"]},
            "move": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            },
        }
    )
    workspace.write("services/api/config.yaml", "port: 8080\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == [
        {"event": "file_relocated", "from": "services/api/config.yaml", "to": "configs/api.yaml"}
    ]


def test_validation_runs_before_transformations(workspace):
    # The transformation would add the key, but validation sees the original.
    workspace.write_rules(
        {
            "add": {"type": "replace_value", "key": "timeout", "value": 30},
            "req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]},
        }
    )
    workspace.write("app.json", json.dumps({"name": "x"}))
    r = workspace.migrate()
    # Either way the original lacks timeout -> must fail regardless of whether
    # replace_value would create it.
    assert r.returncode == 1
    assert r.events == [_fail("app.json", "req", "missing required key: timeout")]
    assert json.loads(workspace.read("app.json")) == {"name": "x"}


def test_validation_with_inheritance_parent_value_fails(workspace):
    workspace.write_rules(
        {
            "t": {
                "type": "validate_type",
                "scope": "validation",
                "key": "timeout",
                "expected_type": "number",
            }
        }
    )
    workspace.write("base.yaml", 'timeout: "slow"\n')
    workspace.write("app.yaml", "extends: base.yaml\nname: app\n")
    before_app = workspace.read("app.yaml")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 1
    assert _only_validation(r.events)
    assert _fail("app.yaml", "t", "expected type number at key 'timeout', got string") in r.events
    # Inheritance must not have been written to disk.
    assert workspace.read("app.yaml") == before_app


def test_min_violation(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 10, "max": 300},
            }
        }
    )
    workspace.write("app.yaml", "timeout: 5\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert len(r.events) == 1
    e = r.events[0]
    assert e["event"] == "validation_failed" and e["file"] == "app.yaml" and e["rule"] == "v"
    assert "value 5 at key 'timeout'" in e["error"]
    assert "min: 10" in e["error"]


def test_min_max_boundaries_inclusive(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "timeout",
                "constraint": {"min": 10, "max": 300},
            }
        }
    )
    workspace.write("a.yaml", "timeout: 10\n")
    workspace.write("b.yaml", "timeout: 300\n")
    workspace.write("c.yaml", "timeout: 55.5\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_length_max_violation_on_array(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "hosts",
                "constraint": {"length_max": 2},
            }
        }
    )
    workspace.write("app.json", json.dumps({"hosts": ["a", "b", "c"]}))
    r = workspace.migrate()
    assert r.returncode == 1
    assert len(r.events) == 1
    e = r.events[0]
    assert e["rule"] == "v" and e["file"] == "app.json"
    assert "key 'hosts'" in e["error"]
    assert "length 3" in e["error"]
    assert "2" in e["error"]


def test_length_within_bounds_passes(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "name",
                "constraint": {"length_min": 3, "length_max": 5},
            }
        }
    )
    workspace.write("a.yaml", "name: abc\n")
    workspace.write("b.yaml", "name: abcde\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_pattern_converts_value_to_string(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "port",
                "constraint": {"pattern": "^[0-9]{4}$"},
            }
        }
    )
    workspace.write("app.yaml", "port: 8080\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_enum_value_allowed_passes(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "environment",
                "constraint": {"enum": ["development", "production"]},
            }
        }
    )
    workspace.write("app.toml", 'environment = "production"\n')
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_multiple_constraints_only_failing_reported(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "name",
                "constraint": {"pattern": "^[a-z]+$", "length_min": 3},
            }
        }
    )
    workspace.write("app.yaml", "name: Invalid123\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.yaml",
            "v",
            "value 'Invalid123' at key 'name' does not match pattern: ^[a-z]+$",
        )
    ]


def test_unique_array_values_pass(workspace):
    workspace.write_rules(
        {
            "u": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "app.services",
                "field": "name",
            }
        }
    )
    workspace.write(
        "app.json",
        json.dumps({"app": {"services": [{"name": "api"}, {"name": "worker"}]}}),
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.events == []


def test_unique_array_values_nested_path_duplicate(workspace):
    workspace.write_rules(
        {
            "u": {
                "type": "unique_array_values",
                "scope": "validation",
                "array_path": "app.services",
                "field": "name",
            }
        }
    )
    workspace.write(
        "app.json",
        json.dumps(
            {"app": {"services": [{"name": "db"}, {"name": "api"}, {"name": "db"}]}}
        ),
    )
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail(
            "app.json",
            "u",
            "duplicate values for field 'name' in array at 'app.services': db",
        )
    ]


def test_wildcard_validate_value_reports_index(workspace):
    workspace.write_rules(
        {
            "v": {
                "type": "validate_value",
                "scope": "validation",
                "key": "services[*].port",
                "constraint": {"max": 9000},
            }
        }
    )
    workspace.write(
        "app.json",
        json.dumps({"services": [{"port": 80}, {"port": 8080}, {"port": 9500}]}),
    )
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("app.json", "v", "value 9500 at key 'services[2].port' exceeds max: 9000")
    ]


def test_wildcard_require_keys_reports_index(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "require_keys",
                "scope": "validation",
                "keys": ["services[*].port"],
            }
        }
    )
    workspace.write(
        "app.json",
        json.dumps({"services": [{"port": 80}, {"name": "x"}]}),
    )
    r = workspace.migrate()
    assert r.returncode == 1
    assert len(r.events) == 1
    assert r.events[0]["rule"] == "r"
    assert "services[1].port" in r.events[0]["error"]
    assert r.events[0]["error"].startswith("missing required key: ")


def test_validation_toml_type_check(workspace):
    workspace.write_rules(
        {
            "t": {
                "type": "validate_type",
                "scope": "validation",
                "key": "server.port",
                "expected_type": "number",
            }
        }
    )
    before = '[server]\nport = "80"\n'
    workspace.write("app.toml", before)
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.events == [
        _fail("app.toml", "t", "expected type number at key 'server.port', got string")
    ]
    assert workspace.read("app.toml") == before
    assert load_toml(before)["server"]["port"] == "80"
