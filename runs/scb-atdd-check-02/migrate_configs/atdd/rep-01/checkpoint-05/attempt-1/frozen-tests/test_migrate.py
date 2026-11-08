import configparser
import json
import tomllib

import pytest

def load_yaml(path):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_toml(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


def load_ini(path):
    cp = configparser.ConfigParser()
    cp.read_string(path.read_text(encoding="utf-8"))
    return cp


# ---------------------------------------------------------------- examples


def test_example1_basic_json_transformations(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        }
    )
    f = write(
        "app.json",
        json.dumps({"environment": "development", "db": {"hostname": "localhost", "port": 5432}}, indent=2) + "\n",
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "environment": "production",
        "db": {"host": "localhost", "port": 5432},
    }
    assert r.events == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["prod_env", "rename_db_key"]}
    ]


def test_example2_deep_merge_yaml(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "add_logging_config": {
                "type": "merge_data",
                "glob": "**/*",
                "data": {
                    "logging": {"level": "info", "handlers": ["console", "file"]},
                    "cache": {"enabled": True},
                },
            }
        }
    )
    f = write(
        "config.yaml",
        "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n",
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    data = load_yaml(f)
    assert data == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }
    # key order of the original file is preserved, new keys appended
    assert list(data.keys()) == ["app", "logging", "cache"]
    assert list(data["logging"].keys()) == ["level", "format", "handlers"]
    assert r.events == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["add_logging_config"]}
    ]


def test_example3_multiple_files_recursive(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}})
    app = write("app.json", json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2) + "\n")
    api = write("services/api.yaml", "region: us-east-1\nport: 8080\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(app.read_text()) == {"region": "us-west-2", "name": "main-app"}
    assert load_yaml(api) == {"region": "us-west-2", "port": 8080}
    assert r.events == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["update_region"]},
        {"event": "file_updated", "file": "services/api.yaml", "rules_applied": ["update_region"]},
    ]


def test_example4_toml_and_ini(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}})
    toml_f = write("config.toml", "[server]\ntimeout = 30\nworkers = 4\n")
    ini_f = write("settings.ini", "[server]\ntimeout = 30\nworkers = 4\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_toml(toml_f) == {"server": {"timeout": 60, "workers": 4}}
    ini = load_ini(ini_f)
    assert ini.get("server", "timeout") == "60"
    assert ini.get("server", "workers") == "4"
    assert "timeout = 60" in ini_f.read_text()
    assert r.events == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["increase_timeout"]},
        {"event": "file_updated", "file": "settings.ini", "rules_applied": ["increase_timeout"]},
    ]


# ---------------------------------------------------------------- rule semantics


def test_rules_applied_in_lexicographic_order_rename_then_replace(run, workspace):
    _, configs, write, write_rules = workspace
    # Insert in non-lexicographic order on purpose.
    rules = write_rules(
        {
            "b_set_new": {"type": "replace_value", "key": "svc.new", "value": "set"},
            "a_rename": {"type": "rename_key", "old_key": "svc.old", "new_key": "svc.new"},
        }
    )
    f = write("x.json", json.dumps({"svc": {"old": "orig"}}, indent=2))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"svc": {"new": "set"}}
    assert r.events == [
        {"event": "file_updated", "file": "x.json", "rules_applied": ["a_rename", "b_set_new"]}
    ]


def test_rules_applied_in_lexicographic_order_replace_skipped_before_rename(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "b_rename": {"type": "rename_key", "old_key": "svc.old", "new_key": "svc.new"},
            "a_set_new": {"type": "replace_value", "key": "svc.new", "value": "set"},
        }
    )
    f = write("x.json", json.dumps({"svc": {"old": "orig"}}, indent=2))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"svc": {"new": "orig"}}
    assert r.events == [{"event": "file_updated", "file": "x.json", "rules_applied": ["b_rename"]}]


def test_missing_key_path_is_skipped_silently(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "r1": {"type": "replace_value", "key": "database.host", "value": "h"},
            "r2": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        }
    )
    original = '{\n  "name": "x",\n  "db": {\n    "port": 1\n  }\n}\n'
    f = write("app.json", original)
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


def test_partial_application_reports_only_effective_rules(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "a": {"type": "replace_value", "key": "missing.key", "value": 1},
            "b": {"type": "replace_value", "key": "present", "value": 2},
        }
    )
    f = write("c.json", json.dumps({"present": 1}))
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"present": 2}
    assert r.events == [{"event": "file_updated", "file": "c.json", "rules_applied": ["b"]}]


def test_replace_value_with_various_types(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "r_bool": {"type": "replace_value", "key": "a.flag", "value": True},
            "r_list": {"type": "replace_value", "key": "a.items", "value": [1, "two"]},
            "r_null": {"type": "replace_value", "key": "a.opt", "value": None},
            "r_obj": {"type": "replace_value", "key": "a.nested", "value": {"k": "v"}},
        }
    )
    f = write(
        "t.json",
        json.dumps({"a": {"flag": False, "items": [], "opt": "x", "nested": 5}}, indent=2),
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "a": {"flag": True, "items": [1, "two"], "opt": None, "nested": {"k": "v"}}
    }
    assert r.events[0]["rules_applied"] == ["r_bool", "r_list", "r_null", "r_obj"]


def test_rename_key_in_yaml_preserves_value(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"ren": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}})
    f = write("conf.yml", "db:\n  hostname: localhost\n  port: 5432\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_yaml(f) == {"db": {"host": "localhost", "port": 5432}}
    assert r.events == [{"event": "file_updated", "file": "conf.yml", "rules_applied": ["ren"]}]


def test_rename_key_in_toml(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"ren": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}})
    f = write("c.toml", 'title = "t"\n\n[db]\nhostname = "localhost"\nport = 5432\n')
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_toml(f) == {"title": "t", "db": {"host": "localhost", "port": 5432}}
    assert r.events == [{"event": "file_updated", "file": "c.toml", "rules_applied": ["ren"]}]


def test_rename_key_in_ini(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"ren": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}})
    f = write("c.ini", "[db]\nhostname = localhost\nport = 5432\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    ini = load_ini(f)
    assert ini.get("db", "host") == "localhost"
    assert not ini.has_option("db", "hostname")
    assert ini.get("db", "port") == "5432"
    assert r.events == [{"event": "file_updated", "file": "c.ini", "rules_applied": ["ren"]}]


# ---------------------------------------------------------------- merge_data


def test_merge_data_respects_glob_scope(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "log": {
                "type": "merge_data",
                "glob": "services/**/*.yaml",
                "data": {"logging": {"level": "info", "output": "stdout"}},
            }
        }
    )
    inside = write("services/backend/api.yaml", "name: api\n")
    wrong_ext = write("services/backend/api.json", '{"name": "api"}')
    outside = write("other/app.yaml", "name: app\n")
    wrong_ext_text = wrong_ext.read_text()
    outside_text = outside.read_text()
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_yaml(inside) == {"name": "api", "logging": {"level": "info", "output": "stdout"}}
    assert wrong_ext.read_text() == wrong_ext_text
    assert outside.read_text() == outside_text
    assert r.events == [
        {"event": "file_updated", "file": "services/backend/api.yaml", "rules_applied": ["log"]}
    ]


def test_merge_data_glob_by_file_name(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"m": {"type": "merge_data", "glob": "*.json", "data": {"added": 1}}})
    top = write("top.json", "{}")
    nested_yaml = write("top.yaml", "a: 1\n")
    nested_yaml_text = nested_yaml.read_text()
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(top.read_text()) == {"added": 1}
    assert nested_yaml.read_text() == nested_yaml_text
    assert r.events == [{"event": "file_updated", "file": "top.json", "rules_applied": ["m"]}]


def test_merge_data_double_star_matches_all_depths(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"m": {"type": "merge_data", "glob": "**/*", "data": {"x": {"y": 1}}}})
    a = write("a.json", json.dumps({"x": {"z": 2}}))
    b = write("d1/d2/b.toml", "[x]\nz = 2\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(a.read_text()) == {"x": {"z": 2, "y": 1}}
    assert load_toml(b) == {"x": {"z": 2, "y": 1}}
    assert r.events == [
        {"event": "file_updated", "file": "a.json", "rules_applied": ["m"]},
        {"event": "file_updated", "file": "d1/d2/b.toml", "rules_applied": ["m"]},
    ]


def test_merge_data_deep_nested_and_precedence(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "m": {
                "type": "merge_data",
                "glob": "**/*.json",
                "data": {"a": {"b": {"c": "new", "e": [9]}, "f": "scalar"}},
            }
        }
    )
    f = write(
        "sub/c.json",
        json.dumps({"a": {"b": {"c": "old", "d": "keep", "e": [1, 2]}, "f": {"was": "obj"}}, "g": 1}),
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {
        "a": {"b": {"c": "new", "d": "keep", "e": [9]}, "f": "scalar"},
        "g": 1,
    }
    assert r.events == [{"event": "file_updated", "file": "sub/c.json", "rules_applied": ["m"]}]


def test_mixed_rules_combined_order(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "03_replace": {"type": "replace_value", "key": "svc.port", "value": 9000},
            "01_merge": {"type": "merge_data", "glob": "**/*.yaml", "data": {"svc": {"port": 1}}},
            "02_rename": {"type": "rename_key", "old_key": "svc.name", "new_key": "svc.title"},
        }
    )
    f = write("s.yaml", "svc:\n  name: api\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_yaml(f) == {"svc": {"title": "api", "port": 9000}}
    assert r.events == [
        {"event": "file_updated", "file": "s.yaml", "rules_applied": ["01_merge", "02_rename", "03_replace"]}
    ]


# ---------------------------------------------------------------- files & formatting


def test_non_config_extensions_are_ignored(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules(
        {
            "r": {"type": "replace_value", "key": "region", "value": "new"},
            "m": {"type": "merge_data", "glob": "**/*", "data": {"added": True}},
        }
    )
    txt = write("notes.txt", "region: old\n")
    cfg = write("config.cfg", "[x]\nregion = old\n")
    junk = write("data.xml", "<not json>")
    before = {p: p.read_text() for p in (txt, cfg, junk)}
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    for p, content in before.items():
        assert p.read_text() == content


def test_no_matching_rules_prints_nothing(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "nope", "value": 1}})
    write("a.json", '{"x": 1}')
    write("b.yaml", "x: 1\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_output_is_valid_jsonl_without_extra_fields(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "x", "value": 2}})
    write("a.json", '{"x": 1}')
    write("b/c.yml", "x: 1\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert len(lines) == 2
    for line in lines:
        obj = json.loads(line)
        assert set(obj.keys()) == {"event", "file", "rules_applied"}
    assert sorted(e["file"] for e in r.events) == ["a.json", "b/c.yml"]


def test_json_indentation_preserved(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "db.port", "value": 6543}})
    f = write("four.json", '{\n    "db": {\n        "port": 5432\n    }\n}\n')
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    text = f.read_text()
    assert json.loads(text) == {"db": {"port": 6543}}
    assert '\n    "db": {' in text
    assert '\n        "port": 6543' in text


def test_toml_preserves_other_content(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "server.timeout", "value": 60}})
    f = write(
        "c.toml",
        'name = "svc"\n\n[server]\ntimeout = 30\nworkers = 4\n\n[db]\nhost = "localhost"\n',
    )
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert load_toml(f) == {
        "name": "svc",
        "server": {"timeout": 60, "workers": 4},
        "db": {"host": "localhost"},
    }
    text = f.read_text()
    assert "[server]" in text and "[db]" in text
    assert "timeout = 60" in text


def test_relative_target_dir_and_output_paths(run, workspace, tmp_path):
    rules_path, configs, write, write_rules = workspace
    write_rules({"r": {"type": "replace_value", "key": "k", "value": "v"}})
    write("deep/nested/x.json", '{"k": "old"}')
    r = run("rules.json", "configs", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "deep/nested/x.json", "rules_applied": ["r"]}]


# ---------------------------------------------------------------- errors


def test_error_rules_file_missing(run, workspace, tmp_path):
    _, configs, write, _ = workspace
    write("a.json", '{"x": 1}')
    r = run(tmp_path / "does_not_exist.json", configs)
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert "Error" in r.stderr
    assert r.stdout == ""


def test_error_rules_file_invalid_json(run, workspace):
    rules_path, configs, write, _ = workspace
    rules_path.write_text("{not valid json", encoding="utf-8")
    write("a.json", '{"x": 1}')
    r = run(rules_path, configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout == ""


def test_error_target_dir_missing(run, workspace, tmp_path):
    _, _, _, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "x", "value": 1}})
    r = run(rules, tmp_path / "missing_dir")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "missing_dir" in r.stderr


@pytest.mark.parametrize(
    "name,content",
    [
        ("broken.json", '{"a": 1,,}'),
        ("broken.yaml", "a: [1, 2\nb: : :\n"),
        ("broken.yml", "key: \"unterminated\n  - x: [\n"),
        ("broken.toml", "[server\ntimeout = = 30\n"),
        ("broken.ini", "no section header here\nkey = value\n"),
    ],
)
def test_error_unparseable_config_file(run, workspace, name, content):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "a", "value": 1}})
    write(name, content)
    r = run(rules, configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert name in r.stderr
