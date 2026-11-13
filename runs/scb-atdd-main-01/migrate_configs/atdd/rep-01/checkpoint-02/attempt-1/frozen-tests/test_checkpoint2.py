import json
import tomllib

import pytest

from conftest import events, run_migrate


def yaml_load(text):
    mod = pytest.importorskip("yaml")
    return mod.safe_load(text)


def by_file(evts):
    return {e["file"]: e for e in evts}


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_cp2_example1_pattern_with_variables(setup):
    rules = {
        "normalize_service_hosts": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "${name}.internal.example.com",
        }
    }
    src = json.dumps(
        {
            "services": {
                "api": {"host": "localhost", "port": 8080},
                "database": {"host": "localhost", "port": 5432},
            }
        },
        indent=2,
    )
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["normalize_service_hosts"]}
    ]


def test_cp2_example2_template_string_yaml(setup):
    rules = {
        "set_bucket_name": {
            "type": "template_string",
            "key": "s3.bucket",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "data-${env}-${region}",
        }
    }
    src = "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n"
    rules_path, target = setup(rules, {"config.yaml": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "config.yaml").read_text()) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["set_bucket_name"]}
    ]


def test_cp2_example3_conditional_matches_toml(setup):
    rules = {
        "normalize_hosts": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "127.0.0.1",
            "condition": {"current_value_matches": "^localhost$"},
        }
    }
    src = '[server]\nhost = "localhost"\nport = 8080\n'
    rules_path, target = setup(rules, {"config.toml": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "config.toml").read_text()) == {
        "server": {"host": "127.0.0.1", "port": 8080}
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["normalize_hosts"]}
    ]


def test_cp2_example4_combined(setup):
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
    src = json.dumps(
        {"description": "My service", "services": {"api": {"port": 8080}, "worker": {"port": 8081}}},
        indent=2,
    )
    rules_path, target = setup(rules, {"config.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "config.json").read_text()) == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }
    assert events(r.stdout) == [
        {
            "event": "file_updated",
            "file": "config.json",
            "rules_applied": ["add_defaults", "set_description", "update_ports"],
        }
    ]


# ---------------------------------------------------------------------------
# pattern_replace
# ---------------------------------------------------------------------------

def test_pattern_does_not_match_other_leaf_or_deeper_paths(setup):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "X-${name}"}
    }
    data = {
        "services": {
            "api": {"host": "h", "port": 1, "config": {"host": "deep"}},
            "nohost": {"port": 2},
        },
        "host": "top",
    }
    rules_path, target = setup(rules, {"c.json": json.dumps(data)})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {
        "services": {
            "api": {"host": "X-api", "port": 1, "config": {"host": "deep"}},
            "nohost": {"port": 2},
        },
        "host": "top",
    }


def test_pattern_no_match_no_output(setup):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "services.*.host", "value": "x"}}
    src = json.dumps({"services": {"api": {"port": 1}}}, indent=2)
    rules_path, target = setup(rules, {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src


def test_pattern_multiple_variables_deep(setup):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "regions.$region.clusters.$cluster.endpoint",
            "value": "${cluster}.${region}.example.com",
        }
    }
    data = {
        "regions": {
            "eu": {"clusters": {"a": {"endpoint": "old"}, "b": {"endpoint": "old"}}},
            "us": {"clusters": {"c": {"endpoint": "old", "size": 3}}},
        }
    }
    rules_path, target = setup(rules, {"c.json": json.dumps(data)})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {
        "regions": {
            "eu": {
                "clusters": {
                    "a": {"endpoint": "a.eu.example.com"},
                    "b": {"endpoint": "b.eu.example.com"},
                }
            },
            "us": {"clusters": {"c": {"endpoint": "c.us.example.com", "size": 3}}},
        }
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]


def test_pattern_mixed_wildcard_and_variable(setup):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "*.$svc.url",
            "value": "https://${svc}",
        }
    }
    data = {"group1": {"a": {"url": "x"}}, "group2": {"b": {"url": "y"}, "c": {"other": 1}}}
    rules_path, target = setup(rules, {"c.json": json.dumps(data)})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {
        "group1": {"a": {"url": "https://a"}},
        "group2": {"b": {"url": "https://b"}, "c": {"other": 1}},
    }


def test_pattern_wildcard_matches_array_indices(setup):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "servers.*.port", "value": 443}}
    data = {"servers": [{"name": "a", "port": 80}, {"name": "b", "port": 8080}, {"name": "c"}]}
    rules_path, target = setup(rules, {"c.json": json.dumps(data)})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {
        "servers": [{"name": "a", "port": 443}, {"name": "b", "port": 443}, {"name": "c"}]
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]


def test_pattern_variable_captures_array_index(setup):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "nodes.$i.id", "value": "node-${i}"}
    }
    data = {"nodes": [{"id": "x"}, {"id": "y"}]}
    rules_path, target = setup(rules, {"c.json": json.dumps(data)})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {
        "nodes": [{"id": "node-0"}, {"id": "node-1"}]
    }


def test_pattern_replace_yaml_and_per_file_captures(setup):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.svc"}
    }
    rules_path, target = setup(
        rules,
        {
            "a.yaml": "services:\n  alpha:\n    host: old\n",
            "b.json": json.dumps({"services": {"beta": {"host": "old"}}}),
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "a.yaml").read_text()) == {"services": {"alpha": {"host": "alpha.svc"}}}
    assert json.loads((target / "b.json").read_text()) == {"services": {"beta": {"host": "beta.svc"}}}
    assert by_file(events(r.stdout)) == {
        "a.yaml": {"event": "file_updated", "file": "a.yaml", "rules_applied": ["p"]},
        "b.json": {"event": "file_updated", "file": "b.json", "rules_applied": ["p"]},
    }


def test_pattern_literal_only(setup):
    rules = {"p": {"type": "pattern_replace", "key_pattern": "server.port", "value": 1234}}
    rules_path, target = setup(rules, {"c.toml": "[server]\nport = 80\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "c.toml").read_text()) == {"server": {"port": 1234}}


# ---------------------------------------------------------------------------
# template_string
# ---------------------------------------------------------------------------

def test_template_skips_when_target_missing(setup):
    rules = {
        "t": {"type": "template_string", "key": "app.name", "variables": {"e": "env"}, "template": "x-${e}"}
    }
    src = json.dumps({"env": "prod", "app": {}}, indent=2)
    rules_path, target = setup(rules, {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src


def test_template_skips_when_variable_missing(setup):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"e": "env", "r": "aws.region"},
            "template": "${e}-${r}",
        }
    }
    src = json.dumps({"env": "prod", "name": "old"}, indent=2)
    rules_path, target = setup(rules, {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src


def test_template_skips_when_target_not_string(setup):
    rules = {
        "t": {"type": "template_string", "key": "port", "variables": {"e": "env"}, "template": "${e}"}
    }
    src = json.dumps({"env": "prod", "port": 8080}, indent=2)
    rules_path, target = setup(rules, {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src


def test_template_per_file_values(setup):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"e": "env"},
            "template": "svc-${e}",
        }
    }
    rules_path, target = setup(
        rules,
        {
            "a.json": json.dumps({"env": "dev", "name": "x"}),
            "b.toml": 'env = "prod"\nname = "y"\n',
            "c.json": json.dumps({"name": "z"}),
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"env": "dev", "name": "svc-dev"}
    assert tomllib.loads((target / "b.toml").read_text()) == {"env": "prod", "name": "svc-prod"}
    assert json.loads((target / "c.json").read_text()) == {"name": "z"}
    assert sorted(e["file"] for e in events(r.stdout)) == ["a.json", "b.toml"]


def test_template_variable_can_reference_target_key(setup):
    rules = {
        "t": {"type": "template_string", "key": "name", "variables": {"n": "name"}, "template": "pre-${n}"}
    }
    rules_path, target = setup(rules, {"c.json": json.dumps({"name": "app"})})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {"name": "pre-app"}


# ---------------------------------------------------------------------------
# conditional_replace
# ---------------------------------------------------------------------------

def _cond(cond, value="new"):
    return {"c": {"type": "conditional_replace", "key": "server.host", "value": value, "condition": cond}}


def test_conditional_equals_applies(setup):
    rules_path, target = setup(
        _cond({"current_value_equals": "localhost"}, "prod.example.com"),
        {"c.json": json.dumps({"server": {"host": "localhost"}})},
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {"server": {"host": "prod.example.com"}}
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.json", "rules_applied": ["c"]}]


def test_conditional_equals_fails_skips(setup):
    src = json.dumps({"server": {"host": "other"}}, indent=2)
    rules_path, target = setup(_cond({"current_value_equals": "localhost"}), {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src


def test_conditional_equals_is_exact_type(setup):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "port",
            "value": 9000,
            "condition": {"current_value_equals": 8080},
        }
    }
    rules_path, target = setup(
        rules,
        {"a.json": json.dumps({"port": 8080}), "b.json": json.dumps({"port": "8080"})},
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"port": 9000}
    assert json.loads((target / "b.json").read_text()) == {"port": "8080"}
    assert events(r.stdout) == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c"]}]


def test_conditional_not_equals(setup):
    rules_path, target = setup(
        _cond({"current_value_not_equals": "keep"}),
        {
            "a.json": json.dumps({"server": {"host": "change-me"}}),
            "b.json": json.dumps({"server": {"host": "keep"}}),
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"server": {"host": "new"}}
    assert json.loads((target / "b.json").read_text()) == {"server": {"host": "keep"}}
    assert events(r.stdout) == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c"]}]


def test_conditional_missing_key_skips(setup):
    src = json.dumps({"server": {"port": 1}}, indent=2)
    rules_path, target = setup(_cond({"current_value_not_equals": "x"}), {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src


def test_conditional_matches_regex_partial_and_fail(setup):
    rules_path, target = setup(
        _cond({"current_value_matches": "^(localhost|127\\.0\\.0\\.1)$"}),
        {
            "a.json": json.dumps({"server": {"host": "127.0.0.1"}}),
            "b.json": json.dumps({"server": {"host": "example.com"}}),
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"server": {"host": "new"}}
    assert json.loads((target / "b.json").read_text()) == {"server": {"host": "example.com"}}
    assert events(r.stdout) == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c"]}]


def test_conditional_matches_converts_number_to_string(setup):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "port",
            "value": 443,
            "condition": {"current_value_matches": "^80[0-9]{2}$"},
        }
    }
    rules_path, target = setup(
        rules, {"a.json": json.dumps({"port": 8080}), "b.json": json.dumps({"port": 9090})}
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"port": 443}
    assert json.loads((target / "b.json").read_text()) == {"port": 9090}


# ---------------------------------------------------------------------------
# Ordering with checkpoint 1 rules
# ---------------------------------------------------------------------------

def test_new_rules_follow_lexicographic_order(setup):
    rules = {
        "b_cond": {
            "type": "conditional_replace",
            "key": "host",
            "value": "final",
            "condition": {"current_value_equals": "middle"},
        },
        "a_replace": {"type": "replace_value", "key": "host", "value": "middle"},
    }
    rules_path, target = setup(rules, {"c.json": json.dumps({"host": "start"})})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {"host": "final"}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "c.json", "rules_applied": ["a_replace", "b_cond"]}
    ]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

INVALID_RULES = {
    "pattern_missing_key_pattern": {"type": "pattern_replace", "value": "x"},
    "template_missing_template": {"type": "template_string", "key": "name", "variables": {"e": "env"}},
    "template_non_string_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"e": "env"},
        "template": 5,
    },
    "template_non_string_variable": {
        "type": "template_string",
        "key": "name",
        "variables": {"e": 5},
        "template": "${e}",
    },
    "cond_missing_condition": {"type": "conditional_replace", "key": "name", "value": "x"},
    "cond_empty_condition": {"type": "conditional_replace", "key": "name", "value": "x", "condition": {}},
    "cond_bad_regex": {
        "type": "conditional_replace",
        "key": "name",
        "value": "x",
        "condition": {"current_value_matches": "([unclosed"},
    },
}


@pytest.mark.parametrize("bad_name", sorted(INVALID_RULES))
def test_invalid_rule_exits_1_names_rule(setup, bad_name):
    rules = {
        "a_valid": {"type": "replace_value", "key": "name", "value": "changed"},
        bad_name: INVALID_RULES[bad_name],
    }
    src = json.dumps({"name": "orig", "env": "dev"}, indent=2)
    rules_path, target = setup(rules, {"c.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    assert bad_name in r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src
