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


# --- checkpoint 2 internals -------------------------------------------------

def test_pattern_matches_capture_and_indices():
    data = {"s": [{"h": 1}, {"h": 2}], "t": {"a": {"h": 3}}}
    got = [(k, c) for _, k, c in migrate.iter_pattern_matches(data, ["s", "$i", "h"])]
    assert got == [("h", {"i": "0"}), ("h", {"i": "1"})]
    assert len(list(migrate.iter_pattern_matches(data, ["*", "*", "h"]))) == 3


def test_render_template_leaves_unknown_vars():
    assert migrate.render_template("${a}-${b}", {"a": "x"}) == "x-${b}"


def test_strict_equal_distinguishes_bool_and_int():
    assert not migrate.strict_equal(True, 1)
    assert migrate.strict_equal(8080, 8080.0)
    assert not migrate.strict_equal("8080", 8080)


def test_validate_rule_reports_bad_regex():
    err = migrate.validate_rule("r", {"type": "conditional_replace", "key": "k",
                                      "condition": {"current_value_matches": "("}})
    assert err and "'r'" in err


def test_split_path_ignores_dots_inside_brackets():
    assert migrate.split_path("a.b[?v=1.5].c") == ["a", "b[?v=1.5]", "c"]


def test_filter_matches_typed_values():
    data = {"s": [{"k": 1.5, "v": "a"}, {"k": None, "v": "b"}, {"k": "x", "v": "c"}]}
    pick = lambda p: [c[k] for c, k in migrate.find_locations(data, p)]
    assert pick("s[?k=1.5].v") == ["a"]
    assert pick("s[?k=null].v") == ["b"]
    assert pick("s[?k=x&v=c].v") == ["c"]
    assert pick("s[?k=x&v=a].v") == []


def test_remove_directive_drops_empty_parents_only():
    d = {"a": {"b": {"c": "x"}}, "z": 1}
    migrate.remove_directive(d, "a.b.c")
    assert d == {"z": 1}
    d = {"a": {"b": {"c": "x"}, "o": 1}}
    migrate.remove_directive(d, "a.b.c")
    assert d == {"a": {"o": 1}}


def test_merge_parent_child_wins_and_arrays_replace():
    child = {"db": {"host": "p"}, "l": [9]}
    migrate.merge_parent(child, {"db": {"host": "l", "port": 1}, "l": [1, 2], "t": 3}, migrate._identity)
    assert child == {"db": {"host": "p", "port": 1}, "l": [9], "t": 3}


# ---------------------------------------------------------------------------
# Checkpoint 4 helpers
# ---------------------------------------------------------------------------

import pytest  # noqa: E402


def test_path_pattern_captures_variables_and_stars():
    compiled = migrate.compile_path_pattern("services/*/deploy/$env.yaml")
    variables, stars = migrate.match_path_pattern(compiled, "services/api/deploy/prod.yaml")
    assert variables == {"env": "prod"}
    assert stars == ["api"]
    assert migrate.match_path_pattern(compiled, "services/api/x/deploy/prod.yaml") is None


def test_render_path_substitutes_vars_and_positional_stars():
    assert migrate.render_path("configs/$name.yaml", {"name": "api"}) == "configs/api.yaml"
    assert migrate.render_path("configs/${name}.yaml", {"name": "api"}) == "configs/api.yaml"
    assert migrate.render_path("configs/*.yaml", {}, ["app"]) == "configs/app.yaml"


def test_file_glob_braces_and_invalid():
    regexes = migrate.compile_file_glob("*.{yaml,json}")
    assert any(r.match("a.json") for r in regexes)
    assert not any(r.match("a.toml") for r in regexes)
    with pytest.raises(migrate.InvalidPattern):
        migrate.compile_file_glob("*.{yaml")


def test_norm_rel_rejects_escaping_paths():
    assert migrate.norm_rel("a/./b/../c.yaml") == "a/c.yaml"
    assert migrate.norm_rel("../x.yaml") is None
    assert migrate.norm_rel("/abs.yaml") is None
