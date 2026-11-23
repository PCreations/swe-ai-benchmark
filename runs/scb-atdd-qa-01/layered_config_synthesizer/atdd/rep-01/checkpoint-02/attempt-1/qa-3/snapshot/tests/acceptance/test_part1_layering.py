"""Acceptance tests for Part 1 of synth_configs: single-run layered merging.

All tests drive the program exclusively through its CLI:
    python synth_configs.py --base ... --overrides ... --flags ... --env ... --out ...
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

VALID_BASE = """\
experiment_name: exp-one
training:
  optimizer: adam
resources:
  profile: standard
"""

VALID_DEFAULTS = """\
training:
  batch_size: 32
resources:
  profile: standard
"""



def make_inputs(
    tmp_path,
    base=VALID_BASE,
    defaults=VALID_DEFAULTS,
    run=None,
    flags=None,
    env="",
    extra_override_files=None,
):
    """Create input files. Pass None to leave a file absent."""
    inp = tmp_path / "inputs"
    overrides = inp / "overrides"
    overrides.mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir()
    paths = {
        "base": inp / "base.yaml",
        "overrides": overrides,
        "flags": inp / "flags.json",
        "env": inp / "env.list",
        "fragments": inp / "fragments",
        "out": out,
    }
    paths["fragments"].mkdir(parents=True, exist_ok=True)
    if base is not None:
        paths["base"].write_text(base, encoding="utf-8")
    if defaults is not None:
        (overrides / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if run is not None:
        (overrides / "run.yaml").write_text(run, encoding="utf-8")
    if flags is not None:
        paths["flags"].write_text(flags, encoding="utf-8")
    if env is not None:
        paths["env"].write_text(env, encoding="utf-8")
    for name, content in (extra_override_files or {}).items():
        (overrides / name).write_text(content, encoding="utf-8")
    return paths


def default_args(paths):
    return [
        "--base", str(paths["base"]),
        "--overrides", str(paths["overrides"]),
        "--flags", str(paths["flags"]),
        "--env", str(paths["env"]),
        "--fragments", str(paths["fragments"]),
        "--out", str(paths["out"]),
    ]


def run_cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def run_with(tmp_path, args=None, **kwargs):
    paths = make_inputs(tmp_path, **kwargs)
    result = run_cli(args if args is not None else default_args(paths), tmp_path)
    return result, paths


def read_spec(paths):
    raw = (paths["out"] / "final_spec.json").read_bytes()
    text = raw.decode("utf-8")
    return text, json.loads(text)


def read_warnings(paths):
    return (paths["out"] / "warnings.txt").read_bytes().decode("utf-8")


def warning_lines(paths):
    return [ln for ln in read_warnings(paths).splitlines() if ln.strip()]


def assert_success(result, paths):
    assert result.returncode == 0, f"stderr={result.stderr!r}"
    assert result.stderr.strip() == ""
    files = sorted(p.name for p in paths["out"].iterdir())
    assert files == ["final_spec.json", "warnings.txt"]


def assert_error(result, paths, codes):
    if isinstance(codes, str):
        codes = (codes,)
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1, f"expected single-line JSON envelope, got {result.stderr!r}"
    envelope = json.loads(lines[0])
    assert isinstance(envelope, dict) and set(envelope) == {"error"}
    err = envelope["error"]
    assert err["code"] in codes, f"got code {err['code']!r}, expected one of {codes}"
    assert isinstance(err["message"], str) and err["message"].strip()
    if paths is not None and paths["out"].exists():
        assert list(paths["out"].iterdir()) == [], "no files may be written on error"
    return err


def assert_sorted_keys(obj):
    if isinstance(obj, dict):
        keys = list(obj.keys())
        assert keys == sorted(keys), f"keys not sorted: {keys}"
        for v in obj.values():
            assert_sorted_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            assert_sorted_keys(v)


def load_ordered(text):
    return json.loads(text, object_pairs_hook=lambda pairs: dict(pairs))


# ---------------------------------------------------------------------------
# Example 1 from the specification
# ---------------------------------------------------------------------------

EX1_BASE = """\
experiment_name: qp-trials
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 4
"""
EX1_DEFAULTS = """\
training:
  batch_size: 32
resources:
  profile: standard
  world_size: 1
"""
EX1_RUN = """\
training:
  batch_size: 64
resources:
  world_size: 8
"""
EX1_FLAGS = """\
{
  "training": { "optimizer": "adamw" }
}
"""


def test_example1_successful_merge(tmp_path):
    result, paths = run_with(
        tmp_path, base=EX1_BASE, defaults=EX1_DEFAULTS, run=EX1_RUN, flags=EX1_FLAGS
    )
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec == {
        "experiment_name": "qp-trials",
        # QA round 1: defaults.yaml is a full merge layer (load order
        # base -> defaults -> run -> flags), so its nested `profile` survives.
        # The spec's literal example output omits it, contradicting rule 1.
        "resources": {
            "accelerators": [{"count": 4, "type": "a100"}],
            "profile": "standard",
            "world_size": 8,
        },
        "training": {"batch_size": 64, "optimizer": "adamw"},
    }


def test_example1_output_canonical_form(tmp_path):
    result, paths = run_with(
        tmp_path, base=EX1_BASE, defaults=EX1_DEFAULTS, run=EX1_RUN, flags=EX1_FLAGS
    )
    assert_success(result, paths)
    text, _ = read_spec(paths)
    assert text.endswith("\n")
    assert not text.endswith("\n\n")
    assert_sorted_keys(load_ordered(text))


# ---------------------------------------------------------------------------
# Example 2 from the specification
# ---------------------------------------------------------------------------


def test_example2_missing_experiment_name(tmp_path):
    result, paths = run_with(
        tmp_path,
        base="training:\n  optimizer: adam\n",
        defaults="resources:\n  profile: standard\n",
        flags=None,
    )
    err = assert_error(result, paths, "MISSING_KEY")
    assert "experiment_name" in err["message"]


def test_example2_with_zero_byte_flags(tmp_path):
    result, paths = run_with(
        tmp_path,
        base="training:\n  optimizer: adam\n",
        defaults="resources:\n  profile: standard\n",
        flags="",
    )
    err = assert_error(result, paths, "MISSING_KEY")
    assert "experiment_name" in err["message"]


# ---------------------------------------------------------------------------
# Merge semantics
# ---------------------------------------------------------------------------


def test_deep_merge_keeps_lower_keys_and_overrides_conflicts(tmp_path):
    base = """\
experiment_name: deep
training:
  optimizer: adam
  schedule:
    warmup: 10
    decay: cosine
resources:
  profile: standard
"""
    run = """\
training:
  schedule:
    warmup: 20
"""
    result, paths = run_with(tmp_path, base=base, run=run)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["optimizer"] == "adam"
    assert spec["training"]["schedule"] == {"warmup": 20, "decay": "cosine"}
    assert spec["experiment_name"] == "deep"


def test_precedence_flags_over_run_over_base(tmp_path):
    base = """\
experiment_name: base-name
training:
  lr: 0.1
  epochs: 1
  momentum: 0.5
resources:
  profile: standard
"""
    run = """\
training:
  lr: 0.2
  epochs: 2
"""
    flags = '{"training": {"lr": 0.3}}'
    result, paths = run_with(tmp_path, base=base, run=run, flags=flags)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["lr"] == 0.3
    assert spec["training"]["epochs"] == 2
    assert spec["training"]["momentum"] == 0.5


def test_flags_override_experiment_name(tmp_path):
    flags = '{"experiment_name": "from-flags"}'
    result, paths = run_with(tmp_path, flags=flags)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "from-flags"


def test_arrays_replace_wholesale(tmp_path):
    base = """\
experiment_name: arr
training:
  tags: [a, b, c]
resources:
  accelerators:
    - type: a100
      count: 4
    - type: v100
      count: 2
"""
    run = """\
training:
  tags: [z]
resources:
  accelerators:
    - type: h100
      count: 8
"""
    result, paths = run_with(tmp_path, base=base, run=run)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["tags"] == ["z"]
    assert spec["resources"]["accelerators"] == [{"count": 8, "type": "h100"}]


def test_array_order_preserved_from_highest_layer(tmp_path):
    flags = '{"training": {"stages": ["c", "a", "b"]}}'
    base = VALID_BASE.replace("optimizer: adam", "optimizer: adam\n  stages: [a, b, c]")
    result, paths = run_with(tmp_path, base=base, flags=flags)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["stages"] == ["c", "a", "b"]


def test_missing_run_yaml_is_fine(tmp_path):
    result, paths = run_with(tmp_path, run=None, flags='{"training": {"epochs": 3}}')
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["epochs"] == 3
    assert spec["training"]["optimizer"] == "adam"


def test_missing_flags_file_is_fine(tmp_path):
    result, paths = run_with(tmp_path, flags=None)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "exp-one"
    assert spec["training"]["optimizer"] == "adam"


def test_zero_byte_flags_file_is_fine(tmp_path):
    result, paths = run_with(tmp_path, flags="")
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "exp-one"


def test_defaults_fill_missing_top_level_sections(tmp_path):
    base = "experiment_name: needs-defaults\n"
    defaults = """\
training:
  batch_size: 16
resources:
  profile: small
"""
    result, paths = run_with(tmp_path, base=base, defaults=defaults)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"] == {"batch_size": 16}
    assert spec["resources"] == {"profile": "small"}


def test_defaults_do_not_override_user_values(tmp_path):
    # QA round 1: defaults.yaml sits *above* base.yaml in the load order, so
    # "user-provided" values that defaults must not override are those from
    # run.yaml / flags.json (previously this test used base.yaml values).
    base = """\
experiment_name: user-wins
training: {}
resources:
  profile: medium
"""
    defaults = """\
training:
  batch_size: 16
resources:
  profile: small
"""
    result, paths = run_with(
        tmp_path,
        base=base,
        defaults=defaults,
        run="training:\n  batch_size: 128\n",
        flags='{"resources": {"profile": "large"}}',
    )
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["batch_size"] == 128
    assert spec["resources"]["profile"] == "large"


def test_numeric_looking_strings_stay_strings(tmp_path):
    base = """\
experiment_name: "123"
training:
  batch_size: "32"
  lr: 0.001
  steps: 100
resources:
  profile: standard
"""
    # QA round 1: defaults.yaml ranks above base.yaml, so use defaults that do
    # not touch training.batch_size (VALID_DEFAULTS would override it).
    result, paths = run_with(tmp_path, base=base, defaults="resources:\n  profile: standard\n")
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "123"
    assert spec["training"]["batch_size"] == "32"
    assert spec["training"]["steps"] == 100
    assert spec["training"]["lr"] == 0.001


def test_bare_true_false_null_are_json_literals(tmp_path):
    base = """\
experiment_name: literals
training:
  shuffle: true
  pin: false
  seed: null
resources:
  profile: standard
"""
    result, paths = run_with(tmp_path, base=base)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["shuffle"] is True
    assert spec["training"]["pin"] is False
    assert "seed" in spec["training"] and spec["training"]["seed"] is None


def test_yaml_anchors_and_aliases_resolved(tmp_path):
    base = """\
experiment_name: anchors
common: &common
  dropout: 0.1
  layers: 4
training:
  model: *common
resources:
  profile: standard
"""
    result, paths = run_with(tmp_path, base=base)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["model"] == {"dropout": 0.1, "layers": 4}
    assert spec["common"] == {"dropout": 0.1, "layers": 4}


def test_base_may_be_json(tmp_path):
    base = json.dumps(
        {
            "experiment_name": "json-base",
            "training": {"optimizer": "sgd"},
            "resources": {"accelerators": [{"type": "a100", "count": 2}]},
        }
    )
    result, paths = run_with(tmp_path, base=base)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "json-base"
    assert spec["resources"]["accelerators"] == [{"count": 2, "type": "a100"}]


def test_unknown_files_in_overrides_ignored(tmp_path):
    result, paths = run_with(
        tmp_path,
        extra_override_files={
            "other.yaml": "experiment_name: should-not-apply\n",
            "junk.yaml": "{{{ not: valid: yaml",
            "README.txt": "hello",
        },
    )
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "exp-one"


def test_env_list_is_accepted(tmp_path):
    env = "FOO=bar\nTRAIN_SEED=42\n\nEMPTY=\n"
    result, paths = run_with(tmp_path, env=env)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "exp-one"


# ---------------------------------------------------------------------------
# Output canonicalization
# ---------------------------------------------------------------------------


def test_final_spec_keys_sorted_at_every_level(tmp_path):
    base = """\
zeta: 1
experiment_name: sorting
alpha:
  zz: 1
  aa:
    y: 1
    b: 2
training:
  z_last: 1
  a_first: 2
  nested: [{q: 1, c: 2}]
resources:
  profile: standard
"""
    result, paths = run_with(tmp_path, base=base)
    assert_success(result, paths)
    text, spec = read_spec(paths)
    assert_sorted_keys(load_ordered(text))
    assert spec["training"]["nested"] == [{"c": 2, "q": 1}]
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_final_spec_utf8_non_ascii(tmp_path):
    base = VALID_BASE.replace("exp-one", "expérience-日本")
    result, paths = run_with(tmp_path, base=base)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "expérience-日本"


def test_no_warnings_when_no_type_conflicts(tmp_path):
    run = "training:\n  optimizer: sgd\n"
    flags = '{"training": {"optimizer": "adamw"}}'
    result, paths = run_with(tmp_path, run=run, flags=flags)
    assert_success(result, paths)
    content = read_warnings(paths)
    assert content in ("", "\n")


# ---------------------------------------------------------------------------
# Type-conflict warnings
# ---------------------------------------------------------------------------


def test_type_conflict_string_to_object_warns(tmp_path):
    flags = '{"training": {"optimizer": {"name": "adamw", "beta": 0.9}}}'
    result, paths = run_with(tmp_path, flags=flags)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["optimizer"] == {"beta": 0.9, "name": "adamw"}
    lines = warning_lines(paths)
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("CONFLICT /training/optimizer ")
    assert "base.yaml" in line and "flags.json" in line
    assert read_warnings(paths).endswith("\n")


def test_type_conflict_array_to_scalar_from_run(tmp_path):
    base = VALID_BASE.replace("optimizer: adam", "optimizer: adam\n  tags: [a, b]")
    run = "training:\n  tags: single\n"
    result, paths = run_with(tmp_path, base=base, run=run)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["training"]["tags"] == "single"
    lines = warning_lines(paths)
    assert len(lines) == 1
    assert lines[0].startswith("CONFLICT /training/tags ")
    assert "base.yaml" in lines[0] and "run.yaml" in lines[0]


def test_multiple_type_conflicts_each_get_a_line(tmp_path):
    base = """\
experiment_name: multi
training:
  optimizer: adam
  epochs: 10
resources:
  profile: standard
"""
    flags = '{"training": {"optimizer": ["adam", "sgd"], "epochs": "ten"}}'
    result, paths = run_with(tmp_path, base=base, flags=flags)
    assert_success(result, paths)
    lines = warning_lines(paths)
    assert len(lines) == 2
    pointers = sorted(ln.split(" ")[1] for ln in lines)
    assert pointers == ["/training/epochs", "/training/optimizer"]
    for ln in lines:
        assert ln.startswith("CONFLICT ")


def test_same_type_overwrite_is_silent(tmp_path):
    run = """\
training:
  optimizer: sgd
resources:
  profile: large
"""
    result, paths = run_with(tmp_path, run=run)
    assert_success(result, paths)
    assert warning_lines(paths) == []


# ---------------------------------------------------------------------------
# CLI handling
# ---------------------------------------------------------------------------


def test_flags_in_any_order(tmp_path):
    paths = make_inputs(tmp_path)
    args = [
        "--out", str(paths["out"]),
        "--env", str(paths["env"]),
        "--fragments", str(paths["fragments"]),
        "--flags", str(paths["flags"]),
        "--base", str(paths["base"]),
        "--overrides", str(paths["overrides"]),
    ]
    result = run_cli(args, tmp_path)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "exp-one"


def test_duplicate_flag_last_occurrence_wins(tmp_path):
    paths = make_inputs(tmp_path)
    other_base = tmp_path / "inputs" / "other_base.yaml"
    other_base.write_text(VALID_BASE.replace("exp-one", "last-wins"), encoding="utf-8")
    args = ["--base", str(paths["base"])] + default_args(paths)[2:] + [
        "--base", str(other_base)
    ]
    result = run_cli(args, tmp_path)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["experiment_name"] == "last-wins"


def test_unknown_flag_is_invalid_input(tmp_path):
    paths = make_inputs(tmp_path)
    result = run_cli(default_args(paths) + ["--bogus", "x"], tmp_path)
    assert_error(result, paths, "INVALID_INPUT")


def test_unknown_subcommand_is_invalid_input(tmp_path):
    paths = make_inputs(tmp_path)
    result = run_cli(["frobnicate"] + default_args(paths), tmp_path)
    assert_error(result, paths, "INVALID_INPUT")


# ---------------------------------------------------------------------------
# Missing files / parse errors
# ---------------------------------------------------------------------------


def test_missing_base_is_missing_file(tmp_path):
    result, paths = run_with(tmp_path, base=None)
    err = assert_error(result, paths, "MISSING_FILE")
    assert "base" in err["message"]


def test_missing_defaults_is_missing_file(tmp_path):
    result, paths = run_with(tmp_path, defaults=None)
    err = assert_error(result, paths, "MISSING_FILE")
    assert "defaults" in err["message"]


def test_invalid_base_yaml_is_parse_error(tmp_path):
    result, paths = run_with(tmp_path, base="experiment_name: [unclosed\ntraining: {\n")
    err = assert_error(result, paths, "PARSE_ERROR")
    assert "base" in err["message"]


def test_invalid_run_yaml_is_parse_error(tmp_path):
    result, paths = run_with(tmp_path, run="training: {a: 1\n  - broken")
    err = assert_error(result, paths, "PARSE_ERROR")
    assert "run" in err["message"]


def test_invalid_flags_json_is_parse_error(tmp_path):
    result, paths = run_with(tmp_path, flags='{"training": {"optimizer": "adamw",}')
    err = assert_error(result, paths, "PARSE_ERROR")
    assert "flags" in err["message"]


def test_duplicate_keys_in_yaml_is_parse_error(tmp_path):
    base = VALID_BASE + "experiment_name: dup\n"
    result, paths = run_with(tmp_path, base=base)
    assert_error(result, paths, "PARSE_ERROR")


def test_duplicate_nested_keys_in_defaults_is_parse_error(tmp_path):
    defaults = "training:\n  batch_size: 1\n  batch_size: 2\nresources:\n  profile: s\n"
    result, paths = run_with(tmp_path, defaults=defaults)
    assert_error(result, paths, "PARSE_ERROR")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_merged_document_not_object_is_invalid_structure(tmp_path):
    result, paths = run_with(tmp_path, base="- a\n- b\n", defaults="- c\n")
    assert_error(result, paths, "INVALID_STRUCTURE")


def test_missing_training_is_missing_key(tmp_path):
    base = "experiment_name: x\nresources:\n  profile: standard\n"
    defaults = "resources:\n  profile: standard\n"
    result, paths = run_with(tmp_path, base=base, defaults=defaults)
    err = assert_error(result, paths, "MISSING_KEY")
    assert "training" in err["message"]


def test_missing_resources_is_missing_key(tmp_path):
    base = "experiment_name: x\ntraining:\n  optimizer: adam\n"
    defaults = "training:\n  batch_size: 1\n"
    result, paths = run_with(tmp_path, base=base, defaults=defaults)
    err = assert_error(result, paths, "MISSING_KEY")
    assert "resources" in err["message"]


def test_resources_without_accelerators_or_profile_fails(tmp_path):
    base = "experiment_name: x\ntraining: {}\nresources:\n  world_size: 2\n"
    defaults = "training: {}\n"
    result, paths = run_with(tmp_path, base=base, defaults=defaults)
    assert_error(result, paths, ("MISSING_KEY", "INVALID_VALUE"))


@pytest.mark.parametrize("name", ['""', '"   "', '"\\t\\n"'])
def test_blank_experiment_name_rejected(tmp_path, name):
    base = VALID_BASE.replace("exp-one", name)
    result, paths = run_with(tmp_path, base=base)
    err = assert_error(result, paths, ("MISSING_KEY", "INVALID_VALUE"))
    assert "experiment_name" in err["message"]


def test_non_string_experiment_name_rejected(tmp_path):
    base = VALID_BASE.replace("exp-one", "42")
    result, paths = run_with(tmp_path, base=base)
    assert result.returncode == 1
    assert list(paths["out"].iterdir()) == []


def test_training_not_object_rejected(tmp_path):
    # QA round 1: defaults.yaml ranks above base.yaml, so a non-object
    # `training` in base would be replaced by defaults' object. Put it in
    # run.yaml (above defaults) so the merged `training` is really a string.
    result, paths = run_with(tmp_path, run="training: fast\n")
    assert result.returncode == 1
    assert list(paths["out"].iterdir()) == []


@pytest.mark.parametrize("world_size", ["0", "-4", "2.5", '"8"'])
def test_invalid_world_size_is_invalid_value(tmp_path, world_size):
    base = VALID_BASE + f"  world_size: {world_size}\n"
    result, paths = run_with(tmp_path, base=base)
    err = assert_error(result, paths, "INVALID_VALUE")
    assert "world_size" in err["message"]


def test_valid_world_size_accepted(tmp_path):
    base = VALID_BASE + "  world_size: 16\n"
    result, paths = run_with(tmp_path, base=base)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["resources"]["world_size"] == 16


@pytest.mark.parametrize(
    "accelerators",
    [
        "a100",
        "[a100]",
        "[{count: 2}]",
        "[{type: a100}]",
        "[{type: a100, count: 0}]",
        "[{type: a100, count: -1}]",
        "[{type: a100, count: 1.5}]",
        '[{type: a100, count: "2"}]',
        "[{type: 7, count: 2}]",
    ],
)
def test_invalid_accelerators_is_invalid_value(tmp_path, accelerators):
    base = f"""\
experiment_name: acc
training: {{}}
resources:
  accelerators: {accelerators}
"""
    defaults = "training: {}\n"
    result, paths = run_with(tmp_path, base=base, defaults=defaults)
    err = assert_error(result, paths, "INVALID_VALUE")
    assert "accelerators" in err["message"]


def test_valid_accelerators_without_profile_accepted(tmp_path):
    base = """\
experiment_name: acc
training: {}
resources:
  accelerators:
    - {type: a100, count: 2}
    - {type: t4, count: 1}
"""
    defaults = "training: {}\n"
    result, paths = run_with(tmp_path, base=base, defaults=defaults)
    assert_success(result, paths)
    _, spec = read_spec(paths)
    assert spec["resources"]["accelerators"] == [
        {"count": 2, "type": "a100"},
        {"count": 1, "type": "t4"},
    ]


def test_validation_error_from_flags_layer(tmp_path):
    flags = '{"resources": {"world_size": 0}}'
    result, paths = run_with(tmp_path, flags=flags)
    assert_error(result, paths, "INVALID_VALUE")


def test_deterministic_output_across_runs(tmp_path):
    outputs = []
    for i in range(2):
        sub = tmp_path / f"r{i}"
        sub.mkdir()
        result, paths = run_with(
            sub, base=EX1_BASE, defaults=EX1_DEFAULTS, run=EX1_RUN, flags=EX1_FLAGS
        )
        assert_success(result, paths)
        outputs.append(
            (
                (paths["out"] / "final_spec.json").read_bytes(),
                (paths["out"] / "warnings.txt").read_bytes(),
            )
        )
    assert outputs[0] == outputs[1]
