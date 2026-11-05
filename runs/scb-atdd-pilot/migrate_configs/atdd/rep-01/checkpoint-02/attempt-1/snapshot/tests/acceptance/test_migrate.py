import json

from conftest import load_ini, load_toml, load_yaml


def _event(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def _sorted_events(events):
    return sorted(events, key=lambda e: e["file"])


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_basic_transformations_json(workspace):
    workspace.write_rules(
        {
            "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        }
    )
    workspace.write(
        "app.json",
        json.dumps({"environment": "development", "db": {"hostname": "localhost", "port": 5432}}, indent=2) + "\n",
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", ["prod_env", "rename_db_key"])]
    data = json.loads(workspace.read("app.json"))
    assert data == {"environment": "production", "db": {"host": "localhost", "port": 5432}}
    # renamed key keeps its position
    assert list(data["db"].keys()) == ["host", "port"]


def test_example2_deep_merge_yaml(workspace):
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
    workspace.write(
        "config.yaml",
        "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n",
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.yaml", ["add_logging_config"])]
    data = load_yaml(workspace.read("config.yaml"))
    assert data == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }
    assert list(data.keys()) == ["app", "logging", "cache"]
    assert list(data["logging"].keys()) == ["level", "format", "handlers"]
    # stays YAML, not converted to JSON
    assert not workspace.read("config.yaml").lstrip().startswith("{")


def test_example3_multiple_files_recursive(workspace):
    workspace.write_rules({"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}})
    workspace.write("app.json", json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2) + "\n")
    workspace.write("services/api.yaml", "region: us-east-1\nport: 8080\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [
        _event("app.json", ["update_region"]),
        _event("services/api.yaml", ["update_region"]),
    ]
    assert json.loads(workspace.read("app.json")) == {"region": "us-west-2", "name": "main-app"}
    assert load_yaml(workspace.read("services/api.yaml")) == {"region": "us-west-2", "port": 8080}


def test_example4_toml_and_ini(workspace):
    workspace.write_rules({"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}})
    workspace.write("config.toml", "[server]\ntimeout = 30\nworkers = 4\n")
    workspace.write("settings.ini", "[server]\ntimeout = 30\nworkers = 4\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [
        _event("config.toml", ["increase_timeout"]),
        _event("settings.ini", ["increase_timeout"]),
    ]
    assert workspace.read("config.toml").strip() == "[server]\ntimeout = 60\nworkers = 4"
    assert workspace.read("settings.ini").strip() == "[server]\ntimeout = 60\nworkers = 4"
    assert load_toml(workspace.read("config.toml")) == {"server": {"timeout": 60, "workers": 4}}
    assert load_ini(workspace.read("settings.ini")) == {"server": {"timeout": "60", "workers": "4"}}


# ---------------------------------------------------------------------------
# Rule ordering and skipping
# ---------------------------------------------------------------------------


def test_rules_applied_in_lexicographic_order_rename_then_replace(workspace):
    # Declared out of order in the file; "a_rename" must run before "b_replace".
    workspace.rules.write_text(
        json.dumps(
            {
                "b_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
                "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
            }
        ),
        encoding="utf-8",
    )
    workspace.write("app.json", json.dumps({"db": {"hostname": "localhost"}}, indent=2))
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", ["a_rename", "b_replace"])]
    assert json.loads(workspace.read("app.json")) == {"db": {"host": "prod"}}


def test_rules_lexicographic_order_replace_before_rename_skips_missing(workspace):
    # "a_replace" runs first, when db.host doesn't exist yet -> skipped silently.
    workspace.write_rules(
        {
            "b_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
            "a_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
        }
    )
    workspace.write("app.json", json.dumps({"db": {"hostname": "localhost"}}, indent=2))
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", ["b_rename"])]
    assert json.loads(workspace.read("app.json")) == {"db": {"host": "localhost"}}


def test_missing_key_paths_are_skipped_silently(workspace):
    workspace.write_rules(
        {
            "r1": {"type": "replace_value", "key": "does.not.exist", "value": 1},
            "r2": {"type": "rename_key", "old_key": "nope", "new_key": "yes"},
        }
    )
    original = json.dumps({"a": 1, "b": {"c": 2}}, indent=2) + "\n"
    workspace.write("app.json", original)
    workspace.write("other.yaml", "a: 1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert r.stderr.strip() == ""
    assert workspace.read("app.json") == original
    assert workspace.read("other.yaml") == "a: 1\n"


def test_only_successful_rules_listed(workspace):
    workspace.write_rules(
        {
            "a_ok": {"type": "replace_value", "key": "x", "value": "new"},
            "b_missing": {"type": "replace_value", "key": "y.z", "value": "new"},
            "c_ok": {"type": "rename_key", "old_key": "w", "new_key": "v"},
        }
    )
    workspace.write("f.json", json.dumps({"x": "old", "w": 5}))
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("f.json", ["a_ok", "c_ok"])]
    assert json.loads(workspace.read("f.json")) == {"x": "new", "v": 5}


def test_no_files_modified_prints_nothing(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "missing", "value": 1}})
    workspace.write("a.json", "{}")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_empty_target_directory(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "k", "value": 1}})
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------


def test_unsupported_extensions_ignored(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "region", "value": "eu"}})
    workspace.write("notes.txt", '{"region": "us"}')
    workspace.write("data.cfg", "region = us\n")
    workspace.write("readme.md", "region: us\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert workspace.read("notes.txt") == '{"region": "us"}'
    assert workspace.read("data.cfg") == "region = us\n"
    assert workspace.read("readme.md") == "region: us\n"


def test_unsupported_unparsable_file_does_not_error(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "region", "value": "eu"}})
    workspace.write("junk.txt", "{{{ not : valid [[[")
    workspace.write("a.json", '{"region": "us"}')
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("a.json", ["r"])]


def test_yml_extension_and_deeply_nested_dirs(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "svc.port", "value": 9090}})
    workspace.write("a/b/c/deep.yml", "svc:\n  port: 80\n  name: x\n")
    workspace.write("a/b/c/deep.toml", "[svc]\nport = 80\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [
        _event("a/b/c/deep.toml", ["r"]),
        _event("a/b/c/deep.yml", ["r"]),
    ]
    assert load_yaml(workspace.read("a/b/c/deep.yml")) == {"svc": {"port": 9090, "name": "x"}}
    assert load_toml(workspace.read("a/b/c/deep.toml")) == {"svc": {"port": 9090}}


# ---------------------------------------------------------------------------
# replace_value / rename_key details
# ---------------------------------------------------------------------------


def test_replace_value_with_various_types_json(workspace):
    workspace.write_rules(
        {
            "a": {"type": "replace_value", "key": "s", "value": None},
            "b": {"type": "replace_value", "key": "t", "value": True},
            "c": {"type": "replace_value", "key": "u", "value": [1, 2]},
            "d": {"type": "replace_value", "key": "v", "value": {"nested": "obj"}},
            "e": {"type": "replace_value", "key": "w.x.y", "value": 1.5},
        }
    )
    workspace.write("f.json", json.dumps({"s": 1, "t": False, "u": "x", "v": 0, "w": {"x": {"y": 0}}}))
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("f.json", ["a", "b", "c", "d", "e"])]
    assert json.loads(workspace.read("f.json")) == {
        "s": None,
        "t": True,
        "u": [1, 2],
        "v": {"nested": "obj"},
        "w": {"x": {"y": 1.5}},
    }


def test_replace_value_does_not_create_missing_intermediate(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "db.host", "value": "x"}})
    workspace.write("f.yaml", "app: 1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert load_yaml(workspace.read("f.yaml")) == {"app": 1}


def test_rename_key_top_level_yaml(workspace):
    workspace.write_rules({"r": {"type": "rename_key", "old_key": "old", "new_key": "new"}})
    workspace.write("f.yaml", "first: 1\nold:\n  inner: 2\nlast: 3\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("f.yaml", ["r"])]
    data = load_yaml(workspace.read("f.yaml"))
    assert data == {"first": 1, "new": {"inner": 2}, "last": 3}


def test_rename_key_in_toml_and_ini(workspace):
    workspace.write_rules({"r": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}})
    workspace.write("c.toml", '[db]\nhostname = "localhost"\nport = 5432\n')
    workspace.write("c.ini", "[db]\nhostname = localhost\nport = 5432\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [_event("c.ini", ["r"]), _event("c.toml", ["r"])]
    assert load_toml(workspace.read("c.toml")) == {"db": {"host": "localhost", "port": 5432}}
    assert load_ini(workspace.read("c.ini")) == {"db": {"host": "localhost", "port": "5432"}}


def test_replace_value_ini_string(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "database.host", "value": "prod-db.example.com"}})
    workspace.write("db.ini", "[database]\nhost = localhost\nport = 5432\n\n[other]\nkey = value\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("db.ini", ["r"])]
    assert load_ini(workspace.read("db.ini")) == {
        "database": {"host": "prod-db.example.com", "port": "5432"},
        "other": {"key": "value"},
    }


# ---------------------------------------------------------------------------
# merge_data
# ---------------------------------------------------------------------------


def test_merge_data_glob_scopes_to_directory(workspace):
    workspace.write_rules(
        {
            "add_logging": {
                "type": "merge_data",
                "glob": "services/**",
                "data": {"logging": {"level": "info"}},
            }
        }
    )
    workspace.write("services/api/main.yaml", "name: api\n")
    workspace.write("root.yaml", "name: root\n")
    workspace.write("other/x.json", '{"name": "x"}')
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("services/api/main.yaml", ["add_logging"])]
    assert load_yaml(workspace.read("services/api/main.yaml")) == {"name": "api", "logging": {"level": "info"}}
    assert load_yaml(workspace.read("root.yaml")) == {"name": "root"}
    assert json.loads(workspace.read("other/x.json")) == {"name": "x"}


def test_merge_data_glob_scopes_to_extension(workspace):
    workspace.write_rules(
        {"m": {"type": "merge_data", "glob": "**/*.json", "data": {"added": True}}}
    )
    workspace.write("sub/a.json", '{"x": 1}')
    workspace.write("sub/a.yaml", "x: 1\n")
    workspace.write("sub/a.toml", "x = 1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("sub/a.json", ["m"])]
    assert json.loads(workspace.read("sub/a.json")) == {"x": 1, "added": True}
    assert load_yaml(workspace.read("sub/a.yaml")) == {"x": 1}


def test_merge_data_glob_by_filename(workspace):
    workspace.write_rules(
        {"m": {"type": "merge_data", "glob": "**/special.yaml", "data": {"flag": "on"}}}
    )
    workspace.write("x/special.yaml", "a: 1\n")
    workspace.write("x/normal.yaml", "a: 1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("x/special.yaml", ["m"])]
    assert load_yaml(workspace.read("x/special.yaml")) == {"a": 1, "flag": "on"}
    assert load_yaml(workspace.read("x/normal.yaml")) == {"a": 1}


def test_merge_data_deep_merge_json_overrides_and_preserves(workspace):
    workspace.write_rules(
        {
            "m": {
                "type": "merge_data",
                "glob": "*.json",
                "data": {"a": {"b": {"c": 2, "new": "n"}, "replaced": [9]}, "top": "new"},
            }
        }
    )
    workspace.write(
        "cfg.json",
        json.dumps({"a": {"b": {"c": 1, "keep": "k"}, "replaced": [1, 2, 3], "other": 1}, "top": "old", "z": 0}),
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("cfg.json", ["m"])]
    assert json.loads(workspace.read("cfg.json")) == {
        "a": {"b": {"c": 2, "keep": "k", "new": "n"}, "replaced": [9], "other": 1},
        "top": "new",
        "z": 0,
    }


def test_merge_data_into_toml_and_ini(workspace):
    workspace.write_rules(
        {"m": {"type": "merge_data", "glob": "**/*", "data": {"server": {"host": "0.0.0.0"}}}}
    )
    workspace.write("c.toml", "[server]\nport = 80\n")
    workspace.write("c.ini", "[server]\nport = 80\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert _sorted_events(r.events) == [_event("c.ini", ["m"]), _event("c.toml", ["m"])]
    assert load_toml(workspace.read("c.toml")) == {"server": {"port": 80, "host": "0.0.0.0"}}
    assert load_ini(workspace.read("c.ini")) == {"server": {"port": "80", "host": "0.0.0.0"}}


def test_merge_then_replace_combined_order(workspace):
    workspace.write_rules(
        {
            "a_merge": {"type": "merge_data", "glob": "**/*", "data": {"svc": {"port": 1}}},
            "b_replace": {"type": "replace_value", "key": "svc.port", "value": 2},
        }
    )
    workspace.write("s.yaml", "name: s\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("s.yaml", ["a_merge", "b_replace"])]
    assert load_yaml(workspace.read("s.yaml")) == {"name": "s", "svc": {"port": 2}}


# ---------------------------------------------------------------------------
# Format preservation
# ---------------------------------------------------------------------------


def test_json_indentation_preserved(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "a", "value": 2}})
    workspace.write("four.json", '{\n    "a": 1,\n    "b": {\n        "c": 3\n    }\n}\n')
    workspace.write("two.json", '{\n  "a": 1,\n  "b": {\n    "c": 3\n  }\n}\n')
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert workspace.read("four.json").strip() == '{\n    "a": 2,\n    "b": {\n        "c": 3\n    }\n}'
    assert workspace.read("two.json").strip() == '{\n  "a": 2,\n  "b": {\n    "c": 3\n  }\n}'


def test_yaml_stays_block_style(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "db.port", "value": 6543}})
    workspace.write("c.yaml", "db:\n  host: localhost\n  port: 5432\nname: app\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert workspace.read("c.yaml").strip() == "db:\n  host: localhost\n  port: 6543\nname: app"


def test_unmodified_files_left_untouched(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "only_here", "value": 1}})
    workspace.write("hit.json", '{"only_here": 0}')
    untouched = '{\n      "weird":   "spacing"\n}\n'
    workspace.write("miss.json", untouched)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("hit.json", ["r"])]
    assert workspace.read("miss.json") == untouched


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def test_rules_file_not_found(workspace, run):
    r = run([workspace.root / "missing_rules.json", workspace.configs])
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "missing_rules.json" in r.stderr
    assert r.stdout == ""


def test_rules_file_invalid_json(workspace):
    workspace.rules.write_text("{not json", encoding="utf-8")
    workspace.write("a.json", '{"x": 1}')
    r = workspace.migrate()
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout == ""


def test_target_directory_not_found(workspace, run):
    workspace.write_rules({"r": {"type": "replace_value", "key": "x", "value": 1}})
    r = run([workspace.rules, workspace.root / "nope_dir"])
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "nope_dir" in r.stderr
    assert r.stdout == ""


def _assert_parse_error(workspace, rel, content):
    workspace.write_rules({"r": {"type": "replace_value", "key": "x", "value": 1}})
    workspace.write(rel, content)
    r = workspace.migrate()
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert rel.split("/")[-1] in r.stderr


def test_broken_json_errors(workspace):
    _assert_parse_error(workspace, "broken.json", '{"x": 1,,,')


def test_broken_yaml_errors(workspace):
    _assert_parse_error(workspace, "sub/broken.yaml", "a: [1, 2\nb: : :\n  - x\n")


def test_broken_toml_errors(workspace):
    _assert_parse_error(workspace, "broken.toml", "[server\ntimeout = = 30\n")


def test_broken_ini_errors(workspace):
    _assert_parse_error(workspace, "broken.ini", "this line has no section header\nkey = value\n")
