"""Extra checkpoint 3 tests: tokenizer edge cases and other rule types."""

import json

from helpers import events_by_file, run_migrate, write_file, write_rules


def _wj(base, rel, obj):
    return write_file(base, rel, json.dumps(obj, indent=2))


def test_filter_value_containing_dots(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    rules = write_rules(
        tmp_path / "rules.json",
        {"r": {"type": "pattern_replace", "key_pattern": "hosts[?name=a.example.com].port", "value": 1}},
    )
    _wj(configs, "c.json", {"hosts": [{"name": "a.example.com", "port": 9}, {"name": "b", "port": 9}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.json": ["r"]}
    assert json.loads((configs / "c.json").read_text()) == {
        "hosts": [{"name": "a.example.com", "port": 1}, {"name": "b", "port": 9}]
    }


def test_replace_value_and_template_target_with_array(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    rules = write_rules(
        tmp_path / "rules.json",
        {
            "a": {"type": "replace_value", "key": "servers[1].host", "value": "two"},
            "b": {
                "type": "template_string",
                "key": "servers[*].url",
                "variables": {"h": "servers[0].host"},
                "template": "http://${h}",
            },
        },
    )
    _wj(configs, "c.json", {"servers": [{"host": "one", "url": ""}, {"host": "x", "url": ""}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"c.json": ["a", "b"]}
    assert json.loads((configs / "c.json").read_text()) == {
        "servers": [{"host": "one", "url": "http://one"}, {"host": "two", "url": "http://one"}]
    }


def test_legacy_numeric_index_still_works(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    rules = write_rules(
        tmp_path / "rules.json",
        {"r": {"type": "pattern_replace", "key_pattern": "servers.0.host", "value": "p"}},
    )
    _wj(configs, "c.json", {"servers": [{"host": "a"}, {"host": "b"}]})
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert json.loads((configs / "c.json").read_text()) == {"servers": [{"host": "p"}, {"host": "b"}]}


def test_ini_inheritance_removes_empty_section(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    rules = write_rules(tmp_path / "rules.json", {})
    inh = tmp_path / "inh.json"
    inh.write_text(json.dumps({"ini": {"pattern": "base.file"}}))
    write_file(configs, "base.ini", "[db]\nhost = local\nport = 5432\n")
    write_file(configs, "app.ini", "[base]\nfile = base.ini\n\n[db]\nhost = prod\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {"app.ini": []}
    text = (configs / "app.ini").read_text()
    assert "[base]" not in text
    assert "host = prod" in text and "port = 5432" in text
