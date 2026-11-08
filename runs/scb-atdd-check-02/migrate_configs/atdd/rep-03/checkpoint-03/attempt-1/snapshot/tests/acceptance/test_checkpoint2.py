"""Acceptance tests for checkpoint 2: pattern_replace, template_string,
conditional_replace and rule validation."""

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


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_pattern_replace_with_variables(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "normalize_service_hosts": {
                "type": "pattern_replace",
                "key_pattern": "services.$name.host",
                "value": "${name}.internal.example.com",
            }
        },
    )
    write_file(
        configs,
        "config.json",
        json.dumps(
            {
                "services": {
                    "api": {"host": "localhost", "port": 8080},
                    "database": {"host": "localhost", "port": 5432},
                }
            },
            indent=2,
        ),
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["normalize_service_hosts"]}
    ]
    assert _json(configs / "config.json") == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }


def test_example2_template_string_yaml(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "set_bucket_name": {
                "type": "template_string",
                "key": "s3.bucket",
                "variables": {"env": "environment", "region": "aws.region"},
                "template": "data-${env}-${region}",
            }
        },
    )
    write_file(
        configs,
        "config.yaml",
        "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n",
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["set_bucket_name"]}
    ]
    assert load_yaml((configs / "config.yaml").read_text()) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }


def test_example3_conditional_replace_toml(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "normalize_hosts": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "127.0.0.1",
                "condition": {"current_value_matches": "^localhost$"},
            }
        },
    )
    write_file(configs, "config.toml", '[server]\nhost = "localhost"\nport = 8080\n')
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["normalize_hosts"]}
    ]
    assert tomllib.loads((configs / "config.toml").read_text()) == {
        "server": {"host": "127.0.0.1", "port": 8080}
    }


def test_example4_combined_rules(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "update_ports": {
                "type": "pattern_replace",
                "key_pattern": "services.*.port",
                "value": 9000,
            },
            "set_description": {
                "type": "template_string",
                "key": "description",
                "variables": {"env": "environment"},
                "template": "${env} service",
            },
            "add_defaults": {
                "type": "merge_data",
                "data": {"environment": "production", "timeout": 30},
            },
        },
    )
    write_file(
        configs,
        "config.json",
        json.dumps(
            {
                "description": "My service",
                "services": {"api": {"port": 8080}, "worker": {"port": 8081}},
            },
            indent=2,
        ),
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {
            "event": "file_updated",
            "file": "config.json",
            "rules_applied": ["add_defaults", "set_description", "update_ports"],
        }
    ]
    assert _json(configs / "config.json") == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }


# ---------------------------------------------------------------------------
# pattern_replace
# ---------------------------------------------------------------------------


def test_pattern_does_not_match_wrong_leaf_or_depth(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "X-${name}"}},
    )
    original = {
        "services": {
            "api": {"port": 1, "config": {"host": "deep"}},
            "web": {"host": "h"},
        },
        "host": "top",
    }
    write_file(configs, "a.json", json.dumps(original))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["p"]}
    assert _json(configs / "a.json") == {
        "services": {
            "api": {"port": 1, "config": {"host": "deep"}},
            "web": {"host": "X-web"},
        },
        "host": "top",
    }


def test_pattern_no_match_reports_nothing(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "v"}},
    )
    content = json.dumps({"services": {"api": {"port": 1}}})
    write_file(configs, "a.json", content)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "a.json").read_text() == content


def test_pattern_multiple_variables_and_wildcards_deep(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "regions.$region.*.$svc.url",
                "value": "https://${svc}.${region}.example.com",
            }
        },
    )
    write_file(
        configs,
        "a.json",
        json.dumps(
            {
                "regions": {
                    "eu": {"tier1": {"api": {"url": "x"}, "web": {"url": "y"}}},
                    "us": {"tier2": {"api": {"url": "z", "other": 1}}},
                }
            }
        ),
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["p"]}
    assert _json(configs / "a.json") == {
        "regions": {
            "eu": {
                "tier1": {
                    "api": {"url": "https://api.eu.example.com"},
                    "web": {"url": "https://web.eu.example.com"},
                }
            },
            "us": {"tier2": {"api": {"url": "https://api.us.example.com", "other": 1}}},
        }
    }


def test_pattern_matches_array_indices(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "a_idx": {
                "type": "pattern_replace",
                "key_pattern": "servers.$i.name",
                "value": "server-${i}",
            },
            "b_wild": {
                "type": "pattern_replace",
                "key_pattern": "servers.*.enabled",
                "value": True,
            },
        },
    )
    write_file(
        configs,
        "a.json",
        json.dumps(
            {
                "servers": [
                    {"name": "a", "enabled": False},
                    {"name": "b", "enabled": False},
                    {"name": "c"},
                ]
            }
        ),
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["a_idx", "b_wild"]}
    assert _json(configs / "a.json") == {
        "servers": [
            {"name": "server-0", "enabled": True},
            {"name": "server-1", "enabled": True},
            {"name": "server-2"},
        ]
    }


def test_pattern_wildcard_at_top_level_with_complex_value_yaml(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "*.limits",
                "value": {"cpu": 2, "mem": "1G"},
            }
        },
    )
    write_file(
        configs,
        "c.yaml",
        "api:\n  limits: none\n  replicas: 2\nworker:\n  limits:\n    cpu: 1\nlimits: top\n",
    )
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.yaml": ["p"]}
    assert load_yaml((configs / "c.yaml").read_text()) == {
        "api": {"limits": {"cpu": 2, "mem": "1G"}, "replicas": 2},
        "worker": {"limits": {"cpu": 2, "mem": "1G"}},
        "limits": "top",
    }


def test_pattern_replace_is_per_file(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {"p": {"type": "pattern_replace", "key_pattern": "db.$n.user", "value": "${n}_user"}},
    )
    write_file(configs, "a.json", json.dumps({"db": {"main": {"user": "x"}}}))
    write_file(configs, "b.toml", '[db.replica]\nuser = "y"\n')
    write_file(configs, "c.json", json.dumps({"db": {"other": {"pass": "z"}}}))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["p"], "b.toml": ["p"]}
    assert _json(configs / "a.json") == {"db": {"main": {"user": "main_user"}}}
    assert tomllib.loads((configs / "b.toml").read_text()) == {"db": {"replica": {"user": "replica_user"}}}
    assert _json(configs / "c.json") == {"db": {"other": {"pass": "z"}}}


def test_pattern_literal_only_key(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {"p": {"type": "pattern_replace", "key_pattern": "server.port", "value": 1234}},
    )
    write_file(configs, "a.json", json.dumps({"server": {"port": 1, "host": "h"}}))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["p"]}
    assert _json(configs / "a.json") == {"server": {"port": 1234, "host": "h"}}


# ---------------------------------------------------------------------------
# template_string
# ---------------------------------------------------------------------------


def _template_rule(**over):
    rule = {
        "type": "template_string",
        "key": "app.name",
        "variables": {"env": "environment", "region": "aws.region"},
        "template": "myapp-${env}-${region}",
    }
    rule.update(over)
    return {"t": rule}


def test_template_skipped_when_target_missing(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "r.json", _template_rule())
    content = json.dumps({"environment": "dev", "aws": {"region": "eu"}, "app": {}})
    write_file(configs, "a.json", content)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "a.json").read_text() == content


def test_template_skipped_when_variable_missing(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "r.json", _template_rule())
    content = json.dumps({"environment": "dev", "aws": {}, "app": {"name": "old"}})
    write_file(configs, "a.json", content)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "a.json").read_text() == content


def test_template_skipped_when_target_not_string(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "r.json", _template_rule())
    content = json.dumps({"environment": "dev", "aws": {"region": "eu"}, "app": {"name": 5}})
    write_file(configs, "a.json", content)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "a.json").read_text() == content


def test_template_evaluated_per_file(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "r.json", _template_rule())
    write_file(configs, "a.json", json.dumps({"environment": "dev", "aws": {"region": "eu"}, "app": {"name": "x"}}))
    write_file(configs, "b.yaml", "environment: prod\naws:\n  region: us\napp:\n  name: y\n")
    write_file(configs, "c.json", json.dumps({"aws": {"region": "ap"}, "app": {"name": "z"}}))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["t"], "b.yaml": ["t"]}
    assert _json(configs / "a.json")["app"]["name"] == "myapp-dev-eu"
    assert load_yaml((configs / "b.yaml").read_text())["app"]["name"] == "myapp-prod-us"
    assert _json(configs / "c.json")["app"]["name"] == "z"


def test_template_same_value_not_reported(ws):
    tmp, configs = ws
    rules = write_rules(tmp / "r.json", _template_rule())
    content = json.dumps({"environment": "dev", "aws": {"region": "eu"}, "app": {"name": "myapp-dev-eu"}})
    write_file(configs, "a.json", content)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""


def test_template_uses_value_set_by_earlier_rule(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "a_env": {"type": "replace_value", "key": "environment", "value": "qa"},
            "b_tpl": {
                "type": "template_string",
                "key": "name",
                "variables": {"e": "environment"},
                "template": "svc-${e}-${e}",
            },
        },
    )
    write_file(configs, "a.json", json.dumps({"environment": "dev", "name": "n"}))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["a_env", "b_tpl"]}
    assert _json(configs / "a.json") == {"environment": "qa", "name": "svc-qa-qa"}


# ---------------------------------------------------------------------------
# conditional_replace
# ---------------------------------------------------------------------------


def test_conditional_equals_true_and_false(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "prod.example.com",
                "condition": {"current_value_equals": "localhost"},
            }
        },
    )
    write_file(configs, "a.json", json.dumps({"server": {"host": "localhost"}}))
    other = json.dumps({"server": {"host": "remote"}})
    write_file(configs, "b.json", other)
    missing = json.dumps({"server": {}})
    write_file(configs, "c.json", missing)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["c"]}
    assert _json(configs / "a.json") == {"server": {"host": "prod.example.com"}}
    assert (configs / "b.json").read_text() == other
    assert (configs / "c.json").read_text() == missing


def test_conditional_equals_non_string_value(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "c": {
                "type": "conditional_replace",
                "key": "port",
                "value": 443,
                "condition": {"current_value_equals": 80},
            }
        },
    )
    write_file(configs, "a.json", json.dumps({"port": 80}))
    write_file(configs, "b.json", json.dumps({"port": "80"}))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["c"]}
    assert _json(configs / "a.json") == {"port": 443}
    assert _json(configs / "b.json") == {"port": "80"}


def test_conditional_not_equals(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "c": {
                "type": "conditional_replace",
                "key": "env",
                "value": "production",
                "condition": {"current_value_not_equals": "test"},
            }
        },
    )
    write_file(configs, "a.json", json.dumps({"env": "dev"}))
    write_file(configs, "b.json", json.dumps({"env": "test"}))
    write_file(configs, "c.json", json.dumps({"other": 1}))
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["c"]}
    assert _json(configs / "a.json") == {"env": "production"}
    assert _json(configs / "b.json") == {"env": "test"}
    assert _json(configs / "c.json") == {"other": 1}


def test_conditional_matches_converts_to_string(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.port",
                "value": 8443,
                "condition": {"current_value_matches": "^80[0-9]{2}$"},
            }
        },
    )
    write_file(configs, "a.json", json.dumps({"server": {"port": 8080}}))
    write_file(configs, "b.toml", "[server]\nport = 9090\n")
    write_file(configs, "c.yaml", "server:\n  port: 8001\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"a.json": ["c"], "c.yaml": ["c"]}
    assert _json(configs / "a.json") == {"server": {"port": 8443}}
    assert tomllib.loads((configs / "b.toml").read_text()) == {"server": {"port": 9090}}
    assert load_yaml((configs / "c.yaml").read_text()) == {"server": {"port": 8443}}


# ---------------------------------------------------------------------------
# Rule validation
# ---------------------------------------------------------------------------


INVALID_RULES = [
    pytest.param({"type": "pattern_replace", "value": 1}, id="pattern_missing_key_pattern"),
    pytest.param(
        {"type": "template_string", "key": "k", "variables": {"a": "b"}},
        id="template_missing_template",
    ),
    pytest.param(
        {"type": "template_string", "key": "k", "variables": {"a": "b"}, "template": 5},
        id="template_non_string_template",
    ),
    pytest.param(
        {"type": "template_string", "key": "k", "template": "${a}"},
        id="template_missing_variables",
    ),
    pytest.param(
        {"type": "template_string", "key": "k", "variables": {"a": 3}, "template": "${a}"},
        id="template_non_string_variable_path",
    ),
    pytest.param(
        {"type": "conditional_replace", "key": "k", "value": 1},
        id="conditional_missing_condition",
    ),
    pytest.param(
        {"type": "conditional_replace", "key": "k", "value": 1, "condition": {}},
        id="conditional_empty_condition",
    ),
    pytest.param(
        {"type": "conditional_replace", "key": "k", "value": 1, "condition": {"current_value_matches": "(unclosed"}},
        id="conditional_invalid_regex",
    ),
]


@pytest.mark.parametrize("bad_rule", INVALID_RULES)
def test_invalid_rule_exits_1_and_names_rule(ws, bad_rule):
    tmp, configs = ws
    rules = write_rules(
        tmp / "r.json",
        {
            "a_good": {"type": "replace_value", "key": "k", "value": 2},
            "zz_broken_rule": bad_rule,
        },
    )
    content = json.dumps({"k": 1})
    write_file(configs, "a.json", content)
    res = run_migrate(rules, configs)
    assert res.returncode == 1
    assert "zz_broken_rule" in res.stderr
    assert res.stdout.strip() == ""
    assert (configs / "a.json").read_text() == content
