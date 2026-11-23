"""Acceptance tests for checkpoint 3: array patterns and config inheritance.
Uses only the public CLI (python migrate.py)."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"
TIMEOUT = 30


def run(rules_path, target, inheritance=None):
    args = [sys.executable, str(MIGRATE), str(rules_path), str(target)]
    if inheritance is not None:
        args += ["--inheritance", str(inheritance)]
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
    )


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def setup(tmp_path, rules, files, inheritance=None, outside=None):
    """Create rules.json, a target dir with ``files`` and optionally an
    inheritance config and files outside the target dir (in tmp/shared)."""
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps(rules))
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    for rel, content in (outside or {}).items():
        write(tmp_path / "shared" / rel, content)
    inh_path = None
    if inheritance is not None:
        inh_path = tmp_path / "inheritance.json"
        write(inh_path, inheritance if isinstance(inheritance, str) else json.dumps(inheritance))
    return rules_path, target, inh_path


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def ev(file, rules_applied):
    return {"event": "file_updated", "file": file, "rules_applied": rules_applied}


def load_yaml(text):
    from ruamel.yaml import YAML  # type: ignore

    return json.loads(json.dumps(YAML(typ="safe").load(text)))


def assert_ok(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def run_json(tmp_path, rules, before, name="config.json"):
    rules_path, target, _ = setup(tmp_path, rules, {name: jdump(before)})
    proc = run(rules_path, target)
    assert_ok(proc)
    after = json.loads((target / name).read_text(encoding="utf-8"))
    return proc, after


# --------------------------------------------------------------------------
# Array patterns: spec examples
# --------------------------------------------------------------------------

def test_cp3_example1_array_wildcard(tmp_path):
    rules = {"standardize_ports": {"type": "pattern_replace",
                                   "key_pattern": "services[*].port", "value": 8080}}
    before = {"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["standardize_ports"])]
    assert after == {"services": [{"name": "api", "port": 8080},
                                  {"name": "worker", "port": 8080}]}


def test_cp3_example2_filtered_yaml(tmp_path):
    rules = {"promote_active_users": {"type": "pattern_replace",
                                      "key_pattern": "users[?status=active].role",
                                      "value": "premium"}}
    before = (
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n"
    )
    rules_path, target, _ = setup(tmp_path, rules, {"config.yaml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("config.yaml", ["promote_active_users"])]
    after = load_yaml((target / "config.yaml").read_text(encoding="utf-8"))
    assert after == {"users": [
        {"name": "alice", "status": "active", "role": "premium"},
        {"name": "bob", "status": "inactive", "role": "basic"},
        {"name": "charlie", "status": "active", "role": "premium"},
    ]}


def test_cp3_example3_array_index(tmp_path):
    rules = {"set_primary_host": {"type": "pattern_replace",
                                  "key_pattern": "servers[0].host",
                                  "value": "primary.example.com"}}
    before = {"servers": [{"host": "localhost", "port": 8080},
                          {"host": "localhost", "port": 8081}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["set_primary_host"])]
    assert after == {"servers": [{"host": "primary.example.com", "port": 8080},
                                 {"host": "localhost", "port": 8081}]}


def test_cp3_example4_template_with_array_vars(tmp_path):
    rules = {"build_primary_url": {
        "type": "template_string", "key": "primary_endpoint",
        "variables": {"host": "servers[0].host", "port": "servers[0].port"},
        "template": "http://${host}:${port}"}}
    before = {"primary_endpoint": "unused",
              "servers": [{"host": "api.example.com", "port": 8080}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["build_primary_url"])]
    assert after == {"primary_endpoint": "http://api.example.com:8080",
                     "servers": [{"host": "api.example.com", "port": 8080}]}


def test_cp3_example5_multiple_filter_conditions(tmp_path):
    rules = {"update_production_apis": {
        "type": "pattern_replace",
        "key_pattern": "services[?env=production&type=api].replicas", "value": 5}}
    before = {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 1},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["update_production_apis"])]
    assert after == {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 5},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]}


def test_cp3_example11_filter_no_matches(tmp_path):
    rules = {"target_database_services": {
        "type": "pattern_replace", "key_pattern": "services[?type=database].port",
        "value": 5432}}
    before = {"services": [{"name": "api", "type": "web", "port": 8080},
                           {"name": "worker", "type": "worker", "port": 9000}]}
    text = jdump(before)
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": text})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "config.json").read_text(encoding="utf-8") == text


def test_cp3_example12_template_missing_array_index(tmp_path):
    rules = {"build_backup_url": {
        "type": "template_string", "key": "backup_endpoint",
        "variables": {"host": "servers[5].host"},
        "template": "http://${host}/backup"}}
    before = {"backup_endpoint": "http://default/backup",
              "servers": [{"host": "primary.example.com", "port": 8080}]}
    text = jdump(before)
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": text})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "config.json").read_text(encoding="utf-8") == text


# --------------------------------------------------------------------------
# Array patterns: additional behavior
# --------------------------------------------------------------------------

def test_cp3_conditional_replace_with_filter(tmp_path):
    rules = {"admin_perms": {
        "type": "conditional_replace", "key": "users[?role=admin].permissions",
        "value": "all", "condition": {"current_value_equals": "limited"}}}
    before = {"users": [
        {"name": "a", "role": "admin", "permissions": "limited"},
        {"name": "b", "role": "user", "permissions": "limited"},
        {"name": "c", "role": "admin", "permissions": "custom"},
    ]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["admin_perms"])]
    assert after == {"users": [
        {"name": "a", "role": "admin", "permissions": "all"},
        {"name": "b", "role": "user", "permissions": "limited"},
        {"name": "c", "role": "admin", "permissions": "custom"},
    ]}


def test_cp3_filter_boolean_value(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "users[?active=true].email", "value": "x@example.com"}}
    before = {"users": [
        {"active": True, "email": "a@a"},
        {"active": False, "email": "b@b"},
        {"active": "yes", "email": "c@c"},
    ]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["r"])]
    assert after == {"users": [
        {"active": True, "email": "x@example.com"},
        {"active": False, "email": "b@b"},
        {"active": "yes", "email": "c@c"},
    ]}


def test_cp3_filter_number_value(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "servers[?port=8080].name", "value": "web"}}
    before = {"servers": [{"port": 8080, "name": "a"}, {"port": 9090, "name": "b"}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["r"])]
    assert after == {"servers": [{"port": 8080, "name": "web"},
                                 {"port": 9090, "name": "b"}]}


def test_cp3_filter_null_value(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "items[?owner=null].owner", "value": "nobody"}}
    before = {"items": [{"id": 1, "owner": None}, {"id": 2, "owner": "bob"}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["r"])]
    assert after == {"items": [{"id": 1, "owner": "nobody"}, {"id": 2, "owner": "bob"}]}


def test_cp3_deep_array_pattern(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "a.b[*].c.d[0].e", "value": "new"}}
    before = {"a": {"b": [
        {"c": {"d": [{"e": "old1"}, {"e": "keep1"}]}},
        {"c": {"d": [{"e": "old2"}]}},
    ]}}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["r"])]
    assert after == {"a": {"b": [
        {"c": {"d": [{"e": "new"}, {"e": "keep1"}]}},
        {"c": {"d": [{"e": "new"}]}},
    ]}}


def test_cp3_index_out_of_range_no_change(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "servers[3].host", "value": "x"}}
    before = {"servers": [{"host": "a"}]}
    text = jdump(before)
    rules_path, target, _ = setup(tmp_path, rules, {"config.json": text})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "config.json").read_text(encoding="utf-8") == text


def test_cp3_array_wildcard_toml(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "servers[*].port", "value": 9000}}
    before = ('[[servers]]\nname = "a"\nport = 1\n\n'
              '[[servers]]\nname = "b"\nport = 2\n')
    rules_path, target, _ = setup(tmp_path, rules, {"config.toml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("config.toml", ["r"])]
    after = tomllib.loads((target / "config.toml").read_text(encoding="utf-8"))
    assert after == {"servers": [{"name": "a", "port": 9000},
                                 {"name": "b", "port": 9000}]}


def test_cp3_old_dotted_patterns_still_work(tmp_path):
    rules = {"r": {"type": "pattern_replace",
                   "key_pattern": "services.*.host", "value": "h"}}
    before = {"services": {"a": {"host": "x"}, "b": {"host": "y"}}}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["r"])]
    assert after == {"services": {"a": {"host": "h"}, "b": {"host": "h"}}}


# --------------------------------------------------------------------------
# Inheritance: spec examples
# --------------------------------------------------------------------------

def test_cp3_example6_basic_inheritance(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n",
         "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n"},
        inheritance={"yaml": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.yaml", [])]
    after = load_yaml((target / "app.yaml").read_text(encoding="utf-8"))
    assert after == {"app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    # parent is untouched
    assert (target / "base.yaml").read_text(encoding="utf-8") == \
        "timeout: 30\nretry: 3\nregion: us-west-2\n"


def test_cp3_example7_inheritance_with_rules(tmp_path):
    rules = {"set_env": {"type": "replace_value", "key": "environment",
                         "value": "production"}}
    rules_path, target, inh = setup(
        tmp_path, rules,
        {"app.json": jdump({"extends": "../shared/base.json", "name": "myapp"})},
        inheritance={"json": {"pattern": "extends"}},
        outside={"base.json": jdump({"timeout": 30, "environment": "development"})})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.json", ["set_env"])]
    after = json.loads((target / "app.json").read_text(encoding="utf-8"))
    assert after == {"name": "myapp", "timeout": 30, "environment": "production"}
    assert json.loads((tmp_path / "shared" / "base.json").read_text()) == \
        {"timeout": 30, "environment": "development"}


def test_cp3_example8_nested_inheritance(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n"},
        inheritance={"yaml": {"pattern": "extends"}},
        outside={"root.yaml": "timeout: 30\nregion: us-west-2\n",
                 "base.yaml": "extends: root.yaml\nretry: 3\n"})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.yaml", [])]
    after = load_yaml((target / "app.yaml").read_text(encoding="utf-8"))
    assert after == {"app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}


def test_cp3_example9_toml_nested_pattern(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"base.toml": "timeout = 30\n",
         "app.toml": '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n'},
        inheritance={"toml": {"pattern": "import.base"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.toml", [])]
    after = tomllib.loads((target / "app.toml").read_text(encoding="utf-8"))
    assert after == {"timeout": 30, "server": {"port": 8080}}


def test_cp3_example10_arrays_and_inheritance(tmp_path):
    rules = {"update_enabled_services": {
        "type": "pattern_replace", "key_pattern": "services[?enabled=true].host",
        "value": "prod.example.com"}}
    base = {"services": [
        {"name": "api", "enabled": True, "host": "localhost"},
        {"name": "worker", "enabled": False, "host": "localhost"}]}
    rules_path, target, inh = setup(
        tmp_path, rules,
        {"app.json": jdump({"extends": "../shared/base.json", "app": "myapp"})},
        inheritance={"json": {"pattern": "extends"}},
        outside={"base.json": jdump(base)})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.json", ["update_enabled_services"])]
    after = json.loads((target / "app.json").read_text(encoding="utf-8"))
    assert after == {"app": "myapp", "services": [
        {"name": "api", "enabled": True, "host": "prod.example.com"},
        {"name": "worker", "enabled": False, "host": "localhost"}]}


# --------------------------------------------------------------------------
# Inheritance: additional behavior
# --------------------------------------------------------------------------

def test_cp3_deep_merge_nested_and_arrays_replaced(tmp_path):
    base = {"database": {"host": "localhost", "port": 5432,
                         "opts": {"ssl": False, "pool": 5}},
            "timeout": 30, "tags": ["a", "b", "c"]}
    child = {"extends": "base.json",
             "database": {"host": "prod.example.com", "opts": {"ssl": True}},
             "tags": ["z"]}
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": jdump(child)},
        inheritance={"json": {"pattern": "extends"}})
    write(target / "base.json", jdump(base))
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.json", [])]
    after = json.loads((target / "app.json").read_text(encoding="utf-8"))
    assert after == {"database": {"host": "prod.example.com", "port": 5432,
                                  "opts": {"ssl": True, "pool": 5}},
                     "timeout": 30, "tags": ["z"]}


def test_cp3_no_inheritance_flag_leaves_directive(tmp_path):
    text = "extends: base.yaml\napp: myapp\n"
    rules_path, target, _ = setup(
        tmp_path, {}, {"base.yaml": "timeout: 30\n", "app.yaml": text})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "app.yaml").read_text(encoding="utf-8") == text


def test_cp3_unlisted_extension_not_inherited(tmp_path):
    text = jdump({"extends": "base.json", "app": "x"})
    rules_path, target, inh = setup(
        tmp_path, {}, {"base.json": jdump({"timeout": 30}), "app.json": text},
        inheritance={"yaml": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "app.json").read_text(encoding="utf-8") == text


def test_cp3_relative_to_config_dir_in_subdir(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"sub/app.yaml": "extends: base.yaml\napp: myapp\n",
         "sub/base.yaml": "timeout: 30\n"},
        inheritance={"yaml": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("sub/app.yaml", [])]
    after = load_yaml((target / "sub" / "app.yaml").read_text(encoding="utf-8"))
    assert after == {"app": "myapp", "timeout": 30}


def test_cp3_missing_parent_keeps_directive_and_applies_rules(tmp_path):
    rules = {"set_name": {"type": "replace_value", "key": "name", "value": "new"}}
    rules_path, target, inh = setup(
        tmp_path, rules,
        {"app.json": jdump({"extends": "missing.json", "name": "old"})},
        inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.json", ["set_name"])]
    after = json.loads((target / "app.json").read_text(encoding="utf-8"))
    assert after == {"extends": "missing.json", "name": "new"}


def test_cp3_missing_parent_no_rules_no_event(tmp_path):
    text = "extends: nope.yaml\napp: myapp\n"
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.yaml": text},
        inheritance={"yaml": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == []
    assert (target / "app.yaml").read_text(encoding="utf-8") == text


def test_cp3_circular_dependency(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.yaml": "extends: ../shared/base.yaml\napp: myapp\n"},
        inheritance={"yaml": {"pattern": "extends"}},
        outside={"base.yaml": "extends: ../configs/app.yaml\nretry: 3\n"})
    proc = run(rules_path, target, inh)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "Error: circular dependency detected:" in proc.stderr
    assert "app.yaml" in proc.stderr and "base.yaml" in proc.stderr
    assert events(proc.stdout) == []


def test_cp3_self_reference_is_circular(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": jdump({"extends": "app.json", "a": 1})},
        inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "Error: circular dependency detected:" in proc.stderr


def test_cp3_parent_parse_error(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {},
        {"app.json": jdump({"extends": "../shared/base.json", "a": 1})},
        inheritance={"json": {"pattern": "extends"}},
        outside={"base.json": "{ this is not json"})
    proc = run(rules_path, target, inh)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "Error: failed to parse parent config:" in proc.stderr
    assert "base.json" in proc.stderr


def test_cp3_invalid_inheritance_config_not_json(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": jdump({"a": 1})}, inheritance="{not json")
    proc = run(rules_path, target, inh)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "Error: invalid inheritance config:" in proc.stderr
    assert "inheritance.json" in proc.stderr


def test_cp3_invalid_inheritance_config_missing_pattern(tmp_path):
    rules_path, target, inh = setup(
        tmp_path, {}, {"app.json": jdump({"a": 1})},
        inheritance={"json": {"nope": "extends"}})
    proc = run(rules_path, target, inh)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "Error: invalid inheritance config:" in proc.stderr
