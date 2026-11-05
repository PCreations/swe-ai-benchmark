"""Acceptance tests for checkpoint 2: pattern_replace, template_string,
conditional_replace and rule validation."""

import json

import pytest

from conftest import load_toml, load_yaml


def _event(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def _sorted_events(events):
    return sorted(events, key=lambda e: e["file"])


def _write_json(workspace, rel, obj):
    workspace.write(rel, json.dumps(obj, indent=2) + "\n")


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_pattern_replace_with_variables(workspace):
    workspace.write_rules(
        {
            "normalize_service_hosts": {
                "type": "pattern_replace",
                "key_pattern": "services.$name.host",
                "value": "${name}.internal.example.com",
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {
            "services": {
                "api": {"host": "localhost", "port": 8080},
                "database": {"host": "localhost", "port": 5432},
            }
        },
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["normalize_service_hosts"])]
    assert json.loads(workspace.read("config.json")) == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }


def test_example2_template_string_yaml(workspace):
    workspace.write_rules(
        {
            "set_bucket_name": {
                "type": "template_string",
                "key": "s3.bucket",
                "variables": {"env": "environment", "region": "aws.region"},
                "template": "data-${env}-${region}",
            }
        }
    )
    workspace.write(
        "config.yaml",
        "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n",
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.yaml", ["set_bucket_name"])]
    assert load_yaml(workspace.read("config.yaml")) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }


def test_example3_conditional_replace_regex_toml(workspace):
    workspace.write_rules(
        {
            "normalize_hosts": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "127.0.0.1",
                "condition": {"current_value_matches": "^localhost$"},
            }
        }
    )
    workspace.write("config.toml", '[server]\nhost = "localhost"\nport = 8080\n')
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.toml", ["normalize_hosts"])]
    assert workspace.read("config.toml").strip() == '[server]\nhost = "127.0.0.1"\nport = 8080'
    assert load_toml(workspace.read("config.toml")) == {"server": {"host": "127.0.0.1", "port": 8080}}


def test_example4_combined_rules(workspace):
    workspace.write_rules(
        {
            "update_ports": {"type": "pattern_replace", "key_pattern": "services.*.port", "value": 9000},
            "set_description": {
                "type": "template_string",
                "key": "description",
                "variables": {"env": "environment"},
                "template": "${env} service",
            },
            "add_defaults": {"type": "merge_data", "data": {"environment": "production", "timeout": 30}},
        }
    )
    _write_json(
        workspace,
        "config.json",
        {"description": "My service", "services": {"api": {"port": 8080}, "worker": {"port": 8081}}},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["add_defaults", "set_description", "update_ports"])]
    assert json.loads(workspace.read("config.json")) == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }


# ---------------------------------------------------------------------------
# pattern_replace
# ---------------------------------------------------------------------------


def test_pattern_does_not_match_different_leaf_or_depth(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "X-${name}"}}
    )
    original = {
        "services": {
            "api": {"port": 1, "config": {"host": "deep"}},
        },
        "host": "top",
    }
    _write_json(workspace, "a.json", original)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert json.loads(workspace.read("a.json")) == original


def test_pattern_only_replaces_matching_keys(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.svc"}}
    )
    _write_json(
        workspace,
        "a.json",
        {"services": {"api": {"host": "h", "port": 1}, "cache": {"port": 2}}, "other": {"x": {"host": "keep"}}},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]
    assert json.loads(workspace.read("a.json")) == {
        "services": {"api": {"host": "api.svc", "port": 1}, "cache": {"port": 2}},
        "other": {"x": {"host": "keep"}},
    }


def test_pattern_multiple_variables_deep(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "pattern_replace",
                "key_pattern": "regions.$region.clusters.$cluster.endpoint",
                "value": "https://${cluster}.${region}.example.com",
            }
        }
    )
    _write_json(
        workspace,
        "a.json",
        {
            "regions": {
                "eu": {"clusters": {"c1": {"endpoint": "old"}, "c2": {"endpoint": "old"}}},
                "us": {"clusters": {"main": {"endpoint": "old", "size": 3}}},
            }
        },
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]
    assert json.loads(workspace.read("a.json")) == {
        "regions": {
            "eu": {
                "clusters": {
                    "c1": {"endpoint": "https://c1.eu.example.com"},
                    "c2": {"endpoint": "https://c2.eu.example.com"},
                }
            },
            "us": {"clusters": {"main": {"endpoint": "https://main.us.example.com", "size": 3}}},
        }
    }


def test_pattern_wildcard_mixed_with_variable(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "*.$svc.url", "value": "http://${svc}"}}
    )
    _write_json(
        workspace,
        "a.json",
        {"prod": {"api": {"url": "a"}}, "dev": {"web": {"url": "b"}}, "url": "top"},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]
    assert json.loads(workspace.read("a.json")) == {
        "prod": {"api": {"url": "http://api"}},
        "dev": {"web": {"url": "http://web"}},
        "url": "top",
    }


def test_pattern_literal_only_behaves_like_exact_key(workspace):
    workspace.write_rules({"r": {"type": "pattern_replace", "key_pattern": "server.port", "value": 1234}})
    _write_json(workspace, "a.json", {"server": {"port": 80, "host": "h"}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]
    assert json.loads(workspace.read("a.json")) == {"server": {"port": 1234, "host": "h"}}


def test_pattern_variable_matches_array_indices(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers.$i.name", "value": "server-${i}"}}
    )
    _write_json(workspace, "a.json", {"servers": [{"name": "a", "ip": "1"}, {"name": "b", "ip": "2"}]})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]
    assert json.loads(workspace.read("a.json")) == {
        "servers": [{"name": "server-0", "ip": "1"}, {"name": "server-1", "ip": "2"}]
    }


def test_pattern_wildcard_matches_array_indices(workspace):
    workspace.write_rules({"r": {"type": "pattern_replace", "key_pattern": "ports.*", "value": 0}})
    _write_json(workspace, "a.json", {"ports": [80, 443, 8080], "other": 1})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]
    assert json.loads(workspace.read("a.json")) == {"ports": [0, 0, 0], "other": 1}


def test_pattern_replace_yaml_array_of_services(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "apps.$idx.env", "value": "prod-${idx}"}}
    )
    workspace.write("deploy.yaml", "apps:\n  - name: one\n    env: dev\n  - name: two\n    env: dev\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("deploy.yaml", ["r"])]
    assert load_yaml(workspace.read("deploy.yaml")) == {
        "apps": [{"name": "one", "env": "prod-0"}, {"name": "two", "env": "prod-1"}]
    }


def test_pattern_replace_no_match_not_reported(workspace):
    workspace.write_rules(
        {
            "a_hit": {"type": "replace_value", "key": "x", "value": 2},
            "b_miss": {"type": "pattern_replace", "key_pattern": "services.$n.host", "value": "v"},
        }
    )
    _write_json(workspace, "a.json", {"x": 1})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["a_hit"])]


def test_pattern_variables_per_file_no_state_carried(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.local"}}
    )
    _write_json(workspace, "a.json", {"services": {"alpha": {"host": "x"}}})
    workspace.write("b.yaml", "services:\n  beta:\n    host: y\n")
    workspace.write("c.toml", '[services.gamma]\nhost = "z"\n')
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [
        _event("a.json", ["r"]),
        _event("b.yaml", ["r"]),
        _event("c.toml", ["r"]),
    ]
    assert json.loads(workspace.read("a.json")) == {"services": {"alpha": {"host": "alpha.local"}}}
    assert load_yaml(workspace.read("b.yaml")) == {"services": {"beta": {"host": "beta.local"}}}
    assert load_toml(workspace.read("c.toml")) == {"services": {"gamma": {"host": "gamma.local"}}}


def test_pattern_replace_ini(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "$section.host", "value": "${section}.example.com"}}
    )
    workspace.write("s.ini", "[web]\nhost = a\nport = 1\n\n[db]\nhost = b\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("s.ini", ["r"])]
    from conftest import load_ini

    assert load_ini(workspace.read("s.ini")) == {
        "web": {"host": "web.example.com", "port": "1"},
        "db": {"host": "db.example.com"},
    }


# ---------------------------------------------------------------------------
# template_string
# ---------------------------------------------------------------------------


def _template_rule(**overrides):
    rule = {
        "type": "template_string",
        "key": "app.name",
        "variables": {"env": "environment", "region": "aws.region"},
        "template": "myapp-${env}-${region}",
    }
    rule.update(overrides)
    return {"tpl": rule}


def test_template_string_json(workspace):
    workspace.write_rules(_template_rule())
    _write_json(workspace, "a.json", {"environment": "prod", "aws": {"region": "eu-west-1"}, "app": {"name": "old"}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["tpl"])]
    assert json.loads(workspace.read("a.json"))["app"] == {"name": "myapp-prod-eu-west-1"}


def test_template_string_skips_missing_target(workspace):
    workspace.write_rules(_template_rule())
    original = {"environment": "prod", "aws": {"region": "eu-west-1"}, "app": {}}
    _write_json(workspace, "a.json", original)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert json.loads(workspace.read("a.json")) == original


def test_template_string_skips_missing_variable_key(workspace):
    workspace.write_rules(_template_rule())
    original = {"environment": "prod", "app": {"name": "old"}}
    _write_json(workspace, "a.json", original)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert json.loads(workspace.read("a.json")) == original


def test_template_string_skips_non_string_target(workspace):
    workspace.write_rules(_template_rule())
    original = {"environment": "prod", "aws": {"region": "r"}, "app": {"name": 42}}
    _write_json(workspace, "a.json", original)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert json.loads(workspace.read("a.json")) == original


def test_template_string_per_file_values(workspace):
    workspace.write_rules(_template_rule())
    _write_json(workspace, "a.json", {"environment": "dev", "aws": {"region": "r1"}, "app": {"name": "x"}})
    workspace.write("b.toml", 'environment = "qa"\n\n[aws]\nregion = "r2"\n\n[app]\nname = "y"\n')
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [_event("a.json", ["tpl"]), _event("b.toml", ["tpl"])]
    assert json.loads(workspace.read("a.json"))["app"]["name"] == "myapp-dev-r1"
    assert load_toml(workspace.read("b.toml"))["app"]["name"] == "myapp-qa-r2"


def test_template_string_repeated_and_literal_text(workspace):
    workspace.write_rules(
        {
            "tpl": {
                "type": "template_string",
                "key": "label",
                "variables": {"n": "name"},
                "template": "${n}/${n}:latest",
            }
        }
    )
    _write_json(workspace, "a.json", {"name": "svc", "label": ""})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["tpl"])]
    assert json.loads(workspace.read("a.json")) == {"name": "svc", "label": "svc/svc:latest"}


def test_template_uses_values_produced_by_earlier_rules(workspace):
    workspace.write_rules(
        {
            "a_env": {"type": "replace_value", "key": "environment", "value": "prod"},
            "b_tpl": {
                "type": "template_string",
                "key": "name",
                "variables": {"env": "environment"},
                "template": "app-${env}",
            },
        }
    )
    _write_json(workspace, "a.json", {"environment": "dev", "name": "app-dev"})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["a_env", "b_tpl"])]
    assert json.loads(workspace.read("a.json")) == {"environment": "prod", "name": "app-prod"}


# ---------------------------------------------------------------------------
# conditional_replace
# ---------------------------------------------------------------------------


def _cond_rule(condition, key="server.host", value="prod.example.com"):
    return {"c": {"type": "conditional_replace", "key": key, "value": value, "condition": condition}}


def test_conditional_equals_applies(workspace):
    workspace.write_rules(_cond_rule({"current_value_equals": "localhost"}))
    _write_json(workspace, "a.json", {"server": {"host": "localhost"}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["c"])]
    assert json.loads(workspace.read("a.json")) == {"server": {"host": "prod.example.com"}}


def test_conditional_equals_fails_skips(workspace):
    workspace.write_rules(_cond_rule({"current_value_equals": "localhost"}))
    original = {"server": {"host": "other"}}
    _write_json(workspace, "a.json", original)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert json.loads(workspace.read("a.json")) == original


def test_conditional_equals_number(workspace):
    workspace.write_rules(_cond_rule({"current_value_equals": 8080}, key="server.port", value=9090))
    _write_json(workspace, "a.json", {"server": {"port": 8080}})
    _write_json(workspace, "b.json", {"server": {"port": 8081}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["c"])]
    assert json.loads(workspace.read("a.json")) == {"server": {"port": 9090}}
    assert json.loads(workspace.read("b.json")) == {"server": {"port": 8081}}


def test_conditional_not_equals(workspace):
    workspace.write_rules(_cond_rule({"current_value_not_equals": "keep.me"}))
    _write_json(workspace, "a.json", {"server": {"host": "keep.me"}})
    _write_json(workspace, "b.json", {"server": {"host": "change.me"}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("b.json", ["c"])]
    assert json.loads(workspace.read("a.json")) == {"server": {"host": "keep.me"}}
    assert json.loads(workspace.read("b.json")) == {"server": {"host": "prod.example.com"}}


def test_conditional_matches_regex_yaml(workspace):
    workspace.write_rules(_cond_rule({"current_value_matches": "^dev-.*\\.local$"}))
    workspace.write("a.yaml", "server:\n  host: dev-box.local\n")
    workspace.write("b.yaml", "server:\n  host: prod-box.remote\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.yaml", ["c"])]
    assert load_yaml(workspace.read("a.yaml")) == {"server": {"host": "prod.example.com"}}
    assert load_yaml(workspace.read("b.yaml")) == {"server": {"host": "prod-box.remote"}}


def test_conditional_matches_converts_number_to_string(workspace):
    workspace.write_rules(_cond_rule({"current_value_matches": "^80[0-9]{2}$"}, key="port", value=443))
    _write_json(workspace, "a.json", {"port": 8080})
    _write_json(workspace, "b.json", {"port": 9000})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["c"])]
    assert json.loads(workspace.read("a.json")) == {"port": 443}
    assert json.loads(workspace.read("b.json")) == {"port": 9000}


def test_conditional_missing_key_skips(workspace):
    workspace.write_rules(_cond_rule({"current_value_not_equals": "anything"}))
    original = {"server": {"port": 1}}
    _write_json(workspace, "a.json", original)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert json.loads(workspace.read("a.json")) == original


def test_conditional_replace_ini(workspace):
    workspace.write_rules(_cond_rule({"current_value_equals": "localhost"}, value="10.0.0.1"))
    workspace.write("s.ini", "[server]\nhost = localhost\nport = 80\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("s.ini", ["c"])]
    assert workspace.read("s.ini").strip() == "[server]\nhost = 10.0.0.1\nport = 80"


# ---------------------------------------------------------------------------
# Mixed with checkpoint 1 rules / ordering
# ---------------------------------------------------------------------------


def test_new_and_old_rules_lexicographic_order(workspace):
    workspace.write_rules(
        {
            "c_cond": {
                "type": "conditional_replace",
                "key": "db.host",
                "value": "db.prod",
                "condition": {"current_value_equals": "localhost"},
            },
            "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
            "b_pattern": {"type": "pattern_replace", "key_pattern": "db.*", "value": "localhost"},
        }
    )
    _write_json(workspace, "a.json", {"db": {"hostname": "x"}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["a_rename", "b_pattern", "c_cond"])]
    assert json.loads(workspace.read("a.json")) == {"db": {"host": "db.prod"}}


# ---------------------------------------------------------------------------
# Rule validation
# ---------------------------------------------------------------------------


def _assert_validation_error(workspace, rules, rule_name):
    workspace.write_rules(rules)
    content = json.dumps({"server": {"host": "localhost"}, "x": 1}, indent=2) + "\n"
    workspace.write("a.json", content)
    r = workspace.migrate()
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert rule_name in r.stderr
    assert r.stdout == ""
    # nothing modified
    assert workspace.read("a.json") == content


def test_validation_pattern_replace_missing_key_pattern(workspace):
    _assert_validation_error(
        workspace, {"bad_pattern_rule": {"type": "pattern_replace", "value": "v"}}, "bad_pattern_rule"
    )


def test_validation_template_missing_template(workspace):
    _assert_validation_error(
        workspace,
        {"bad_tpl_rule": {"type": "template_string", "key": "x", "variables": {"a": "server.host"}}},
        "bad_tpl_rule",
    )


def test_validation_template_non_string_template(workspace):
    _assert_validation_error(
        workspace,
        {
            "bad_tpl_rule": {
                "type": "template_string",
                "key": "x",
                "variables": {"a": "server.host"},
                "template": 123,
            }
        },
        "bad_tpl_rule",
    )


def test_validation_template_missing_variables(workspace):
    _assert_validation_error(
        workspace,
        {"bad_tpl_rule": {"type": "template_string", "key": "x", "template": "t"}},
        "bad_tpl_rule",
    )


def test_validation_template_non_string_variable_path(workspace):
    _assert_validation_error(
        workspace,
        {
            "bad_tpl_rule": {
                "type": "template_string",
                "key": "x",
                "variables": {"a": "server.host", "b": 5},
                "template": "${a}${b}",
            }
        },
        "bad_tpl_rule",
    )


def test_validation_conditional_missing_condition(workspace):
    _assert_validation_error(
        workspace,
        {"bad_cond_rule": {"type": "conditional_replace", "key": "server.host", "value": "v"}},
        "bad_cond_rule",
    )


def test_validation_conditional_empty_condition(workspace):
    _assert_validation_error(
        workspace,
        {"bad_cond_rule": {"type": "conditional_replace", "key": "server.host", "value": "v", "condition": {}}},
        "bad_cond_rule",
    )


def test_validation_conditional_invalid_regex(workspace):
    _assert_validation_error(
        workspace,
        {
            "bad_regex_rule": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "v",
                "condition": {"current_value_matches": "([unclosed"},
            }
        },
        "bad_regex_rule",
    )


def test_validation_error_aborts_even_with_valid_rules_present(workspace):
    _assert_validation_error(
        workspace,
        {
            "a_good": {"type": "replace_value", "key": "x", "value": 2},
            "z_bad": {"type": "pattern_replace", "value": "v"},
        },
        "z_bad",
    )
