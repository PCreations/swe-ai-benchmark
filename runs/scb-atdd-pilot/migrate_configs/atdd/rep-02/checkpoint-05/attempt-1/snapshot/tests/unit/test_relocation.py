import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from migrate import (  # noqa: E402
    compile_file_glob,
    compile_path_pattern,
    expand_braces,
    fill_template,
    match_path_pattern,
)


def test_path_pattern_captures_vars_and_stars():
    rx = compile_path_pattern("services/*/deploy/$env.yaml")
    assert match_path_pattern(rx, "services/api/deploy/prod.yaml") == ({"env": "prod"}, ["api"])
    assert match_path_pattern(rx, "services/api/x/deploy/prod.yaml") is None


def test_fill_template_supports_both_var_syntaxes_and_stars():
    assert fill_template("configs/$name.yaml", {"name": "api"}) == "configs/api.yaml"
    assert fill_template("out/${n}-x/*.yaml", {"n": "a"}, ["app"]) == "out/a-x/app.yaml"


def test_brace_expansion_and_invalid_globs():
    assert expand_braces("*.{yaml,yml}") == ["*.yaml", "*.yml"]
    for bad in ("*.{yaml", "a}.json", "[ab.json"):
        with pytest.raises(ValueError):
            compile_file_glob(bad)
    assert any(r.match("x.yml") for r in compile_file_glob("*.{yaml,yml}"))
