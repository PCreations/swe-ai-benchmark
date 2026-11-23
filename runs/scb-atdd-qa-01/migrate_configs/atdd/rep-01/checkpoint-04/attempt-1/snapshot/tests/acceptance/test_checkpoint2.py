"""Acceptance tests for checkpoint 2: pattern_replace, template_string,
conditional_replace and rule validation."""
import json

import pytest

from conftest import load_ini, load_toml, load_yaml, run_migrate, write_rules, write_tree


def by_file(events):
    return sorted(events, key=lambda e: e["file"])


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ================================================================ spec examples


def test_example1_pattern_replace_with_variable(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "normalize_service_hosts": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "${name}.internal.example.com",
        }
    })
    write_tree(configs, {"config.json": json.dumps({
        "services": {
            "api": {"host": "localhost", "port": 8080},
            "database": {"host": "localhost", "port": 5432},
        }
    }, indent=2)})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }
    assert r.events == [{"event": "file_updated", "file": "config.json",
                         "rules_applied": ["normalize_service_hosts"]}]


def test_example2_template_string_yaml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "set_bucket_name": {
            "type": "template_string",
            "key": "s3.bucket",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "data-${env}-${region}",
        }
    })
    write_tree(configs, {"config.yaml":
                         "environment: staging\naws:\n  region: us-west-2\ns3:\n  bucket: old-bucket\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "config.yaml") == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }
    assert r.events == [{"event": "file_updated", "file": "config.yaml",
                         "rules_applied": ["set_bucket_name"]}]


def test_example3_conditional_replace_matches_toml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "normalize_hosts": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "127.0.0.1",
            "condition": {"current_value_matches": "^localhost$"},
        }
    })
    write_tree(configs, {"config.toml": '[server]\nhost = "localhost"\nport = 8080\n'})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "config.toml") == {"server": {"host": "127.0.0.1", "port": 8080}}
    assert r.events == [{"event": "file_updated", "file": "config.toml",
                         "rules_applied": ["normalize_hosts"]}]


def test_example4_combined_rules(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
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
    })
    write_tree(configs, {"config.json": json.dumps({
        "description": "My service",
        "services": {"api": {"port": 8080}, "worker": {"port": 8081}},
    }, indent=2)})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }
    assert r.events == [{"event": "file_updated", "file": "config.json",
                         "rules_applied": ["add_defaults", "set_description", "update_ports"]}]


# ================================================================ pattern_replace


def test_pattern_requires_exact_component_count_and_literals(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.svc"},
    })
    write_tree(configs, {"a.json": json.dumps({
        "services": {
            "api": {"host": "h", "port": 1, "config": {"host": "deep"}},
            "web": {"port": 2},
        },
        "other": {"api": {"host": "untouched"}},
        "host": "top",
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {
        "services": {
            "api": {"host": "api.svc", "port": 1, "config": {"host": "deep"}},
            "web": {"port": 2},
        },
        "other": {"api": {"host": "untouched"}},
        "host": "top",
    }
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["p"]}]


def test_pattern_no_match_leaves_file_untouched(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "x"},
    })
    original = '{\n  "services": {"api": {"port": 1}}\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_pattern_multiple_variables_deep(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "urls": {
            "type": "pattern_replace",
            "key_pattern": "envs.$env.services.$svc.url",
            "value": "https://${svc}.${env}.example.com",
        },
    })
    write_tree(configs, {"a.json": json.dumps({
        "envs": {
            "prod": {"services": {"api": {"url": "x"}, "web": {"url": "y"}}},
            "dev": {"services": {"api": {"url": "z"}}},
        }
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {
        "envs": {
            "prod": {"services": {"api": {"url": "https://api.prod.example.com"},
                                  "web": {"url": "https://web.prod.example.com"}}},
            "dev": {"services": {"api": {"url": "https://api.dev.example.com"}}},
        }
    }
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["urls"]}]


def test_pattern_wildcard_and_variable_mixed(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "regions.*.clusters.$c.name",
            "value": "cluster-${c}",
        },
    })
    write_tree(configs, {"a.yaml":
                         "regions:\n"
                         "  east:\n    clusters:\n      a:\n        name: old\n"
                         "  west:\n    clusters:\n      b:\n        name: old\n        size: 3\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "a.yaml") == {
        "regions": {
            "east": {"clusters": {"a": {"name": "cluster-a"}}},
            "west": {"clusters": {"b": {"name": "cluster-b", "size": 3}}},
        }
    }


def test_pattern_fully_literal(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "server.port", "value": 443},
    })
    write_tree(configs, {"a.json": json.dumps({"server": {"port": 80, "host": "h"}})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"server": {"port": 443, "host": "h"}}
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["p"]}]


def test_pattern_non_string_values_kept_as_is(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a_obj": {"type": "pattern_replace", "key_pattern": "services.*.tls",
                  "value": {"enabled": True, "ports": [443]}},
        "b_bool": {"type": "pattern_replace", "key_pattern": "services.*.debug", "value": False},
    })
    write_tree(configs, {"a.json": json.dumps({
        "services": {"api": {"tls": None, "debug": True}, "web": {"tls": "no", "debug": True}}
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {
        "services": {
            "api": {"tls": {"enabled": True, "ports": [443]}, "debug": False},
            "web": {"tls": {"enabled": True, "ports": [443]}, "debug": False},
        }
    }
    assert r.events == [{"event": "file_updated", "file": "a.json",
                         "rules_applied": ["a_obj", "b_bool"]}]


def test_pattern_wildcard_matches_array_indices(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "servers.*.port", "value": 9000},
    })
    write_tree(configs, {"a.json": json.dumps({
        "servers": [{"name": "a", "port": 1}, {"name": "b", "port": 2}, {"name": "c"}]
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {
        "servers": [{"name": "a", "port": 9000}, {"name": "b", "port": 9000}, {"name": "c"}]
    }
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["p"]}]


def test_pattern_variable_captures_array_index(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "nodes.$i.id", "value": "node-${i}"},
    })
    write_tree(configs, {"a.yaml": "nodes:\n  - id: x\n  - id: y\n  - id: z\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "a.yaml") == {
        "nodes": [{"id": "node-0"}, {"id": "node-1"}, {"id": "node-2"}]
    }
    assert r.events == [{"event": "file_updated", "file": "a.yaml", "rules_applied": ["p"]}]


def test_pattern_trailing_wildcard_replaces_array_elements(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "hosts.$i", "value": "host${i}.local"},
    })
    write_tree(configs, {"a.json": json.dumps({"hosts": ["a", "b"], "keep": ["c"]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"hosts": ["host0.local", "host1.local"], "keep": ["c"]}


def test_pattern_toml_and_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "$section.host", "value": "${section}.internal"},
    })
    write_tree(configs, {
        "a.toml": '[api]\nhost = "localhost"\nport = 1\n\n[db]\nhost = "localhost"\n\n[misc]\nx = 1\n',
        "b.ini": "[cache]\nhost = localhost\nttl = 3\n\n[queue]\nname = q\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "a.toml") == {
        "api": {"host": "api.internal", "port": 1},
        "db": {"host": "db.internal"},
        "misc": {"x": 1},
    }
    assert load_ini(configs / "b.ini") == {
        "cache": {"host": "cache.internal", "ttl": "3"},
        "queue": {"name": "q"},
    }
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "a.toml", "rules_applied": ["p"]},
        {"event": "file_updated", "file": "b.ini", "rules_applied": ["p"]},
    ]


def test_pattern_evaluated_per_file(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "services.$name.host", "value": "${name}.svc"},
    })
    write_tree(configs, {
        "one.json": json.dumps({"services": {"alpha": {"host": "x"}}}),
        "two.json": json.dumps({"services": {"beta": {"host": "y"}}}),
        "three.json": json.dumps({"nothing": True}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "one.json") == {"services": {"alpha": {"host": "alpha.svc"}}}
    assert read_json(configs / "two.json") == {"services": {"beta": {"host": "beta.svc"}}}
    assert read_json(configs / "three.json") == {"nothing": True}
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "one.json", "rules_applied": ["p"]},
        {"event": "file_updated", "file": "two.json", "rules_applied": ["p"]},
    ]


# ================================================================ template_string


def test_template_skips_when_target_missing(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "app.name",
              "variables": {"env": "environment"}, "template": "app-${env}"},
    })
    original = '{\n  "environment": "prod",\n  "app": {}\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_template_skips_when_variable_missing(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "app.name",
              "variables": {"env": "environment", "region": "aws.region"},
              "template": "app-${env}-${region}"},
    })
    original = '{\n  "environment": "prod",\n  "app": {"name": "old"}\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_template_skips_when_target_not_string(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "app.name",
              "variables": {"env": "environment"}, "template": "app-${env}"},
    })
    original = '{\n  "environment": "prod",\n  "app": {"name": 42}\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_template_repeated_variable_and_literal_text(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "meta.label",
              "variables": {"n": "service.name"}, "template": "${n}/${n}:latest"},
    })
    write_tree(configs, {"a.json": json.dumps({"service": {"name": "api"}, "meta": {"label": ""}})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"service": {"name": "api"}, "meta": {"label": "api/api:latest"}}
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["t"]}]


def test_template_numeric_variable_value_is_stringified(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "url",
              "variables": {"host": "server.host", "port": "server.port"},
              "template": "http://${host}:${port}/"},
    })
    write_tree(configs, {"a.toml": 'url = "old"\n\n[server]\nhost = "example.com"\nport = 8080\n'})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "a.toml") == {
        "url": "http://example.com:8080/",
        "server": {"host": "example.com", "port": 8080},
    }


def test_template_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "app.name",
              "variables": {"env": "deploy.env", "zone": "deploy.zone"},
              "template": "svc-${env}-${zone}"},
    })
    write_tree(configs, {"a.ini": "[app]\nname = old\n\n[deploy]\nenv = qa\nzone = z1\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_ini(configs / "a.ini") == {
        "app": {"name": "svc-qa-z1"},
        "deploy": {"env": "qa", "zone": "z1"},
    }
    assert r.events == [{"event": "file_updated", "file": "a.ini", "rules_applied": ["t"]}]


def test_template_evaluated_per_file(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "name",
              "variables": {"env": "environment"}, "template": "app-${env}"},
    })
    write_tree(configs, {
        "a.json": json.dumps({"environment": "dev", "name": "x"}),
        "b.yaml": "environment: prod\nname: y\n",
        "c.json": json.dumps({"name": "z"}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"environment": "dev", "name": "app-dev"}
    assert load_yaml(configs / "b.yaml") == {"environment": "prod", "name": "app-prod"}
    assert read_json(configs / "c.json") == {"name": "z"}
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["t"]},
        {"event": "file_updated", "file": "b.yaml", "rules_applied": ["t"]},
    ]


def test_template_sees_earlier_rule_results(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a_set_env": {"type": "replace_value", "key": "environment", "value": "staging"},
        "b_name": {"type": "template_string", "key": "name",
                   "variables": {"env": "environment"}, "template": "app-${env}"},
    })
    write_tree(configs, {"a.json": json.dumps({"environment": "dev", "name": "x"})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"environment": "staging", "name": "app-staging"}
    assert r.events == [{"event": "file_updated", "file": "a.json",
                         "rules_applied": ["a_set_env", "b_name"]}]


# ================================================================ conditional_replace


def test_conditional_equals_applies_and_fails(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "server.host", "value": "prod.example.com",
              "condition": {"current_value_equals": "localhost"}},
    })
    write_tree(configs, {
        "match.json": json.dumps({"server": {"host": "localhost"}}),
        "nomatch.json": json.dumps({"server": {"host": "localhost2"}}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "match.json") == {"server": {"host": "prod.example.com"}}
    assert read_json(configs / "nomatch.json") == {"server": {"host": "localhost2"}}
    assert r.events == [{"event": "file_updated", "file": "match.json", "rules_applied": ["c"]}]


def test_conditional_equals_non_string_value(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "server.port", "value": 8443,
              "condition": {"current_value_equals": 8080}},
    })
    write_tree(configs, {
        "int.json": json.dumps({"server": {"port": 8080}}),
        "str.json": json.dumps({"server": {"port": "8080"}}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "int.json") == {"server": {"port": 8443}}
    assert read_json(configs / "str.json") == {"server": {"port": "8080"}}
    assert r.events == [{"event": "file_updated", "file": "int.json", "rules_applied": ["c"]}]


def test_conditional_not_equals(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "log.level", "value": "warn",
              "condition": {"current_value_not_equals": "debug"}},
    })
    write_tree(configs, {
        "a.yaml": "log:\n  level: info\n",
        "b.yaml": "log:\n  level: debug\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "a.yaml") == {"log": {"level": "warn"}}
    assert load_yaml(configs / "b.yaml") == {"log": {"level": "debug"}}
    assert r.events == [{"event": "file_updated", "file": "a.yaml", "rules_applied": ["c"]}]


def test_conditional_skips_missing_key(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "server.host", "value": "x",
              "condition": {"current_value_not_equals": "anything"}},
    })
    original = '{\n  "server": {"port": 1}\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_conditional_matches_regex(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "db.url", "value": "postgres://new",
              "condition": {"current_value_matches": "^mysql://.*:3306$"}},
    })
    write_tree(configs, {
        "a.json": json.dumps({"db": {"url": "mysql://db.local:3306"}}),
        "b.json": json.dumps({"db": {"url": "mysql://db.local:3307"}}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"db": {"url": "postgres://new"}}
    assert read_json(configs / "b.json") == {"db": {"url": "mysql://db.local:3307"}}
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c"]}]


def test_conditional_matches_converts_number_to_string(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "server.port", "value": 9090,
              "condition": {"current_value_matches": "^80[0-9]{2}$"}},
    })
    write_tree(configs, {
        "a.toml": "[server]\nport = 8080\n",
        "b.toml": "[server]\nport = 9000\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "a.toml") == {"server": {"port": 9090}}
    assert load_toml(configs / "b.toml") == {"server": {"port": 9000}}
    assert r.events == [{"event": "file_updated", "file": "a.toml", "rules_applied": ["c"]}]


def test_conditional_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "server.host", "value": "127.0.0.1",
              "condition": {"current_value_equals": "localhost"}},
    })
    write_tree(configs, {"a.ini": "[server]\nhost = localhost\nport = 80\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_ini(configs / "a.ini") == {"server": {"host": "127.0.0.1", "port": "80"}}
    assert r.events == [{"event": "file_updated", "file": "a.ini", "rules_applied": ["c"]}]


# ================================================================ ordering / compat


def test_lexicographic_order_across_new_rule_types(workspace):
    tmp, configs = workspace
    # b_cond only matches after a_pattern has rewritten the host.
    rules = write_rules(tmp / "rules.json", {
        "c_template": {"type": "template_string", "key": "summary",
                       "variables": {"h": "services.api.host"}, "template": "api at ${h}"},
        "b_cond": {"type": "conditional_replace", "key": "services.api.host", "value": "api.prod",
                   "condition": {"current_value_equals": "api.internal"}},
        "a_pattern": {"type": "pattern_replace", "key_pattern": "services.$n.host",
                      "value": "${n}.internal"},
    })
    write_tree(configs, {"a.json": json.dumps({
        "summary": "", "services": {"api": {"host": "localhost"}, "web": {"host": "localhost"}}})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {
        "summary": "api at api.prod",
        "services": {"api": {"host": "api.prod"}, "web": {"host": "web.internal"}},
    }
    assert r.events == [{"event": "file_updated", "file": "a.json",
                         "rules_applied": ["a_pattern", "b_cond", "c_template"]}]


def test_checkpoint1_rules_still_work_alongside_new(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        "b_replace": {"type": "replace_value", "key": "environment", "value": "production"},
        "c_cond": {"type": "conditional_replace", "key": "db.host", "value": "db.prod",
                   "condition": {"current_value_equals": "localhost"}},
    })
    write_tree(configs, {"a.json": json.dumps(
        {"environment": "dev", "db": {"hostname": "localhost", "port": 5432}})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {
        "environment": "production", "db": {"host": "db.prod", "port": 5432}}
    assert r.events == [{"event": "file_updated", "file": "a.json",
                         "rules_applied": ["a_rename", "b_replace", "c_cond"]}]


# ================================================================ validation


INVALID_RULES = {
    "pattern_missing_key_pattern": {
        "type": "pattern_replace", "value": "x",
    },
    "template_missing_template": {
        "type": "template_string", "key": "name", "variables": {"e": "env"},
    },
    "template_non_string_template": {
        "type": "template_string", "key": "name", "variables": {"e": "env"}, "template": 5,
    },
    "template_missing_variables": {
        "type": "template_string", "key": "name", "template": "x-${e}",
    },
    "template_non_string_variable_path": {
        "type": "template_string", "key": "name", "variables": {"e": 3}, "template": "x-${e}",
    },
    "template_variables_not_object": {
        "type": "template_string", "key": "name", "variables": ["env"], "template": "x",
    },
    "cond_missing_condition": {
        "type": "conditional_replace", "key": "name", "value": "x",
    },
    "cond_empty_condition": {
        "type": "conditional_replace", "key": "name", "value": "x", "condition": {},
    },
    "cond_unknown_condition_only": {
        "type": "conditional_replace", "key": "name", "value": "x",
        "condition": {"current_value_is_cool": True},
    },
    "cond_invalid_regex": {
        "type": "conditional_replace", "key": "name", "value": "x",
        "condition": {"current_value_matches": "([unclosed"},
    },
}


@pytest.mark.parametrize("rule_name", sorted(INVALID_RULES))
def test_invalid_rule_exits_1_names_rule_and_writes_nothing(workspace, rule_name):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        # A valid rule that sorts first and would otherwise modify the file.
        "aaa_valid": {"type": "replace_value", "key": "name", "value": "changed"},
        rule_name: INVALID_RULES[rule_name],
    })
    original = '{\n  "name": "old",\n  "env": "dev"\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert rule_name in r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_invalid_rule_detected_even_with_no_config_files(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "bad_pattern": {"type": "pattern_replace", "value": 1},
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert "bad_pattern" in r.stderr
    assert r.stdout == ""


def test_valid_new_rules_pass_validation(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "a.$x", "value": "${x}"},
        "t": {"type": "template_string", "key": "b", "variables": {}, "template": "fixed"},
        "c": {"type": "conditional_replace", "key": "c", "value": 1,
              "condition": {"current_value_matches": "^z+$"}},
    })
    write_tree(configs, {"a.json": json.dumps({"a": {"k": "v"}, "b": "old", "c": "zzz"})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "a.json") == {"a": {"k": "k"}, "b": "fixed", "c": 1}
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["c", "p", "t"]}]
