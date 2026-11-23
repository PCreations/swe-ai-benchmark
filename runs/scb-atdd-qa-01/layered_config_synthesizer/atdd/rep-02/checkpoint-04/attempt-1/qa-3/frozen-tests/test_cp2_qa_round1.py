"""Acceptance tests reproducing QA round 1 findings for checkpoint 2.

1. warnings.txt with no warnings (19 QA scenarios across checkpoints 1 and 2:
   fragment_inline_basic, nested_fragments, env_basic_interp, array_replace,
   canonical_ordering, defaults_backfill, ...). QA's checkpoint-1 regression
   scenarios are run with the full Part 2 CLI and fail only on warnings.txt, as
   do warning-free Part 2 scenarios. The expected empty form is therefore the
   Part 1 one: a single trailing newline, regardless of whether --fragments is
   passed.
2. interpolation_trimmed: env.list values are trimmed of surrounding whitespace
   before substitution.
3. invalid_template_type: a fragment evaluating to an array where an object is
   required must fail with INVALID_TEMPLATE.
"""
from conftest import assert_failure

BASE = """\
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  profile: standard
  world_size: 4
"""


def p2_args(case):
    return [
        "--base", str(case.base),
        "--overrides", str(case.overrides),
        "--fragments", str(case.root / "fragments"),
        "--flags", str(case.flags),
        "--env", str(case.env),
        "--out", str(case.out),
    ]


def setup(case, base=BASE, defaults="", run=None, flags="{}", env="ENV=prod\n", fragments=None, meta=None):
    case.write("base.yaml", base)
    case.write("overrides/defaults.yaml", defaults)
    if run is not None:
        case.write("overrides/run.yaml", run)
    if flags is not None:
        case.write("flags.json", flags)
    case.write("env.list", env)
    (case.root / "fragments").mkdir(exist_ok=True)
    for name, text in (fragments or {}).items():
        case.write(f"fragments/{name}.yaml", text)
    if meta is not None:
        case.write("fragments/meta.yaml", meta)


def run_ok(case, args=None):
    proc = case.run(args if args is not None else p2_args(case))
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    assert sorted(p.name for p in case.out.iterdir()) == ["final_spec.json", "warnings.txt"]
    return proc


def warnings_bytes(case):
    return (case.out / "warnings.txt").read_bytes()


# ---------------------------------------------------------------- 1. empty warnings form


def test_fragment_inline_basic_no_warnings_is_single_newline(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": "level: INFO\nformat: json\n"})
    run_ok(case)
    assert case.spec()["logging"] == {"format": "json", "level": "INFO"}
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_nested_fragments_no_warnings_is_single_newline(case):
    setup(
        case,
        base=BASE + 'logging: "{{fragment:outer}}"\n',
        fragments={"outer": 'sink: "{{fragment:inner}}"\nlevel: INFO\n', "inner": "kind: file\n"},
    )
    run_ok(case)
    assert case.spec()["logging"] == {"level": "INFO", "sink": {"kind": "file"}}
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_fragment_list_expansion_no_warnings_is_single_newline(case):
    base = (
        "experiment_name: e\ntraining:\n  optimizer: adam\n"
        'resources:\n  accelerators: "{{fragment:accs}}"\n'
    )
    setup(case, base=base, fragments={"accs": "- type: a100\n  count: 2\n"})
    run_ok(case)
    assert case.spec()["resources"]["accelerators"] == [{"count": 2, "type": "a100"}]
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_fragment_override_precedence_no_warnings_is_single_newline(case):
    setup(
        case,
        base=BASE + 'logging: "{{fragment:log}}"\n',
        run="logging:\n  level: DEBUG\n",
        fragments={"log": "level: INFO\nformat: json\n"},
    )
    run_ok(case)
    assert case.spec()["logging"] == {"format": "json", "level": "DEBUG"}
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_env_basic_interp_no_warnings_is_single_newline(case):
    setup(case, base=BASE.replace("nightly-run", "${RUN_NAME}"), env="RUN_NAME=from-env\n")
    run_ok(case)
    assert case.spec()["experiment_name"] == "from-env"
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_flags_env_interpolation_no_warnings_is_single_newline(case):
    setup(case, flags='{"tag": "${ENV}-tag"}', env="ENV=prod\n")
    run_ok(case)
    assert case.spec()["tag"] == "prod-tag"
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_fragment_anchors_no_warnings_is_single_newline(case):
    frag = "common: &c\n  level: INFO\nprimary: *c\nsecondary: *c\n"
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": frag})
    run_ok(case)
    assert case.spec()["logging"]["secondary"] == {"level": "INFO"}
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_ignore_unknown_files_no_warnings_is_single_newline(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": "level: INFO\n"})
    case.write("fragments/README.md", "not yaml: [\n")
    case.write("overrides/notes.txt", "garbage: [\n")
    run_ok(case)
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_checkpoint1_style_case_with_full_cli_no_warnings_is_single_newline(case):
    base = (
        "experiment_name: e\ntraining:\n  optimizer: adam\n"
        "resources:\n  accelerators:\n    - type: a100\n      count: 4\n"
    )
    setup(case, base=base, run="resources:\n  accelerators:\n    - type: h100\n      count: 1\n")
    run_ok(case)
    assert case.spec()["resources"]["accelerators"] == [{"count": 1, "type": "h100"}]
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_missing_flags_file_with_full_cli_no_warnings_is_single_newline(case):
    setup(case, flags=None, defaults="training:\n  batch_size: 8\n")
    assert not case.flags.exists()
    run_ok(case)
    assert warnings_bytes(case) == b"\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_warnings_present_have_no_extra_blank_line(case):
    setup(
        case,
        base=BASE + 'logging: "{{fragment:log}}"\n',
        fragments={"log": "level: INFO\n"},
        meta='log:\n  deprecated_reason: "old"\n',
    )
    run_ok(case)
    # QA cp3 round 2: every warning line is newline-terminated (no extra blank line).
    assert warnings_bytes(case) == b"FRAGMENT_DEPRECATED log old\n"


# ---------------------------------------------------------------- 2. env values trimmed


def test_interpolation_trimmed_env_values(case):
    base = (
        'experiment_name: "${PROJECT}-${REGION}-${STAGE}"\n'
        "training:\n  optimizer: adam\n"
        "resources:\n  profile: standard\n"
        'banner:\n  text: "Running ${STAGE} in ${REGION}"\n'
    )
    env = "PROJECT=  proj\nREGION = us-west\n  STAGE=\tcanary   \n"
    setup(case, base=base, env=env)
    run_ok(case)
    spec = case.spec()
    assert spec["experiment_name"] == "proj-us-west-canary"
    assert spec["banner"]["text"] == "Running canary in us-west"


# ---------------------------------------------------------------- 3. INVALID_TEMPLATE for type


def test_array_fragment_as_accelerator_entry_is_invalid_template(case):
    base = (
        "experiment_name: e\ntraining:\n  optimizer: adam\n"
        'resources:\n  accelerators:\n    - "{{fragment:acc}}"\n'
    )
    setup(case, base=base, fragments={"acc": "- type: a100\n  count: 2\n"})
    assert_failure(case.run(p2_args(case)), "INVALID_TEMPLATE", case.out)


def test_array_fragment_as_whole_layer_is_invalid_template(case):
    setup(case, defaults='"{{fragment:layer}}"\n', fragments={"layer": "- a\n- b\n"})
    assert_failure(case.run(p2_args(case)), "INVALID_TEMPLATE", case.out)
