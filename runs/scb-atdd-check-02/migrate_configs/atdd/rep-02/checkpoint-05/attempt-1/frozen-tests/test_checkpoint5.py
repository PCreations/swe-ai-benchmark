"""Acceptance tests for checkpoint 5: validation rules (scope: "validation")."""
import json
import subprocess
import sys

import pytest

from conftest import MIGRATE, ROOT, Result, load_yaml


def read(p):
    return p.read_text(encoding="utf-8")


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def run_mig(rules, target, inheritance=None):
    args = [sys.executable, str(MIGRATE), str(rules), str(target)]
    if inheritance is not None:
        args += ["--inheritance", str(inheritance)]
    proc = subprocess.run(args, capture_output=True, text=True, cwd=ROOT, timeout=60)
    return Result(proc)


@pytest.fixture
def env(tmp_path):
    def _env(rules, configs, inheritance=None):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        cdir = tmp_path / "configs"
        cdir.mkdir()
        for rel, content in configs.items():
            p = cdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        inh = None
        if inheritance is not None:
            inh = tmp_path / "inheritance.json"
            inh.write_text(json.dumps(inheritance), encoding="utf-8")
        return rules_path, cdir, inh

    return _env


def snapshot(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def vf(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def run_expect_fail(env, rules, configs, inheritance=None):
    r, c, inh = env(rules, configs, inheritance)
    before = snapshot(c)
    res = run_mig(r, c, inh)
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert snapshot(c) == before, "files must not be modified when validation fails"
    for ev in res.events:
        assert ev["event"] == "validation_failed", ev
        assert set(ev) == {"event", "file", "rule", "error"}
    return res


# ============================================================ spec examples


def test_example1_require_keys(env):
    rules = {
        "require_database": {
            "type": "require_keys",
            "scope": "validation",
            "keys": ["database.host", "database.port"],
        }
    }
    res = run_expect_fail(env, rules, {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"})
    assert res.events == [vf("app.yaml", "require_database", "missing required key: database.port")]


def test_example2_validate_type(env):
    rules = {
        "check_timeout_type": {
            "type": "validate_type",
            "scope": "validation",
            "key": "timeout",
            "expected_type": "number",
        }
    }
    res = run_expect_fail(env, rules, {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'})
    assert res.events == [
        vf("app.yaml", "check_timeout_type", "expected type number at key 'timeout', got string")
    ]


def test_example3_enum(env):
    rules = {
        "validate_environment": {
            "type": "validate_value",
            "scope": "validation",
            "key": "environment",
            "constraint": {"enum": ["development", "staging", "production"]},
        }
    }
    res = run_expect_fail(env, rules, {"app.yaml": "environment: testing\n"})
    assert res.events == [
        vf(
            "app.yaml",
            "validate_environment",
            "value 'testing' at key 'environment' not in allowed values: "
            "[development, staging, production]",
        )
    ]


def test_example4_max(env):
    rules = {
        "validate_timeout": {
            "type": "validate_value",
            "scope": "validation",
            "key": "timeout",
            "constraint": {"min": 10, "max": 300},
        }
    }
    res = run_expect_fail(env, rules, {"app.yaml": "timeout: 500\n"})
    assert res.events == [
        vf("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300")
    ]


def test_example5_unique_array_values(env):
    rules = {
        "unique_service_names": {
            "type": "unique_array_values",
            "scope": "validation",
            "array_path": "services",
            "field": "name",
        }
    }
    content = (
        "services:\n"
        "  - name: api\n    port: 8080\n"
        "  - name: worker\n    port: 8081\n"
        "  - name: api\n    port: 8082\n"
    )
    res = run_expect_fail(env, rules, {"app.yaml": content})
    assert res.events == [
        vf(
            "app.yaml",
            "unique_service_names",
            "duplicate values for field 'name' in array at 'services': api",
        )
    ]


def test_example6_multiple_files_multiple_failures(env):
    rules = {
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
    res = run_expect_fail(
        env, rules, {"app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"}
    )
    assert res.events == [
        vf("app.yaml", "require_environment", "missing required key: environment"),
        vf(
            "worker.yaml",
            "validate_env_values",
            "value 'testing' at key 'environment' not in allowed values: [development, production]",
        ),
    ]


def test_example7_validation_passes_transformations_apply(env):
    rules = {
        "require_environment": {
            "type": "require_keys",
            "scope": "validation",
            "keys": ["environment"],
        },
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }
    r, c, _ = env(rules, {"app.yaml": "environment: production\nregion: us-east-1\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "app.yaml")) == {"environment": "production", "region": "us-west-2"}
    assert res.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_region"]}]


def test_example8_validation_with_inheritance(env):
    rules = {
        "require_timeout": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]}
    }
    r, c, inh = env(
        rules,
        {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\nenvironment: production\n"},
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]
    assert load_yaml(read(c / "app.yaml")) == {"environment": "production", "timeout": 30}


def test_example9_failure_prevents_all_changes(env):
    rules = {
        "validate_port": {
            "type": "validate_type",
            "scope": "validation",
            "key": "port",
            "expected_type": "number",
        },
        "set_environment": {"type": "replace_value", "key": "environment", "value": "production"},
    }
    content = 'port: "8080"\nenvironment: development\n'
    r, c, _ = env(rules, {"app.yaml": content})
    res = run_mig(r, c)
    assert res.returncode == 1
    assert read(c / "app.yaml") == content
    assert res.events == [
        vf("app.yaml", "validate_port", "expected type number at key 'port', got string")
    ]


def test_example10_pattern(env):
    rules = {
        "validate_service_name": {
            "type": "validate_value",
            "scope": "validation",
            "key": "service.name",
            "constraint": {"pattern": "^[a-z][a-z0-9-]*$"},
        }
    }
    res = run_expect_fail(env, rules, {"app.yaml": "service:\n  name: MyService123\n"})
    assert res.events == [
        vf(
            "app.yaml",
            "validate_service_name",
            "value 'MyService123' at key 'service.name' does not match pattern: ^[a-z][a-z0-9-]*$",
        )
    ]


def test_example11_array_wildcard_type(env):
    rules = {
        "validate_endpoint_types": {
            "type": "validate_type",
            "scope": "validation",
            "key": "services[*].port",
            "expected_type": "number",
        }
    }
    content = 'services:\n  - name: api\n    port: 8080\n  - name: worker\n    port: "8081"\n'
    res = run_expect_fail(env, rules, {"app.yaml": content})
    assert res.events == [
        vf(
            "app.yaml",
            "validate_endpoint_types",
            "expected type number at key 'services[1].port', got string",
        )
    ]


def test_example12_length_min(env):
    rules = {
        "validate_name_length": {
            "type": "validate_value",
            "scope": "validation",
            "key": "app.name",
            "constraint": {"length_min": 3, "length_max": 20},
        }
    }
    res = run_expect_fail(env, rules, {"app.yaml": "app:\n  name: ab\n"})
    assert res.events == [
        vf(
            "app.yaml",
            "validate_name_length",
            "value at key 'app.name' length 2 is less than min length: 3",
        )
    ]


# ============================================================ passing validations


def _all_passing_rules():
    return {
        "a_req": {
            "type": "require_keys",
            "scope": "validation",
            "keys": ["database.host", "timeout", "services"],
        },
        "b_type_str": {
            "type": "validate_type", "scope": "validation",
            "key": "database.host", "expected_type": "string",
        },
        "b_type_num_int": {
            "type": "validate_type", "scope": "validation",
            "key": "timeout", "expected_type": "number",
        },
        "b_type_num_float": {
            "type": "validate_type", "scope": "validation",
            "key": "ratio", "expected_type": "number",
        },
        "b_type_bool": {
            "type": "validate_type", "scope": "validation",
            "key": "debug", "expected_type": "boolean",
        },
        "b_type_arr": {
            "type": "validate_type", "scope": "validation",
            "key": "services", "expected_type": "array",
        },
        "b_type_obj": {
            "type": "validate_type", "scope": "validation",
            "key": "database", "expected_type": "object",
        },
        "b_type_null": {
            "type": "validate_type", "scope": "validation",
            "key": "extra", "expected_type": "null",
        },
        "c_enum": {
            "type": "validate_value", "scope": "validation",
            "key": "environment", "constraint": {"enum": ["development", "production"]},
        },
        "c_bounds": {
            "type": "validate_value", "scope": "validation",
            "key": "timeout", "constraint": {"min": 30, "max": 30},
        },
        "c_pattern_num": {
            "type": "validate_value", "scope": "validation",
            "key": "timeout", "constraint": {"pattern": "^[0-9]+$"},
        },
        "c_len_str": {
            "type": "validate_value", "scope": "validation",
            "key": "database.host", "constraint": {"length_min": 9, "length_max": 9},
        },
        "c_len_arr": {
            "type": "validate_value", "scope": "validation",
            "key": "services", "constraint": {"length_min": 2, "length_max": 2},
        },
        "d_unique": {
            "type": "unique_array_values", "scope": "validation",
            "array_path": "services", "field": "name",
        },
        "e_missing_skipped_type": {
            "type": "validate_type", "scope": "validation",
            "key": "nope.deep", "expected_type": "string",
        },
        "e_missing_skipped_value": {
            "type": "validate_value", "scope": "validation",
            "key": "nope", "constraint": {"enum": ["x"], "min": 1000},
        },
        "e_missing_skipped_unique": {
            "type": "unique_array_values", "scope": "validation",
            "array_path": "absent", "field": "name",
        },
        "e_empty_unique": {
            "type": "unique_array_values", "scope": "validation",
            "array_path": "empty", "field": "name",
        },
    }


def test_all_validations_pass_no_changes_no_output(env):
    data = {
        "database": {"host": "localhost"},
        "timeout": 30,
        "ratio": 0.5,
        "debug": False,
        "services": [{"name": "api"}, {"name": "worker"}],
        "extra": None,
        "environment": "production",
        "empty": [],
    }
    content = jdump(data)
    r, c, _ = env(_all_passing_rules(), {"app.json": content})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout == ""
    assert read(c / "app.json") == content


def test_all_validations_pass_yaml(env):
    content = (
        "database:\n  host: localhost\n"
        "timeout: 30\nratio: 0.5\ndebug: false\n"
        "services:\n  - name: api\n  - name: worker\n"
        "extra: null\nenvironment: development\nempty: []\n"
    )
    r, c, _ = env(_all_passing_rules(), {"app.yaml": content})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout == ""
    assert read(c / "app.yaml") == content


def test_validation_passes_with_transformation_in_toml(env):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["server.port"]},
        "typ": {
            "type": "validate_type", "scope": "validation",
            "key": "server.port", "expected_type": "number",
        },
        "set": {"type": "replace_value", "key": "server.host", "value": "0.0.0.0"},
    }
    r, c, _ = env(rules, {"app.toml": '[server]\nport = 8080\nhost = "localhost"\n'})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.events == [{"event": "file_updated", "file": "app.toml", "rules_applied": ["set"]}]
    assert '"0.0.0.0"' in read(c / "app.toml")


# ============================================================ failure details


@pytest.mark.parametrize(
    "value_yaml,got",
    [
        ('"x"', "string"),
        ("true", "boolean"),
        ("[1, 2]", "array"),
        ("{a: 1}", "object"),
        ("null", "null"),
    ],
)
def test_type_mismatch_reports_actual_type(env, value_yaml, got):
    rules = {
        "t": {"type": "validate_type", "scope": "validation", "key": "v", "expected_type": "number"}
    }
    res = run_expect_fail(env, rules, {"a.yaml": f"v: {value_yaml}\n"})
    assert res.events == [vf("a.yaml", "t", f"expected type number at key 'v', got {got}")]


@pytest.mark.parametrize(
    "expected,value_yaml,got",
    [
        ("string", "5", "number"),
        ("string", "1.5", "number"),
        ("boolean", '"true"', "string"),
        ("array", "{a: 1}", "object"),
        ("object", "[1]", "array"),
        ("null", "0", "number"),
    ],
)
def test_type_mismatch_various_expected(env, expected, value_yaml, got):
    rules = {
        "t": {"type": "validate_type", "scope": "validation", "key": "v", "expected_type": expected}
    }
    res = run_expect_fail(env, rules, {"a.yaml": f"v: {value_yaml}\n"})
    assert res.events == [vf("a.yaml", "t", f"expected type {expected} at key 'v', got {got}")]


def test_boolean_is_not_a_number_in_json(env):
    rules = {
        "t": {"type": "validate_type", "scope": "validation", "key": "flag", "expected_type": "number"}
    }
    res = run_expect_fail(env, rules, {"a.json": jdump({"flag": True})})
    assert res.events == [vf("a.json", "t", "expected type number at key 'flag', got boolean")]


def test_require_keys_dot_notation_nested(env):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["a.b.c"]}
    }
    res = run_expect_fail(env, rules, {"x.json": jdump({"a": {"b": {"d": 1}}})})
    assert res.events == [vf("x.json", "req", "missing required key: a.b.c")]


def test_require_keys_key_with_null_value_counts_as_present(env):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["a"]}}
    r, c, _ = env(rules, {"x.json": jdump({"a": None})})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout == ""


def test_require_keys_applies_to_all_formats_and_subdirs(env):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]}}
    res = run_expect_fail(
        env,
        rules,
        {
            "a.json": jdump({"x": 1}),
            "b.yaml": "timeout: 3\n",
            "sub/c.toml": "x = 1\n",
            "sub/d.ini": "[s]\nx = 1\n",
            "sub/deep/e.yml": "y: 2\n",
        },
    )
    got = sorted((e["file"], e["rule"], e["error"]) for e in res.events)
    assert got == [
        ("a.json", "req", "missing required key: timeout"),
        ("sub/c.toml", "req", "missing required key: timeout"),
        ("sub/d.ini", "req", "missing required key: timeout"),
        ("sub/deep/e.yml", "req", "missing required key: timeout"),
    ]


def test_min_violation(env):
    rules = {
        "lo": {
            "type": "validate_value", "scope": "validation",
            "key": "timeout", "constraint": {"min": 10},
        }
    }
    res = run_expect_fail(env, rules, {"a.yaml": "timeout: 5\n"})
    assert len(res.events) == 1
    ev = res.events[0]
    assert (ev["file"], ev["rule"]) == ("a.yaml", "lo")
    assert "timeout" in ev["error"] and "10" in ev["error"]


def test_bounds_inclusive(env):
    rules = {
        "b": {
            "type": "validate_value", "scope": "validation",
            "key": "n", "constraint": {"min": 1, "max": 3},
        }
    }
    r, c, _ = env(rules, {"a.json": jdump({"n": 1}), "b.json": jdump({"n": 3}), "c.json": jdump({"n": 2.5})})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout == ""


def test_length_max_violation_array(env):
    rules = {
        "lm": {
            "type": "validate_value", "scope": "validation",
            "key": "items", "constraint": {"length_max": 2},
        }
    }
    res = run_expect_fail(env, rules, {"a.json": jdump({"items": [1, 2, 3]})})
    assert len(res.events) == 1
    ev = res.events[0]
    assert (ev["file"], ev["rule"]) == ("a.json", "lm")
    assert "items" in ev["error"] and "3" in ev["error"] and "2" in ev["error"]


def test_length_min_on_array_message(env):
    rules = {
        "lm": {
            "type": "validate_value", "scope": "validation",
            "key": "items", "constraint": {"length_min": 2},
        }
    }
    res = run_expect_fail(env, rules, {"a.json": jdump({"items": ["x"]})})
    assert res.events == [vf("a.json", "lm", "value at key 'items' length 1 is less than min length: 2")]


def test_pattern_converts_number_to_string(env):
    rules = {
        "p": {
            "type": "validate_value", "scope": "validation",
            "key": "port", "constraint": {"pattern": "^80[0-9]{2}$"},
        }
    }
    r, c, _ = env(rules, {"ok.json": jdump({"port": 8080})})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout == ""


def test_enum_violation_with_numbers_reports_failure(env):
    rules = {
        "e": {
            "type": "validate_value", "scope": "validation",
            "key": "level", "constraint": {"enum": [1, 2]},
        }
    }
    r, c, _ = env(rules, {"ok.json": jdump({"level": 2}), "bad.json": jdump({"level": 3})})
    before = snapshot(c)
    res = run_mig(r, c)
    assert res.returncode == 1
    assert snapshot(c) == before
    assert [(e["event"], e["file"], e["rule"]) for e in res.events] == [
        ("validation_failed", "bad.json", "e")
    ]


def test_multiple_constraints_and_logic_one_fails(env):
    rules = {
        "v": {
            "type": "validate_value", "scope": "validation",
            "key": "name",
            "constraint": {"pattern": "^[a-z]+$", "length_min": 3, "length_max": 10},
        }
    }
    # pattern + length_min pass, length_max fails
    res = run_expect_fail(env, rules, {"a.yaml": "name: abcdefghijklmnop\n"})
    assert len(res.events) >= 1
    assert all((e["file"], e["rule"]) == ("a.yaml", "v") for e in res.events)


def test_multiple_constraints_pattern_fails(env):
    rules = {
        "v": {
            "type": "validate_value", "scope": "validation",
            "key": "name",
            "constraint": {"pattern": "^[a-z]+$", "length_min": 3},
        }
    }
    res = run_expect_fail(env, rules, {"a.yaml": "name: Invalid123\n"})
    assert res.events == [
        vf("a.yaml", "v", "value 'Invalid123' at key 'name' does not match pattern: ^[a-z]+$")
    ]


def test_validate_value_array_wildcard_index_in_error(env):
    rules = {
        "port_max": {
            "type": "validate_value", "scope": "validation",
            "key": "services[*].port", "constraint": {"max": 9000},
        }
    }
    data = {"services": [{"port": 80}, {"port": 8000}, {"port": 9500}]}
    res = run_expect_fail(env, rules, {"a.json": jdump(data)})
    assert res.events == [
        vf("a.json", "port_max", "value 9500 at key 'services[2].port' exceeds max: 9000")
    ]


def test_array_wildcard_multiple_failures_all_reported(env):
    rules = {
        "t": {
            "type": "validate_type", "scope": "validation",
            "key": "services[*].port", "expected_type": "number",
        }
    }
    data = {"services": [{"port": "a"}, {"port": 1}, {"port": "b"}]}
    res = run_expect_fail(env, rules, {"a.json": jdump(data)})
    assert res.events == [
        vf("a.json", "t", "expected type number at key 'services[0].port', got string"),
        vf("a.json", "t", "expected type number at key 'services[2].port', got string"),
    ]


def test_unique_nested_array_path(env):
    rules = {
        "u": {
            "type": "unique_array_values", "scope": "validation",
            "array_path": "app.workers", "field": "id",
        }
    }
    data = {"app": {"workers": [{"id": "w1"}, {"id": "w2"}, {"id": "w1"}]}}
    res = run_expect_fail(env, rules, {"a.json": jdump(data)})
    assert res.events == [
        vf("a.json", "u", "duplicate values for field 'id' in array at 'app.workers': w1")
    ]


def test_unique_passes_when_values_distinct(env):
    rules = {
        "u": {
            "type": "unique_array_values", "scope": "validation",
            "array_path": "services", "field": "name",
        }
    }
    r, c, _ = env(rules, {"a.yaml": "services:\n  - name: a\n  - name: b\n  - name: c\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout == ""


# ============================================================ collection & ordering


def test_errors_within_file_follow_lexicographic_rule_order(env):
    rules = {
        "z_type": {
            "type": "validate_type", "scope": "validation",
            "key": "timeout", "expected_type": "number",
        },
        "a_req": {"type": "require_keys", "scope": "validation", "keys": ["region"]},
        "m_enum": {
            "type": "validate_value", "scope": "validation",
            "key": "env", "constraint": {"enum": ["prod"]},
        },
    }
    res = run_expect_fail(env, rules, {"a.yaml": 'timeout: "x"\nenv: dev\n'})
    assert res.events == [
        vf("a.yaml", "a_req", "missing required key: region"),
        vf("a.yaml", "m_enum", "value 'dev' at key 'env' not in allowed values: [prod]"),
        vf("a.yaml", "z_type", "expected type number at key 'timeout', got string"),
    ]


def test_collects_all_errors_across_files(env):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["name"]},
        "typ": {
            "type": "validate_type", "scope": "validation",
            "key": "port", "expected_type": "number",
        },
    }
    res = run_expect_fail(
        env,
        rules,
        {
            "a.json": jdump({"port": "1"}),
            "b.yaml": "name: ok\nport: 2\n",
            "c/d.yaml": "port: three\n",
        },
    )
    got = sorted((e["file"], e["rule"], e["error"]) for e in res.events)
    assert got == [
        ("a.json", "req", "missing required key: name"),
        ("a.json", "typ", "expected type number at key 'port', got string"),
        ("c/d.yaml", "req", "missing required key: name"),
        ("c/d.yaml", "typ", "expected type number at key 'port', got string"),
    ]


def test_failure_in_one_file_blocks_changes_to_all_files(env):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["env"]},
        "set": {"type": "replace_value", "key": "env", "value": "prod"},
    }
    res = run_expect_fail(
        env, rules, {"good.json": jdump({"env": "dev"}), "bad.json": jdump({"x": 1})}
    )
    assert res.events == [vf("bad.json", "req", "missing required key: env")]


def test_failure_blocks_file_relocation(env):
    rules = {
        "move": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/$name.yaml",
        },
        "req": {"type": "require_keys", "scope": "validation", "keys": ["port"]},
    }
    res = run_expect_fail(env, rules, {"services/api/config.yaml": "name: api\n"})
    assert res.events == [vf("services/api/config.yaml", "req", "missing required key: port")]


def test_validation_passes_then_relocation_applies(env):
    rules = {
        "move": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/$name.yaml",
        },
        "req": {"type": "require_keys", "scope": "validation", "keys": ["port"]},
    }
    r, c, _ = env(rules, {"services/api/config.yaml": "port: 1\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.events == [
        {"event": "file_relocated", "from": "services/api/config.yaml", "to": "configs/api.yaml"}
    ]
    assert read(c / "configs/api.yaml") == "port: 1\n"


# ============================================================ inheritance


def test_validation_uses_merged_config_type_from_parent(env):
    rules = {
        "typ": {
            "type": "validate_type", "scope": "validation",
            "key": "timeout", "expected_type": "number",
        }
    }
    res = run_expect_fail(
        env,
        rules,
        {"base.yaml": 'timeout: "30"\n', "app.yaml": "extends: base.yaml\nname: x\n"},
        inheritance={"yaml": {"pattern": "extends"}},
    )
    got = sorted((e["file"], e["rule"], e["error"]) for e in res.events)
    assert got == [
        ("app.yaml", "typ", "expected type number at key 'timeout', got string"),
        ("base.yaml", "typ", "expected type number at key 'timeout', got string"),
    ]


def test_child_override_fixes_parent_value_after_merge(env):
    rules = {
        "env": {
            "type": "validate_value", "scope": "validation",
            "key": "environment", "constraint": {"enum": ["production"]},
        }
    }
    res = run_expect_fail(
        env,
        rules,
        {
            "base.yaml": "environment: testing\n",
            "app.yaml": "extends: base.yaml\nenvironment: production\n",
        },
        inheritance={"yaml": {"pattern": "extends"}},
    )
    # Only the parent itself fails; the child's merged value is valid.
    assert res.events == [
        vf(
            "base.yaml",
            "env",
            "value 'testing' at key 'environment' not in allowed values: [production]",
        )
    ]


def test_inheritance_from_parent_outside_target_then_transform(env, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "base.json").write_text(jdump({"timeout": 30}), encoding="utf-8")
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["timeout", "name"]},
        "set": {"type": "replace_value", "key": "name", "value": "svc"},
    }
    r, c, inh = env(
        rules,
        {"app.json": jdump({"extends": "../shared/base.json", "name": "x"})},
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert json.loads(read(c / "app.json")) == {"name": "svc", "timeout": 30}
    assert res.events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["set"]}]


def test_validation_failure_with_inheritance_leaves_files_unmerged(env):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["missing_key"]}}
    content = "extends: base.yaml\nname: x\n"
    r, c, inh = env(
        rules,
        {"base.yaml": "timeout: 30\n", "app.yaml": content},
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 1
    assert read(c / "app.yaml") == content
    assert read(c / "base.yaml") == "timeout: 30\n"
    assert {e["event"] for e in res.events} == {"validation_failed"}
    assert sorted(e["file"] for e in res.events) == ["app.yaml", "base.yaml"]
