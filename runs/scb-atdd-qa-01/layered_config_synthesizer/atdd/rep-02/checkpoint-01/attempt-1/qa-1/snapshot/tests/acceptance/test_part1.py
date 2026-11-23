import json

from conftest import assert_failure, parse_error

VALID_BASE = """\
experiment_name: qp-trials
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 4
"""

SIMPLE_DEFAULTS = """\
training:
  batch_size: 32
"""


def setup_valid(case, base=VALID_BASE, defaults=SIMPLE_DEFAULTS, run=None, flags=None):
    case.write("base.yaml", base)
    case.write("overrides/defaults.yaml", defaults)
    if run is not None:
        case.write("overrides/run.yaml", run)
    if flags is not None:
        case.write("flags.json", flags)


# ---------------------------------------------------------------- success


def test_basic_success_outputs(case):
    setup_valid(case)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr.strip() == ""
    names = sorted(p.name for p in case.out.iterdir())
    assert names == ["final_spec.json", "warnings.txt"]
    spec = case.spec()
    assert spec["experiment_name"] == "qp-trials"
    assert spec["training"]["optimizer"] == "adam"
    assert spec["resources"]["accelerators"] == [{"type": "a100", "count": 4}]


def test_final_spec_ends_with_single_newline(case):
    setup_valid(case)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    raw = (case.out / "final_spec.json").read_bytes()
    raw.decode("utf-8")
    assert raw.endswith(b"\n")
    assert not raw.endswith(b"\n\n")


def test_keys_sorted_at_every_level(case):
    base = """\
zeta: 1
experiment_name: sorted
training:
  zz: 1
  aa:
    y: 2
    b: 3
resources:
  profile: standard
  accelerators:
    - type: v100
      count: 2
      zname: x
"""
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    text = case.spec_text()

    def check(obj):
        if isinstance(obj, dict):
            keys = list(obj.keys())
            assert keys == sorted(keys), keys
            for v in obj.values():
                check(v)
        elif isinstance(obj, list):
            for v in obj:
                check(v)

    check(json.loads(text, object_pairs_hook=lambda pairs: dict(pairs)))
    # also verify against the raw order emitted
    pairs_order = []

    def hook(pairs):
        pairs_order.append([k for k, _ in pairs])
        return dict(pairs)

    json.loads(text, object_pairs_hook=hook)
    for keys in pairs_order:
        assert keys == sorted(keys)


def test_no_warnings_file_is_empty(case):
    setup_valid(case)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").exists()
    assert case.warnings_text().strip() == ""


def test_precedence_flags_over_run_over_base(case):
    setup_valid(
        case,
        run="training:\n  optimizer: sgd\n  lr: 0.1\n",
        flags='{"training": {"optimizer": "adamw"}}',
    )
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    spec = case.spec()
    assert spec["training"]["optimizer"] == "adamw"
    assert spec["training"]["lr"] == 0.1


def test_run_overrides_base(case):
    setup_valid(case, run="experiment_name: from-run\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "from-run"


def test_deep_merge_preserves_lower_keys(case):
    base = VALID_BASE + "  extra:\n    a: 1\n    b: 2\n"
    setup_valid(case, base=base, run="resources:\n  extra:\n    b: 3\n    c: 4\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    res = case.spec()["resources"]
    assert res["extra"] == {"a": 1, "b": 3, "c": 4}
    assert res["accelerators"] == [{"type": "a100", "count": 4}]


def test_arrays_replace_wholesale(case):
    run = """\
resources:
  accelerators:
    - type: h100
      count: 2
"""
    base = VALID_BASE.replace(
        "      count: 4\n", "      count: 4\n    - type: v100\n      count: 1\n"
    )
    setup_valid(case, base=base, run=run)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["resources"]["accelerators"] == [{"type": "h100", "count": 2}]


def test_array_order_preserved(case):
    setup_valid(case, flags='{"training": {"tags": ["z", "a", "m"]}}')
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"]["tags"] == ["z", "a", "m"]


def test_scalar_types_preserved(case):
    base = VALID_BASE + 'meta:\n  s: "42"\n  n: 42\n  f: 1.5\n  t: true\n  fa: false\n  nu: null\n'
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    meta = case.spec()["meta"]
    assert meta["s"] == "42"
    assert meta["n"] == 42 and isinstance(meta["n"], int)
    assert meta["f"] == 1.5
    assert meta["t"] is True
    assert meta["fa"] is False
    assert meta["nu"] is None
    assert "nu" in meta


def test_missing_run_yaml_ok(case):
    setup_valid(case)
    assert not (case.overrides / "run.yaml").exists()
    proc = case.run()
    assert proc.returncode == 0, proc.stderr


def test_missing_flags_file_ok(case):
    setup_valid(case)
    assert not case.flags.exists()
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"


def test_empty_flags_file_ok(case):
    setup_valid(case, flags="")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"


def test_missing_env_file_ok(case):
    setup_valid(case)
    case.env.unlink()
    proc = case.run()
    assert proc.returncode == 0, proc.stderr


def test_env_list_values_parsed_but_ignored(case):
    setup_valid(case)
    case.env.write_text("FOO=bar\nexperiment_name=nope\n", encoding="utf-8")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"


def test_unknown_files_in_overrides_ignored(case):
    setup_valid(case)
    case.write("overrides/other.yaml", "experiment_name: [unclosed\n")
    case.write("overrides/notes.txt", "garbage: : :\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"


def test_flags_in_any_order(case):
    setup_valid(case, flags='{"training": {"optimizer": "adamw"}}')
    args = [
        "--out", str(case.out),
        "--env", str(case.env),
        "--flags", str(case.flags),
        "--base", str(case.base),
        "--overrides", str(case.overrides),
    ]
    proc = case.run(args)
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"]["optimizer"] == "adamw"


def test_duplicate_flag_last_wins(case):
    setup_valid(case)
    other = case.write("other_base.yaml", VALID_BASE.replace("qp-trials", "second"))
    args = ["--base", str(case.base)] + case.default_args()[2:] + ["--base", str(other)]
    proc = case.run(args)
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "second"


def test_yaml_anchors_resolved(case):
    base = """\
common: &common
  type: a100
  count: 2
experiment_name: anchors
training:
  optimizer: adam
resources:
  accelerators:
    - *common
    - *common
"""
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    spec = case.spec()
    assert spec["resources"]["accelerators"] == [
        {"type": "a100", "count": 2},
        {"type": "a100", "count": 2},
    ]


def test_json_subset_base(case):
    base = json.dumps(
        {
            "experiment_name": "json-base",
            "training": {"optimizer": "adam"},
            "resources": {"profile": "standard"},
        }
    )
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    spec = case.spec()
    assert spec["experiment_name"] == "json-base"
    assert spec["resources"]["profile"] == "standard"


def test_profile_alone_satisfies_resources(case):
    base = "experiment_name: p\ntraining: {}\nresources:\n  profile: small\n"
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["resources"]["profile"] == "small"


def test_defaults_fill_missing_top_level_section(case):
    base = "experiment_name: fill\ntraining:\n  optimizer: adam\n"
    defaults = "resources:\n  profile: standard\n  world_size: 2\n"
    setup_valid(case, base=base, defaults=defaults)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    spec = case.spec()
    assert spec["resources"] == {"profile": "standard", "world_size": 2}
    assert spec["training"]["optimizer"] == "adam"


def test_defaults_supply_experiment_name(case):
    base = "training:\n  optimizer: adam\nresources:\n  profile: s\n"
    defaults = "experiment_name: from-defaults\n"
    setup_valid(case, base=base, defaults=defaults)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "from-defaults"


def test_defaults_do_not_override_user_values(case):
    # Merge rule 1 ranks defaults.yaml above base.yaml; user-provided values
    # (run.yaml / flags.json) are the ones defaults must not override.
    defaults = "experiment_name: default-name\n"
    setup_valid(case, defaults=defaults, run="experiment_name: qp-trials\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"


def test_flags_override_defaults(case):
    base = "training:\n  optimizer: adam\nresources:\n  profile: s\n"
    defaults = "experiment_name: default-name\n"
    setup_valid(case, base=base, defaults=defaults, flags='{"experiment_name": "flag-name"}')
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "flag-name"


def test_valid_world_size(case):
    setup_valid(case, run="resources:\n  world_size: 8\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["resources"]["world_size"] == 8


def test_empty_run_yaml_is_noop(case):
    setup_valid(case, run="")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"


def test_deterministic_output(case, tmp_path_factory):
    setup_valid(case, run="training:\n  optimizer: {name: sgd}\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    first_spec = case.spec_text()
    first_warn = case.warnings_text()
    out2 = tmp_path_factory.mktemp("out2")
    args = case.default_args()[:-1] + [str(out2)]
    proc2 = case.run(args)
    assert proc2.returncode == 0, proc2.stderr
    assert (out2 / "final_spec.json").read_text(encoding="utf-8") == first_spec
    assert (out2 / "warnings.txt").read_text(encoding="utf-8") == first_warn


# ---------------------------------------------------------------- warnings


def test_type_conflict_warning_string_to_object(case):
    setup_valid(case, run="training:\n  optimizer:\n    name: sgd\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"]["optimizer"] == {"name": "sgd"}
    lines = case.warning_lines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("CONFLICT /training/optimizer ")
    assert "base.yaml" in lines[0] and "run.yaml" in lines[0]
    assert case.warnings_text().endswith("\n")


def test_type_conflict_warning_array_to_scalar_from_flags(case):
    setup_valid(case, base=VALID_BASE + "tags:\n  - a\n  - b\n", flags='{"tags": "single"}')
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["tags"] == "single"
    lines = case.warning_lines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("CONFLICT /tags ")
    assert "base.yaml" in lines[0] and "flags.json" in lines[0]


def test_same_type_overwrite_is_silent(case):
    setup_valid(
        case,
        run="training:\n  optimizer: sgd\n",
        flags='{"training": {"optimizer": "adamw"}}',
    )
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.warnings_text().strip() == ""


def test_multiple_conflicts_one_line_each(case):
    base = VALID_BASE + "meta:\n  a: 1\n  b: [1, 2]\n"
    setup_valid(case, base=base, run="meta:\n  a: one\n  b: {x: 1}\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    lines = case.warning_lines()
    assert len(lines) == 2, lines
    pointers = sorted(l.split(" ")[1] for l in lines)
    assert pointers == ["/meta/a", "/meta/b"]
    for l in lines:
        assert l.startswith("CONFLICT ")


# ---------------------------------------------------------------- errors


def test_example2_missing_experiment_name(case):
    case.write("base.yaml", "training:\n  optimizer: adam\n")
    case.write("overrides/defaults.yaml", "resources:\n  profile: standard\n")
    err = assert_failure(case.run(), "MISSING_KEY", case.out)
    assert "experiment_name" in err["message"]


def test_stderr_is_single_line_json(case):
    case.write("base.yaml", "training:\n  optimizer: adam\n")
    case.write("overrides/defaults.yaml", "resources:\n  profile: standard\n")
    proc = case.run()
    assert proc.returncode == 1
    lines = [l for l in proc.stderr.splitlines() if l.strip()]
    assert len(lines) == 1
    json.loads(lines[0])


def test_missing_training(case):
    # defaults.yaml must not provide `training` either, otherwise defaults
    # injection would legitimately fill the gap.
    setup_valid(
        case,
        base="experiment_name: x\nresources:\n  profile: s\n",
        defaults="resources:\n  profile: standard\n",
    )
    err = assert_failure(case.run(), "MISSING_KEY", case.out)
    assert "training" in err["message"]


def test_missing_resources(case):
    setup_valid(case, base="experiment_name: x\ntraining: {}\n")
    err = assert_failure(case.run(), "MISSING_KEY", case.out)
    assert "resources" in err["message"]


def test_resources_without_accelerators_or_profile(case):
    setup_valid(case, base="experiment_name: x\ntraining: {}\nresources:\n  world_size: 2\n")
    proc = case.run()
    assert proc.returncode == 1
    err = parse_error(proc.stderr)
    assert err["code"] in ("MISSING_KEY", "INVALID_VALUE")
    assert list(case.out.iterdir()) == []


def test_missing_base_file(case):
    case.write("overrides/defaults.yaml", SIMPLE_DEFAULTS)
    err = assert_failure(case.run(), "MISSING_FILE", case.out)
    assert "base" in err["message"]


def test_missing_defaults_file(case):
    case.write("base.yaml", VALID_BASE)
    err = assert_failure(case.run(), "MISSING_FILE", case.out)
    assert "defaults" in err["message"]


def test_missing_overrides_dir(case):
    case.write("base.yaml", VALID_BASE)
    case.overrides.rmdir()
    assert_failure(case.run(), "MISSING_FILE", case.out)


def test_parse_error_base(case):
    setup_valid(case, base="experiment_name: [unclosed\ntraining: {\n")
    err = assert_failure(case.run(), "PARSE_ERROR", case.out)
    assert "base" in err["message"]


def test_parse_error_run_yaml(case):
    setup_valid(case, run="training: {optimizer: [\n")
    err = assert_failure(case.run(), "PARSE_ERROR", case.out)
    assert "run" in err["message"]


def test_parse_error_flags_json(case):
    setup_valid(case, flags='{"training": ')
    err = assert_failure(case.run(), "PARSE_ERROR", case.out)
    assert "flags" in err["message"]


def test_parse_error_defaults(case):
    setup_valid(case, defaults="training: {batch_size: [\n")
    err = assert_failure(case.run(), "PARSE_ERROR", case.out)
    assert "defaults" in err["message"]


def test_duplicate_keys_parse_error(case):
    setup_valid(case, base=VALID_BASE + "experiment_name: dup\n")
    assert_failure(case.run(), "PARSE_ERROR", case.out)


def test_duplicate_nested_keys_parse_error(case):
    setup_valid(case, run="training:\n  lr: 1\n  lr: 2\n")
    assert_failure(case.run(), "PARSE_ERROR", case.out)


def test_non_object_merged_document(case):
    setup_valid(case, flags='["not", "an", "object"]')
    assert_failure(case.run(), "INVALID_STRUCTURE", case.out)


def test_world_size_zero(case):
    setup_valid(case, run="resources:\n  world_size: 0\n")
    err = assert_failure(case.run(), "INVALID_VALUE", case.out)
    assert "world_size" in err["message"]


def test_world_size_negative(case):
    setup_valid(case, run="resources:\n  world_size: -4\n")
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_world_size_float(case):
    setup_valid(case, run="resources:\n  world_size: 2.5\n")
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_world_size_string(case):
    setup_valid(case, run='resources:\n  world_size: "8"\n')
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_world_size_boolean(case):
    setup_valid(case, run="resources:\n  world_size: true\n")
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_accelerators_not_array(case):
    setup_valid(case, flags='{"resources": {"accelerators": "a100"}}')
    err = assert_failure(case.run(), "INVALID_VALUE", case.out)
    assert "accelerators" in err["message"]


def test_accelerator_missing_count(case):
    setup_valid(case, flags='{"resources": {"accelerators": [{"type": "a100"}]}}')
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_accelerator_zero_count(case):
    setup_valid(case, flags='{"resources": {"accelerators": [{"type": "a100", "count": 0}]}}')
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_accelerator_type_not_string(case):
    setup_valid(case, flags='{"resources": {"accelerators": [{"type": 5, "count": 1}]}}')
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_accelerator_entry_not_object(case):
    setup_valid(case, flags='{"resources": {"accelerators": ["a100"]}}')
    assert_failure(case.run(), "INVALID_VALUE", case.out)


def test_whitespace_experiment_name(case):
    setup_valid(case, flags='{"experiment_name": "   \\t "}')
    proc = case.run()
    assert proc.returncode == 1
    err = parse_error(proc.stderr)
    assert err["code"] in ("INVALID_VALUE", "MISSING_KEY")
    assert "experiment_name" in err["message"]
    assert list(case.out.iterdir()) == []


def test_experiment_name_not_string(case):
    setup_valid(case, flags='{"experiment_name": 123}')
    proc = case.run()
    assert proc.returncode == 1
    err = parse_error(proc.stderr)
    assert err["code"] in ("INVALID_VALUE", "MISSING_KEY")
    assert list(case.out.iterdir()) == []


def test_training_not_object(case):
    setup_valid(case, flags='{"training": "fast"}')
    proc = case.run()
    assert proc.returncode == 1
    parse_error(proc.stderr)
    assert list(case.out.iterdir()) == []


def test_unknown_flag(case):
    setup_valid(case)
    assert_failure(case.run(case.default_args() + ["--bogus", "x"]), "INVALID_INPUT", case.out)


def test_unknown_subcommand(case):
    setup_valid(case)
    assert_failure(case.run(["build"] + case.default_args()), "INVALID_INPUT", case.out)


# ---------------------------------------------------------------- additional coverage


def test_example1_final_spec_exact(case):
    case.write("base.yaml", VALID_BASE)
    case.write(
        "overrides/defaults.yaml",
        "training:\n  batch_size: 32\nresources:\n  profile: standard\n  world_size: 1\n",
    )
    case.write("overrides/run.yaml", "training:\n  batch_size: 64\nresources:\n  world_size: 8\n")
    case.write("flags.json", '{\n  "training": { "optimizer": "adamw" }\n}\n')
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    # QA round 1 (happy_path_layers): defaults.yaml is a merge layer (Merge rule 1),
    # so its resources.profile survives; the literal Example 1 output omitted it.
    assert case.spec() == {
        "experiment_name": "qp-trials",
        "resources": {
            "accelerators": [{"count": 4, "type": "a100"}],
            "profile": "standard",
            "world_size": 8,
        },
        "training": {"batch_size": 64, "optimizer": "adamw"},
    }


def test_warning_line_canonical_format(case):
    setup_valid(case, run="training:\n  optimizer:\n    name: sgd\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.warnings_text() == "CONFLICT /training/optimizer base.yaml -> run.yaml\n"


def test_yaml_block_scalars_comments_and_flow(case):
    base = """\
# leading comment
experiment_name: 'it''s ok'   # trailing comment
training:
  notes: |
    line one
    line two
  folded: >-
    a
    b
  opts: {lr: 0.01, "nest": [1, 2, {k: v}]}
resources:
  profile: "std"
"""
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    spec = case.spec()
    assert spec["experiment_name"] == "it's ok"
    assert spec["training"]["notes"] == "line one\nline two\n"
    assert spec["training"]["folded"] == "a b"
    assert spec["training"]["opts"] == {"lr": 0.01, "nest": [1, 2, {"k": "v"}]}


def test_yaml_merge_key_resolved(case):
    base = """\
shared: &shared
  optimizer: adam
  lr: 0.1
experiment_name: merge
training:
  <<: *shared
  lr: 0.5
resources:
  profile: s
"""
    setup_valid(case, base=base)
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    # SIMPLE_DEFAULTS (defaults.yaml) is a merge layer and contributes batch_size.
    assert case.spec()["training"] == {"optimizer": "adam", "lr": 0.5, "batch_size": 32}
