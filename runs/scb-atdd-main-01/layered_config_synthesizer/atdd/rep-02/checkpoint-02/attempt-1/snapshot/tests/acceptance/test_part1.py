"""Acceptance tests for synth_configs Part 1 (single-run layering).

Only the public CLI interface (`python synth_configs.py ...`) is used.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROG = ROOT / "synth_configs.py"
TIMEOUT = 30

VALID_BASE = """\
experiment_name: qp-trials
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 4
"""

VALID_DEFAULTS = """\
training:
  batch_size: 32
"""


def make_case(tmp_path, base=VALID_BASE, defaults=VALID_DEFAULTS, run=None,
              flags=None, env="", extra_override_files=None):
    """Create an input tree. Pass None to omit a file (base/defaults/flags)."""
    d = tmp_path / "in"
    ov = d / "overrides"
    ov.mkdir(parents=True)
    frag = d / "fragments"  # Part 2: --fragments is always passed
    frag.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    if base is not None:
        (d / "base.yaml").write_text(base, encoding="utf-8")
    if defaults is not None:
        (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if run is not None:
        (ov / "run.yaml").write_text(run, encoding="utf-8")
    if flags is not None:
        (d / "flags.json").write_text(flags, encoding="utf-8")
    if env is not None:
        (d / "env.list").write_text(env, encoding="utf-8")
    for name, content in (extra_override_files or {}).items():
        (ov / name).write_text(content, encoding="utf-8")
    args = {
        "--base": str(d / "base.yaml"),
        "--overrides": str(ov),
        "--fragments": str(frag),
        "--flags": str(d / "flags.json"),
        "--env": str(d / "env.list"),
        "--out": str(out),
    }
    return args, out


def run_cli(args, extra=None, order=None):
    argv = []
    keys = order or list(args.keys())
    for k in keys:
        argv += [k, args[k]]
    if extra:
        argv += extra
    return subprocess.run(
        [sys.executable, str(PROG)] + argv,
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def load_spec(out):
    return json.loads((out / "final_spec.json").read_text(encoding="utf-8"))


def warning_lines(out):
    text = (out / "warnings.txt").read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l.strip()]


def assert_error(proc, code, out=None):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    lines = [l for l in proc.stderr.strip().splitlines() if l.strip()]
    assert len(lines) == 1, proc.stderr
    env = json.loads(lines[0])
    assert env["error"]["code"] == code, env
    assert isinstance(env["error"]["message"], str) and env["error"]["message"]
    if out is not None:
        assert list(out.iterdir()) == [], "no files must be created on error"
    return env


def assert_sorted_keys(obj):
    if isinstance(obj, dict):
        assert list(obj.keys()) == sorted(obj.keys())
        for v in obj.values():
            assert_sorted_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            assert_sorted_keys(v)


# ---------------------------------------------------------------- success


def test_basic_success_outputs(tmp_path):
    args, out = make_case(tmp_path)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert p.stderr == ""
    assert sorted(x.name for x in out.iterdir()) == ["final_spec.json", "warnings.txt"]
    spec = load_spec(out)
    assert spec == {
        "experiment_name": "qp-trials",
        "training": {"optimizer": "adam", "batch_size": 32},
        "resources": {"accelerators": [{"type": "a100", "count": 4}]},
    }


def test_final_spec_sorted_keys_and_trailing_newline(tmp_path):
    base = """\
zeta: 1
experiment_name: e
training: {z: 1, a: {y: 2, b: 3}}
resources:
  profile: std
  accelerators:
    - {type: t, count: 1, alpha: x}
"""
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    raw = (out / "final_spec.json").read_bytes()
    raw.decode("utf-8")
    assert raw.endswith(b"\n") and not raw.endswith(b"\n\n")
    spec = json.loads(raw)
    assert_sorted_keys(spec)


def test_precedence_full_chain(tmp_path):
    base = VALID_BASE + "extra: {a: base, b: base, c: base, d: base}\n"
    defaults = "extra: {b: defaults, c: defaults, d: defaults}\n"
    run = "extra: {c: run, d: run}\n"
    flags = '{"extra": {"d": "flags"}}'
    args, out = make_case(tmp_path, base=base, defaults=defaults, run=run, flags=flags)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["extra"] == {"a": "base", "b": "defaults", "c": "run", "d": "flags"}


def test_deep_merge_nested(tmp_path):
    base = VALID_BASE.replace("training:\n  optimizer: adam\n",
                              "training:\n  optimizer: adam\n  sched:\n    kind: cos\n    warmup: 10\n")
    run = "training:\n  sched:\n    warmup: 20\n    decay: 0.1\n"
    args, out = make_case(tmp_path, base=base, run=run)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["training"] == {
        "optimizer": "adam", "batch_size": 32,
        "sched": {"kind": "cos", "warmup": 20, "decay": 0.1},
    }


def test_arrays_replace_wholesale(tmp_path):
    flags = json.dumps({"resources": {"accelerators": [{"type": "h100", "count": 2}]}})
    base = VALID_BASE.replace("    - type: a100\n      count: 4\n",
                              "    - type: a100\n      count: 4\n    - type: v100\n      count: 1\n")
    args, out = make_case(tmp_path, base=base, flags=flags)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["resources"]["accelerators"] == [{"type": "h100", "count": 2}]


def test_array_order_preserved(tmp_path):
    base = VALID_BASE + "tags: [zeta, alpha, mid]\n"
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["tags"] == ["zeta", "alpha", "mid"]


def test_missing_run_yaml_is_fine(tmp_path):
    args, out = make_case(tmp_path, run=None)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["experiment_name"] == "qp-trials"


def test_flags_missing_file_ok(tmp_path):
    args, out = make_case(tmp_path, flags=None)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr


def test_flags_empty_file_ok(tmp_path):
    args, out = make_case(tmp_path, flags="")
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["experiment_name"] == "qp-trials"


def test_env_contents_ignored_without_tokens(tmp_path):
    # Part 2: env.list is required; unused variables do not change the output.
    args, out = make_case(tmp_path, env="")
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    args2, out2 = make_case(tmp_path / "b", env="FOO=bar\nBAZ=qux\n")
    p2 = run_cli(args2)
    assert p2.returncode == 0, p2.stderr
    assert load_spec(out) == load_spec(out2)


def test_flags_any_order(tmp_path):
    args, out = make_case(tmp_path)
    p = run_cli(args, order=["--out", "--env", "--flags", "--fragments", "--overrides", "--base"])
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["experiment_name"] == "qp-trials"


def test_duplicate_flag_last_wins(tmp_path):
    args, out = make_case(tmp_path)
    other = tmp_path / "other.yaml"
    other.write_text(VALID_BASE.replace("qp-trials", "second"), encoding="utf-8")
    p = run_cli(args, extra=["--base", str(other)])
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["experiment_name"] == "second"


def test_unknown_override_files_ignored(tmp_path):
    args, out = make_case(tmp_path, extra_override_files={
        "notes.txt": "::: not yaml {{{", "other.yaml": "experiment_name: hijack\n"})
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["experiment_name"] == "qp-trials"


def test_yaml_anchors_resolved(tmp_path):
    base = """\
common: &c
  lr: 0.01
  momentum: 0.9
experiment_name: anchors
training: *c
resources:
  profile: standard
"""
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    spec = load_spec(out)
    assert spec["training"] == {"lr": 0.01, "momentum": 0.9, "batch_size": 32}
    assert spec["common"] == {"lr": 0.01, "momentum": 0.9}


def test_json_base_accepted(tmp_path):
    base = json.dumps({"experiment_name": "j", "training": {},
                       "resources": {"profile": "p"}})
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["resources"] == {"profile": "p"}


def test_scalar_types_preserved(tmp_path):
    base = VALID_BASE + 'vals:\n  s: "42"\n  n: 42\n  f: 1.5\n  t: true\n  fa: false\n  nu: null\n'
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["vals"] == {"s": "42", "n": 42, "f": 1.5, "t": True,
                                      "fa": False, "nu": None}


def test_defaults_fill_missing_section(tmp_path):
    base = "experiment_name: x\ntraining: {optimizer: sgd}\n"
    defaults = "resources:\n  profile: standard\n"
    args, out = make_case(tmp_path, base=base, defaults=defaults)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    spec = load_spec(out)
    assert spec["resources"] == {"profile": "standard"}
    assert spec["training"] == {"optimizer": "sgd"}


def test_profile_only_resources_ok(tmp_path):
    base = "experiment_name: x\ntraining: {}\nresources: {profile: big}\n"
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr


def test_world_size_positive_ok(tmp_path):
    flags = '{"resources": {"world_size": 8}}'
    args, out = make_case(tmp_path, flags=flags)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["resources"]["world_size"] == 8


def test_deterministic_output(tmp_path):
    a1, o1 = make_case(tmp_path / "a")
    a2, o2 = make_case(tmp_path / "b")
    assert run_cli(a1).returncode == 0
    assert run_cli(a2).returncode == 0
    assert (o1 / "final_spec.json").read_bytes() == (o2 / "final_spec.json").read_bytes()
    assert (o1 / "warnings.txt").read_bytes() == (o2 / "warnings.txt").read_bytes()


# ---------------------------------------------------------------- warnings


def test_no_warnings_file_empty(tmp_path):
    args, out = make_case(tmp_path)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    text = (out / "warnings.txt").read_text(encoding="utf-8")
    assert text in ("", "\n")


def test_type_conflict_warning(tmp_path):
    base = VALID_BASE + "extra: plain-string\n"
    run = "extra:\n  nested: 1\n"
    args, out = make_case(tmp_path, base=base, run=run)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["extra"] == {"nested": 1}
    lines = warning_lines(out)
    assert len(lines) == 1, lines
    line = lines[0]
    assert line.startswith("CONFLICT /extra ")
    assert "base.yaml" in line and "run.yaml" in line
    assert line.index("base.yaml") < line.index("run.yaml")
    raw = (out / "warnings.txt").read_text(encoding="utf-8")
    assert raw.endswith("\n")


def test_type_conflict_array_to_scalar_flags(tmp_path):
    base = VALID_BASE + "training2:\n  tags: [a, b]\n"
    flags = '{"training2": {"tags": "single"}}'
    args, out = make_case(tmp_path, base=base, flags=flags)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["training2"]["tags"] == "single"
    lines = warning_lines(out)
    assert len(lines) == 1, lines
    assert lines[0].startswith("CONFLICT /training2/tags ")
    assert "base.yaml" in lines[0] and "flags.json" in lines[0]
    assert lines[0].index("base.yaml") < lines[0].index("flags.json")


def test_multiple_conflicts_each_reported(tmp_path):
    base = VALID_BASE + "x1: 1\nx2: [1]\n"
    defaults = VALID_DEFAULTS + "x1: {a: 1}\n"
    flags = '{"x2": "s"}'
    args, out = make_case(tmp_path, base=base, defaults=defaults, flags=flags)
    p = run_cli(args)
    assert p.returncode == 0, p.stderr
    lines = warning_lines(out)
    assert len(lines) == 2, lines
    pointers = sorted(l.split()[1] for l in lines)
    assert pointers == ["/x1", "/x2"]
    assert all(l.startswith("CONFLICT ") for l in lines)


# ---------------------------------------------------------------- errors


def test_missing_base(tmp_path):
    args, out = make_case(tmp_path, base=None)
    p = run_cli(args)
    env = assert_error(p, "MISSING_FILE", out)
    assert "base" in env["error"]["message"]


def test_missing_defaults(tmp_path):
    args, out = make_case(tmp_path, defaults=None)
    p = run_cli(args)
    env = assert_error(p, "MISSING_FILE", out)
    assert "defaults" in env["error"]["message"]


def test_parse_error_base(tmp_path):
    args, out = make_case(tmp_path, base="experiment_name: [unclosed\n  : : {\n")
    assert_error(run_cli(args), "PARSE_ERROR", out)


def test_parse_error_flags(tmp_path):
    args, out = make_case(tmp_path, flags="{not json")
    assert_error(run_cli(args), "PARSE_ERROR", out)


def test_parse_error_run(tmp_path):
    args, out = make_case(tmp_path, run="a: [1, 2\n")
    assert_error(run_cli(args), "PARSE_ERROR", out)


def test_duplicate_keys_parse_error(tmp_path):
    base = VALID_BASE + "experiment_name: dup\n"
    args, out = make_case(tmp_path, base=base)
    assert_error(run_cli(args), "PARSE_ERROR", out)


def test_duplicate_nested_keys_parse_error(tmp_path):
    run = "training:\n  a: 1\n  a: 2\n"
    args, out = make_case(tmp_path, run=run)
    assert_error(run_cli(args), "PARSE_ERROR", out)


def test_missing_experiment_name(tmp_path):
    args, out = make_case(tmp_path, base="training:\n  optimizer: adam\n",
                          defaults="resources:\n  profile: standard\n")
    env = assert_error(run_cli(args), "MISSING_KEY", out)
    assert "experiment_name" in env["error"]["message"]


def test_missing_training(tmp_path):
    base = "experiment_name: x\nresources: {profile: p}\n"
    args, out = make_case(tmp_path, base=base, defaults="other: 1\n")
    env = assert_error(run_cli(args), "MISSING_KEY", out)
    assert "training" in env["error"]["message"]


def test_missing_resources(tmp_path):
    base = "experiment_name: x\ntraining: {}\n"
    args, out = make_case(tmp_path, base=base, defaults="other: 1\n")
    env = assert_error(run_cli(args), "MISSING_KEY", out)
    assert "resources" in env["error"]["message"]


def test_whitespace_experiment_name_rejected(tmp_path):
    base = VALID_BASE.replace("qp-trials", '"   "')
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 1, p.stderr
    code = json.loads(p.stderr.strip())["error"]["code"]
    assert code in ("MISSING_KEY", "INVALID_VALUE")
    assert list(out.iterdir()) == []


def test_non_object_merged_document(tmp_path):
    args, out = make_case(tmp_path, base="- a\n- b\n", defaults="- c\n")
    assert_error(run_cli(args), "INVALID_STRUCTURE", out)


def test_flags_array_makes_non_object(tmp_path):
    args, out = make_case(tmp_path, flags="[1, 2, 3]")
    assert_error(run_cli(args), "INVALID_STRUCTURE", out)


@pytest.mark.parametrize("ws", ["0", "-2", "1.5", '"8"', "true"])
def test_invalid_world_size(tmp_path, ws):
    flags = '{"resources": {"world_size": %s}}' % ws
    args, out = make_case(tmp_path, flags=flags)
    env = assert_error(run_cli(args), "INVALID_VALUE", out)
    assert "world_size" in env["error"]["message"]


@pytest.mark.parametrize("acc", [
    '"a100"',
    '[{"type": "a100"}]',
    '[{"count": 2}]',
    '[{"type": "a100", "count": 0}]',
    '[{"type": 5, "count": 1}]',
    '[{"type": "a100", "count": "2"}]',
    '["a100"]',
])
def test_invalid_accelerators(tmp_path, acc):
    flags = '{"resources": {"accelerators": %s}}' % acc
    args, out = make_case(tmp_path, flags=flags)
    assert_error(run_cli(args), "INVALID_VALUE", out)


def test_resources_without_accelerators_or_profile(tmp_path):
    base = "experiment_name: x\ntraining: {}\nresources: {world_size: 2}\n"
    args, out = make_case(tmp_path, base=base)
    p = run_cli(args)
    assert p.returncode == 1
    code = json.loads(p.stderr.strip())["error"]["code"]
    assert code in ("MISSING_KEY", "INVALID_VALUE")
    assert list(out.iterdir()) == []


def test_unknown_flag(tmp_path):
    args, out = make_case(tmp_path)
    assert_error(run_cli(args, extra=["--bogus", "x"]), "INVALID_INPUT", out)


def test_unknown_subcommand(tmp_path):
    args, out = make_case(tmp_path)
    p = subprocess.run(
        [sys.executable, str(PROG), "build"] + sum(([k, v] for k, v in args.items()), []),
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )
    assert_error(p, "INVALID_INPUT", out)
