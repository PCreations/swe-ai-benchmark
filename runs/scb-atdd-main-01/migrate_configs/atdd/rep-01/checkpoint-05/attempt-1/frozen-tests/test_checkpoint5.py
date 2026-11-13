import json

import pytest

from conftest import events, run_migrate


def yaml_load(text):
    mod = pytest.importorskip("yaml")
    return mod.safe_load(text)


def write_files(base, files):
    for rel, content in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def snapshot(target):
    return {
        p.relative_to(target).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(target.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def run(tmp_path):
    """Write rules + files (+ optional inheritance/shared), run migrate.

    Returns (result, target, snapshot_before).
    """

    def _run(rules, files, inheritance=None, shared=None, raw_rules=None):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(raw_rules if raw_rules is not None else json.dumps(rules),
                              encoding="utf-8")
        target = tmp_path / "configs"
        target.mkdir()
        write_files(target, files)
        if shared:
            write_files(tmp_path / "shared", shared)
        before = snapshot(target)
        args = [rules_path, target]
        if inheritance is not None:
            inh_path = tmp_path / "inheritance.json"
            inh_path.write_text(json.dumps(inheritance), encoding="utf-8")
            args += ["--inheritance", inh_path]
        r = run_migrate(*args)
        return r, target, before

    return _run


def vf(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def assert_failed_unchanged(r, target, before):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert snapshot(target) == before
    evs = events(r.stdout)
    assert evs, "expected validation_failed events"
    assert all(e["event"] == "validation_failed" for e in evs), evs
    return evs


def sort_key(e):
    return (e["file"], e["rule"], e["error"])


# ===========================================================================
# Spec examples
# ===========================================================================

def test_cp5_ex1_require_keys(run):
    rules = {"require_database": {"type": "require_keys", "scope": "validation",
                                  "keys": ["database.host", "database.port"]}}
    r, target, before = run(rules, {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "require_database", "missing required key: database.port")]


def test_cp5_ex2_validate_type(run):
    rules = {"check_timeout_type": {"type": "validate_type", "scope": "validation",
                                    "key": "timeout", "expected_type": "number"}}
    r, target, before = run(rules, {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "check_timeout_type",
                      "expected type number at key 'timeout', got string")]


def test_cp5_ex3_enum(run):
    rules = {"validate_environment": {"type": "validate_value", "scope": "validation",
                                      "key": "environment",
                                      "constraint": {"enum": ["development", "staging", "production"]}}}
    r, target, before = run(rules, {"app.yaml": "environment: testing\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "validate_environment",
                      "value 'testing' at key 'environment' not in allowed values: "
                      "[development, staging, production]")]


def test_cp5_ex4_max(run):
    rules = {"validate_timeout": {"type": "validate_value", "scope": "validation",
                                  "key": "timeout", "constraint": {"min": 10, "max": 300}}}
    r, target, before = run(rules, {"app.yaml": "timeout: 500\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300")]


def test_cp5_ex5_unique_array_values(run):
    rules = {"unique_service_names": {"type": "unique_array_values", "scope": "validation",
                                      "array_path": "services", "field": "name"}}
    src = ("services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: 8081\n"
           "  - name: api\n    port: 8082\n")
    r, target, before = run(rules, {"app.yaml": src})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "unique_service_names",
                      "duplicate values for field 'name' in array at 'services': api")]


def test_cp5_ex6_multiple_files_multiple_failures(run):
    rules = {
        "require_environment": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "validate_env_values": {"type": "validate_value", "scope": "validation", "key": "environment",
                                "constraint": {"enum": ["development", "production"]}},
    }
    r, target, before = run(rules, {"app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [
        vf("app.yaml", "require_environment", "missing required key: environment"),
        vf("worker.yaml", "validate_env_values",
           "value 'testing' at key 'environment' not in allowed values: [development, production]"),
    ]


def test_cp5_ex7_validation_passes_transformations_apply(run):
    rules = {
        "require_environment": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }
    r, target, _ = run(rules, {"app.yaml": "environment: production\nregion: us-east-1\n"})
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "app.yaml").read_text()) == {"environment": "production",
                                                             "region": "us-west-2"}
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.yaml",
                                 "rules_applied": ["set_region"]}]


def test_cp5_ex8_validation_with_inheritance(run):
    rules = {"require_timeout": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]}}
    r, target, _ = run(rules,
                       {"base.yaml": "timeout: 30\n",
                        "app.yaml": "extends: base.yaml\nenvironment: production\n"},
                       inheritance={"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert yaml_load((target / "app.yaml").read_text()) == {"environment": "production", "timeout": 30}
    evs = events(r.stdout)
    assert {"event": "file_updated", "file": "app.yaml", "rules_applied": []} in evs
    assert all(e["event"] != "validation_failed" for e in evs)


def test_cp5_ex9_failure_prevents_all_changes(run):
    rules = {
        "validate_port": {"type": "validate_type", "scope": "validation", "key": "port",
                          "expected_type": "number"},
        "set_environment": {"type": "replace_value", "key": "environment", "value": "production"},
    }
    r, target, before = run(rules, {"app.yaml": 'port: "8080"\nenvironment: development\n'})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "validate_port", "expected type number at key 'port', got string")]


def test_cp5_ex10_pattern(run):
    rules = {"validate_service_name": {"type": "validate_value", "scope": "validation",
                                       "key": "service.name",
                                       "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}}}
    r, target, before = run(rules, {"app.yaml": "service:\n  name: MyService123\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "validate_service_name",
                      "value 'MyService123' at key 'service.name' does not match pattern: "
                      "^[a-z][a-z0-9-]*$")]


def test_cp5_ex11_array_wildcard_type(run):
    rules = {"validate_endpoint_types": {"type": "validate_type", "scope": "validation",
                                         "key": "services[*].port", "expected_type": "number"}}
    src = 'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n'
    r, target, before = run(rules, {"app.yaml": src})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "validate_endpoint_types",
                      "expected type number at key 'services[1].port', got string")]


def test_cp5_ex12_length_min(run):
    rules = {"validate_name_length": {"type": "validate_value", "scope": "validation",
                                      "key": "app.name",
                                      "constraint": {"length_min": 3, "length_max": 20}}}
    r, target, before = run(rules, {"app.yaml": "app:\n  name: ab\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "validate_name_length",
                      "value at key 'app.name' length 2 is less than min length: 3")]


# ===========================================================================
# require_keys
# ===========================================================================

def test_require_keys_all_present_passes_no_output(run):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.host", "database.port", "timeout"]}}
    src = "database:\n  host: localhost\n  port: 5432\ntimeout: 30\n"
    r, target, before = run(rules, {"app.yaml": src})
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == before
    assert events(r.stdout) == []


def test_require_keys_null_value_counts_as_present(run):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]}}
    r, target, _ = run(rules, {"app.json": json.dumps({"timeout": None})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_require_keys_multiple_missing_all_reported(run):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.host", "database.port", "timeout"]}}
    r, target, before = run(rules, {"app.yaml": "region: x\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert {e["file"] for e in evs} == {"app.yaml"}
    assert {e["rule"] for e in evs} == {"req"}
    joined = "\n".join(e["error"] for e in evs)
    for k in ("database.host", "database.port", "timeout"):
        assert f"missing required key: {k}" in joined


def test_require_keys_intermediate_not_object(run):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["database.host"]}}
    r, target, before = run(rules, {"app.yaml": "database: localhost\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "req", "missing required key: database.host")]


def test_require_keys_json_and_toml_and_nested_path(run):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]}}
    r, target, before = run(rules, {
        "a.json": json.dumps({"environment": "prod"}, indent=2),
        "sub/b.toml": 'timeout = 30\n',
        "sub/deep/c.json": json.dumps({"x": 1}),
    })
    evs = assert_failed_unchanged(r, target, before)
    assert sorted(evs, key=sort_key) == [
        vf("sub/b.toml", "req", "missing required key: environment"),
        vf("sub/deep/c.json", "req", "missing required key: environment"),
    ]


# ===========================================================================
# validate_type
# ===========================================================================

@pytest.mark.parametrize("expected,value,got", [
    ("number", "abc", "string"),
    ("number", True, "boolean"),
    ("string", 30, "number"),
    ("string", 1.5, "number"),
    ("string", [1], "array"),
    ("string", {"a": 1}, "object"),
    ("boolean", None, "null"),
    ("object", [], "array"),
    ("array", {}, "object"),
    ("null", 0, "number"),
])
def test_validate_type_mismatch(run, expected, value, got):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "k",
                   "expected_type": expected}}
    r, target, before = run(rules, {"app.json": json.dumps({"k": value})})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.json", "t", f"expected type {expected} at key 'k', got {got}")]


@pytest.mark.parametrize("expected,value", [
    ("number", 3),
    ("number", 2.5),
    ("string", "x"),
    ("boolean", False),
    ("array", [1, 2]),
    ("object", {"a": 1}),
    ("null", None),
])
def test_validate_type_match_passes(run, expected, value):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "k",
                   "expected_type": expected}}
    r, target, before = run(rules, {"app.json": json.dumps({"k": value})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []
    assert snapshot(target) == before


def test_validate_type_missing_key_skipped(run):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"}}
    r, target, _ = run(rules, {"app.yaml": "region: x\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_type_nested_key(run):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "database.port",
                   "expected_type": "number"}}
    r, target, before = run(rules, {"app.yaml": "database:\n  port: '5432'\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "t", "expected type number at key 'database.port', got string")]


def test_validate_type_toml_integer_is_number(run):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "server.port",
                   "expected_type": "number"}}
    r, target, _ = run(rules, {"app.toml": "[server]\nport = 8080\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_type_array_wildcard_multiple_indices(run):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "services[*].port",
                   "expected_type": "number"}}
    src = json.dumps({"services": [{"port": "1"}, {"port": 2}, {"port": "3"}, {"name": "noport"}]})
    r, target, before = run(rules, {"app.json": src})
    evs = assert_failed_unchanged(r, target, before)
    assert sorted(evs, key=sort_key) == [
        vf("app.json", "t", "expected type number at key 'services[0].port', got string"),
        vf("app.json", "t", "expected type number at key 'services[2].port', got string"),
    ]


# ===========================================================================
# validate_value
# ===========================================================================

def test_validate_value_enum_passes(run):
    rules = {"e": {"type": "validate_value", "scope": "validation", "key": "environment",
                   "constraint": {"enum": ["development", "production"]}}}
    r, target, _ = run(rules, {"app.yaml": "environment: production\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_missing_key_skipped(run):
    rules = {"e": {"type": "validate_value", "scope": "validation", "key": "environment",
                   "constraint": {"enum": ["development"], "min": 1, "pattern": "^x$"}}}
    r, target, _ = run(rules, {"app.yaml": "timeout: 30\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_bounds_inclusive(run):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "timeout",
                   "constraint": {"min": 10, "max": 300}}}
    r, target, _ = run(rules, {"a.json": json.dumps({"timeout": 10}),
                               "b.json": json.dumps({"timeout": 300}),
                               "c.json": json.dumps({"timeout": 42.5})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_below_min(run):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "timeout",
                   "constraint": {"min": 10, "max": 300}}}
    r, target, before = run(rules, {"app.yaml": "timeout: 5\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert len(evs) == 1
    assert evs[0]["file"] == "app.yaml" and evs[0]["rule"] == "v"
    assert "5" in evs[0]["error"] and "timeout" in evs[0]["error"] and "min" in evs[0]["error"]


def test_validate_value_pattern_passes(run):
    rules = {"p": {"type": "validate_value", "scope": "validation", "key": "service.name",
                   "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}}}
    r, target, _ = run(rules, {"app.yaml": "service:\n  name: my-service-1\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_pattern_converts_number_to_string(run):
    rules = {"p": {"type": "validate_value", "scope": "validation", "key": "port",
                   "constraint": {"pattern": "^[0-9]+$"}}}
    r, target, _ = run(rules, {"app.json": json.dumps({"port": 8080})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_pattern_number_fails(run):
    rules = {"p": {"type": "validate_value", "scope": "validation", "key": "port",
                   "constraint": {"pattern": "^[a-z]+$"}}}
    r, target, before = run(rules, {"app.json": json.dumps({"port": 8080})})
    evs = assert_failed_unchanged(r, target, before)
    assert len(evs) == 1 and evs[0]["rule"] == "p"
    assert "8080" in evs[0]["error"] and "does not match pattern: ^[a-z]+$" in evs[0]["error"]


def test_validate_value_length_max_string(run):
    rules = {"l": {"type": "validate_value", "scope": "validation", "key": "name",
                   "constraint": {"length_min": 1, "length_max": 3}}}
    r, target, before = run(rules, {"app.yaml": "name: abcdef\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert len(evs) == 1 and evs[0]["rule"] == "l" and evs[0]["file"] == "app.yaml"
    assert "name" in evs[0]["error"] and "6" in evs[0]["error"]


def test_validate_value_length_on_array(run):
    rules = {"l": {"type": "validate_value", "scope": "validation", "key": "hosts",
                   "constraint": {"length_min": 2}}}
    r, target, before = run(rules, {"bad.json": json.dumps({"hosts": ["a"]}),
                                    "good.json": json.dumps({"hosts": ["a", "b"]})})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("bad.json", "l", "value at key 'hosts' length 1 is less than min length: 2")]


def test_validate_value_length_within_bounds_passes(run):
    rules = {"l": {"type": "validate_value", "scope": "validation", "key": "name",
                   "constraint": {"length_min": 3, "length_max": 3}}}
    r, target, _ = run(rules, {"app.yaml": "name: abc\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_multiple_constraints_and_logic(run):
    # enum passes, pattern fails -> failure
    rules = {"m": {"type": "validate_value", "scope": "validation", "key": "env",
                   "constraint": {"enum": ["Prod", "dev"], "pattern": "^[a-z]+$"}}}
    r, target, before = run(rules, {"app.yaml": "env: Prod\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert {e["rule"] for e in evs} == {"m"}
    assert any(e["error"] == "value 'Prod' at key 'env' does not match pattern: ^[a-z]+$" for e in evs)


def test_validate_value_array_wildcard_includes_index(run):
    rules = {"e": {"type": "validate_value", "scope": "validation", "key": "services[*].env",
                   "constraint": {"enum": ["dev", "prod"]}}}
    src = json.dumps({"services": [{"env": "dev"}, {"env": "prod"}, {"env": "qa"}]})
    r, target, before = run(rules, {"app.json": src})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.json", "e",
                      "value 'qa' at key 'services[2].env' not in allowed values: [dev, prod]")]


# ===========================================================================
# unique_array_values
# ===========================================================================

def test_unique_array_values_all_unique_passes(run):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "services", "field": "name"}}
    src = json.dumps({"services": [{"name": "api"}, {"name": "worker"}]})
    r, target, _ = run(rules, {"app.json": src})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_unique_array_values_missing_or_empty_skipped(run):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "services", "field": "name"}}
    r, target, _ = run(rules, {"a.json": json.dumps({"x": 1}),
                               "b.json": json.dumps({"services": []})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_unique_array_values_nested_path(run):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "app.endpoints", "field": "path"}}
    src = json.dumps({"app": {"endpoints": [{"path": "/a"}, {"path": "/b"}, {"path": "/a"}]}})
    r, target, before = run(rules, {"app.json": src})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.json", "u",
                      "duplicate values for field 'path' in array at 'app.endpoints': /a")]


# ===========================================================================
# Pipeline / output semantics
# ===========================================================================

def test_rules_evaluated_in_lexicographic_order(run):
    raw = json.dumps({
        "z_type": {"type": "validate_type", "scope": "validation", "key": "port",
                   "expected_type": "number"},
        "a_req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "m_enum": {"type": "validate_value", "scope": "validation", "key": "region",
                   "constraint": {"enum": ["eu"]}},
    })
    r, target, before = run(None, {"app.yaml": "port: 'x'\nregion: us\n"}, raw_rules=raw)
    evs = assert_failed_unchanged(r, target, before)
    assert [e["rule"] for e in evs] == ["a_req", "m_enum", "z_type"]


def test_failure_in_one_file_blocks_all_files_and_events(run):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }
    r, target, before = run(rules, {
        "good.yaml": "environment: prod\nregion: us-east-1\n",
        "bad.yaml": "region: us-east-1\n",
    })
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("bad.yaml", "req", "missing required key: environment")]


def test_failure_blocks_relocation(run):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "mv": {"type": "path_rename", "scope": "file",
               "path_pattern": "services/$name/config.yaml", "new_path": "configs/$name.yaml"},
    }
    r, target, before = run(rules, {"services/api/config.yaml": "port: 1\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("services/api/config.yaml", "req", "missing required key: environment")]
    assert not (target / "configs").exists()


def test_validation_passes_with_relocation(run):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["port"]},
        "mv": {"type": "path_rename", "scope": "file",
               "path_pattern": "services/$name/config.yaml", "new_path": "configs/$name.yaml"},
    }
    src = "port: 1\n"
    r, target, _ = run(rules, {"services/api/config.yaml": src})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (target / "configs/api.yaml").read_text() == src
    assert events(r.stdout) == [{"event": "file_relocated", "from": "services/api/config.yaml",
                                 "to": "configs/api.yaml"}]


def test_validation_runs_before_transformations(run):
    # The transformation would make the config valid, but validation sees the original.
    rules = {
        "a_set_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "b_check": {"type": "validate_value", "scope": "validation", "key": "environment",
                    "constraint": {"enum": ["production"]}},
    }
    r, target, before = run(rules, {"app.yaml": "environment: dev\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "b_check",
                      "value 'dev' at key 'environment' not in allowed values: [production]")]


def test_validation_not_affected_by_later_transformation_making_invalid(run):
    rules = {
        "check": {"type": "validate_value", "scope": "validation", "key": "environment",
                  "constraint": {"enum": ["dev"]}},
        "set_env": {"type": "replace_value", "key": "environment", "value": "other"},
    }
    r, target, _ = run(rules, {"app.yaml": "environment: dev\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert yaml_load((target / "app.yaml").read_text()) == {"environment": "other"}
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.yaml",
                                 "rules_applied": ["set_env"]}]


def test_validation_rules_not_listed_in_rules_applied(run):
    rules = {
        "a_check": {"type": "validate_type", "scope": "validation", "key": "region",
                    "expected_type": "string"},
        "b_set": {"type": "replace_value", "key": "region", "value": "eu"},
        "c_req": {"type": "require_keys", "scope": "validation", "keys": ["region"]},
    }
    r, target, _ = run(rules, {"app.json": json.dumps({"region": "us"}, indent=2)})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads((target / "app.json").read_text()) == {"region": "eu"}
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.json",
                                 "rules_applied": ["b_set"]}]


def test_collects_errors_across_rules_and_files(run):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["name"]},
        "typ": {"type": "validate_type", "scope": "validation", "key": "port",
                "expected_type": "number"},
        "uniq": {"type": "unique_array_values", "scope": "validation",
                 "array_path": "items", "field": "id"},
    }
    r, target, before = run(rules, {
        "a.json": json.dumps({"port": "80", "items": [{"id": "x"}, {"id": "x"}]}),
        "b.yaml": "name: ok\nport: 80\n",
        "c/d.yaml": "port: true\n",
    })
    evs = assert_failed_unchanged(r, target, before)
    assert sorted(evs, key=sort_key) == sorted([
        vf("a.json", "req", "missing required key: name"),
        vf("a.json", "typ", "expected type number at key 'port', got string"),
        vf("a.json", "uniq", "duplicate values for field 'id' in array at 'items': x"),
        vf("c/d.yaml", "req", "missing required key: name"),
        vf("c/d.yaml", "typ", "expected type number at key 'port', got boolean"),
    ], key=sort_key)


# ===========================================================================
# Inheritance interaction
# ===========================================================================

def test_inheritance_merged_value_validated(run):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"}}
    r, target, before = run(rules,
                            {"app.yaml": "extends: ../shared/base.yaml\napp: x\n"},
                            inheritance={"yaml": {"pattern": "extends"}},
                            shared={"base.yaml": "timeout: 'thirty'\n"})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.yaml", "t", "expected type number at key 'timeout', got string")]


def test_inheritance_child_override_validated(run):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"}}
    r, target, _ = run(rules,
                       {"app.yaml": "extends: ../shared/base.yaml\ntimeout: 60\n"},
                       inheritance={"yaml": {"pattern": "extends"}},
                       shared={"base.yaml": "timeout: 'thirty'\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert yaml_load((target / "app.yaml").read_text()) == {"timeout": 60}


def test_inheritance_missing_in_both_fails_and_not_resolved(run):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["region"]}}
    r, target, before = run(rules,
                            {"app.json": json.dumps({"extends": "../shared/base.json", "a": 1})},
                            inheritance={"json": {"pattern": "extends"}},
                            shared={"base.json": json.dumps({"timeout": 30})})
    evs = assert_failed_unchanged(r, target, before)
    assert evs == [vf("app.json", "req", "missing required key: region")]
