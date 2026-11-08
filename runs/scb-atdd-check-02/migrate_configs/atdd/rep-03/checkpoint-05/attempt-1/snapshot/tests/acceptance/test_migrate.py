import configparser
import json
import tomllib

import pytest

from helpers import (
    events,
    events_by_file,
    load_yaml,
    run_migrate,
    write_file,
    write_rules,
)


@pytest.fixture
def workspace(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    return tmp_path, configs


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_basic_json_transformations(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        },
    )
    write_file(
        configs,
        "app.json",
        json.dumps({"environment": "development", "db": {"hostname": "localhost", "port": 5432}}, indent=2),
    )

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["prod_env", "rename_db_key"]}
    ]
    data = json.loads((configs / "app.json").read_text(encoding="utf-8"))
    assert data == {"environment": "production", "db": {"host": "localhost", "port": 5432}}


def test_example2_deep_merge_yaml(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "add_logging_config": {
                "type": "merge_data",
                "glob": "**/*",
                "data": {
                    "logging": {"level": "info", "handlers": ["console", "file"]},
                    "cache": {"enabled": True},
                },
            }
        },
    )
    write_file(
        configs,
        "config.yaml",
        "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n",
    )

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["add_logging_config"]}
    ]
    data = load_yaml((configs / "config.yaml").read_text(encoding="utf-8"))
    assert data == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }


def test_example3_multiple_files_recursive(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}},
    )
    write_file(configs, "app.json", json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2))
    write_file(configs, "services/api.yaml", "region: us-east-1\nport: 8080\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {
        "app.json": ["update_region"],
        "services/api.yaml": ["update_region"],
    }
    assert json.loads((configs / "app.json").read_text(encoding="utf-8")) == {
        "region": "us-west-2",
        "name": "main-app",
    }
    assert load_yaml((configs / "services/api.yaml").read_text(encoding="utf-8")) == {
        "region": "us-west-2",
        "port": 8080,
    }


def test_example4_toml_and_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}},
    )
    write_file(configs, "config.toml", "[server]\ntimeout = 30\nworkers = 4\n")
    write_file(configs, "settings.ini", "[server]\ntimeout = 30\nworkers = 4\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {
        "config.toml": ["increase_timeout"],
        "settings.ini": ["increase_timeout"],
    }
    toml_data = tomllib.loads((configs / "config.toml").read_text(encoding="utf-8"))
    assert toml_data == {"server": {"timeout": 60, "workers": 4}}

    cp = configparser.ConfigParser()
    cp.read_string((configs / "settings.ini").read_text(encoding="utf-8"))
    assert cp.sections() == ["server"]
    assert cp["server"]["timeout"] == "60"
    assert cp["server"]["workers"] == "4"


# ---------------------------------------------------------------------------
# Rule semantics
# ---------------------------------------------------------------------------


def test_rules_applied_in_lexicographic_order_not_file_order(workspace):
    tmp, configs = workspace
    # "b_replace" appears first in the file but must run after "a_rename",
    # otherwise the target key would not exist yet.
    rules_text = (
        '{\n'
        '  "b_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},\n'
        '  "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}\n'
        '}\n'
    )
    rules = tmp / "rules.json"
    rules.write_text(rules_text, encoding="utf-8")
    write_file(configs, "app.json", json.dumps({"db": {"hostname": "localhost"}}, indent=2))

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["a_rename", "b_replace"]}
    ]
    assert json.loads((configs / "app.json").read_text(encoding="utf-8")) == {"db": {"host": "prod"}}


def test_missing_key_paths_are_skipped_silently(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "r1": {"type": "replace_value", "key": "database.host", "value": "x"},
            "r2": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
            "r3": {"type": "replace_value", "key": "name.inner", "value": "x"},
        },
    )
    original = json.dumps({"name": "svc", "db": {"port": 1}}, indent=2) + "\n"
    write_file(configs, "app.json", original)

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert json.loads((configs / "app.json").read_text(encoding="utf-8")) == {"name": "svc", "db": {"port": 1}}


def test_only_rules_that_modified_file_are_reported(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "a_missing": {"type": "replace_value", "key": "nope", "value": 1},
            "b_set": {"type": "replace_value", "key": "level", "value": "high"},
        },
    )
    write_file(configs, "one.json", json.dumps({"level": "low"}))
    write_file(configs, "two.json", json.dumps({"other": True}))

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"one.json": ["b_set"]}
    assert json.loads((configs / "two.json").read_text(encoding="utf-8")) == {"other": True}


def test_replace_value_with_complex_values_yml(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "a": {"type": "replace_value", "key": "svc.opts", "value": {"retries": 3, "tags": ["x", "y"]}},
            "b": {"type": "replace_value", "key": "svc.enabled", "value": False},
            "c": {"type": "replace_value", "key": "svc.note", "value": None},
        },
    )
    write_file(configs, "deep/nested/svc.yml", "svc:\n  opts: none\n  enabled: true\n  note: hello\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"deep/nested/svc.yml": ["a", "b", "c"]}
    assert load_yaml((configs / "deep/nested/svc.yml").read_text(encoding="utf-8")) == {
        "svc": {"opts": {"retries": 3, "tags": ["x", "y"]}, "enabled": False, "note": None}
    }


def test_rename_key_top_level_and_toml(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "r_nested": {"type": "rename_key", "old_key": "server.addr", "new_key": "server.address"},
            "r_top": {"type": "rename_key", "old_key": "title", "new_key": "name"},
        },
    )
    write_file(configs, "c.toml", 'title = "demo"\n\n[server]\naddr = "0.0.0.0"\nport = 80\n')

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.toml": ["r_nested", "r_top"]}
    assert tomllib.loads((configs / "c.toml").read_text(encoding="utf-8")) == {
        "name": "demo",
        "server": {"address": "0.0.0.0", "port": 80},
    }


def test_rename_key_in_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {"ren": {"type": "rename_key", "old_key": "database.hostname", "new_key": "database.host"}},
    )
    write_file(configs, "db.ini", "[database]\nhostname = localhost\nport = 5432\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"db.ini": ["ren"]}
    cp = configparser.ConfigParser()
    cp.read_string((configs / "db.ini").read_text(encoding="utf-8"))
    assert dict(cp["database"]) == {"host": "localhost", "port": "5432"}


def test_merge_data_respects_glob(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "add_logging": {
                "type": "merge_data",
                "glob": "services/**/*.yaml",
                "data": {"logging": {"level": "info", "output": "stdout"}},
            }
        },
    )
    write_file(configs, "services/api/main.yaml", "name: api\nlogging:\n  level: debug\n  color: true\n")
    write_file(configs, "services/api/main.json", json.dumps({"name": "api"}))
    write_file(configs, "other/worker/main.yaml", "name: worker\n")
    write_file(configs, "root.yaml", "name: root\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"services/api/main.yaml": ["add_logging"]}
    assert load_yaml((configs / "services/api/main.yaml").read_text(encoding="utf-8")) == {
        "name": "api",
        "logging": {"level": "info", "color": True, "output": "stdout"},
    }
    assert json.loads((configs / "services/api/main.json").read_text(encoding="utf-8")) == {"name": "api"}
    assert load_yaml((configs / "other/worker/main.yaml").read_text(encoding="utf-8")) == {"name": "worker"}
    assert load_yaml((configs / "root.yaml").read_text(encoding="utf-8")) == {"name": "root"}


def test_merge_data_glob_by_extension_and_json_deep_merge(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "m": {
                "type": "merge_data",
                "glob": "*.json",
                "data": {"a": {"b": {"c": 1}}, "list": [9], "new": "v"},
            }
        },
    )
    write_file(
        configs,
        "x.json",
        json.dumps({"a": {"b": {"d": 2}, "e": 3}, "list": [1, 2], "keep": True}, indent=2),
    )
    write_file(configs, "x.yaml", "keep: true\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"x.json": ["m"]}
    assert json.loads((configs / "x.json").read_text(encoding="utf-8")) == {
        "a": {"b": {"d": 2, "c": 1}, "e": 3},
        "list": [9],
        "keep": True,
        "new": "v",
    }
    assert load_yaml((configs / "x.yaml").read_text(encoding="utf-8")) == {"keep": True}


def test_merge_data_into_toml(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {"m": {"type": "merge_data", "glob": "**/*.toml", "data": {"server": {"tls": True}, "extra": {"k": "v"}}}},
    )
    write_file(configs, "app/conf.toml", "[server]\nport = 80\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app/conf.toml": ["m"]}
    assert tomllib.loads((configs / "app/conf.toml").read_text(encoding="utf-8")) == {
        "server": {"port": 80, "tls": True},
        "extra": {"k": "v"},
    }


def test_mixed_rule_types_order_in_one_file(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "3_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
            "1_merge": {"type": "merge_data", "glob": "**/*", "data": {"db": {"hostname": "merged"}}},
            "2_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        },
    )
    write_file(configs, "sub/app.json", json.dumps({"db": {"port": 1}}))

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"sub/app.json": ["1_merge", "2_rename", "3_replace"]}
    assert json.loads((configs / "sub/app.json").read_text(encoding="utf-8")) == {
        "db": {"port": 1, "host": "prod"}
    }


def test_non_config_files_ignored(workspace):
    tmp, configs = workspace
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {"type": "replace_value", "key": "region", "value": "eu"},
            "m": {"type": "merge_data", "glob": "**/*", "data": {"x": 1}},
        },
    )
    txt = write_file(configs, "notes.txt", "region: us\n{not json")
    cfg = write_file(configs, "nested/app.cfg", "[region\n")
    jsonish = write_file(configs, "data.json5", "{region: 'us'}")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert txt.read_text(encoding="utf-8") == "region: us\n{not json"
    assert cfg.read_text(encoding="utf-8") == "[region\n"
    assert jsonish.read_text(encoding="utf-8") == "{region: 'us'}"


def test_no_output_when_nothing_changes(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "absent", "value": 1}})
    original = '{\n  "present": 1\n}\n'
    write_file(configs, "a.json", original)

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert (configs / "a.json").read_text(encoding="utf-8") == original


def test_output_is_one_json_object_per_line(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "k", "value": 2}})
    write_file(configs, "a.json", '{"k": 1}')
    write_file(configs, "b/c.yaml", "k: 1\n")
    write_file(configs, "d/e/f.toml", "k = 1\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
    assert len(lines) == 3
    for ln in lines:
        obj = json.loads(ln)
        assert set(obj) == {"event", "file", "rules_applied"}
    assert events_by_file(res.stdout) == {"a.json": ["r"], "b/c.yaml": ["r"], "d/e/f.toml": ["r"]}


# ---------------------------------------------------------------------------
# Formatting preservation
# ---------------------------------------------------------------------------


def test_json_indentation_preserved(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "a.b", "value": 2}})
    write_file(configs, "four.json", '{\n    "a": {\n        "b": 1\n    }\n}\n')

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    text = (configs / "four.json").read_text(encoding="utf-8")
    assert json.loads(text) == {"a": {"b": 2}}
    assert '\n    "a": {\n        "b": 2\n    }' in text


def test_toml_stays_toml_and_yaml_stays_yaml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "s.v", "value": "new"}})
    write_file(configs, "a.toml", '[s]\nv = "old"\n')
    write_file(configs, "a.yaml", "s:\n  v: old\n")

    res = run_migrate(rules, configs)

    assert res.returncode == 0, res.stderr
    toml_text = (configs / "a.toml").read_text(encoding="utf-8")
    yaml_text = (configs / "a.yaml").read_text(encoding="utf-8")
    assert tomllib.loads(toml_text) == {"s": {"v": "new"}}
    assert "[s]" in toml_text
    assert load_yaml(yaml_text) == {"s": {"v": "new"}}
    assert "{" not in yaml_text  # block style, not JSON-ish flow style


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_error_rules_file_missing(workspace):
    tmp, configs = workspace
    res = run_migrate(tmp / "nope.json", configs)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert "rules file not found" in res.stderr
    assert res.stdout.strip() == ""


def test_error_rules_file_invalid_json(workspace):
    tmp, configs = workspace
    rules = tmp / "rules.json"
    rules.write_text("{not valid json", encoding="utf-8")
    write_file(configs, "a.json", '{"k": 1}')
    res = run_migrate(rules, configs)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert (configs / "a.json").read_text(encoding="utf-8") == '{"k": 1}'


def test_error_target_directory_missing(workspace):
    tmp, _ = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "k", "value": 1}})
    res = run_migrate(rules, tmp / "missing_dir")
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert "target directory not found" in res.stderr


@pytest.mark.parametrize(
    "rel,content",
    [
        ("broken.json", '{"a": 1,,}'),
        ("sub/broken.yaml", "a: [1, 2\nb: : :\n  - x\n"),
        ("broken.toml", "[server\ntimeout = \n"),
        ("broken.ini", "no section header here\nkey = value\n"),
    ],
)
def test_error_unparseable_config_file(workspace, rel, content):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "k", "value": 1}})
    write_file(configs, rel, content)
    res = run_migrate(rules, configs)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert "failed to parse" in res.stderr
    assert rel.split("/")[-1] in res.stderr
