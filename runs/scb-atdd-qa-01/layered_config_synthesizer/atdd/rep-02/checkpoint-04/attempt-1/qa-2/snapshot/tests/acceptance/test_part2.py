"""Acceptance tests for Part 2: fragments and ${VAR} environment interpolation."""
import json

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


def setup(case, base=BASE, defaults="", run=None, flags="{}", env="", fragments=None, meta=None):
    case.write("base.yaml", base)
    case.write("overrides/defaults.yaml", defaults)
    if run is not None:
        case.write("overrides/run.yaml", run)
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


def run_fail(case, code, args=None):
    return assert_failure(case.run(args if args is not None else p2_args(case)), code, case.out)


# ---------------------------------------------------------------- spec examples


def test_example1_fragment_with_deprecation(case):
    base = BASE + 'logging: "{{fragment:json_logger}}"\n'
    setup(
        case,
        base=base,
        defaults="training:\n  batch_size: 64\n",
        env="ENV=prod\n",
        fragments={
            "json_logger": '_meta:\n  deprecated_reason: "Use structured_logger"\nlevel: INFO\nformat: json\n'
        },
        meta='json_logger:\n  deprecated_reason: "Use structured_logger"\n',
    )
    run_ok(case)
    assert case.spec_text() == (
        '{"experiment_name":"nightly-run","logging":{"format":"json","level":"INFO"},'
        '"resources":{"profile":"standard","world_size":4},'
        '"training":{"batch_size":64,"optimizer":"adam"}}\n'
    )
    assert case.warnings_text() == "FRAGMENT_DEPRECATED json_logger Use structured_logger\n"


def test_example2_missing_env_var(case):
    base = "experiment_name: ${RUN_NAME}\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n"
    setup(case, base=base, env="# intentionally empty\n")
    err = run_fail(case, "UNKNOWN_ENV_VAR")
    assert "RUN_NAME" in err["message"]


# ---------------------------------------------------------------- CLI / outputs


def test_full_cli_success_and_no_warnings_is_single_newline(case):
    # Corrected after QA round 1: QA's warning-free scenarios (both checkpoints, run
    # with the full CLI) reject a 0-byte file; the Part 1 form (single "\n") is expected.
    setup(case)
    run_ok(case)
    assert case.spec()["experiment_name"] == "nightly-run"
    assert (case.out / "warnings.txt").read_bytes() == b"\n"


def test_full_cli_flags_any_order(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": "level: INFO\n"})
    a = p2_args(case)
    pairs = [a[i:i + 2] for i in range(0, len(a), 2)]
    shuffled = [x for pr in reversed(pairs) for x in pr]
    run_ok(case, shuffled)
    assert case.spec()["logging"] == {"level": "INFO"}


def test_unknown_flag_with_full_cli(case):
    setup(case)
    run_fail(case, "INVALID_INPUT", p2_args(case) + ["--verbose", "x"])


# ---------------------------------------------------------------- fragment expansion


def test_fragment_object_inlined(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n',
          fragments={"log": "level: DEBUG\nsinks:\n  - stdout\n  - file\n"})
    run_ok(case)
    assert case.spec()["logging"] == {"level": "DEBUG", "sinks": ["stdout", "file"]}
    assert case.warnings_text() == "\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_fragment_scalar_inlined(case):
    base = BASE.replace("optimizer: adam", 'optimizer: "{{fragment:opt}}"')
    setup(case, base=base, fragments={"opt": "sgd\n"})
    run_ok(case)
    assert case.spec()["training"]["optimizer"] == "sgd"


def test_fragment_inlined_as_required_section(case):
    base = 'experiment_name: e\ntraining: "{{fragment:train}}"\nresources: "{{fragment:res}}"\n'
    setup(case, base=base, fragments={
        "train": "optimizer: adam\nlr: 0.01\n",
        "res": "profile: standard\nworld_size: 2\n",
    })
    run_ok(case)
    spec = case.spec()
    assert spec["training"] == {"lr": 0.01, "optimizer": "adam"}
    assert spec["resources"] == {"profile": "standard", "world_size": 2}


def test_fragment_inside_array_element(case):
    base = BASE + 'callbacks:\n  - "{{fragment:cb}}"\n  - plain\n'
    setup(case, base=base, fragments={"cb": "name: early_stop\npatience: 3\n"})
    run_ok(case)
    assert case.spec()["callbacks"] == [{"name": "early_stop", "patience": 3}, "plain"]


def test_nested_fragment_chain(case):
    setup(case, base=BASE + 'logging: "{{fragment:outer}}"\n', fragments={
        "outer": 'level: INFO\nhandler: "{{fragment:middle}}"\n',
        "middle": 'kind: file\nformat: "{{fragment:inner}}"\n',
        "inner": "json\n",
    })
    run_ok(case)
    assert case.spec()["logging"] == {"handler": {"format": "json", "kind": "file"}, "level": "INFO"}


def test_fragment_names_with_digits_and_underscores(case):
    setup(case, base=BASE + 'logging: "{{fragment:log_v2_1}}"\n', fragments={"log_v2_1": "level: WARN\n"})
    run_ok(case)
    assert case.spec()["logging"] == {"level": "WARN"}


def test_same_fragment_reused_is_not_a_cycle(case):
    base = BASE + 'a: "{{fragment:x}}"\nb: "{{fragment:y}}"\n'
    setup(case, base=base, fragments={
        "x": 'shared: "{{fragment:common}}"\n',
        "y": 'shared: "{{fragment:common}}"\n',
        "common": "k: v\n",
    })
    run_ok(case)
    spec = case.spec()
    assert spec["a"] == {"shared": {"k": "v"}}
    assert spec["b"] == {"shared": {"k": "v"}}


def test_fragment_overridden_by_defaults_deep_merge(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n',
          defaults="logging:\n  level: ERROR\n",
          fragments={"log": "level: INFO\nformat: json\n"})
    run_ok(case)
    assert case.spec()["logging"] == {"format": "json", "level": "ERROR"}
    assert case.warnings_text() == "\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_fragment_expanded_before_conflict_detection(case):
    # The base value is the expanded object, so replacing it with a string is a type conflict.
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n',
          run="logging: disabled\n",
          fragments={"log": "level: INFO\n"})
    run_ok(case)
    assert case.spec()["logging"] == "disabled"
    assert case.warnings_text() == "CONFLICT /logging base.yaml -> run.yaml\n"


def test_fragment_anchors_resolved(case):
    frag = "defaults: &d\n  level: INFO\nconsole: *d\n"
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": frag})
    run_ok(case)
    assert case.spec()["logging"] == {"console": {"level": "INFO"}, "defaults": {"level": "INFO"}}


def test_unknown_files_in_fragments_ignored(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": "level: INFO\n"})
    case.write("fragments/notes.txt", "garbage: : : [\n")
    case.write("fragments/README.md", "# hi\n")
    run_ok(case)
    assert case.spec()["logging"] == {"level": "INFO"}


# ---------------------------------------------------------------- deprecation metadata


def test_deprecation_warning_emitted_once_for_multiple_uses(case):
    base = BASE + 'a: "{{fragment:old}}"\nb: "{{fragment:old}}"\nc:\n  - "{{fragment:old}}"\n'
    setup(case, base=base, fragments={"old": "x: 1\n"},
          meta='old:\n  deprecated_reason: "Use new instead"\n')
    run_ok(case)
    assert case.warnings_text() == "FRAGMENT_DEPRECATED old Use new instead\n"
    assert case.spec()["c"] == [{"x": 1}]


def test_deprecation_warning_for_nested_fragment(case):
    setup(case, base=BASE + 'logging: "{{fragment:outer}}"\n',
          fragments={"outer": 'inner: "{{fragment:legacy}}"\n', "legacy": "v: 1\n"},
          meta='legacy:\n  deprecated_reason: "gone soon"\n')
    run_ok(case)
    assert case.warnings_text() == "FRAGMENT_DEPRECATED legacy gone soon\n"


def test_unused_deprecated_fragment_no_warning(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n',
          fragments={"log": "level: INFO\n", "old": "x: 1\n"},
          meta='old:\n  deprecated_reason: "obsolete"\n')
    run_ok(case)
    assert case.warnings_text() == "\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_deprecation_and_conflict_warnings_together(case):
    setup(case, base=BASE + 'logging: "{{fragment:old}}"\n',
          flags='{"logging": ["a"]}',
          fragments={"old": "level: INFO\n"},
          meta='old:\n  deprecated_reason: "legacy logger"\n')
    run_ok(case)
    text = case.warnings_text()
    assert text.endswith("\n")  # QA cp3 round 2: every line newline-terminated
    assert sorted(case.warning_lines()) == [
        "CONFLICT /logging base.yaml -> flags.json",
        "FRAGMENT_DEPRECATED old legacy logger",
    ]


def test_meta_yaml_optional(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', fragments={"log": "level: INFO\n"})
    assert not (case.root / "fragments" / "meta.yaml").exists()
    run_ok(case)
    assert case.warnings_text() == "\n"  # QA cp3 round 2: empty warnings file is a single newline


# ---------------------------------------------------------------- fragment errors


def test_unknown_fragment(case):
    setup(case, base=BASE + 'logging: "{{fragment:missing}}"\n')
    err = run_fail(case, "UNKNOWN_FRAGMENT")
    assert "missing" in err["message"]


def test_unknown_nested_fragment(case):
    setup(case, base=BASE + 'logging: "{{fragment:outer}}"\n',
          fragments={"outer": 'x: "{{fragment:nope}}"\n'})
    err = run_fail(case, "UNKNOWN_FRAGMENT")
    assert "nope" in err["message"]


def test_direct_cycle(case):
    setup(case, base=BASE + 'logging: "{{fragment:alpha}}"\n', fragments={
        "alpha": 'x: "{{fragment:beta}}"\n',
        "beta": 'y: "{{fragment:alpha}}"\n',
    })
    err = run_fail(case, "FRAGMENT_CYCLE")
    assert "alpha" in err["message"] and "beta" in err["message"]


def test_indirect_cycle(case):
    setup(case, base=BASE + 'logging: "{{fragment:one}}"\n', fragments={
        "one": 'x: "{{fragment:two}}"\n',
        "two": 'y: "{{fragment:three}}"\n',
        "three": 'z: "{{fragment:one}}"\n',
    })
    err = run_fail(case, "FRAGMENT_CYCLE")
    for name in ("one", "two", "three"):
        assert name in err["message"]


def test_self_cycle(case):
    setup(case, base=BASE + 'logging: "{{fragment:loop}}"\n',
          fragments={"loop": 'again: "{{fragment:loop}}"\n'})
    err = run_fail(case, "FRAGMENT_CYCLE")
    assert "loop" in err["message"]


def test_invalid_fragment_name_uppercase(case):
    setup(case, base=BASE + 'logging: "{{fragment:BadName}}"\n', fragments={"BadName": "a: 1\n"})
    run_fail(case, "INVALID_TEMPLATE")


def test_invalid_fragment_name_dash(case):
    setup(case, base=BASE + 'logging: "{{fragment:json-logger}}"\n', fragments={"json-logger": "a: 1\n"})
    run_fail(case, "INVALID_TEMPLATE")


def test_array_fragment_where_object_required(case):
    base = 'experiment_name: e\ntraining: "{{fragment:train}}"\nresources:\n  profile: standard\n'
    setup(case, base=base, fragments={"train": "- adam\n- sgd\n"})
    run_fail(case, "INVALID_TEMPLATE")


def test_fragment_duplicate_keys_parse_error(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n',
          fragments={"log": "level: INFO\nlevel: DEBUG\n"})
    run_fail(case, "PARSE_ERROR")


# ---------------------------------------------------------------- env interpolation


def test_env_interpolation_basic(case):
    base = BASE.replace("nightly-run", "${RUN_NAME}") + 'env: "${ENV}"\n'
    setup(case, base=base, env="RUN_NAME=from-env\nENV=prod\n")
    run_ok(case)
    spec = case.spec()
    assert spec["experiment_name"] == "from-env"
    assert spec["env"] == "prod"


def test_env_multiple_tokens_in_one_string(case):
    base = BASE + 'path: "/data/${ENV}/${REGION}/${ENV}.log"\n'
    setup(case, base=base, env="ENV=prod\nREGION=eu\n")
    run_ok(case)
    assert case.spec()["path"] == "/data/prod/eu/prod.log"


def test_env_comments_and_blank_lines_ignored(case):
    base = BASE + 'env: "${ENV}"\n'
    setup(case, base=base, env="# header comment\n\nENV=staging\n\n# trailing\n")
    run_ok(case)
    assert case.spec()["env"] == "staging"


def test_env_value_containing_equals(case):
    base = BASE + 'conn: "${DSN}"\n'
    setup(case, base=base, env="DSN=host=db;user=x\n")
    run_ok(case)
    assert case.spec()["conn"] == "host=db;user=x"


def test_env_interpolation_in_nested_and_arrays(case):
    base = BASE + 'tags:\n  - "${ENV}"\n  - fixed\nmeta:\n  deep:\n    owner: "team-${TEAM}"\n'
    setup(case, base=base, env="ENV=prod\nTEAM=ml\n")
    run_ok(case)
    spec = case.spec()
    assert spec["tags"] == ["prod", "fixed"]
    assert spec["meta"] == {"deep": {"owner": "team-ml"}}


def test_env_interpolation_in_fragments_and_flags(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n',
          flags='{"training": {"run_dir": "/runs/${ENV}"}}',
          env="ENV=prod\nLEVEL=WARN\n",
          fragments={"log": 'level: "${LEVEL}"\n'})
    run_ok(case)
    spec = case.spec()
    assert spec["logging"] == {"level": "WARN"}
    assert spec["training"]["run_dir"] == "/runs/prod"


def test_env_interpolation_result_stays_string(case):
    setup(case, base=BASE + 'seed: "${SEED}"\n', env="SEED=42\n")
    run_ok(case)
    assert case.spec()["seed"] == "42"


def test_dollar_dollar_has_no_special_meaning(case):
    setup(case, base=BASE + 'price: "$${AMOUNT}"\n', env="AMOUNT=5\n")
    run_ok(case)
    assert case.spec()["price"] == "$5"


def test_env_interpolation_happens_after_merge(case):
    # The overridden base value references an undefined variable; it never survives the merge.
    base = BASE + 'env: "${UNDEFINED_VAR}"\n'
    setup(case, base=base, run="env: fixed\n")
    run_ok(case)
    assert case.spec()["env"] == "fixed"


def test_env_interpolation_does_not_create_warnings(case):
    base = BASE + 'env: "${ENV}"\n'
    setup(case, base=base, run='env: "${OTHER}"\n', env="ENV=a\nOTHER=b\n")
    run_ok(case)
    assert case.spec()["env"] == "b"
    assert case.warnings_text() == "\n"  # QA cp3 round 2: empty warnings file is a single newline


def test_unknown_env_var_in_nested_value(case):
    setup(case, base=BASE + 'meta:\n  owner: "${OWNER}"\n', env="ENV=prod\n")
    err = run_fail(case, "UNKNOWN_ENV_VAR")
    assert "OWNER" in err["message"]


def test_unknown_env_var_from_fragment(case):
    setup(case, base=BASE + 'logging: "{{fragment:log}}"\n', env="ENV=prod\n",
          fragments={"log": 'level: "${LOG_LEVEL}"\n'})
    err = run_fail(case, "UNKNOWN_ENV_VAR")
    assert "LOG_LEVEL" in err["message"]


def test_interpolated_empty_experiment_name_is_missing_key(case):
    base = BASE.replace("nightly-run", '"${RUN_NAME}"')
    setup(case, base=base, env="RUN_NAME=\n")
    err = run_fail(case, "MISSING_KEY")
    assert "experiment_name" in err["message"]


def test_deterministic_full_run(case, tmp_path_factory):
    base = BASE + 'logging: "{{fragment:old}}"\nenv: "${ENV}"\n'
    setup(case, base=base, run="training:\n  optimizer: [x]\n", env="ENV=prod\n",
          fragments={"old": "level: INFO\nz: 1\na: 2\n"},
          meta='old:\n  deprecated_reason: "legacy"\n')
    run_ok(case)
    first = (case.spec_text(), case.warnings_text())
    for f in case.out.iterdir():
        f.unlink()
    run_ok(case)
    assert (case.spec_text(), case.warnings_text()) == first
    json.loads(first[0])
