import json

import pytest


def load_yaml(text):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(text)


def load_toml(text):
    try:
        import tomllib  # type: ignore
    except ImportError:
        tomllib = pytest.importorskip("tomli")
    return tomllib.loads(text)


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


# ---------------------------------------------------------------- spec examples


def test_cp2_example1_pattern_with_variables(run, workspace):
    workspace.write_rules(
        {
            "normalize_service_hosts": {
                "type": "pattern_replace",
                "key_pattern": "services.$name.host",
                "value": "${name}.internal.example.com",
            }
        }
    )
    f = workspace.write_file(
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
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.json", ["normalize_service_hosts"])]
    assert json.loads(f.read_text()) == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }


def test_cp2_example2_template_string_yaml(run, workspace):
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
    f = workspace.write_file(
        "config.yaml",
        "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n",
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.yaml", ["set_bucket_name"])]
    assert load_yaml(f.read_text()) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }


def test_cp2_example3_conditional_matches_toml(run, workspace):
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
    f = workspace.write_file("config.toml", '[server]\nhost = "localhost"\nport = 8080\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.toml", ["normalize_hosts"])]
    assert load_toml(f.read_text()) == {"server": {"host": "127.0.0.1", "port": 8080}}


def test_cp2_example4_combined_rules(run, workspace):
    workspace.write_rules(
        {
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
    )
    f = workspace.write_file(
        "config.json",
        json.dumps(
            {
                "description": "My service",
                "services": {"api": {"port": 8080}, "worker": {"port": 8081}},
            },
            indent=2,
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        ev("config.json", ["add_defaults", "set_description", "update_ports"])
    ]
    assert json.loads(f.read_text()) == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }


# ---------------------------------------------------------------- pattern_replace


def test_pattern_does_not_match_other_leaf_or_deeper_path(run, workspace):
    workspace.write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "services.$name.host",
                "value": "new-${name}",
            }
        }
    )
    f = workspace.write_file(
        "app.json",
        json.dumps(
            {
                "services": {
                    "api": {"port": 1, "config": {"host": "deep"}},
                    "web": {"host": "old"},
                },
                "host": "top",
            }
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["p"])]
    assert json.loads(f.read_text()) == {
        "services": {
            "api": {"port": 1, "config": {"host": "deep"}},
            "web": {"host": "new-web"},
        },
        "host": "top",
    }


def test_pattern_no_match_no_output_file_unchanged(run, workspace):
    workspace.write_rules(
        {"p": {"type": "pattern_replace", "key_pattern": "services.$n.host", "value": "x"}}
    )
    original = '{\n  "services": {\n    "api": {\n      "port": 1\n    }\n  }\n}\n'
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert f.read_text() == original


def test_pattern_multiple_variables_deep(run, workspace):
    workspace.write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "regions.$region.clusters.$cluster.endpoint",
                "value": "${cluster}.${region}.example.com",
            }
        }
    )
    f = workspace.write_file(
        "app.json",
        json.dumps(
            {
                "regions": {
                    "us": {"clusters": {"a": {"endpoint": "x"}, "b": {"endpoint": "y"}}},
                    "eu": {"clusters": {"c": {"endpoint": "z", "size": 3}}},
                }
            }
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["p"])]
    assert json.loads(f.read_text()) == {
        "regions": {
            "us": {
                "clusters": {
                    "a": {"endpoint": "a.us.example.com"},
                    "b": {"endpoint": "b.us.example.com"},
                }
            },
            "eu": {"clusters": {"c": {"endpoint": "c.eu.example.com", "size": 3}}},
        }
    }


def test_pattern_wildcards_at_multiple_levels(run, workspace):
    workspace.write_rules(
        {"p": {"type": "pattern_replace", "key_pattern": "*.*.enabled", "value": False}}
    )
    f = workspace.write_file(
        "app.json",
        json.dumps(
            {
                "features": {"a": {"enabled": True}, "b": {"enabled": True, "x": 1}},
                "plugins": {"c": {"enabled": True}},
                "enabled": True,
                "top": {"enabled": True},
            }
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["p"])]
    assert json.loads(f.read_text()) == {
        "features": {"a": {"enabled": False}, "b": {"enabled": False, "x": 1}},
        "plugins": {"c": {"enabled": False}},
        "enabled": True,
        "top": {"enabled": True},
    }


def test_pattern_literal_only(run, workspace):
    workspace.write_rules(
        {"p": {"type": "pattern_replace", "key_pattern": "db.host", "value": "prod-db"}}
    )
    f = workspace.write_file("app.json", '{"db": {"host": "localhost", "port": 1}}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["p"])]
    assert json.loads(f.read_text()) == {"db": {"host": "prod-db", "port": 1}}


def test_pattern_variable_matches_array_indices(run, workspace):
    workspace.write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "servers.$i.host",
                "value": "server-${i}.example.com",
            }
        }
    )
    f = workspace.write_file(
        "app.json",
        json.dumps({"servers": [{"host": "a"}, {"port": 2}, {"host": "c"}]}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["p"])]
    assert json.loads(f.read_text()) == {
        "servers": [
            {"host": "server-0.example.com"},
            {"port": 2},
            {"host": "server-2.example.com"},
        ]
    }


def test_pattern_wildcard_matches_array_indices(run, workspace):
    workspace.write_rules(
        {"p": {"type": "pattern_replace", "key_pattern": "ports.*", "value": 0}}
    )
    f = workspace.write_file("app.json", json.dumps({"ports": [80, 443], "other": [1]}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["p"])]
    assert json.loads(f.read_text()) == {"ports": [0, 0], "other": [1]}


def test_pattern_replace_yaml(run, workspace):
    workspace.write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "services.$svc.url",
                "value": "http://${svc}:80",
            }
        }
    )
    f = workspace.write_file(
        "config.yaml",
        "services:\n  api:\n    url: old\n  web:\n    url: old\n    replicas: 2\n",
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.yaml", ["p"])]
    assert load_yaml(f.read_text()) == {
        "services": {
            "api": {"url": "http://api:80"},
            "web": {"url": "http://web:80", "replicas": 2},
        }
    }


def test_pattern_replace_toml(run, workspace):
    workspace.write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "servers.$name.ip",
                "value": "10.0.0.${name}",
            }
        }
    )
    f = workspace.write_file(
        "config.toml",
        '[servers.alpha]\nip = "1.1.1.1"\n\n[servers.beta]\nip = "2.2.2.2"\nrole = "db"\n',
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.toml", ["p"])]
    assert load_toml(f.read_text()) == {
        "servers": {
            "alpha": {"ip": "10.0.0.alpha"},
            "beta": {"ip": "10.0.0.beta", "role": "db"},
        }
    }


def test_pattern_per_file_no_state_carried(run, workspace):
    workspace.write_rules(
        {
            "p": {
                "type": "pattern_replace",
                "key_pattern": "services.$name.host",
                "value": "${name}.svc",
            }
        }
    )
    a = workspace.write_file("a.json", json.dumps({"services": {"api": {"host": "x"}}}))
    b = workspace.write_file("b.json", json.dumps({"services": {"worker": {"host": "y"}}}))
    c = workspace.write_file("c.json", json.dumps({"services": {}}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["p"]), ev("b.json", ["p"])]
    assert json.loads(a.read_text()) == {"services": {"api": {"host": "api.svc"}}}
    assert json.loads(b.read_text()) == {"services": {"worker": {"host": "worker.svc"}}}
    assert json.loads(c.read_text()) == {"services": {}}


# ---------------------------------------------------------------- template_string


def test_template_per_file_values(run, workspace):
    workspace.write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "name",
                "variables": {"env": "environment"},
                "template": "app-${env}",
            }
        }
    )
    a = workspace.write_file("a.json", json.dumps({"environment": "dev", "name": "x"}))
    b = workspace.write_file("b.json", json.dumps({"environment": "prod", "name": "y"}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["t"]), ev("b.json", ["t"])]
    assert json.loads(a.read_text()) == {"environment": "dev", "name": "app-dev"}
    assert json.loads(b.read_text()) == {"environment": "prod", "name": "app-prod"}


def test_template_repeated_variable_and_nested_target(run, workspace):
    workspace.write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "app.meta.label",
                "variables": {"r": "cloud.region"},
                "template": "${r}/${r}",
            }
        }
    )
    f = workspace.write_file(
        "app.json",
        json.dumps({"cloud": {"region": "eu"}, "app": {"meta": {"label": "old", "k": 1}}}),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["t"])]
    assert json.loads(f.read_text()) == {
        "cloud": {"region": "eu"},
        "app": {"meta": {"label": "eu/eu", "k": 1}},
    }


@pytest.mark.parametrize(
    "doc",
    [
        {"environment": "dev"},  # target missing
        {"name": "x"},  # variable key missing
        {"environment": "dev", "name": 5},  # target not a string
        {"environment": "dev", "name": {"a": "b"}},  # target not a string
    ],
    ids=["target_missing", "variable_missing", "target_int", "target_object"],
)
def test_template_skips(run, workspace, doc):
    workspace.write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "name",
                "variables": {"env": "environment"},
                "template": "app-${env}",
            }
        }
    )
    original = json.dumps(doc, indent=2)
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert f.read_text() == original


def test_template_does_not_create_missing_target(run, workspace):
    workspace.write_rules(
        {
            "t": {
                "type": "template_string",
                "key": "name",
                "variables": {"env": "environment"},
                "template": "app-${env}",
            },
            "u": {"type": "replace_value", "key": "environment", "value": "prod"},
        }
    )
    f = workspace.write_file("app.json", json.dumps({"environment": "dev"}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["u"])]
    assert json.loads(f.read_text()) == {"environment": "prod"}


# ---------------------------------------------------------------- conditional_replace


def test_conditional_equals_applies(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "prod.example.com",
                "condition": {"current_value_equals": "localhost"},
            }
        }
    )
    f = workspace.write_file("app.json", json.dumps({"server": {"host": "localhost"}}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["c"])]
    assert json.loads(f.read_text()) == {"server": {"host": "prod.example.com"}}


def test_conditional_equals_fails_skips(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "prod.example.com",
                "condition": {"current_value_equals": "localhost"},
            }
        }
    )
    original = json.dumps({"server": {"host": "other.example.com"}}, indent=2)
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert f.read_text() == original


def test_conditional_equals_non_string_value(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "port",
                "value": 9000,
                "condition": {"current_value_equals": 8080},
            }
        }
    )
    a = workspace.write_file("a.json", json.dumps({"port": 8080}))
    b = workspace.write_file("b.json", json.dumps({"port": 8081}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["c"])]
    assert json.loads(a.read_text()) == {"port": 9000}
    assert json.loads(b.read_text()) == {"port": 8081}


def test_conditional_not_equals(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "env",
                "value": "production",
                "condition": {"current_value_not_equals": "production"},
            }
        }
    )
    a = workspace.write_file("a.json", json.dumps({"env": "staging"}))
    b = workspace.write_file("b.json", json.dumps({"env": "production", "x": 1}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["c"])]
    assert json.loads(a.read_text()) == {"env": "production"}
    assert json.loads(b.read_text()) == {"env": "production", "x": 1}


def test_conditional_matches_regex(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "url",
                "value": "https://secure",
                "condition": {"current_value_matches": "^http://"},
            }
        }
    )
    a = workspace.write_file("a.json", json.dumps({"url": "http://foo"}))
    b = workspace.write_file("b.json", json.dumps({"url": "ftp://http://foo"}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["c"])]
    assert json.loads(a.read_text()) == {"url": "https://secure"}
    assert json.loads(b.read_text()) == {"url": "ftp://http://foo"}


def test_conditional_matches_converts_number_to_string(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "port",
                "value": 9000,
                "condition": {"current_value_matches": "^80[0-9]{2}$"},
            }
        }
    )
    a = workspace.write_file("a.json", json.dumps({"port": 8080}))
    b = workspace.write_file("b.json", json.dumps({"port": 443}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["c"])]
    assert json.loads(a.read_text()) == {"port": 9000}
    assert json.loads(b.read_text()) == {"port": 443}


def test_conditional_missing_key_skips(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "server.host",
                "value": "x",
                "condition": {"current_value_not_equals": "anything"},
            }
        }
    )
    original = json.dumps({"server": {"port": 1}}, indent=2)
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert f.read_text() == original


def test_conditional_yaml(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "db.host",
                "value": "db.prod",
                "condition": {"current_value_equals": "localhost"},
            }
        }
    )
    f = workspace.write_file("config.yaml", "db:\n  host: localhost\n  port: 5432\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.yaml", ["c"])]
    assert load_yaml(f.read_text()) == {"db": {"host": "db.prod", "port": 5432}}


# ---------------------------------------------------------------- ordering / mix


def test_new_rules_lexicographic_order(run, workspace):
    workspace.write_rules(
        {
            "b_cond": {
                "type": "conditional_replace",
                "key": "host",
                "value": "matched",
                "condition": {"current_value_equals": "set-by-a"},
            },
            "a_replace": {"type": "replace_value", "key": "host", "value": "set-by-a"},
            "c_template": {
                "type": "template_string",
                "key": "label",
                "variables": {"h": "host"},
                "template": "label-${h}",
            },
        }
    )
    f = workspace.write_file("app.json", json.dumps({"host": "orig", "label": "x"}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["a_replace", "b_cond", "c_template"])]
    assert json.loads(f.read_text()) == {"host": "matched", "label": "label-matched"}


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "pattern_replace", "value": "x"},
        {"type": "template_string", "key": "name", "variables": {"e": "environment"}},
        {"type": "template_string", "key": "name", "variables": {"e": "environment"}, "template": 5},
        {"type": "template_string", "key": "name", "variables": {"e": 5}, "template": "${e}"},
        {"type": "template_string", "key": "name", "variables": {"e": ["a"]}, "template": "${e}"},
        {"type": "conditional_replace", "key": "name", "value": "x"},
        {"type": "conditional_replace", "key": "name", "value": "x", "condition": {}},
        {
            "type": "conditional_replace",
            "key": "name",
            "value": "x",
            "condition": {"current_value_matches": "([unclosed"},
        },
    ],
    ids=[
        "pattern_missing_key_pattern",
        "template_missing_template",
        "template_non_string_template",
        "template_variable_int",
        "template_variable_list",
        "conditional_missing_condition",
        "conditional_empty_condition",
        "conditional_invalid_regex",
    ],
)
def test_validation_errors(run, workspace, rule):
    workspace.write_rules(
        {
            "a_ok": {"type": "replace_value", "key": "name", "value": "changed"},
            "bad_rule_xyz": rule,
        }
    )
    original = json.dumps({"name": "orig", "environment": "dev"}, indent=2)
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "bad_rule_xyz" in r.stderr
    assert r.stdout.strip() == ""
    assert f.read_text() == original


def test_valid_new_rules_do_not_error(run, workspace):
    workspace.write_rules(
        {
            "c": {
                "type": "conditional_replace",
                "key": "name",
                "value": "x",
                "condition": {"current_value_matches": "^no-match$"},
            },
            "p": {"type": "pattern_replace", "key_pattern": "missing.$a", "value": 1},
            "t": {
                "type": "template_string",
                "key": "name",
                "variables": {},
                "template": "fixed",
            },
        }
    )
    f = workspace.write_file("app.json", json.dumps({"name": "orig"}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["t"])]
    assert json.loads(f.read_text()) == {"name": "fixed"}
