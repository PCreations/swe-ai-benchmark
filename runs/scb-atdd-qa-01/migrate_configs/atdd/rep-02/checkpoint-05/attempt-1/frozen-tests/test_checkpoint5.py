"""Acceptance tests for checkpoint 5: validation rules (scope: "validation").
Uses only the public CLI (python migrate.py)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"
TIMEOUT = 30

YAML_INH = {"yaml": {"pattern": "extends"}}


def run(rules_path, target, inheritance=None):
    args = [sys.executable, str(MIGRATE), str(rules_path), str(target)]
    if inheritance is not None:
        args += ["--inheritance", str(inheritance)]
    return subprocess.run(
        args, capture_output=True, text=True, timeout=TIMEOUT, cwd=ROOT,
        stdin=subprocess.DEVNULL,
    )


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def go(tmp_path, rules, files, inheritance=None):
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps(rules))
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    inh_path = None
    if inheritance is not None:
        inh_path = tmp_path / "inheritance.json"
        write(inh_path, json.dumps(inheritance))
    return run(rules_path, target, inh_path), target


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def snapshot(target):
    return sorted(
        (p.relative_to(target).as_posix(), p.read_text(encoding="utf-8"))
        for p in target.rglob("*") if p.is_file()
    )


def fail(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def check_failed(tmp_path, rules, files, expected, inheritance=None, ordered=True):
    """Run, assert exit 1, exact validation events, and that nothing changed."""
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps(rules))
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    inh_path = None
    if inheritance is not None:
        inh_path = tmp_path / "inheritance.json"
        write(inh_path, json.dumps(inheritance))
    before = snapshot(target)
    proc = run(rules_path, target, inh_path)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    got = events(proc.stdout)
    if ordered:
        assert got == expected
    else:
        key = lambda e: json.dumps(e, sort_keys=True)  # noqa: E731
        assert sorted(got, key=key) == sorted(expected, key=key)
    assert snapshot(target) == before
    return proc


def assert_ok(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"


def V(type_, **kw):
    return {"type": type_, "scope": "validation", **kw}


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_example1_require_keys(tmp_path):
    check_failed(tmp_path, {
        "require_database": V("require_keys", keys=["database.host", "database.port"]),
    }, {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"}, [
        fail("app.yaml", "require_database", "missing required key: database.port"),
    ])


def test_example2_validate_type(tmp_path):
    check_failed(tmp_path, {
        "check_timeout_type": V("validate_type", key="timeout", expected_type="number"),
    }, {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'}, [
        fail("app.yaml", "check_timeout_type",
             "expected type number at key 'timeout', got string"),
    ])


def test_example3_enum(tmp_path):
    check_failed(tmp_path, {
        "validate_environment": V("validate_value", key="environment", constraint={
            "enum": ["development", "staging", "production"]}),
    }, {"app.yaml": "environment: testing\n"}, [
        fail("app.yaml", "validate_environment",
             "value 'testing' at key 'environment' not in allowed values: "
             "[development, staging, production]"),
    ])


def test_example4_max(tmp_path):
    check_failed(tmp_path, {
        "validate_timeout": V("validate_value", key="timeout",
                              constraint={"min": 10, "max": 300}),
    }, {"app.yaml": "timeout: 500\n"}, [
        fail("app.yaml", "validate_timeout", "value 500 at key 'timeout' exceeds max: 300"),
    ])


def test_example5_unique_array_values(tmp_path):
    check_failed(tmp_path, {
        "unique_service_names": V("unique_array_values", array_path="services",
                                  field="name"),
    }, {"app.yaml": "services:\n  - name: api\n    port: 8080\n  - name: worker\n"
                    "    port: 8081\n  - name: api\n    port: 8082\n"}, [
        fail("app.yaml", "unique_service_names",
             "duplicate values for field 'name' in array at 'services': api"),
    ])


def test_example6_multiple_files_multiple_failures(tmp_path):
    check_failed(tmp_path, {
        "require_environment": V("require_keys", keys=["environment"]),
        "validate_env_values": V("validate_value", key="environment",
                                 constraint={"enum": ["development", "production"]}),
    }, {"app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"}, [
        fail("app.yaml", "require_environment", "missing required key: environment"),
        fail("worker.yaml", "validate_env_values",
             "value 'testing' at key 'environment' not in allowed values: "
             "[development, production]"),
    ])


def test_example7_validation_passes_transformations_apply(tmp_path):
    proc, target = go(tmp_path, {
        "require_environment": V("require_keys", keys=["environment"]),
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }, {"app.yaml": "environment: production\nregion: us-east-1\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_region"]}]
    assert (target / "app.yaml").read_text(encoding="utf-8") == \
        "environment: production\nregion: us-west-2\n"


def test_example8_validation_after_inheritance(tmp_path):
    proc, target = go(tmp_path, {
        "require_timeout": V("require_keys", keys=["timeout"]),
    }, {"base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": []}]
    assert "timeout: 30" in (target / "app.yaml").read_text(encoding="utf-8")


def test_example9_failure_prevents_all_changes(tmp_path):
    check_failed(tmp_path, {
        "validate_port": V("validate_type", key="port", expected_type="number"),
        "set_environment": {"type": "replace_value", "key": "environment",
                            "value": "production"},
    }, {"app.yaml": 'port: "8080"\nenvironment: development\n'}, [
        fail("app.yaml", "validate_port", "expected type number at key 'port', got string"),
    ])


def test_example10_pattern(tmp_path):
    check_failed(tmp_path, {
        "validate_service_name": V("validate_value", key="service.name",
                                   constraint={"pattern": "^[a-z][a-z0-9-]*$"}),
    }, {"app.yaml": "service:\n  name: MyService123\n"}, [
        fail("app.yaml", "validate_service_name",
             "value 'MyService123' at key 'service.name' does not match pattern: "
             "^[a-z][a-z0-9-]*$"),
    ])


def test_example11_array_pattern_type_with_index(tmp_path):
    check_failed(tmp_path, {
        "validate_endpoint_types": V("validate_type", key="services[*].port",
                                     expected_type="number"),
    }, {"app.yaml": 'services:\n  - name: api\n    port: 8080\n  - name: worker\n'
                    '    port: "8081"\n'}, [
        fail("app.yaml", "validate_endpoint_types",
             "expected type number at key 'services[1].port', got string"),
    ])


def test_example12_length_min(tmp_path):
    check_failed(tmp_path, {
        "validate_name_length": V("validate_value", key="app.name",
                                  constraint={"length_min": 3, "length_max": 20}),
    }, {"app.yaml": "app:\n  name: ab\n"}, [
        fail("app.yaml", "validate_name_length",
             "value at key 'app.name' length 2 is less than min length: 3"),
    ])


# --------------------------------------------------------------------------
# Additional behaviour
# --------------------------------------------------------------------------

def test_require_keys_reports_each_missing_key(tmp_path):
    check_failed(tmp_path, {
        "req": V("require_keys", keys=["database.host", "database.port", "timeout"]),
    }, {"app.yaml": "region: x\n"}, [
        fail("app.yaml", "req", "missing required key: database.host"),
        fail("app.yaml", "req", "missing required key: database.port"),
        fail("app.yaml", "req", "missing required key: timeout"),
    ], ordered=False)


def test_require_keys_null_value_counts_as_present(tmp_path):
    proc, _ = go(tmp_path, {"req": V("require_keys", keys=["a.b"])},
                 {"app.yaml": "a:\n  b: null\n"})
    assert_ok(proc)
    assert events(proc.stdout) == []


def test_all_passing_validation_no_output_no_changes(tmp_path):
    files = {"app.yaml": "environment: production\ntimeout: 30\nname: abc\n"
                         "services:\n  - name: a\n  - name: b\n"}
    proc, target = go(tmp_path, {
        "a": V("require_keys", keys=["environment", "timeout"]),
        "b": V("validate_type", key="timeout", expected_type="number"),
        "c": V("validate_value", key="environment",
               constraint={"enum": ["production"]}),
        "d": V("validate_value", key="timeout", constraint={"min": 30, "max": 30}),
        "e": V("validate_value", key="name",
               constraint={"pattern": "^[a-z]+$", "length_min": 3, "length_max": 3}),
        "f": V("unique_array_values", array_path="services", field="name"),
    }, files)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "app.yaml").read_text(encoding="utf-8") == files["app.yaml"]


def test_missing_keys_skipped_for_non_require_rules(tmp_path):
    proc, _ = go(tmp_path, {
        "b": V("validate_type", key="timeout", expected_type="number"),
        "c": V("validate_value", key="environment", constraint={"enum": ["x"]}),
        "f": V("unique_array_values", array_path="services", field="name"),
        "g": V("unique_array_values", array_path="empty", field="name"),
    }, {"app.yaml": "region: us\nempty: []\n"})
    assert_ok(proc)
    assert events(proc.stdout) == []


def test_number_type_accepts_int_and_float_rejects_boolean(tmp_path):
    check_failed(tmp_path, {
        "t": V("validate_type", key="items[*]", expected_type="number"),
    }, {"app.yaml": "items:\n  - 1\n  - 2.5\n  - true\n"}, [
        fail("app.yaml", "t", "expected type number at key 'items[2]', got boolean"),
    ])


def test_type_names_reported(tmp_path):
    check_failed(tmp_path, {
        "t1": V("validate_type", key="a", expected_type="string"),
        "t2": V("validate_type", key="b", expected_type="string"),
        "t3": V("validate_type", key="c", expected_type="string"),
        "t4": V("validate_type", key="d", expected_type="string"),
        "t5": V("validate_type", key="e", expected_type="string"),
        "t6": V("validate_type", key="f", expected_type="null"),
    }, {"app.yaml": "a: 1\nb: true\nc: [1]\nd:\n  x: 1\ne: null\nf: 0\n"}, [
        fail("app.yaml", "t1", "expected type string at key 'a', got number"),
        fail("app.yaml", "t2", "expected type string at key 'b', got boolean"),
        fail("app.yaml", "t3", "expected type string at key 'c', got array"),
        fail("app.yaml", "t4", "expected type string at key 'd', got object"),
        fail("app.yaml", "t5", "expected type string at key 'e', got null"),
        fail("app.yaml", "t6", "expected type null at key 'f', got number"),
    ])


def test_type_matches_each_kind(tmp_path):
    proc, _ = go(tmp_path, {
        "t1": V("validate_type", key="a", expected_type="string"),
        "t2": V("validate_type", key="b", expected_type="boolean"),
        "t3": V("validate_type", key="c", expected_type="array"),
        "t4": V("validate_type", key="d", expected_type="object"),
        "t5": V("validate_type", key="e", expected_type="null"),
        "t6": V("validate_type", key="f", expected_type="number"),
    }, {"app.yaml": "a: s\nb: false\nc: []\nd: {}\ne: null\nf: 1.5\n"})
    assert_ok(proc)
    assert events(proc.stdout) == []


def test_rules_reported_in_lexicographic_order_within_file(tmp_path):
    check_failed(tmp_path, {
        "zeta": V("require_keys", keys=["z"]),
        "alpha": V("require_keys", keys=["a"]),
        "mid": V("validate_type", key="m", expected_type="string"),
    }, {"app.yaml": "m: 1\n"}, [
        fail("app.yaml", "alpha", "missing required key: a"),
        fail("app.yaml", "mid", "expected type string at key 'm', got number"),
        fail("app.yaml", "zeta", "missing required key: z"),
    ])


def test_errors_collected_across_files_and_formats_no_changes(tmp_path):
    check_failed(tmp_path, {
        "req": V("require_keys", keys=["environment"]),
        "set_x": {"type": "replace_value", "key": "x", "value": 2},
    }, {
        "a.json": '{"x": 1}\n',
        "b.yaml": "x: 1\n",
        "c.toml": "x = 1\n",
        "ok.yaml": "environment: prod\nx: 1\n",
    }, [
        fail("a.json", "req", "missing required key: environment"),
        fail("b.yaml", "req", "missing required key: environment"),
        fail("c.toml", "req", "missing required key: environment"),
    ], ordered=False)


def test_nested_dir_file_path_relative(tmp_path):
    check_failed(tmp_path, {
        "req": V("require_keys", keys=["environment"]),
    }, {"sub/dir/app.yaml": "x: 1\n"}, [
        fail("sub/dir/app.yaml", "req", "missing required key: environment"),
    ])


def test_multiple_constraints_and_logic(tmp_path):
    proc = check_failed(tmp_path, {
        "v": V("validate_value", key="name",
               constraint={"pattern": "^[a-z]+$", "length_min": 3}),
    }, {"app.yaml": "name: abc1\n"}, [
        fail("app.yaml", "v", "value 'abc1' at key 'name' does not match pattern: ^[a-z]+$"),
    ])
    assert proc.returncode == 1


def test_min_violation_reported(tmp_path):
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps({
        "v": V("validate_value", key="timeout", constraint={"min": 10, "max": 300})}))
    target = tmp_path / "configs"
    write(target / "app.yaml", "timeout: 5\n")
    proc = run(rules_path, target)
    assert proc.returncode == 1
    evs = events(proc.stdout)
    assert len(evs) == 1
    assert evs[0]["event"] == "validation_failed"
    assert evs[0]["file"] == "app.yaml" and evs[0]["rule"] == "v"
    assert "5" in evs[0]["error"] and "10" in evs[0]["error"]


def test_length_max_on_array_reported(tmp_path):
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps({
        "v": V("validate_value", key="tags", constraint={"length_max": 2})}))
    target = tmp_path / "configs"
    write(target / "app.yaml", "tags: [a, b, c]\n")
    proc = run(rules_path, target)
    assert proc.returncode == 1
    evs = events(proc.stdout)
    assert len(evs) == 1
    assert evs[0]["event"] == "validation_failed" and evs[0]["rule"] == "v"
    assert "tags" in evs[0]["error"] and "3" in evs[0]["error"]


def test_bounds_inclusive(tmp_path):
    proc, _ = go(tmp_path, {
        "v": V("validate_value", key="t", constraint={"min": 10, "max": 300}),
        "w": V("validate_value", key="s", constraint={"length_min": 2, "length_max": 2}),
    }, {"a.yaml": "t: 10\ns: ab\n", "b.yaml": "t: 300\ns: [1, 2]\n"})
    assert_ok(proc)
    assert events(proc.stdout) == []


def test_pattern_converts_number_to_string(tmp_path):
    proc, _ = go(tmp_path, {
        "v": V("validate_value", key="port", constraint={"pattern": "^[0-9]{4}$"}),
    }, {"app.yaml": "port: 8080\n"})
    assert_ok(proc)
    assert events(proc.stdout) == []


def test_unique_array_nested_path_no_duplicates_passes(tmp_path):
    proc, _ = go(tmp_path, {
        "u": V("unique_array_values", array_path="app.services", field="name"),
    }, {"app.yaml": "app:\n  services:\n    - name: a\n    - name: b\n"})
    assert_ok(proc)
    assert events(proc.stdout) == []


def test_unique_array_nested_path_duplicate(tmp_path):
    check_failed(tmp_path, {
        "u": V("unique_array_values", array_path="app.services", field="name"),
    }, {"app.yaml": "app:\n  services:\n    - name: a\n    - name: a\n"}, [
        fail("app.yaml", "u",
             "duplicate values for field 'name' in array at 'app.services': a"),
    ])


def test_validation_uses_merged_config_failure(tmp_path):
    check_failed(tmp_path, {
        "t": V("validate_type", key="timeout", expected_type="number"),
    }, {"base.yaml": 'timeout: "30"\n',
        "app.yaml": "extends: base.yaml\nenvironment: production\n"}, [
        fail("app.yaml", "t", "expected type number at key 'timeout', got string"),
    ], inheritance=YAML_INH, ordered=False)


def test_validation_failure_prevents_relocation(tmp_path):
    check_failed(tmp_path, {
        "req": V("require_keys", keys=["environment"]),
        "mv": {"type": "path_rename", "scope": "file",
               "path_pattern": "services/$name/config.yaml",
               "new_path": "configs/$name.yaml"},
    }, {"services/api/config.yaml": "x: 1\n"}, [
        fail("services/api/config.yaml", "req", "missing required key: environment"),
    ])


def test_validation_rules_not_reported_as_applied(tmp_path):
    proc, target = go(tmp_path, {
        "a_req": V("require_keys", keys=["x"]),
        "b_set": {"type": "replace_value", "key": "x", "value": 2},
    }, {"app.json": '{"x": 1}\n'})
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["b_set"]}]
    assert json.loads((target / "app.json").read_text(encoding="utf-8")) == {"x": 2}
