"""Acceptance tests for checkpoint 2: pattern_replace, template_string,
conditional_replace and rule validation."""

import json
import textwrap

import pytest

from conftest import load_toml, load_yaml


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def dedent(s):
    return textwrap.dedent(s).lstrip("\n")


# ---------------------------------------------------------------- examples


def test_cp2_example1_pattern_with_variables(run):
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
    res, configs = run(rules, {"config.json": json.dumps(before, indent=2)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "services": {
            "api": {"host": "api.internal.example.com", "port": 8080},
            "database": {"host": "database.internal.example.com", "port": 5432},
        }
    }
    assert res.events == [ev("config.json", ["normalize_service_hosts"])]


def test_cp2_example2_template_string_yaml(run):
    rules = {
        "set_bucket_name": {
            "type": "template_string",
            "key": "s3.bucket",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "data-${env}-${region}",
        }
    }
    before = dedent(
        """
        environment: staging
        aws:
          region: us-west-2
        s3:
          bucket: old-bucket
        """
    )
    res, configs = run(rules, {"config.yaml": before})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "config.yaml").read_text()) == {
        "environment": "staging",
        "aws": {"region": "us-west-2"},
        "s3": {"bucket": "data-staging-us-west-2"},
    }
    assert res.events == [ev("config.yaml", ["set_bucket_name"])]


def test_cp2_example3_conditional_regex_toml(run):
    rules = {
        "normalize_hosts": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "127.0.0.1",
            "condition": {"current_value_matches": "^localhost$"},
        }
    }
    content = '[server]\nhost = "localhost"\nport = 8080\n'
    res, configs = run(rules, {"config.toml": content})
    assert res.returncode == 0, res.stderr
    assert load_toml((configs / "config.toml").read_text()) == {
        "server": {"host": "127.0.0.1", "port": 8080}
    }
    assert res.events == [ev("config.toml", ["normalize_hosts"])]


def test_cp2_example4_combined_rules(run):
    rules = {
        "update_ports": {
            "type": "pattern_replace",
            "key_pattern": "services.*.port",
            "value": 9000,
        },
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
    }
    before = {
        "description": "My service",
        "services": {"api": {"port": 8080}, "worker": {"port": 8081}},
    }
    res, configs = run(rules, {"config.json": json.dumps(before, indent=2)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "config.json").read_text()) == {
        "description": "production service",
        "environment": "production",
        "timeout": 30,
        "services": {"api": {"port": 9000}, "worker": {"port": 9000}},
    }
    assert res.events == [
        ev("config.json", ["add_defaults", "set_description", "update_ports"])
    ]


# ---------------------------------------------------------------- pattern_replace


def test_pattern_does_not_match_other_leaf_or_deeper_paths(run):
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
            "plain": "not-a-mapping",
        },
        "host": "top",
        "other": {"api": {"host": "x"}},
    }
    res, configs = run(rules, {"a.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "services": {
            "api": {"host": "api.svc", "port": 1, "config": {"host": "deep"}},
            "plain": "not-a-mapping",
        },
        "host": "top",
        "other": {"api": {"host": "x"}},
    }
    assert res.events == [ev("a.json", ["p"])]


def test_pattern_no_match_leaves_file_untouched(run):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "services.*.host", "value": "x"}
    }
    original = "services:\n  api:\n    port: 80\n"
    res, configs = run(rules, {"a.yaml": original})
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert (configs / "a.yaml").read_text() == original


def test_pattern_multiple_variables_and_deep_nesting(run):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "regions.$region.clusters.$cluster.settings.endpoint",
            "value": "https://${cluster}.${region}.example.com",
        }
    }
    before = {
        "regions": {
            "eu": {"clusters": {"c1": {"settings": {"endpoint": "old", "n": 1}}}},
            "us": {
                "clusters": {
                    "c2": {"settings": {"endpoint": "old"}},
                    "c3": {"settings": {"other": "keep"}},
                }
            },
        }
    }
    res, configs = run(rules, {"a.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "regions": {
            "eu": {
                "clusters": {
                    "c1": {"settings": {"endpoint": "https://c1.eu.example.com", "n": 1}}
                }
            },
            "us": {
                "clusters": {
                    "c2": {"settings": {"endpoint": "https://c2.us.example.com"}},
                    "c3": {"settings": {"other": "keep"}},
                }
            },
        }
    }
    assert res.events == [ev("a.json", ["p"])]


def test_pattern_wildcard_and_variable_match_array_indices(run):
    rules = {
        "a_hosts": {
            "type": "pattern_replace",
            "key_pattern": "servers.$idx.host",
            "value": "server-${idx}.local",
        },
        "b_ports": {
            "type": "pattern_replace",
            "key_pattern": "servers.*.port",
            "value": 443,
        },
    }
    before = {
        "servers": [
            {"host": "a", "port": 80},
            {"host": "b", "port": 81},
            {"name": "no-host"},
        ]
    }
    res, configs = run(rules, {"a.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "servers": [
            {"host": "server-0.local", "port": 443},
            {"host": "server-1.local", "port": 443},
            {"name": "no-host"},
        ]
    }
    assert res.events == [ev("a.json", ["a_hosts", "b_ports"])]


def test_pattern_replace_with_literal_path_and_complex_value_yaml(run):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "apps.*.limits",
            "value": {"cpu": 2, "mem": "1Gi"},
        }
    }
    before = dedent(
        """
        apps:
          web:
            limits: none
          job:
            limits:
              cpu: 1
        """
    )
    res, configs = run(rules, {"a.yaml": before})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "a.yaml").read_text()) == {
        "apps": {
            "web": {"limits": {"cpu": 2, "mem": "1Gi"}},
            "job": {"limits": {"cpu": 2, "mem": "1Gi"}},
        }
    }
    assert res.events == [ev("a.yaml", ["p"])]


def test_pattern_evaluated_per_file(run):
    rules = {
        "p": {
            "type": "pattern_replace",
            "key_pattern": "services.$name.host",
            "value": "${name}.internal",
        }
    }
    files = {
        "a.json": json.dumps({"services": {"alpha": {"host": "x"}}}),
        "b.yaml": "services:\n  beta:\n    host: y\n",
        "c.toml": '[services.gamma]\nhost = "z"\n',
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "services": {"alpha": {"host": "alpha.internal"}}
    }
    assert load_yaml((configs / "b.yaml").read_text()) == {
        "services": {"beta": {"host": "beta.internal"}}
    }
    assert load_toml((configs / "c.toml").read_text()) == {
        "services": {"gamma": {"host": "gamma.internal"}}
    }
    assert res.events == [
        ev("a.json", ["p"]),
        ev("b.yaml", ["p"]),
        ev("c.toml", ["p"]),
    ]


def test_pattern_top_level_variable(run):
    rules = {
        "p": {"type": "pattern_replace", "key_pattern": "$section.enabled", "value": True}
    }
    before = {"a": {"enabled": False}, "b": {"enabled": False}, "c": {"x": 1}}
    res, configs = run(rules, {"a.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "a": {"enabled": True},
        "b": {"enabled": True},
        "c": {"x": 1},
    }
    assert res.events == [ev("a.json", ["p"])]


# ---------------------------------------------------------------- template_string


def test_template_string_skips_when_target_missing(run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "app.name",
            "variables": {"env": "environment"},
            "template": "app-${env}",
        }
    }
    original = json.dumps({"environment": "prod", "app": {"other": 1}})
    res, configs = run(rules, {"a.json": original})
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_template_string_skips_when_variable_missing(run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment", "region": "aws.region"},
            "template": "app-${env}-${region}",
        }
    }
    original = json.dumps({"environment": "prod", "name": "old"})
    res, configs = run(rules, {"a.json": original})
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_template_string_skips_when_target_not_string(run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "environment"},
            "template": "app-${env}",
        }
    }
    original = json.dumps({"environment": "prod", "name": 42})
    res, configs = run(rules, {"a.json": original})
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_template_string_with_numeric_variable_and_repeated_use(run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "server.url",
            "variables": {"h": "server.host", "p": "server.port"},
            "template": "http://${h}:${p}/ (${h})",
        }
    }
    before = {"server": {"host": "example.org", "port": 8080, "url": ""}}
    res, configs = run(rules, {"a.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "server": {
            "host": "example.org",
            "port": 8080,
            "url": "http://example.org:8080/ (example.org)",
        }
    }
    assert res.events == [ev("a.json", ["t"])]


def test_template_string_evaluated_per_file(run):
    rules = {
        "t": {
            "type": "template_string",
            "key": "name",
            "variables": {"env": "env"},
            "template": "svc-${env}",
        }
    }
    files = {
        "a.json": json.dumps({"env": "dev", "name": "x"}),
        "b.yaml": "env: prod\nname: y\n",
        "c.json": json.dumps({"name": "z"}),
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {"env": "dev", "name": "svc-dev"}
    assert load_yaml((configs / "b.yaml").read_text()) == {"env": "prod", "name": "svc-prod"}
    assert json.loads((configs / "c.json").read_text()) == {"name": "z"}
    assert res.events == [ev("a.json", ["t"]), ev("b.yaml", ["t"])]


# ---------------------------------------------------------------- conditional_replace


def test_conditional_equals_applies_and_skips(run):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "server.host",
            "value": "prod.example.com",
            "condition": {"current_value_equals": "localhost"},
        }
    }
    files = {
        "match.json": json.dumps({"server": {"host": "localhost"}}),
        "nomatch.json": json.dumps({"server": {"host": "other"}}),
        "missing.json": json.dumps({"server": {"port": 1}}),
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "match.json").read_text()) == {
        "server": {"host": "prod.example.com"}
    }
    assert (configs / "nomatch.json").read_text() == files["nomatch.json"]
    assert (configs / "missing.json").read_text() == files["missing.json"]
    assert res.events == [ev("match.json", ["c"])]


def test_conditional_equals_non_string_value(run):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "port",
            "value": 9090,
            "condition": {"current_value_equals": 8080},
        }
    }
    files = {
        "a.json": json.dumps({"port": 8080}),
        "b.json": json.dumps({"port": 8081}),
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {"port": 9090}
    assert json.loads((configs / "b.json").read_text()) == {"port": 8081}
    assert res.events == [ev("a.json", ["c"])]


def test_conditional_not_equals(run):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "log.level",
            "value": "info",
            "condition": {"current_value_not_equals": "debug"},
        }
    }
    files = {
        "a.yaml": "log:\n  level: warn\n",
        "b.yaml": "log:\n  level: debug\n",
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "a.yaml").read_text()) == {"log": {"level": "info"}}
    assert (configs / "b.yaml").read_text() == files["b.yaml"]
    assert res.events == [ev("a.yaml", ["c"])]


def test_conditional_matches_converts_value_to_string(run):
    rules = {
        "c": {
            "type": "conditional_replace",
            "key": "port",
            "value": 9000,
            "condition": {"current_value_matches": "^80[0-9]{2}$"},
        }
    }
    files = {
        "a.json": json.dumps({"port": 8080}),
        "b.json": json.dumps({"port": 9999}),
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {"port": 9000}
    assert json.loads((configs / "b.json").read_text()) == {"port": 9999}
    assert res.events == [ev("a.json", ["c"])]


def test_checkpoint1_rules_still_work_alongside_new_ones(run):
    rules = {
        "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        "b_cond": {
            "type": "conditional_replace",
            "key": "db.host",
            "value": "db.prod",
            "condition": {"current_value_equals": "localhost"},
        },
        "c_replace": {"type": "replace_value", "key": "env", "value": "prod"},
    }
    before = {"env": "dev", "db": {"hostname": "localhost"}}
    res, configs = run(rules, {"a.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {
        "env": "prod",
        "db": {"host": "db.prod"},
    }
    assert res.events == [ev("a.json", ["a_rename", "b_cond", "c_replace"])]


# ---------------------------------------------------------------- validation


INVALID_RULES = {
    "pattern_missing_key_pattern": {"type": "pattern_replace", "value": "x"},
    "template_missing_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"env": "env"},
    },
    "template_non_string_template": {
        "type": "template_string",
        "key": "name",
        "variables": {"env": "env"},
        "template": 123,
    },
    "template_non_string_variable": {
        "type": "template_string",
        "key": "name",
        "variables": {"env": 5},
        "template": "x-${env}",
    },
    "template_missing_variables": {
        "type": "template_string",
        "key": "name",
        "template": "x",
    },
    "conditional_missing_condition": {
        "type": "conditional_replace",
        "key": "name",
        "value": "x",
    },
    "conditional_empty_condition": {
        "type": "conditional_replace",
        "key": "name",
        "value": "x",
        "condition": {},
    },
    "conditional_invalid_regex": {
        "type": "conditional_replace",
        "key": "name",
        "value": "x",
        "condition": {"current_value_matches": "([unclosed"},
    },
}


@pytest.mark.parametrize("bad_name", sorted(INVALID_RULES))
def test_validation_error_exits_1_and_names_rule(run, bad_name):
    rules = {
        "a_good": {"type": "replace_value", "key": "name", "value": "changed"},
        bad_name: INVALID_RULES[bad_name],
    }
    original = json.dumps({"name": "orig", "env": "dev"})
    res, configs = run(rules, {"a.json": original})
    assert res.returncode == 1
    assert bad_name in res.stderr
    assert res.stdout == ""
    # Validation happens before any rule is applied: nothing is written.
    assert (configs / "a.json").read_text() == original
