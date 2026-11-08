import json
import subprocess
import sys
import tomllib

import pytest

from conftest import MIGRATE, ROOT, Result, load_yaml


def read(p):
    return p.read_text(encoding="utf-8")


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def run_inh(rules, target, inheritance=None):
    args = [sys.executable, str(MIGRATE), str(rules), str(target)]
    if inheritance is not None:
        args += ["--inheritance", str(inheritance)]
    proc = subprocess.run(args, capture_output=True, text=True, cwd=ROOT, timeout=60)
    return Result(proc)


@pytest.fixture
def env(tmp_path):
    """Build a workspace: rules.json, configs/ (target), shared/ (outside target),
    and optionally inheritance.json. Returns dict of paths."""

    def _env(rules=None, configs=None, shared=None, inheritance=None):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules or {}), encoding="utf-8")
        cdir = tmp_path / "configs"
        cdir.mkdir()
        for rel, content in (configs or {}).items():
            p = cdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        sdir = tmp_path / "shared"
        sdir.mkdir()
        for rel, content in (shared or {}).items():
            p = sdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        inh = None
        if inheritance is not None:
            inh = tmp_path / "inheritance.json"
            if isinstance(inheritance, str):
                inh.write_text(inheritance, encoding="utf-8")
            else:
                inh.write_text(json.dumps(inheritance), encoding="utf-8")
        return rules_path, cdir, sdir, inh

    return _env


# ============================================================ array patterns


def test_example1_array_wildcard(env):
    rules = {"standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}}
    before = {"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]}
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["standardize_ports"]}
    ]


def test_example2_filtered_yaml(env):
    rules = {
        "promote_active_users": {
            "type": "pattern_replace",
            "key_pattern": "users[?status=active].role",
            "value": "premium",
        }
    }
    before = (
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n"
    )
    r, c, _, _ = env(rules, {"config.yaml": before})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "config.yaml")) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["promote_active_users"]}
    ]


def test_example3_array_index(env):
    rules = {
        "set_primary_host": {
            "type": "pattern_replace",
            "key_pattern": "servers[0].host",
            "value": "primary.example.com",
        }
    }
    before = {"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]}
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "servers": [
            {"host": "primary.example.com", "port": 8080},
            {"host": "localhost", "port": 8081},
        ]
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["set_primary_host"]}
    ]


def test_array_index_second_element(env):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "servers[1].port", "value": 9}}
    before = {"servers": [{"port": 1}, {"port": 2}, {"port": 3}]}
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {"servers": [{"port": 1}, {"port": 9}, {"port": 3}]}
    assert res.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["p"]}]


def test_array_index_out_of_range_no_change(env):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "servers[3].port", "value": 9}}
    text = jdump({"servers": [{"port": 1}]})
    r, c, _, _ = env(rules, {"config.json": text})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert read(c / "config.json") == text
    assert res.events == []


def test_example4_template_with_array_data(env):
    rules = {
        "build_primary_url": {
            "type": "template_string",
            "key": "primary_endpoint",
            "variables": {"host": "servers[0].host", "port": "servers[0].port"},
            "template": "http://${host}:${port}",
        }
    }
    before = {"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]}
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["build_primary_url"]}
    ]


def test_template_target_key_inside_array(env):
    rules = {
        "t": {
            "type": "template_string",
            "key": "servers[1].url",
            "variables": {"h": "servers[1].host"},
            "template": "https://${h}",
        }
    }
    before = {"servers": [{"host": "a", "url": "x"}, {"host": "b", "url": "y"}]}
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "servers": [{"host": "a", "url": "x"}, {"host": "b", "url": "https://b"}]
    }
    assert res.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["t"]}]


def test_example5_multiple_filter_conditions(env):
    rules = {
        "update_production_apis": {
            "type": "pattern_replace",
            "key_pattern": "services[?env=production&type=api].replicas",
            "value": 5,
        }
    }
    before = {
        "services": [
            {"name": "api", "env": "production", "type": "api", "replicas": 1},
            {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
            {"name": "api", "env": "staging", "type": "api", "replicas": 1},
        ]
    }
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    after = json.loads(read(c / "config.json"))
    assert [s["replicas"] for s in after["services"]] == [5, 1, 1]
    assert res.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["update_production_apis"]}
    ]


def test_filter_boolean_number_null(env):
    rules = {
        "a_bool": {"type": "pattern_replace", "key_pattern": "items[?enabled=false].tag", "value": "off"},
        "b_num": {"type": "pattern_replace", "key_pattern": "items[?port=8080].tag", "value": "http"},
        "c_null": {"type": "pattern_replace", "key_pattern": "items[?owner=null].tag", "value": "orphan"},
    }
    before = {
        "items": [
            {"enabled": True, "port": 8080, "owner": "x", "tag": "t0"},
            {"enabled": False, "port": 22, "owner": "y", "tag": "t1"},
            {"enabled": True, "port": 443, "owner": None, "tag": "t2"},
        ]
    }
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    after = json.loads(read(c / "config.json"))
    assert [i["tag"] for i in after["items"]] == ["http", "off", "orphan"]
    assert res.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["a_bool", "b_num", "c_null"]}
    ]


def test_filter_string_true_does_not_match_missing_key(env):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "users[?active=true].email", "value": "x@y"}}
    before = {
        "users": [
            {"active": True, "email": "a"},
            {"email": "b"},
            {"active": False, "email": "c"},
        ]
    }
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    after = json.loads(read(c / "config.json"))
    assert [u["email"] for u in after["users"]] == ["x@y", "b", "c"]


def test_deep_mixed_array_pattern(env):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "Z"}}
    before = {
        "a": {
            "b": [
                {"c": {"d": [{"e": 1}, {"e": 2}]}},
                {"c": {"d": [{"e": 3}]}},
            ]
        }
    }
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "a": {
            "b": [
                {"c": {"d": [{"e": "Z"}, {"e": 2}]}},
                {"c": {"d": [{"e": "Z"}]}},
            ]
        }
    }


def test_array_pattern_in_toml(env):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "servers[*].port", "value": 1}}
    before = '[[servers]]\nname = "a"\nport = 80\n\n[[servers]]\nname = "b"\nport = 81\n'
    r, c, _, _ = env(rules, {"config.toml": before})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert tomllib.loads(read(c / "config.toml")) == {
        "servers": [{"name": "a", "port": 1}, {"name": "b", "port": 1}]
    }
    assert res.events == [{"event": "file_updated", "file": "config.toml", "rules_applied": ["p"]}]


def test_conditional_replace_with_filter(env):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "users[?role=admin].permissions",
            "value": "all",
            "condition": {"current_value_equals": "limited"},
        }
    }
    before = {
        "users": [
            {"role": "admin", "permissions": "limited"},
            {"role": "admin", "permissions": "none"},
            {"role": "user", "permissions": "limited"},
        ]
    }
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    after = json.loads(read(c / "config.json"))
    assert [u["permissions"] for u in after["users"]] == ["all", "none", "limited"]
    assert res.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["c"]}]


def test_replace_value_with_array_index(env):
    rules = {"r": {"type": "replace_value", "key": "servers[0].host", "value": "h"}}
    before = {"servers": [{"host": "a"}, {"host": "b"}]}
    r, c, _, _ = env(rules, {"config.json": jdump(before)})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {"servers": [{"host": "h"}, {"host": "b"}]}
    assert res.events == [{"event": "file_updated", "file": "config.json", "rules_applied": ["r"]}]


def test_example11_filter_no_matches(env):
    rules = {
        "target_database_services": {
            "type": "pattern_replace",
            "key_pattern": "services[?type=database].port",
            "value": 5432,
        }
    }
    text = jdump(
        {
            "services": [
                {"name": "api", "type": "web", "port": 8080},
                {"name": "worker", "type": "worker", "port": 9000},
            ]
        }
    )
    r, c, _, _ = env(rules, {"config.json": text})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert read(c / "config.json") == text
    assert res.events == []


def test_example12_template_missing_array_variable(env):
    rules = {
        "build_backup_url": {
            "type": "template_string",
            "key": "backup_endpoint",
            "variables": {"host": "servers[5].host"},
            "template": "http://${host}/backup",
        }
    }
    text = jdump(
        {
            "backup_endpoint": "http://default/backup",
            "servers": [{"host": "primary.example.com", "port": 8080}],
        }
    )
    r, c, _, _ = env(rules, {"config.json": text})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert read(c / "config.json") == text
    assert res.events == []


# ============================================================ inheritance


def test_example6_basic_inheritance_yaml(env):
    r, c, _, inh = env(
        {},
        {
            "base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n",
            "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n",
        },
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "app.yaml")) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }
    assert read(c / "base.yaml") == "timeout: 30\nretry: 3\nregion: us-west-2\n"
    assert res.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


def test_example7_inheritance_with_rules(env):
    rules = {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}}
    r, c, s, inh = env(
        rules,
        {"app.json": jdump({"extends": "../shared/base.json", "name": "myapp"})},
        {"base.json": jdump({"timeout": 30, "environment": "development"})},
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {
        "name": "myapp",
        "timeout": 30,
        "environment": "production",
    }
    # parent outside target dir is untouched
    assert json.loads(read(s / "base.json")) == {"timeout": 30, "environment": "development"}
    assert res.events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["set_env"]}]


def test_example8_nested_inheritance(env):
    r, c, _, inh = env(
        {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"},
        {
            "root.yaml": "timeout: 30\nregion: us-west-2\n",
            "base.yaml": "extends: root.yaml\nretry: 3\n",
        },
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "app.yaml")) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }
    assert res.events == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}]


def test_example9_toml_nested_pattern_removes_empty_section(env):
    r, c, _, inh = env(
        {},
        {
            "base.toml": "timeout = 30\n",
            "app.toml": '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n',
        },
        inheritance={"toml": {"pattern": "import.base"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert tomllib.loads(read(c / "app.toml")) == {"timeout": 30, "server": {"port": 8080}}
    assert res.events == [{"event": "file_updated", "file": "app.toml", "rules_applied": []}]


def test_nested_directive_keeps_nonempty_parent(env):
    r, c, s, inh = env(
        {},
        {"app.json": jdump({"meta": {"parent": "../shared/base.json", "owner": "me"}, "x": 1})},
        {"base.json": jdump({"y": 2})},
        inheritance={"json": {"pattern": "meta.parent"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {"meta": {"owner": "me"}, "x": 1, "y": 2}
    assert res.events == [{"event": "file_updated", "file": "app.json", "rules_applied": []}]


def test_example10_arrays_and_inheritance(env):
    rules = {
        "update_enabled_services": {
            "type": "pattern_replace",
            "key_pattern": "services[?enabled=true].host",
            "value": "prod.example.com",
        }
    }
    r, c, _, inh = env(
        rules,
        {"app.json": jdump({"extends": "../shared/base.json", "app": "myapp"})},
        {
            "base.json": jdump(
                {
                    "services": [
                        {"name": "api", "enabled": True, "host": "localhost"},
                        {"name": "worker", "enabled": False, "host": "localhost"},
                    ]
                }
            )
        },
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {
        "app": "myapp",
        "services": [
            {"name": "api", "enabled": True, "host": "prod.example.com"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ],
    }
    assert res.events == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["update_enabled_services"]}
    ]


def test_deep_merge_nested_and_arrays_replaced(env):
    r, c, _, inh = env(
        {},
        {
            "app.json": jdump(
                {
                    "extends": "../shared/base.json",
                    "database": {"host": "prod.example.com", "opts": {"ssl": True}},
                    "tags": ["c"],
                }
            )
        },
        {
            "base.json": jdump(
                {
                    "database": {"host": "localhost", "port": 5432, "opts": {"ssl": False, "pool": 5}},
                    "tags": ["a", "b"],
                    "timeout": 30,
                }
            )
        },
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {
        "database": {"host": "prod.example.com", "port": 5432, "opts": {"ssl": True, "pool": 5}},
        "tags": ["c"],
        "timeout": 30,
    }


def test_inheritance_path_relative_to_subdirectory(env):
    r, c, _, inh = env(
        {},
        {
            "sub/app.yaml": "extends: parent/base.yaml\nname: x\n",
            "sub/parent/base.yaml": "extra: 1\n",
        },
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "sub/app.yaml")) == {"name": "x", "extra": 1}
    assert res.events == [{"event": "file_updated", "file": "sub/app.yaml", "rules_applied": []}]


def test_no_inheritance_flag_leaves_directive(env):
    text = jdump({"extends": "../shared/base.json", "name": "x"})
    r, c, _, _ = env({}, {"app.json": text}, {"base.json": jdump({"y": 1})})
    res = run_inh(r, c)
    assert res.returncode == 0, res.stderr
    assert read(c / "app.json") == text
    assert res.events == []


def test_file_type_not_in_inheritance_config_ignored(env):
    text = "extends: ../shared/base.yaml\nname: x\n"
    r, c, _, inh = env(
        {},
        {"app.yaml": text},
        {"base.yaml": "y: 1\n"},
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert read(c / "app.yaml") == text
    assert res.events == []


def test_parent_not_found_keeps_directive_and_applies_rules(env):
    rules = {"r": {"type": "replace_value", "key": "name", "value": "new"}}
    r, c, _, inh = env(
        rules,
        {"app.json": jdump({"extends": "missing.json", "name": "old"})},
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {"extends": "missing.json", "name": "new"}
    assert res.events == [{"event": "file_updated", "file": "app.json", "rules_applied": ["r"]}]


def test_parent_not_found_no_rules_no_event(env):
    text = jdump({"extends": "missing.json", "name": "old"})
    r, c, _, inh = env({}, {"app.json": text}, inheritance={"json": {"pattern": "extends"}})
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {"extends": "missing.json", "name": "old"}
    assert res.events == []


def test_circular_dependency_error(env):
    r, c, _, inh = env(
        {},
        {
            "app.yaml": "extends: base.yaml\na: 1\n",
            "base.yaml": "extends: app.yaml\nb: 2\n",
        },
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 1
    assert "Error: circular dependency detected:" in res.stderr
    assert "app.yaml" in res.stderr and "base.yaml" in res.stderr
    assert res.events == []


def test_self_circular_dependency_error(env):
    r, c, _, inh = env(
        {},
        {"app.json": jdump({"extends": "app.json"})},
        inheritance={"json": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 1
    assert "Error: circular dependency detected:" in res.stderr


def test_parent_parse_error(env):
    r, c, _, inh = env(
        {},
        {"app.yaml": "extends: ../shared/base.yaml\na: 1\n"},
        {"base.yaml": "key: [unclosed\n  - : :\n"},
        inheritance={"yaml": {"pattern": "extends"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 1
    assert "Error: failed to parse parent config:" in res.stderr
    assert "base.yaml" in res.stderr


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[1, 2]",
        json.dumps({"yaml": "extends"}),
        json.dumps({"yaml": {"nopattern": "extends"}}),
    ],
)
def test_invalid_inheritance_config(env, content):
    r, c, _, inh = env({}, {"app.yaml": "a: 1\n"}, inheritance=content)
    res = run_inh(r, c, inh)
    assert res.returncode == 1
    assert "Error: invalid inheritance config:" in res.stderr
    assert "inheritance.json" in res.stderr


def test_missing_inheritance_config_file(env, tmp_path):
    r, c, _, _ = env({}, {"app.yaml": "a: 1\n"})
    res = run_inh(r, c, tmp_path / "nope.json")
    assert res.returncode == 1
    assert "Error: invalid inheritance config:" in res.stderr


def test_ini_inheritance(env):
    r, c, _, inh = env(
        {},
        {
            "base.ini": "[server]\nhost = localhost\nport = 80\n",
            "app.ini": "[meta]\nparent = base.ini\n\n[server]\nport = 8080\n",
        },
        inheritance={"ini": {"pattern": "meta.parent"}},
    )
    res = run_inh(r, c, inh)
    assert res.returncode == 0, res.stderr
    import configparser

    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(read(c / "app.ini"))
    assert cp.sections() == ["server"]
    assert dict(cp["server"]) == {"host": "localhost", "port": "8080"}
    assert res.events == [{"event": "file_updated", "file": "app.ini", "rules_applied": []}]
