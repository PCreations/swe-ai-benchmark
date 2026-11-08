import json
import tomllib

import pytest

from conftest import load_yaml


def read(p):
    return p.read_text(encoding="utf-8")


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


# ---------------------------------------------------------------- spec examples


def test_cp2_example1_pattern_replace_with_variable(setup, run):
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
    r, c = setup(rules, {"config.json": jdump(before)})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["normalize_service_hosts"]}
    ]


def test_cp2_example2_template_string_yaml(setup, run):
    rules = {
        "set_bucket_name": {
            "type": "template_string",
            "key": "s3.bucket",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "data-${env}-${region}",
        }
    }
    before = "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n"
    r, c = setup(rules, {"config.yaml": before})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "config.yaml")) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["set_bucket_name"]}
    ]


def test_cp2_example3_conditional_matches_toml(setup, run):
    rules = {
        "normalize_hosts": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "127.0.0.1",
            "condition": {"current_value_matches": "^localhost$"},
        }
    }
    r, c = setup(rules, {"config.toml": '[server]\nhost = "localhost"\nport = 8080\n'})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    text = read(c / "config.toml")
    assert tomllib.loads(text) == {"server": {"host": "127.0.0.1", "port": 8080}}
    assert text.strip() == '[server]\nhost = "127.0.0.1"\nport = 8080'
    assert res.events == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["normalize_hosts"]}
    ]


def test_cp2_example4_combined_rules(setup, run):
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
    r, c = setup(rules, {"config.json": jdump(before)})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "config.json")) == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }
    assert res.events == [
        {
            "event": "file_updated",
            "file": "config.json",
            "rules_applied": ["add_defaults", "set_description", "update_ports"],
        }
    ]


# ---------------------------------------------------------------- pattern_replace


def test_pattern_does_not_match_wrong_leaf_or_deeper_paths(setup, run):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "${name}.svc",
        }
    }
    before = {
        "services": {
            "api": {"host": "h", "port": 1, "config": {"host": "deep"}},
            "plain": "scalar",
        },
        "other": {"api": {"host": "untouched"}},
    }
    r, c = setup(rules, {"f.json": jdump(before)})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {
        "services": {
            "api": {"host": "api.svc", "port": 1, "config": {"host": "deep"}},
            "plain": "scalar",
        },
        "other": {"api": {"host": "untouched"}},
    }
    assert res.events == [{"event": "file_updated", "file": "f.json", "rules_applied": ["p"]}]


def test_pattern_no_match_no_output(setup, run):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "services.*.host", "value": "x"}}
    content = jdump({"services": {"api": {"port": 1}}})
    r, c = setup(rules, {"f.json": content})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert read(c / "f.json") == content


def test_pattern_multiple_variables_deep(setup, run):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "regions.$region.clusters.$cluster.endpoint",
            "value": "https://${cluster}.${region}.example.com",
        }
    }
    before = {
        "regions": {
            "eu": {"clusters": {"c1": {"endpoint": "old"}, "c2": {"endpoint": "old"}}},
            "us": {"clusters": {"c3": {"endpoint": "old", "size": 3}}},
        }
    }
    r, c = setup(rules, {"f.yaml": "x: 1\n", "g.json": jdump(before)})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "g.json")) == {
        "regions": {
            "eu": {
                "clusters": {
                    "c1": {"endpoint": "https://c1.eu.example.com"},
                    "c2": {"endpoint": "https://c2.eu.example.com"},
                }
            },
            "us": {"clusters": {"c3": {"endpoint": "https://c3.us.example.com", "size": 3}}},
        }
    }
    assert read(c / "f.yaml") == "x: 1\n"
    assert res.events == [{"event": "file_updated", "file": "g.json", "rules_applied": ["p"]}]


def test_pattern_matches_array_indices(setup, run):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "servers.$i.name",
            "value": "server-${i}",
        },
        "q": {"type": "pattern_replace", "key_pattern": "servers.*.port", "value": 443},
    }
    before = {"servers": [{"name": "a", "port": 80}, {"name": "b", "port": 81}]}
    r, c = setup(rules, {"f.json": jdump(before)})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {
        "servers": [{"name": "server-0", "port": 443}, {"name": "server-1", "port": 443}]
    }
    assert res.events == [{"event": "file_updated", "file": "f.json", "rules_applied": ["p", "q"]}]


def test_pattern_literal_only(setup, run):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "a.b", "value": "new"}}
    r, c = setup(rules, {"f.json": jdump({"a": {"b": "old", "c": "old"}})})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {"a": {"b": "new", "c": "old"}}
    assert res.events == [{"event": "file_updated", "file": "f.json", "rules_applied": ["p"]}]


def test_pattern_per_file_captures(setup, run):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "$svc.host", "value": "${svc}.local"}
    }
    r, c = setup(
        rules,
        {
            "a.json": jdump({"alpha": {"host": "x"}}),
            "b.yaml": "beta:\n  host: y\n",
            "c.toml": '[gamma]\nhost = "z"\n',
        },
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "a.json")) == {"alpha": {"host": "alpha.local"}}
    assert load_yaml(read(c / "b.yaml")) == {"beta": {"host": "beta.local"}}
    assert tomllib.loads(read(c / "c.toml")) == {"gamma": {"host": "gamma.local"}}
    assert res.events == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["p"]},
        {"event": "file_updated", "file": "b.yaml", "rules_applied": ["p"]},
        {"event": "file_updated", "file": "c.toml", "rules_applied": ["p"]},
    ]


# ---------------------------------------------------------------- template_string


def test_template_skips_when_target_missing(setup, run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment"},
            "template": "app-${env}",
        }
    }
    content = jdump({"environment": "prod"})
    r, c = setup(rules, {"f.json": content})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert read(c / "f.json") == content


def test_template_skips_when_variable_missing(setup, run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment", "r": "aws.region"},
            "template": "app-${env}-${r}",
        }
    }
    content = jdump({"environment": "prod", "name": "old", "aws": {}})
    r, c = setup(rules, {"f.json": content})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert read(c / "f.json") == content


def test_template_skips_when_target_not_string(setup, run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment"},
            "template": "app-${env}",
        }
    }
    content = jdump({"environment": "prod", "name": 5})
    r, c = setup(rules, {"f.json": content})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert read(c / "f.json") == content


def test_template_evaluated_per_file(setup, run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "env"},
            "template": "svc-${env}",
        }
    }
    r, c = setup(
        rules,
        {
            "a.json": jdump({"env": "dev", "name": "x"}),
            "b.json": jdump({"env": "prod", "name": "y"}),
            "c.json": jdump({"name": "z"}),
        },
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "a.json")) == {"env": "dev", "name": "svc-dev"}
    assert json.loads(read(c / "b.json")) == {"env": "prod", "name": "svc-prod"}
    assert json.loads(read(c / "c.json")) == {"name": "z"}
    assert res.events == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["t"]},
        {"event": "file_updated", "file": "b.json", "rules_applied": ["t"]},
    ]


def test_template_in_ini(setup, run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "app.url",
            "variables": {"h": "server.host"},
            "template": "http://${h}/",
        }
    }
    r, c = setup(rules, {"s.ini": "[server]\nhost = example\n\n[app]\nurl = old\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    import configparser

    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(read(c / "s.ini"))
    assert dict(cp["app"]) == {"url": "http://example/"}
    assert dict(cp["server"]) == {"host": "example"}
    assert res.events == [{"event": "file_updated", "file": "s.ini", "rules_applied": ["t"]}]


# ---------------------------------------------------------------- conditional_replace


def test_conditional_equals(setup, run):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "prod.example.com",
            "condition": {"current_value_equals": "localhost"},
        }
    }
    r, c = setup(
        rules,
        {
            "match.json": jdump({"server": {"host": "localhost"}}),
            "nomatch.json": jdump({"server": {"host": "other"}}),
            "missing.json": jdump({"server": {}}),
        },
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "match.json")) == {"server": {"host": "prod.example.com"}}
    assert json.loads(read(c / "nomatch.json")) == {"server": {"host": "other"}}
    assert json.loads(read(c / "missing.json")) == {"server": {}}
    assert res.events == [{"event": "file_updated", "file": "match.json", "rules_applied": ["a"]}]


def test_conditional_equals_non_string(setup, run):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "port",
            "value": 9000,
            "condition": {"current_value_equals": 8080},
        }
    }
    r, c = setup(
        rules,
        {"a.json": jdump({"port": 8080}), "b.json": jdump({"port": "8080"})},
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "a.json")) == {"port": 9000}
    assert json.loads(read(c / "b.json")) == {"port": "8080"}
    assert res.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["a"]}]


def test_conditional_not_equals(setup, run):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "mode",
            "value": "strict",
            "condition": {"current_value_not_equals": "strict"},
        }
    }
    r, c = setup(
        rules,
        {
            "a.json": jdump({"mode": "lax"}),
            "b.json": jdump({"mode": "strict"}),
            "c.json": jdump({"other": 1}),
        },
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "a.json")) == {"mode": "strict"}
    assert json.loads(read(c / "b.json")) == {"mode": "strict"}
    assert json.loads(read(c / "c.json")) == {"other": 1}
    assert res.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["a"]}]


def test_conditional_matches_converts_to_string(setup, run):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "port",
            "value": 443,
            "condition": {"current_value_matches": "^80[0-9]+$"},
        }
    }
    r, c = setup(
        rules,
        {"a.json": jdump({"port": 8080}), "b.json": jdump({"port": 9090})},
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "a.json")) == {"port": 443}
    assert json.loads(read(c / "b.json")) == {"port": 9090}
    assert res.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["a"]}]


def test_conditional_matches_partial_regex_search(setup, run):
    rules = {
        "a": {
            "type": "conditional_replace",
            "key": "url",
            "value": "https://secure",
            "condition": {"current_value_matches": "^http://"},
        }
    }
    r, c = setup(
        rules,
        {"a.yaml": "url: http://insecure\n", "b.yaml": "url: https://ok\n"},
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "a.yaml")) == {"url": "https://secure"}
    assert read(c / "b.yaml") == "url: https://ok\n"
    assert res.events == [{"event": "file_updated", "file": "a.yaml", "rules_applied": ["a"]}]


# ---------------------------------------------------------------- ordering with new + old rules


def test_new_and_old_rules_lexicographic_order(setup, run):
    rules = {
        "c_cond": {
            "type": "conditional_replace",
            "key": "db.host",
            "value": "final",
            "condition": {"current_value_equals": "renamed"},
        },
        "a_replace": {"type": "replace_value", "key": "db.hostname", "value": "renamed"},
        "b_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    r, c = setup(rules, {"f.json": jdump({"db": {"hostname": "x"}})})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {"db": {"host": "final"}}
    assert res.events == [
        {"event": "file_updated", "file": "f.json", "rules_applied": ["a_replace", "b_rename", "c_cond"]}
    ]


# ---------------------------------------------------------------- validation


INVALID_RULES = {
    "pattern_missing_key_pattern": {"type": "pattern_replace", "value": "x"},
    "template_missing_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"e": "env"},
    },
    "template_non_string_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"e": "env"},
        "template": 5,
    },
    "template_missing_variables": {
        "type": "template_string",
        "key": "name",
        "template": "x-${e}",
    },
    "template_non_string_variable_path": {
        "type": "template_string",
        "key": "name",
        "variables": {"e": 5},
        "template": "x-${e}",
    },
    "cond_missing_condition": {"type": "conditional_replace", "key": "name", "value": "v"},
    "cond_empty_condition": {
        "type": "conditional_replace",
        "key": "name",
        "value": "v",
        "condition": {},
    },
    "cond_bad_regex": {
        "type": "conditional_replace",
        "key": "name",
        "value": "v",
        "condition": {"current_value_matches": "([unclosed"},
    },
}


@pytest.mark.parametrize("rule_name", sorted(INVALID_RULES))
def test_invalid_rule_fails_validation(setup, run, rule_name):
    rules = {
        "a_valid": {"type": "replace_value", "key": "name", "value": "changed"},
        rule_name: INVALID_RULES[rule_name],
    }
    content = jdump({"name": "old", "env": "dev"})
    r, c = setup(rules, {"f.json": content})
    res = run(r, c)
    assert res.returncode == 1
    assert res.stderr.strip() != ""
    assert rule_name in res.stderr
    assert res.stdout == ""
    assert read(c / "f.json") == content
