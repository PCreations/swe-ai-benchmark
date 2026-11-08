"""Acceptance tests for checkpoint 5: validation rules (scope: "validation")."""

import json

import pytest

from helpers import events, load_yaml, run_migrate, write_file, write_rules


@pytest.fixture
def ws(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    return tmp_path, configs


def _vf(f, rule, error):
    return {"event": "validation_failed", "file": f, "rule": rule, "error": error}


def _snapshot(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _assert_failed(res, configs, before):
    assert res.returncode == 1, (res.stdout, res.stderr)
    evs = events(res.stdout)
    assert evs, "expected validation_failed events"
    assert all(e["event"] == "validation_failed" for e in evs), evs
    assert _snapshot(configs) == before, "files must not be modified"
    return evs


def _run(tmp, configs, rules, *extra):
    r = write_rules(tmp / "rules.json", rules)
    before = _snapshot(configs)
    return run_migrate(r, configs, *extra), before


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_require_keys(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "database:\n  host: localhost\ntimeout: 30\n")
    res, before = _run(tmp, configs, {
        "require_database": {
            "type": "require_keys", "scope": "validation",
            "keys": ["database.host", "database.port"],
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "require_database", "missing required key: database.port")]


def test_example2_validate_type(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", 'timeout: "30"\nregion: us-west-2\n')
    res, before = _run(tmp, configs, {
        "check_timeout_type": {
            "type": "validate_type", "scope": "validation",
            "key": "timeout", "expected_type": "number",
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "check_timeout_type",
                       "expected type number at key 'timeout', got string")]


def test_example3_enum(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "environment: testing\n")
    res, before = _run(tmp, configs, {
        "validate_environment": {
            "type": "validate_value", "scope": "validation", "key": "environment",
            "constraint": {"enum": ["development", "staging", "production"]},
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf(
        "app.yaml", "validate_environment",
        "value 'testing' at key 'environment' not in allowed values: [development, staging, production]",
    )]


def test_example4_max(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "timeout: 500\n")
    res, before = _run(tmp, configs, {
        "validate_timeout": {
            "type": "validate_value", "scope": "validation", "key": "timeout",
            "constraint": {"min": 10, "max": 300},
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300")]


def test_example5_unique_array_values(ws):
    tmp, configs = ws
    write_file(
        configs, "app.yaml",
        "services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: 8081\n"
        "  - name: api\n    port: 8082\n",
    )
    res, before = _run(tmp, configs, {
        "unique_service_names": {
            "type": "unique_array_values", "scope": "validation",
            "array_path": "services", "field": "name",
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "unique_service_names",
                       "duplicate values for field 'name' in array at 'services': api")]


def test_example6_multiple_files_multiple_failures(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "timeout: 30\n")
    write_file(configs, "worker.yaml", "environment: testing\n")
    res, before = _run(tmp, configs, {
        "require_environment": {
            "type": "require_keys", "scope": "validation", "keys": ["environment"],
        },
        "validate_env_values": {
            "type": "validate_value", "scope": "validation", "key": "environment",
            "constraint": {"enum": ["development", "production"]},
        },
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [
        _vf("app.yaml", "require_environment", "missing required key: environment"),
        _vf("worker.yaml", "validate_env_values",
            "value 'testing' at key 'environment' not in allowed values: [development, production]"),
    ]


def test_example7_validation_passes_transformations_apply(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "environment: production\nregion: us-east-1\n")
    res, _ = _run(tmp, configs, {
        "require_environment": {
            "type": "require_keys", "scope": "validation", "keys": ["environment"],
        },
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    })
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_region"]}
    ]
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "environment": "production", "region": "us-west-2",
    }


def test_example8_validation_with_inheritance(ws):
    tmp, configs = ws
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
    write_file(configs, "base.yaml", "timeout: 30\n")
    write_file(configs, "app.yaml", "extends: base.yaml\nenvironment: production\n")
    res, _ = _run(tmp, configs, {
        "require_timeout": {
            "type": "require_keys", "scope": "validation", "keys": ["timeout"],
        }
    }, "--inheritance", inh)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": []}
    ]
    data = load_yaml((configs / "app.yaml").read_text())
    assert data["timeout"] == 30
    assert data["environment"] == "production"


def test_example9_validation_failure_prevents_all_changes(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", 'port: "8080"\nenvironment: development\n')
    res, before = _run(tmp, configs, {
        "validate_port": {
            "type": "validate_type", "scope": "validation",
            "key": "port", "expected_type": "number",
        },
        "set_environment": {"type": "replace_value", "key": "environment", "value": "production"},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "validate_port",
                       "expected type number at key 'port', got string")]


def test_example10_pattern(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "service:\n  name: MyService123\n")
    res, before = _run(tmp, configs, {
        "validate_service_name": {
            "type": "validate_value", "scope": "validation", "key": "service.name",
            "constraint": {"pattern": "^[a-z][a-z0-9-]*$"},
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf(
        "app.yaml", "validate_service_name",
        "value 'MyService123' at key 'service.name' does not match pattern: ^[a-z][a-z0-9-]*$",
    )]


def test_example11_array_wildcard_type(ws):
    tmp, configs = ws
    write_file(
        configs, "app.yaml",
        'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n',
    )
    res, before = _run(tmp, configs, {
        "validate_endpoint_types": {
            "type": "validate_type", "scope": "validation",
            "key": "services[*].port", "expected_type": "number",
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "validate_endpoint_types",
                       "expected type number at key 'services[1].port', got string")]


def test_example12_length_min(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "app:\n  name: ab\n")
    res, before = _run(tmp, configs, {
        "validate_name_length": {
            "type": "validate_value", "scope": "validation", "key": "app.name",
            "constraint": {"length_min": 3, "length_max": 20},
        }
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "validate_name_length",
                       "value at key 'app.name' length 2 is less than min length: 3")]


# ---------------------------------------------------------------------------
# Additional behaviors
# ---------------------------------------------------------------------------


def test_all_validations_pass_only_validation_rules_no_output(ws):
    tmp, configs = ws
    content = "environment: production\ntimeout: 30\nname: svc\n"
    write_file(configs, "app.yaml", content)
    res, before = _run(tmp, configs, {
        "a_req": {"type": "require_keys", "scope": "validation", "keys": ["environment", "timeout"]},
        "b_type": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"},
        "c_val": {"type": "validate_value", "scope": "validation", "key": "timeout",
                  "constraint": {"min": 10, "max": 100}},
        "d_pat": {"type": "validate_value", "scope": "validation", "key": "name",
                  "constraint": {"pattern": "^[a-z]+$", "length_min": 3, "length_max": 5}},
    })
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert events(res.stdout) == []
    assert _snapshot(configs) == before


@pytest.mark.parametrize(
    "value_yaml,expected_type,ok,got",
    [
        ("hello", "string", True, None),
        ("42", "number", True, None),
        ("4.5", "number", True, None),
        ("true", "boolean", True, None),
        ("[1, 2]", "array", True, None),
        ("null", "null", True, None),
        ("hello", "number", False, "string"),
        ("42", "string", False, "number"),
        ("true", "string", False, "boolean"),
        ("[1, 2]", "object", False, "array"),
        ("null", "string", False, "null"),
    ],
)
def test_validate_type_variants(ws, value_yaml, expected_type, ok, got):
    tmp, configs = ws
    write_file(configs, "app.yaml", f"other: 1\nv: {value_yaml}\n")
    res, before = _run(tmp, configs, {
        "t": {"type": "validate_type", "scope": "validation", "key": "v",
              "expected_type": expected_type},
    })
    if ok:
        assert res.returncode == 0, (res.stdout, res.stderr)
        assert events(res.stdout) == []
    else:
        evs = _assert_failed(res, configs, before)
        assert evs == [_vf("app.yaml", "t",
                           f"expected type {expected_type} at key 'v', got {got}")]


def test_validate_type_object_json(ws):
    tmp, configs = ws
    write_file(configs, "app.json", json.dumps({"db": {"host": "x"}, "port": [1]}))
    res, before = _run(tmp, configs, {
        "a": {"type": "validate_type", "scope": "validation", "key": "db",
              "expected_type": "object"},
        "b": {"type": "validate_type", "scope": "validation", "key": "port",
              "expected_type": "number"},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.json", "b", "expected type number at key 'port', got array")]


def test_skip_when_key_missing_for_type_value_and_unique(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "other: 1\nservices: []\n")
    res, before = _run(tmp, configs, {
        "a": {"type": "validate_type", "scope": "validation", "key": "timeout",
              "expected_type": "number"},
        "b": {"type": "validate_value", "scope": "validation", "key": "environment",
              "constraint": {"enum": ["x"]}},
        "c": {"type": "unique_array_values", "scope": "validation",
              "array_path": "missing", "field": "name"},
        "d": {"type": "unique_array_values", "scope": "validation",
              "array_path": "services", "field": "name"},
    })
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert events(res.stdout) == []
    assert _snapshot(configs) == before


def test_min_violation(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "timeout: 5\n")
    res, before = _run(tmp, configs, {
        "v": {"type": "validate_value", "scope": "validation", "key": "timeout",
              "constraint": {"min": 10, "max": 300}},
    })
    evs = _assert_failed(res, configs, before)
    assert len(evs) == 1
    assert evs[0]["file"] == "app.yaml" and evs[0]["rule"] == "v"
    assert "timeout" in evs[0]["error"] and "10" in evs[0]["error"]


def test_min_max_boundaries_inclusive(ws):
    tmp, configs = ws
    write_file(configs, "a.yaml", "timeout: 10\n")
    write_file(configs, "b.yaml", "timeout: 300\n")
    res, _ = _run(tmp, configs, {
        "v": {"type": "validate_value", "scope": "validation", "key": "timeout",
              "constraint": {"min": 10, "max": 300}},
    })
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert events(res.stdout) == []


def test_length_max_violation_on_array(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "tags:\n  - a\n  - b\n  - c\n")
    res, before = _run(tmp, configs, {
        "v": {"type": "validate_value", "scope": "validation", "key": "tags",
              "constraint": {"length_max": 2}},
    })
    evs = _assert_failed(res, configs, before)
    assert len(evs) == 1
    assert evs[0]["rule"] == "v" and evs[0]["file"] == "app.yaml"
    assert "3" in evs[0]["error"] and "2" in evs[0]["error"]


def test_length_min_on_array(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "tags:\n  - a\n")
    res, before = _run(tmp, configs, {
        "v": {"type": "validate_value", "scope": "validation", "key": "tags",
              "constraint": {"length_min": 2}},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "v", "value at key 'tags' length 1 is less than min length: 2")]


def test_pattern_converts_number_to_string(ws):
    tmp, configs = ws
    write_file(configs, "ok.yaml", "code: 12345\n")
    write_file(configs, "bad.yaml", "code: 123\n")
    res, before = _run(tmp, configs, {
        "v": {"type": "validate_value", "scope": "validation", "key": "code",
              "constraint": {"pattern": "^[0-9]{5}$"}},
    })
    evs = _assert_failed(res, configs, before)
    assert len(evs) == 1
    assert evs[0]["file"] == "bad.yaml" and evs[0]["rule"] == "v"


def test_multiple_rules_same_file_lexicographic_order(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", 'timeout: "x"\nenvironment: bad\n')
    res, before = _run(tmp, configs, {
        "z_type": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"},
        "a_req": {"type": "require_keys", "scope": "validation", "keys": ["database.host"]},
        "m_enum": {"type": "validate_value", "scope": "validation", "key": "environment",
                   "constraint": {"enum": ["prod"]}},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [
        _vf("app.yaml", "a_req", "missing required key: database.host"),
        _vf("app.yaml", "m_enum",
            "value 'bad' at key 'environment' not in allowed values: [prod]"),
        _vf("app.yaml", "z_type", "expected type number at key 'timeout', got string"),
    ]


def test_require_keys_multiple_missing_reports_each(ws):
    tmp, configs = ws
    write_file(configs, "app.yaml", "other: 1\n")
    res, before = _run(tmp, configs, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["database.host", "timeout"]},
    })
    evs = _assert_failed(res, configs, before)
    errors = " | ".join(e["error"] for e in evs)
    assert all(e["rule"] == "req" and e["file"] == "app.yaml" for e in evs)
    assert "missing required key: database.host" in errors
    assert "timeout" in errors


def test_failure_in_one_file_prevents_changes_in_all_files(ws):
    tmp, configs = ws
    write_file(configs, "a.yaml", "environment: production\nregion: us-east-1\n")
    write_file(configs, "b.yaml", "region: us-east-1\n")
    write_file(configs, "c.json", json.dumps({"environment": "dev", "region": "x"}))
    res, before = _run(tmp, configs, {
        "require_env": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("b.yaml", "require_env", "missing required key: environment")]


def test_validation_failure_prevents_relocation(ws):
    tmp, configs = ws
    write_file(configs, "services/api/config.yaml", "port: 8080\n")
    res, before = _run(tmp, configs, {
        "move": {"type": "path_rename", "scope": "file",
                 "path_pattern": "services/$name/config.yaml", "new_path": "$name.yaml"},
        "req": {"type": "require_keys", "scope": "validation", "keys": ["name"]},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("services/api/config.yaml", "req", "missing required key: name")]


def test_validation_runs_before_transformations(ws):
    # Transformation would add the required key, but validation runs first.
    tmp, configs = ws
    write_file(configs, "app.yaml", "region: x\n")
    res, before = _run(tmp, configs, {
        "a_set": {"type": "replace_value", "key": "region", "value": "y"},
        "b_req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "c_rename": {"type": "rename_key", "from": "region", "to": "environment"},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "b_req", "missing required key: environment")]


def test_validation_uses_merged_config_type_from_parent(ws):
    tmp, configs = ws
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
    write_file(configs, "base.yaml", 'timeout: "30"\n')
    write_file(configs, "app.yaml", "extends: base.yaml\nenvironment: production\n")
    res, before = _run(tmp, configs, {
        "t": {"type": "validate_type", "scope": "validation", "key": "timeout",
              "expected_type": "number"},
    }, "--inheritance", inh)
    evs = _assert_failed(res, configs, before)
    assert sorted((e["file"], e["error"]) for e in evs) == [
        ("app.yaml", "expected type number at key 'timeout', got string"),
        ("base.yaml", "expected type number at key 'timeout', got string"),
    ]


def test_unique_array_values_nested_path_and_no_duplicates(ws):
    tmp, configs = ws
    write_file(
        configs, "ok.yaml",
        "app:\n  services:\n    - name: api\n    - name: worker\n",
    )
    write_file(
        configs, "bad.yaml",
        "app:\n  services:\n    - name: db\n    - name: db\n    - name: api\n",
    )
    res, before = _run(tmp, configs, {
        "u": {"type": "unique_array_values", "scope": "validation",
              "array_path": "app.services", "field": "name"},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("bad.yaml", "u",
                       "duplicate values for field 'name' in array at 'app.services': db")]


def test_wildcard_value_validation_reports_index(ws):
    tmp, configs = ws
    write_file(
        configs, "app.yaml",
        "services:\n  - port: 8080\n  - port: 80\n  - port: 9000\n",
    )
    res, before = _run(tmp, configs, {
        "v": {"type": "validate_value", "scope": "validation", "key": "services[*].port",
              "constraint": {"max": 8500}},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("app.yaml", "v", "value 9000 at key 'services[2].port' exceeds max: 8500")]


def test_validation_across_formats(ws):
    tmp, configs = ws
    write_file(configs, "a.json", json.dumps({"timeout": 30}))
    write_file(configs, "b.toml", 'timeout = "30"\n')
    write_file(configs, "c.yaml", "timeout: 30\n")
    res, before = _run(tmp, configs, {
        "t": {"type": "validate_type", "scope": "validation", "key": "timeout",
              "expected_type": "number"},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("b.toml", "t", "expected type number at key 'timeout', got string")]


def test_files_in_subdirectories_use_relative_paths(ws):
    tmp, configs = ws
    write_file(configs, "env/prod/app.yaml", "x: 1\n")
    res, before = _run(tmp, configs, {
        "r": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
    })
    evs = _assert_failed(res, configs, before)
    assert evs == [_vf("env/prod/app.yaml", "r", "missing required key: environment")]
