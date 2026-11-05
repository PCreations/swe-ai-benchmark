"""Acceptance tests for checkpoint 5: validation rules."""

import json
import subprocess
import sys
import textwrap

import pytest

from conftest import MIGRATE, load_yaml


def dedent(s):
    return textwrap.dedent(s).lstrip("\n")


def vf(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def upd(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(l) for l in self.stdout.splitlines() if l.strip()]


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def run5(tmp_path):
    def _go(rules, files, inheritance=None):
        target = tmp_path / "target"
        target.mkdir(exist_ok=True)
        for r, content in files.items():
            p = target / r
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        (tmp_path / "rules.json").write_text(json.dumps(rules), encoding="utf-8")
        args = ["rules.json", "target"]
        if inheritance is not None:
            (tmp_path / "inheritance.json").write_text(json.dumps(inheritance),
                                                       encoding="utf-8")
            args += ["--inheritance", "inheritance.json"]
        before = snapshot(target)
        proc = subprocess.run([sys.executable, str(MIGRATE), *args], cwd=str(tmp_path),
                              capture_output=True, text=True, timeout=60)
        return Res(proc), target, before

    return _go


def assert_failed_unchanged(res, target, before):
    assert res.returncode == 1, res.stdout + res.stderr
    assert snapshot(target) == before
    assert res.events, "expected validation_failed events"
    assert all(e["event"] == "validation_failed" for e in res.events)


# ------------------------------------------------------------ spec examples


def test_example1_require_keys(run5):
    rules = {"require_database": {"type": "require_keys", "scope": "validation",
                                  "keys": ["database.host", "database.port"]}}
    res, t, b = run5(rules, {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "require_database",
                             "missing required key: database.port")]


def test_example2_validate_type(run5):
    rules = {"check_timeout_type": {"type": "validate_type", "scope": "validation",
                                    "key": "timeout", "expected_type": "number"}}
    res, t, b = run5(rules, {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "check_timeout_type",
                             "expected type number at key 'timeout', got string")]


def test_example3_enum(run5):
    rules = {"validate_environment": {
        "type": "validate_value", "scope": "validation", "key": "environment",
        "constraint": {"enum": ["development", "staging", "production"]}}}
    res, t, b = run5(rules, {"app.yaml": "environment: testing\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf(
        "app.yaml", "validate_environment",
        "value 'testing' at key 'environment' not in allowed values: "
        "[development, staging, production]")]


def test_example4_max(run5):
    rules = {"validate_timeout": {"type": "validate_value", "scope": "validation",
                                  "key": "timeout",
                                  "constraint": {"min": 10, "max": 300}}}
    res, t, b = run5(rules, {"app.yaml": "timeout: 500\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "validate_timeout",
                             "value 500 at key 'timeout' exceeds max: 300")]


def test_example5_unique_array_values(run5):
    rules = {"unique_service_names": {"type": "unique_array_values",
                                      "scope": "validation",
                                      "array_path": "services", "field": "name"}}
    content = dedent("""
        services:
          - name: api
            port: 8080
          - name: worker
            port: 8081
          - name: api
            port: 8082
        """)
    res, t, b = run5(rules, {"app.yaml": content})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "unique_service_names",
                             "duplicate values for field 'name' in array at "
                             "'services': api")]


def test_example6_multiple_files(run5):
    rules = {
        "require_environment": {"type": "require_keys", "scope": "validation",
                                "keys": ["environment"]},
        "validate_env_values": {"type": "validate_value", "scope": "validation",
                                "key": "environment",
                                "constraint": {"enum": ["development", "production"]}},
    }
    res, t, b = run5(rules, {"app.yaml": "timeout: 30\n",
                             "worker.yaml": "environment: testing\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [
        vf("app.yaml", "require_environment", "missing required key: environment"),
        vf("worker.yaml", "validate_env_values",
           "value 'testing' at key 'environment' not in allowed values: "
           "[development, production]"),
    ]


def test_example7_validation_passes_transform_applies(run5):
    rules = {
        "require_environment": {"type": "require_keys", "scope": "validation",
                                "keys": ["environment"]},
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }
    res, t, _ = run5(rules, {"app.yaml": "environment: production\nregion: us-east-1\n"})
    assert res.returncode == 0, res.stderr
    assert res.events == [upd("app.yaml", ["set_region"])]
    assert load_yaml((t / "app.yaml").read_text()) == {
        "environment": "production", "region": "us-west-2"}


def test_example8_validation_after_inheritance(run5):
    rules = {"require_timeout": {"type": "require_keys", "scope": "validation",
                                 "keys": ["timeout"]}}
    res, t, _ = run5(rules, {"base.yaml": "timeout: 30\n",
                             "app.yaml": "extends: base.yaml\nenvironment: production\n"},
                     inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.events == [upd("app.yaml", [])]
    assert load_yaml((t / "app.yaml").read_text()) == {
        "timeout": 30, "environment": "production"}


def test_example9_failure_prevents_transformations(run5):
    rules = {
        "validate_port": {"type": "validate_type", "scope": "validation",
                          "key": "port", "expected_type": "number"},
        "set_environment": {"type": "replace_value", "key": "environment",
                            "value": "production"},
    }
    res, t, b = run5(rules, {"app.yaml": 'port: "8080"\nenvironment: development\n'})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "validate_port",
                             "expected type number at key 'port', got string")]


def test_example10_pattern(run5):
    rules = {"validate_service_name": {
        "type": "validate_value", "scope": "validation", "key": "service.name",
        "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}}}
    res, t, b = run5(rules, {"app.yaml": "service:\n  name: MyService123\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf(
        "app.yaml", "validate_service_name",
        "value 'MyService123' at key 'service.name' does not match pattern: "
        "^[a-z][a-z0-9-]*$")]


def test_example11_array_wildcard_type(run5):
    rules = {"validate_endpoint_types": {"type": "validate_type", "scope": "validation",
                                         "key": "services[*].port",
                                         "expected_type": "number"}}
    content = dedent("""
        services:
          - name: api
            port: 8080
          - name: worker
            port: "8081"
        """)
    res, t, b = run5(rules, {"app.yaml": content})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "validate_endpoint_types",
                             "expected type number at key 'services[1].port', "
                             "got string")]


def test_example12_length_min(run5):
    rules = {"validate_name_length": {
        "type": "validate_value", "scope": "validation", "key": "app.name",
        "constraint": {"length_min": 3, "length_max": 20}}}
    res, t, b = run5(rules, {"app.yaml": "app:\n  name: ab\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "validate_name_length",
                             "value at key 'app.name' length 2 is less than min "
                             "length: 3")]


# ------------------------------------------------------------ additional cases


def test_require_keys_reports_each_missing_key(run5):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.host", "database.port", "timeout"]}}
    res, t, b = run5(rules, {"app.yaml": "other: 1\n"})
    assert_failed_unchanged(res, t, b)
    errors = sorted(e["error"] for e in res.events)
    assert errors == sorted(["missing required key: database.host",
                             "missing required key: database.port",
                             "missing required key: timeout"])
    assert all(e["rule"] == "req" and e["file"] == "app.yaml" for e in res.events)


def test_require_keys_null_value_counts_as_present(run5):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["a"]}}
    res, _, _ = run5(rules, {"app.yaml": "a: null\n"})
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.events == []


def test_all_validation_passes_no_events_no_changes(run5):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["timeout"]},
        "typ": {"type": "validate_type", "scope": "validation", "key": "timeout",
                "expected_type": "number"},
        "val": {"type": "validate_value", "scope": "validation", "key": "timeout",
                "constraint": {"min": 10, "max": 100}},
    }
    res, t, b = run5(rules, {"app.yaml": "timeout: 30\n"})
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.events == []
    assert snapshot(t) == b


def test_validation_applies_to_json_and_toml(run5):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.host"]}}
    files = {"a.json": json.dumps({"database": {"port": 1}}),
             "b.toml": "[database]\nport = 1\n",
             "c.yaml": "database:\n  host: x\n"}
    res, t, b = run5(rules, files)
    assert_failed_unchanged(res, t, b)
    got = sorted((e["file"], e["rule"], e["error"]) for e in res.events)
    assert got == [("a.json", "req", "missing required key: database.host"),
                   ("b.toml", "req", "missing required key: database.host")]


def test_files_in_subdirectories_use_relative_paths(run5):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["x"]}}
    res, t, b = run5(rules, {"sub/dir/app.yaml": "y: 1\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("sub/dir/app.yaml", "req", "missing required key: x")]


@pytest.mark.parametrize("value,expected,got", [
    ('"s"', "number", "string"),
    ("1", "string", "number"),
    ("1.5", "string", "number"),
    ("true", "number", "boolean"),
    ("[1, 2]", "object", "array"),
    ("{a: 1}", "array", "object"),
    ("null", "string", "null"),
    ("5", "boolean", "number"),
])
def test_validate_type_reported_type_names(run5, value, expected, got):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "k",
                   "expected_type": expected}}
    res, t, b = run5(rules, {"app.yaml": "k: %s\n" % value})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "t",
                             "expected type %s at key 'k', got %s" % (expected, got))]


@pytest.mark.parametrize("value,expected", [
    ('"s"', "string"), ("1", "number"), ("2.5", "number"), ("false", "boolean"),
    ("[]", "array"), ("{}", "object"), ("null", "null"),
])
def test_validate_type_matching_passes(run5, value, expected):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "k",
                   "expected_type": expected}}
    res, _, _ = run5(rules, {"app.yaml": "k: %s\n" % value})
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.events == []


def test_validate_type_skips_missing_key(run5):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "a.b",
                   "expected_type": "number"}}
    res, _, _ = run5(rules, {"app.yaml": "other: 1\n"})
    assert res.returncode == 0
    assert res.events == []


def test_validate_value_skips_missing_key(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "env",
                   "constraint": {"enum": ["a"]}}}
    res, _, _ = run5(rules, {"app.yaml": "other: 1\n"})
    assert res.returncode == 0
    assert res.events == []


def test_min_violation_reported(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "timeout",
                   "constraint": {"min": 10, "max": 300}}}
    res, t, b = run5(rules, {"app.yaml": "timeout: 5\n"})
    assert_failed_unchanged(res, t, b)
    assert len(res.events) == 1
    ev = res.events[0]
    assert ev["file"] == "app.yaml" and ev["rule"] == "v"
    assert "timeout" in ev["error"] and "min" in ev["error"] and "10" in ev["error"]


def test_min_max_boundaries_inclusive(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "n",
                   "constraint": {"min": 10, "max": 300}}}
    res, _, _ = run5(rules, {"a.yaml": "n: 10\n", "b.yaml": "n: 300\n"})
    assert res.returncode == 0, res.stdout
    assert res.events == []


def test_length_max_violation_on_array(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "items",
                   "constraint": {"length_max": 2}}}
    res, t, b = run5(rules, {"app.yaml": "items: [1, 2, 3]\n"})
    assert_failed_unchanged(res, t, b)
    assert len(res.events) == 1
    ev = res.events[0]
    assert ev["rule"] == "v" and "items" in ev["error"] and "3" in ev["error"]


def test_length_min_on_array_message(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "items",
                   "constraint": {"length_min": 2}}}
    res, t, b = run5(rules, {"app.yaml": "items: [1]\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "v",
                             "value at key 'items' length 1 is less than min "
                             "length: 2")]


def test_pattern_converts_value_to_string(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "port",
                   "constraint": {"pattern": "^[0-9]+$"}}}
    res, _, _ = run5(rules, {"app.yaml": "port: 8080\n"})
    assert res.returncode == 0, res.stdout
    assert res.events == []


def test_enum_passes_when_value_allowed(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "env",
                   "constraint": {"enum": ["dev", "prod"]}}}
    res, _, _ = run5(rules, {"app.yaml": "env: prod\n"})
    assert res.returncode == 0
    assert res.events == []


def test_validate_value_with_array_wildcard_reports_index(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation",
                   "key": "services[*].port", "constraint": {"max": 9000}}}
    content = dedent("""
        services:
          - port: 8080
          - port: 8081
          - port: 9500
        """)
    res, t, b = run5(rules, {"app.yaml": content})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "v",
                             "value 9500 at key 'services[2].port' exceeds max: 9000")]


def test_array_wildcard_multiple_failures(run5):
    rules = {"t": {"type": "validate_type", "scope": "validation",
                   "key": "services[*].port", "expected_type": "number"}}
    content = dedent("""
        services:
          - port: "1"
          - port: 2
          - port: "3"
        """)
    res, t, b = run5(rules, {"app.yaml": content})
    assert_failed_unchanged(res, t, b)
    assert sorted(e["error"] for e in res.events) == [
        "expected type number at key 'services[0].port', got string",
        "expected type number at key 'services[2].port', got string",
    ]


def test_unique_array_values_pass_and_skip(run5):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "services", "field": "name"}}
    files = {"a.yaml": "services:\n  - name: x\n  - name: y\n",
             "b.yaml": "services: []\n",
             "c.yaml": "other: 1\n"}
    res, _, _ = run5(rules, files)
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.events == []


def test_unique_array_values_nested_path(run5):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "app.services", "field": "id"}}
    content = dedent("""
        app:
          services:
            - id: one
            - id: two
            - id: one
        """)
    res, t, b = run5(rules, {"app.yaml": content})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "u",
                             "duplicate values for field 'id' in array at "
                             "'app.services': one")]


def test_collects_errors_across_rules_and_files(run5):
    rules = {
        "a_req": {"type": "require_keys", "scope": "validation", "keys": ["env"]},
        "b_type": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"},
    }
    files = {"one.yaml": "timeout: x\n", "two.yaml": "env: a\ntimeout: y\n",
             "three.yaml": "env: a\ntimeout: 1\n"}
    res, t, b = run5(rules, files)
    assert_failed_unchanged(res, t, b)
    got = sorted((e["file"], e["rule"], e["error"]) for e in res.events)
    assert got == sorted([
        ("one.yaml", "a_req", "missing required key: env"),
        ("one.yaml", "b_type", "expected type number at key 'timeout', got string"),
        ("two.yaml", "b_type", "expected type number at key 'timeout', got string"),
    ])


def test_rules_in_lexicographic_order_within_file(run5):
    rules = {
        "z_rule": {"type": "require_keys", "scope": "validation", "keys": ["z"]},
        "a_rule": {"type": "require_keys", "scope": "validation", "keys": ["a"]},
        "m_rule": {"type": "require_keys", "scope": "validation", "keys": ["m"]},
    }
    res, t, b = run5(rules, {"app.yaml": "x: 1\n"})
    assert_failed_unchanged(res, t, b)
    assert [e["rule"] for e in res.events] == ["a_rule", "m_rule", "z_rule"]


def test_validation_failure_prevents_relocation(run5):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["env"]},
        "move": {"type": "path_rename", "scope": "file",
                 "path_pattern": "services/$name/config.yaml",
                 "new_path": "configs/$name.yaml"},
    }
    res, t, b = run5(rules, {"services/api/config.yaml": "port: 1\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("services/api/config.yaml", "req",
                             "missing required key: env")]


def test_validation_passes_relocation_applies(run5):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["port"]},
        "move": {"type": "path_rename", "scope": "file",
                 "path_pattern": "services/$name/config.yaml",
                 "new_path": "configs/$name.yaml"},
    }
    res, t, _ = run5(rules, {"services/api/config.yaml": "port: 1\n"})
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.events == [{"event": "file_relocated",
                           "from": "services/api/config.yaml",
                           "to": "configs/api.yaml"}]
    assert (t / "configs/api.yaml").exists()


def test_inheritance_failure_leaves_files_unchanged(run5):
    rules = {"t": {"type": "validate_type", "scope": "validation", "key": "timeout",
                   "expected_type": "number"}}
    files = {"base.yaml": 'timeout: "30"\n',
             "app.yaml": "extends: base.yaml\nenvironment: production\n"}
    res, t, b = run5(rules, files, inheritance={"yaml": {"pattern": "extends"}})
    assert_failed_unchanged(res, t, b)
    got = sorted((e["file"], e["error"]) for e in res.events)
    assert got == [
        ("app.yaml", "expected type number at key 'timeout', got string"),
        ("base.yaml", "expected type number at key 'timeout', got string"),
    ]


def test_inheritance_child_override_is_validated(run5):
    rules = {"v": {"type": "validate_value", "scope": "validation", "key": "timeout",
                   "constraint": {"max": 100}}}
    files = {"base.yaml": "timeout: 30\n",
             "app.yaml": "extends: base.yaml\ntimeout: 500\n"}
    res, t, b = run5(rules, files, inheritance={"yaml": {"pattern": "extends"}})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "v",
                             "value 500 at key 'timeout' exceeds max: 100")]


def test_validation_runs_before_transformations(run5):
    # The transformation would fix the value, but validation sees the original.
    rules = {
        "check": {"type": "validate_value", "scope": "validation", "key": "env",
                  "constraint": {"enum": ["prod"]}},
        "fix": {"type": "replace_value", "key": "env", "value": "prod"},
    }
    res, t, b = run5(rules, {"app.yaml": "env: dev\n"})
    assert_failed_unchanged(res, t, b)
    assert res.events == [vf("app.yaml", "check",
                             "value 'dev' at key 'env' not in allowed values: [prod]")]
