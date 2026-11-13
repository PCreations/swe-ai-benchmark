import json
import tomllib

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


@pytest.fixture
def inh(tmp_path):
    """Set up rules, target dir, optional shared dir (outside target), and inheritance config.

    Returns a runner that executes migrate.py with --inheritance.
    """

    def _setup(rules, files, inheritance, shared=None):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        target = tmp_path / "configs"
        target.mkdir()
        write_files(target, files)
        if shared:
            write_files(tmp_path / "shared", shared)
        inh_path = tmp_path / "inheritance.json"
        if isinstance(inheritance, str):
            inh_path.write_text(inheritance, encoding="utf-8")
        else:
            inh_path.write_text(json.dumps(inheritance), encoding="utf-8")
        r = run_migrate(rules_path, target, "--inheritance", inh_path)
        return r, target

    return _setup


def out_err(r):
    return r.stdout + r.stderr


# ===========================================================================
# Array patterns - spec examples
# ===========================================================================

def test_cp3_ex1_array_wildcard(setup):
    rules = {"standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}}
    src = json.dumps({"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["standardize_ports"]}
    ]


def test_cp3_ex2_filter_yaml(setup):
    rules = {"promote_active_users": {"type": "pattern_replace", "key_pattern": "users[?status=active].role", "value": "premium"}}
    src = (
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n"
    )
    rules_path, target = setup(rules, {"config.yaml": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "config.yaml").read_text()) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["promote_active_users"]}
    ]


def test_cp3_ex3_array_index(setup):
    rules = {"set_primary_host": {"type": "pattern_replace", "key_pattern": "servers[0].host", "value": "primary.example.com"}}
    src = json.dumps({"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "servers": [{"host": "primary.example.com", "port": 8080}, {"host": "localhost", "port": 8081}]
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["set_primary_host"]}
    ]


def test_cp3_ex4_template_with_array_vars(setup):
    rules = {
        "build_primary_url": {
            "type": "template_string",
            "key": "primary_endpoint",
            "variables": {"host": "servers[0].host", "port": "servers[0].port"},
            "template": "http://${host}:${port}",
        }
    }
    src = json.dumps({"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["build_primary_url"]}
    ]


def test_cp3_ex5_multiple_filter_conditions(setup):
    rules = {
        "update_production_apis": {
            "type": "pattern_replace",
            "key_pattern": "services[?env=production&type=api].replicas",
            "value": 5,
        }
    }
    src = json.dumps({"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 1},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 5},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["update_production_apis"]}
    ]


def test_cp3_ex11_filter_no_matches(setup):
    rules = {"target_database_services": {"type": "pattern_replace", "key_pattern": "services[?type=database].port", "value": 5432}}
    src = json.dumps({"services": [
        {"name": "api", "type": "web", "port": 8080},
        {"name": "worker", "type": "worker", "port": 9000},
    ]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "config.json").read_text() == src
    assert r.stdout.strip() == ""


def test_cp3_ex12_template_missing_array_index(setup):
    rules = {
        "build_backup_url": {
            "type": "template_string",
            "key": "backup_endpoint",
            "variables": {"host": "servers[5].host"},
            "template": "http://${host}/backup",
        }
    }
    src = json.dumps({"backup_endpoint": "http://default/backup", "servers": [{"host": "primary.example.com", "port": 8080}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "config.json").read_text() == src
    assert r.stdout.strip() == ""


# ===========================================================================
# Array patterns - additional
# ===========================================================================

def test_conditional_replace_with_filter(setup):
    rules = {
        "admin_perms": {
            "type": "conditional_replace",
            "key": "users[?role=admin].permissions",
            "value": "all",
            "condition": {"current_value_equals": "limited"},
        }
    }
    src = json.dumps({"users": [
        {"name": "a", "role": "admin", "permissions": "limited"},
        {"name": "b", "role": "user", "permissions": "limited"},
        {"name": "c", "role": "admin", "permissions": "custom"},
    ]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {"users": [
        {"name": "a", "role": "admin", "permissions": "all"},
        {"name": "b", "role": "user", "permissions": "limited"},
        {"name": "c", "role": "admin", "permissions": "custom"},
    ]}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["admin_perms"]}
    ]


def test_conditional_replace_filter_condition_not_met(setup):
    rules = {
        "admin_perms": {
            "type": "conditional_replace",
            "key": "users[?role=admin].permissions",
            "value": "all",
            "condition": {"current_value_equals": "limited"},
        }
    }
    src = json.dumps({"users": [{"name": "a", "role": "admin", "permissions": "custom"}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "config.json").read_text() == src
    assert r.stdout.strip() == ""


def test_filter_boolean_true_and_false(setup):
    rules = {
        "a_on": {"type": "pattern_replace", "key_pattern": "users[?active=true].email", "value": "on@x"},
        "b_off": {"type": "pattern_replace", "key_pattern": "users[?active=false].email", "value": "off@x"},
    }
    src = json.dumps({"users": [
        {"active": True, "email": "1"},
        {"active": False, "email": "2"},
        {"active": "true", "email": "3"},
    ]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    data = json.loads((target / "config.json").read_text())
    assert data["users"][0]["email"] == "on@x"
    assert data["users"][1]["email"] == "off@x"
    assert data["users"][0]["active"] is True
    assert data["users"][1]["active"] is False
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["a_on", "b_off"]}
    ]


def test_filter_number_and_null(setup):
    rules = {
        "a_num": {"type": "pattern_replace", "key_pattern": "items[?port=8080].tag", "value": "web"},
        "b_null": {"type": "pattern_replace", "key_pattern": "items[?owner=null].tag", "value": "orphan"},
    }
    src = json.dumps({"items": [
        {"port": 8080, "owner": "x", "tag": "t"},
        {"port": 9090, "owner": None, "tag": "t"},
        {"port": 1, "owner": "y", "tag": "t"},
    ]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    data = json.loads((target / "config.json").read_text())
    assert [i["tag"] for i in data["items"]] == ["web", "orphan", "t"]
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["a_num", "b_null"]}
    ]


def test_deep_array_pattern(setup):
    rules = {"deep": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "X"}}
    src = json.dumps({"a": {"b": [
        {"c": {"d": [{"e": 1}, {"e": 2}]}},
        {"c": {"d": [{"e": 3}]}},
    ]}}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {"a": {"b": [
        {"c": {"d": [{"e": "X"}, {"e": 2}]}},
        {"c": {"d": [{"e": "X"}]}},
    ]}}
    assert events(r.stdout) == [{"event": "file_updated", "file": "config.json", "rules_applied": ["deep"]}]


def test_index_out_of_range_pattern_noop(setup):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "servers[3].host", "value": "X"}}
    src = json.dumps({"servers": [{"host": "a"}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "config.json").read_text() == src
    assert r.stdout.strip() == ""


def test_wildcard_skips_elements_missing_key(setup):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "services[*].host", "value": "internal.example.com"}}
    src = json.dumps({"services": [{"host": "a"}, {"name": "nohost"}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "services": [{"host": "internal.example.com"}, {"name": "nohost"}]
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_array_wildcard_toml_array_of_tables(setup):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "servers[*].port", "value": 9000}}
    src = '[[servers]]\nhost = "a"\nport = 1\n\n[[servers]]\nhost = "b"\nport = 2\n'
    rules_path, target = setup(rules, {"config.toml": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "config.toml").read_text()) == {
        "servers": [{"host": "a", "port": 9000}, {"host": "b", "port": 9000}]
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "config.toml", "rules_applied": ["r"]}]


def test_pattern_variable_combined_with_array(setup):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "clusters.$name.nodes[*].host", "value": "${name}.local"}}
    src = json.dumps({"clusters": {
        "east": {"nodes": [{"host": "x"}, {"host": "y"}]},
        "west": {"nodes": [{"host": "z"}]},
    }}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {"clusters": {
        "east": {"nodes": [{"host": "east.local"}, {"host": "east.local"}]},
        "west": {"nodes": [{"host": "west.local"}]},
    }}


def test_template_target_key_in_array(setup):
    rules = {
        "r": {
            "type": "template_string",
            "key": "servers[0].url",
            "variables": {"h": "servers[0].host", "p": "servers[0].port"},
            "template": "${h}:${p}",
        }
    }
    src = json.dumps({"servers": [{"host": "h0", "port": 1, "url": "old"}, {"host": "h1", "port": 2, "url": "old"}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "servers": [{"host": "h0", "port": 1, "url": "h0:1"}, {"host": "h1", "port": 2, "url": "old"}]
    }


def test_replace_value_with_array_index(setup):
    rules = {"r": {"type": "replace_value", "key": "servers[1].port", "value": 7777}}
    src = json.dumps({"servers": [{"port": 1}, {"port": 2}]}, indent=2)
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {"servers": [{"port": 1}, {"port": 7777}]}
    assert events(r.stdout) == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


# ===========================================================================
# Inheritance - spec examples
# ===========================================================================

def test_cp3_ex6_basic_inheritance_yaml(inh):
    r, target = inh(
        {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"},
        {"yaml": {"pattern": "extends"}},
        shared={"base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n"},
    )
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "app.yaml").read_text()) == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


def test_cp3_ex6_basic_inheritance_same_dir(inh):
    r, target = inh(
        {},
        {"app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n",
         "base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n"},
        {"yaml": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "app.yaml").read_text()) == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"
    }
    assert yaml_load((target / "base.yaml").read_text()) == {"timeout": 30, "retry": 3, "region": "us-west-2"}
    assert {"event": "file_updated", "file": "app.yaml", "rules_applied": []} in events(r.stdout)


def test_cp3_ex7_inheritance_with_rules(inh):
    r, target = inh(
        {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}},
        {"app.json": json.dumps({"extends": "../shared/base.json", "name": "myapp"}, indent=2)},
        {"json": {"pattern": "extends"}},
        shared={"base.json": json.dumps({"timeout": 30, "environment": "development"}, indent=2)},
    )
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "app.json").read_text()) == {
        "name": "myapp", "timeout": 30, "environment": "production"
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.json", "rules_applied": ["set_env"]}]


def test_cp3_ex8_nested_inheritance(inh, tmp_path):
    r, target = inh(
        {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"},
        {"yaml": {"pattern": "extends"}},
        shared={
            "base.yaml": "extends: root/root.yaml\nretry: 3\n",
            "root/root.yaml": "timeout: 30\nregion: us-west-2\n",
        },
    )
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "app.yaml").read_text()) == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]
    # parent files outside target are not modified
    assert (tmp_path / "shared" / "base.yaml").read_text() == "extends: root/root.yaml\nretry: 3\n"


def test_cp3_ex9_toml_nested_pattern_removes_empty_parent(inh):
    r, target = inh(
        {},
        {"app.toml": '[import]\nbase = "../shared/base.toml"\n\n[server]\nport = 8080\n'},
        {"toml": {"pattern": "import.base"}},
        shared={"base.toml": "timeout = 30\n"},
    )
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "app.toml").read_text()) == {"timeout": 30, "server": {"port": 8080}}
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.toml", "rules_applied": []}]


def test_cp3_ex10_arrays_and_inheritance(inh):
    r, target = inh(
        {"update_enabled_services": {"type": "pattern_replace", "key_pattern": "services[?enabled=true].host", "value": "prod.example.com"}},
        {"app.json": json.dumps({"extends": "../shared/base.json", "app": "myapp"}, indent=2)},
        {"json": {"pattern": "extends"}},
        shared={"base.json": json.dumps({"services": [
            {"name": "api", "enabled": True, "host": "localhost"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ]}, indent=2)},
    )
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "app.json").read_text()) == {"app": "myapp", "services": [
        {"name": "api", "enabled": True, "host": "prod.example.com"},
        {"name": "worker", "enabled": False, "host": "localhost"},
    ]}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["update_enabled_services"]}
    ]


# ===========================================================================
# Inheritance - additional behavior
# ===========================================================================

def test_deep_merge_nested_and_arrays_replaced(inh):
    r, target = inh(
        {},
        {"app.json": json.dumps({
            "extends": "../shared/base.json",
            "database": {"host": "prod.example.com", "opts": {"ssl": True}},
            "tags": ["child"],
        }, indent=2)},
        {"json": {"pattern": "extends"}},
        shared={"base.json": json.dumps({
            "database": {"host": "localhost", "port": 5432, "opts": {"ssl": False, "pool": 5}},
            "tags": ["a", "b", "c"],
            "timeout": 30,
        }, indent=2)},
    )
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "app.json").read_text()) == {
        "database": {"host": "prod.example.com", "port": 5432, "opts": {"ssl": True, "pool": 5}},
        "tags": ["child"],
        "timeout": 30,
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.json", "rules_applied": []}]


def test_inheritance_path_relative_to_config_dir(inh):
    r, target = inh(
        {},
        {"sub/dir/app.yaml": "extends: ../common.yaml\nname: x\n",
         "sub/common.yaml": "level: 1\n"},
        {"yaml": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "sub/dir/app.yaml").read_text()) == {"name": "x", "level": 1}
    assert {"event": "file_updated", "file": "sub/dir/app.yaml", "rules_applied": []} in events(r.stdout)


def test_no_inheritance_flag_leaves_directive(setup):
    rules_path, target = setup({}, {"app.yaml": "extends: base.yaml\napp: myapp\n", "base.yaml": "timeout: 30\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "app.yaml").read_text() == "extends: base.yaml\napp: myapp\n"
    assert r.stdout.strip() == ""


def test_unlisted_extension_no_inheritance(inh):
    src = json.dumps({"extends": "../shared/base.json", "name": "x"}, indent=2)
    r, target = inh(
        {},
        {"app.json": src},
        {"yaml": {"pattern": "extends"}},
        shared={"base.json": json.dumps({"timeout": 30})},
    )
    assert r.returncode == 0, r.stderr
    assert (target / "app.json").read_text() == src
    assert r.stdout.strip() == ""


def test_file_without_directive_unchanged(inh):
    r, target = inh(
        {},
        {"plain.yaml": "a: 1\n"},
        {"yaml": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert (target / "plain.yaml").read_text() == "a: 1\n"
    assert r.stdout.strip() == ""


def test_parent_not_found_keeps_directive_and_applies_rules(inh):
    r, target = inh(
        {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}},
        {"app.json": json.dumps({"extends": "missing.json", "environment": "dev"}, indent=2)},
        {"json": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "app.json").read_text()) == {"extends": "missing.json", "environment": "production"}
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.json", "rules_applied": ["set_env"]}]


def test_parent_not_found_no_rules_no_change(inh):
    src = json.dumps({"extends": "missing.json", "environment": "dev"}, indent=2)
    r, target = inh({}, {"app.json": src}, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert (target / "app.json").read_text() == src
    assert r.stdout.strip() == ""


def test_circular_dependency(inh):
    a = "extends: base.yaml\napp: myapp\n"
    b = "extends: app.yaml\ntimeout: 30\n"
    r, target = inh({}, {"app.yaml": a, "base.yaml": b}, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 1
    msg = out_err(r)
    assert "Error: circular dependency detected:" in msg
    assert "app.yaml -> base.yaml -> app.yaml" in msg
    assert (target / "app.yaml").read_text() == a
    assert (target / "base.yaml").read_text() == b
    assert events(r.stdout) == []


def test_self_circular_dependency(inh):
    a = "extends: app.yaml\napp: myapp\n"
    r, target = inh({}, {"app.yaml": a}, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 1
    assert "circular dependency detected" in out_err(r)
    assert (target / "app.yaml").read_text() == a


def test_parent_parse_error(inh):
    src = "extends: ../shared/base.yaml\napp: myapp\n"
    r, target = inh(
        {},
        {"app.yaml": src},
        {"yaml": {"pattern": "extends"}},
        shared={"base.yaml": "key: [unclosed\n  bad: : :\n"},
    )
    assert r.returncode == 1
    msg = out_err(r)
    assert "Error: failed to parse parent config:" in msg
    assert "base.yaml" in msg
    assert (target / "app.yaml").read_text() == src
    assert events(r.stdout) == []


def test_invalid_inheritance_config_bad_json(inh):
    src = "extends: base.yaml\napp: myapp\n"
    r, target = inh({}, {"app.yaml": src, "base.yaml": "a: 1\n"}, "{not json")
    assert r.returncode == 1
    msg = out_err(r)
    assert "Error: invalid inheritance config:" in msg
    assert "inheritance.json" in msg
    assert (target / "app.yaml").read_text() == src
    assert events(r.stdout) == []


def test_invalid_inheritance_config_not_object(inh):
    r, target = inh({}, {"app.yaml": "a: 1\n"}, "[1, 2]")
    assert r.returncode == 1
    assert "invalid inheritance config" in out_err(r)


def test_inheritance_multiple_formats(inh):
    r, target = inh(
        {},
        {
            "a.json": json.dumps({"import": "../shared/p.json", "x": 1}, indent=2),
            "b.yaml": "base:\n  from: ../shared/p.yaml\ny: 2\n",
        },
        {"json": {"pattern": "import"}, "yaml": {"pattern": "base.from"}},
        shared={"p.json": json.dumps({"px": 10}), "p.yaml": "py: 20\n"},
    )
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"x": 1, "px": 10}
    assert yaml_load((target / "b.yaml").read_text()) == {"y": 2, "py": 20}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "a.json", "rules_applied": []},
        {"event": "file_updated", "file": "b.yaml", "rules_applied": []},
    ]


def test_nested_directive_keeps_nonempty_parent(inh):
    r, target = inh(
        {},
        {"app.toml": '[import]\nbase = "../shared/base.toml"\nother = 1\n\n[server]\nport = 8080\n'},
        {"toml": {"pattern": "import.base"}},
        shared={"base.toml": "timeout = 30\n"},
    )
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "app.toml").read_text()) == {
        "import": {"other": 1}, "timeout": 30, "server": {"port": 8080}
    }
