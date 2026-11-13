import json
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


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


def setup(tmp_path, rules, files, inheritance=None, shared=None):
    """files go in tmp/configs (target); shared files go in tmp/shared (outside target)."""
    rules_path = write(tmp_path / "rules.json", json.dumps(rules))
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    for rel, content in (shared or {}).items():
        write(tmp_path / "shared" / rel, content)
    inh_path = None
    if inheritance is not None:
        if isinstance(inheritance, str):
            inh_path = write(tmp_path / "inheritance.json", inheritance)
        else:
            inh_path = write(tmp_path / "inheritance.json", json.dumps(inheritance))
    return rules_path, target, inh_path


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def load_json(target, name):
    return json.loads((target / name).read_text(encoding="utf-8"))


def load_yaml(target, name):
    return yaml.safe_load((target / name).read_text(encoding="utf-8"))


def ev(name, rules):
    return {"event": "file_updated", "file": name, "rules_applied": rules}


# --------------------------------------------------------------------------
# Array pattern spec examples
# --------------------------------------------------------------------------

def test_example1_array_wildcard(tmp_path):
    rules = {"standardize_ports": {
        "type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}}
    content = jdump({"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["standardize_ports"])]
    assert load_json(target, "config.json") == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]}


def test_example2_filtered_array_yaml(tmp_path):
    rules = {"promote_active_users": {
        "type": "pattern_replace", "key_pattern": "users[?status=active].role", "value": "premium"}}
    content = (
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n"
    )
    rules_path, target, _ = setup(tmp_path, rules, {"config.yaml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.yaml", ["promote_active_users"])]
    assert load_yaml(target, "config.yaml") == {"users": [
        {"name": "alice", "status": "active", "role": "premium"},
        {"name": "bob", "status": "inactive", "role": "basic"},
        {"name": "charlie", "status": "active", "role": "premium"},
    ]}


def test_example3_array_index(tmp_path):
    rules = {"set_primary_host": {
        "type": "pattern_replace", "key_pattern": "servers[0].host", "value": "primary.example.com"}}
    content = jdump({"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["set_primary_host"])]
    assert load_json(target, "config.json") == {"servers": [
        {"host": "primary.example.com", "port": 8080}, {"host": "localhost", "port": 8081}]}


def test_array_index_nonzero(tmp_path):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "servers[1].host", "value": "b"}}
    content = jdump({"servers": [{"host": "x"}, {"host": "y"}, {"host": "z"}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["r"])]
    assert load_json(target, "config.json") == {"servers": [{"host": "x"}, {"host": "b"}, {"host": "z"}]}


def test_example4_template_with_array_data(tmp_path):
    rules = {"build_primary_url": {
        "type": "template_string", "key": "primary_endpoint",
        "variables": {"host": "servers[0].host", "port": "servers[0].port"},
        "template": "http://${host}:${port}"}}
    content = jdump({"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["build_primary_url"])]
    assert load_json(target, "config.json") == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}]}


def test_example5_multiple_filter_conditions(tmp_path):
    rules = {"update_production_apis": {
        "type": "pattern_replace",
        "key_pattern": "services[?env=production&type=api].replicas", "value": 5}}
    content = jdump({"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 1},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["update_production_apis"])]
    assert load_json(target, "config.json") == {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 5},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]}


def test_example11_filter_no_matches(tmp_path):
    rules = {"target_database_services": {
        "type": "pattern_replace", "key_pattern": "services[?type=database].port", "value": 5432}}
    content = jdump({"services": [
        {"name": "api", "type": "web", "port": 8080},
        {"name": "worker", "type": "worker", "port": 9000}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content


def test_example12_template_missing_array_index(tmp_path):
    rules = {"build_backup_url": {
        "type": "template_string", "key": "backup_endpoint",
        "variables": {"host": "servers[5].host"}, "template": "http://${host}/backup"}}
    content = jdump({"backup_endpoint": "http://default/backup",
                     "servers": [{"host": "primary.example.com", "port": 8080}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content


def test_filter_boolean_value(tmp_path):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "users[?active=true].email", "value": "x@y"}}
    content = jdump({"users": [
        {"active": True, "email": "a"}, {"active": False, "email": "b"},
        {"active": "true-ish", "email": "c"}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["r"])]
    assert load_json(target, "config.json") == {"users": [
        {"active": True, "email": "x@y"}, {"active": False, "email": "b"},
        {"active": "true-ish", "email": "c"}]}


def test_filter_number_and_null_values(tmp_path):
    rules = {
        "a_num": {"type": "pattern_replace", "key_pattern": "items[?id=2].v", "value": "two"},
        "b_null": {"type": "pattern_replace", "key_pattern": "items[?owner=null].v", "value": "orphan"},
    }
    content = jdump({"items": [
        {"id": 1, "owner": "me", "v": 0},
        {"id": 2, "owner": "you", "v": 0},
        {"id": 3, "owner": None, "v": 0}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["a_num", "b_null"])]
    assert load_json(target, "config.json") == {"items": [
        {"id": 1, "owner": "me", "v": 0},
        {"id": 2, "owner": "you", "v": "two"},
        {"id": 3, "owner": None, "v": "orphan"}]}


def test_array_patterns_at_depth(tmp_path):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "X"}}
    content = jdump({"a": {"b": [
        {"c": {"d": [{"e": 1}, {"e": 2}]}},
        {"c": {"d": [{"e": 3}]}},
    ]}})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["r"])]
    assert load_json(target, "config.json") == {"a": {"b": [
        {"c": {"d": [{"e": "X"}, {"e": 2}]}},
        {"c": {"d": [{"e": "X"}]}},
    ]}}


def test_conditional_replace_with_filter(tmp_path):
    rules = {"r": {
        "type": "conditional_replace", "key": "users[?role=admin].permissions",
        "value": "all", "condition": {"current_value_equals": "limited"}}}
    content = jdump({"users": [
        {"role": "admin", "permissions": "limited"},
        {"role": "admin", "permissions": "custom"},
        {"role": "user", "permissions": "limited"}]})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.json", ["r"])]
    assert load_json(target, "config.json") == {"users": [
        {"role": "admin", "permissions": "all"},
        {"role": "admin", "permissions": "custom"},
        {"role": "user", "permissions": "limited"}]}


def test_array_wildcard_toml(tmp_path):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "servers[*].port", "value": 9000}}
    content = '[[servers]]\nname = "a"\nport = 1\n\n[[servers]]\nname = "b"\nport = 2\n'
    rules_path, target, _ = setup(tmp_path, rules, {"config.toml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("config.toml", ["r"])]
    data = tomllib.loads((target / "config.toml").read_text(encoding="utf-8"))
    assert data == {"servers": [{"name": "a", "port": 9000}, {"name": "b", "port": 9000}]}


def test_wildcard_on_empty_array_no_change(tmp_path):
    rules = {"r": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 1}}
    content = jdump({"services": []})
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content


# --------------------------------------------------------------------------
# Inheritance spec examples
# --------------------------------------------------------------------------

def test_example6_basic_inheritance_yaml(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"},
        inheritance={"yaml": {"pattern": "extends"}},
        shared={"base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.yaml", [])]
    assert load_yaml(target, "app.yaml") == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}


def test_example6_parent_in_same_directory(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n",
         "base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n"},
        inheritance={"yaml": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.yaml", [])]
    assert load_yaml(target, "app.yaml") == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert load_yaml(target, "base.yaml") == {"timeout": 30, "retry": 3, "region": "us-west-2"}


def test_example7_inheritance_with_rules(tmp_path):
    rules = {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}}
    rules_path, target, inh = setup(
        tmp_path, rules,
        {"app.json": jdump({"extends": "../shared/base.json", "name": "myapp"})},
        inheritance={"json": {"pattern": "extends"}},
        shared={"base.json": jdump({"timeout": 30, "environment": "development"})})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.json", ["set_env"])]
    assert load_json(target, "app.json") == {
        "name": "myapp", "timeout": 30, "environment": "production"}
    # parent outside target is not modified
    assert json.loads((tmp_path / "shared" / "base.json").read_text()) == {
        "timeout": 30, "environment": "development"}


def test_example8_nested_inheritance(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"},
        inheritance={"yaml": {"pattern": "extends"}},
        shared={"base.yaml": "extends: root.yaml\nretry: 3\n",
                "root.yaml": "timeout: 30\nregion: us-west-2\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.yaml", [])]
    assert load_yaml(target, "app.yaml") == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}


def test_nested_inheritance_relative_to_each_parent_dir(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.json": jdump({"import": "../shared/mid/base.json", "a": 1})},
        inheritance={"json": {"pattern": "import"}},
        shared={"mid/base.json": jdump({"import": "../root.json", "b": 2}),
                "root.json": jdump({"c": 3, "a": 0})})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.json", [])]
    assert load_json(target, "app.json") == {"a": 1, "b": 2, "c": 3}


def test_example9_toml_nested_pattern_removes_empty_parent(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.toml": '[import]\nbase = "../shared/base.toml"\n\n[server]\nport = 8080\n'},
        inheritance={"toml": {"pattern": "import.base"}},
        shared={"base.toml": "timeout = 30\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.toml", [])]
    data = tomllib.loads((target / "app.toml").read_text(encoding="utf-8"))
    assert data == {"timeout": 30, "server": {"port": 8080}}


def test_nested_pattern_keeps_nonempty_parent(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.json": jdump({"meta": {"extends": "../shared/base.json", "owner": "me"}, "x": 1})},
        inheritance={"json": {"pattern": "meta.extends"}},
        shared={"base.json": jdump({"y": 2})})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.json", [])]
    assert load_json(target, "app.json") == {"meta": {"owner": "me"}, "x": 1, "y": 2}


def test_example10_arrays_and_inheritance(tmp_path):
    rules = {"update_enabled_services": {
        "type": "pattern_replace", "key_pattern": "services[?enabled=true].host",
        "value": "prod.example.com"}}
    rules_path, target, inh = setup(
        tmp_path, rules,
        {"app.json": jdump({"extends": "../shared/base.json", "app": "myapp"})},
        inheritance={"json": {"pattern": "extends"}},
        shared={"base.json": jdump({"services": [
            {"name": "api", "enabled": True, "host": "localhost"},
            {"name": "worker", "enabled": False, "host": "localhost"}]})})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.json", ["update_enabled_services"])]
    assert load_json(target, "app.json") == {"app": "myapp", "services": [
        {"name": "api", "enabled": True, "host": "prod.example.com"},
        {"name": "worker", "enabled": False, "host": "localhost"}]}


def test_deep_merge_and_array_replacement(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: ../shared/base.yaml\ndatabase:\n  host: prod.example.com\n"
                     "tags:\n  - c\n"},
        inheritance={"yaml": {"pattern": "extends"}},
        shared={"base.yaml": "database:\n  host: localhost\n  port: 5432\n"
                             "  opts:\n    ssl: false\ntimeout: 30\ntags:\n  - a\n  - b\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.yaml", [])]
    assert load_yaml(target, "app.yaml") == {
        "database": {"host": "prod.example.com", "port": 5432, "opts": {"ssl": False}},
        "timeout": 30, "tags": ["c"]}


def test_inheritance_without_flag_does_nothing(tmp_path):
    content = "extends: ../shared/base.yaml\napp: myapp\n"
    rules_path, target, _ = setup(
        tmp_path, {}, {"app.yaml": content},
        shared={"base.yaml": "timeout: 30\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "app.yaml").read_text(encoding="utf-8") == content


def test_inheritance_only_for_listed_types(tmp_path):
    json_content = jdump({"extends": "../shared/base.json", "a": 1})
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.json": json_content, "app.yaml": "extends: ../shared/base.yaml\nb: 1\n"},
        inheritance={"yaml": {"pattern": "extends"}},
        shared={"base.json": jdump({"z": 9}), "base.yaml": "c: 2\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.yaml", [])]
    assert (target / "app.json").read_text(encoding="utf-8") == json_content
    assert load_yaml(target, "app.yaml") == {"b": 1, "c": 2}


def test_file_without_directive_unchanged(tmp_path):
    content = jdump({"a": 1})
    rules_path, target, inh = setup(
        tmp_path, {}, {"plain.json": content},
        inheritance={"json": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "plain.json").read_text(encoding="utf-8") == content


def test_ini_inheritance(tmp_path):
    import configparser
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.ini": "[meta]\nextends = ../shared/base.ini\n\n[server]\nport = 8080\n"},
        inheritance={"ini": {"pattern": "meta.extends"}},
        shared={"base.ini": "[server]\nhost = localhost\nport = 1\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.ini", [])]
    cp = configparser.ConfigParser()
    cp.read_string((target / "app.ini").read_text(encoding="utf-8"))
    assert cp.sections() == ["server"]
    assert dict(cp["server"]) == {"host": "localhost", "port": "8080"}


# --------------------------------------------------------------------------
# Inheritance error handling
# --------------------------------------------------------------------------

def test_parent_not_found_keeps_directive_and_applies_rules(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "name", "value": "new"}}
    rules_path, target, inh = setup(
        tmp_path, rules,
        {"app.json": jdump({"extends": "missing.json", "name": "old"})},
        inheritance={"json": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.json", ["r"])]
    assert load_json(target, "app.json") == {"extends": "missing.json", "name": "new"}


def test_parent_not_found_no_rules_no_output(tmp_path):
    content = jdump({"extends": "missing.json", "name": "old"})
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": content},
        inheritance={"json": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "app.json").read_text(encoding="utf-8") == content


def test_circular_dependency(tmp_path):
    app = "extends: base.yaml\napp: myapp\n"
    base = "extends: app.yaml\nretry: 3\n"
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.yaml": app, "base.yaml": base},
        inheritance={"yaml": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 1
    out = r.stderr + r.stdout
    assert "Error: circular dependency detected:" in out
    assert "app.yaml" in out and "base.yaml" in out and " -> " in out
    assert (target / "app.yaml").read_text(encoding="utf-8") == app
    assert (target / "base.yaml").read_text(encoding="utf-8") == base


def test_circular_dependency_exact_message(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: base.yaml\napp: myapp\n", "base.yaml": "extends: app.yaml\n"},
        inheritance={"yaml": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 1
    lines = [l for l in (r.stderr + r.stdout).splitlines() if "circular" in l]
    assert lines
    assert lines[0] in (
        "Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml",
        "Error: circular dependency detected: base.yaml -> app.yaml -> base.yaml",
    )


def test_self_reference_is_circular(tmp_path):
    content = jdump({"extends": "app.json", "a": 1})
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": content},
        inheritance={"json": {"pattern": "extends"}})
    r = run(rules_path, target, inh)
    assert r.returncode == 1
    assert "Error: circular dependency detected:" in r.stderr + r.stdout
    assert (target / "app.json").read_text(encoding="utf-8") == content


def test_parent_parse_error(tmp_path):
    content = "extends: ../shared/base.yaml\napp: myapp\n"
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.yaml": content},
        inheritance={"yaml": {"pattern": "extends"}},
        shared={"base.yaml": "key: [unclosed\n  - : :\n"})
    r = run(rules_path, target, inh)
    assert r.returncode == 1
    out = r.stderr + r.stdout
    assert "Error: failed to parse parent config:" in out
    assert "base.yaml" in out
    assert (target / "app.yaml").read_text(encoding="utf-8") == content


def test_invalid_inheritance_config_bad_json(tmp_path):
    content = jdump({"a": 1})
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    rules_path, target, inh = setup(
        tmp_path, rules, {"app.json": content}, inheritance="{not json")
    r = run(rules_path, target, inh)
    assert r.returncode == 1
    assert "Error: invalid inheritance config:" in r.stderr + r.stdout
    assert "inheritance.json" in r.stderr + r.stdout
    assert (target / "app.json").read_text(encoding="utf-8") == content


def test_invalid_inheritance_config_wrong_shape(tmp_path):
    content = jdump({"a": 1})
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": content}, inheritance=json.dumps(["yaml"]))
    r = run(rules_path, target, inh)
    assert r.returncode == 1
    assert "Error: invalid inheritance config:" in r.stderr + r.stdout
