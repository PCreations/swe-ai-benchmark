import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import migrate  # noqa: E402


def test_glob_double_star_matches_zero_or_more_dirs():
    assert migrate.glob_matches("**/*.json", "a.json")
    assert migrate.glob_matches("**/*.json", "x/y/a.json")
    assert migrate.glob_matches("services/**", "services/api/main.yaml")
    assert not migrate.glob_matches("services/**", "root.yaml")


def test_glob_single_star_does_not_cross_directories():
    assert migrate.glob_matches("*.json", "a.json")
    assert not migrate.glob_matches("*.json", "sub/a.json")
    assert migrate.glob_matches("sub/?.yaml", "sub/a.yaml")


def test_yaml_ambiguous_strings_are_quoted():
    h = migrate.YamlHandler()
    data = h.load("a: 1\n")
    migrate.deep_merge(data, {"flag": "on", "n": "123", "s": "plain"}, h.prepare)
    out = h.dump(data)
    assert "flag: 'on'" in out
    assert "n: '123'" in out
    assert "s: plain" in out


def test_yaml_rename_keeps_position_and_comment():
    h = migrate.YamlHandler()
    data = h.load("a: 1\nold: 2  # note\nz: 3\n")
    assert migrate.apply_rename(data, {"old_key": "old", "new_key": "new"}, h.prepare)
    assert h.dump(data) == "a: 1\nnew: 2  # note\nz: 3\n"
