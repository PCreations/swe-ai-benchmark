import configparser
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


def run(rules_path, target, timeout=30):
    return subprocess.run(
        [sys.executable, str(MIGRATE), str(rules_path), str(target)],
        capture_output=True, text=True, timeout=timeout, cwd=str(ROOT),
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


def sorted_events(stdout):
    return sorted(events(stdout), key=lambda e: e["file"])


def test_example1_json_replace_and_rename(tmp_path):
    rules = {
        "prod_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_db_key": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"},
    }
    content = json.dumps(
        {"environment": "development", "db": {"hostname": "localhost", "port": 5432}}, indent=2
    ) + "\n"
    rules_path, target = setup(tmp_path, rules, {"app.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["prod_env", "rename_db_key"]}
    ]
    data = json.loads((target / "app.json").read_text(encoding="utf-8"))
    assert data == {"environment": "production", "db": {"host": "localhost", "port": 5432}}


def test_example2_yaml_deep_merge(tmp_path):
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
    content = "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n"
    rules_path, target = setup(tmp_path, rules, {"config.yaml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["add_logging_config"]}
    ]
    text = (target / "config.yaml").read_text(encoding="utf-8")
    assert "app: myapp" in text
    assert "level: info" in text
    assert "level: debug" not in text
    assert "format: json" in text
    assert "ttl: 300" in text
    assert "enabled: true" in text
    assert "console" in text and "file" in text
    yaml = pytest.importorskip("yaml")
    assert yaml.safe_load(text) == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": True},
    }


def test_example3_multiple_files_recursive(tmp_path):
    rules = {"update_region": {"type": "replace_value", "key": "region", "value": "us-west-2"}}
    files = {
        "app.json": json.dumps({"region": "us-east-1", "name": "main-app"}, indent=2) + "\n",
        "services/api.yaml": "region: us-east-1\nport: 8080\n",
    }
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert sorted_events(r.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["update_region"]},
        {"event": "file_updated", "file": "services/api.yaml", "rules_applied": ["update_region"]},
    ]
    assert json.loads((target / "app.json").read_text()) == {"region": "us-west-2", "name": "main-app"}
    text = (target / "services/api.yaml").read_text()
    assert "us-west-2" in text and "us-east-1" not in text
    assert "port: 8080" in text


def test_example4_toml_and_ini(tmp_path):
    rules = {"increase_timeout": {"type": "replace_value", "key": "server.timeout", "value": 60}}
    files = {
        "config.toml": "[server]\ntimeout = 30\nworkers = 4\n",
        "settings.ini": "[server]\ntimeout = 30\nworkers = 4\n",
    }
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert sorted_events(r.stdout) == [
        {"event": "file_updated", "file": "config.toml", "rules_applied": ["increase_timeout"]},
        {"event": "file_updated", "file": "settings.ini", "rules_applied": ["increase_timeout"]},
    ]
    toml_data = tomllib.loads((target / "config.toml").read_text())
    assert toml_data == {"server": {"timeout": 60, "workers": 4}}
    cp = configparser.ConfigParser()
    cp.read_string((target / "settings.ini").read_text())
    assert cp["server"]["timeout"] == "60"
    assert cp["server"]["workers"] == "4"


def test_rules_applied_in_lexicographic_order(tmp_path):
    # Insertion order in rules.json is reversed relative to lexicographic order.
    rules = {
        "b_rename": {"type": "rename_key", "old_key": "a", "new_key": "c"},
        "a_replace": {"type": "replace_value", "key": "a", "value": 1},
    }
    rules_path, target = setup(tmp_path, rules, {"x.json": json.dumps({"a": 0}) + "\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "x.json", "rules_applied": ["a_replace", "b_rename"]}
    ]
    assert json.loads((target / "x.json").read_text()) == {"c": 1}


def test_missing_key_skipped_silently(tmp_path):
    rules = {
        "r1": {"type": "replace_value", "key": "nope.deep", "value": 1},
        "r2": {"type": "rename_key", "old_key": "missing", "new_key": "other"},
    }
    content = json.dumps({"a": 1}, indent=2) + "\n"
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "x.json").read_text() == content


def test_only_successful_rules_listed(tmp_path):
    rules = {
        "a_missing": {"type": "replace_value", "key": "missing", "value": 1},
        "b_present": {"type": "replace_value", "key": "server.port", "value": 9090},
    }
    content = json.dumps({"server": {"port": 80}}, indent=2) + "\n"
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "x.json", "rules_applied": ["b_present"]}
    ]
    assert json.loads((target / "x.json").read_text()) == {"server": {"port": 9090}}


def test_nested_rename_preserves_value_and_siblings(tmp_path):
    rules = {"r": {"type": "rename_key", "old_key": "a.b.old", "new_key": "a.b.new"}}
    content = json.dumps({"a": {"b": {"old": {"x": [1, 2]}, "keep": True}}}, indent=2) + "\n"
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "x.json").read_text()) == {
        "a": {"b": {"new": {"x": [1, 2]}, "keep": True}}
    }


def test_replace_value_with_complex_values(tmp_path):
    rules = {
        "a": {"type": "replace_value", "key": "obj", "value": {"k": [1, None, False]}},
        "b": {"type": "replace_value", "key": "n", "value": None},
    }
    content = json.dumps({"obj": "s", "n": 5}, indent=2) + "\n"
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert json.loads((target / "x.json").read_text()) == {"obj": {"k": [1, None, False]}, "n": None}


def test_merge_glob_scoping(tmp_path):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "services/**/*.yaml",
            "data": {"logging": {"level": "info"}},
        }
    }
    files = {
        "app.yaml": "name: root\n",
        "services/api/svc.yaml": "name: api\n",
        "services/api/svc.json": json.dumps({"name": "json"}) + "\n",
        "other/svc.yaml": "name: other\n",
    }
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "services/api/svc.yaml", "rules_applied": ["m"]}
    ]
    assert (target / "app.yaml").read_text() == files["app.yaml"]
    assert (target / "services/api/svc.json").read_text() == files["services/api/svc.json"]
    assert (target / "other/svc.yaml").read_text() == files["other/svc.yaml"]
    text = (target / "services/api/svc.yaml").read_text()
    assert "name: api" in text and "level: info" in text


def test_merge_json_deep(tmp_path):
    rules = {
        "m": {
            "type": "merge_data",
            "glob": "*.json",
            "data": {"a": {"b": {"c": 2, "new": "x"}}, "top": [1]},
        }
    }
    content = json.dumps({"a": {"b": {"c": 1, "d": 4}, "e": 5}, "z": 0}, indent=2) + "\n"
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "x.json", "rules_applied": ["m"]}]
    assert json.loads((target / "x.json").read_text()) == {
        "a": {"b": {"c": 2, "d": 4, "new": "x"}, "e": 5},
        "z": 0,
        "top": [1],
    }


def test_merge_toml(tmp_path):
    rules = {"m": {"type": "merge_data", "glob": "**/*.toml",
                   "data": {"server": {"host": "0.0.0.0"}, "extra": {"on": True}}}}
    files = {"deep/c.toml": "[server]\nport = 80\n"}
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "deep/c.toml", "rules_applied": ["m"]}]
    assert tomllib.loads((target / "deep/c.toml").read_text()) == {
        "server": {"port": 80, "host": "0.0.0.0"}, "extra": {"on": True}
    }


def test_ini_rename_key(tmp_path):
    rules = {"r": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}}
    rules_path, target = setup(tmp_path, rules, {"s.ini": "[db]\nhostname = localhost\nport = 5432\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "s.ini", "rules_applied": ["r"]}]
    cp = configparser.ConfigParser()
    cp.read_string((target / "s.ini").read_text())
    assert cp["db"]["host"] == "localhost"
    assert "hostname" not in cp["db"]
    assert cp["db"]["port"] == "5432"


def test_yml_extension_supported(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "a", "value": "new"}}
    rules_path, target = setup(tmp_path, rules, {"c.yml": "a: old\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [{"event": "file_updated", "file": "c.yml", "rules_applied": ["r"]}]
    text = (target / "c.yml").read_text()
    assert "new" in text and "old" not in text


def test_other_extensions_ignored(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "a", "value": "new"},
             "m": {"type": "merge_data", "glob": "**/*", "data": {"z": 1}}}
    files = {"notes.txt": '{"a": "old"}\n', "broken.cfg": "::: not parseable {{{\n"}
    rules_path, target = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert (target / "notes.txt").read_text() == files["notes.txt"]
    assert (target / "broken.cfg").read_text() == files["broken.cfg"]


def test_json_indentation_preserved(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "a.b", "value": 2}}
    content = '{\n    "a": {\n        "b": 1\n    }\n}\n'
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    text = (target / "x.json").read_text()
    assert json.loads(text) == {"a": {"b": 2}}
    assert '\n    "a": {' in text
    assert '\n        "b": 2' in text


def test_json_key_order_preserved(tmp_path):
    rules = {"r": {"type": "replace_value", "key": "m", "value": "X"}}
    content = json.dumps({"z": 1, "m": 2, "a": 3}, indent=2) + "\n"
    rules_path, target = setup(tmp_path, rules, {"x.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert list(json.loads((target / "x.json").read_text()).keys()) == ["z", "m", "a"]


def test_no_output_when_nothing_matches(tmp_path):
    rules = {"m": {"type": "merge_data", "glob": "nothing/*.json", "data": {"a": 1}}}
    rules_path, target = setup(tmp_path, rules, {"x.json": "{}\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_error_rules_file_missing(tmp_path):
    target = tmp_path / "configs"
    target.mkdir()
    r = run(tmp_path / "nope.json", target)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "not found" in r.stderr
    assert r.stdout.strip() == ""


def test_error_rules_file_invalid_json(tmp_path):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text("{not json", encoding="utf-8")
    target = tmp_path / "configs"
    target.mkdir()
    r = run(rules_path, target)
    assert r.returncode == 1
    assert "Error" in r.stderr


def test_error_target_dir_missing(tmp_path):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text("{}", encoding="utf-8")
    r = run(rules_path, tmp_path / "missing_dir")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "not found" in r.stderr


@pytest.mark.parametrize("name,content", [
    ("broken.json", '{"a": 1,,}'),
    ("broken.yaml", "a: [1, 2\nb: : :\n  - {"),
    ("broken.toml", "[server\ntimeout = = 3"),
    ("broken.ini", "no section header here\nkey = value\n"),
])
def test_error_unparseable_config(tmp_path, name, content):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 1}}
    rules_path, target = setup(tmp_path, rules, {name: content})
    r = run(rules_path, target)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert name in r.stderr
