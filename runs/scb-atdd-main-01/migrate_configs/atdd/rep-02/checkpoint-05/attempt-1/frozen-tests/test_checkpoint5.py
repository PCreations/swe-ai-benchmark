import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"

INH_YAML = {"yaml": {"pattern": "extends"}}


def run(rules_path, target, inheritance=None, timeout=30):
    cmd = [sys.executable, str(MIGRATE), str(rules_path), str(target)]
    if inheritance is not None:
        cmd += ["--inheritance", str(inheritance)]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=str(ROOT),
    )


def write(p, content):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def setup(tmp_path, rules, files, inheritance=None):
    rules_path = write(tmp_path / "rules.json", json.dumps(rules))
    target = tmp_path / "configs_root"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    inh_path = None
    if inheritance is not None:
        inh_path = write(tmp_path / "inheritance.json", json.dumps(inheritance))
    return rules_path, target, inh_path


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def tree(target):
    return sorted(
        p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()
    )


def snapshot(target):
    return {rel: (target / rel).read_text(encoding="utf-8") for rel in tree(target)}


def vf(file, rule, err):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": err}


def key(e):
    return json.dumps(e, sort_keys=True)


def run_fail(tmp_path, rules, files, inheritance=None):
    """Run expecting validation failure; assert no file changes, return events."""
    rules_path, target, inh = setup(tmp_path, rules, files, inheritance)
    before = snapshot(target)
    r = run(rules_path, target, inh)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert snapshot(target) == before
    evs = events(r.stdout)
    assert evs, r.stderr
    assert all(e.get("event") == "validation_failed" for e in evs), evs
    return evs


# --------------------------------------------------------------------------
# require_keys
# --------------------------------------------------------------------------

def test_example1_require_keys(tmp_path):
    rules = {"require_database": {
        "type": "require_keys", "scope": "validation",
        "keys": ["database.host", "database.port"]}}
    evs = run_fail(tmp_path, rules, {
        "app.yaml": "database:\n  host: localhost\ntimeout: 30\n"})
    assert evs == [vf("app.yaml", "require_database",
                      "missing required key: database.port")]


def test_require_keys_multiple_missing_all_reported(tmp_path):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.host", "database.port", "timeout"]}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "region: us\n"})
    expected = [vf("app.yaml", "req", "missing required key: %s" % k)
                for k in ["database.host", "database.port", "timeout"]]
    assert sorted(map(key, evs)) == sorted(map(key, expected))


def test_require_keys_passes_no_events(tmp_path):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.host", "timeout"]}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "app.yaml": "database:\n  host: x\ntimeout: 30\n"})
    before = snapshot(target)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == []
    assert snapshot(target) == before


def test_require_keys_null_value_counts_as_present(tmp_path):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["timeout"]}}
    rules_path, target, _ = setup(tmp_path, rules, {"app.json": '{"timeout": null}\n'})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_require_keys_json_and_toml(tmp_path):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["database.port"]}}
    evs = run_fail(tmp_path, rules, {
        "a.json": '{"database": {"host": "x"}}\n',
        "b.toml": '[database]\nport = 5432\n',
        "c.toml": '[database]\nhost = "x"\n',
    })
    expected = [vf("a.json", "req", "missing required key: database.port"),
                vf("c.toml", "req", "missing required key: database.port")]
    assert sorted(map(key, evs)) == sorted(map(key, expected))


# --------------------------------------------------------------------------
# validate_type
# --------------------------------------------------------------------------

def test_example2_validate_type(tmp_path):
    rules = {"check_timeout_type": {
        "type": "validate_type", "scope": "validation",
        "key": "timeout", "expected_type": "number"}}
    evs = run_fail(tmp_path, rules, {
        "app.yaml": 'timeout: "30"\nregion: us-west-2\n'})
    assert evs == [vf("app.yaml", "check_timeout_type",
                      "expected type number at key 'timeout', got string")]


def test_validate_type_skips_missing_key(tmp_path):
    rules = {"t": {"type": "validate_type", "scope": "validation",
                   "key": "timeout", "expected_type": "number"}}
    rules_path, target, _ = setup(tmp_path, rules, {"app.yaml": "region: x\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_type_all_types_pass(tmp_path):
    rules = {
        "t_arr": {"type": "validate_type", "scope": "validation",
                  "key": "a", "expected_type": "array"},
        "t_bool": {"type": "validate_type", "scope": "validation",
                   "key": "b", "expected_type": "boolean"},
        "t_float": {"type": "validate_type", "scope": "validation",
                    "key": "f", "expected_type": "number"},
        "t_int": {"type": "validate_type", "scope": "validation",
                  "key": "i", "expected_type": "number"},
        "t_null": {"type": "validate_type", "scope": "validation",
                   "key": "n", "expected_type": "null"},
        "t_obj": {"type": "validate_type", "scope": "validation",
                  "key": "o", "expected_type": "object"},
        "t_str": {"type": "validate_type", "scope": "validation",
                  "key": "s", "expected_type": "string"},
    }
    content = json.dumps({"a": [1], "b": True, "f": 1.5, "i": 3, "n": None,
                          "o": {"x": 1}, "s": "hi"}) + "\n"
    rules_path, target, _ = setup(tmp_path, rules, {"app.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_type_reports_actual_type_names(tmp_path):
    rules = {
        "r1": {"type": "validate_type", "scope": "validation",
               "key": "a", "expected_type": "string"},
        "r2": {"type": "validate_type", "scope": "validation",
               "key": "b", "expected_type": "string"},
        "r3": {"type": "validate_type", "scope": "validation",
               "key": "f", "expected_type": "string"},
        "r4": {"type": "validate_type", "scope": "validation",
               "key": "n", "expected_type": "string"},
        "r5": {"type": "validate_type", "scope": "validation",
               "key": "o", "expected_type": "string"},
        "r6": {"type": "validate_type", "scope": "validation",
               "key": "s", "expected_type": "array"},
    }
    content = json.dumps({"a": [1], "b": False, "f": 2.5, "n": None,
                          "o": {"x": 1}, "s": "hi"}) + "\n"
    evs = run_fail(tmp_path, rules, {"app.json": content})
    assert evs == [
        vf("app.json", "r1", "expected type string at key 'a', got array"),
        vf("app.json", "r2", "expected type string at key 'b', got boolean"),
        vf("app.json", "r3", "expected type string at key 'f', got number"),
        vf("app.json", "r4", "expected type string at key 'n', got null"),
        vf("app.json", "r5", "expected type string at key 'o', got object"),
        vf("app.json", "r6", "expected type array at key 's', got string"),
    ]


def test_validate_type_boolean_is_not_number(tmp_path):
    rules = {"t": {"type": "validate_type", "scope": "validation",
                   "key": "enabled", "expected_type": "number"}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "enabled: true\n"})
    assert evs == [vf("app.yaml", "t",
                      "expected type number at key 'enabled', got boolean")]


def test_example11_array_wildcard_type(tmp_path):
    rules = {"validate_endpoint_types": {
        "type": "validate_type", "scope": "validation",
        "key": "services[*].port", "expected_type": "number"}}
    evs = run_fail(tmp_path, rules, {"app.yaml": (
        "services:\n  - name: api\n    port: 8080\n"
        "  - name: worker\n    port: \"8081\"\n")})
    assert evs == [vf("app.yaml", "validate_endpoint_types",
                      "expected type number at key 'services[1].port', got string")]


def test_array_wildcard_type_multiple_indices(tmp_path):
    rules = {"t": {"type": "validate_type", "scope": "validation",
                   "key": "services[*].port", "expected_type": "number"}}
    evs = run_fail(tmp_path, rules, {"app.yaml": (
        "services:\n  - port: \"1\"\n  - port: 2\n  - port: \"3\"\n")})
    expected = [
        vf("app.yaml", "t", "expected type number at key 'services[0].port', got string"),
        vf("app.yaml", "t", "expected type number at key 'services[2].port', got string"),
    ]
    assert sorted(map(key, evs)) == sorted(map(key, expected))


# --------------------------------------------------------------------------
# validate_value
# --------------------------------------------------------------------------

def test_example3_enum(tmp_path):
    rules = {"validate_environment": {
        "type": "validate_value", "scope": "validation", "key": "environment",
        "constraint": {"enum": ["development", "staging", "production"]}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "environment: testing\n"})
    assert evs == [vf(
        "app.yaml", "validate_environment",
        "value 'testing' at key 'environment' not in allowed values: "
        "[development, staging, production]")]


def test_enum_passes(tmp_path):
    rules = {"v": {"type": "validate_value", "scope": "validation",
                   "key": "environment",
                   "constraint": {"enum": ["development", "production"]}}}
    rules_path, target, _ = setup(tmp_path, rules, {"app.yaml": "environment: production\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_example4_max(tmp_path):
    rules = {"validate_timeout": {
        "type": "validate_value", "scope": "validation", "key": "timeout",
        "constraint": {"min": 10, "max": 300}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "timeout: 500\n"})
    assert evs == [vf("app.yaml", "validate_timeout",
                      "value 500 at key 'timeout' exceeds max: 300")]


def test_spec_max_message(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "timeout", "constraint": {"max": 100}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "timeout: 150\n"})
    assert evs == [vf("app.yaml", "r", "value 150 at key 'timeout' exceeds max: 100")]


def test_min_violation_fails(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "timeout", "constraint": {"min": 10, "max": 300}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "timeout: 5\n"})
    assert len(evs) == 1
    assert evs[0]["file"] == "app.yaml"
    assert evs[0]["rule"] == "r"
    assert isinstance(evs[0]["error"], str) and evs[0]["error"]


def test_min_max_bounds_inclusive(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "timeout", "constraint": {"min": 10, "max": 300}}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "a.yaml": "timeout: 10\n", "b.yaml": "timeout: 300\n", "c.yaml": "timeout: 50\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_skips_missing_key(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "environment", "constraint": {"enum": ["prod"]}}}
    rules_path, target, _ = setup(tmp_path, rules, {"app.yaml": "timeout: 30\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_example10_pattern(tmp_path):
    rules = {"validate_service_name": {
        "type": "validate_value", "scope": "validation", "key": "service.name",
        "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "service:\n  name: MyService123\n"})
    assert evs == [vf(
        "app.yaml", "validate_service_name",
        "value 'MyService123' at key 'service.name' does not match pattern: "
        "^[a-z][a-z0-9-]*$")]


def test_pattern_converts_number_to_string(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "port", "constraint": {"pattern": "^[0-9]+$"}}}
    rules_path, target, _ = setup(tmp_path, rules, {"app.yaml": "port: 8080\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_example12_length_min(tmp_path):
    rules = {"validate_name_length": {
        "type": "validate_value", "scope": "validation", "key": "app.name",
        "constraint": {"length_min": 3, "length_max": 20}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "app:\n  name: ab\n"})
    assert evs == [vf("app.yaml", "validate_name_length",
                      "value at key 'app.name' length 2 is less than min length: 3")]


def test_length_max_violation_fails(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "name", "constraint": {"length_min": 1, "length_max": 3}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "name: abcdef\n"})
    assert len(evs) == 1
    assert evs[0]["file"] == "app.yaml" and evs[0]["rule"] == "r"


def test_length_applies_to_arrays(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "hosts", "constraint": {"length_min": 3}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": "hosts:\n  - a\n  - b\n"})
    assert evs == [vf("app.yaml", "r",
                      "value at key 'hosts' length 2 is less than min length: 3")]


def test_length_within_bounds_passes(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "name", "constraint": {"length_min": 3, "length_max": 5}}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "a.yaml": "name: abc\n", "b.yaml": "name: abcde\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_validate_value_array_wildcard_index_in_message(tmp_path):
    rules = {"r": {"type": "validate_value", "scope": "validation",
                   "key": "services[*].port", "constraint": {"max": 9000}}}
    evs = run_fail(tmp_path, rules, {"app.yaml": (
        "services:\n  - port: 8080\n  - port: 9500\n")})
    assert evs == [vf("app.yaml", "r",
                      "value 9500 at key 'services[1].port' exceeds max: 9000")]


# --------------------------------------------------------------------------
# unique_array_values
# --------------------------------------------------------------------------

def test_example5_unique_array_values(tmp_path):
    rules = {"unique_service_names": {
        "type": "unique_array_values", "scope": "validation",
        "array_path": "services", "field": "name"}}
    evs = run_fail(tmp_path, rules, {"app.yaml": (
        "services:\n  - name: api\n    port: 8080\n"
        "  - name: worker\n    port: 8081\n"
        "  - name: api\n    port: 8082\n")})
    assert evs == [vf("app.yaml", "unique_service_names",
                      "duplicate values for field 'name' in array at 'services': api")]


def test_unique_array_values_passes_and_skips(tmp_path):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "services", "field": "name"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "a.yaml": "services:\n  - name: api\n  - name: worker\n",
        "b.yaml": "services: []\n",
        "c.yaml": "other: 1\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == []


def test_unique_array_values_nested_path(tmp_path):
    rules = {"u": {"type": "unique_array_values", "scope": "validation",
                   "array_path": "app.services", "field": "name"}}
    evs = run_fail(tmp_path, rules, {"app.json": json.dumps(
        {"app": {"services": [{"name": "db"}, {"name": "db"}]}}) + "\n"})
    assert evs == [vf("app.json", "u",
                      "duplicate values for field 'name' in array at 'app.services': db")]


# --------------------------------------------------------------------------
# Pipeline / aggregation
# --------------------------------------------------------------------------

def test_example6_multiple_files_multiple_failures(tmp_path):
    rules = {
        "require_environment": {"type": "require_keys", "scope": "validation",
                                "keys": ["environment"]},
        "validate_env_values": {"type": "validate_value", "scope": "validation",
                                "key": "environment",
                                "constraint": {"enum": ["development", "production"]}},
    }
    evs = run_fail(tmp_path, rules, {
        "app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"})
    assert evs == [
        vf("app.yaml", "require_environment", "missing required key: environment"),
        vf("worker.yaml", "validate_env_values",
           "value 'testing' at key 'environment' not in allowed values: "
           "[development, production]"),
    ]


def test_rules_in_lexicographic_order_within_file(tmp_path):
    rules = {
        "z_type": {"type": "validate_type", "scope": "validation",
                   "key": "port", "expected_type": "number"},
        "a_req": {"type": "require_keys", "scope": "validation", "keys": ["host"]},
        "m_enum": {"type": "validate_value", "scope": "validation",
                   "key": "env", "constraint": {"enum": ["prod"]}},
    }
    evs = run_fail(tmp_path, rules, {"app.yaml": 'port: "x"\nenv: dev\n'})
    assert evs == [
        vf("app.yaml", "a_req", "missing required key: host"),
        vf("app.yaml", "m_enum",
           "value 'dev' at key 'env' not in allowed values: [prod]"),
        vf("app.yaml", "z_type", "expected type number at key 'port', got string"),
    ]


def test_example7_validation_passes_transformations_apply(tmp_path):
    rules = {
        "require_environment": {"type": "require_keys", "scope": "validation",
                                "keys": ["environment"]},
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }
    rules_path, target, _ = setup(tmp_path, rules, {
        "app.yaml": "environment: production\nregion: us-east-1\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_region"]}]
    assert (target / "app.yaml").read_text() == "environment: production\nregion: us-west-2\n"


def test_example8_validation_with_inheritance(tmp_path):
    rules = {"require_timeout": {"type": "require_keys", "scope": "validation",
                                 "keys": ["timeout"]}}
    rules_path, target, inh = setup(tmp_path, rules, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n",
    }, INH_YAML)
    r = run(rules_path, target, inh)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": []}]
    data = yaml.safe_load((target / "app.yaml").read_text())
    assert data["timeout"] == 30
    assert data["environment"] == "production"


def test_validation_uses_merged_values_from_parent(tmp_path):
    rules = {"t": {"type": "validate_type", "scope": "validation",
                   "key": "timeout", "expected_type": "number"}}
    evs = run_fail(tmp_path, rules, {
        "base.yaml": 'timeout: "30"\n',
        "app.yaml": "extends: base.yaml\nenvironment: production\n",
    }, INH_YAML)
    expected = [
        vf("app.yaml", "t", "expected type number at key 'timeout', got string"),
        vf("base.yaml", "t", "expected type number at key 'timeout', got string"),
    ]
    assert sorted(map(key, evs)) == sorted(map(key, expected))


def test_inheritance_failure_does_not_modify_files(tmp_path):
    rules = {"req": {"type": "require_keys", "scope": "validation",
                     "keys": ["region"]}}
    evs = run_fail(tmp_path, rules, {
        "base.yaml": "timeout: 30\nregion: us\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n",
        "other.yaml": "timeout: 1\n",
    }, INH_YAML)
    assert evs == [vf("other.yaml", "req", "missing required key: region")]


def test_example9_failure_prevents_all_changes(tmp_path):
    rules = {
        "validate_port": {"type": "validate_type", "scope": "validation",
                          "key": "port", "expected_type": "number"},
        "set_environment": {"type": "replace_value", "key": "environment",
                            "value": "production"},
    }
    evs = run_fail(tmp_path, rules, {
        "app.yaml": 'port: "8080"\nenvironment: development\n',
        "ok.yaml": "port: 1\nenvironment: development\n",
    })
    assert evs == [vf("app.yaml", "validate_port",
                      "expected type number at key 'port', got string")]


def test_failure_prevents_relocations(tmp_path):
    rules = {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["name"]},
        "move": {"type": "path_rename", "scope": "file",
                 "path_pattern": "services/$name/config.yaml",
                 "new_path": "configs/$name.yaml"},
    }
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/api/config.yaml": "port: 1\n"})
    before_tree = tree(target)
    r = run(rules_path, target)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert tree(target) == before_tree
    assert events(r.stdout) == [
        vf("services/api/config.yaml", "req", "missing required key: name")]


def test_validation_rules_not_in_rules_applied(tmp_path):
    rules = {
        "a_check": {"type": "validate_type", "scope": "validation",
                    "key": "port", "expected_type": "number"},
        "set_port": {"type": "replace_value", "key": "port", "value": 9090},
    }
    rules_path, target, _ = setup(tmp_path, rules, {"app.yaml": "port: 8080\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_port"]}]


def test_validation_runs_before_transformations(tmp_path):
    # The transformation would fix the value, but validation sees the original.
    rules = {
        "check": {"type": "validate_type", "scope": "validation",
                  "key": "port", "expected_type": "number"},
        "fix_port": {"type": "replace_value", "key": "port", "value": 8080},
    }
    evs = run_fail(tmp_path, rules, {"app.yaml": 'port: "8080"\n'})
    assert evs == [vf("app.yaml", "check",
                      "expected type number at key 'port', got string")]


def test_validation_subdirectory_relative_path(tmp_path):
    rules = {"req": {"type": "require_keys", "scope": "validation", "keys": ["x"]}}
    evs = run_fail(tmp_path, rules, {"sub/dir/app.json": '{"y": 1}\n'})
    assert evs == [vf("sub/dir/app.json", "req", "missing required key: x")]
