import json

from conftest import (
    load_ini,
    load_toml,
    load_yaml,
    run_migrate,
    write_rules,
    write_tree,
)


def by_file(events):
    return sorted(events, key=lambda e: e["file"])


# ---------------------------------------------------------------- examples


def test_example1_replace_and_rename_json(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    })
    write_tree(configs, {"app.json": json.dumps(
        {"environment": "development", "db": {"hostname": "localhost", "port": 5432}}, indent=2)})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "app.json").read_text()) == {
        "environment": "production", "db": {"host": "localhost", "port": 5432}}
    assert r.events == [{"event": "file_updated", "file": "app.json",
                         "rules_applied": ["prod_env", "rename_db_key"]}]


def test_example2_deep_merge_yaml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "add_logging_config": {
            "type": "merge_data", "glob": "**/*",
            "data": {"logging": {"level": "info", "handlers": ["console", "file"]},
                     "cache": {"enabled": True}},
        }
    })
    write_tree(configs, {"config.yaml":
                         "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    data = load_yaml(configs / "config.yaml")
    assert data == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }
    assert list(data.keys()) == ["app", "logging", "cache"]
    assert r.events == [{"event": "file_updated", "file": "config.yaml",
                         "rules_applied": ["add_logging_config"]}]


def test_example3_multiple_files_recursive(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}})
    write_tree(configs, {
        "app.json": json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2),
        "services/api.yaml": "region: us-east-1\nport: 8080\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "app.json").read_text()) == {"region": "us-west-2", "name": "main-app"}
    assert load_yaml(configs / "services/api.yaml") == {"region": "us-west-2", "port": 8080}
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["update_region"]},
        {"event": "file_updated", "file": "services/api.yaml", "rules_applied": ["update_region"]},
    ]


def test_example4_toml_and_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}})
    write_tree(configs, {
        "config.toml": "[server]\ntimeout = 30\nworkers = 4\n",
        "settings.ini": "[server]\ntimeout = 30\nworkers = 4\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "config.toml") == {"server": {"timeout": 60, "workers": 4}}
    assert load_ini(configs / "settings.ini") == {"server": {"timeout": "60", "workers": "4"}}
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["increase_timeout"]},
        {"event": "file_updated", "file": "settings.ini", "rules_applied": ["increase_timeout"]},
    ]


# ---------------------------------------------------------------- ordering


def test_rules_applied_in_lexicographic_order_not_file_order(workspace):
    tmp, configs = workspace
    # Written in reverse order; "a_replace" must run before "b_rename".
    rules_text = json.dumps({
        "b_rename": {"type": "rename_key", "old_key": "x", "new_key": "y"},
        "a_replace": {"type": "replace_value", "key": "x", "value": "new"},
    })
    (tmp / "rules.json").write_text(rules_text)
    write_tree(configs, {"c.json": json.dumps({"x": "old"})})

    r = run_migrate(tmp / "rules.json", configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "c.json").read_text()) == {"y": "new"}
    assert r.events == [{"event": "file_updated", "file": "c.json",
                         "rules_applied": ["a_replace", "b_rename"]}]


def test_later_rule_sees_result_of_earlier_rule(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "z_replace": {"type": "replace_value", "key": "y", "value": 2},
        "a_rename": {"type": "rename_key", "old_key": "x", "new_key": "y"},
    })
    write_tree(configs, {"c.json": json.dumps({"x": 1})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "c.json").read_text()) == {"y": 2}
    assert r.events[0]["rules_applied"] == ["a_rename", "z_replace"]


# ---------------------------------------------------------------- skipping


def test_missing_key_path_skipped_silently_and_file_untouched(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r1": {"type": "replace_value", "key": "database.host", "value": "h"},
        "r2": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    })
    original = '{\n  "database": {"port": 1},\n  "db": {"host": "x"}\n}\n'
    write_tree(configs, {"a.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "a.json").read_text() == original


def test_only_successful_rules_listed(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a_missing": {"type": "replace_value", "key": "nope.deep", "value": 1},
        "b_present": {"type": "replace_value", "key": "name", "value": "new"},
        "c_missing_rename": {"type": "rename_key", "old_key": "ghost", "new_key": "spirit"},
    })
    write_tree(configs, {"a.json": json.dumps({"name": "old"})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["b_present"]}]
    assert json.loads((configs / "a.json").read_text()) == {"name": "new"}


def test_unmodified_files_produce_no_event(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "region", "value": "eu"}})
    write_tree(configs, {
        "has.json": json.dumps({"region": "us"}),
        "hasnot.json": json.dumps({"other": 1}),
        "sub/hasnot.yaml": "other: 1\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "has.json", "rules_applied": ["r"]}]


def test_other_extensions_ignored(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "region", "value": "eu"},
        "m": {"type": "merge_data", "glob": "**", "data": {"added": True}},
    })
    txt = '{"region": "us"}'
    broken = "{{{ not parseable: [ "
    write_tree(configs, {"notes.txt": txt, "README.md": broken, "conf.cfg": broken, "noext": broken})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "notes.txt").read_text() == txt
    assert (configs / "README.md").read_text() == broken


def test_empty_directory_prints_nothing(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "a", "value": 1}})
    r = run_migrate(rules, configs)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


# ---------------------------------------------------------------- replace_value


def test_replace_deeply_nested_value_with_various_types(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a": {"type": "replace_value", "key": "a.b.c", "value": {"obj": [1, 2]}},
        "b": {"type": "replace_value", "key": "flag", "value": False},
        "c": {"type": "replace_value", "key": "nothing", "value": None},
    })
    write_tree(configs, {
        "x.json": json.dumps({"a": {"b": {"c": 1, "d": 2}}, "flag": True, "nothing": "x"}),
        "y.yml": "a:\n  b:\n    c: 1\n    d: 2\nflag: true\nnothing: x\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    expected = {"a": {"b": {"c": {"obj": [1, 2]}, "d": 2}}, "flag": False, "nothing": None}
    assert json.loads((configs / "x.json").read_text()) == expected
    assert load_yaml(configs / "y.yml") == expected
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "x.json", "rules_applied": ["a", "b", "c"]},
        {"event": "file_updated", "file": "y.yml", "rules_applied": ["a", "b", "c"]},
    ]


def test_replace_toml_preserves_other_types(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "server.http.host", "value": "0.0.0.0"}})
    write_tree(configs, {"s.toml": (
        'title = "svc"\n\n[server]\nenabled = true\nratio = 1.5\n\n'
        '[server.http]\nhost = "localhost"\nports = [80, 443]\n')})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "s.toml") == {
        "title": "svc",
        "server": {"enabled": True, "ratio": 1.5,
                   "http": {"host": "0.0.0.0", "ports": [80, 443]}},
    }
    assert r.events == [{"event": "file_updated", "file": "s.toml", "rules_applied": ["r"]}]


def test_ini_replace_string_and_rename(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a": {"type": "replace_value", "key": "database.host", "value": "prod-db"},
        "b": {"type": "rename_key", "old_key": "database.user", "new_key": "database.username"},
    })
    write_tree(configs, {"db.ini": "[database]\nhost = localhost\nuser = admin\n\n[other]\nk = v\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_ini(configs / "db.ini") == {
        "database": {"host": "prod-db", "username": "admin"}, "other": {"k": "v"}}
    assert r.events == [{"event": "file_updated", "file": "db.ini", "rules_applied": ["a", "b"]}]


# ---------------------------------------------------------------- rename_key


def test_rename_preserves_nested_value_yaml_and_toml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "rename_key", "old_key": "svc.old", "new_key": "svc.new"}})
    write_tree(configs, {
        "a.yaml": "svc:\n  old:\n    x: 1\n    y: [a, b]\n  keep: 2\n",
        "b.toml": "[svc]\nkeep = 2\n\n[svc.old]\nx = 1\ny = [\"a\", \"b\"]\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    expected = {"svc": {"new": {"x": 1, "y": ["a", "b"]}, "keep": 2}}
    assert load_yaml(configs / "a.yaml") == expected
    assert load_toml(configs / "b.toml") == expected
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "a.yaml", "rules_applied": ["r"]},
        {"event": "file_updated", "file": "b.toml", "rules_applied": ["r"]},
    ]


def test_rename_top_level_key(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "rename_key", "old_key": "env", "new_key": "environment"}})
    write_tree(configs, {"a.json": json.dumps({"env": "dev", "other": 1})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "a.json").read_text()) == {"environment": "dev", "other": 1}
    assert r.events == [{"event": "file_updated", "file": "a.json", "rules_applied": ["r"]}]


# ---------------------------------------------------------------- merge_data


def test_merge_glob_scopes_files(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "m": {"type": "merge_data", "glob": "services/**/*.yaml",
              "data": {"logging": {"level": "info", "output": "stdout"}}}})
    write_tree(configs, {
        "services/api/api.yaml": "name: api\n",
        "services/api/api.json": json.dumps({"name": "api"}),
        "root.yaml": "name: root\n",
        "other/services.yaml": "name: other\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "services/api/api.yaml") == {
        "name": "api", "logging": {"level": "info", "output": "stdout"}}
    assert json.loads((configs / "services/api/api.json").read_text()) == {"name": "api"}
    assert load_yaml(configs / "root.yaml") == {"name": "root"}
    assert load_yaml(configs / "other/services.yaml") == {"name": "other"}
    assert r.events == [{"event": "file_updated", "file": "services/api/api.yaml",
                         "rules_applied": ["m"]}]


def test_merge_glob_by_extension_and_name(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a_json_only": {"type": "merge_data", "glob": "*.json", "data": {"kind": "json"}},
        "b_by_name": {"type": "merge_data", "glob": "special.*", "data": {"special": True}},
    })
    write_tree(configs, {
        "app.json": json.dumps({"x": 1}),
        "special.json": json.dumps({"x": 2}),
        "special.toml": "x = 3\n",
        "plain.toml": "x = 4\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "app.json").read_text()) == {"x": 1, "kind": "json"}
    assert json.loads((configs / "special.json").read_text()) == {"x": 2, "kind": "json", "special": True}
    assert load_toml(configs / "special.toml") == {"x": 3, "special": True}
    assert load_toml(configs / "plain.toml") == {"x": 4}
    assert by_file(r.events) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["a_json_only"]},
        {"event": "file_updated", "file": "special.json", "rules_applied": ["a_json_only", "b_by_name"]},
        {"event": "file_updated", "file": "special.toml", "rules_applied": ["b_by_name"]},
    ]


def test_merge_is_deep_and_merge_values_win(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "m": {"type": "merge_data", "glob": "**/*", "data": {
            "a": {"b": {"c": "new", "e": 5}, "list": ["z"]},
            "scalar_to_obj": {"k": 1},
            "top": "added",
        }}})
    write_tree(configs, {"nested/deep/c.json": json.dumps({
        "a": {"b": {"c": "old", "d": 4}, "list": ["x", "y"], "keep": True},
        "scalar_to_obj": "s",
        "untouched": [1, 2],
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "nested/deep/c.json").read_text()) == {
        "a": {"b": {"c": "new", "d": 4, "e": 5}, "list": ["z"], "keep": True},
        "scalar_to_obj": {"k": 1},
        "untouched": [1, 2],
        "top": "added",
    }
    assert r.events == [{"event": "file_updated", "file": "nested/deep/c.json",
                         "rules_applied": ["m"]}]


def test_merge_into_toml_creates_tables(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "m": {"type": "merge_data", "glob": "*.toml",
              "data": {"server": {"timeout": 10}, "logging": {"level": "info"}}}})
    write_tree(configs, {"c.toml": "[server]\nport = 80\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "c.toml") == {
        "server": {"port": 80, "timeout": 10}, "logging": {"level": "info"}}
    assert r.events == [{"event": "file_updated", "file": "c.toml", "rules_applied": ["m"]}]


def test_merge_into_ini_sections(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "m": {"type": "merge_data", "glob": "*.ini",
              "data": {"server": {"timeout": "10"}, "logging": {"level": "info"}}}})
    write_tree(configs, {"c.ini": "[server]\nport = 80\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_ini(configs / "c.ini") == {
        "server": {"port": "80", "timeout": "10"}, "logging": {"level": "info"}}
    assert r.events == [{"event": "file_updated", "file": "c.ini", "rules_applied": ["m"]}]


# ---------------------------------------------------------------- formatting


def test_json_indentation_preserved(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "db.port", "value": 1}})
    write_tree(configs, {"a.json": json.dumps({"name": "n", "db": {"port": 5432}}, indent=4) + "\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    text = (configs / "a.json").read_text()
    assert json.loads(text) == {"name": "n", "db": {"port": 1}}
    lines = text.splitlines()
    assert '    "name": "n",' in lines
    assert '        "port": 1' in lines


def test_json_key_order_preserved(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "m", "value": 0}})
    write_tree(configs, {"a.json": json.dumps({"z": 1, "m": 2, "a": 3}, indent=2)})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert list(json.loads((configs / "a.json").read_text()).keys()) == ["z", "m", "a"]


def test_unicode_content_preserved(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "greeting", "value": "héllo wörld ✓"}})
    write_tree(configs, {
        "a.json": json.dumps({"greeting": "hi", "name": "café"}, ensure_ascii=False),
        "b.yaml": "greeting: hi\nname: café\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert json.loads((configs / "a.json").read_text(encoding="utf-8")) == {
        "greeting": "héllo wörld ✓", "name": "café"}
    assert load_yaml(configs / "b.yaml") == {"greeting": "héllo wörld ✓", "name": "café"}


# ---------------------------------------------------------------- output


def test_output_is_valid_jsonl_with_exact_fields(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "k", "value": "v"}})
    write_tree(configs, {f"d{i}/f{i}.json": json.dumps({"k": i}) for i in range(3)})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert len(lines) == 3
    for line in lines:
        ev = json.loads(line)
        assert set(ev.keys()) == {"event", "file", "rules_applied"}
    assert sorted(e["file"] for e in r.events) == ["d0/f0.json", "d1/f1.json", "d2/f2.json"]


def test_relative_target_dir_paths(workspace):
    tmp, configs = workspace
    write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "k", "value": "v"}})
    write_tree(configs, {"sub/a.json": json.dumps({"k": 1})})

    r = run_migrate("rules.json", "configs", cwd=tmp)

    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "sub/a.json", "rules_applied": ["r"]}]


# ---------------------------------------------------------------- errors


def test_missing_rules_file(workspace):
    tmp, configs = workspace
    r = run_migrate(tmp / "nope.json", configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout == ""


def test_invalid_rules_json(workspace):
    tmp, configs = workspace
    (tmp / "rules.json").write_text("{not json")
    write_tree(configs, {"a.json": json.dumps({"k": 1})})
    r = run_migrate(tmp / "rules.json", configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout == ""


def test_missing_target_directory(workspace):
    tmp, _ = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "k", "value": 1}})
    r = run_migrate(rules, tmp / "does_not_exist")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout == ""


def _assert_parse_error(workspace, name, content):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {"r": {"type": "replace_value", "key": "k", "value": 1}})
    write_tree(configs, {"sub/" + name: content})
    r = run_migrate(rules, configs)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert name in r.stderr


def test_broken_json_file(workspace):
    _assert_parse_error(workspace, "broken.json", '{"k": 1,,}')


def test_broken_yaml_file(workspace):
    _assert_parse_error(workspace, "broken.yaml", "k: [1, 2\n  - : : x\n")


def test_broken_yml_file(workspace):
    _assert_parse_error(workspace, "broken.yml", "a:\n  b: 1\n c: 2\n")


def test_broken_toml_file(workspace):
    _assert_parse_error(workspace, "broken.toml", "[server\ntimeout = = 30\n")


def test_broken_ini_file(workspace):
    _assert_parse_error(workspace, "broken.ini", "no section header here\nkey = value\n")
