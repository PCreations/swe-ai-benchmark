"""Error handling: exit code 1, single-line JSON envelope on stderr, no outputs."""

import pytest

MIN_BASE = """\
experiment_name: exp
training:
  lr: 0.1
resources:
  profile: standard
"""


def assert_error(res, codes):
    if isinstance(codes, str):
        codes = {codes}
    assert res.returncode == 1, f"rc={res.returncode} stderr={res.stderr}"
    err = res.error()
    assert err["code"] in codes, err
    assert res.out_files() == [], res.out_files()
    return err


# ---------- MISSING_KEY ----------

def test_example2_missing_experiment_name(case):
    case.set_base("training:\n  optimizer: adam\n")
    case.set_defaults("resources:\n  profile: standard\n")
    err = assert_error(case.run(), "MISSING_KEY")
    assert "experiment_name" in err["message"]


def test_missing_training(case):
    case.set_base("experiment_name: exp\nresources:\n  profile: p\n")
    case.set_defaults("{}\n")
    err = assert_error(case.run(), "MISSING_KEY")
    assert "training" in err["message"]


def test_missing_resources(case):
    case.set_base("experiment_name: exp\ntraining: {}\n")
    case.set_defaults("{}\n")
    err = assert_error(case.run(), "MISSING_KEY")
    assert "resources" in err["message"]


def test_resources_without_accelerators_or_profile(case):
    case.set_base("experiment_name: exp\ntraining: {}\nresources:\n  world_size: 2\n")
    case.set_defaults("{}\n")
    assert_error(case.run(), {"MISSING_KEY", "INVALID_VALUE"})


@pytest.mark.parametrize("name", ['""', '"   "', '"\\t\\n"'])
def test_blank_experiment_name(case, name):
    case.set_base(f"experiment_name: {name}\ntraining: {{}}\nresources:\n  profile: p\n")
    case.set_defaults("{}\n")
    assert_error(case.run(), {"MISSING_KEY", "INVALID_VALUE"})


# ---------- INVALID_VALUE ----------

@pytest.mark.parametrize("ws", ["0", "-1", "2.5", '"8"'])
def test_world_size_not_positive_int(case, ws):
    case.set_base(
        f"experiment_name: exp\ntraining: {{}}\nresources:\n  profile: p\n  world_size: {ws}\n"
    )
    case.set_defaults("{}\n")
    err = assert_error(case.run(), "INVALID_VALUE")
    assert "world_size" in err["message"]


def test_world_size_invalid_from_flags(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_flags('{"resources": {"world_size": 0}}')
    assert_error(case.run(), "INVALID_VALUE")


@pytest.mark.parametrize(
    "acc",
    [
        "[{type: a100, count: 0}]",
        "[{type: a100, count: -2}]",
        "[{type: a100, count: 1.5}]",
        "[{type: a100, count: \"4\"}]",
        "[{type: a100}]",
        "[{count: 4}]",
        "[{type: 7, count: 4}]",
        "[a100]",
        "[{type: a100, count: 4}, 5]",
    ],
)
def test_invalid_accelerators(case, acc):
    case.set_base(
        f"experiment_name: exp\ntraining: {{}}\nresources:\n  accelerators: {acc}\n"
    )
    case.set_defaults("{}\n")
    err = assert_error(case.run(), "INVALID_VALUE")
    assert "accelerators" in err["message"]


# ---------- INVALID_STRUCTURE ----------

def test_merged_not_object(case):
    case.set_base("[1, 2, 3]\n")
    case.set_defaults("[4, 5]\n")
    assert_error(case.run(), "INVALID_STRUCTURE")


def test_merged_scalar_not_object(case):
    case.set_base("just a string\n")
    case.set_defaults("42\n")
    assert_error(case.run(), "INVALID_STRUCTURE")


# ---------- MISSING_FILE ----------

def test_missing_base(case):
    case.set_defaults(MIN_BASE)
    err = assert_error(case.run(), "MISSING_FILE")
    assert "base" in err["message"]


def test_missing_defaults_yaml(case):
    case.set_base(MIN_BASE)
    err = assert_error(case.run(), "MISSING_FILE")
    assert "defaults.yaml" in err["message"]


def test_missing_overrides_dir(case):
    case.set_base(MIN_BASE)
    case.overrides.rmdir()
    assert_error(case.run(), "MISSING_FILE")


# ---------- PARSE_ERROR ----------

def test_base_parse_error(case):
    case.set_base("experiment_name: [unclosed\ntraining: {\n")
    case.set_defaults("{}\n")
    err = assert_error(case.run(), "PARSE_ERROR")
    assert "base" in err["message"]


def test_defaults_parse_error(case):
    case.set_base(MIN_BASE)
    case.set_defaults("training: {a: 1\n")
    err = assert_error(case.run(), "PARSE_ERROR")
    assert "defaults" in err["message"]


def test_run_parse_error(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_run("training:\n  - a\n  b: c\n")
    err = assert_error(case.run(), "PARSE_ERROR")
    assert "run" in err["message"]


def test_flags_parse_error(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_flags('{"training": {"a": 1,}')
    err = assert_error(case.run(), "PARSE_ERROR")
    assert "flags" in err["message"]


def test_duplicate_keys_top_level(case):
    case.set_base(MIN_BASE + "experiment_name: again\n")
    case.set_defaults("{}\n")
    assert_error(case.run(), "PARSE_ERROR")


def test_duplicate_keys_nested(case):
    case.set_base(MIN_BASE)
    case.set_defaults("training:\n  lr: 1\n  lr: 2\n")
    assert_error(case.run(), "PARSE_ERROR")


def test_duplicate_keys_in_flags_json(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_flags('{"training": {"a": 1, "a": 2}}')
    assert_error(case.run(), "PARSE_ERROR")


# ---------- INVALID_INPUT ----------

def test_unknown_flag(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    args = case.default_args() + ["--bogus", "x"]
    assert_error(case.run(args), "INVALID_INPUT")


def test_unknown_subcommand(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    args = ["build"] + case.default_args()
    assert_error(case.run(args), "INVALID_INPUT")


def test_duplicate_out(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    args = case.default_args() + ["--out", str(case.out)]
    assert_error(case.run(args), "INVALID_INPUT")
