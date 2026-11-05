import configparser
import json
import re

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


def load_ini(text):
    cp = configparser.ConfigParser()
    cp.read_string(text)
    return cp


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


# ---------------------------------------------------------------- examples


def test_example1_basic_json(run, workspace):
    workspace.write_rules(
        {
            "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        }
    )
    f = workspace.write_file(
        "app.json",
        '{\n  "environment": "development",\n  "db": {\n    "hostname": "localhost",\n    "port": 5432\n  }\n}\n',
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["prod_env", "rename_db_key"])]
    assert json.loads(f.read_text()) == {
        "environment": "production",
        "db": {"host": "localhost", "port": 5432},
    }


def test_example2_deep_merge_yaml(run, workspace):
    workspace.write_rules(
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
    f = workspace.write_file(
        "config.yaml",
        "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n",
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("config.yaml", ["add_logging_config"])]
    assert load_yaml(f.read_text()) == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }


def test_example3_multiple_files_recursive(run, workspace):
    workspace.write_rules(
        {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}
    )
    a = workspace.write_file("app.json", '{\n  "region": "us-east-1",\n  "name": "main-app"\n}\n')
    b = workspace.write_file("services/api.yaml", "region: us-east-1\nport: 8080\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    events = r.events
    assert len(events) == 2
    assert sorted(events, key=lambda e: e["file"]) == [
        ev("app.json", ["update_region"]),
        ev("services/api.yaml", ["update_region"]),
    ]
    assert json.loads(a.read_text()) == {"region": "us-west-2", "name": "main-app"}
    assert load_yaml(b.read_text()) == {"region": "us-west-2", "port": 8080}


def test_example4_toml_and_ini(run, workspace):
    workspace.write_rules(
        {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    )
    t = workspace.write_file("config.toml", "[server]\ntimeout = 30\nworkers = 4\n")
    i = workspace.write_file("settings.ini", "[server]\ntimeout = 30\nworkers = 4\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert sorted(r.events, key=lambda e: e["file"]) == [
        ev("config.toml", ["increase_timeout"]),
        ev("settings.ini", ["increase_timeout"]),
    ]
    ttext = t.read_text()
    assert re.search(r"^timeout\s*=\s*60\s*$", ttext, re.M)
    assert load_toml(ttext) == {"server": {"timeout": 60, "workers": 4}}
    itext = i.read_text()
    cp = load_ini(itext)
    assert cp.get("server", "timeout") == "60"
    assert cp.get("server", "workers") == "4"
    assert re.search(r"^\[server\]\s*$", itext, re.M)


def test_yaml_textual_output_example2(run, workspace):
    """Plain-text check of the merged YAML (no YAML library needed)."""
    workspace.write_rules(
        {
            "m": {
                "type": "merge_data",
                "glob": "*.yaml",
                "data": {"logging": {"level": "info"}},
            }
        }
    )
    f = workspace.write_file("config.yaml", "app: myapp\nlogging:\n  level: debug\n  format: json\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    text = f.read_text()
    assert re.search(r"^app: myapp\s*$", text, re.M)
    assert re.search(r"^  level: info\s*$", text, re.M)
    assert re.search(r"^  format: json\s*$", text, re.M)
    assert "debug" not in text


# ---------------------------------------------------------------- ordering


def test_rules_applied_in_lexicographic_order(run, workspace):
    # Rules file lists them out of order; "a_rename" must run before "b_replace".
    workspace.rules.write_text(
        json.dumps(
            {
                "b_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
                "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
            }
        )
    )
    f = workspace.write_file("app.json", '{"db": {"hostname": "localhost"}}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["a_rename", "b_replace"])]
    assert json.loads(f.read_text()) == {"db": {"host": "prod"}}


def test_order_means_replace_before_rename_skips_replace(run, workspace):
    workspace.write_rules(
        {
            "a_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
            "b_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        }
    )
    f = workspace.write_file("app.json", '{"db": {"hostname": "localhost"}}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["b_rename"])]
    assert json.loads(f.read_text()) == {"db": {"host": "localhost"}}


# ---------------------------------------------------------------- skipping


def test_missing_key_skipped_silently_and_no_output(run, workspace):
    workspace.write_rules(
        {
            "r1": {"type": "replace_value", "key": "nope.missing", "value": 1},
            "r2": {"type": "rename_key", "old_key": "absent", "new_key": "other"},
        }
    )
    original = '{\n  "a": 1\n}\n'
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert f.read_text() == original


def test_replace_through_non_object_is_skipped(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "a.b", "value": 1}})
    original = '{"a": "scalar"}'
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert json.loads(f.read_text()) == {"a": "scalar"}


def test_only_matching_files_reported(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "x", "value": 2}})
    a = workspace.write_file("has.json", '{"x": 1}')
    workspace.write_file("hasnot.json", '{"y": 1}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("has.json", ["r"])]
    assert json.loads(a.read_text()) == {"x": 2}


def test_rules_applied_lists_only_effective_rules(run, workspace):
    workspace.write_rules(
        {
            "a": {"type": "replace_value", "key": "x", "value": 2},
            "b": {"type": "replace_value", "key": "missing", "value": 3},
            "c": {"type": "rename_key", "old_key": "y", "new_key": "z"},
        }
    )
    f = workspace.write_file("app.json", '{"x": 1, "y": 5}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["a", "c"])]
    assert json.loads(f.read_text()) == {"x": 2, "z": 5}


def test_empty_rules_prints_nothing(run, workspace):
    workspace.write_rules({})
    original = '{"x": 1}'
    f = workspace.write_file("app.json", original)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert f.read_text() == original


def test_non_config_extensions_ignored(run, workspace):
    workspace.write_rules(
        {"m": {"type": "merge_data", "glob": "**/*", "data": {"k": "v"}}}
    )
    txt = workspace.write_file("notes.txt", "this is { not valid anything: [")
    cfg = workspace.write_file("config.cfg", "x = 1\n")
    j = workspace.write_file("a.json", "{}")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["m"])]
    assert txt.read_text() == "this is { not valid anything: ["
    assert cfg.read_text() == "x = 1\n"
    assert json.loads(j.read_text()) == {"k": "v"}


def test_yml_extension_supported(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "a", "value": "new"}})
    f = workspace.write_file("x.yml", "a: old\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("x.yml", ["r"])]
    assert re.search(r"^a: ['\"]?new['\"]?\s*$", f.read_text(), re.M)


# ---------------------------------------------------------------- value types


def test_replace_with_complex_values_json(run, workspace):
    workspace.write_rules(
        {
            "a": {"type": "replace_value", "key": "obj", "value": {"n": [1, 2], "b": False}},
            "b": {"type": "replace_value", "key": "nul", "value": None},
            "c": {"type": "replace_value", "key": "deep.er.est", "value": 3.5},
        }
    )
    f = workspace.write_file(
        "app.json", '{"obj": 1, "nul": "x", "deep": {"er": {"est": 0, "keep": true}}}'
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("app.json", ["a", "b", "c"])]
    assert json.loads(f.read_text()) == {
        "obj": {"n": [1, 2], "b": False},
        "nul": None,
        "deep": {"er": {"est": 3.5, "keep": True}},
    }


def test_rename_preserves_complex_value_yaml(run, workspace):
    workspace.write_rules(
        {"r": {"type": "rename_key", "old_key": "svc.opts", "new_key": "svc.options"}}
    )
    f = workspace.write_file(
        "s.yaml", "svc:\n  name: api\n  opts:\n    retries: 3\n    hosts:\n    - a\n    - b\n"
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("s.yaml", ["r"])]
    assert load_yaml(f.read_text()) == {
        "svc": {"name": "api", "options": {"retries": 3, "hosts": ["a", "b"]}}
    }


def test_toml_nested_rename_and_replace(run, workspace):
    workspace.write_rules(
        {
            "a": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
            "b": {"type": "replace_value", "key": "db.port", "value": 6543},
            "c": {"type": "replace_value", "key": "title", "value": "prod"},
        }
    )
    f = workspace.write_file(
        "c.toml", 'title = "dev"\n\n[db]\nhostname = "localhost"\nport = 5432\n'
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("c.toml", ["a", "b", "c"])]
    assert load_toml(f.read_text()) == {
        "title": "prod",
        "db": {"host": "localhost", "port": 6543},
    }


def test_ini_rename_and_merge(run, workspace):
    workspace.write_rules(
        {
            "a": {"type": "rename_key", "old_key": "server.timeout", "new_key": "server.read_timeout"},
            "b": {
                "type": "merge_data",
                "glob": "*.ini",
                "data": {"server": {"workers": "8"}, "logging": {"level": "info"}},
            },
        }
    )
    f = workspace.write_file("s.ini", "[server]\ntimeout = 30\nworkers = 4\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("s.ini", ["a", "b"])]
    cp = load_ini(f.read_text())
    assert dict(cp["server"]) == {"read_timeout": "30", "workers": "8"}
    assert dict(cp["logging"]) == {"level": "info"}


# ---------------------------------------------------------------- merge_data


def test_merge_glob_scoping(run, workspace):
    workspace.write_rules(
        {
            "add_logging": {
                "type": "merge_data",
                "glob": "services/**/*.yaml",
                "data": {"logging": {"level": "info"}},
            }
        }
    )
    hit = workspace.write_file("services/api/api.yaml", "name: api\n")
    miss_dir = workspace.write_file("other/api/api.yaml", "name: other\n")
    miss_ext = workspace.write_file("services/api/api.json", '{"name": "j"}')
    miss_root = workspace.write_file("root.yaml", "name: root\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("services/api/api.yaml", ["add_logging"])]
    assert load_yaml(hit.read_text()) == {"name": "api", "logging": {"level": "info"}}
    assert miss_dir.read_text() == "name: other\n"
    assert miss_ext.read_text() == '{"name": "j"}'
    assert miss_root.read_text() == "name: root\n"


def test_merge_glob_by_extension(run, workspace):
    workspace.write_rules(
        {"m": {"type": "merge_data", "glob": "*.json", "data": {"added": True}}}
    )
    j = workspace.write_file("a.json", '{"x": 1}')
    y = workspace.write_file("a.yaml", "x: 1\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("a.json", ["m"])]
    assert json.loads(j.read_text()) == {"x": 1, "added": True}
    assert y.read_text() == "x: 1\n"


def test_deep_merge_json_semantics(run, workspace):
    workspace.write_rules(
        {
            "m": {
                "type": "merge_data",
                "glob": "**/*",
                "data": {
                    "a": {"b": {"c": 2, "new": "n"}},
                    "scalar_to_obj": {"k": 1},
                    "obj_to_scalar": 5,
                    "list": [9],
                },
            }
        }
    )
    f = workspace.write_file(
        "deep/x.json",
        json.dumps(
            {
                "a": {"b": {"c": 1, "d": 1}, "e": 1},
                "scalar_to_obj": "s",
                "obj_to_scalar": {"z": 1},
                "list": [1, 2, 3],
                "untouched": True,
            }
        ),
    )
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [ev("deep/x.json", ["m"])]
    assert json.loads(f.read_text()) == {
        "a": {"b": {"c": 2, "d": 1, "new": "n"}, "e": 1},
        "scalar_to_obj": {"k": 1},
        "obj_to_scalar": 5,
        "list": [9],
        "untouched": True,
    }


# ---------------------------------------------------------------- formatting


def test_json_indentation_preserved(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "a.b", "value": 2}})
    f = workspace.write_file("x.json", '{\n    "a": {\n        "b": 1\n    }\n}\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    text = f.read_text()
    assert json.loads(text) == {"a": {"b": 2}}
    assert '\n    "a": {' in text
    assert '\n        "b": 2' in text


def test_json_key_order_preserved(run, workspace):
    workspace.write_rules(
        {"r": {"type": "rename_key", "old_key": "b", "new_key": "bb"}}
    )
    f = workspace.write_file("x.json", '{\n  "z": 1,\n  "b": 2,\n  "a": 3\n}\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    data = json.loads(f.read_text())
    assert data == {"z": 1, "bb": 2, "a": 3}
    assert list(data.keys())[0] == "z"
    assert list(data.keys())[-1] == "a"


def test_yaml_key_order_preserved(run, workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "m", "value": 9}})
    f = workspace.write_file("x.yaml", "z: 1\nm: 2\na: 3\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    lines = [l for l in f.read_text().splitlines() if l.strip()]
    assert lines == ["z: 1", "m: 9", "a: 3"]


# ---------------------------------------------------------------- errors


def test_error_rules_file_missing(run, workspace):
    r = run(workspace.root / "nope.json", workspace.configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "rules file not found" in r.stderr
    assert r.stdout.strip() == ""


def test_error_rules_file_invalid_json(run, workspace):
    workspace.rules.write_text("{not json")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout.strip() == ""


def test_error_target_dir_missing(run, workspace):
    workspace.write_rules({})
    r = run(workspace.rules, workspace.root / "missing_dir")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "target directory not found" in r.stderr


@pytest.mark.parametrize(
    "name,content",
    [
        ("broken.json", '{"a": 1,,}'),
        ("broken.yaml", "a: [1, 2\nb: : :\n"),
        ("broken.toml", "[server\ntimeout = = 30\n"),
        ("broken.ini", "no section header\nkey = value\n"),
    ],
)
def test_error_unparseable_config(run, workspace, name, content):
    workspace.write_rules({"r": {"type": "replace_value", "key": "a", "value": 1}})
    workspace.write_file(name, content)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "failed to parse" in r.stderr
    assert name in r.stderr
