import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from migrate import glob_match  # noqa: E402


def test_double_star_matches_zero_or_more_dirs():
    assert glob_match("config.yaml", "**/*")
    assert glob_match("a/b/c.yaml", "**/*")
    assert glob_match("services/main.yaml", "services/**/*.yaml")
    assert glob_match("services/a/b/main.yaml", "services/**/*.yaml")


def test_single_star_does_not_cross_directories():
    assert glob_match("x.json", "*.json")
    assert not glob_match("only/x.json", "*.json")
    assert not glob_match("services/api/main.json", "services/**/*.yaml")


def test_char_classes_and_question_mark():
    assert glob_match("a1.ini", "a[0-9].ini")
    assert not glob_match("ab.ini", "a[!b].ini")
    assert glob_match("ab.ini", "a?.ini")
