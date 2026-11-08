import json
import tomllib

import pytest


def load_yaml(path):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_toml(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- spec examples


def test_cp2_example1_pattern_with_variables(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "normalize_service_hosts": {
                "type": "pattern_replace",
                "key_pattern": "services.$name.host",
                "value": "${name}.internal.example.com",
            }
        }
    )
    f = write(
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
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }
    assert r.events == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["normalize_service_hosts"]}
    ]


def test_cp2_example2_template_string_yaml(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "set_bucket_name": {
                "type": "template_string",
                "key": "s3.bucket",
                "variables": {"env": "environment", "region": "aws.region"},
                "template": "data-${env}-${region}",
            }
        }
    )
    f = write("config.yaml", "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_yaml(f) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }
    assert r.events == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["set_bucket_name"]}
    ]


def test_cp2_example3_conditional_regex_toml(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "normalize_hosts": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "127.0.0.1",
                "condition": {"current_value_matches": "^localhost$"},
            }
        }
    )
    f = write("config.toml", '[server]\nhost = "localhost"\nport = 8080\n')
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_toml(f) == {"server": {"host": "127.0.0.1", "port": 8080}}
    assert r.events == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["normalize_hosts"]}
    ]


def test_cp2_example4_combined_rules(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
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
    f = write(
        "config.json",
        json.dumps(
            {"description": "My service", "services": {"api": {"port": 8080}, "worker": {"port": 8081}}},
            indent=2,
        ),
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }
    assert r.events == [
        {
            "event": "file_updated",
            "file": "config.json",
            "rules_applied": ["add_defaults", "set_description", "update_ports"],
        }
    ]


# ---------------------------------------------------------------- pattern_replace


def test_pattern_does_not_match_wrong_leaf_or_depth(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.x"}}
    )
    f = write(
        "c.json",
        json.dumps(
            {
                "services": {
                    "api": {"host": "h", "port": 1, "config": {"host": "deep"}},
                },
                "other": {"api": {"host": "unchanged"}},
            }
        ),
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "services": {"api": {"host": "api.x", "port": 1, "config": {"host": "deep"}}},
        "other": {"api": {"host": "unchanged"}},
    }
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]


def test_pattern_no_match_leaves_file_untouched(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"p": {"type": "pattern_replace", "key_pattern": "services.*.host", "value": "x"}})
    original = '{\n  "services": {\n    "api": {\n      "port": 1\n    }\n  }\n}\n'
    f = write("c.json", original)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


def test_pattern_multiple_variables_and_wildcards_deep(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "regions.$region.*.$svc.url",
                "value": "https://${svc}.${region}.example.com",
            }
        }
    )
    f = write(
        "c.json",
        json.dumps(
            {
                "regions": {
                    "eu": {"tier1": {"api": {"url": "a"}, "web": {"url": "b"}}},
                    "us": {"tier2": {"api": {"url": "c", "other": "keep"}}},
                }
            }
        ),
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "regions": {
            "eu": {
                "tier1": {
                    "api": {"url": "https://api.eu.example.com"},
                    "web": {"url": "https://web.eu.example.com"},
                }
            },
            "us": {"tier2": {"api": {"url": "https://api.us.example.com", "other": "keep"}}},
        }
    }
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]


def test_pattern_matches_array_indices(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "a_ports": {"type": "pattern_replace", "key_pattern": "servers.*.port", "value": 443},
            "b_names": {"type": "pattern_replace", "key_pattern": "servers.$i.name", "value": "server-${i}"},
        }
    )
    f = write(
        "c.json",
        json.dumps({"servers": [{"name": "a", "port": 80}, {"name": "b", "port": 81}, {"name": "c"}]}),
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "servers": [
            {"name": "server-0", "port": 443},
            {"name": "server-1", "port": 443},
            {"name": "server-2"},
        ]
    }
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["a_ports", "b_names"]}]


def test_pattern_literal_only(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"p": {"type": "pattern_replace", "key_pattern": "db.host", "value": "new"}})
    f = write("c.json", json.dumps({"db": {"host": "old", "port": 1}}))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"db": {"host": "new", "port": 1}}
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["p"]}]


def test_pattern_per_file_captures_yaml_and_toml(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {"p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.svc"}}
    )
    y = write("a.yaml", "services:\n  alpha:\n    host: localhost\n")
    t = write("b.toml", '[services.beta]\nhost = "localhost"\n')
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_yaml(y) == {"services": {"alpha": {"host": "alpha.svc"}}}
    assert load_toml(t) == {"services": {"beta": {"host": "beta.svc"}}}
    assert r.events == [
        {"event": "file_updated", "file": "a.yaml", "rules_applied": ["p"]},
        {"event": "file_updated", "file": "b.toml", "rules_applied": ["p"]},
    ]


def test_pattern_after_rename_in_lexicographic_order(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "b_pattern": {"type": "pattern_replace", "key_pattern": "svc.$n.host", "value": "${n}.local"},
            "a_rename": {"type": "rename_key", "old_key": "svc.api.hostname", "new_key": "svc.api.host"},
        }
    )
    f = write("c.json", json.dumps({"svc": {"api": {"hostname": "x"}}}))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"svc": {"api": {"host": "api.local"}}}
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["a_rename", "b_pattern"]}]


# ---------------------------------------------------------------- template_string


def test_template_skips_when_variable_missing(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "name",
                "variables": {"env": "environment", "region": "aws.region"},
                "template": "${env}-${region}",
            }
        }
    )
    original = '{\n  "name": "keep",\n  "environment": "prod"\n}\n'
    f = write("c.json", original)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


def test_template_skips_when_target_missing(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "app.name",
                "variables": {"env": "environment"},
                "template": "app-${env}",
            }
        }
    )
    original = '{\n  "environment": "prod",\n  "app": {}\n}\n'
    f = write("c.json", original)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


def test_template_skips_when_target_not_string(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "app.name",
                "variables": {"env": "environment"},
                "template": "app-${env}",
            }
        }
    )
    original = '{\n  "environment": "prod",\n  "app": {\n    "name": 42\n  }\n}\n'
    f = write("c.json", original)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


def test_template_per_file_values(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "app.name",
                "variables": {"env": "environment"},
                "template": "myapp-${env}",
            }
        }
    )
    a = write("a.json", json.dumps({"environment": "dev", "app": {"name": "x"}}))
    b = write("b.json", json.dumps({"environment": "prod", "app": {"name": "x"}}))
    c = write("c.json", json.dumps({"app": {"name": "x"}}))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(a.read_text()) == {"environment": "dev", "app": {"name": "myapp-dev"}}
    assert json.loads(b.read_text()) == {"environment": "prod", "app": {"name": "myapp-prod"}}
    assert json.loads(c.read_text()) == {"app": {"name": "x"}}
    assert r.events == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["t"]},
        {"event": "file_updated", "file": "b.json", "rules_applied": ["t"]},
    ]


def test_template_reuses_variable_and_literal_text(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "label",
                "variables": {"e": "meta.env"},
                "template": "[${e}] ${e}!",
            }
        }
    )
    f = write("c.toml", 'label = "old"\n\n[meta]\nenv = "qa"\n')
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_toml(f) == {"label": "[qa] qa!", "meta": {"env": "qa"}}
    assert r.events == [{"event": "file_updated", "file": "c.toml", "rules_applied": ["t"]}]


# ---------------------------------------------------------------- conditional_replace


def test_conditional_equals_match_and_mismatch(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "prod.example.com",
                "condition": {"current_value_equals": "localhost"},
            }
        }
    )
    hit = write("hit.json", json.dumps({"server": {"host": "localhost"}}))
    miss_text = '{\n  "server": {\n    "host": "other"\n  }\n}\n'
    miss = write("miss.json", miss_text)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(hit.read_text()) == {"server": {"host": "prod.example.com"}}
    assert miss.read_text() == miss_text
    assert r.events == [{"event": "file_updated", "file": "hit.json", "rules_applied": ["c"]}]


def test_conditional_equals_number(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "port",
                "value": 9090,
                "condition": {"current_value_equals": 8080},
            }
        }
    )
    a = write("a.yaml", "port: 8080\n")
    b = write("b.yaml", "port: 8081\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_yaml(a) == {"port": 9090}
    assert load_yaml(b) == {"port": 8081}
    assert r.events == [{"event": "file_updated", "file": "a.yaml", "rules_applied": ["c"]}]


def test_conditional_not_equals(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "env",
                "value": "staging",
                "condition": {"current_value_not_equals": "production"},
            }
        }
    )
    a = write("a.json", json.dumps({"env": "dev"}))
    b_text = '{"env": "production"}'
    b = write("b.json", b_text)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(a.read_text()) == {"env": "staging"}
    assert b.read_text() == b_text
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c"]}]


def test_conditional_matches_converts_number_to_string(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.port",
                "value": 8000,
                "condition": {"current_value_matches": "^80[0-9]{2}$"},
            }
        }
    )
    a = write("a.json", json.dumps({"server": {"port": 8080}}))
    b_text = '{"server": {"port": 9090}}'
    b = write("b.json", b_text)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(a.read_text()) == {"server": {"port": 8000}}
    assert b.read_text() == b_text
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c"]}]


def test_conditional_missing_key_skipped(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "x",
                "condition": {"current_value_not_equals": "anything"},
            }
        }
    )
    original = '{\n  "server": {\n    "port": 1\n  }\n}\n'
    f = write("c.json", original)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param({"type": "pattern_replace", "value": "x"}, id="pattern_missing_key_pattern"),
        pytest.param(
            {"type": "template_string", "key": "a", "variables": {"v": "b"}}, id="template_missing_template"
        ),
        pytest.param(
            {"type": "template_string", "key": "a", "variables": {"v": "b"}, "template": 5},
            id="template_not_string",
        ),
        pytest.param(
            {"type": "template_string", "key": "a", "template": "${v}"}, id="template_missing_variables"
        ),
        pytest.param(
            {"type": "template_string", "key": "a", "variables": {"v": 3}, "template": "${v}"},
            id="template_variable_not_string",
        ),
        pytest.param({"type": "conditional_replace", "key": "a", "value": 1}, id="conditional_missing_condition"),
        pytest.param(
            {"type": "conditional_replace", "key": "a", "value": 1, "condition": {}},
            id="conditional_empty_condition",
        ),
        pytest.param(
            {"type": "conditional_replace", "key": "a", "value": 1, "condition": {"current_value_matches": "(["}},
            id="conditional_invalid_regex",
        ),
    ],
)
def test_invalid_rule_fails_validation(run, workspace, rule):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "a_good_rule": {"type": "replace_value", "key": "a", "value": 99},
            "zz_broken_rule": rule,
        }
    )
    original = '{\n  "a": "1",\n  "b": "2"\n}\n'
    f = write("c.json", original)
    r = run(rules, configs)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "zz_broken_rule" in r.stderr
    assert f.read_text() == original


def test_valid_new_rules_pass_validation(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "a",
                "value": "z",
                "condition": {"current_value_matches": "^x+$"},
            },
            "p": {"type": "pattern_replace", "key_pattern": "nomatch.*", "value": 1},
            "t": {"type": "template_string", "key": "b", "variables": {}, "template": "fixed"},
        }
    )
    f = write("c.json", json.dumps({"a": "xx", "b": "old"}))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"a": "z", "b": "fixed"}
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["c", "t"]}]
