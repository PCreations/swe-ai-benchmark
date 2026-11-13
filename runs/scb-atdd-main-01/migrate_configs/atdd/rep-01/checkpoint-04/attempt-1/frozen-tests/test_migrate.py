import configparser
import json
import tomllib

import pytest

from conftest import events, run_migrate


class _LazyYaml:
    def safe_load(self, text):
        mod = pytest.importorskip("yaml")
        return mod.safe_load(text)


yaml = _LazyYaml()


def by_file(evts):
    return {e["file"]: e for e in evts}


# ---------- Example 1 ----------

def test_example1_replace_and_rename_json(setup):
    rules = {
        "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    src = json.dumps(
        {"environment": "development", "db": {"hostname": "localhost", "port": 5432}}, indent=2
    )
    rules_path, target = setup(rules, {"app.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    data = json.loads((target / "app.json").read_text())
    assert data == {"environment": "production", "db": {"host": "localhost", "port": 5432}}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["prod_env", "rename_db_key"]}
    ]


# ---------- Example 2 ----------

def test_example2_deep_merge_yaml(setup):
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
    src = "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n"
    rules_path, target = setup(rules, {"config.yaml": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    data = yaml.safe_load((target / "config.yaml").read_text())
    assert data == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["add_logging_config"]}
    ]


# ---------- Example 3 ----------

def test_example3_multiple_files_recursive(setup):
    rules = {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}
    rules_path, target = setup(
        rules,
        {
            "app.json": json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2),
            "services/api.yaml": "region: us-east-1\nport: 8080\n",
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "app.json").read_text()) == {
        "region": "us-west-2",
        "name": "main-app",
    }
    assert yaml.safe_load((target / "services/api.yaml").read_text()) == {
        "region": "us-west-2",
        "port": 8080,
    }
    evts = events(r.stdout)
    assert len(evts) == 2
    assert by_file(evts) == {
        "app.json": {"event": "file_updated", "file": "app.json", "rules_applied": ["update_region"]},
        "services/api.yaml": {
            "event": "file_updated",
            "file": "services/api.yaml",
            "rules_applied": ["update_region"],
        },
    }


# ---------- Example 4 ----------

def test_example4_toml_and_ini(setup):
    rules = {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    rules_path, target = setup(
        rules,
        {
            "config.toml": "[server]\ntimeout = 30\nworkers = 4\n",
            "settings.ini": "[server]\ntimeout = 30\nworkers = 4\n",
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    toml_data = tomllib.loads((target / "config.toml").read_text())
    assert toml_data == {"server": {"timeout": 60, "workers": 4}}
    cp = configparser.ConfigParser()
    cp.read_string((target / "settings.ini").read_text())
    assert cp.get("server", "timeout") == "60"
    assert cp.get("server", "workers") == "4"
    evts = events(r.stdout)
    assert len(evts) == 2
    assert by_file(evts) == {
        "config.toml": {"event": "file_updated", "file": "config.toml", "rules_applied": ["increase_timeout"]},
        "settings.ini": {"event": "file_updated", "file": "settings.ini", "rules_applied": ["increase_timeout"]},
    }


# ---------- Ordering ----------

def test_rules_applied_in_lexicographic_order(setup):
    # Insert in non-lexicographic order; "b_rule" must run after "a_rule".
    rules = {
        "b_rule": {"type": "replace_value", "key": "x", "value": "from_b"},
        "a_rule": {"type": "replace_value", "key": "x", "value": "from_a"},
    }
    rules_path, target = setup(rules, {"c.json": '{"x": "orig"}'})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {"x": "from_b"}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "c.json", "rules_applied": ["a_rule", "b_rule"]}
    ]


def test_rename_then_replace_order_dependency(setup):
    # a_rename runs first, so z_replace finds the new key.
    rules = {
        "z_replace": {"type": "replace_value", "key": "db.host", "value": "prod"},
        "a_rename": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    rules_path, target = setup(rules, {"c.json": '{"db": {"hostname": "local"}}'})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {"db": {"host": "prod"}}
    assert events(r.stdout)[0]["rules_applied"] == ["a_rename", "z_replace"]


# ---------- Missing keys ----------

def test_missing_key_skipped_silently(setup):
    rules = {
        "a_missing": {"type": "replace_value", "key": "nope.deep", "value": 1},
        "b_rename_missing": {"type": "rename_key", "old_key": "db.nothere", "new_key": "db.x"},
        "c_ok": {"type": "replace_value", "key": "db.port", "value": 1},
    }
    rules_path, target = setup(rules, {"c.json": '{"db": {"port": 5432}}'})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {"db": {"port": 1}}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "c.json", "rules_applied": ["c_ok"]}
    ]
    assert r.stderr.strip() == ""


def test_no_modifications_prints_nothing_and_leaves_file(setup):
    src = '{\n    "a": 1\n}\n'
    rules = {"r": {"type": "replace_value", "key": "missing", "value": 2}}
    rules_path, target = setup(rules, {"c.json": src, "d.yaml": "k: v\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "c.json").read_text() == src
    assert (target / "d.yaml").read_text() == "k: v\n"


def test_empty_rules(setup):
    rules_path, target = setup({}, {"c.json": '{"a": 1}'})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""


# ---------- Value types ----------

def test_replace_with_object_value(setup):
    rules = {"r": {"type": "replace_value", "key": "a.b", "value": {"c": [1, 2], "d": None, "e": True}}}
    rules_path, target = setup(rules, {"c.json": '{"a": {"b": "x"}, "keep": 1}'})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "c.json").read_text()) == {
        "a": {"b": {"c": [1, 2], "d": None, "e": True}},
        "keep": 1,
    }


def test_rename_preserves_value_yaml(setup):
    rules = {"r": {"type": "rename_key", "old_key": "srv.old", "new_key": "srv.new"}}
    rules_path, target = setup(
        rules, {"s.yml": "srv:\n  old:\n    nested: [1, 2]\n  other: 3\n"}
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert yaml.safe_load((target / "s.yml").read_text()) == {
        "srv": {"new": {"nested": [1, 2]}, "other": 3}
    }
    assert events(r.stdout) == [{"event": "file_updated", "file": "s.yml", "rules_applied": ["r"]}]


def test_rename_toplevel_toml(setup):
    rules = {"r": {"type": "rename_key", "old_key": "name", "new_key": "title"}}
    rules_path, target = setup(rules, {"a.toml": 'name = "x"\n[server]\nport = 1\n'})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert tomllib.loads((target / "a.toml").read_text()) == {"title": "x", "server": {"port": 1}}


def test_rename_ini_key(setup):
    rules = {"r": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}}
    rules_path, target = setup(rules, {"a.ini": "[db]\nhostname = localhost\nport = 5432\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    cp = configparser.ConfigParser()
    cp.read_string((target / "a.ini").read_text())
    assert cp.get("db", "host") == "localhost"
    assert not cp.has_option("db", "hostname")
    assert cp.get("db", "port") == "5432"


# ---------- merge_data ----------

def test_merge_glob_scoping(setup):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "services/**/*.yaml",
            "data": {"logging": {"level": "info"}},
        }
    }
    rules_path, target = setup(
        rules,
        {
            "services/web/api.yaml": "name: api\n",
            "services/web/api.json": '{"name": "api"}',
            "other/x.yaml": "name: x\n",
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert yaml.safe_load((target / "services/web/api.yaml").read_text()) == {
        "name": "api",
        "logging": {"level": "info"},
    }
    assert json.loads((target / "services/web/api.json").read_text()) == {"name": "api"}
    assert (target / "other/x.yaml").read_text() == "name: x\n"
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "services/web/api.yaml", "rules_applied": ["m"]}
    ]


def test_merge_glob_by_extension_top_level(setup):
    rules = {"m": {"type": "merge_data", "glob": "*.json", "data": {"added": 1}}}
    rules_path, target = setup(rules, {"a.json": '{"x": 1}', "b.toml": "x = 1\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {"x": 1, "added": 1}
    assert tomllib.loads((target / "b.toml").read_text()) == {"x": 1}
    assert events(r.stdout) == [{"event": "file_updated", "file": "a.json", "rules_applied": ["m"]}]


def test_merge_deep_json_and_toml(setup):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "**/*",
            "data": {"server": {"tls": {"enabled": True}, "port": 443}},
        }
    }
    rules_path, target = setup(
        rules,
        {
            "a.json": json.dumps({"server": {"port": 80, "host": "h", "tls": {"cert": "c"}}}),
            "sub/b.toml": '[server]\nport = 80\nhost = "h"\n',
        },
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "a.json").read_text()) == {
        "server": {"port": 443, "host": "h", "tls": {"cert": "c", "enabled": True}}
    }
    assert tomllib.loads((target / "sub/b.toml").read_text()) == {
        "server": {"port": 443, "host": "h", "tls": {"enabled": True}}
    }
    assert by_file(events(r.stdout)).keys() == {"a.json", "sub/b.toml"}


def test_merge_into_ini(setup):
    rules = {
        "m": {"type": "merge_data", "glob": "*.ini", "data": {"server": {"timeout": "90"}, "new": {"k": "v"}}}
    }
    rules_path, target = setup(rules, {"a.ini": "[server]\ntimeout = 30\nworkers = 4\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    cp = configparser.ConfigParser()
    cp.read_string((target / "a.ini").read_text())
    assert cp.get("server", "timeout") == "90"
    assert cp.get("server", "workers") == "4"
    assert cp.get("new", "k") == "v"


# ---------- File selection ----------

def test_other_extensions_ignored(setup):
    rules = {
        "m": {"type": "merge_data", "glob": "**/*", "data": {"a": 1}},
        "r": {"type": "replace_value", "key": "x", "value": 2},
    }
    rules_path, target = setup(
        rules,
        {"notes.txt": "x: 1\n", "conf.cfg": "[s]\nx = 1\n", "data.xml": "<x/>", "real.json": '{"x": 1}'},
    )
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "notes.txt").read_text() == "x: 1\n"
    assert (target / "conf.cfg").read_text() == "[s]\nx = 1\n"
    assert (target / "data.xml").read_text() == "<x/>"
    assert json.loads((target / "real.json").read_text()) == {"x": 2, "a": 1}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "real.json", "rules_applied": ["m", "r"]}
    ]


def test_deeply_nested_paths_relative(setup):
    rules = {"r": {"type": "replace_value", "key": "v", "value": 2}}
    rules_path, target = setup(rules, {"a/b/c/d.yml": "v: 1\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "a/b/c/d.yml", "rules_applied": ["r"]}
    ]
    assert yaml.safe_load((target / "a/b/c/d.yml").read_text()) == {"v": 2}


def test_unmodified_files_untouched_among_modified(setup):
    rules = {"r": {"type": "replace_value", "key": "only_here", "value": "new"}}
    other = '{\n  "zzz": 1,\n  "aaa": 2\n}\n'
    rules_path, target = setup(rules, {"a.json": '{"only_here": "old"}', "b.json": other})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "b.json").read_text() == other
    assert [e["file"] for e in events(r.stdout)] == ["a.json"]


# ---------- Formatting ----------

def test_json_indentation_preserved(setup):
    src = '{\n    "env": "dev",\n    "db": {\n        "port": 1\n    }\n}\n'
    rules = {"r": {"type": "replace_value", "key": "env", "value": "prod"}}
    rules_path, target = setup(rules, {"a.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    out = (target / "a.json").read_text()
    assert json.loads(out) == {"env": "prod", "db": {"port": 1}}
    assert '\n    "env"' in out
    assert '\n        "port"' in out


def test_key_order_preserved_json(setup):
    src = '{\n  "zeta": 1,\n  "alpha": 2,\n  "mid": 3\n}\n'
    rules = {"r": {"type": "replace_value", "key": "alpha", "value": 9}}
    rules_path, target = setup(rules, {"a.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    out = (target / "a.json").read_text()
    assert list(json.loads(out).keys()) == ["zeta", "alpha", "mid"]


def test_unicode_content(setup):
    rules = {"r": {"type": "replace_value", "key": "greeting", "value": "héllo wörld ✓"}}
    rules_path, target = setup(rules, {"a.yaml": "greeting: hi\nname: café\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    data = yaml.safe_load((target / "a.yaml").read_text(encoding="utf-8"))
    assert data == {"greeting": "héllo wörld ✓", "name": "café"}


# ---------- Errors ----------

def test_rules_file_missing(tmp_path):
    target = tmp_path / "configs"
    target.mkdir()
    r = run_migrate(tmp_path / "nope.json", target)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout.strip() == ""


def test_rules_file_invalid_json(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text("{not json", encoding="utf-8")
    target = tmp_path / "configs"
    target.mkdir()
    r = run_migrate(rules, target)
    assert r.returncode == 1
    assert "Error" in r.stderr


def test_target_dir_missing(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text("{}", encoding="utf-8")
    r = run_migrate(rules, tmp_path / "missing")
    assert r.returncode == 1
    assert "Error" in r.stderr


@pytest.mark.parametrize(
    "name,content",
    [
        ("broken.json", '{"a": 1,,}'),
        ("broken.yaml", "a: [1, 2\nb: : :\n"),
        ("broken.toml", "[server\ntimeout = \n"),
        ("broken.ini", "no section header here\nkey = value\n"),
    ],
)
def test_unparseable_config_file(setup, name, content):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    rules_path, target = setup(rules, {name: content})
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "broken" in r.stderr
