import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("migrate", Path(__file__).resolve().parents[2] / "migrate.py")
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)


@pytest.mark.parametrize(
    "pattern,path,new_path,expected",
    [
        ("services/$name/config.yaml", "services/api/config.yaml", "configs/$name.yaml", "configs/api.yaml"),
        ("services/$name/config.yaml", "services/api/x/config.yaml", "configs/$name.yaml", None),
        ("temp/*.yaml", "temp/app.yaml", "configs/*.yaml", "configs/app.yaml"),
        ("a/$f.json", "a/x.json", "b/${f}.json", "b/x.json"),
        ("services/*/deploy/$env.yaml", "services/api/deploy/prod.yaml", "d/${env}.yaml", "d/prod.yaml"),
    ],
)
def test_path_pattern(pattern, path, new_path, expected):
    found = migrate.match_path_pattern(migrate.compile_path_pattern(pattern), path)
    if expected is None:
        assert found is None
    else:
        assert migrate.fill_template(new_path, *found) == expected


@pytest.mark.parametrize(
    "pattern,valid",
    [("*.yaml", True), ("*.{yaml,yml}", True), ("*.{yaml", False), ("a}", False), ("[ab", False)],
)
def test_validate_glob(pattern, valid):
    assert migrate.validate_glob(pattern) is valid


def test_brace_glob_matches_alternatives():
    assert migrate.glob_match("*.{yaml,yml}", "a.yml")
    assert not migrate.glob_match("*.{yaml,yml}", "a.json")
