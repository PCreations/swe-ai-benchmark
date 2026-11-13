import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


def run(rules_path, target, timeout=30):
    return subprocess.run(
        [sys.executable, str(MIGRATE), str(rules_path), str(target)],
        capture_output=True, text=True, timeout=timeout, cwd=str(ROOT),
    )


def setup(tmp_path, rules, files):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        p = target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return rules_path, target


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def sorted_events(stdout):
    return sorted(events(stdout), key=lambda e: e["file"])


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def load_json(target, name):
    return json.loads((target / name).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_example1_pattern_replace_with_variable(tmp_path):
    rules = {"normalize_service_hosts": {
        "type": "pattern_replace",
        "key_pattern": "services.$name.host",
        "value": "${name}.internal.example.com",
    }}
    content = jdump({"services": {
        "api": {"host": "localhost", "port": 8080},
        "database": {"host": "localhost", "port": 5432},
    }})
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["normalize_service_hosts"]}
    ]
    assert load_json(target, "config.json") == {"services": {
        "api": {"host": "api.internal.example.com", "port": 8080},
        "database": {"host": "database.internal.example.com", "port": 5432},
    }}


def test_example2_template_string_yaml(tmp_path):
    rules = {"set_bucket_name": {
        "type": "template_string",
        "key": "s3.bucket",
        "variables": {"env": "environment", "region": "aws.region"},
        "template": "data-${env}-${region}",
    }}
    content = "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n"
    rules_path, target = setup(tmp_path, rules, {"config.yaml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["set_bucket_name"]}
    ]
    text = (target / "config.yaml").read_text(encoding="utf-8")
    assert "data-staging-us-west-2" in text
    assert "old-bucket" not in text
    yaml = pytest.importorskip("yaml")
    assert yaml.safe_load(text) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }


def test_example3_conditional_matches_toml(tmp_path):
    rules = {"normalize_hosts": {
        "type": "conditional_replace",
        "key": "server.host",
        "value": "127.0.0.1",
        "condition": {"current_value_matches": "^localhost$"},
    }}
    content = '[server]\nhost = "localhost"\nport = 8080\n'
    rules_path, target = setup(tmp_path, rules, {"config.toml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["normalize_hosts"]}
    ]
    assert tomllib.loads((target / "config.toml").read_text()) == {
        "server": {"host": "127.0.0.1", "port": 8080}
    }


def test_example4_combined_rules(tmp_path):
    rules = {
        "update_ports": {"type": "pattern_replace", "key_pattern": "services.*.port", "value": 9000},
        "set_description": {
            "type": "template_string",
            "key": "description",
            "variables": {"env": "environment"},
            "template": "${env} service",
        },
        "add_defaults": {"type": "merge_data", "data": {"environment": "production", "timeout": 30}},
    }
    content = jdump({
        "description": "My service",
        "services": {"api": {"port": 8080}, "worker": {"port": 8081}},
    })
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json",
         "rules_applied": ["add_defaults", "set_description", "update_ports"]}
    ]
    assert load_json(target, "config.json") == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }


# --------------------------------------------------------------------------
# pattern_replace
# --------------------------------------------------------------------------

def test_pattern_does_not_match_other_keys_or_depths(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host",
                   "value": "${name}.x"}}
    content = jdump({"services": {
        "api": {"host": "h", "port": "p", "config": {"host": "deep"}},
    }, "host": "top"})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert load_json(target, "c.json") == {"services": {
        "api": {"host": "api.x", "port": "p", "config": {"host": "deep"}},
    }, "host": "top"}


def test_pattern_no_match_no_event(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "x"}}
    content = jdump({"services": {"api": {"port": 1}}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == content


def test_pattern_deep_multiple_variables(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "regions.$region.clusters.$cluster.endpoint",
                   "value": "${cluster}.${region}.example.com"}}
    content = jdump({"regions": {
        "us": {"clusters": {"a": {"endpoint": "old", "size": 3}, "b": {"endpoint": "old"}}},
        "eu": {"clusters": {"c": {"endpoint": "old"}}},
    }})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]
    assert load_json(target, "c.json") == {"regions": {
        "us": {"clusters": {"a": {"endpoint": "a.us.example.com", "size": 3},
                            "b": {"endpoint": "b.us.example.com"}}},
        "eu": {"clusters": {"c": {"endpoint": "c.eu.example.com"}}},
    }}


def test_pattern_wildcard_mixed_with_variable(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "*.$svc.url", "value": "http://${svc}"}}
    content = jdump({
        "prod": {"api": {"url": "x"}, "web": {"url": "y"}},
        "dev": {"api": {"url": "z"}},
        "url": "top",
    })
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert load_json(target, "c.json") == {
        "prod": {"api": {"url": "http://api"}, "web": {"url": "http://web"}},
        "dev": {"api": {"url": "http://api"}},
        "url": "top",
    }


def test_pattern_literal_only(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "server.port", "value": 1234}}
    content = jdump({"server": {"port": 80, "host": "h"}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert load_json(target, "c.json") == {"server": {"port": 1234, "host": "h"}}


def test_pattern_matches_array_indices(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "servers.$i.host",
                   "value": "node-${i}.local"}}
    content = jdump({"servers": [{"host": "a", "port": 1}, {"host": "b"}, {"port": 3}]})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]
    assert load_json(target, "c.json") == {"servers": [
        {"host": "node-0.local", "port": 1}, {"host": "node-1.local"}, {"port": 3},
    ]}


def test_pattern_wildcard_matches_array_elements(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "ports.*", "value": 0}}
    content = jdump({"ports": [80, 443], "other": [1]})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert load_json(target, "c.json") == {"ports": [0, 0], "other": [1]}


def test_pattern_per_file_no_shared_state(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host",
                   "value": "${name}.svc"}}
    files = {
        "a.json": jdump({"services": {"alpha": {"host": "x"}}}),
        "sub/b.yaml": "services:\n  beta:\n    host: y\n",
        "c.json": jdump({"other": 1}),
    }
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert sorted_events(r.stdout) == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["p"]},
        {"event": "file_updated", "file": "sub/b.yaml", "rules_applied": ["p"]},
    ]
    assert load_json(target, "a.json") == {"services": {"alpha": {"host": "alpha.svc"}}}
    text = (target / "sub/b.yaml").read_text()
    assert "beta.svc" in text and "alpha" not in text
    assert (target / "c.json").read_text() == files["c.json"]


def test_pattern_toml(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "db.$n.user", "value": "${n}_user"}}
    content = '[db.main]\nuser = "root"\n\n[db.replica]\nuser = "root"\nport = 1\n'
    rules_path, target = setup(tmp_path, rules, {"c.toml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "c.toml").read_text()) == {
        "db": {"main": {"user": "main_user"}, "replica": {"user": "replica_user", "port": 1}}
    }


# --------------------------------------------------------------------------
# template_string
# --------------------------------------------------------------------------

def test_template_skips_when_target_missing(tmp_path):
    rules = {"t": {"type": "template_string", "key": "app.name",
                   "variables": {"env": "environment"}, "template": "app-${env}"}}
    content = jdump({"environment": "prod", "app": {}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == content


def test_template_skips_when_variable_missing(tmp_path):
    rules = {"t": {"type": "template_string", "key": "app.name",
                   "variables": {"env": "environment", "region": "aws.region"},
                   "template": "app-${env}-${region}"}}
    content = jdump({"environment": "prod", "app": {"name": "old"}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == content


def test_template_skips_when_target_not_string(tmp_path):
    rules = {"t": {"type": "template_string", "key": "app.name",
                   "variables": {"env": "environment"}, "template": "app-${env}"}}
    content = jdump({"environment": "prod", "app": {"name": 42}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == content


def test_template_per_file_values(tmp_path):
    rules = {"t": {"type": "template_string", "key": "name",
                   "variables": {"env": "env"}, "template": "svc-${env}"}}
    files = {
        "a.json": jdump({"env": "dev", "name": "x"}),
        "b.json": jdump({"env": "prod", "name": "y"}),
        "c.json": jdump({"name": "z"}),
    }
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert sorted_events(r.stdout) == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["t"]},
        {"event": "file_updated", "file": "b.json", "rules_applied": ["t"]},
    ]
    assert load_json(target, "a.json") == {"env": "dev", "name": "svc-dev"}
    assert load_json(target, "b.json") == {"env": "prod", "name": "svc-prod"}
    assert (target / "c.json").read_text() == files["c.json"]


def test_template_repeated_variable(tmp_path):
    rules = {"t": {"type": "template_string", "key": "a.label",
                   "variables": {"n": "a.id"}, "template": "${n}/${n}"}}
    content = jdump({"a": {"id": "q", "label": ""}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert load_json(target, "c.json") == {"a": {"id": "q", "label": "q/q"}}


# --------------------------------------------------------------------------
# conditional_replace
# --------------------------------------------------------------------------

def test_conditional_equals_match_and_mismatch(tmp_path):
    rules = {
        "a": {"type": "conditional_replace", "key": "server.host", "value": "prod.example.com",
              "condition": {"current_value_equals": "localhost"}},
        "b": {"type": "conditional_replace", "key": "server.name", "value": "changed",
              "condition": {"current_value_equals": "localhost"}},
    }
    content = jdump({"server": {"host": "localhost", "name": "remote"}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.json", "rules_applied": ["a"]}]
    assert load_json(target, "c.json") == {"server": {"host": "prod.example.com", "name": "remote"}}


def test_conditional_equals_number(tmp_path):
    rules = {"a": {"type": "conditional_replace", "key": "port", "value": 9090,
                   "condition": {"current_value_equals": 8080}}}
    files = {"x.json": jdump({"port": 8080}), "y.json": jdump({"port": 80})}
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "x.json", "rules_applied": ["a"]}]
    assert load_json(target, "x.json") == {"port": 9090}
    assert (target / "y.json").read_text() == files["y.json"]


def test_conditional_not_equals(tmp_path):
    rules = {"a": {"type": "conditional_replace", "key": "level", "value": "info",
                   "condition": {"current_value_not_equals": "info"}}}
    files = {"x.json": jdump({"level": "debug"}), "y.json": jdump({"level": "info", "k": 1})}
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "x.json", "rules_applied": ["a"]}]
    assert load_json(target, "x.json") == {"level": "info"}
    assert (target / "y.json").read_text() == files["y.json"]


def test_conditional_matches_non_string_value(tmp_path):
    rules = {"a": {"type": "conditional_replace", "key": "port", "value": 1,
                   "condition": {"current_value_matches": "^80[0-9]{2}$"}}}
    files = {"x.json": jdump({"port": 8080}), "y.json": jdump({"port": 443})}
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "x.json", "rules_applied": ["a"]}]
    assert load_json(target, "x.json") == {"port": 1}
    assert (target / "y.json").read_text() == files["y.json"]


def test_conditional_matches_fails(tmp_path):
    rules = {"a": {"type": "conditional_replace", "key": "server.host", "value": "127.0.0.1",
                   "condition": {"current_value_matches": "^localhost$"}}}
    content = '[server]\nhost = "example.com"\n'
    rules_path, target = setup(tmp_path, rules, {"c.toml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.toml").read_text() == content


def test_conditional_missing_key_skipped(tmp_path):
    rules = {"a": {"type": "conditional_replace", "key": "server.host", "value": "x",
                   "condition": {"current_value_not_equals": "y"}}}
    content = jdump({"server": {"port": 1}})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == content


def test_conditional_yaml(tmp_path):
    rules = {"a": {"type": "conditional_replace", "key": "db.host", "value": "db.internal",
                   "condition": {"current_value_matches": "^local"}}}
    content = "db:\n  host: localhost\n  port: 5432\n"
    rules_path, target = setup(tmp_path, rules, {"c.yaml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.yaml", "rules_applied": ["a"]}]
    text = (target / "c.yaml").read_text()
    assert "db.internal" in text and "localhost" not in text and "port: 5432" in text


def test_checkpoint1_rules_combined_with_new(tmp_path):
    rules = {
        "a_rename": {"type": "rename_key", "old_key": "srv", "new_key": "server"},
        "b_cond": {"type": "conditional_replace", "key": "server.host", "value": "h2",
                   "condition": {"current_value_equals": "h1"}},
        "c_replace": {"type": "replace_value", "key": "env", "value": "prod"},
    }
    content = jdump({"srv": {"host": "h1"}, "env": "dev"})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "c.json", "rules_applied": ["a_rename", "b_cond", "c_replace"]}
    ]
    assert load_json(target, "c.json") == {"server": {"host": "h2"}, "env": "prod"}


# --------------------------------------------------------------------------
# Rule validation
# --------------------------------------------------------------------------

INVALID_RULES = {
    "pattern_missing_key_pattern": {"type": "pattern_replace", "value": "x"},
    "template_missing_template": {"type": "template_string", "key": "a",
                                  "variables": {"v": "b"}},
    "template_non_string_template": {"type": "template_string", "key": "a",
                                     "variables": {"v": "b"}, "template": 5},
    "template_non_string_variable": {"type": "template_string", "key": "a",
                                     "variables": {"v": 3}, "template": "${v}"},
    "cond_missing_condition": {"type": "conditional_replace", "key": "a", "value": 1},
    "cond_empty_condition": {"type": "conditional_replace", "key": "a", "value": 1,
                             "condition": {}},
    "cond_invalid_regex": {"type": "conditional_replace", "key": "a", "value": 1,
                           "condition": {"current_value_matches": "([unclosed"}},
}


@pytest.mark.parametrize("bad_name", sorted(INVALID_RULES))
def test_validation_errors(tmp_path, bad_name):
    rules = {
        "a_valid": {"type": "replace_value", "key": "a", "value": "changed"},
        bad_name: INVALID_RULES[bad_name],
    }
    content = jdump({"a": "orig", "b": "x"})
    rules_path, target = setup(tmp_path, rules, {"c.json": content})
    r = run(rules_path, target)
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert bad_name in r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == content
