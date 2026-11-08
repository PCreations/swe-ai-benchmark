"""Acceptance tests for checkpoint 3: array patterns and config inheritance."""

import json
import tomllib

import pytest

from helpers import events, events_by_file, load_yaml, run_migrate, write_file, write_rules


@pytest.fixture
def ws(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    return tmp_path, configs


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _wj(base, rel, obj):
    return write_file(base, rel, json.dumps(obj, indent=2))


def _inh(tmp, obj, name="inheritance.json"):
    p = tmp / name
    p.write_text(json.dumps(obj), encoding="utf-8")
    return p


def _out(res):
    return res.stdout + res.stderr


# ---------------------------------------------------------------------------
# Array patterns - spec examples
# ---------------------------------------------------------------------------


def test_example1_array_wildcard(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}},
    )
    _wj(configs, "config.json", {"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["standardize_ports"]}
    ]
    assert _json(configs / "config.json") == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }


def test_example2_filtered_array_yaml(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "promote_active_users": {
                "type": "pattern_replace",
                "key_pattern": "users[?status=active].role",
                "value": "premium",
            }
        },
    )
    write_file(
        configs,
        "config.yaml",
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n",
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"config.yaml": ["promote_active_users"]}
    assert load_yaml((configs / "config.yaml").read_text()) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }


def test_example3_array_index(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"set_primary_host": {"type": "pattern_replace", "key_pattern": "servers[0].host", "value": "primary.example.com"}},
    )
    _wj(configs, "config.json", {"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"config.json": ["set_primary_host"]}
    assert _json(configs / "config.json") == {
        "servers": [{"host": "primary.example.com", "port": 8080}, {"host": "localhost", "port": 8081}]
    }


def test_example4_template_with_array_data(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "build_primary_url": {
                "type": "template_string",
                "key": "primary_endpoint",
                "variables": {"host": "servers[0].host", "port": "servers[0].port"},
                "template": "http://${host}:${port}",
            }
        },
    )
    _wj(configs, "config.json", {"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"config.json": ["build_primary_url"]}
    assert _json(configs / "config.json") == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }


def test_example5_multiple_filter_conditions(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "update_production_apis": {
                "type": "pattern_replace",
                "key_pattern": "services[?env=production&type=api].replicas",
                "value": 5,
            }
        },
    )
    _wj(
        configs,
        "config.json",
        {
            "services": [
                {"name": "api", "env": "production", "type": "api", "replicas": 1},
                {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
                {"name": "api", "env": "staging", "type": "api", "replicas": 1},
            ]
        },
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"config.json": ["update_production_apis"]}
    assert _json(configs / "config.json") == {
        "services": [
            {"name": "api", "env": "production", "type": "api", "replicas": 5},
            {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
            {"name": "api", "env": "staging", "type": "api", "replicas": 1},
        ]
    }


def test_example11_filter_no_matches(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"target_database_services": {"type": "pattern_replace", "key_pattern": "services[?type=database].port", "value": 5432}},
    )
    original = json.dumps(
        {"services": [{"name": "api", "type": "web", "port": 8080}, {"name": "worker", "type": "worker", "port": 9000}]},
        indent=2,
    )
    write_file(configs, "config.json", original)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "config.json").read_text() == original


def test_example12_template_missing_array_index(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "build_backup_url": {
                "type": "template_string",
                "key": "backup_endpoint",
                "variables": {"host": "servers[5].host"},
                "template": "http://${host}/backup",
            }
        },
    )
    original = json.dumps(
        {"backup_endpoint": "http://default/backup", "servers": [{"host": "primary.example.com", "port": 8080}]},
        indent=2,
    )
    write_file(configs, "config.json", original)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "config.json").read_text() == original


# ---------------------------------------------------------------------------
# Array patterns - additional behaviors
# ---------------------------------------------------------------------------


def test_filter_boolean_value(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"r": {"type": "pattern_replace", "key_pattern": "users[?active=true].email", "value": "x@y"}},
    )
    _wj(configs, "c.json", {"users": [{"active": True, "email": "a"}, {"active": False, "email": "b"}, {"active": "true", "email": "c"}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.json": ["r"]}
    assert _json(configs / "c.json") == {
        "users": [{"active": True, "email": "x@y"}, {"active": False, "email": "b"}, {"active": "true", "email": "c"}]
    }


def test_filter_number_and_null_values(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "num": {"type": "pattern_replace", "key_pattern": "items[?weight=3].tag", "value": "three"},
            "nul": {"type": "pattern_replace", "key_pattern": "items[?owner=null].tag", "value": "orphan"},
        },
    )
    _wj(
        configs,
        "c.json",
        {"items": [{"weight": 3, "owner": "a", "tag": "t"}, {"weight": 4, "owner": None, "tag": "t"}, {"weight": 5, "owner": "b", "tag": "t"}]},
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    # Rules run (and are reported) in lexicographic name order, as established
    # in checkpoint 1 (see test_rules_applied_in_lexicographic_order_not_file_order).
    assert events_by_file(res.stdout) == {"c.json": ["nul", "num"]}
    assert _json(configs / "c.json") == {
        "items": [
            {"weight": 3, "owner": "a", "tag": "three"},
            {"weight": 4, "owner": None, "tag": "orphan"},
            {"weight": 5, "owner": "b", "tag": "t"},
        ]
    }


def test_deep_array_pattern(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"deep": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "new"}},
    )
    _wj(
        configs,
        "c.json",
        {"a": {"b": [{"c": {"d": [{"e": 1}, {"e": 2}]}}, {"c": {"d": [{"e": 3}]}}]}},
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.json": ["deep"]}
    assert _json(configs / "c.json") == {
        "a": {"b": [{"c": {"d": [{"e": "new"}, {"e": 2}]}}, {"c": {"d": [{"e": "new"}]}}]}
    }


def test_conditional_replace_with_filter(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "admin_perms": {
                "type": "conditional_replace",
                "key": "users[?role=admin].permissions",
                "value": "all",
                "condition": {"current_value_equals": "limited"},
            }
        },
    )
    _wj(
        configs,
        "c.json",
        {
            "users": [
                {"role": "admin", "permissions": "limited"},
                {"role": "user", "permissions": "limited"},
                {"role": "admin", "permissions": "custom"},
            ]
        },
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.json": ["admin_perms"]}
    assert _json(configs / "c.json") == {
        "users": [
            {"role": "admin", "permissions": "all"},
            {"role": "user", "permissions": "limited"},
            {"role": "admin", "permissions": "custom"},
        ]
    }


def test_array_index_out_of_range_no_change(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"r": {"type": "pattern_replace", "key_pattern": "servers[3].host", "value": "x"}},
    )
    original = json.dumps({"servers": [{"host": "a"}]}, indent=2)
    write_file(configs, "c.json", original)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "c.json").read_text() == original


def test_array_pattern_toml(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"r": {"type": "pattern_replace", "key_pattern": "servers[*].port", "value": 9000}},
    )
    write_file(
        configs,
        "c.toml",
        '[[servers]]\nhost = "a"\nport = 1\n\n[[servers]]\nhost = "b"\nport = 2\n',
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.toml": ["r"]}
    assert tomllib.loads((configs / "c.toml").read_text()) == {
        "servers": [{"host": "a", "port": 9000}, {"host": "b", "port": 9000}]
    }


# ---------------------------------------------------------------------------
# Inheritance - spec examples
# ---------------------------------------------------------------------------


def test_example6_basic_inheritance(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    write_file(configs, "base.yaml", "timeout: 30\nretry: 3\nregion: us-west-2\n")
    write_file(configs, "app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.yaml": []}
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }
    assert load_yaml((configs / "base.yaml").read_text()) == {"timeout": 30, "retry": 3, "region": "us-west-2"}


def test_example7_inheritance_with_rules(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}},
    )
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    parents = tmp / "parents"
    _wj(parents, "base.json", {"timeout": 30, "environment": "development"})
    _wj(configs, "app.json", {"extends": "../parents/base.json", "name": "myapp"})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.json": ["set_env"]}
    assert _json(configs / "app.json") == {"name": "myapp", "timeout": 30, "environment": "production"}
    # parent outside target dir is untouched
    assert _json(parents / "base.json") == {"timeout": 30, "environment": "development"}


def test_example7_same_dir_parent_also_processed(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}},
    )
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    _wj(configs, "base.json", {"timeout": 30, "environment": "development"})
    _wj(configs, "app.json", {"extends": "base.json", "name": "myapp"})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.json": ["set_env"], "base.json": ["set_env"]}
    assert _json(configs / "app.json") == {"name": "myapp", "timeout": 30, "environment": "production"}
    assert _json(configs / "base.json") == {"timeout": 30, "environment": "production"}


def test_example8_nested_inheritance(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    parents = tmp / "parents"
    write_file(parents, "root.yaml", "timeout: 30\nregion: us-west-2\n")
    write_file(parents, "base.yaml", "extends: root.yaml\nretry: 3\n")
    write_file(configs, "app.yaml", "extends: ../parents/base.yaml\napp: myapp\ntimeout: 60\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.yaml": []}
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }


def test_example9_toml_nested_pattern_removes_empty_section(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"toml": {"pattern": "import.base"}})
    write_file(configs, "base.toml", "timeout = 30\n")
    write_file(configs, "app.toml", '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n')
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.toml": []}
    assert tomllib.loads((configs / "app.toml").read_text()) == {"timeout": 30, "server": {"port": 8080}}


def test_nested_directive_keeps_nonempty_parent(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"json": {"pattern": "meta.parent"}})
    parents = tmp / "p"
    _wj(parents, "base.json", {"x": 1})
    _wj(configs, "app.json", {"meta": {"parent": "../p/base.json", "owner": "me"}})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.json": []}
    assert _json(configs / "app.json") == {"meta": {"owner": "me"}, "x": 1}


def test_example10_arrays_and_inheritance(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "update_enabled_services": {
                "type": "pattern_replace",
                "key_pattern": "services[?enabled=true].host",
                "value": "prod.example.com",
            }
        },
    )
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    parents = tmp / "parents"
    base = {
        "services": [
            {"name": "api", "enabled": True, "host": "localhost"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ]
    }
    _wj(parents, "base.json", base)
    _wj(configs, "app.json", {"extends": "../parents/base.json", "app": "myapp"})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.json": ["update_enabled_services"]}
    assert _json(configs / "app.json") == {
        "app": "myapp",
        "services": [
            {"name": "api", "enabled": True, "host": "prod.example.com"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ],
    }
    assert _json(parents / "base.json") == base


# ---------------------------------------------------------------------------
# Inheritance - merge semantics and scope
# ---------------------------------------------------------------------------


def test_deep_merge_and_array_replacement(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    parents = tmp / "parents"
    write_file(
        parents,
        "base.yaml",
        "database:\n  host: localhost\n  port: 5432\n  opts:\n    ssl: false\n    pool: 5\n"
        "timeout: 30\nhosts:\n  - a\n  - b\n  - c\n",
    )
    write_file(
        configs,
        "app.yaml",
        "extends: ../parents/base.yaml\ndatabase:\n  host: prod.example.com\n  opts:\n    ssl: true\nhosts:\n  - z\n",
    )
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.yaml": []}
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "database": {"host": "prod.example.com", "port": 5432, "opts": {"ssl": True, "pool": 5}},
        "timeout": 30,
        "hosts": ["z"],
    }


def test_parent_in_subdirectory_relative_to_config_dir(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"json": {"pattern": "import"}})
    _wj(configs, "svc/shared/base.json", {"a": 1})
    _wj(configs, "svc/app.json", {"import": "shared/base.json", "b": 2})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"svc/app.json": []}
    assert _json(configs / "svc/app.json") == {"a": 1, "b": 2}


def test_no_inheritance_flag_leaves_directive(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    _wj(configs, "base.json", {"a": 1})
    original = json.dumps({"extends": "base.json", "b": 2}, indent=2)
    write_file(configs, "app.json", original)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "app.json").read_text() == original


def test_unlisted_file_type_not_inherited(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    _wj(configs, "base.json", {"a": 1})
    original = json.dumps({"extends": "base.json", "b": 2}, indent=2)
    write_file(configs, "app.json", original)
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "app.json").read_text() == original


def test_parent_not_found_keeps_directive_and_applies_rules(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "b", "value": 3}})
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    _wj(configs, "app.json", {"extends": "missing.json", "b": 2})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.json": ["r"]}
    assert _json(configs / "app.json") == {"extends": "missing.json", "b": 3}


def test_parent_not_found_no_rules_no_event(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    original = json.dumps({"extends": "missing.json", "b": 2}, indent=2)
    write_file(configs, "app.json", original)
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "app.json").read_text() == original


# ---------------------------------------------------------------------------
# Inheritance - errors
# ---------------------------------------------------------------------------


def test_circular_dependency(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    write_file(configs, "app.yaml", "extends: base.yaml\na: 1\n")
    write_file(configs, "base.yaml", "extends: app.yaml\nb: 2\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 1
    out = _out(res)
    assert "Error: circular dependency detected:" in out
    assert (
        "app.yaml -> base.yaml -> app.yaml" in out or "base.yaml -> app.yaml -> base.yaml" in out
    ), out
    assert '"file_updated"' not in res.stdout


def test_circular_dependency_across_directories(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    parents = tmp / "parents"
    write_file(configs, "app.yaml", "extends: ../parents/base.yaml\na: 1\n")
    write_file(parents, "base.yaml", "extends: ../configs/app.yaml\nb: 2\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 1
    assert "Error: circular dependency detected:" in _out(res)
    assert "app.yaml" in _out(res) and "base.yaml" in _out(res)


def test_self_reference_is_circular(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    _wj(configs, "app.json", {"extends": "app.json", "a": 1})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 1
    assert "Error: circular dependency detected: app.json -> app.json" in _out(res)


def test_parent_parse_error(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    parents = tmp / "parents"
    write_file(parents, "base.json", "{ this is not json")
    _wj(configs, "app.json", {"extends": "../parents/base.json", "a": 1})
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 1
    assert "Error: failed to parse parent config:" in _out(res)
    assert "base.json" in _out(res)


def test_invalid_inheritance_config_bad_json(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    (tmp / "inheritance.json").write_text("{not json", encoding="utf-8")
    _wj(configs, "app.json", {"a": 1})
    res = run_migrate(rules, configs, "--inheritance", "inheritance.json", cwd=tmp)
    assert res.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in _out(res)


def test_invalid_inheritance_config_missing_pattern(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    _inh(tmp, {"yaml": {"notpattern": "extends"}})
    _wj(configs, "app.json", {"a": 1})
    res = run_migrate(rules, configs, "--inheritance", "inheritance.json", cwd=tmp)
    assert res.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in _out(res)


def test_invalid_inheritance_config_not_object(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "rules.json", {})
    _inh(tmp, ["yaml"])
    _wj(configs, "app.json", {"a": 1})
    res = run_migrate(rules, configs, "--inheritance", "inheritance.json", cwd=tmp)
    assert res.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in _out(res)
