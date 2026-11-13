"""Part 2: ${VAR} interpolation sourced from env.list."""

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


def test_example2_missing_env_var(case):
    case.set_base(
        "experiment_name: ${RUN_NAME}\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n"
    )
    case.set_defaults("{}\n")
    case.set_env("# intentionally empty\n")
    err = assert_error(case.run(), "UNKNOWN_ENV_VAR")
    assert "RUN_NAME" in err["message"]


def test_simple_substitution(case):
    case.set_base(
        "experiment_name: ${RUN_NAME}\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n"
    )
    case.set_defaults("{}\n")
    case.set_env("RUN_NAME=nightly\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "nightly"
    assert res.warnings_text() == ""


def test_multiple_tokens_and_repeats_in_one_string(case):
    case.set_base(MIN_BASE + 'path: "/data/${ENV}/${USER_ID}/${ENV}.log"\n')
    case.set_defaults("{}\n")
    case.set_env("ENV=prod\nUSER_ID=u42\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["path"] == "/data/prod/u42/prod.log"


def test_comments_and_blank_lines_ignored(case):
    case.set_base(MIN_BASE + 'region: "${REGION}"\n')
    case.set_defaults("{}\n")
    case.set_env("# leading comment\n\nREGION=eu-west\n\n# REGION=us-east\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["region"] == "eu-west"


def test_value_may_contain_equals(case):
    case.set_base(MIN_BASE + 'dsn: "${DSN}"\n')
    case.set_defaults("{}\n")
    case.set_env("DSN=host=db;port=5432\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["dsn"] == "host=db;port=5432"


def test_substitution_in_nested_maps_and_arrays(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n  opt:\n    name: ${OPT}\n  tags: [\"${T1}\", fixed, \"x-${T1}\"]\n"
        "resources:\n  profile: ${PROFILE}\n"
    )
    case.set_defaults("{}\n")
    case.set_env("OPT=adam\nT1=alpha\nPROFILE=gpu\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["training"]["opt"]["name"] == "adam"
    assert spec["training"]["tags"] == ["alpha", "fixed", "x-alpha"]
    assert spec["resources"]["profile"] == "gpu"


def test_substitution_from_every_layer(case):
    case.set_base(MIN_BASE + "a: ${VA}\n")
    case.set_defaults("b: ${VB}\n")
    case.set_run("c: ${VC}\n")
    case.set_flags('{"d": "${VD}"}')
    case.set_env("VA=1a\nVB=2b\nVC=3c\nVD=4d\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert (spec["a"], spec["b"], spec["c"], spec["d"]) == ("1a", "2b", "3c", "4d")


def test_substitution_inside_fragment_content(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:log}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("log", 'level: "${LOG_LEVEL}"\nfile: "/var/${APP}.log"\n')
    case.set_env("LOG_LEVEL=DEBUG\nAPP=svc\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["logging"] == {"level": "DEBUG", "file": "/var/svc.log"}


def test_overridden_value_with_missing_var_is_not_an_error(case):
    # Interpolation happens post-merge, so an overwritten token never resolves.
    case.set_base(MIN_BASE + "name: ${NOT_DEFINED}\n")
    case.set_defaults("{}\n")
    case.set_flags('{"name": "literal"}')
    res = case.run()
    assert_ok(res)
    assert res.spec()["name"] == "literal"


def test_missing_var_in_nested_value(case):
    case.set_base(MIN_BASE)
    case.set_defaults("training:\n  out: \"/x/${OUTPUT_ROOT}/y\"\n")
    case.set_env("OTHER=1\n")
    err = assert_error(case.run(), "UNKNOWN_ENV_VAR")
    assert "OUTPUT_ROOT" in err["message"]


def test_missing_var_in_fragment(case):
    case.set_base(MIN_BASE + 'logging: "{{fragment:log}}"\n')
    case.set_defaults("{}\n")
    case.set_fragment("log", "level: ${MISSING_LEVEL}\n")
    err = assert_error(case.run(), "UNKNOWN_ENV_VAR")
    assert "MISSING_LEVEL" in err["message"]


def test_empty_interpolated_experiment_name_missing_key(case):
    case.set_base(
        "experiment_name: ${RUN_NAME}\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n"
    )
    case.set_defaults("{}\n")
    case.set_env("RUN_NAME=\n")
    err = assert_error(case.run(), "MISSING_KEY")
    assert "experiment_name" in err["message"]


def test_dollar_dollar_has_no_special_meaning(case):
    case.set_base(MIN_BASE + 'price: "$${AMOUNT}"\nplain: "cost $5"\n')
    case.set_defaults("{}\n")
    case.set_env("AMOUNT=10\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["price"] == "$10"
    assert res.spec()["plain"] == "cost $5"


def test_interpolation_does_not_add_warnings(case):
    case.set_base(MIN_BASE + "name: ${A}\n")
    case.set_defaults("name: ${B}\n")
    case.set_env("A=1\nB=2\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["name"] == "2"
    assert res.warnings_text() == ""


def test_conflict_warning_computed_before_interpolation(case):
    case.set_base(
        "experiment_name: exp\ntraining:\n  optim: ${OPT}\nresources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  optim:\n    name: adam\n")
    case.set_env("OPT=sgd\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"]["optim"] == {"name": "adam"}
    lines = res.warning_lines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("CONFLICT /training/optim ")
