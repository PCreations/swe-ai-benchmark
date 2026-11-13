"""Part 2: fragment expansion, metadata deprecation warnings, fragment errors."""

import pytest

MIN_BASE = """\
experiment_name: exp
training:
  lr: 0.1
resources:
  profile: standard
"""


def assert_ok(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr}"
    assert res.out_files() == ["final_spec.json", "warnings.txt"]


def assert_error(res, codes):
    if isinstance(codes, str):
        codes = {codes}
    assert res.returncode == 1, f"rc={res.returncode} stderr={res.stderr}"
    err = res.error()
    assert err["code"] in codes, err
    assert res.out_files() == [], res.out_files()
    return err


# ---------- spec example 1 ----------

def test_example1_fragment_with_deprecation(case):
    case.set_base(
        "experiment_name: nightly-run\n"
        "training:\n  optimizer: adam\n"
        "resources:\n  profile: standard\n  world_size: 4\n"
        'logging: "{{fragment:json_logger}}"\n'
    )
    case.set_fragment(
        "json_logger",
        '_meta:\n  deprecated_reason: "Use structured_logger"\nlevel: INFO\nformat: json\n',
    )
    case.set_meta('json_logger:\n  deprecated_reason: "Use structured_logger"\n')
    case.set_defaults("training:\n  batch_size: 64\n")
    case.set_flags("{}")
    case.set_env("ENV=prod\n")
    res = case.run()
    assert_ok(res)
    assert res.spec() == {
        "experiment_name": "nightly-run",
        "logging": {"format": "json", "level": "INFO"},
        "resources": {"profile": "standard", "world_size": 4},
        "training": {"batch_size": 64, "optimizer": "adam"},
    }
    assert res.warning_lines() == ["FRAGMENT_DEPRECATED json_logger Use structured_logger"]
    assert res.warnings_text().endswith("\n")


# ---------- basic expansion ----------

def test_object_fragment_expands(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:log}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("log", "level: DEBUG\nsinks: [stdout, file]\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"level": "DEBUG", "sinks": ["stdout", "file"]}
    assert res.warnings_text() == ""


def test_scalar_fragment_expands(case):
    case.set_base(
        "experiment_name: exp\n"
        'training:\n  optimizer: "{{fragment:opt_name}}"\n  epochs: "{{fragment:num_epochs}}"\n'
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_fragment("opt_name", "adamw\n")
    case.set_fragment("num_epochs", "12\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"] == {"optimizer": "adamw", "epochs": 12}


def test_whole_required_section_from_fragment(case):
    case.set_base(
        "experiment_name: exp\n"
        'training: "{{fragment:train_defaults}}"\n'
        'resources: "{{fragment:res_2}}"\n'
    )
    case.set_defaults("{}\n")
    case.set_fragment("train_defaults", "optimizer: sgd\nlr: 0.01\n")
    case.set_fragment("res_2", "profile: big\nworld_size: 2\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["training"] == {"lr": 0.01, "optimizer": "sgd"}
    assert spec["resources"] == {"profile": "big", "world_size": 2}


def test_fragment_inside_array_element(case):
    case.set_base(
        "experiment_name: exp\ntraining:\n  callbacks:\n"
        '    - "{{fragment:early_stop}}"\n    - plain\n'
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_fragment("early_stop", "patience: 3\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"]["callbacks"] == [{"patience": 3}, "plain"]


def test_nested_fragment_chain(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:outer}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("outer", 'level: INFO\nhandler: "{{fragment:middle}}"\n')
    case.set_fragment("middle", 'kind: file\nformat: "{{fragment:inner_1}}"\n')
    case.set_fragment("inner_1", "json\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {
        "level": "INFO",
        "handler": {"kind": "file", "format": "json"},
    }


def test_same_fragment_reused_is_not_a_cycle(case):
    case.set_base(
        MIN_BASE
        + 'a: "{{fragment:left}}"\nb: "{{fragment:right}}"\nc: "{{fragment:shared}}"\n'
    )
    case.set_defaults("{}\n")
    case.set_fragment("left", 'x: "{{fragment:shared}}"\n')
    case.set_fragment("right", 'y: "{{fragment:shared}}"\n')
    case.set_fragment("shared", "v: 1\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["a"] == {"x": {"v": 1}}
    assert spec["b"] == {"y": {"v": 1}}
    assert spec["c"] == {"v": 1}


def test_fragment_in_defaults_layer(case):
    case.set_base(MIN_BASE)
    case.set_defaults('logging: "{{fragment:log}}"\n')
    case.set_fragment("log", "level: WARN\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"level": "WARN"}


def test_fragment_then_overridden_by_later_layer(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:log}}"\n')
    case.set_defaults("{}\n")
    case.set_run("logging:\n  level: ERROR\n")
    case.set_fragment("log", "level: INFO\nformat: json\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"level": "ERROR", "format": "json"}
    assert res.warnings_text() == ""


def test_fragment_anchors_resolved(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:anch}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("anch", "common: &c\n  level: INFO\ncopy: *c\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"common": {"level": "INFO"}, "copy": {"level": "INFO"}}


def test_unknown_files_in_fragments_ignored(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:log}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("log", "level: INFO\n")
    case.write("fragments/notes.txt", ": : [[[ not yaml\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"level": "INFO"}


def test_no_fragments_used_with_meta_present_no_warnings(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_fragment("old", "a: 1\n")
    case.set_meta('old:\n  deprecated_reason: "gone"\n')
    res = case.run()
    assert_ok(res)
    assert res.warnings_text() == ""


# ---------- deprecation warnings ----------

def test_deprecated_fragment_warned_once_for_multiple_uses(case):
    case.set_base(
        MIN_BASE + 'a: "{{fragment:legacy}}"\nb: "{{fragment:legacy}}"\nc: ["{{fragment:legacy}}"]\n'
    )
    case.set_defaults("{}\n")
    case.set_fragment("legacy", "k: v\n")
    case.set_meta('legacy:\n  deprecated_reason: "Use modern_thing instead"\n')
    res = case.run()
    assert_ok(res)
    assert res.warning_lines() == ["FRAGMENT_DEPRECATED legacy Use modern_thing instead"]


def test_deprecated_nested_fragment_warns(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:outer}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("outer", 'h: "{{fragment:old_inner}}"\n')
    case.set_fragment("old_inner", "x: 1\n")
    case.set_meta('old_inner:\n  deprecated_reason: "obsolete"\n')
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"h": {"x": 1}}
    assert res.warning_lines() == ["FRAGMENT_DEPRECATED old_inner obsolete"]


def test_non_deprecated_fragment_no_warning(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:fresh}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("fresh", "x: 1\n")
    case.set_meta('other:\n  deprecated_reason: "nope"\n')
    res = case.run()
    assert_ok(res)
    assert res.warnings_text() == ""


def test_multiple_deprecated_fragments_each_warned(case):
    case.set_base(MIN_BASE + 'a: "{{fragment:old_a}}"\nb: "{{fragment:old_b}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("old_a", "x: 1\n")
    case.set_fragment("old_b", "y: 2\n")
    case.set_meta(
        'old_a:\n  deprecated_reason: "reason a"\nold_b:\n  deprecated_reason: "reason b"\n'
    )
    res = case.run()
    assert_ok(res)
    assert sorted(res.warning_lines()) == [
        "FRAGMENT_DEPRECATED old_a reason a",
        "FRAGMENT_DEPRECATED old_b reason b",
    ]


def test_deprecation_and_conflict_warnings_together(case):
    case.set_base(
        "experiment_name: exp\ntraining:\n  optim: sgd\nresources:\n  profile: p\n"
        'logging: "{{fragment:legacy}}"\n'
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  optim:\n    name: adam\n")
    case.set_fragment("legacy", "level: INFO\n")
    case.set_meta('legacy:\n  deprecated_reason: "old"\n')
    res = case.run()
    assert_ok(res)
    lines = res.warning_lines()
    assert len(lines) == 2, lines
    assert "FRAGMENT_DEPRECATED legacy old" in lines
    assert any(l.startswith("CONFLICT /training/optim ") for l in lines), lines


def test_warnings_deterministic_across_runs(case):
    case.set_base(MIN_BASE + 'a: "{{fragment:old_a}}"\nb: "{{fragment:old_b}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("old_a", "x: 1\n")
    case.set_fragment("old_b", "y: 2\n")
    case.set_meta('old_a:\n  deprecated_reason: "ra"\nold_b:\n  deprecated_reason: "rb"\n')
    first = case.run()
    assert_ok(first)
    w1, s1 = first.warnings_text(), first.spec_text()
    for p in case.out.iterdir():
        p.unlink()
    second = case.run()
    assert_ok(second)
    assert second.warnings_text() == w1
    assert second.spec_text() == s1


# ---------- errors ----------

def test_unknown_fragment(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:does_not_exist}}"\n')
    case.set_defaults("{}\n")
    err = assert_error(case.run(), "UNKNOWN_FRAGMENT")
    assert "does_not_exist" in err["message"]


def test_unknown_nested_fragment(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:outer}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("outer", 'h: "{{fragment:ghost}}"\n')
    err = assert_error(case.run(), "UNKNOWN_FRAGMENT")
    assert "ghost" in err["message"]


def test_direct_self_cycle(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:loop_a}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("loop_a", 'again: "{{fragment:loop_a}}"\n')
    err = assert_error(case.run(), "FRAGMENT_CYCLE")
    assert "loop_a" in err["message"]


def test_indirect_cycle_lists_names(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:cyc_a}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("cyc_a", 'next: "{{fragment:cyc_b}}"\n')
    case.set_fragment("cyc_b", 'next: "{{fragment:cyc_c}}"\n')
    case.set_fragment("cyc_c", 'next: "{{fragment:cyc_a}}"\n')
    err = assert_error(case.run(), "FRAGMENT_CYCLE")
    for name in ("cyc_a", "cyc_b", "cyc_c"):
        assert name in err["message"], err


@pytest.mark.parametrize("name", ["Upper", "has-dash", "dot.ted", "sp ace"])
def test_invalid_fragment_name(case, name):
    case.set_base(MIN_BASE + f'logging: "{{{{fragment:{name}}}}}"\n')
    case.set_defaults("{}\n")
    assert_error(case.run(), "INVALID_TEMPLATE")


def test_array_fragment_where_object_required(case):
    case.set_base(
        "experiment_name: exp\n"
        'training: "{{fragment:list_frag}}"\n'
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_fragment("list_frag", "- a\n- b\n")
    assert_error(case.run(), "INVALID_TEMPLATE")


def test_fragment_with_duplicate_keys_parse_error(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:dup}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("dup", "level: INFO\nlevel: DEBUG\n")
    assert_error(case.run(), "PARSE_ERROR")


def test_unknown_flag_still_invalid_input(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    assert_error(case.run(case.default_args() + ["--templates", "x"]), "INVALID_INPUT")
