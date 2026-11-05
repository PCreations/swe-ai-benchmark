"""Acceptance tests for checkpoint 3: array patterns and config inheritance."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import MIGRATE, load_toml, load_yaml


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def dedent(s):
    return textwrap.dedent(s).lstrip("\n")


def jdump(obj):
    return json.dumps(obj, indent=2)


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(l) for l in self.stdout.splitlines() if l.strip()]

    @property
    def output(self):
        return self.stdout + self.stderr


@pytest.fixture
def run3(tmp_path):
    """Run migrate.py with optional inheritance config.

    files: paths relative to tmp_path/configs (the target dir).
    outside: paths relative to tmp_path (outside the target dir).
    inheritance: dict (written as JSON), raw str (written verbatim) or None.
    """

    def _go(rules, files, inheritance=None, outside=None):
        configs = tmp_path / "configs"
        configs.mkdir(exist_ok=True)
        for rel, content in files.items():
            p = configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        for rel, content in (outside or {}).items():
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        (tmp_path / "rules.json").write_text(json.dumps(rules), encoding="utf-8")
        args = ["rules.json", "configs"]
        if inheritance is not None:
            text = inheritance if isinstance(inheritance, str) else json.dumps(inheritance)
            (tmp_path / "inheritance.json").write_text(text, encoding="utf-8")
            args += ["--inheritance", "inheritance.json"]
        proc = subprocess.run(
            [sys.executable, str(MIGRATE), *args],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=60,
        )
        return Res(proc), configs

    return _go


# ============================================================ array patterns


def test_example1_array_wildcard(run3):
    rules = {"standardize_ports": {"type": "pattern_replace",
                                   "key_pattern": "services[*].port", "value": 8080}}
    before = {"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }
    assert res.events == [ev("config.json", ["standardize_ports"])]


def test_example2_filtered_array_yaml(run3):
    rules = {"promote_active_users": {"type": "pattern_replace",
                                      "key_pattern": "users[?status=active].role",
                                      "value": "premium"}}
    before = dedent("""
        users:
          - name: alice
            status: active
            role: basic
          - name: bob
            status: inactive
            role: basic
          - name: charlie
            status: active
            role: basic
        """)
    res, configs = run3(rules, {"config.yaml": before})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "config.yaml").read_text()) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }
    assert res.events == [ev("config.yaml", ["promote_active_users"])]


def test_example3_array_index(run3):
    rules = {"set_primary_host": {"type": "pattern_replace",
                                  "key_pattern": "servers[0].host",
                                  "value": "primary.example.com"}}
    before = {"servers": [{"host": "localhost", "port": 8080},
                          {"host": "localhost", "port": 8081}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "servers": [{"host": "primary.example.com", "port": 8080},
                    {"host": "localhost", "port": 8081}]
    }
    assert res.events == [ev("config.json", ["set_primary_host"])]


def test_array_index_second_element(run3):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "servers[1].host", "value": "b"}}
    before = {"servers": [{"host": "x"}, {"host": "y"}, {"host": "z"}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "servers": [{"host": "x"}, {"host": "b"}, {"host": "z"}]
    }
    assert res.events == [ev("config.json", ["r"])]


def test_array_index_out_of_range_no_change(run3):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "servers[3].host", "value": "b"}}
    before = jdump({"servers": [{"host": "x"}]})
    res, configs = run3(rules, {"config.json": before})
    assert res.returncode == 0, res.stderr
    assert (configs / "config.json").read_text() == before
    assert res.events == []


def test_example4_template_with_array_data(run3):
    rules = {"build_primary_url": {
        "type": "template_string", "key": "primary_endpoint",
        "variables": {"host": "servers[0].host", "port": "servers[0].port"},
        "template": "http://${host}:${port}"}}
    before = {"primary_endpoint": "unused",
              "servers": [{"host": "api.example.com", "port": 8080}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }
    assert res.events == [ev("config.json", ["build_primary_url"])]


def test_example5_multiple_filter_conditions(run3):
    rules = {"update_production_apis": {
        "type": "pattern_replace",
        "key_pattern": "services[?env=production&type=api].replicas", "value": 5}}
    before = {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 1},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 5},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1}]}
    assert res.events == [ev("config.json", ["update_production_apis"])]


def test_example11_filter_no_matches(run3):
    rules = {"target_database_services": {
        "type": "pattern_replace", "key_pattern": "services[?type=database].port",
        "value": 5432}}
    before = jdump({"services": [{"name": "api", "type": "web", "port": 8080},
                                 {"name": "worker", "type": "worker", "port": 9000}]})
    res, configs = run3(rules, {"config.json": before})
    assert res.returncode == 0, res.stderr
    assert (configs / "config.json").read_text() == before
    assert res.events == []


def test_example12_template_missing_array_variable(run3):
    rules = {"build_backup_url": {
        "type": "template_string", "key": "backup_endpoint",
        "variables": {"host": "servers[5].host"},
        "template": "http://${host}/backup"}}
    before = jdump({"backup_endpoint": "http://default/backup",
                    "servers": [{"host": "primary.example.com", "port": 8080}]})
    res, configs = run3(rules, {"config.json": before})
    assert res.returncode == 0, res.stderr
    assert (configs / "config.json").read_text() == before
    assert res.events == []


def test_filter_numeric_value(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "services[?port=8080].name", "value": "web"}}
    before = {"services": [{"name": "a", "port": 8080}, {"name": "b", "port": 9090}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "services": [{"name": "web", "port": 8080}, {"name": "b", "port": 9090}]}
    assert res.events == [ev("config.json", ["r"])]


def test_filter_boolean_false_value(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "users[?active=false].email", "value": "none"}}
    before = {"users": [{"email": "a@x", "active": True},
                        {"email": "b@x", "active": False}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "users": [{"email": "a@x", "active": True},
                  {"email": "none", "active": False}]}
    assert res.events == [ev("config.json", ["r"])]


def test_filter_boolean_does_not_match_string(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "users[?active=true].email", "value": "x"}}
    before = {"users": [{"email": "a@x", "active": True},
                        {"email": "b@x", "active": "yes"}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "users": [{"email": "x", "active": True},
                  {"email": "b@x", "active": "yes"}]}


def test_filter_null_value(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "items[?owner=null].owner", "value": "root"}}
    before = {"items": [{"id": 1, "owner": None}, {"id": 2, "owner": "bob"}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "items": [{"id": 1, "owner": "root"}, {"id": 2, "owner": "bob"}]}
    assert res.events == [ev("config.json", ["r"])]


def test_deep_array_pattern(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "a.b[*].c.d[0].e", "value": "X"}}
    before = {"a": {"b": [
        {"c": {"d": [{"e": 1}, {"e": 2}]}},
        {"c": {"d": [{"e": 3}]}},
    ]}}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {"a": {"b": [
        {"c": {"d": [{"e": "X"}, {"e": 2}]}},
        {"c": {"d": [{"e": "X"}]}},
    ]}}
    assert res.events == [ev("config.json", ["r"])]


def test_wildcard_skips_elements_missing_key(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "services[*].host", "value": "h"}}
    before = {"services": [{"host": "a"}, {"name": "nohost"}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "services": [{"host": "h"}, {"name": "nohost"}]}
    assert res.events == [ev("config.json", ["r"])]


def test_wildcard_on_empty_array_no_change(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "services[*].host", "value": "h"}}
    before = jdump({"services": []})
    res, configs = run3(rules, {"config.json": before})
    assert res.returncode == 0, res.stderr
    assert (configs / "config.json").read_text() == before
    assert res.events == []


def test_conditional_replace_with_filter(run3):
    rules = {"r": {"type": "conditional_replace",
                   "key": "users[?role=admin].permissions", "value": "all",
                   "condition": {"current_value_equals": "limited"}}}
    before = {"users": [
        {"role": "admin", "permissions": "limited"},
        {"role": "admin", "permissions": "custom"},
        {"role": "user", "permissions": "limited"}]}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {"users": [
        {"role": "admin", "permissions": "all"},
        {"role": "admin", "permissions": "custom"},
        {"role": "user", "permissions": "limited"}]}
    assert res.events == [ev("config.json", ["r"])]


def test_array_pattern_in_toml(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "servers[?name=b].port", "value": 9999}}
    before = dedent("""
        [[servers]]
        name = "a"
        port = 1

        [[servers]]
        name = "b"
        port = 2
        """)
    res, configs = run3(rules, {"config.toml": before})
    assert res.returncode == 0, res.stderr
    assert load_toml((configs / "config.toml").read_text()) == {
        "servers": [{"name": "a", "port": 1}, {"name": "b", "port": 9999}]}
    assert res.events == [ev("config.toml", ["r"])]


def test_plain_dot_patterns_still_work(run3):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "services.*.host", "value": "h"}}
    before = {"services": {"a": {"host": "x"}, "b": {"host": "y"}}}
    res, configs = run3(rules, {"config.json": jdump(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "services": {"a": {"host": "h"}, "b": {"host": "h"}}}
    assert res.events == [ev("config.json", ["r"])]


# ============================================================ inheritance


def test_example6_basic_inheritance_yaml(run3):
    files = {
        "base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n",
    }
    res, configs = run3({}, files, inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert res.events == [ev("app.yaml", [])]
    assert load_yaml((configs / "base.yaml").read_text()) == {
        "timeout": 30, "retry": 3, "region": "us-west-2"}


def test_example7_inheritance_with_rules(run3):
    rules = {"set_env": {"type": "replace_value", "key": "environment",
                         "value": "production"}}
    files = {
        "base.json": jdump({"timeout": 30, "environment": "development"}),
        "app.json": jdump({"extends": "base.json", "name": "myapp"}),
    }
    res, configs = run3(rules, files, inheritance={"json": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "app.json").read_text()) == {
        "name": "myapp", "timeout": 30, "environment": "production"}
    assert ev("app.json", ["set_env"]) in res.events


def test_example8_nested_inheritance(run3):
    outside = {
        "shared/root.yaml": "timeout: 30\nregion: us-west-2\n",
        "shared/base.yaml": "extends: root.yaml\nretry: 3\n",
    }
    files = {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"}
    res, configs = run3({}, files, inheritance={"yaml": {"pattern": "extends"}},
                        outside=outside)
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert res.events == [ev("app.yaml", [])]
    # parents outside the target directory are not modified
    base = configs.parent / "shared" / "base.yaml"
    assert load_yaml(base.read_text()) == {"extends": "root.yaml", "retry": 3}


def test_nested_inheritance_within_target_dir(run3):
    files = {
        "root.yaml": "timeout: 30\nregion: us-west-2\n",
        "base.yaml": "extends: root.yaml\nretry: 3\n",
        "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n",
    }
    res, configs = run3({}, files, inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert ev("app.yaml", []) in res.events


def test_example9_toml_nested_pattern_removes_empty_section(run3):
    files = {
        "base.toml": "timeout = 30\n",
        "app.toml": '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n',
    }
    res, configs = run3({}, files, inheritance={"toml": {"pattern": "import.base"}})
    assert res.returncode == 0, res.stderr
    assert load_toml((configs / "app.toml").read_text()) == {
        "timeout": 30, "server": {"port": 8080}}
    assert res.events == [ev("app.toml", [])]


def test_directive_removal_keeps_nonempty_parent(run3):
    files = {
        "base.json": jdump({"timeout": 30}),
        "app.json": jdump({"meta": {"extends": "base.json", "owner": "team"}}),
    }
    res, configs = run3({}, files, inheritance={"json": {"pattern": "meta.extends"}})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "app.json").read_text()) == {
        "meta": {"owner": "team"}, "timeout": 30}
    assert res.events == [ev("app.json", [])]


def test_example10_arrays_and_inheritance(run3):
    rules = {"update_enabled_services": {
        "type": "pattern_replace", "key_pattern": "services[?enabled=true].host",
        "value": "prod.example.com"}}
    base = {"services": [{"name": "api", "enabled": True, "host": "localhost"},
                         {"name": "worker", "enabled": False, "host": "localhost"}]}
    outside = {"shared/base.json": jdump(base)}
    files = {"app.json": jdump({"extends": "../shared/base.json", "app": "myapp"})}
    res, configs = run3(rules, files, inheritance={"json": {"pattern": "extends"}},
                        outside=outside)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "app.json").read_text()) == {
        "app": "myapp",
        "services": [{"name": "api", "enabled": True, "host": "prod.example.com"},
                     {"name": "worker", "enabled": False, "host": "localhost"}]}
    assert res.events == [ev("app.json", ["update_enabled_services"])]
    assert json.loads((configs.parent / "shared" / "base.json").read_text()) == base


def test_deep_merge_nested_and_arrays_replaced(run3):
    base = dedent("""
        database:
          host: localhost
          port: 5432
          options:
            ssl: false
            pool: 5
        hosts: [a, b, c]
        timeout: 30
        """)
    app = dedent("""
        extends: base.yaml
        database:
          host: prod.example.com
          options:
            ssl: true
        hosts: [z]
        """)
    res, configs = run3({}, {"base.yaml": base, "app.yaml": app},
                        inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "database": {"host": "prod.example.com", "port": 5432,
                     "options": {"ssl": True, "pool": 5}},
        "hosts": ["z"],
        "timeout": 30,
    }
    assert res.events == [ev("app.yaml", [])]


def test_inheritance_path_relative_to_config_dir(run3):
    files = {
        "sub/base.json": jdump({"a": 1}),
        "sub/app.json": jdump({"extends": "base.json", "b": 2}),
    }
    res, configs = run3({}, files, inheritance={"json": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "sub" / "app.json").read_text()) == {"a": 1, "b": 2}
    assert res.events == [ev("sub/app.json", [])]


def test_rules_see_inherited_values_in_template(run3):
    rules = {"url": {"type": "template_string", "key": "url",
                     "variables": {"h": "host", "p": "port"},
                     "template": "${h}:${p}"}}
    outside = {"shared/base.json": jdump({"host": "db", "port": 5432})}
    files = {"app.json": jdump({"extends": "../shared/base.json", "url": "old"})}
    res, configs = run3(rules, files, inheritance={"json": {"pattern": "extends"}},
                        outside=outside)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "app.json").read_text()) == {
        "url": "db:5432", "host": "db", "port": 5432}
    assert res.events == [ev("app.json", ["url"])]


def test_unlisted_file_type_not_resolved(run3):
    files = {
        "base.json": jdump({"a": 1}),
        "app.json": jdump({"extends": "base.json", "b": 2}),
    }
    before = files["app.json"]
    res, configs = run3({}, files, inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert (configs / "app.json").read_text() == before
    assert res.events == []


def test_no_inheritance_flag_no_resolution(run3):
    files = {
        "base.yaml": "a: 1\n",
        "app.yaml": "extends: base.yaml\nb: 2\n",
    }
    res, configs = run3({}, files, inheritance=None)
    assert res.returncode == 0, res.stderr
    assert (configs / "app.yaml").read_text() == "extends: base.yaml\nb: 2\n"
    assert res.events == []


def test_file_without_directive_unchanged(run3):
    before = jdump({"a": 1})
    res, configs = run3({}, {"plain.json": before},
                        inheritance={"json": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert (configs / "plain.json").read_text() == before
    assert res.events == []


def test_missing_parent_keeps_directive_no_event(run3):
    before = "extends: missing.yaml\napp: myapp\n"
    res, configs = run3({}, {"app.yaml": before},
                        inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "extends": "missing.yaml", "app": "myapp"}
    assert res.events == []


def test_missing_parent_rules_still_applied(run3):
    rules = {"r": {"type": "replace_value", "key": "app", "value": "new"}}
    res, configs = run3(rules, {"app.yaml": "extends: missing.yaml\napp: myapp\n"},
                        inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "app.yaml").read_text()) == {
        "extends": "missing.yaml", "app": "new"}
    assert res.events == [ev("app.yaml", ["r"])]


def test_circular_dependency_error(run3):
    files = {
        "app.yaml": "extends: base.yaml\na: 1\n",
        "base.yaml": "extends: app.yaml\nb: 2\n",
    }
    app_before = files["app.yaml"]
    res, configs = run3({}, files, inheritance={"yaml": {"pattern": "extends"}})
    assert res.returncode == 1
    assert ("Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml"
            in res.output)
    assert (configs / "app.yaml").read_text() == app_before
    assert res.events == []


def test_self_reference_is_circular(run3):
    res, configs = run3({}, {"app.json": jdump({"extends": "app.json"})},
                        inheritance={"json": {"pattern": "extends"}})
    assert res.returncode == 1
    assert "Error: circular dependency detected" in res.output


def test_parent_parse_error(run3):
    outside = {"shared/base.json": "{ not valid json"}
    files = {"app.json": jdump({"extends": "../shared/base.json"})}
    before = files["app.json"]
    res, configs = run3({}, files, inheritance={"json": {"pattern": "extends"}},
                        outside=outside)
    assert res.returncode == 1
    assert "Error: failed to parse parent config:" in res.output
    assert "base.json" in res.output
    assert (configs / "app.json").read_text() == before


def test_invalid_inheritance_config_bad_json(run3):
    res, configs = run3({}, {"a.json": jdump({"x": 1})}, inheritance="{ nope")
    assert res.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in res.output


def test_invalid_inheritance_config_missing_pattern(run3):
    res, configs = run3({}, {"a.json": jdump({"x": 1})},
                        inheritance={"json": {"nopattern": "x"}})
    assert res.returncode == 1
    assert "Error: invalid inheritance config: inheritance.json" in res.output
