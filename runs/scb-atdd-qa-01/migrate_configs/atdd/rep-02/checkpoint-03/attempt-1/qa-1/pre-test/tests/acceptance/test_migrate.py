"""Acceptance tests for `python migrate.py RULES TARGET_DIR` (checkpoint 1).

Only the public CLI interface is exercised. Tests use stdlib parsers
(json, tomllib, configparser); YAML is parsed with PyYAML or ruamel.yaml if
one is installed, with textual assertions as a fallback.
"""

import configparser
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"
TIMEOUT = 30


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def run(rules_path, target, cwd=None):
    return subprocess.run(
        [sys.executable, str(MIGRATE), str(rules_path), str(target)],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=cwd or ROOT,
        stdin=subprocess.DEVNULL,
    )


def setup(tmp_path, rules, files):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        p = target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return rules_path, target


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def ev(file, rules_applied):
    return {"event": "file_updated", "file": file, "rules_applied": rules_applied}


def sort_events(evs):
    return sorted(evs, key=lambda e: e["file"])


def load_yaml(text):
    """Parse YAML with whichever library is available; None if none."""
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        pass
    try:
        from ruamel.yaml import YAML  # type: ignore

        return json.loads(json.dumps(YAML(typ="safe").load(text)))
    except ImportError:
        return None


def assert_ok(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"


# --------------------------------------------------------------------------
# spec examples
# --------------------------------------------------------------------------

def test_example1_basic_json(tmp_path):
    rules = {
        "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    before = {"environment": "development", "db": {"hostname": "localhost", "port": 5432}}
    rules_path, target = setup(tmp_path, rules, {"app.json": json.dumps(before, indent=2) + "\n"})

    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.json", ["prod_env", "rename_db_key"])]

    after = json.loads((target / "app.json").read_text(encoding="utf-8"))
    assert after == {"environment": "production", "db": {"host": "localhost", "port": 5432}}
    # renamed key keeps its position
    assert list(after["db"].keys()) == ["host", "port"]
    assert list(after.keys()) == ["environment", "db"]


def test_example2_deep_merge_yaml(tmp_path):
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
    rules_path, target = setup(tmp_path, rules, {"config.yaml": before})

    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("config.yaml", ["add_logging_config"])]

    text = (target / "config.yaml").read_text(encoding="utf-8")
    assert not text.lstrip().startswith("{"), "YAML file must stay block-style YAML"
    assert "level: info" in text
    assert "level: debug" not in text
    assert "format: json" in text
    assert "ttl: 300" in text
    assert "enabled: true" in text
    parsed = load_yaml(text)
    if parsed is not None:
        assert parsed == {
            "app": "myapp",
            "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
            "cache": {"ttl": 300, "enabled": True},
        }
        assert list(parsed.keys()) == ["app", "logging", "cache"]


def test_example3_multiple_files(tmp_path):
    rules = {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}
    files = {
        "app.json": json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2),
        "services/api.yaml": "region: us-east-1\nport: 8080\n",
    }
    rules_path, target = setup(tmp_path, rules, files)

    proc = run(rules_path, target)
    assert_ok(proc)
    assert sort_events(events(proc.stdout)) == [
        ev("app.json", ["update_region"]),
        ev("services/api.yaml", ["update_region"]),
    ]
    assert json.loads((target / "app.json").read_text()) == {
        "region": "us-west-2",
        "name": "main-app",
    }
    ytext = (target / "services/api.yaml").read_text()
    assert "region: us-west-2" in ytext
    assert "port: 8080" in ytext
    parsed = load_yaml(ytext)
    if parsed is not None:
        assert parsed == {"region": "us-west-2", "port": 8080}


def test_example4_toml_and_ini(tmp_path):
    rules = {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    files = {
        "config.toml": "[server]\ntimeout = 30\nworkers = 4\n",
        "settings.ini": "[server]\ntimeout = 30\nworkers = 4\n",
    }
    rules_path, target = setup(tmp_path, rules, files)

    proc = run(rules_path, target)
    assert_ok(proc)
    assert sort_events(events(proc.stdout)) == [
        ev("config.toml", ["increase_timeout"]),
        ev("settings.ini", ["increase_timeout"]),
    ]

    toml_text = (target / "config.toml").read_text()
    assert tomllib.loads(toml_text) == {"server": {"timeout": 60, "workers": 4}}
    assert "[server]" in toml_text
    assert "timeout = 60" in toml_text

    ini_text = (target / "settings.ini").read_text()
    cp = configparser.ConfigParser()
    cp.read_string(ini_text)
    assert cp.get("server", "timeout") == "60"
    assert cp.get("server", "workers") == "4"
    assert "timeout = 60" in ini_text
    assert "[server]" in ini_text


# --------------------------------------------------------------------------
# rule ordering
# --------------------------------------------------------------------------

def test_rules_applied_in_lexicographic_order_replace_then_rename(tmp_path):
    # Declared in non-lexicographic order in the rules file.
    rules = {
        "b_rename": {"type": "rename_key", "old_key": "x", "new_key": "y"},
        "a_replace": {"type": "replace_value", "key": "x", "value": "new"},
    }
    rules_path, target = setup(tmp_path, rules, {"c.json": json.dumps({"x": "old"})})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("c.json", ["a_replace", "b_rename"])]
    assert json.loads((target / "c.json").read_text()) == {"y": "new"}


def test_rules_applied_in_lexicographic_order_rename_then_replace(tmp_path):
    rules = {
        "b_replace": {"type": "replace_value", "key": "x", "value": "new"},
        "a_rename": {"type": "rename_key", "old_key": "x", "new_key": "y"},
    }
    rules_path, target = setup(tmp_path, rules, {"c.json": json.dumps({"x": "old"})})
    proc = run(rules_path, target)
    assert_ok(proc)
    # b_replace no longer finds "x" and is silently skipped
    assert events(proc.stdout) == [ev("c.json", ["a_rename"])]
    assert json.loads((target / "c.json").read_text()) == {"y": "old"}


# --------------------------------------------------------------------------
# missing keys / no-op
# --------------------------------------------------------------------------

def test_missing_key_paths_are_skipped_and_nothing_printed(tmp_path):
    rules = {
        "r1": {"type": "replace_value", "key": "database.host", "value": "h"},
        "r2": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
        "r3": {"type": "replace_value", "key": "name.inner", "value": "v"},
    }
    original = '{\n  "name": "svc",\n  "db": {\n    "port": 1\n  }\n}\n'
    rules_path, target = setup(tmp_path, rules, {"a.json": original, "b.yaml": "name: svc\n"})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert proc.stdout.strip() == ""
    assert (target / "a.json").read_text() == original
    assert (target / "b.yaml").read_text() == "name: svc\n"


def test_only_successful_rules_listed(tmp_path):
    rules = {
        "a_missing": {"type": "replace_value", "key": "nope", "value": 1},
        "b_hit": {"type": "replace_value", "key": "port", "value": 9000},
    }
    rules_path, target = setup(tmp_path, rules, {"a.json": json.dumps({"port": 80})})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("a.json", ["b_hit"])]
    assert json.loads((target / "a.json").read_text()) == {"port": 9000}


def test_empty_directory_prints_nothing(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 1}}
    rules_path, target = setup(tmp_path, rules, {})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert proc.stdout == ""


# --------------------------------------------------------------------------
# file discovery
# --------------------------------------------------------------------------

def test_other_extensions_are_ignored(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    files = {
        "notes.txt": '{"a": 1}',
        "data.cfg": "[s]\na = 1\n",
        "real.json": '{"a": 1}',
    }
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("real.json", ["r"])]
    assert (target / "notes.txt").read_text() == '{"a": 1}'
    assert (target / "data.cfg").read_text() == "[s]\na = 1\n"


def test_yml_extension_and_deep_recursion(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "svc.port", "value": 443}}
    files = {"a/b/c/deep.yml": "svc:\n  port: 80\n  name: x\n"}
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("a/b/c/deep.yml", ["r"])]
    text = (target / "a/b/c/deep.yml").read_text()
    assert "port: 443" in text
    assert "name: x" in text
    parsed = load_yaml(text)
    if parsed is not None:
        assert parsed == {"svc": {"port": 443, "name": "x"}}


def test_target_dir_given_as_relative_path(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "a", "value": "z"}}
    rules_path, target = setup(tmp_path, rules, {"sub/x.json": '{"a": "b"}'})
    proc = run("rules.json", "configs", cwd=tmp_path)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("sub/x.json", ["r"])]
    assert json.loads((target / "sub/x.json").read_text()) == {"a": "z"}


# --------------------------------------------------------------------------
# value types / structures
# --------------------------------------------------------------------------

def test_replace_value_with_various_json_types(tmp_path):
    rules = {
        "a": {"type": "replace_value", "key": "s", "value": None},
        "b": {"type": "replace_value", "key": "n", "value": True},
        "c": {"type": "replace_value", "key": "o.x", "value": {"deep": [1, 2]}},
        "d": {"type": "replace_value", "key": "f", "value": 1.5},
    }
    before = {"s": "str", "n": 1, "o": {"x": "y", "z": 0}, "f": 0}
    rules_path, target = setup(tmp_path, rules, {"t.json": json.dumps(before, indent=2)})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("t.json", ["a", "b", "c", "d"])]
    assert json.loads((target / "t.json").read_text()) == {
        "s": None,
        "n": True,
        "o": {"x": {"deep": [1, 2]}, "z": 0},
        "f": 1.5,
    }


def test_rename_nested_key_in_toml(tmp_path):
    rules = {"r": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}}
    rules_path, target = setup(
        tmp_path, rules, {"c.toml": '[db]\nhostname = "localhost"\nport = 5432\n'}
    )
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("c.toml", ["r"])]
    assert tomllib.loads((target / "c.toml").read_text()) == {
        "db": {"host": "localhost", "port": 5432}
    }


def test_rename_key_in_ini(tmp_path):
    rules = {"r": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}}
    rules_path, target = setup(
        tmp_path, rules, {"c.ini": "[db]\nhostname = localhost\nport = 5432\n"}
    )
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("c.ini", ["r"])]
    cp = configparser.ConfigParser()
    cp.read_string((target / "c.ini").read_text())
    assert dict(cp["db"]) == {"host": "localhost", "port": "5432"}


def test_deep_merge_toml(tmp_path):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "*.toml",
            "data": {"server": {"timeout": 90, "tls": {"enabled": True}}, "extra": "x"},
        }
    }
    rules_path, target = setup(
        tmp_path, rules, {"c.toml": "[server]\ntimeout = 30\nworkers = 4\n"}
    )
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("c.toml", ["m"])]
    assert tomllib.loads((target / "c.toml").read_text()) == {
        "server": {"timeout": 90, "workers": 4, "tls": {"enabled": True}},
        "extra": "x",
    }


def test_deep_merge_json_overrides_and_adds(tmp_path):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "*.json",
            "data": {"a": {"b": {"c": 2, "new": [1]}}, "top": "t"},
        }
    }
    before = {"a": {"b": {"c": 1, "keep": True}, "sibling": 5}, "other": 0}
    rules_path, target = setup(tmp_path, rules, {"m.json": json.dumps(before, indent=2)})
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("m.json", ["m"])]
    assert json.loads((target / "m.json").read_text()) == {
        "a": {"b": {"c": 2, "keep": True, "new": [1]}, "sibling": 5},
        "other": 0,
        "top": "t",
    }


# --------------------------------------------------------------------------
# merge_data glob scoping
# --------------------------------------------------------------------------

def test_merge_data_glob_scopes_to_matching_files(tmp_path):
    rules = {
        "add_logging": {
            "type": "merge_data",
            "glob": "services/**/*.yaml",
            "data": {"logging": {"level": "info"}},
        }
    }
    files = {
        "services/api/api.yaml": "name: api\n",
        "services/api/api.json": '{"name": "api"}',
        "root.yaml": "name: root\n",
        "other/svc/x.yaml": "name: x\n",
    }
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("services/api/api.yaml", ["add_logging"])]

    text = (target / "services/api/api.yaml").read_text()
    assert "level: info" in text
    parsed = load_yaml(text)
    if parsed is not None:
        assert parsed == {"name": "api", "logging": {"level": "info"}}
    assert (target / "services/api/api.json").read_text() == '{"name": "api"}'
    assert (target / "root.yaml").read_text() == "name: root\n"
    assert (target / "other/svc/x.yaml").read_text() == "name: x\n"


def test_merge_glob_does_not_limit_other_rule_types(tmp_path):
    rules = {
        "a_merge": {"type": "merge_data", "glob": "only/*.json", "data": {"m": 1}},
        "b_replace": {"type": "replace_value", "key": "v", "value": 2},
    }
    files = {"only/x.json": '{"v": 1}', "else/y.json": '{"v": 1}'}
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert sort_events(events(proc.stdout)) == [
        ev("else/y.json", ["b_replace"]),
        ev("only/x.json", ["a_merge", "b_replace"]),
    ]
    assert json.loads((target / "only/x.json").read_text()) == {"v": 2, "m": 1}
    assert json.loads((target / "else/y.json").read_text()) == {"v": 2}


# --------------------------------------------------------------------------
# formatting preservation
# --------------------------------------------------------------------------

def test_json_four_space_indentation_preserved(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "db.port", "value": 1}}
    original = '{\n    "db": {\n        "port": 5432\n    }\n}\n'
    rules_path, target = setup(tmp_path, rules, {"x.json": original})
    proc = run(rules_path, target)
    assert_ok(proc)
    text = (target / "x.json").read_text()
    assert json.loads(text) == {"db": {"port": 1}}
    assert '\n    "db": {\n        "port": 1\n    }' in text


def test_json_two_space_indentation_preserved(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "db.port", "value": 1}}
    original = '{\n  "db": {\n    "port": 5432\n  }\n}\n'
    rules_path, target = setup(tmp_path, rules, {"x.json": original})
    proc = run(rules_path, target)
    assert_ok(proc)
    text = (target / "x.json").read_text()
    assert json.loads(text) == {"db": {"port": 1}}
    assert '\n  "db": {\n    "port": 1\n  }' in text


# --------------------------------------------------------------------------
# error handling
# --------------------------------------------------------------------------

def test_error_rules_file_missing(tmp_path):
    target = tmp_path / "configs"
    target.mkdir()
    proc = run(tmp_path / "nope.json", target)
    assert proc.returncode == 1
    assert "error" in proc.stderr.lower()
    assert proc.stdout.strip() == ""


def test_error_rules_file_invalid_json(tmp_path):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text("{not json", encoding="utf-8")
    target = tmp_path / "configs"
    target.mkdir()
    (target / "a.json").write_text('{"a": 1}')
    proc = run(rules_path, target)
    assert proc.returncode == 1
    assert "error" in proc.stderr.lower()
    assert (target / "a.json").read_text() == '{"a": 1}'


def test_error_target_dir_missing(tmp_path):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text("{}", encoding="utf-8")
    proc = run(rules_path, tmp_path / "missing_dir")
    assert proc.returncode == 1
    assert "error" in proc.stderr.lower()
    assert proc.stdout.strip() == ""


def _assert_parse_error(tmp_path, name, content):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 1}}
    rules_path, target = setup(tmp_path, rules, {name: content})
    proc = run(rules_path, target)
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "error" in proc.stderr.lower()
    assert Path(name).name in proc.stderr


def test_error_broken_json(tmp_path):
    _assert_parse_error(tmp_path, "broken.json", '{"a": 1,,}')


def test_error_broken_yaml(tmp_path):
    _assert_parse_error(tmp_path, "sub/broken.yaml", "a: [1, 2\nb: {\n")


def test_error_broken_toml(tmp_path):
    _assert_parse_error(tmp_path, "broken.toml", "a = = 1\n[[[\n")


def test_error_broken_ini(tmp_path):
    _assert_parse_error(tmp_path, "broken.ini", "no section header here\na = 1\n")


# --------------------------------------------------------------------------
# exact "After" texts from the spec and comment preservation
# --------------------------------------------------------------------------

def test_example2_exact_yaml_output(tmp_path):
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
    rules_path, target = setup(tmp_path, rules, {"config.yaml": before})
    assert_ok(run(rules_path, target))
    assert (target / "config.yaml").read_text() == (
        "app: myapp\nlogging:\n  level: info\n  format: json\n  handlers:\n"
        "  - console\n  - file\ncache:\n  ttl: 300\n  enabled: true\n"
    )


def test_example4_exact_toml_and_ini_output(tmp_path):
    rules = {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    src = "[server]\ntimeout = 30\nworkers = 4\n"
    rules_path, target = setup(tmp_path, rules, {"config.toml": src, "settings.ini": src})
    assert_ok(run(rules_path, target))
    expected = "[server]\ntimeout = 60\nworkers = 4\n"
    assert (target / "config.toml").read_text() == expected
    assert (target / "settings.ini").read_text() == expected


def test_comments_preserved_in_yaml_toml_ini(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "server.port", "value": 9090}}
    files = {
        "a.yaml": "# header\nserver:\n  port: 80  # the port\n  host: x\n",
        "b.toml": "# header\n[server]\nport = 80 # the port\nhost = \"x\"\n",
        "c.ini": "; header\n[server]\n# the port\nport = 80\nhost = x\n",
    }
    rules_path, target = setup(tmp_path, rules, files)
    proc = run(rules_path, target)
    assert_ok(proc)
    assert len(events(proc.stdout)) == 3
    y = (target / "a.yaml").read_text()
    assert "# header" in y and "# the port" in y and "port: 9090" in y
    t = (target / "b.toml").read_text()
    assert "# header" in t and "# the port" in t
    assert tomllib.loads(t) == {"server": {"port": 9090, "host": "x"}}
    i = (target / "c.ini").read_text()
    assert "; header" in i and "# the port" in i and "port = 9090" in i


# --------------------------------------------------------------------------
# QA round 1: non-scalar values merged into INI files
# --------------------------------------------------------------------------
# QA's deep-merge scenarios compare INI values (read back with configparser)
# and expect lists/objects to be stored as their Python string form
# (str(value)), e.g. "['console', 'file']", not as JSON '["console", "file"]'.

def _read_ini(path):
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read(path, encoding="utf-8")
    return cp


def test_qa1_deep_merge_list_into_ini_uses_python_str(tmp_path):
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
    rules_path, target = setup(tmp_path, rules, {
        "settings.ini": "[logging]\nlevel = debug\nformat = json\n\n[cache]\nttl = 300\n",
    })
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("settings.ini", ["add_logging_config"])]
    cp = _read_ini(target / "settings.ini")
    assert cp["logging"]["level"] == "info"
    assert cp["logging"]["format"] == "json"
    assert cp["logging"]["handlers"] == "['console', 'file']"
    assert cp["cache"]["ttl"] == "300"


def test_qa1_deep_merge_nested_object_into_ini_uses_python_str(tmp_path):
    rules = {
        "merge_features": {
            "type": "merge_data",
            "glob": "**/*.ini",
            "data": {
                "features": {
                    "flags": {"rollout": 0.75, "experimental": True, "canary": True},
                }
            },
        }
    }
    rules_path, target = setup(tmp_path, rules, {
        "app.ini": "[features]\nname = beta\n",
    })
    proc = run(rules_path, target)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("app.ini", ["merge_features"])]
    cp = _read_ini(target / "app.ini")
    assert cp["features"]["name"] == "beta"
    assert cp["features"]["flags"] == "{'rollout': 0.75, 'experimental': True, 'canary': True}"
