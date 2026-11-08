import json
import tomllib

from helpers import events_by_file, load_yaml, run_migrate, write_file, write_rules


def test_double_star_matches_zero_directories(tmp_path):
    configs = tmp_path / "c"
    rules = write_rules(
        tmp_path / "r.json",
        {"m": {"type": "merge_data", "glob": "services/**/*.yaml", "data": {"x": 1}}},
    )
    write_file(configs, "services/top.yaml", "a: 1\n")
    write_file(configs, "services/a/b/deep.yaml", "a: 1\n")
    write_file(configs, "servicesX/no.yaml", "a: 1\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {
        "services/a/b/deep.yaml": ["m"],
        "services/top.yaml": ["m"],
    }


def test_comments_preserved_in_yaml_toml_ini(tmp_path):
    configs = tmp_path / "c"
    rules = write_rules(
        tmp_path / "r.json",
        {
            "a": {"type": "replace_value", "key": "s.port", "value": 9},
            "b": {"type": "rename_key", "old_key": "s.addr", "new_key": "s.address"},
        },
    )
    write_file(configs, "a.yaml", "# head\ns:\n  addr: h  # keep\n  port: 1\n")
    write_file(configs, "a.toml", '# head\n[s]\naddr = "h"  # keep\nport = 1\n')
    write_file(configs, "a.ini", "; head\n[s]\naddr = h\nport = 1\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events_by_file(res.stdout) == {f"a.{e}": ["a", "b"] for e in ("ini", "toml", "yaml")}
    y = (configs / "a.yaml").read_text()
    assert "# head" in y and "# keep" in y
    assert load_yaml(y) == {"s": {"address": "h", "port": 9}}
    t = (configs / "a.toml").read_text()
    assert "# head" in t and "# keep" in t
    assert tomllib.loads(t) == {"s": {"address": "h", "port": 9}}
    assert (configs / "a.ini").read_text() == "; head\n[s]\naddress = h\nport = 9\n"


def test_parse_error_aborts_before_any_write(tmp_path):
    configs = tmp_path / "c"
    rules = write_rules(tmp_path / "r.json", {"r": {"type": "replace_value", "key": "k", "value": 2}})
    write_file(configs, "a.json", '{"k": 1}')
    write_file(configs, "z.json", "{broken")
    res = run_migrate(rules, configs)
    assert res.returncode == 1
    assert "z.json" in res.stderr
    assert json.loads((configs / "a.json").read_text()) == {"k": 1}
