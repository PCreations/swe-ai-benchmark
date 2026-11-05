import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("migrate", Path(__file__).resolve().parents[2] / "migrate.py")
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)


@pytest.mark.parametrize(
    "pattern,path,expected",
    [
        ("**/*", "a.json", True),
        ("**/*", "x/y/a.json", True),
        ("*.json", "a.json", True),
        ("*.json", "sub/a.json", False),
        ("services/**/*.yaml", "services/a.yaml", True),
        ("services/**/*.yaml", "services/x/y/a.yaml", True),
        ("services/**/*.yaml", "other/services/a.yaml", False),
        ("services/**/*.yaml", "services/a.json", False),
        ("app.[jy]*", "app.json", True),
        ("app.?ml", "app.yml", True),
    ],
)
def test_glob_match(pattern, path, expected):
    assert migrate.glob_match(pattern, path) is expected
