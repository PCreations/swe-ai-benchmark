"""Acceptance tests for Part 2: fragments and ${VAR} environment interpolation.

Driven exclusively through the CLI:
    python synth_configs.py --base ... --overrides ... --fragments ... \
        --flags ... --env ... --out ...
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: frag-run
training:
  optimizer: adam
resources:
  profile: standard
"""
DEFAULTS = """\
training:
  batch_size: 32
"""


def setup(tmp_path, base=BASE, defaults=DEFAULTS, run=None, flags="{}",
          env="ENV=prod\n", fragments=None, meta=None):
    inp = tmp_path / "inputs"
    ov = inp / "overrides"
    ov.mkdir(parents=True)
    frag = inp / "fragments"
    frag.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    paths = {
        "base": inp / "base.yaml",
        "overrides": ov,
        "fragments": frag,
        "flags": inp / "flags.json",
        "env": inp / "env.list",
        "out": out,
    }
    paths["base"].write_text(base, encoding="utf-8")
    (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if run is not None:
        (ov / "run.yaml").write_text(run, encoding="utf-8")
    if flags is not None:
        paths["flags"].write_text(flags, encoding="utf-8")
    paths["env"].write_text(env, encoding="utf-8")
    for name, content in (fragments or {}).items():
        (frag / name).write_text(content, encoding="utf-8")
    if meta is not None:
        (frag / "meta.yaml").write_text(meta, encoding="utf-8")
    return paths


def args_for(paths):
    return [
        "--base", str(paths["base"]),
        "--overrides", str(paths["overrides"]),
        "--fragments", str(paths["fragments"]),
        "--flags", str(paths["flags"]),
        "--env", str(paths["env"]),
        "--out", str(paths["out"]),
    ]


def cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def run(tmp_path, **kwargs):
    paths = setup(tmp_path, **kwargs)
    return cli(args_for(paths), tmp_path), paths


def ok(result, paths):
    assert result.returncode == 0, f"stderr={result.stderr!r}"
    assert result.stderr.strip() == ""
    assert sorted(p.name for p in paths["out"].iterdir()) == ["final_spec.json", "warnings.txt"]
    spec_text = (paths["out"] / "final_spec.json").read_bytes().decode("utf-8")
    assert spec_text.endswith("\n")
    spec = json.loads(spec_text)
    warnings = (paths["out"] / "warnings.txt").read_bytes().decode("utf-8")
    lines = [ln for ln in warnings.splitlines() if ln.strip()]
    if lines:
        assert warnings.endswith("\n")
    return spec, spec_text, lines


def err(result, paths, code):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1, f"expected single-line envelope, got {result.stderr!r}"
    envelope = json.loads(lines[0])
    assert set(envelope) == {"error"}
    e = envelope["error"]
    assert e["code"] == code, f"got {e!r}, expected {code}"
    assert isinstance(e["message"], str) and e["message"].strip()
    assert list(paths["out"].iterdir()) == [], "no outputs may be written on error"
    return e


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

EX1_BASE = """\
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  profile: standard
  world_size: 4
logging: "{{fragment:json_logger}}"
"""
EX1_FRAGMENT = """\
_meta:
  deprecated_reason: "Use structured_logger"
level: INFO
format: json
"""
EX1_META = """\
json_logger:
  deprecated_reason: "Use structured_logger"
"""
EX1_DEFAULTS = """\
training:
  batch_size: 64
"""


def test_example1_fragment_with_deprecation(tmp_path):
    result, paths = run(
        tmp_path,
        base=EX1_BASE,
        defaults=EX1_DEFAULTS,
        fragments={"json_logger.yaml": EX1_FRAGMENT},
        meta=EX1_META,
        env="ENV=prod\n",
    )
    spec, text, lines = ok(result, paths)
    assert text == (
        '{"experiment_name":"nightly-run","logging":{"format":"json","level":"INFO"},'
        '"resources":{"profile":"standard","world_size":4},'
        '"training":{"batch_size":64,"optimizer":"adam"}}\n'
    )
    assert lines == ["FRAGMENT_DEPRECATED json_logger Use structured_logger"]


def test_example2_missing_env_var(tmp_path):
    base = """\
experiment_name: ${RUN_NAME}
training:
  optimizer: adam
resources:
  profile: standard
"""
    result, paths = run(tmp_path, base=base, env="# intentionally empty\n")
    e = err(result, paths, "UNKNOWN_ENV_VAR")
    assert "RUN_NAME" in e["message"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_flags_in_any_order_with_fragments(tmp_path):
    paths = setup(
        tmp_path,
        base=BASE + 'logging: "{{fragment:log}}"\n',
        fragments={"log.yaml": "level: WARN\n"},
    )
    args = [
        "--out", str(paths["out"]),
        "--env", str(paths["env"]),
        "--fragments", str(paths["fragments"]),
        "--flags", str(paths["flags"]),
        "--overrides", str(paths["overrides"]),
        "--base", str(paths["base"]),
    ]
    spec, _, _ = ok(cli(args, tmp_path), paths)
    assert spec["logging"] == {"level": "WARN"}


def test_unknown_flag_still_invalid_input(tmp_path):
    paths = setup(tmp_path)
    result = cli(args_for(paths) + ["--templates", str(paths["fragments"])], tmp_path)
    err(result, paths, "INVALID_INPUT")


# ---------------------------------------------------------------------------
# Fragment expansion
# ---------------------------------------------------------------------------


def test_scalar_fragment_inlined(tmp_path):
    base = """\
experiment_name: frag-run
training:
  optimizer: "{{fragment:opt_name}}"
resources:
  profile: standard
"""
    result, paths = run(tmp_path, base=base, fragments={"opt_name.yaml": "sgd\n"})
    spec, _, lines = ok(result, paths)
    assert spec["training"] == {"batch_size": 32, "optimizer": "sgd"}
    assert lines == []


def test_object_fragment_for_required_section(tmp_path):
    base = """\
experiment_name: frag-run
training: "{{fragment:train_v2}}"
resources: "{{fragment:res_4}}"
"""
    fragments = {
        "train_v2.yaml": "optimizer: adamw\nlr: 0.001\n",
        "res_4.yaml": "profile: large\nworld_size: 4\n",
    }
    result, paths = run(tmp_path, base=base, fragments=fragments)
    spec, _, lines = ok(result, paths)
    assert spec == {
        "experiment_name": "frag-run",
        "resources": {"profile": "large", "world_size": 4},
        "training": {"batch_size": 32, "lr": 0.001, "optimizer": "adamw"},
    }
    assert lines == []


def test_nested_fragment_chain(tmp_path):
    base = BASE + 'logging: "{{fragment:outer}}"\n'
    fragments = {
        "outer.yaml": 'sink: "{{fragment:middle}}"\nlevel: INFO\n',
        "middle.yaml": 'kind: file\nformat: "{{fragment:inner_2}}"\n',
        "inner_2.yaml": "json\n",
    }
    result, paths = run(tmp_path, base=base, fragments=fragments)
    spec, _, _ = ok(result, paths)
    assert spec["logging"] == {
        "level": "INFO",
        "sink": {"format": "json", "kind": "file"},
    }


def test_fragment_inside_array(tmp_path):
    base = BASE + 'callbacks:\n  - "{{fragment:early_stop}}"\n  - plain\n'
    fragments = {"early_stop.yaml": "name: early_stop\npatience: 3\n"}
    result, paths = run(tmp_path, base=base, fragments=fragments)
    spec, _, _ = ok(result, paths)
    assert spec["callbacks"] == [{"name": "early_stop", "patience": 3}, "plain"]


def test_same_fragment_used_multiple_times(tmp_path):
    base = BASE + 'train_log: "{{fragment:log}}"\neval_log: "{{fragment:log}}"\n'
    result, paths = run(tmp_path, base=base, fragments={"log.yaml": "level: INFO\n"})
    spec, _, _ = ok(result, paths)
    assert spec["train_log"] == {"level": "INFO"}
    assert spec["eval_log"] == {"level": "INFO"}


def test_fragment_expanded_before_override_merge(tmp_path):
    """Overrides deep-merge into the expanded fragment object without conflicts."""
    base = BASE + 'logging: "{{fragment:log}}"\n'
    defaults = DEFAULTS + "logging:\n  level: DEBUG\n"
    run_yaml = "logging:\n  color: true\n"
    result, paths = run(
        tmp_path,
        base=base,
        defaults=defaults,
        run=run_yaml,
        fragments={"log.yaml": "level: INFO\nformat: json\n"},
    )
    spec, _, lines = ok(result, paths)
    assert spec["logging"] == {"color": True, "format": "json", "level": "DEBUG"}
    assert lines == []


def test_type_conflict_against_expanded_fragment_warns(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    run_yaml = "logging: plain\n"
    result, paths = run(
        tmp_path, base=base, run=run_yaml, fragments={"log.yaml": "level: INFO\n"}
    )
    spec, _, lines = ok(result, paths)
    assert spec["logging"] == "plain"
    assert lines == ["CONFLICT /logging base.yaml -> run.yaml"]


def test_unknown_files_in_fragments_dir_ignored(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    fragments = {
        "log.yaml": "level: INFO\n",
        "README.txt": "{{{ not yaml at all :::\n",
        "notes.md": "- junk\n",
    }
    result, paths = run(tmp_path, base=base, fragments=fragments)
    spec, _, _ = ok(result, paths)
    assert spec["logging"] == {"level": "INFO"}


def test_fragment_anchors_resolved(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    frag = "common: &c\n  level: INFO\nsink:\n  <<: *c\n  path: out.log\n"
    result, paths = run(tmp_path, base=base, fragments={"log.yaml": frag})
    spec, _, _ = ok(result, paths)
    assert spec["logging"] == {
        "common": {"level": "INFO"},
        "sink": {"level": "INFO", "path": "out.log"},
    }


def test_fragment_duplicate_keys_is_parse_error(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    result, paths = run(
        tmp_path, base=base, fragments={"log.yaml": "level: INFO\nlevel: DEBUG\n"}
    )
    err(result, paths, "PARSE_ERROR")


def test_unknown_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:does_not_exist}}"\n'
    result, paths = run(tmp_path, base=base, fragments={"log.yaml": "level: INFO\n"})
    e = err(result, paths, "UNKNOWN_FRAGMENT")
    assert "does_not_exist" in e["message"]


def test_unknown_fragment_nested(tmp_path):
    base = BASE + 'logging: "{{fragment:outer}}"\n'
    fragments = {"outer.yaml": 'sink: "{{fragment:ghost}}"\n'}
    result, paths = run(tmp_path, base=base, fragments=fragments)
    e = err(result, paths, "UNKNOWN_FRAGMENT")
    assert "ghost" in e["message"]


@pytest.mark.parametrize("name", ["Bad", "bad-name", "bad.name", "bad name"])
def test_invalid_fragment_name_is_invalid_template(tmp_path, name):
    base = BASE + f'logging: "{{{{fragment:{name}}}}}"\n'
    result, paths = run(tmp_path, base=base, fragments={"log.yaml": "level: INFO\n"})
    err(result, paths, "INVALID_TEMPLATE")


def test_array_fragment_where_object_required(tmp_path):
    base = """\
experiment_name: frag-run
training: "{{fragment:train_list}}"
resources:
  profile: standard
"""
    result, paths = run(
        tmp_path, base=base, defaults="resources:\n  world_size: 1\n",
        fragments={"train_list.yaml": "- adam\n- sgd\n"},
    )
    err(result, paths, "INVALID_TEMPLATE")


def test_direct_self_cycle(tmp_path):
    base = BASE + 'logging: "{{fragment:loop_a}}"\n'
    fragments = {"loop_a.yaml": 'next: "{{fragment:loop_a}}"\n'}
    result, paths = run(tmp_path, base=base, fragments=fragments)
    e = err(result, paths, "FRAGMENT_CYCLE")
    assert "loop_a" in e["message"]


def test_indirect_cycle_lists_names(tmp_path):
    base = BASE + 'logging: "{{fragment:cyc_a}}"\n'
    fragments = {
        "cyc_a.yaml": 'b: "{{fragment:cyc_b}}"\n',
        "cyc_b.yaml": 'c: "{{fragment:cyc_c}}"\n',
        "cyc_c.yaml": 'a: "{{fragment:cyc_a}}"\n',
    }
    result, paths = run(tmp_path, base=base, fragments=fragments)
    e = err(result, paths, "FRAGMENT_CYCLE")
    for name in ("cyc_a", "cyc_b", "cyc_c"):
        assert name in e["message"]


def test_diamond_reuse_is_not_a_cycle(tmp_path):
    base = BASE + 'logging: "{{fragment:top}}"\n'
    fragments = {
        "top.yaml": 'left: "{{fragment:left}}"\nright: "{{fragment:right}}"\n',
        "left.yaml": 'leaf: "{{fragment:leaf}}"\n',
        "right.yaml": 'leaf: "{{fragment:leaf}}"\n',
        "leaf.yaml": "42\n",
    }
    result, paths = run(tmp_path, base=base, fragments=fragments)
    spec, _, _ = ok(result, paths)
    assert spec["logging"] == {"left": {"leaf": 42}, "right": {"leaf": 42}}


# ---------------------------------------------------------------------------
# Deprecation metadata
# ---------------------------------------------------------------------------


def test_deprecated_fragment_warned_once_for_multiple_uses(tmp_path):
    base = BASE + 'a: "{{fragment:old_log}}"\nb: "{{fragment:old_log}}"\n'
    meta = 'old_log:\n  deprecated_reason: "Use new_log instead"\n'
    result, paths = run(
        tmp_path, base=base, fragments={"old_log.yaml": "level: INFO\n"}, meta=meta
    )
    spec, _, lines = ok(result, paths)
    assert lines == ["FRAGMENT_DEPRECATED old_log Use new_log instead"]
    assert spec["a"] == spec["b"] == {"level": "INFO"}


def test_unused_deprecated_fragment_not_warned(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    meta = 'old_log:\n  deprecated_reason: "gone"\n'
    result, paths = run(
        tmp_path, base=base,
        fragments={"log.yaml": "level: INFO\n", "old_log.yaml": "level: OLD\n"},
        meta=meta,
    )
    _, _, lines = ok(result, paths)
    assert lines == []


def test_nested_deprecated_fragment_warned(tmp_path):
    base = BASE + 'logging: "{{fragment:outer}}"\n'
    meta = 'inner_old:\n  deprecated_reason: "Replaced by inner_new"\n'
    fragments = {
        "outer.yaml": 'sink: "{{fragment:inner_old}}"\n',
        "inner_old.yaml": "kind: file\n",
    }
    result, paths = run(tmp_path, base=base, fragments=fragments, meta=meta)
    spec, _, lines = ok(result, paths)
    assert spec["logging"] == {"sink": {"kind": "file"}}
    assert lines == ["FRAGMENT_DEPRECATED inner_old Replaced by inner_new"]


def test_multiple_deprecated_fragments_and_conflict(tmp_path):
    base = BASE + 'log_a: "{{fragment:dep_a}}"\nlog_b: "{{fragment:dep_b}}"\nmode: fast\n'
    meta = (
        'dep_a:\n  deprecated_reason: "reason A"\n'
        'dep_b:\n  deprecated_reason: "reason B"\n'
    )
    result, paths = run(
        tmp_path, base=base,
        fragments={"dep_a.yaml": "x: 1\n", "dep_b.yaml": "y: 2\n"},
        meta=meta,
        flags='{"mode": [1, 2]}',
    )
    spec, _, lines = ok(result, paths)
    assert spec["mode"] == [1, 2]
    assert sorted(lines) == sorted([
        "CONFLICT /mode base.yaml -> flags.json",
        "FRAGMENT_DEPRECATED dep_a reason A",
        "FRAGMENT_DEPRECATED dep_b reason B",
    ])


def test_fragment_meta_key_not_in_output(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    frag = '_meta:\n  note: internal\nlevel: INFO\n'
    result, paths = run(tmp_path, base=base, fragments={"log.yaml": frag})
    spec, _, _ = ok(result, paths)
    assert spec["logging"] == {"level": "INFO"}


# ---------------------------------------------------------------------------
# Environment interpolation
# ---------------------------------------------------------------------------


def test_env_substitution_basic_and_nested(tmp_path):
    base = """\
experiment_name: run-${ENV}
training:
  optimizer: ${OPT}
  tags:
    - ${ENV}
    - static
resources:
  profile: ${PROFILE}
"""
    env = "ENV=prod\nOPT=adamw\nPROFILE=gpu-large\n"
    result, paths = run(tmp_path, base=base, env=env)
    spec, _, lines = ok(result, paths)
    assert spec == {
        "experiment_name": "run-prod",
        "resources": {"profile": "gpu-large"},
        "training": {"batch_size": 32, "optimizer": "adamw", "tags": ["prod", "static"]},
    }
    assert lines == []


def test_env_multiple_tokens_in_one_string(tmp_path):
    base = BASE + 'path: "/data/${ENV}/${REGION}/${ENV}"\n'
    result, paths = run(tmp_path, base=base, env="ENV=prod\nREGION=eu\n")
    spec, _, _ = ok(result, paths)
    assert spec["path"] == "/data/prod/eu/prod"


def test_env_comments_blank_lines_and_equals_in_value(tmp_path):
    env = "# a comment\n\nURL=http://h/?a=b\n   \n# OTHER=nope\nENV=dev\n"
    base = BASE + 'url: "${URL}"\nenv: "${ENV}"\n'
    result, paths = run(tmp_path, base=base, env=env)
    spec, _, _ = ok(result, paths)
    assert spec["url"] == "http://h/?a=b"
    assert spec["env"] == "dev"


def test_env_commented_var_is_not_defined(tmp_path):
    env = "# OTHER=nope\nENV=dev\n"
    base = BASE + 'other: "${OTHER}"\n'
    result, paths = run(tmp_path, base=base, env=env)
    e = err(result, paths, "UNKNOWN_ENV_VAR")
    assert "OTHER" in e["message"]


def test_env_substitution_result_stays_string(tmp_path):
    # Embedded token: the result is a string under any typing rule
    # (whole-value tokens may be typed, see test_qa4_round2.py).
    base = BASE + 'seed: "s${SEED}"\n'
    result, paths = run(tmp_path, base=base, env="SEED=42\n")
    spec, text, _ = ok(result, paths)
    assert spec["seed"] == "s42"
    assert '"seed":"s42"' in text


def test_double_dollar_has_no_special_meaning(tmp_path):
    base = BASE + 'cost: "$${ENV}"\n'
    result, paths = run(tmp_path, base=base, env="ENV=prod\n")
    spec, _, _ = ok(result, paths)
    assert spec["cost"] == "$prod"


def test_env_applied_in_all_layers_and_fragments(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    defaults = 'training:\n  batch_size: 32\n  device: "${DEVICE}"\n'
    run_yaml = 'output: "/runs/${ENV}"\n'
    flags = '{"owner": "${USER_NAME}"}'
    fragments = {"log.yaml": 'path: "/logs/${ENV}.log"\n'}
    env = "ENV=prod\nDEVICE=cuda\nUSER_NAME=alice\n"
    result, paths = run(
        tmp_path, base=base, defaults=defaults, run=run_yaml, flags=flags,
        fragments=fragments, env=env,
    )
    spec, _, _ = ok(result, paths)
    assert spec["training"]["device"] == "cuda"
    assert spec["output"] == "/runs/prod"
    assert spec["owner"] == "alice"
    assert spec["logging"] == {"path": "/logs/prod.log"}


def test_missing_env_var_in_nested_value(tmp_path):
    base = BASE + 'logging:\n  path: "/logs/${LOG_DIR}/x"\n'
    result, paths = run(tmp_path, base=base, env="ENV=prod\n")
    e = err(result, paths, "UNKNOWN_ENV_VAR")
    assert "LOG_DIR" in e["message"]


def test_missing_env_var_inside_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:log}}"\n'
    result, paths = run(
        tmp_path, base=base, fragments={"log.yaml": 'path: "${NOPE_VAR}"\n'}
    )
    e = err(result, paths, "UNKNOWN_ENV_VAR")
    assert "NOPE_VAR" in e["message"]


def test_overridden_value_with_missing_var_is_not_interpolated(tmp_path):
    """Interpolation happens post-merge, so overwritten values are never scanned."""
    base = BASE + 'output: "/runs/${UNDEFINED_VAR}"\n'
    run_yaml = 'output: "/runs/fixed"\n'
    result, paths = run(tmp_path, base=base, run=run_yaml, env="ENV=prod\n")
    spec, _, _ = ok(result, paths)
    assert spec["output"] == "/runs/fixed"


def test_empty_interpolation_for_experiment_name_is_missing_key(tmp_path):
    base = """\
experiment_name: "${RUN_NAME}"
training:
  optimizer: adam
resources:
  profile: standard
"""
    result, paths = run(tmp_path, base=base, env="RUN_NAME=\n")
    err(result, paths, "MISSING_KEY")


def test_interpolation_produces_no_warnings(tmp_path):
    base = BASE + 'mode: "${MODE}"\n'
    run_yaml = 'mode: "${MODE}-x"\n'
    result, paths = run(tmp_path, base=base, run=run_yaml, env="MODE=123\n")
    spec, _, lines = ok(result, paths)
    assert spec["mode"] == "123-x"
    assert lines == []


def test_deterministic_across_runs(tmp_path):
    outputs = []
    for i in range(2):
        sub = tmp_path / f"r{i}"
        sub.mkdir()
        result, paths = run(
            sub,
            base=EX1_BASE + 'path: "/x/${ENV}"\n',
            defaults=EX1_DEFAULTS,
            fragments={"json_logger.yaml": EX1_FRAGMENT},
            meta=EX1_META,
            flags='{"logging": "plain"}',
        )
        ok(result, paths)
        outputs.append((
            (paths["out"] / "final_spec.json").read_bytes(),
            (paths["out"] / "warnings.txt").read_bytes(),
        ))
    assert outputs[0] == outputs[1]
