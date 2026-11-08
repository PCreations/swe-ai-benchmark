import configparser
import json
import tomllib

from conftest import load_yaml


def read(p):
    return p.read_text(encoding="utf-8")


# ---------------------------------------------------------------- examples


def test_example1_basic_json(setup, run):
    rules = {
        "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    before = {"environment": "development", "db": {"hostname": "localhost", "port": 5432}}
    r, c = setup(rules, {"app.json": json.dumps(before, indent=2) + "\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {
        "environment": "production",
        "db": {"host": "localhost", "port": 5432},
    }
    assert res.events == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["prod_env", "rename_db_key"]}
    ]


def test_example2_deep_merge_yaml(setup, run):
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
    before = "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n"
    r, c = setup(rules, {"config.yaml": before})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "config.yaml")) == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }
    assert res.events == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["add_logging_config"]}
    ]


def test_example3_multiple_files_recursive(setup, run):
    rules = {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}
    r, c = setup(
        rules,
        {
            "app.json": json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2) + "\n",
            "services/api.yaml": "region: us-east-1\nport: 8080\n",
        },
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {"region": "us-west-2", "name": "main-app"}
    assert load_yaml(read(c / "services/api.yaml")) == {"region": "us-west-2", "port": 8080}
    assert res.events == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["update_region"]},
        {"event": "file_updated", "file": "services/api.yaml", "rules_applied": ["update_region"]},
    ]


def test_example4_toml_and_ini(setup, run):
    rules = {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    src = "[server]\ntimeout = 30\nworkers = 4\n"
    r, c = setup(rules, {"config.toml": src, "settings.ini": src})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    toml_text = read(c / "config.toml")
    assert tomllib.loads(toml_text) == {"server": {"timeout": 60, "workers": 4}}
    assert toml_text.strip() == "[server]\ntimeout = 60\nworkers = 4"
    ini_text = read(c / "settings.ini")
    cp = configparser.ConfigParser()
    cp.read_string(ini_text)
    assert dict(cp["server"]) == {"timeout": "60", "workers": "4"}
    assert ini_text.strip() == "[server]\ntimeout = 60\nworkers = 4"
    assert res.events == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["increase_timeout"]},
        {"event": "file_updated", "file": "settings.ini", "rules_applied": ["increase_timeout"]},
    ]


# ---------------------------------------------------------------- rule ordering / skipping


def test_rules_applied_in_lexicographic_order(setup, run):
    # Declared in reverse order; lexicographic order is a_set then b_rename.
    rules = {
        "b_rename": {"type": "rename_key", "old_key": "x", "new_key": "y"},
        "a_set": {"type": "replace_value", "key": "x", "value": 1},
    }
    r, c = setup(rules, {"f.json": json.dumps({"x": 0}) + "\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {"y": 1}
    assert res.events == [
        {"event": "file_updated", "file": "f.json", "rules_applied": ["a_set", "b_rename"]}
    ]


def test_missing_key_skipped_silently_no_output(setup, run):
    rules = {
        "r1": {"type": "replace_value", "key": "nope.deep", "value": 1},
        "r2": {"type": "rename_key", "old_key": "missing", "new_key": "other"},
    }
    content = json.dumps({"a": 1}, indent=2) + "\n"
    r, c = setup(rules, {"f.json": content, "g.yaml": "a: 1\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert read(c / "f.json") == content
    assert read(c / "g.yaml") == "a: 1\n"


def test_only_successful_rules_listed(setup, run):
    rules = {
        "a_missing": {"type": "replace_value", "key": "no.such", "value": 1},
        "b_ok": {"type": "replace_value", "key": "a.b", "value": "new"},
        "c_missing_rename": {"type": "rename_key", "old_key": "zzz", "new_key": "yyy"},
    }
    r, c = setup(rules, {"f.json": json.dumps({"a": {"b": "old"}}) + "\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {"a": {"b": "new"}}
    assert res.events == [{"event": "file_updated", "file": "f.json", "rules_applied": ["b_ok"]}]


def test_path_through_non_object_is_skipped(setup, run):
    rules = {"r": {"type": "replace_value", "key": "a.b", "value": 1}}
    content = json.dumps({"a": "scalar"}) + "\n"
    r, c = setup(rules, {"f.json": content})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert json.loads(read(c / "f.json")) == {"a": "scalar"}


def test_replace_value_with_complex_and_null_values(setup, run):
    rules = {
        "a": {"type": "replace_value", "key": "x.obj", "value": {"k": [1, 2], "n": None}},
        "b": {"type": "replace_value", "key": "x.flag", "value": None},
        "c": {"type": "replace_value", "key": "x.on", "value": False},
    }
    r, c = setup(rules, {"f.json": json.dumps({"x": {"obj": 1, "flag": "y", "on": True}}) + "\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "f.json")) == {
        "x": {"obj": {"k": [1, 2], "n": None}, "flag": None, "on": False}
    }
    assert res.events == [{"event": "file_updated", "file": "f.json", "rules_applied": ["a", "b", "c"]}]


def test_deeply_nested_replace_and_rename_yaml(setup, run):
    rules = {
        "1": {"type": "replace_value", "key": "a.b.c", "value": "deep"},
        "2": {"type": "rename_key", "old_key": "a.b.d", "new_key": "a.b.e"},
    }
    r, c = setup(rules, {"x.yml": "a:\n  b:\n    c: 1\n    d: keep\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "x.yml")) == {"a": {"b": {"c": "deep", "e": "keep"}}}
    assert res.events == [{"event": "file_updated", "file": "x.yml", "rules_applied": ["1", "2"]}]


def test_rename_in_toml_and_ini(setup, run):
    rules = {"r": {"type": "rename_key", "old_key": "server.timeout", "new_key": "server.ttl"}}
    src = "[server]\ntimeout = 30\nworkers = 4\n"
    r, c = setup(rules, {"a.toml": src, "b.ini": src})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert tomllib.loads(read(c / "a.toml")) == {"server": {"ttl": 30, "workers": 4}}
    cp = configparser.ConfigParser()
    cp.read_string(read(c / "b.ini"))
    assert dict(cp["server"]) == {"ttl": "30", "workers": "4"}
    assert res.events == [
        {"event": "file_updated", "file": "a.toml", "rules_applied": ["r"]},
        {"event": "file_updated", "file": "b.ini", "rules_applied": ["r"]},
    ]


# ---------------------------------------------------------------- merge_data


def test_merge_data_respects_glob(setup, run):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "services/**/*.yaml",
            "data": {"logging": {"level": "info"}},
        }
    }
    r, c = setup(
        rules,
        {
            "services/a/api.yaml": "name: api\n",
            "services/a/b/worker.yaml": "name: worker\n",
            "services/a/c.json": json.dumps({"name": "c"}) + "\n",
            "other/x.yaml": "name: x\n",
            "top.yaml": "name: top\n",
        },
    )
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert load_yaml(read(c / "services/a/api.yaml")) == {"name": "api", "logging": {"level": "info"}}
    assert load_yaml(read(c / "services/a/b/worker.yaml")) == {
        "name": "worker",
        "logging": {"level": "info"},
    }
    assert json.loads(read(c / "services/a/c.json")) == {"name": "c"}
    assert read(c / "other/x.yaml") == "name: x\n"
    assert read(c / "top.yaml") == "name: top\n"
    assert res.events == [
        {"event": "file_updated", "file": "services/a/api.yaml", "rules_applied": ["m"]},
        {"event": "file_updated", "file": "services/a/b/worker.yaml", "rules_applied": ["m"]},
    ]


def test_merge_data_deep_json_overrides_and_lists(setup, run):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "**/*.json",
            "data": {"a": {"b": {"c": 2, "new": True}, "tags": ["z"]}, "top": None},
        }
    }
    before = {"a": {"b": {"c": 1, "keep": "k"}, "tags": ["x", "y"], "other": 5}, "z": 0}
    r, c = setup(rules, {"sub/f.json": json.dumps(before) + "\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "sub/f.json")) == {
        "a": {"b": {"c": 2, "keep": "k", "new": True}, "tags": ["z"], "other": 5},
        "z": 0,
        "top": None,
    }
    assert res.events == [{"event": "file_updated", "file": "sub/f.json", "rules_applied": ["m"]}]


def test_merge_data_into_toml(setup, run):
    rules = {
        "m": {"type": "merge_data", "glob": "*.toml", "data": {"server": {"host": "h"}, "extra": {"k": 1}}}
    }
    r, c = setup(rules, {"c.toml": "[server]\nport = 80\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert tomllib.loads(read(c / "c.toml")) == {"server": {"port": 80, "host": "h"}, "extra": {"k": 1}}
    assert res.events == [{"event": "file_updated", "file": "c.toml", "rules_applied": ["m"]}]


def test_mixed_rule_types_sequence(setup, run):
    rules = {
        "01_merge": {"type": "merge_data", "glob": "**/*", "data": {"db": {"hostname": "h"}}},
        "02_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        "03_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
    }
    r, c = setup(rules, {"app.json": json.dumps({"db": {"port": 1}}) + "\n"})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert json.loads(read(c / "app.json")) == {"db": {"port": 1, "host": "prod"}}
    assert res.events == [
        {
            "event": "file_updated",
            "file": "app.json",
            "rules_applied": ["01_merge", "02_rename", "03_replace"],
        }
    ]


# ---------------------------------------------------------------- files / formatting


def test_other_extensions_ignored(setup, run):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    files = {
        "notes.txt": '{"a": 1}\n',
        "data.xml": "<a>1</a>\n",
        "conf.cfg": "[s]\na = 1\n",
        "noext": '{"a": 1}\n',
    }
    r, c = setup(rules, files)
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    for name, content in files.items():
        assert read(c / name) == content


def test_no_matching_files_prints_nothing(setup, run):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    r, c = setup(rules, {})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""


def test_json_indentation_preserved(setup, run):
    rules = {"r": {"type": "replace_value", "key": "a.b", "value": 2}}
    before = json.dumps({"a": {"b": 1, "c": "x"}, "d": [1, 2]}, indent=4) + "\n"
    r, c = setup(rules, {"f.json": before})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    expected = json.dumps({"a": {"b": 2, "c": "x"}, "d": [1, 2]}, indent=4)
    assert read(c / "f.json").rstrip("\n") == expected


def test_output_is_valid_jsonl_one_object_per_line(setup, run):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    r, c = setup(rules, {"x.json": '{"a": 1}\n', "y/z.json": '{"a": 1}\n'})
    res = run(r, c)
    assert res.returncode == 0, res.stderr
    lines = [l for l in res.stdout.splitlines() if l.strip()]
    assert len(lines) == 2
    for line in lines:
        obj = json.loads(line)
        assert set(obj) == {"event", "file", "rules_applied"}
    assert sorted(e["file"] for e in res.events) == ["x.json", "y/z.json"]


# ---------------------------------------------------------------- errors


def test_rules_file_missing(tmp_path, run):
    configs = tmp_path / "configs"
    configs.mkdir()
    res = run(tmp_path / "nope.json", configs)
    assert res.returncode == 1
    assert res.stderr.strip().startswith("Error:")
    assert res.stdout == ""


def test_rules_file_invalid_json(tmp_path, run):
    rules = tmp_path / "rules.json"
    rules.write_text("{not json", encoding="utf-8")
    configs = tmp_path / "configs"
    configs.mkdir()
    res = run(rules, configs)
    assert res.returncode == 1
    assert res.stderr.strip().startswith("Error:")


def test_target_directory_missing(tmp_path, run):
    rules = tmp_path / "rules.json"
    rules.write_text("{}", encoding="utf-8")
    res = run(rules, tmp_path / "missing")
    assert res.returncode == 1
    assert res.stderr.strip().startswith("Error:")
    assert res.stdout == ""


def _assert_parse_error(setup, run, name, content):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    r, c = setup(rules, {name: content})
    res = run(r, c)
    assert res.returncode == 1
    assert res.stderr.strip().startswith("Error:")
    assert "broken" in res.stderr


def test_broken_json(setup, run):
    _assert_parse_error(setup, run, "broken.json", '{"a": 1,,}')


def test_broken_yaml(setup, run):
    _assert_parse_error(setup, run, "broken.yaml", "a: [1, 2\nb: : :\n  - x\n")


def test_broken_toml(setup, run):
    _assert_parse_error(setup, run, "broken.toml", "[server\ntimeout = = 30\n")


def test_broken_ini(setup, run):
    _assert_parse_error(setup, run, "broken.ini", "no section header here\na = 1\n")
