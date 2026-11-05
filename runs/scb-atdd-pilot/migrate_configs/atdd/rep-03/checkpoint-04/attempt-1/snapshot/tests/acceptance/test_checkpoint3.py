import configparser
import json

import pytest


def load_yaml(text):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(text)


def load_toml(text):
    try:
        import tomllib  # type: ignore
    except ImportError:
        tomllib = pytest.importorskip("tomli")
    return tomllib.loads(text)


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def sorted_events(r):
    return sorted(r.events, key=lambda e: e["file"])


def write_inh(workspace, cfg, name="inheritance.json"):
    p = workspace.root / name
    p.write_text(cfg if isinstance(cfg, str) else json.dumps(cfg), encoding="utf-8")
    return p


def output(r):
    return r.stdout + r.stderr


# ============================================================ array patterns


def test_cp3_example1_array_wildcard(run, workspace):
    workspace.write_rules(
        {"standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}}
    )
    f = workspace.write_file(
        "config.json",
        json.dumps({"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]}, indent=2),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.json", ["standardize_ports"])]
    assert json.loads(f.read_text()) == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }


def test_cp3_example2_filtered_yaml(run, workspace):
    workspace.write_rules(
        {
            "promote_active_users": {
                "type": "pattern_replace",
                "key_pattern": "users[?status=active].role",
                "value": "premium",
            }
        }
    )
    f = workspace.write_file(
        "config.yaml",
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n",
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.yaml", ["promote_active_users"])]
    assert load_yaml(f.read_text()) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }


def test_cp3_example3_array_index(run, workspace):
    workspace.write_rules(
        {"set_primary_host": {"type": "pattern_replace", "key_pattern": "servers[0].host", "value": "primary.example.com"}}
    )
    f = workspace.write_file(
        "config.json",
        json.dumps({"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.json", ["set_primary_host"])]
    assert json.loads(f.read_text()) == {
        "servers": [{"host": "primary.example.com", "port": 8080}, {"host": "localhost", "port": 8081}]
    }


def test_cp3_example4_template_with_array_data(run, workspace):
    workspace.write_rules(
        {
            "build_primary_url": {
                "type": "template_string",
                "key": "primary_endpoint",
                "variables": {"host": "servers[0].host", "port": "servers[0].port"},
                "template": "http://${host}:${port}",
            }
        }
    )
    f = workspace.write_file(
        "config.json",
        json.dumps({"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.json", ["build_primary_url"])]
    assert json.loads(f.read_text()) == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }


def test_cp3_example5_multiple_filter_conditions(run, workspace):
    workspace.write_rules(
        {
            "update_production_apis": {
                "type": "pattern_replace",
                "key_pattern": "services[?env=production&type=api].replicas",
                "value": 5,
            }
        }
    )
    f = workspace.write_file(
        "config.json",
        json.dumps(
            {
                "services": [
                    {"name": "api", "env": "production", "type": "api", "replicas": 1},
                    {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
                    {"name": "api", "env": "staging", "type": "api", "replicas": 1},
                ]
            }
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.json", ["update_production_apis"])]
    assert json.loads(f.read_text())["services"] == [
        {"name": "api", "env": "production", "type": "api", "replicas": 5},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]


def test_cp3_example11_filter_no_matches(run, workspace):
    workspace.write_rules(
        {
            "target_database_services": {
                "type": "pattern_replace",
                "key_pattern": "services[?type=database].port",
                "value": 5432,
            }
        }
    )
    content = json.dumps(
        {"services": [{"name": "api", "type": "web", "port": 8080}, {"name": "worker", "type": "worker", "port": 9000}]},
        indent=2,
    )
    f = workspace.write_file("config.json", content)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert f.read_text() == content


def test_cp3_example12_template_missing_array_index(run, workspace):
    workspace.write_rules(
        {
            "build_backup_url": {
                "type": "template_string",
                "key": "backup_endpoint",
                "variables": {"host": "servers[5].host"},
                "template": "http://${host}/backup",
            }
        }
    )
    content = json.dumps(
        {"backup_endpoint": "http://default/backup", "servers": [{"host": "primary.example.com", "port": 8080}]},
        indent=2,
    )
    f = workspace.write_file("config.json", content)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert f.read_text() == content


def test_filter_boolean_value(run, workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "users[?active=true].email", "value": "x@example.com"}}
    )
    f = workspace.write_file(
        "c.json",
        json.dumps({"users": [{"active": True, "email": "a"}, {"active": False, "email": "b"}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.json", ["r"])]
    assert json.loads(f.read_text()) == {
        "users": [{"active": True, "email": "x@example.com"}, {"active": False, "email": "b"}]
    }


def test_filter_false_boolean_value(run, workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "users[?active=false].email", "value": "none"}}
    )
    f = workspace.write_file(
        "c.json",
        json.dumps({"users": [{"active": True, "email": "a"}, {"active": False, "email": "b"}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "users": [{"active": True, "email": "a"}, {"active": False, "email": "none"}]
    }


def test_filter_number_value(run, workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers[?port=8080].host", "value": "web"}}
    )
    f = workspace.write_file(
        "c.json",
        json.dumps({"servers": [{"port": 8080, "host": "a"}, {"port": 9090, "host": "b"}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.json", ["r"])]
    assert json.loads(f.read_text()) == {
        "servers": [{"port": 8080, "host": "web"}, {"port": 9090, "host": "b"}]
    }


def test_filter_null_value(run, workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "items[?owner=null].status", "value": "orphan"}}
    )
    f = workspace.write_file(
        "c.json",
        json.dumps({"items": [{"owner": None, "status": "ok"}, {"owner": "bob", "status": "ok"}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.json", ["r"])]
    assert json.loads(f.read_text()) == {
        "items": [{"owner": None, "status": "orphan"}, {"owner": "bob", "status": "ok"}]
    }


def test_array_patterns_at_depth(run, workspace):
    workspace.write_rules(
        {"deep": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "X"}}
    )
    data = {
        "a": {
            "b": [
                {"c": {"d": [{"e": 1}, {"e": 2}]}},
                {"c": {"d": [{"e": 3}]}},
            ]
        }
    }
    f = workspace.write_file("c.json", json.dumps(data))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.json", ["deep"])]
    assert json.loads(f.read_text()) == {
        "a": {
            "b": [
                {"c": {"d": [{"e": "X"}, {"e": 2}]}},
                {"c": {"d": [{"e": "X"}]}},
            ]
        }
    }


def test_index_out_of_range_pattern_replace_noop(run, workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers[3].host", "value": "x"}}
    )
    content = json.dumps({"servers": [{"host": "a"}]})
    f = workspace.write_file("c.json", content)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert f.read_text() == content


def test_wildcard_toml_array_of_tables(run, workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers[*].host", "value": "internal"}}
    )
    f = workspace.write_file(
        "c.toml",
        '[[servers]]\nhost = "a"\nport = 1\n\n[[servers]]\nhost = "b"\nport = 2\n',
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.toml", ["r"])]
    assert load_toml(f.read_text()) == {
        "servers": [{"host": "internal", "port": 1}, {"host": "internal", "port": 2}]
    }


def test_conditional_replace_with_filter(run, workspace):
    workspace.write_rules(
        {
            "admins": {
                "type": "conditional_replace",
                "key": "users[?role=admin].permissions",
                "value": "all",
                "condition": {"current_value_equals": "limited"},
            }
        }
    )
    f = workspace.write_file(
        "c.json",
        json.dumps(
            {
                "users": [
                    {"role": "admin", "permissions": "limited"},
                    {"role": "admin", "permissions": "custom"},
                    {"role": "user", "permissions": "limited"},
                ]
            }
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.json", ["admins"])]
    assert json.loads(f.read_text()) == {
        "users": [
            {"role": "admin", "permissions": "all"},
            {"role": "admin", "permissions": "custom"},
            {"role": "user", "permissions": "limited"},
        ]
    }


def test_replace_value_with_array_index(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "servers[1].port", "value": 9999}})
    f = workspace.write_file(
        "c.json", json.dumps({"servers": [{"port": 1}, {"port": 2}]})
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.json", ["r"])]
    assert json.loads(f.read_text()) == {"servers": [{"port": 1}, {"port": 9999}]}


# ============================================================ inheritance


def test_cp3_example6_basic_inheritance_yaml(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"yaml": {"pattern": "extends"}})
    workspace.write_file("base.yaml", "timeout: 30\nretry: 3\nregion: us-west-2\n")
    f = workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.yaml", [])]
    assert load_yaml(f.read_text()) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }


def test_cp3_example7_inheritance_with_rules(run, workspace):
    workspace.write_rules({"set_env": {"type": "replace_value", "key": "environment", "value": "production"}})
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    base = workspace.root / "shared" / "base.json"
    base.parent.mkdir()
    base.write_text(json.dumps({"timeout": 30, "environment": "development"}))
    f = workspace.write_file("app.json", json.dumps({"extends": "../shared/base.json", "name": "myapp"}))
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["set_env"])]
    assert json.loads(f.read_text()) == {"name": "myapp", "timeout": 30, "environment": "production"}
    # parent outside target dir is untouched
    assert json.loads(base.read_text()) == {"timeout": 30, "environment": "development"}


def test_cp3_example7_parent_in_target_dir_also_processed(run, workspace):
    workspace.write_rules({"set_env": {"type": "replace_value", "key": "environment", "value": "production"}})
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    b = workspace.write_file("base.json", json.dumps({"timeout": 30, "environment": "development"}))
    f = workspace.write_file("app.json", json.dumps({"extends": "base.json", "name": "myapp"}))
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert sorted_events(r) == [ev("app.json", ["set_env"]), ev("base.json", ["set_env"])]
    assert json.loads(f.read_text()) == {"name": "myapp", "timeout": 30, "environment": "production"}
    assert json.loads(b.read_text()) == {"timeout": 30, "environment": "production"}


def test_cp3_example8_nested_inheritance(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"yaml": {"pattern": "extends"}})
    root = workspace.write_file("root.yaml", "timeout: 30\nregion: us-west-2\n")
    base = workspace.write_file("base.yaml", "extends: root.yaml\nretry: 3\n")
    app = workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert sorted_events(r) == [ev("app.yaml", []), ev("base.yaml", [])]
    assert load_yaml(app.read_text()) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }
    assert load_yaml(base.read_text()) == {"retry": 3, "timeout": 30, "region": "us-west-2"}
    assert load_yaml(root.read_text()) == {"timeout": 30, "region": "us-west-2"}


def test_cp3_example9_toml_nested_pattern_removes_empty_section(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"toml": {"pattern": "import.base"}})
    workspace.write_file("base.toml", "timeout = 30\n")
    f = workspace.write_file("app.toml", '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n')
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.toml", [])]
    assert load_toml(f.read_text()) == {"timeout": 30, "server": {"port": 8080}}


def test_nested_pattern_keeps_nonempty_parent(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"json": {"pattern": "meta.parent"}})
    workspace.write_file("base.json", json.dumps({"timeout": 30}))
    f = workspace.write_file(
        "app.json", json.dumps({"meta": {"parent": "base.json", "owner": "team"}, "name": "x"})
    )
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert ev("app.json", []) in r.events
    assert json.loads(f.read_text()) == {"meta": {"owner": "team"}, "name": "x", "timeout": 30}


def test_cp3_example10_arrays_and_inheritance(run, workspace):
    workspace.write_rules(
        {
            "update_enabled_services": {
                "type": "pattern_replace",
                "key_pattern": "services[?enabled=true].host",
                "value": "prod.example.com",
            }
        }
    )
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    base = workspace.root / "base.json"
    base.write_text(
        json.dumps(
            {
                "services": [
                    {"name": "api", "enabled": True, "host": "localhost"},
                    {"name": "worker", "enabled": False, "host": "localhost"},
                ]
            }
        )
    )
    f = workspace.write_file("app.json", json.dumps({"extends": "../base.json", "app": "myapp"}))
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["update_enabled_services"])]
    assert json.loads(f.read_text()) == {
        "app": "myapp",
        "services": [
            {"name": "api", "enabled": True, "host": "prod.example.com"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ],
    }


def test_deep_merge_nested_and_arrays_replaced(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    p = workspace.root / "base.json"
    p.write_text(
        json.dumps({"db": {"host": "a", "port": 1, "opts": {"ssl": True, "pool": 5}}, "list": [1, 2, 3]})
    )
    f = workspace.write_file(
        "app.json",
        json.dumps({"extends": "../base.json", "db": {"host": "b", "opts": {"pool": 10}}, "list": [9]}),
    )
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", [])]
    assert json.loads(f.read_text()) == {
        "db": {"host": "b", "port": 1, "opts": {"ssl": True, "pool": 10}},
        "list": [9],
    }


def test_inheritance_path_relative_to_config_dir(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"yaml": {"pattern": "extends"}})
    workspace.write_file("svc/common/base.yaml", "region: eu\n")
    f = workspace.write_file("svc/app.yaml", "extends: common/base.yaml\nname: a\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("svc/app.yaml", [])]
    assert load_yaml(f.read_text()) == {"name": "a", "region": "eu"}


def test_inheritance_ini(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"ini": {"pattern": "base.file"}})
    workspace.write_file("base.ini", "[server]\nhost = localhost\n")
    f = workspace.write_file("app.ini", "[base]\nfile = base.ini\n\n[server]\nport = 8080\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.ini", [])]
    cp = configparser.ConfigParser()
    cp.read_string(f.read_text())
    assert cp.sections() == ["server"]
    assert dict(cp["server"]) == {"host": "localhost", "port": "8080"}


def test_inheritance_only_for_listed_types(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"yaml": {"pattern": "extends"}})
    workspace.write_file("base.json", json.dumps({"a": 1}))
    content = json.dumps({"extends": "base.json", "b": 2})
    f = workspace.write_file("app.json", content)
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert f.read_text() == content


def test_no_inheritance_flag_no_resolution(run, workspace):
    workspace.write_rules({})
    workspace.write_file("base.yaml", "a: 1\n")
    content = "extends: base.yaml\nb: 2\n"
    f = workspace.write_file("app.yaml", content)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert f.read_text() == content


def test_parent_not_found_leaves_directive(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"yaml": {"pattern": "extends"}})
    content = "extends: missing.yaml\nb: 2\n"
    f = workspace.write_file("app.yaml", content)
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert load_yaml(f.read_text()) == {"extends": "missing.yaml", "b": 2}


def test_parent_not_found_rules_still_apply(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "b", "value": 3}})
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    f = workspace.write_file("app.json", json.dumps({"extends": "missing.json", "b": 2}))
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["r"])]
    assert json.loads(f.read_text()) == {"extends": "missing.json", "b": 3}


def test_circular_dependency(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"yaml": {"pattern": "extends"}})
    workspace.write_file("app.yaml", "extends: base.yaml\na: 1\n")
    workspace.write_file("base.yaml", "extends: app.yaml\nb: 2\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 1
    assert "Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml" in output(r)
    assert r.events == []


def test_self_circular_dependency(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    workspace.write_file("app.json", json.dumps({"extends": "app.json"}))
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 1
    assert "Error: circular dependency detected:" in output(r)


def test_parent_parse_error(run, workspace):
    workspace.write_rules({})
    inh = write_inh(workspace, {"json": {"pattern": "extends"}})
    (workspace.root / "base.json").write_text("{not valid json")
    content = json.dumps({"extends": "../base.json", "a": 1})
    f = workspace.write_file("app.json", content)
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 1
    assert "Error: failed to parse parent config:" in output(r)
    assert "base.json" in output(r)
    assert f.read_text() == content


def test_invalid_inheritance_config_malformed(run, workspace):
    workspace.write_rules({})
    write_inh(workspace, "{not json")
    workspace.write_file("app.json", json.dumps({"a": 1}))
    r = run("rules.json", "configs", "--inheritance", "inheritance.json", cwd=workspace.root)
    assert r.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in output(r)


def test_invalid_inheritance_config_not_object(run, workspace):
    workspace.write_rules({})
    write_inh(workspace, "[1, 2]")
    workspace.write_file("app.json", json.dumps({"a": 1}))
    r = run("rules.json", "configs", "--inheritance", "inheritance.json", cwd=workspace.root)
    assert r.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in output(r)


def test_invalid_inheritance_config_missing_file(run, workspace):
    workspace.write_rules({})
    workspace.write_file("app.json", json.dumps({"a": 1}))
    r = run("rules.json", "configs", "--inheritance", "nope.json", cwd=workspace.root)
    assert r.returncode == 1
    assert "Error" in output(r)
