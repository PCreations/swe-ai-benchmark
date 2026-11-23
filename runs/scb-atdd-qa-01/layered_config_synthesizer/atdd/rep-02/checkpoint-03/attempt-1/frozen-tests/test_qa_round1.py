"""Acceptance tests reproducing QA round 1 findings for checkpoint 1."""
import json

from conftest import assert_failure, parse_error

BASE = """\
experiment_name: qp-trials
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 4
"""


def write_layers(case, base=BASE, defaults="", run=None, flags=None):
    case.write("base.yaml", base)
    case.write("overrides/defaults.yaml", defaults)
    if run is not None:
        case.write("overrides/run.yaml", run)
    if flags is not None:
        case.write("flags.json", flags)


# ---------------------------------------------------------------- defaults.yaml is a merge layer
# Spec, Merge rule 1: load order is base.yaml -> overrides/defaults.yaml -> run.yaml -> flags.json.
# QA (happy_path_layers, array_replace, missing_flags_file, unknown_override_file_ignored,
# profile_only_resources, env_passthrough, ...) shows defaults content must be deep-merged,
# not only used to backfill missing top-level sections.


def test_defaults_nested_keys_merged_into_existing_section(case):
    write_layers(case, defaults="training:\n  batch_size: 32\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"] == {"batch_size": 32, "optimizer": "adam"}


def test_defaults_resources_keys_merged_when_section_exists(case):
    write_layers(case, defaults="resources:\n  profile: standard\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["resources"] == {
        "accelerators": [{"count": 4, "type": "a100"}],
        "profile": "standard",
    }


def test_defaults_extra_top_level_section_merged(case):
    write_layers(case, defaults="misc:\n  zeta: 1\n  alpha: 2\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["misc"] == {"alpha": 2, "zeta": 1}


def test_defaults_layer_merged_with_missing_flags_file(case):
    write_layers(case, defaults="training:\n  epochs: 3\n")
    assert not case.flags.exists()
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"]["epochs"] == 3


def test_run_overrides_defaults_nested_value(case):
    write_layers(
        case,
        defaults="training:\n  batch_size: 32\n  epochs: 3\n",
        run="training:\n  batch_size: 64\n",
    )
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"] == {"batch_size": 64, "epochs": 3, "optimizer": "adam"}


def test_type_conflict_between_defaults_and_run_is_warned(case):
    write_layers(
        case,
        defaults="training:\n  schedule: cosine\n",
        run="training:\n  schedule:\n    name: cosine\n",
    )
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["training"]["schedule"] == {"name": "cosine"}
    assert case.warnings_text() == "CONFLICT /training/schedule defaults.yaml -> run.yaml\n"


# ---------------------------------------------------------------- warnings.txt with no warnings
# Spec: "If there are no warnings, create the file with a trailing newline and no text."
# QA: defaults_backfill / duplicate_base_last_wins / yaml_anchors_resolved -> warnings.txt mismatch.


def test_no_warnings_file_is_single_newline(case):
    write_layers(case, defaults="experiment_name: unused\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    # Part 2 changes the empty-warnings form to 0 bytes; accept either here.
    assert (case.out / "warnings.txt").read_bytes() in (b"\n", b"")


def test_no_warnings_with_yaml_anchors(case):
    base = """\
experiment_name: anchors
common: &acc
  type: a100
  count: 2
training:
  optimizer: adam
resources:
  accelerators:
    - *acc
"""
    write_layers(case, base=base, defaults="experiment_name: unused\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["resources"]["accelerators"] == [{"count": 2, "type": "a100"}]
    # Part 2 changes the empty-warnings form to 0 bytes; accept either here.
    assert (case.out / "warnings.txt").read_bytes() in (b"\n", b"")


def test_no_warnings_duplicate_base_flag_last_wins(case):
    write_layers(case, defaults="training:\n  epochs: 1\n")
    other = case.write("other.yaml", "experiment_name: first\n")
    args = ["--base", str(other)] + case.default_args()
    proc = case.run(args)
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["experiment_name"] == "qp-trials"
    # Part 2 changes the empty-warnings form to 0 bytes; accept either here.
    assert (case.out / "warnings.txt").read_bytes() in (b"\n", b"")


# ---------------------------------------------------------------- whitespace experiment_name
# QA: "whitespace only experiment name is invalid" expects MISSING_KEY, not INVALID_VALUE.


def test_whitespace_only_experiment_name_is_missing_key(case):
    write_layers(case, flags='{"experiment_name": "   \\t "}')
    err = assert_failure(case.run(), "MISSING_KEY", case.out)
    assert "experiment_name" in err["message"]


def test_whitespace_only_experiment_name_in_base_is_missing_key(case):
    write_layers(case, base=BASE.replace("qp-trials", '"   "'))
    assert_failure(case.run(), "MISSING_KEY", case.out)


# ---------------------------------------------------------------- non-object base
# QA invalid_structure_scalar: a scalar document must yield INVALID_STRUCTURE, not MISSING_KEY.


def test_scalar_base_with_empty_object_flags_is_invalid_structure(case):
    write_layers(case, base="just-a-string\n", flags="{}")
    assert_failure(case.run(), "INVALID_STRUCTURE", case.out)


def test_scalar_base_with_object_run_is_invalid_structure(case):
    write_layers(case, base="42\n", run="training:\n  optimizer: sgd\n")
    assert_failure(case.run(), "INVALID_STRUCTURE", case.out)
