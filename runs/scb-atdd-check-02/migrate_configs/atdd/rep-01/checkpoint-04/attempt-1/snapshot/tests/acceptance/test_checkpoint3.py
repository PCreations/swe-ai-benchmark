import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


def load_yaml(path):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_toml(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


def run_inh(rules_path, target_dir, inheritance_path=None):
    cmd = [sys.executable, str(MIGRATE), str(rules_path), str(target_dir)]
    if inheritance_path is not None:
        cmd += ["--inheritance", str(inheritance_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=60)
    return Result(proc)


@pytest.fixture
def ws(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()

    class W:
        root = tmp_path
        dir = configs

        @staticmethod
        def write(rel, content):
            p = configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return p

        @staticmethod
        def write_outside(rel, content):
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return p

        @staticmethod
        def rules(rules):
            p = tmp_path / "rules.json"
            p.write_text(json.dumps(rules), encoding="utf-8")
            return p

        @staticmethod
        def inheritance(cfg):
            p = tmp_path / "inheritance.json"
            p.write_text(json.dumps(cfg) if not isinstance(cfg, str) else cfg, encoding="utf-8")
            return p

    return W


def dump(obj):
    return json.dumps(obj, indent=2)


# ============================================================ array patterns


def test_ex1_array_wildcard(ws):
    rules = ws.rules({"standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}})
    f = ws.write("config.json", dump({"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["standardize_ports"]}]


def test_ex2_filtered_array_yaml(ws):
    rules = ws.rules({"promote_active_users": {"type": "pattern_replace", "key_pattern": "users[?status=active].role", "value": "premium"}})
    f = ws.write(
        "config.yaml",
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n",
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert load_yaml(f) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }
    assert r.events == [{"event": "file_updated", "file": "config.yaml", "rules_applied": ["promote_active_users"]}]


def test_ex3_array_index(ws):
    rules = ws.rules({"set_primary_host": {"type": "pattern_replace", "key_pattern": "servers[0].host", "value": "primary.example.com"}})
    f = ws.write("config.json", dump({"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "servers": [{"host": "primary.example.com", "port": 8080}, {"host": "localhost", "port": 8081}]
    }
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["set_primary_host"]}]


def test_array_index_nonzero(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "servers[1].host", "value": "second"}})
    f = ws.write("config.json", dump({"servers": [{"host": "a"}, {"host": "b"}, {"host": "c"}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"servers": [{"host": "a"}, {"host": "second"}, {"host": "c"}]}
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_ex4_template_with_array_data(ws):
    rules = ws.rules(
        {
            "build_primary_url": {
                "type": "template_string",
                "key": "primary_endpoint",
                "variables": {"host": "servers[0].host", "port": "servers[0].port"},
                "template": "http://${host}:${port}",
            }
        }
    )
    f = ws.write("config.json", dump({"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["build_primary_url"]}]


def test_ex5_multiple_filter_conditions(ws):
    rules = ws.rules(
        {"update_production_apis": {"type": "pattern_replace", "key_pattern": "services[?env=production&type=api].replicas", "value": 5}}
    )
    f = ws.write(
        "config.json",
        dump(
            {
                "services": [
                    {"name": "api", "env": "production", "type": "api", "replicas": 1},
                    {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
                    {"name": "api", "env": "staging", "type": "api", "replicas": 1},
                ]
            }
        ),
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "services": [
            {"name": "api", "env": "production", "type": "api", "replicas": 5},
            {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
            {"name": "api", "env": "staging", "type": "api", "replicas": 1},
        ]
    }
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["update_production_apis"]}]


def test_filter_boolean_value(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "users[?active=true].email", "value": "x@example.com"}})
    f = ws.write(
        "config.json",
        dump({"users": [{"active": True, "email": "a"}, {"active": False, "email": "b"}, {"active": "true", "email": "c"}]}),
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    data = json.loads(f.read_text())
    assert data["users"][0]["email"] == "x@example.com"
    assert data["users"][1]["email"] == "b"
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_filter_number_value(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "servers[?port=8080].host", "value": "web"}})
    f = ws.write("config.json", dump({"servers": [{"port": 8080, "host": "a"}, {"port": 9090, "host": "b"}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"servers": [{"port": 8080, "host": "web"}, {"port": 9090, "host": "b"}]}
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_filter_null_value(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "items[?owner=null].owner", "value": "nobody"}})
    f = ws.write("config.json", dump({"items": [{"id": 1, "owner": None}, {"id": 2, "owner": "bob"}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"items": [{"id": 1, "owner": "nobody"}, {"id": 2, "owner": "bob"}]}
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_filter_false_boolean_yaml(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "nodes[?enabled=false].state", "value": "off"}})
    f = ws.write(
        "config.yaml",
        "nodes:\n  - enabled: true\n    state: on-ish\n  - enabled: false\n    state: unknown\n",
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert load_yaml(f) == {"nodes": [{"enabled": True, "state": "on-ish"}, {"enabled": False, "state": "off"}]}
    assert r.events == [{"event": "file_updated", "file": "config.yaml", "rules_applied": ["r"]}]


def test_array_pattern_at_depth(ws):
    rules = ws.rules({"deep": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "X"}})
    f = ws.write(
        "config.json",
        dump(
            {
                "a": {
                    "b": [
                        {"c": {"d": [{"e": 1}, {"e": 2}]}},
                        {"c": {"d": [{"e": 3}]}},
                    ]
                }
            }
        ),
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "a": {"b": [{"c": {"d": [{"e": "X"}, {"e": 2}]}}, {"c": {"d": [{"e": "X"}]}}]}
    }
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["deep"]}]


def test_array_wildcard_toml(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "servers[*].port", "value": 9000}})
    f = ws.write(
        "config.toml",
        '[[servers]]\nname = "a"\nport = 1\n\n[[servers]]\nname = "b"\nport = 2\n',
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert load_toml(f) == {"servers": [{"name": "a", "port": 9000}, {"name": "b", "port": 9000}]}
    assert r.events == [{"event": "file_updated", "file": "config.toml", "rules_applied": ["r"]}]


def test_conditional_replace_with_array_filter(ws):
    rules = ws.rules(
        {
            "grant": {
                "type": "conditional_replace",
                "key": "users[?role=admin].permissions",
                "value": "all",
                "condition": {"current_value_equals": "limited"},
            }
        }
    )
    f = ws.write(
        "config.json",
        dump(
            {
                "users": [
                    {"name": "a", "role": "admin", "permissions": "limited"},
                    {"name": "b", "role": "user", "permissions": "limited"},
                    {"name": "c", "role": "admin", "permissions": "custom"},
                ]
            }
        ),
    )
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "users": [
            {"name": "a", "role": "admin", "permissions": "all"},
            {"name": "b", "role": "user", "permissions": "limited"},
            {"name": "c", "role": "admin", "permissions": "custom"},
        ]
    }
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["grant"]}]


def test_replace_value_with_array_index(ws):
    rules = ws.rules({"r": {"type": "replace_value", "key": "servers[1].port", "value": 1234}})
    f = ws.write("config.json", dump({"servers": [{"port": 1}, {"port": 2}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"servers": [{"port": 1}, {"port": 1234}]}
    assert r.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_ex11_filter_no_matches(ws):
    rules = ws.rules({"target_database_services": {"type": "pattern_replace", "key_pattern": "services[?type=database].port", "value": 5432}})
    content = dump(
        {"services": [{"name": "api", "type": "web", "port": 8080}, {"name": "worker", "type": "worker", "port": 9000}]}
    )
    f = ws.write("config.json", content)
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == content
    assert r.events == []


def test_array_index_out_of_range_no_change(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "servers[3].host", "value": "x"}})
    content = dump({"servers": [{"host": "a"}]})
    f = ws.write("config.json", content)
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == content
    assert r.events == []


def test_ex12_template_missing_array_variable(ws):
    rules = ws.rules(
        {
            "build_backup_url": {
                "type": "template_string",
                "key": "backup_endpoint",
                "variables": {"host": "servers[5].host"},
                "template": "http://${host}/backup",
            }
        }
    )
    content = dump({"backup_endpoint": "http://default/backup", "servers": [{"host": "primary.example.com", "port": 8080}]})
    f = ws.write("config.json", content)
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == content
    assert r.events == []


# ============================================================ inheritance


def test_ex6_basic_inheritance_yaml(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write("base.yaml", "timeout: 30\nretry: 3\nregion: us-west-2\n")
    app = ws.write("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert load_yaml(app) == {"app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert r.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


def test_ex7_inheritance_with_rules(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    rules = ws.rules({"set_env": {"type": "replace_value", "key": "environment", "value": "production"}})
    ws.write("base.json", dump({"timeout": 30, "environment": "development"}))
    app = ws.write("app.json", dump({"extends": "base.json", "name": "myapp"}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert json.loads(app.read_text()) == {"name": "myapp", "timeout": 30, "environment": "production"}
    app_events = [e for e in r.events if e["file"] == "app.json"]
    assert app_events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["set_env"]}]


def test_ex8_nested_inheritance(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write("root.yaml", "timeout: 30\nregion: us-west-2\n")
    ws.write("base.yaml", "extends: root.yaml\nretry: 3\n")
    app = ws.write("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert load_yaml(app) == {"app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    app_events = [e for e in r.events if e["file"] == "app.yaml"]
    assert app_events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


def test_ex9_toml_nested_pattern_removes_empty_section(ws):
    inh = ws.inheritance({"toml": {"pattern": "import.base"}})
    rules = ws.rules({})
    ws.write("base.toml", "timeout = 30\n")
    app = ws.write("app.toml", '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n')
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert load_toml(app) == {"timeout": 30, "server": {"port": 8080}}
    assert "import" not in app.read_text()
    assert r.events == [{"event": "file_updated", "file": "app.toml", "rules_applied": []}]


def test_nested_pattern_keeps_nonempty_parent(ws):
    inh = ws.inheritance({"json": {"pattern": "meta.extends"}})
    rules = ws.rules({})
    ws.write_outside("shared/base.json", dump({"timeout": 30}))
    app = ws.write("app.json", dump({"meta": {"extends": "../shared/base.json", "owner": "me"}, "name": "x"}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert json.loads(app.read_text()) == {"meta": {"owner": "me"}, "name": "x", "timeout": 30}
    assert r.events == [{"event": "file_updated", "file": "app.json", "rules_applied": []}]


def test_ex10_arrays_and_inheritance(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    rules = ws.rules(
        {"update_enabled_services": {"type": "pattern_replace", "key_pattern": "services[?enabled=true].host", "value": "prod.example.com"}}
    )
    ws.write(
        "base.json",
        dump(
            {
                "services": [
                    {"name": "api", "enabled": True, "host": "localhost"},
                    {"name": "worker", "enabled": False, "host": "localhost"},
                ]
            }
        ),
    )
    app = ws.write("app.json", dump({"extends": "base.json", "app": "myapp"}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert json.loads(app.read_text()) == {
        "app": "myapp",
        "services": [
            {"name": "api", "enabled": True, "host": "prod.example.com"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ],
    }
    app_events = [e for e in r.events if e["file"] == "app.json"]
    assert app_events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["update_enabled_services"]}]


def test_deep_merge_nested_and_array_replacement(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write_outside(
        "shared/base.json",
        dump(
            {
                "database": {"host": "localhost", "port": 5432, "opts": {"ssl": False, "pool": 5}},
                "tags": ["a", "b", "c"],
                "timeout": 30,
            }
        ),
    )
    app = ws.write(
        "app.json",
        dump({"extends": "../shared/base.json", "database": {"host": "prod", "opts": {"ssl": True}}, "tags": ["z"]}),
    )
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert json.loads(app.read_text()) == {
        "database": {"host": "prod", "port": 5432, "opts": {"ssl": True, "pool": 5}},
        "tags": ["z"],
        "timeout": 30,
    }
    assert r.events == [{"event": "file_updated", "file": "app.json", "rules_applied": []}]


def test_inheritance_paths_relative_to_config_dir_outside_target(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write_outside("shared/root.yaml", "region: eu\nretry: 1\n")
    ws.write_outside("shared/base.yaml", "extends: root.yaml\nretry: 3\n")
    app = ws.write("sub/app.yaml", "extends: ../../shared/base.yaml\nname: svc\n")
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert load_yaml(app) == {"name": "svc", "retry": 3, "region": "eu"}
    assert r.events == [{"event": "file_updated", "file": "sub/app.yaml", "rules_applied": []}]


def test_no_inheritance_flag_leaves_directive(ws):
    rules = ws.rules({})
    ws.write("base.yaml", "timeout: 30\n")
    content = "extends: base.yaml\napp: myapp\n"
    app = ws.write("app.yaml", content)
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert app.read_text() == content
    assert r.events == []


def test_unlisted_file_type_no_inheritance(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write_outside("shared/base.json", dump({"timeout": 30}))
    content = dump({"extends": "../shared/base.json", "app": "x"})
    app = ws.write("app.json", content)
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert app.read_text() == content
    assert r.events == []


def test_parent_not_found_keeps_directive(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    content = "extends: missing.yaml\napp: myapp\n"
    app = ws.write("app.yaml", content)
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert load_yaml(app) == {"extends": "missing.yaml", "app": "myapp"}
    assert r.events == []


def test_parent_not_found_rules_still_apply(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    rules = ws.rules({"r": {"type": "replace_value", "key": "app", "value": "new"}})
    app = ws.write("app.json", dump({"extends": "missing.json", "app": "old"}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert json.loads(app.read_text()) == {"extends": "missing.json", "app": "new"}
    assert r.events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["r"]}]


def test_circular_dependency_error(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    app_content = "extends: base.yaml\napp: myapp\n"
    base_content = "extends: app.yaml\ntimeout: 30\n"
    app = ws.write("app.yaml", app_content)
    base = ws.write("base.yaml", base_content)
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 1
    assert "Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml" in r.stderr
    assert r.stdout == ""
    assert app.read_text() == app_content
    assert base.read_text() == base_content


def test_self_circular_dependency_error(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write("app.json", dump({"extends": "app.json", "a": 1}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 1
    assert "circular dependency detected" in r.stderr
    assert r.stdout == ""


def test_parent_parse_error(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write_outside("shared/base.yaml", "a: [1, 2\nb: : :\n")
    content = "extends: ../shared/base.yaml\napp: myapp\n"
    app = ws.write("app.yaml", content)
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 1
    assert "Error: failed to parse parent config:" in r.stderr
    assert "base.yaml" in r.stderr
    assert app.read_text() == content


@pytest.mark.parametrize(
    "content",
    [
        "{not valid json",
        json.dumps(["yaml"]),
        json.dumps({"yaml": "extends"}),
        json.dumps({"yaml": {"nopattern": "extends"}}),
    ],
)
def test_invalid_inheritance_config(ws, content):
    inh = ws.inheritance(content)
    rules = ws.rules({})
    ws.write("a.json", dump({"x": 1}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 1
    assert "Error: invalid inheritance config:" in r.stderr
    assert "inheritance.json" in r.stderr
    assert r.stdout == ""
