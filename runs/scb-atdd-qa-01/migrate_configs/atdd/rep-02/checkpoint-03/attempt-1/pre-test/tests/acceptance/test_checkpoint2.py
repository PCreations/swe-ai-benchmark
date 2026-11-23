"""Acceptance tests for checkpoint 2: pattern_replace, template_string,
conditional_replace and rule validation. Uses only the public CLI."""

import configparser
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"
TIMEOUT = 30


def run(rules_path, target):
    return subprocess.run(
        [sys.executable, str(MIGRATE), str(rules_path), str(target)],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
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


def ev(file, rules_applied):
    return {"event": "file_updated", "file": file, "rules_applied": rules_applied}


def load_yaml(text):
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        pass
    from ruamel.yaml import YAML  # type: ignore

    return json.loads(json.dumps(YAML(typ="safe").load(text)))


def assert_ok(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def run_json(tmp_path, rules, before, name="config.json"):
    rules_path, target = setup(tmp_path, rules, {name: jdump(before)})
    proc = run(rules_path, target)
    assert_ok(proc)
    after = json.loads((target / name).read_text(encoding="utf-8"))
    return proc, after


# --------------------------------------------------------------------------
# spec examples
# --------------------------------------------------------------------------

def test_cp2_example1_pattern_with_variables(tmp_path):
    rules = {
        "normalize_service_hosts": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "${name}.internal.example.com",
        }
    }
    before = {
        "services": {
            "api": {"host": "localhost", "port": 8080},
            "database": {"host": "localhost", "port": 5432},
        }
    }
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["normalize_service_hosts"])]
    assert after == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }


def test_cp2_example2_template_string_yaml(tmp_path):
    rules = {
        "set_bucket_name": {
            "type": "template_string",
            "key": "s3.bucket",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "data-${env}-${region}",
        }
    }
    before = "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n"
    rules_path, target = setup(tmp_path, rules, {"config.yaml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("config.yaml", ["set_bucket_name"])]
    text = (target / "config.yaml").read_text(encoding="utf-8")
    assert text == (
        "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: data-staging-us-west-2\n"
    )


def test_cp2_example3_conditional_matches_toml(tmp_path):
    rules = {
        "normalize_hosts": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "127.0.0.1",
            "condition": {"current_value_matches": "^localhost$"},
        }
    }
    before = '[server]\nhost = "localhost"\nport = 8080\n'
    rules_path, target = setup(tmp_path, rules, {"config.toml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("config.toml", ["normalize_hosts"])]
    text = (target / "config.toml").read_text(encoding="utf-8")
    assert text == '[server]\nhost = "127.0.0.1"\nport = 8080\n'


def test_cp2_example4_combined_rules(tmp_path):
    rules = {
        "add_defaults": {
            "type": "merge_data",
            "data": {"environment": "production", "timeout": 30},
        },
        "set_description": {
            "type": "template_string",
            "key": "description",
            "variables": {"env": "environment"},
            "template": "${env} service",
        },
        "update_ports": {
            "type": "pattern_replace",
            "key_pattern": "services.*.port",
            "value": 9000,
        },
    }
    before = {
        "description": "My service",
        "services": {"api": {"port": 8080}, "worker": {"port": 8081}},
    }
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [
        ev("config.json", ["add_defaults", "set_description", "update_ports"])
    ]
    assert after == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }


# --------------------------------------------------------------------------
# pattern_replace
# --------------------------------------------------------------------------

def test_pattern_does_not_match_other_keys_or_depths(tmp_path):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "X-${name}",
        }
    }
    before = {
        "host": "top",
        "services": {
            "api": {"host": "h", "port": 1, "config": {"host": "deep"}},
            "worker": {"port": 2},
            "scalar": "s",
        },
        "other": {"api": {"host": "o"}},
    }
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["p"])]
    assert after == {
        "host": "top",
        "services": {
            "api": {"host": "X-api", "port": 1, "config": {"host": "deep"}},
            "worker": {"port": 2},
            "scalar": "s",
        },
        "other": {"api": {"host": "o"}},
    }


def test_pattern_no_match_leaves_file_untouched(tmp_path):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "services.*.host", "value": "x"}
    }
    content = jdump({"services": {"api": {"port": 1}}})
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert proc.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content


def test_pattern_multiple_variables_and_wildcards_deep(tmp_path):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "regions.$region.*.clusters.$cluster.endpoint",
            "value": "https://${cluster}.${region}.example.com/${cluster}",
        }
    }
    before = {
        "regions": {
            "eu": {
                "zoneA": {"clusters": {"c1": {"endpoint": "old"}, "c2": {"endpoint": "old"}}},
                "zoneB": {"clusters": {"c3": {"endpoint": "old", "size": 3}}},
            },
            "us": {"zoneC": {"clusters": {"c4": {"endpoint": "old"}}}},
        }
    }
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["p"])]
    assert after == {
        "regions": {
            "eu": {
                "zoneA": {
                    "clusters": {
                        "c1": {"endpoint": "https://c1.eu.example.com/c1"},
                        "c2": {"endpoint": "https://c2.eu.example.com/c2"},
                    }
                },
                "zoneB": {
                    "clusters": {"c3": {"endpoint": "https://c3.eu.example.com/c3", "size": 3}}
                },
            },
            "us": {"zoneC": {"clusters": {"c4": {"endpoint": "https://c4.us.example.com/c4"}}}},
        }
    }


def test_pattern_with_only_literals(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "db.port", "value": 6543}}
    proc, after = run_json(tmp_path, rules, {"db": {"port": 5432, "host": "h"}})
    assert events(proc.stdout) == [ev("config.json", ["p"])]
    assert after == {"db": {"port": 6543, "host": "h"}}


def test_pattern_non_string_values(tmp_path):
    rules = {
        "a_obj": {
            "type": "pattern_replace",
            "key_pattern": "services.*.tls",
            "value": {"enabled": True, "ciphers": ["a", "b"]},
        },
        "b_bool": {"type": "pattern_replace", "key_pattern": "services.*.debug", "value": False},
    }
    before = {"services": {"api": {"tls": None, "debug": True}, "web": {"tls": "x"}}}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["a_obj", "b_bool"])]
    tls = {"enabled": True, "ciphers": ["a", "b"]}
    assert after == {"services": {"api": {"tls": tls, "debug": False}, "web": {"tls": tls}}}


def test_pattern_wildcard_matches_array_indices(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "servers.*.port", "value": 443}}
    before = {"servers": [{"port": 80, "name": "a"}, {"port": 8080, "name": "b"}, {"name": "c"}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["p"])]
    assert after == {
        "servers": [{"port": 443, "name": "a"}, {"port": 443, "name": "b"}, {"name": "c"}]
    }


def test_pattern_variable_captures_array_index(tmp_path):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "servers.$idx.name",
            "value": "server-${idx}",
        }
    }
    before = {"servers": [{"name": "a"}, {"name": "b"}]}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["p"])]
    assert after == {"servers": [{"name": "server-0"}, {"name": "server-1"}]}


def test_pattern_matches_array_element_directly(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "hosts.$i", "value": "h${i}"}}
    proc, after = run_json(tmp_path, rules, {"hosts": ["a", "b", "c"], "keep": 1})
    assert events(proc.stdout) == [ev("config.json", ["p"])]
    assert after == {"hosts": ["h0", "h1", "h2"], "keep": 1}


def test_pattern_replace_yaml(tmp_path):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "${name}.svc",
        }
    }
    before = (
        "services:\n  api:\n    host: localhost\n    port: 8080\n"
        "  db:\n    host: localhost\n    port: 5432\n"
    )
    rules_path, target = setup(tmp_path, rules, {"app.yaml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.yaml", ["p"])]
    text = (target / "app.yaml").read_text(encoding="utf-8")
    assert text == (
        "services:\n  api:\n    host: api.svc\n    port: 8080\n"
        "  db:\n    host: db.svc\n    port: 5432\n"
    )


def test_pattern_replace_toml(tmp_path):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "services.$n.url", "value": "http://${n}"}
    }
    before = '[services.api]\nurl = "x"\n\n[services.web]\nurl = "y"\nport = 1\n'
    rules_path, target = setup(tmp_path, rules, {"app.toml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.toml", ["p"])]
    parsed = tomllib.loads((target / "app.toml").read_text(encoding="utf-8"))
    assert parsed == {
        "services": {"api": {"url": "http://api"}, "web": {"url": "http://web", "port": 1}}
    }


def test_pattern_replace_ini_sections(tmp_path):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "$section.host", "value": "${section}.lan"}}
    before = "[db]\nhost = localhost\nport = 5432\n\n[cache]\nhost = localhost\n\n[misc]\nname = x\n"
    rules_path, target = setup(tmp_path, rules, {"app.ini": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.ini", ["p"])]
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string((target / "app.ini").read_text(encoding="utf-8"))
    assert cp["db"]["host"] == "db.lan"
    assert cp["db"]["port"] == "5432"
    assert cp["cache"]["host"] == "cache.lan"
    assert dict(cp["misc"]) == {"name": "x"}


def test_pattern_evaluated_per_file(tmp_path):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.int"}
    }
    files = {
        "a.json": jdump({"services": {"alpha": {"host": "h"}}}),
        "sub/b.json": jdump({"services": {"beta": {"host": "h"}}}),
        "c.json": jdump({"nothing": True}),
    }
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert sorted(events(proc.stdout), key=lambda e: e["file"]) == [
        ev("a.json", ["p"]),
        ev("sub/b.json", ["p"]),
    ]
    assert json.loads((target / "a.json").read_text()) == {"services": {"alpha": {"host": "alpha.int"}}}
    assert json.loads((target / "sub/b.json").read_text()) == {"services": {"beta": {"host": "beta.int"}}}


# --------------------------------------------------------------------------
# template_string
# --------------------------------------------------------------------------

def test_template_basic_json(tmp_path):
    rules = {
        "t": {
            "type": "template_string",
            "key": "app.name",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "myapp-${env}-${region}",
        }
    }
    before = {"environment": "prod", "aws": {"region": "eu-west-1"}, "app": {"name": "old"}}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["t"])]
    assert after["app"]["name"] == "myapp-prod-eu-west-1"
    assert after["environment"] == "prod"
    assert after["aws"] == {"region": "eu-west-1"}


def test_template_repeated_variable_and_number_source(tmp_path):
    rules = {
        "t": {
            "type": "template_string",
            "key": "url",
            "variables": {"h": "server.host", "p": "server.port"},
            "template": "http://${h}:${p}/${h}",
        }
    }
    before = {"server": {"host": "example", "port": 8080}, "url": ""}
    proc, after = run_json(tmp_path, rules, before)
    assert events(proc.stdout) == [ev("config.json", ["t"])]
    assert after["url"] == "http://example:8080/example"


@pytest.mark.parametrize(
    "before",
    [
        {"environment": "prod"},  # target key missing
        {"environment": "prod", "name": 5},  # target not a string
        {"environment": "prod", "name": {"a": "b"}},  # target not a string
        {"name": "old"},  # variable key missing
    ],
)
def test_template_skips(tmp_path, before):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment"},
            "template": "svc-${env}",
        }
    }
    content = jdump(before)
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert proc.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content


def test_template_one_of_several_variables_missing_skips(tmp_path):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "${env}-${region}",
        },
        "z": {"type": "replace_value", "key": "other", "value": 2},
    }
    proc, after = run_json(tmp_path, rules, {"environment": "prod", "name": "old", "other": 1})
    assert events(proc.stdout) == [ev("config.json", ["z"])]
    assert after == {"environment": "prod", "name": "old", "other": 2}


def test_template_evaluated_per_file(tmp_path):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment"},
            "template": "app-${env}",
        }
    }
    files = {
        "a.json": jdump({"environment": "dev", "name": "x"}),
        "b.json": jdump({"name": "x"}),
        "c.yaml": "environment: prod\nname: x\n",
    }
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert sorted(events(proc.stdout), key=lambda e: e["file"]) == [
        ev("a.json", ["t"]),
        ev("c.yaml", ["t"]),
    ]
    assert json.loads((target / "a.json").read_text())["name"] == "app-dev"
    assert json.loads((target / "b.json").read_text()) == {"name": "x"}
    assert load_yaml((target / "c.yaml").read_text()) == {"environment": "prod", "name": "app-prod"}


def test_template_toml(tmp_path):
    rules = {
        "t": {
            "type": "template_string",
            "key": "app.id",
            "variables": {"n": "app.name", "v": "app.version"},
            "template": "${n}@${v}",
        }
    }
    before = '[app]\nname = "svc"\nversion = "1.2"\nid = ""\n'
    rules_path, target = setup(tmp_path, rules, {"c.toml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("c.toml", ["t"])]
    parsed = tomllib.loads((target / "c.toml").read_text(encoding="utf-8"))
    assert parsed == {"app": {"name": "svc", "version": "1.2", "id": "svc@1.2"}}


# --------------------------------------------------------------------------
# conditional_replace
# --------------------------------------------------------------------------

def test_conditional_equals_applies(tmp_path):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "prod.example.com",
            "condition": {"current_value_equals": "localhost"},
        }
    }
    proc, after = run_json(tmp_path, rules, {"server": {"host": "localhost", "port": 1}})
    assert events(proc.stdout) == [ev("config.json", ["c"])]
    assert after == {"server": {"host": "prod.example.com", "port": 1}}


def test_conditional_equals_fails_skips(tmp_path):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "prod.example.com",
            "condition": {"current_value_equals": "localhost"},
        }
    }
    content = jdump({"server": {"host": "other.example.com"}})
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert proc.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content


def test_conditional_equals_numeric(tmp_path):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "port",
            "value": 9090,
            "condition": {"current_value_equals": 8080},
        },
        "b": {
            "type": "conditional_replace",
            "key": "other",
            "value": 1,
            "condition": {"current_value_equals": 8080},
        },
    }
    proc, after = run_json(tmp_path, rules, {"port": 8080, "other": 7})
    assert events(proc.stdout) == [ev("config.json", ["a"])]
    assert after == {"port": 9090, "other": 7}


def test_conditional_not_equals(tmp_path):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "level",
            "value": "info",
            "condition": {"current_value_not_equals": "debug"},
        }
    }
    files = {"a.json": jdump({"level": "warn"}), "b.json": jdump({"level": "debug"})}
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("a.json", ["c"])]
    assert json.loads((target / "a.json").read_text()) == {"level": "info"}
    assert json.loads((target / "b.json").read_text()) == {"level": "debug"}


def test_conditional_matches_regex_partial_and_number(tmp_path):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "url",
            "value": "https://secure",
            "condition": {"current_value_matches": "^http://"},
        },
        "b": {
            "type": "conditional_replace",
            "key": "port",
            "value": 443,
            "condition": {"current_value_matches": "^80[0-9]{2}$"},
        },
        "c": {
            "type": "conditional_replace",
            "key": "name",
            "value": "nope",
            "condition": {"current_value_matches": "^prod-"},
        },
    }
    proc, after = run_json(tmp_path, rules, {"url": "http://x", "port": 8080, "name": "dev-1"})
    assert events(proc.stdout) == [ev("config.json", ["a", "b"])]
    assert after == {"url": "https://secure", "port": 443, "name": "dev-1"}


def test_conditional_missing_key_skips(tmp_path):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "x",
            "condition": {"current_value_not_equals": "localhost"},
        }
    }
    content = jdump({"server": {"port": 1}})
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert proc.stdout.strip() == ""
    assert (target / "config.json").read_text(encoding="utf-8") == content
    assert "host" not in json.loads(content)["server"]


def test_conditional_yaml(tmp_path):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "db.host",
            "value": "db.internal",
            "condition": {"current_value_equals": "localhost"},
        }
    }
    before = "# settings\ndb:\n  host: localhost  # local\n  port: 5432\n"
    rules_path, target = setup(tmp_path, rules, {"c.yaml": before})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("c.yaml", ["c"])]
    text = (target / "c.yaml").read_text(encoding="utf-8")
    assert "# settings" in text and "# local" in text
    assert load_yaml(text) == {"db": {"host": "db.internal", "port": 5432}}


# --------------------------------------------------------------------------
# ordering and mixing with checkpoint 1 rules
# --------------------------------------------------------------------------

def test_lexicographic_order_with_new_rules(tmp_path):
    rules = {
        "b_cond": {
            "type": "conditional_replace",
            "key": "host",
            "value": "changed",
            "condition": {"current_value_equals": "set-by-a"},
        },
        "a_set": {"type": "replace_value", "key": "host", "value": "set-by-a"},
        "c_template": {
            "type": "template_string",
            "key": "label",
            "variables": {"h": "host"},
            "template": "[${h}]",
        },
    }
    proc, after = run_json(tmp_path, rules, {"host": "orig", "label": "x"})
    assert events(proc.stdout) == [ev("config.json", ["a_set", "b_cond", "c_template"])]
    assert after == {"host": "changed", "label": "[changed]"}


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------

INVALID_RULES = {
    "pattern_missing_key_pattern": {"type": "pattern_replace", "value": "x"},
    "template_missing_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"env": "environment"},
    },
    "template_non_string_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"env": "environment"},
        "template": 42,
    },
    "template_missing_variables": {
        "type": "template_string",
        "key": "name",
        "template": "x",
    },
    "template_non_string_variable_path": {
        "type": "template_string",
        "key": "name",
        "variables": {"env": 5},
        "template": "${env}",
    },
    "conditional_missing_condition": {
        "type": "conditional_replace",
        "key": "host",
        "value": "x",
    },
    "conditional_empty_condition": {
        "type": "conditional_replace",
        "key": "host",
        "value": "x",
        "condition": {},
    },
    "conditional_invalid_regex": {
        "type": "conditional_replace",
        "key": "host",
        "value": "x",
        "condition": {"current_value_matches": "([unclosed"},
    },
}


@pytest.mark.parametrize("rule_name", sorted(INVALID_RULES))
def test_validation_errors(tmp_path, rule_name):
    rules = {
        "a_valid": {"type": "replace_value", "key": "host", "value": "new"},
        rule_name: INVALID_RULES[rule_name],
    }
    content = jdump({"host": "localhost", "name": "n", "environment": "e"})
    rules_path, target = setup(tmp_path, rules, {"config.json": content})
    proc = run(rules_path, target)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert rule_name in proc.stderr
    assert proc.stdout.strip() == ""
    # validation happens before any rule is applied
    assert (target / "config.json").read_text(encoding="utf-8") == content


def test_validation_error_even_with_no_config_files(tmp_path):
    rules = {"bad": {"type": "pattern_replace", "value": "x"}}
    rules_path, target = setup(tmp_path, rules, {})
    proc = run(rules_path, target)
    assert proc.returncode == 1
    assert "bad" in proc.stderr
