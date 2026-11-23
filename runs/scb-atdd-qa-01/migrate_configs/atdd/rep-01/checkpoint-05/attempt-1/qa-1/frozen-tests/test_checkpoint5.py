"""Acceptance tests for checkpoint 5: validation rules (scope: "validation")."""
import json

from conftest import load_yaml, run_migrate, write_rules, write_tree


def failed(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


def updated(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def snapshot(base):
    return {p.relative_to(base).as_posix(): p.read_bytes()
            for p in sorted(base.rglob("*")) if p.is_file()}


def assert_failed_untouched(r, configs, before):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.events, r.stdout
    assert all(e["event"] == "validation_failed" for e in r.events), r.events
    assert snapshot(configs) == before


def run_case(workspace, rules, files, *extra):
    tmp, configs = workspace
    rules_path = write_rules(tmp / "rules.json", rules)
    write_tree(configs, files)
    before = snapshot(configs)
    r = run_migrate(rules_path, configs, *extra)
    return r, configs, before


# ================================================================ spec examples


def test_example1_require_keys(workspace):
    r, configs, before = run_case(workspace, {
        "require_database": {"type": "require_keys", "scope": "validation",
                             "keys": ["database.host", "database.port"]}
    }, {"app.yaml": "database:\n  host: localhost\ntimeout: 30\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "require_database",
                               "missing required key: database.port")]


def test_example2_validate_type(workspace):
    r, configs, before = run_case(workspace, {
        "check_timeout_type": {"type": "validate_type", "scope": "validation",
                               "key": "timeout", "expected_type": "number"}
    }, {"app.yaml": 'timeout: "30"\nregion: us-west-2\n'})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "check_timeout_type",
                               "expected type number at key 'timeout', got string")]


def test_example3_enum(workspace):
    r, configs, before = run_case(workspace, {
        "validate_environment": {"type": "validate_value", "scope": "validation",
                                 "key": "environment",
                                 "constraint": {"enum": ["development", "staging", "production"]}}
    }, {"app.yaml": "environment: testing\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed(
        "app.yaml", "validate_environment",
        "value 'testing' at key 'environment' not in allowed values: "
        "[development, staging, production]")]


def test_example4_max(workspace):
    r, configs, before = run_case(workspace, {
        "validate_timeout": {"type": "validate_value", "scope": "validation",
                             "key": "timeout", "constraint": {"min": 10, "max": 300}}
    }, {"app.yaml": "timeout: 500\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "validate_timeout",
                               "value 500 at key 'timeout' exceeds max: 300")]


def test_example5_unique_array_values(workspace):
    r, configs, before = run_case(workspace, {
        "unique_service_names": {"type": "unique_array_values", "scope": "validation",
                                 "array_path": "services", "field": "name"}
    }, {"app.yaml": "services:\n  - name: api\n    port: 8080\n  - name: worker\n"
                    "    port: 8081\n  - name: api\n    port: 8082\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "unique_service_names",
                               "duplicate values for field 'name' in array at 'services': api")]


def test_example6_multiple_files_multiple_failures(workspace):
    r, configs, before = run_case(workspace, {
        "require_environment": {"type": "require_keys", "scope": "validation",
                                "keys": ["environment"]},
        "validate_env_values": {"type": "validate_value", "scope": "validation",
                                "key": "environment",
                                "constraint": {"enum": ["development", "production"]}},
    }, {"app.yaml": "timeout: 30\n", "worker.yaml": "environment: testing\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [
        failed("app.yaml", "require_environment", "missing required key: environment"),
        failed("worker.yaml", "validate_env_values",
               "value 'testing' at key 'environment' not in allowed values: "
               "[development, production]"),
    ]


def test_example7_validation_passes_transformations_apply(workspace):
    r, configs, _ = run_case(workspace, {
        "require_environment": {"type": "require_keys", "scope": "validation",
                                "keys": ["environment"]},
        "set_region": {"type": "replace_value", "key": "region", "value": "us-west-2"},
    }, {"app.yaml": "environment: production\nregion: us-east-1\n"})
    assert r.returncode == 0, r.stderr
    assert r.events == [updated("app.yaml", ["set_region"])]
    assert load_yaml(configs / "app.yaml") == {"environment": "production",
                                               "region": "us-west-2"}


def test_example8_validation_with_inheritance(workspace):
    tmp, configs = workspace
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
    r, configs, _ = run_case(workspace, {
        "require_timeout": {"type": "require_keys", "scope": "validation",
                            "keys": ["timeout"]}
    }, {"base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n"},
        "--inheritance", inh)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [updated("app.yaml", [])]
    data = load_yaml(configs / "app.yaml")
    assert data.get("timeout") == 30
    assert data.get("environment") == "production"


def test_example9_validation_failure_prevents_all_changes(workspace):
    r, configs, before = run_case(workspace, {
        "validate_port": {"type": "validate_type", "scope": "validation",
                          "key": "port", "expected_type": "number"},
        "set_environment": {"type": "replace_value", "key": "environment",
                            "value": "production"},
    }, {"app.yaml": 'port: "8080"\nenvironment: development\n'})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "validate_port",
                               "expected type number at key 'port', got string")]


def test_example10_pattern(workspace):
    r, configs, before = run_case(workspace, {
        "validate_service_name": {"type": "validate_value", "scope": "validation",
                                  "key": "service.name",
                                  "constraint": {"pattern": "^[a-z][a-z0-9-]*$"}}
    }, {"app.yaml": "service:\n  name: MyService123\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed(
        "app.yaml", "validate_service_name",
        "value 'MyService123' at key 'service.name' does not match pattern: ^[a-z][a-z0-9-]*$")]


def test_example11_array_wildcard_type(workspace):
    r, configs, before = run_case(workspace, {
        "validate_endpoint_types": {"type": "validate_type", "scope": "validation",
                                    "key": "services[*].port", "expected_type": "number"}
    }, {"app.yaml": "services:\n  - name: api\n    port: 8080\n  - name: worker\n"
                    '    port: "8081"\n'})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "validate_endpoint_types",
                               "expected type number at key 'services[1].port', got string")]


def test_example12_length_min(workspace):
    r, configs, before = run_case(workspace, {
        "validate_name_length": {"type": "validate_value", "scope": "validation",
                                 "key": "app.name",
                                 "constraint": {"length_min": 3, "length_max": 20}}
    }, {"app.yaml": "app:\n  name: ab\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "validate_name_length",
                               "value at key 'app.name' length 2 is less than min length: 3")]


# ================================================================ additional behavior


def test_require_keys_reports_every_missing_key(workspace):
    r, configs, before = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation",
                "keys": ["database.host", "database.port", "timeout"]}
    }, {"app.yaml": "region: x\n"})
    assert_failed_untouched(r, configs, before)
    assert sorted(e["error"] for e in r.events) == sorted([
        "missing required key: database.host",
        "missing required key: database.port",
        "missing required key: timeout",
    ])
    assert all(e["file"] == "app.yaml" and e["rule"] == "req" for e in r.events)


def test_validation_only_passing_produces_no_validation_events(workspace):
    r, configs, before = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["a.b"]},
        "typ": {"type": "validate_type", "scope": "validation",
                "key": "a.b", "expected_type": "number"},
        "val": {"type": "validate_value", "scope": "validation", "key": "a.b",
                "constraint": {"min": 1, "max": 10}},
    }, {"app.yaml": "a:\n  b: 5\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not any(e["event"] == "validation_failed" for e in r.events)
    assert load_yaml(configs / "app.yaml") == {"a": {"b": 5}}


def test_missing_keys_skipped_by_non_require_rules(workspace):
    r, configs, _ = run_case(workspace, {
        "typ": {"type": "validate_type", "scope": "validation",
                "key": "missing", "expected_type": "number"},
        "val": {"type": "validate_value", "scope": "validation", "key": "nope.deep",
                "constraint": {"enum": ["a"]}},
        "uniq": {"type": "unique_array_values", "scope": "validation",
                 "array_path": "services", "field": "name"},
        "uniq_empty": {"type": "unique_array_values", "scope": "validation",
                       "array_path": "empty", "field": "name"},
        "set": {"type": "replace_value", "key": "region", "value": "eu"},
    }, {"app.yaml": "region: us\nempty: []\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [updated("app.yaml", ["set"])]
    assert load_yaml(configs / "app.yaml") == {"region": "eu", "empty": []}


def test_type_names_reported(workspace):
    r, configs, before = run_case(workspace, {
        "t_arr": {"type": "validate_type", "scope": "validation",
                  "key": "a", "expected_type": "array"},
        "t_bool": {"type": "validate_type", "scope": "validation",
                   "key": "b", "expected_type": "boolean"},
        "t_null": {"type": "validate_type", "scope": "validation",
                   "key": "c", "expected_type": "null"},
        "t_num": {"type": "validate_type", "scope": "validation",
                  "key": "d", "expected_type": "number"},
        "t_obj": {"type": "validate_type", "scope": "validation",
                  "key": "e", "expected_type": "object"},
        "t_str": {"type": "validate_type", "scope": "validation",
                  "key": "f", "expected_type": "string"},
    }, {"app.json": json.dumps({
        "a": {"x": 1}, "b": "yes", "c": 0, "d": True, "e": [1], "f": None})})
    assert_failed_untouched(r, configs, before)
    assert r.events == [
        failed("app.json", "t_arr", "expected type array at key 'a', got object"),
        failed("app.json", "t_bool", "expected type boolean at key 'b', got string"),
        failed("app.json", "t_null", "expected type null at key 'c', got number"),
        failed("app.json", "t_num", "expected type number at key 'd', got boolean"),
        failed("app.json", "t_obj", "expected type object at key 'e', got array"),
        failed("app.json", "t_str", "expected type string at key 'f', got null"),
    ]


def test_matching_types_pass(workspace):
    r, configs, before = run_case(workspace, {
        "t_arr": {"type": "validate_type", "scope": "validation",
                  "key": "a", "expected_type": "array"},
        "t_bool": {"type": "validate_type", "scope": "validation",
                   "key": "b", "expected_type": "boolean"},
        "t_null": {"type": "validate_type", "scope": "validation",
                   "key": "c", "expected_type": "null"},
        "t_int": {"type": "validate_type", "scope": "validation",
                  "key": "d", "expected_type": "number"},
        "t_float": {"type": "validate_type", "scope": "validation",
                    "key": "d2", "expected_type": "number"},
        "t_obj": {"type": "validate_type", "scope": "validation",
                  "key": "e", "expected_type": "object"},
        "t_str": {"type": "validate_type", "scope": "validation",
                  "key": "f", "expected_type": "string"},
    }, {"app.json": json.dumps({
        "a": [1], "b": False, "c": None, "d": 3, "d2": 1.5, "e": {}, "f": "s"})})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not any(e["event"] == "validation_failed" for e in r.events)
    assert snapshot(configs) == before


def test_rules_in_lexicographic_order_within_file(workspace):
    r, configs, before = run_case(workspace, {
        "z_rule": {"type": "require_keys", "scope": "validation", "keys": ["zzz"]},
        "a_rule": {"type": "require_keys", "scope": "validation", "keys": ["aaa"]},
        "m_rule": {"type": "validate_type", "scope": "validation",
                   "key": "port", "expected_type": "number"},
    }, {"app.yaml": "port: abc\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [
        failed("app.yaml", "a_rule", "missing required key: aaa"),
        failed("app.yaml", "m_rule", "expected type number at key 'port', got string"),
        failed("app.yaml", "z_rule", "missing required key: zzz"),
    ]


def test_one_failing_file_blocks_changes_to_all_files(workspace):
    r, configs, before = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "set": {"type": "replace_value", "key": "region", "value": "eu"},
    }, {"a.yaml": "environment: prod\nregion: us\n",
        "b.json": json.dumps({"region": "us"}),
        "sub/c.yaml": "environment: dev\nregion: us\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("b.json", "req", "missing required key: environment")]


def test_nested_file_paths_relative(workspace):
    r, configs, before = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["name"]},
    }, {"svc/api/config.yaml": "port: 1\n", "top.yaml": "name: ok\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("svc/api/config.yaml", "req", "missing required key: name")]


def test_validation_failure_prevents_file_relocation(workspace):
    r, configs, before = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["environment"]},
        "move": {"type": "path_rename", "scope": "file",
                 "path_pattern": "services/$name/config.yaml",
                 "new_path": "flat/$name.yaml"},
    }, {"services/api/config.yaml": "port: 1\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("services/api/config.yaml", "req",
                               "missing required key: environment")]


def test_validation_passes_then_relocation_happens(workspace):
    r, configs, _ = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["port"]},
        "move": {"type": "path_rename", "scope": "file",
                 "path_pattern": "services/$name/config.yaml",
                 "new_path": "flat/$name.yaml"},
    }, {"services/api/config.yaml": "port: 1\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [{"event": "file_relocated", "from": "services/api/config.yaml",
                         "to": "flat/api.yaml"}]
    assert (configs / "flat/api.yaml").is_file()


def test_validation_runs_on_merged_inherited_values(workspace):
    tmp, configs = workspace
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
    r, configs, before = run_case(workspace, {
        "env": {"type": "validate_value", "scope": "validation", "key": "timeout",
                "constraint": {"max": 100}},
    }, {"base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\ntimeout: 500\n"},
        "--inheritance", inh)
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "env",
                               "value 500 at key 'timeout' exceeds max: 100")]


def test_enum_numbers_and_passing_enum(workspace):
    r, configs, _ = run_case(workspace, {
        "env": {"type": "validate_value", "scope": "validation", "key": "environment",
                "constraint": {"enum": ["development", "production"]}},
    }, {"app.yaml": "environment: production\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not any(e["event"] == "validation_failed" for e in r.events)


def test_min_violation_reported(workspace):
    r, configs, before = run_case(workspace, {
        "rng": {"type": "validate_value", "scope": "validation", "key": "timeout",
                "constraint": {"min": 10, "max": 300}},
    }, {"app.yaml": "timeout: 5\n"})
    assert_failed_untouched(r, configs, before)
    assert len(r.events) == 1
    e = r.events[0]
    assert (e["file"], e["rule"]) == ("app.yaml", "rng")
    assert "5" in e["error"] and "10" in e["error"] and "timeout" in e["error"]


def test_bounds_are_inclusive(workspace):
    r, configs, _ = run_case(workspace, {
        "lo": {"type": "validate_value", "scope": "validation", "key": "a",
               "constraint": {"min": 10, "max": 300}},
        "hi": {"type": "validate_value", "scope": "validation", "key": "b",
               "constraint": {"min": 10, "max": 300}},
        "len": {"type": "validate_value", "scope": "validation", "key": "s",
                "constraint": {"length_min": 3, "length_max": 3}},
    }, {"app.yaml": "a: 10\nb: 300\ns: abc\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not any(e["event"] == "validation_failed" for e in r.events)


def test_length_max_on_array(workspace):
    r, configs, before = run_case(workspace, {
        "len": {"type": "validate_value", "scope": "validation", "key": "items",
                "constraint": {"length_max": 2}},
    }, {"app.yaml": "items:\n  - 1\n  - 2\n  - 3\n"})
    assert_failed_untouched(r, configs, before)
    assert len(r.events) == 1
    e = r.events[0]
    assert (e["file"], e["rule"]) == ("app.yaml", "len")
    assert "items" in e["error"] and "3" in e["error"] and "2" in e["error"]


def test_pattern_converts_number_to_string(workspace):
    r, configs, _ = run_case(workspace, {
        "pat": {"type": "validate_value", "scope": "validation", "key": "port",
                "constraint": {"pattern": "^[0-9]{4}$"}},
    }, {"app.yaml": "port: 8080\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not any(e["event"] == "validation_failed" for e in r.events)


def test_multiple_constraints_and_logic(workspace):
    # enum passes but pattern fails -> must fail
    r, configs, before = run_case(workspace, {
        "multi": {"type": "validate_value", "scope": "validation", "key": "name",
                  "constraint": {"enum": ["Abc", "def"], "pattern": "^[a-z]+$"}},
    }, {"app.yaml": "name: Abc\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "multi",
                               "value 'Abc' at key 'name' does not match pattern: ^[a-z]+$")]


def test_wildcard_validate_value_reports_index(workspace):
    r, configs, before = run_case(workspace, {
        "ports": {"type": "validate_value", "scope": "validation",
                  "key": "services[*].port", "constraint": {"max": 9000}},
    }, {"app.yaml": "services:\n  - port: 8080\n  - port: 9500\n  - port: 80\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.yaml", "ports",
                               "value 9500 at key 'services[1].port' exceeds max: 9000")]


def test_unique_nested_array_path_passes_when_unique(workspace):
    r, configs, _ = run_case(workspace, {
        "uniq": {"type": "unique_array_values", "scope": "validation",
                 "array_path": "app.services", "field": "name"},
    }, {"app.yaml": "app:\n  services:\n    - name: a\n    - name: b\n"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not any(e["event"] == "validation_failed" for e in r.events)


def test_unique_nested_array_path_duplicate(workspace):
    r, configs, before = run_case(workspace, {
        "uniq": {"type": "unique_array_values", "scope": "validation",
                 "array_path": "app.services", "field": "id"},
    }, {"app.json": json.dumps({"app": {"services": [
        {"id": "x"}, {"id": "y"}, {"id": "x"}]}})})
    assert_failed_untouched(r, configs, before)
    assert r.events == [failed("app.json", "uniq",
                               "duplicate values for field 'id' in array at 'app.services': x")]


def test_validation_applies_to_toml_and_ini(workspace):
    r, configs, before = run_case(workspace, {
        "req": {"type": "require_keys", "scope": "validation", "keys": ["server.port"]},
    }, {"a.toml": "[server]\nhost = \"x\"\n",
        "b.ini": "[server]\nhost = x\n",
        "c.toml": "[server]\nport = 1\n"})
    assert_failed_untouched(r, configs, before)
    assert r.events == [
        failed("a.toml", "req", "missing required key: server.port"),
        failed("b.ini", "req", "missing required key: server.port"),
    ]
