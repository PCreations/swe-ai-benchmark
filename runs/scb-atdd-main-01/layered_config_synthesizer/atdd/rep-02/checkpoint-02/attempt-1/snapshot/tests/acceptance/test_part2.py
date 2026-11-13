"""Acceptance tests for synth_configs Part 2 (fragments & env interpolation).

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

BASE = """\
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  profile: standard
  world_size: 4
"""

DEFAULTS = """\
training:
  batch_size: 64
"""


def make_case(tmp_path, base=BASE, defaults=DEFAULTS, run=None, flags="{}",
              env="ENV=prod\n", fragments=None, meta=None):
    d = tmp_path / "in"
    ov = d / "overrides"
    fr = d / "fragments"
    ov.mkdir(parents=True)
    fr.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (d / "base.yaml").write_text(base, encoding="utf-8")
    (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if run is not None:
        (ov / "run.yaml").write_text(run, encoding="utf-8")
    (d / "flags.json").write_text(flags, encoding="utf-8")
    (d / "env.list").write_text(env, encoding="utf-8")
    for name, content in (fragments or {}).items():
        (fr / name).write_text(content, encoding="utf-8")
    if meta is not None:
        (fr / "meta.yaml").write_text(meta, encoding="utf-8")
    args = {
        "--base": str(d / "base.yaml"),
        "--overrides": str(ov),
        "--fragments": str(fr),
        "--flags": str(d / "flags.json"),
        "--env": str(d / "env.list"),
        "--out": str(out),
    }
    return args, out


def run_cli(args, extra=None, order=None):
    argv = []
    for k in (order or list(args.keys())):
        argv += [k, args[k]]
    if extra:
        argv += extra
    return subprocess.run(
        [sys.executable, str(PROG)] + argv,
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def ok(args):
    p = run_cli(args)
    assert p.returncode == 0, (p.stdout, p.stderr)
    return p


def load_spec(out):
    return json.loads((out / "final_spec.json").read_text(encoding="utf-8"))


def warning_lines(out):
    text = (out / "warnings.txt").read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l.strip()]


def assert_error(proc, code, out):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    lines = [l for l in proc.stderr.strip().splitlines() if l.strip()]
    assert len(lines) == 1, proc.stderr
    env = json.loads(lines[0])
    assert env["error"]["code"] == code, env
    assert isinstance(env["error"]["message"], str) and env["error"]["message"]
    assert list(out.iterdir()) == [], "no files must be created on error"
    return env


# ------------------------------------------------------------ spec example 1


def test_example1_fragment_with_deprecation(tmp_path):
    base = BASE + 'logging: "{{fragment:json_logger}}"\n'
    frag = ('_meta:\n  deprecated_reason: "Use structured_logger"\n'
            "level: INFO\nformat: json\n")
    meta = 'json_logger:\n  deprecated_reason: "Use structured_logger"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"json_logger.yaml": frag}, meta=meta)
    p = ok(args)
    assert p.stderr == ""
    assert sorted(x.name for x in out.iterdir()) == ["final_spec.json", "warnings.txt"]
    assert load_spec(out) == {
        "experiment_name": "nightly-run",
        "logging": {"format": "json", "level": "INFO"},
        "resources": {"profile": "standard", "world_size": 4},
        "training": {"batch_size": 64, "optimizer": "adam"},
    }
    raw = (out / "warnings.txt").read_text(encoding="utf-8")
    assert raw == "FRAGMENT_DEPRECATED json_logger Use structured_logger\n"


def test_example2_missing_env_var(tmp_path):
    base = ("experiment_name: ${RUN_NAME}\ntraining:\n  optimizer: adam\n"
            "resources:\n  profile: standard\n")
    args, out = make_case(tmp_path, base=base, env="# intentionally empty\n")
    env = assert_error(run_cli(args), "UNKNOWN_ENV_VAR", out)
    assert "RUN_NAME" in env["error"]["message"]


# ---------------------------------------------------------------- CLI


def test_cli_any_order_with_fragments(tmp_path):
    args, out = make_case(tmp_path)
    p = run_cli(args, order=["--fragments", "--out", "--env", "--base",
                             "--flags", "--overrides"])
    assert p.returncode == 0, p.stderr
    assert load_spec(out)["experiment_name"] == "nightly-run"
    assert (out / "warnings.txt").read_bytes() == b""


def test_cli_unknown_flag_still_rejected(tmp_path):
    args, out = make_case(tmp_path)
    assert_error(run_cli(args, extra=["--templates", "x"]), "INVALID_INPUT", out)


# ---------------------------------------------------------------- fragments


def test_fragment_object_no_meta_no_warning(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"logger.yaml": "level: DEBUG\nsinks: [a, b]\n"})
    ok(args)
    assert load_spec(out)["logging"] == {"level": "DEBUG", "sinks": ["a", "b"]}
    assert warning_lines(out) == []


def test_fragment_scalar_inlined(tmp_path):
    base = BASE.replace("optimizer: adam", 'optimizer: "{{fragment:opt_name}}"')
    args, out = make_case(tmp_path, base=base, fragments={"opt_name.yaml": "sgd\n"})
    ok(args)
    assert load_spec(out)["training"] == {"optimizer": "sgd", "batch_size": 64}


def test_fragment_numeric_scalar_type_preserved(tmp_path):
    base = BASE + 'extra:\n  retries: "{{fragment:retries_3}}"\n'
    args, out = make_case(tmp_path, base=base, fragments={"retries_3.yaml": "3\n"})
    ok(args)
    assert load_spec(out)["extra"] == {"retries": 3}


def test_fragment_as_whole_required_section(tmp_path):
    base = ("experiment_name: x\ntraining: \"{{fragment:train_cfg}}\"\n"
            "resources: \"{{fragment:res2}}\"\n")
    frags = {"train_cfg.yaml": "optimizer: lamb\nlr: 0.1\n",
             "res2.yaml": "accelerators:\n  - type: a100\n    count: 2\n"}
    args, out = make_case(tmp_path, base=base, fragments=frags)
    ok(args)
    spec = load_spec(out)
    assert spec["training"] == {"optimizer": "lamb", "lr": 0.1, "batch_size": 64}
    assert spec["resources"] == {"accelerators": [{"type": "a100", "count": 2}]}


def test_fragment_inside_array(tmp_path):
    base = BASE + 'callbacks:\n  - "{{fragment:cb}}"\n  - plain\n'
    args, out = make_case(tmp_path, base=base, fragments={"cb.yaml": "name: ckpt\nevery: 5\n"})
    ok(args)
    assert load_spec(out)["callbacks"] == [{"name": "ckpt", "every": 5}, "plain"]


def test_nested_fragment_chain(tmp_path):
    base = BASE + 'logging: "{{fragment:outer}}"\n'
    frags = {
        "outer.yaml": 'kind: outer\nchild: "{{fragment:middle}}"\n',
        "middle.yaml": 'kind: middle\nchild: "{{fragment:inner_1}}"\n',
        "inner_1.yaml": "kind: inner\n",
    }
    args, out = make_case(tmp_path, base=base, fragments=frags)
    ok(args)
    assert load_spec(out)["logging"] == {
        "kind": "outer", "child": {"kind": "middle", "child": {"kind": "inner"}}}


def test_same_fragment_used_twice_not_a_cycle(tmp_path):
    base = BASE + 'a: "{{fragment:shared}}"\nb: "{{fragment:shared}}"\n'
    args, out = make_case(tmp_path, base=base, fragments={"shared.yaml": "v: 1\n"})
    ok(args)
    spec = load_spec(out)
    assert spec["a"] == {"v": 1} and spec["b"] == {"v": 1}


def test_diamond_reference_not_a_cycle(tmp_path):
    base = BASE + 'top: "{{fragment:left}}"\nother: "{{fragment:right}}"\n'
    frags = {"left.yaml": 'x: "{{fragment:leaf}}"\n',
             "right.yaml": 'y: "{{fragment:leaf}}"\n',
             "leaf.yaml": "z: 1\n"}
    args, out = make_case(tmp_path, base=base, fragments=frags)
    ok(args)
    spec = load_spec(out)
    assert spec["top"] == {"x": {"z": 1}}
    assert spec["other"] == {"y": {"z": 1}}


def test_overrides_deep_merge_into_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    defaults = DEFAULTS + "logging:\n  level: WARN\n"
    flags = json.dumps({"logging": {"format": "text"}})
    args, out = make_case(tmp_path, base=base, defaults=defaults, flags=flags,
                          fragments={"logger.yaml": "level: INFO\nformat: json\nsink: stdout\n"})
    ok(args)
    assert load_spec(out)["logging"] == {"level": "WARN", "format": "text", "sink": "stdout"}
    # Fragment expanded before merging: string placeholder vs object is no conflict.
    assert warning_lines(out) == []


def test_conflict_warning_against_fragment_content(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    run = "logging:\n  level: [a, b]\n"
    args, out = make_case(tmp_path, base=base, run=run,
                          fragments={"logger.yaml": "level: INFO\n"})
    ok(args)
    assert load_spec(out)["logging"] == {"level": ["a", "b"]}
    lines = warning_lines(out)
    assert len(lines) == 1, lines
    assert lines[0].startswith("CONFLICT /logging/level ")
    assert "run.yaml" in lines[0] and " -> " in lines[0]


def test_unknown_files_in_fragments_ignored(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    frags = {"logger.yaml": "level: INFO\n", "README.txt": "::: {{{ not yaml",
             "notes.md": "# hi\n"}
    args, out = make_case(tmp_path, base=base, fragments=frags)
    ok(args)
    assert load_spec(out)["logging"] == {"level": "INFO"}


def test_fragment_anchors_resolved(tmp_path):
    base = BASE + 'logging: "{{fragment:anch}}"\n'
    frag = "common: &c\n  a: 1\nfirst: *c\nsecond: *c\n"
    args, out = make_case(tmp_path, base=base, fragments={"anch.yaml": frag})
    ok(args)
    assert load_spec(out)["logging"] == {"common": {"a": 1}, "first": {"a": 1},
                                         "second": {"a": 1}}


def test_fragment_output_canonical(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"logger.yaml": "zeta: 1\nalpha: {y: 1, b: 2}\n"})
    ok(args)
    raw = (out / "final_spec.json").read_bytes()
    assert raw.endswith(b"\n")
    spec = json.loads(raw)

    def check(o):
        if isinstance(o, dict):
            assert list(o) == sorted(o)
            for v in o.values():
                check(v)
    check(spec)


# ---------------------------------------------------------------- deprecations


def test_deprecated_fragment_used_twice_single_warning(tmp_path):
    base = BASE + 'a: "{{fragment:old_one}}"\nb: "{{fragment:old_one}}"\n'
    meta = 'old_one:\n  deprecated_reason: "Replaced by new_one"\n'
    args, out = make_case(tmp_path, base=base, fragments={"old_one.yaml": "v: 1\n"}, meta=meta)
    ok(args)
    assert warning_lines(out) == ["FRAGMENT_DEPRECATED old_one Replaced by new_one"]


def test_unused_deprecated_fragment_no_warning(tmp_path):
    base = BASE + 'a: "{{fragment:fresh}}"\n'
    meta = 'stale:\n  deprecated_reason: "gone"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"fresh.yaml": "v: 1\n", "stale.yaml": "v: 2\n"}, meta=meta)
    ok(args)
    assert (out / "warnings.txt").read_bytes() == b""


def test_deprecated_nested_fragment_warns(tmp_path):
    base = BASE + 'a: "{{fragment:wrapper}}"\n'
    frags = {"wrapper.yaml": 'inner: "{{fragment:legacy}}"\n', "legacy.yaml": "v: 1\n"}
    meta = 'legacy:\n  deprecated_reason: "legacy format"\n'
    args, out = make_case(tmp_path, base=base, fragments=frags, meta=meta)
    ok(args)
    assert load_spec(out)["a"] == {"inner": {"v": 1}}
    assert warning_lines(out) == ["FRAGMENT_DEPRECATED legacy legacy format"]


def test_multiple_deprecations_and_conflict(tmp_path):
    base = BASE + 'a: "{{fragment:dep_a}}"\nb: "{{fragment:dep_b}}"\nx: 1\n'
    run = "x: [1]\n"
    meta = 'dep_a:\n  deprecated_reason: "reason a"\ndep_b:\n  deprecated_reason: "reason b"\n'
    args, out = make_case(tmp_path, base=base, run=run, meta=meta,
                          fragments={"dep_a.yaml": "v: 1\n", "dep_b.yaml": "v: 2\n"})
    ok(args)
    lines = warning_lines(out)
    assert len(lines) == 3, lines
    assert "FRAGMENT_DEPRECATED dep_a reason a" in lines
    assert "FRAGMENT_DEPRECATED dep_b reason b" in lines
    assert sum(1 for l in lines if l.startswith("CONFLICT /x ")) == 1
    raw = (out / "warnings.txt").read_text(encoding="utf-8")
    assert raw.endswith("\n")


def test_deprecation_deterministic(tmp_path):
    base = BASE + 'a: "{{fragment:dep_a}}"\nb: "{{fragment:dep_b}}"\n'
    meta = 'dep_a:\n  deprecated_reason: "ra"\ndep_b:\n  deprecated_reason: "rb"\n'
    frags = {"dep_a.yaml": "v: 1\n", "dep_b.yaml": "v: 2\n"}
    a1, o1 = make_case(tmp_path / "1", base=base, meta=meta, fragments=frags)
    a2, o2 = make_case(tmp_path / "2", base=base, meta=meta, fragments=frags)
    ok(a1)
    ok(a2)
    assert (o1 / "warnings.txt").read_bytes() == (o2 / "warnings.txt").read_bytes()
    assert (o1 / "final_spec.json").read_bytes() == (o2 / "final_spec.json").read_bytes()


# ---------------------------------------------------------------- fragment errors


def test_unknown_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:does_not_exist}}"\n'
    args, out = make_case(tmp_path, base=base)
    env = assert_error(run_cli(args), "UNKNOWN_FRAGMENT", out)
    assert "does_not_exist" in env["error"]["message"]


def test_unknown_nested_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:outer}}"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"outer.yaml": 'x: "{{fragment:ghost}}"\n'})
    env = assert_error(run_cli(args), "UNKNOWN_FRAGMENT", out)
    assert "ghost" in env["error"]["message"]


def test_fragment_cycle_two(tmp_path):
    base = BASE + 'logging: "{{fragment:alpha}}"\n'
    frags = {"alpha.yaml": 'next: "{{fragment:beta}}"\n',
             "beta.yaml": 'next: "{{fragment:alpha}}"\n'}
    args, out = make_case(tmp_path, base=base, fragments=frags)
    env = assert_error(run_cli(args), "FRAGMENT_CYCLE", out)
    assert "alpha" in env["error"]["message"] and "beta" in env["error"]["message"]


def test_fragment_cycle_self(tmp_path):
    base = BASE + 'logging: "{{fragment:loop}}"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"loop.yaml": 'again: "{{fragment:loop}}"\n'})
    env = assert_error(run_cli(args), "FRAGMENT_CYCLE", out)
    assert "loop" in env["error"]["message"]


def test_fragment_cycle_three_indirect(tmp_path):
    base = BASE + 'logging: "{{fragment:start}}"\n'
    frags = {"start.yaml": 'n: "{{fragment:c_one}}"\n',
             "c_one.yaml": 'n: "{{fragment:c_two}}"\n',
             "c_two.yaml": 'n: ["{{fragment:c_three}}"]\n',
             "c_three.yaml": 'n: "{{fragment:c_one}}"\n'}
    args, out = make_case(tmp_path, base=base, fragments=frags)
    env = assert_error(run_cli(args), "FRAGMENT_CYCLE", out)
    msg = env["error"]["message"]
    for name in ("c_one", "c_two", "c_three"):
        assert name in msg, msg


@pytest.mark.parametrize("name", ["Bad", "bad-name", "bad.name", "has space", "UPPER_1"])
def test_invalid_fragment_name(tmp_path, name):
    base = BASE + 'logging: "{{fragment:%s}}"\n' % name
    args, out = make_case(tmp_path, base=base)
    assert_error(run_cli(args), "INVALID_TEMPLATE", out)


def test_fragment_array_where_object_required(tmp_path):
    base = BASE.replace("training:\n  optimizer: adam\n", 'training: "{{fragment:arr}}"\n')
    args, out = make_case(tmp_path, base=base, fragments={"arr.yaml": "- a\n- b\n"})
    assert_error(run_cli(args), "INVALID_TEMPLATE", out)


def test_fragment_array_for_resources(tmp_path):
    base = ("experiment_name: x\ntraining: {}\n"
            'resources: "{{fragment:res_list}}"\n')
    args, out = make_case(tmp_path, base=base,
                          fragments={"res_list.yaml": "- profile: p\n"})
    assert_error(run_cli(args), "INVALID_TEMPLATE", out)


def test_fragment_duplicate_keys_parse_error(tmp_path):
    base = BASE + 'logging: "{{fragment:dup}}"\n'
    args, out = make_case(tmp_path, base=base,
                          fragments={"dup.yaml": "level: INFO\nlevel: DEBUG\n"})
    assert_error(run_cli(args), "PARSE_ERROR", out)


def test_fragment_invalid_yaml_parse_error(tmp_path):
    base = BASE + 'logging: "{{fragment:broken}}"\n'
    args, out = make_case(tmp_path, base=base, fragments={"broken.yaml": "a: [1, 2\n"})
    assert_error(run_cli(args), "PARSE_ERROR", out)


# ---------------------------------------------------------------- env interpolation


def test_env_simple_substitution(tmp_path):
    base = BASE.replace("nightly-run", "${RUN_NAME}")
    args, out = make_case(tmp_path, base=base, env="RUN_NAME=exp-42\n")
    ok(args)
    assert load_spec(out)["experiment_name"] == "exp-42"
    assert warning_lines(out) == []


def test_env_multiple_tokens_and_repeats(tmp_path):
    base = BASE + 'path: "/data/${ENV}/${REGION}/${ENV}.bin"\n'
    args, out = make_case(tmp_path, base=base, env="ENV=prod\nREGION=eu\n")
    ok(args)
    assert load_spec(out)["path"] == "/data/prod/eu/prod.bin"


def test_env_list_comments_blank_lines_and_equals_in_value(tmp_path):
    env = "# header comment\n\nURL=http://h/?a=b\n   \n# OTHER=nope\nNAME=svc\n"
    base = BASE + 'svc:\n  url: "${URL}"\n  name: "${NAME}"\n'
    args, out = make_case(tmp_path, base=base, env=env)
    ok(args)
    assert load_spec(out)["svc"] == {"url": "http://h/?a=b", "name": "svc"}


def test_env_commented_var_is_unknown(tmp_path):
    base = BASE + 'x: "${OTHER}"\n'
    args, out = make_case(tmp_path, base=base, env="# OTHER=nope\n")
    env = assert_error(run_cli(args), "UNKNOWN_ENV_VAR", out)
    assert "OTHER" in env["error"]["message"]


def test_env_nested_and_in_arrays(tmp_path):
    base = BASE + 'deep:\n  a:\n    b: "${ENV}-x"\n  list: ["${ENV}", "lit", 5]\n'
    args, out = make_case(tmp_path, base=base, env="ENV=stage\n")
    ok(args)
    assert load_spec(out)["deep"] == {"a": {"b": "stage-x"}, "list": ["stage", "lit", 5]}


def test_env_in_every_layer(tmp_path):
    base = BASE + 'tags:\n  base: "${A}"\n'
    defaults = DEFAULTS + 'tags:\n  defaults: "${B}"\n'
    run = 'tags:\n  run: "${C}"\n'
    flags = json.dumps({"tags": {"flags": "${D}"}})
    args, out = make_case(tmp_path, base=base, defaults=defaults, run=run, flags=flags,
                          env="A=1\nB=2\nC=3\nD=4\n")
    ok(args)
    assert load_spec(out)["tags"] == {"base": "1", "defaults": "2", "run": "3", "flags": "4"}


def test_env_inside_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    args, out = make_case(tmp_path, base=base, env="LOG_LEVEL=ERROR\n",
                          fragments={"logger.yaml": 'level: "${LOG_LEVEL}"\n'})
    ok(args)
    assert load_spec(out)["logging"] == {"level": "ERROR"}


def test_env_after_merge_overwritten_token_not_needed(tmp_path):
    # The missing var only appears in a value that a higher layer replaces.
    base = BASE + 'x: "${NOT_DEFINED_ANYWHERE}"\n'
    flags = json.dumps({"x": "fixed"})
    args, out = make_case(tmp_path, base=base, flags=flags, env="")
    ok(args)
    assert load_spec(out)["x"] == "fixed"


def test_env_double_dollar_not_special(tmp_path):
    base = BASE + 'price: "$$5 ${ENV}"\n'
    args, out = make_case(tmp_path, base=base, env="ENV=prod\n")
    ok(args)
    assert load_spec(out)["price"] == "$$5 prod"


def test_env_missing_var_in_nested_value(tmp_path):
    base = BASE + 'a:\n  b: ["ok", "pre-${MISSING_ONE}-post"]\n'
    args, out = make_case(tmp_path, base=base, env="ENV=prod\n")
    env = assert_error(run_cli(args), "UNKNOWN_ENV_VAR", out)
    assert "MISSING_ONE" in env["error"]["message"]


def test_env_missing_var_in_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:logger}}"\n'
    args, out = make_case(tmp_path, base=base, env="",
                          fragments={"logger.yaml": 'level: "${LVL}"\n'})
    env = assert_error(run_cli(args), "UNKNOWN_ENV_VAR", out)
    assert "LVL" in env["error"]["message"]


def test_env_empty_result_for_required_string(tmp_path):
    base = BASE.replace("nightly-run", '"${EMPTY}"')
    args, out = make_case(tmp_path, base=base, env="EMPTY=\n")
    env = assert_error(run_cli(args), "MISSING_KEY", out)
    assert "experiment_name" in env["error"]["message"]


def test_env_substitution_produces_no_conflict_warning(tmp_path):
    base = BASE + 'x: "${NUM}"\n'
    run = 'x: "${NUM}-run"\n'
    args, out = make_case(tmp_path, base=base, run=run, env="NUM=7\n")
    ok(args)
    assert load_spec(out)["x"] == "7-run"
    assert (out / "warnings.txt").read_bytes() == b""


def test_env_values_unused_ignored(tmp_path):
    args, out = make_case(tmp_path, env="A=1\nB=2\n")
    ok(args)
    assert load_spec(out) == {
        "experiment_name": "nightly-run",
        "resources": {"profile": "standard", "world_size": 4},
        "training": {"batch_size": 64, "optimizer": "adam"},
    }
