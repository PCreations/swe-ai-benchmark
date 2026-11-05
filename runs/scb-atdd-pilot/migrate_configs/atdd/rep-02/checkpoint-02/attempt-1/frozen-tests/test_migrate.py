import configparser
import json
import textwrap

from conftest import load_toml, load_yaml


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def dedent(s):
    return textwrap.dedent(s).lstrip("\n")


# ---------------------------------------------------------------- examples


def test_example1_basic_json_transformations(run):
    rules = {
        "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    before = {"environment": "development", "db": {"hostname": "localhost", "port": 5432}}
    res, configs = run(rules, {"app.json": json.dumps(before, indent=2) + "\n"})
    assert res.returncode == 0, res.stderr
    after = json.loads((configs / "app.json").read_text())
    assert after == {"environment": "production", "db": {"host": "localhost", "port": 5432}}
    assert res.events == [ev("app.json", ["prod_env", "rename_db_key"])]


def test_example2_deep_merge_yaml(run):
    rules = {
        "add_logging_config": {
            "type": "merge_data",
            "glob": "**/*",
            "data": {
                "logging": {"level": "info", "handlers": ["console", "file"]},
                "cache": {"enabled": True},
            },
        }
    }
    before = dedent(
        """
        app: myapp
        logging:
          level: debug
          format: json
        cache:
          ttl: 300
        """
    )
    res, configs = run(rules, {"config.yaml": before})
    assert res.returncode == 0, res.stderr
    after = load_yaml((configs / "config.yaml").read_text())
    assert after == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }
    # existing key order is preserved, new keys appended
    assert list(after) == ["app", "logging", "cache"]
    assert list(after["logging"]) == ["level", "format", "handlers"]
    assert res.events == [ev("config.yaml", ["add_logging_config"])]


def test_example3_multiple_files_recursive(run):
    rules = {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}
    res, configs = run(
        rules,
        {
            "app.json": json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2),
            "services/api.yaml": "region: us-east-1\nport: 8080\n",
        },
    )
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "app.json").read_text()) == {
        "region": "us-west-2",
        "name": "main-app",
    }
    assert load_yaml((configs / "services/api.yaml").read_text()) == {
        "region": "us-west-2",
        "port": 8080,
    }
    assert res.events == [
        ev("app.json", ["update_region"]),
        ev("services/api.yaml", ["update_region"]),
    ]


def test_example4_toml_and_ini(run):
    rules = {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    content = "[server]\ntimeout = 30\nworkers = 4\n"
    res, configs = run(rules, {"config.toml": content, "settings.ini": content})
    assert res.returncode == 0, res.stderr

    toml_text = (configs / "config.toml").read_text()
    assert load_toml(toml_text) == {"server": {"timeout": 60, "workers": 4}}
    assert toml_text.strip() == "[server]\ntimeout = 60\nworkers = 4"

    ini_text = (configs / "settings.ini").read_text()
    cp = configparser.ConfigParser()
    cp.read_string(ini_text)
    assert cp["server"]["timeout"] == "60"
    assert cp["server"]["workers"] == "4"
    assert ini_text.strip() == "[server]\ntimeout = 60\nworkers = 4"

    assert res.events == [
        ev("config.toml", ["increase_timeout"]),
        ev("settings.ini", ["increase_timeout"]),
    ]


# ---------------------------------------------------------------- ordering


def test_rules_applied_in_lexicographic_order(run):
    # "b_set" depends on "a_rename" having run first; declared in reverse order.
    rules = {
        "b_set": {"type": "replace_value", "key": "db.host", "value": "prod"},
        "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    res, configs = run(rules, {"app.json": json.dumps({"db": {"hostname": "localhost"}})})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "app.json").read_text()) == {"db": {"host": "prod"}}
    assert res.events == [ev("app.json", ["a_rename", "b_set"])]


def test_events_sorted_by_relative_path(run):
    rules = {"r": {"type": "replace_value", "key": "x", "value": 2}}
    files = {
        "z.json": '{"x": 1}',
        "a/b/c.yaml": "x: 1\n",
        "a/a.toml": "x = 1\n",
        "m.yml": "x: 1\n",
    }
    res, _ = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert [e["file"] for e in res.events] == ["a/a.toml", "a/b/c.yaml", "m.yml", "z.json"]


# ---------------------------------------------------------------- skipping


def test_missing_key_path_is_skipped_silently(run):
    rules = {
        "a": {"type": "replace_value", "key": "database.host", "value": "x"},
        "b": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        "c": {"type": "replace_value", "key": "name", "value": "new"},
    }
    original = json.dumps({"name": "old", "db": {"port": 1}}, indent=2)
    res, configs = run(rules, {"app.json": original})
    assert res.returncode == 0, res.stderr
    assert res.stderr == ""
    assert json.loads((configs / "app.json").read_text()) == {"name": "new", "db": {"port": 1}}
    assert res.events == [ev("app.json", ["c"])]


def test_no_output_and_file_untouched_when_nothing_matches(run):
    rules = {"a": {"type": "replace_value", "key": "missing.key", "value": 1}}
    original = "name: app\nport: 80\n"
    res, configs = run(rules, {"app.yaml": original})
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert (configs / "app.yaml").read_text() == original


def test_unmodified_files_not_reported(run):
    rules = {"a": {"type": "replace_value", "key": "port", "value": 9000}}
    res, configs = run(rules, {"has.json": '{"port": 1}', "hasnot.json": '{"other": 1}'})
    assert res.returncode == 0, res.stderr
    assert res.events == [ev("has.json", ["a"])]
    assert json.loads((configs / "hasnot.json").read_text()) == {"other": 1}


def test_other_extensions_ignored(run):
    rules = {"a": {"type": "replace_value", "key": "region", "value": "eu"}}
    files = {
        "notes.txt": '{"region": "us"}',
        "data.cfg": "region: us\n",
        "broken.xml": "<<<not parseable",
        "app.yml": "region: us\n",
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [ev("app.yml", ["a"])]
    assert (configs / "notes.txt").read_text() == '{"region": "us"}'
    assert (configs / "data.cfg").read_text() == "region: us\n"
    assert load_yaml((configs / "app.yml").read_text()) == {"region": "eu"}


# ---------------------------------------------------------------- rule types


def test_replace_value_nested_with_complex_value_yaml(run):
    rules = {
        "a": {
            "type": "replace_value",
            "key": "database.conn",
            "value": {"host": "h", "ports": [1, 2], "ssl": None, "on": True},
        }
    }
    res, configs = run(rules, {"c.yaml": "database:\n  conn: old\n  user: bob\n"})
    assert res.returncode == 0, res.stderr
    assert load_yaml((configs / "c.yaml").read_text()) == {
        "database": {"conn": {"host": "h", "ports": [1, 2], "ssl": None, "on": True}, "user": "bob"}
    }
    assert res.events == [ev("c.yaml", ["a"])]


def test_rename_key_preserves_nested_value_toml(run):
    rules = {"r": {"type": "rename_key", "old_key": "server.addr", "new_key": "server.address"}}
    content = '[server]\naddr = "0.0.0.0"\nport = 80\n'
    res, configs = run(rules, {"s.toml": content})
    assert res.returncode == 0, res.stderr
    assert load_toml((configs / "s.toml").read_text()) == {
        "server": {"address": "0.0.0.0", "port": 80}
    }
    assert res.events == [ev("s.toml", ["r"])]


def test_rename_key_with_object_value_json(run):
    rules = {"r": {"type": "rename_key", "old_key": "old", "new_key": "new"}}
    res, configs = run(rules, {"a.json": json.dumps({"old": {"x": [1, 2]}, "keep": True})})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "a.json").read_text()) == {"new": {"x": [1, 2]}, "keep": True}
    assert res.events == [ev("a.json", ["r"])]


def test_rename_key_ini(run):
    rules = {"r": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}}
    res, configs = run(rules, {"s.ini": "[db]\nhostname = localhost\nport = 5432\n"})
    assert res.returncode == 0, res.stderr
    cp = configparser.ConfigParser()
    cp.read_string((configs / "s.ini").read_text())
    assert dict(cp["db"]) == {"host": "localhost", "port": "5432"}
    assert res.events == [ev("s.ini", ["r"])]


def test_merge_data_deep_merge_json(run):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "*.json",
            "data": {"a": {"b": {"c": 2, "new": "y"}}, "top": [3]},
        }
    }
    before = {"a": {"b": {"c": 1, "d": 1}, "e": 1}, "top": [1, 2]}
    res, configs = run(rules, {"x.json": json.dumps(before)})
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "x.json").read_text()) == {
        "a": {"b": {"c": 2, "d": 1, "new": "y"}, "e": 1},
        "top": [3],
    }
    assert res.events == [ev("x.json", ["m"])]


def test_merge_data_respects_glob(run):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "services/**/*.yaml",
            "data": {"logging": {"level": "info"}},
        }
    }
    files = {
        "services/api/main.yaml": "name: api\n",
        "services/api/main.json": '{"name": "api"}',
        "other/x.yaml": "name: x\n",
        "root.yaml": "name: root\n",
    }
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [ev("services/api/main.yaml", ["m"])]
    assert load_yaml((configs / "services/api/main.yaml").read_text()) == {
        "name": "api",
        "logging": {"level": "info"},
    }
    assert json.loads((configs / "services/api/main.json").read_text()) == {"name": "api"}
    assert (configs / "other/x.yaml").read_text() == "name: x\n"
    assert (configs / "root.yaml").read_text() == "name: root\n"


def test_glob_scoping_only_affects_merge_rules(run):
    rules = {
        "a_merge": {"type": "merge_data", "glob": "only/*.json", "data": {"m": 1}},
        "b_replace": {"type": "replace_value", "key": "v", "value": 2},
    }
    files = {"only/a.json": '{"v": 1}', "b.json": '{"v": 1}'}
    res, configs = run(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        ev("b.json", ["b_replace"]),
        ev("only/a.json", ["a_merge", "b_replace"]),
    ]
    assert json.loads((configs / "only/a.json").read_text()) == {"v": 2, "m": 1}
    assert json.loads((configs / "b.json").read_text()) == {"v": 2}


# ---------------------------------------------------------------- formatting


def test_json_indentation_preserved(run):
    rules = {"a": {"type": "replace_value", "key": "env", "value": "prod"}}
    original = '{\n    "env": "dev",\n    "nested": {\n        "k": 1\n    }\n}\n'
    res, configs = run(rules, {"a.json": original})
    assert res.returncode == 0, res.stderr
    text = (configs / "a.json").read_text()
    assert text.rstrip("\n") == '{\n    "env": "prod",\n    "nested": {\n        "k": 1\n    }\n}'


def test_output_lines_are_compact_jsonl(run):
    rules = {"a": {"type": "replace_value", "key": "x", "value": 1}}
    res, _ = run(rules, {"a.json": '{"x": 0}', "b.yaml": "x: 0\n"})
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert len(lines) == 2
    for line in lines:
        obj = json.loads(line)
        assert set(obj) == {"event", "file", "rules_applied"}


# ---------------------------------------------------------------- errors


def test_error_rules_file_missing(run_raw, tmp_path):
    (tmp_path / "configs").mkdir()
    res = run_raw(tmp_path / "nope.json", tmp_path / "configs")
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert res.stdout == ""


def test_error_rules_file_invalid_json(run_raw, tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "a.json").write_text('{"x": 1}')
    (tmp_path / "rules.json").write_text("{not json")
    res = run_raw(tmp_path / "rules.json", tmp_path / "configs")
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert (tmp_path / "configs" / "a.json").read_text() == '{"x": 1}'


def test_error_target_directory_missing(run_raw, tmp_path):
    (tmp_path / "rules.json").write_text("{}")
    res = run_raw(tmp_path / "rules.json", tmp_path / "missing")
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert res.stdout == ""


def _broken(run, name, content):
    rules = {"a": {"type": "replace_value", "key": "x", "value": 1}}
    res, _ = run(rules, {name: content})
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert "broken" in res.stderr


def test_error_unparseable_json(run):
    _broken(run, "broken.json", '{"x": ')


def test_error_unparseable_yaml(run):
    _broken(run, "sub/broken.yaml", "x: [1, 2\n  y: : :\n")


def test_error_unparseable_toml(run):
    _broken(run, "broken.toml", "x = = 1\n[[[")


def test_error_unparseable_ini(run):
    _broken(run, "broken.ini", "x = 1 without section\n")
