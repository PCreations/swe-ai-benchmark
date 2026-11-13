"""Acceptance tests for synth_configs Part 4 (schema validation & hardware policies).

Only the public CLI interface (`python synth_configs.py ...`) is used.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROG = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: resnet
training:
  optimizer: adam
  lr: 0.1
resources:
  profile: gpu_xlarge
"""

DEFAULTS = """\
training:
  batch_size: 64
"""

HARDWARE = """\
gpu_xlarge:
  accelerators:
    - type: a100
      count: 8
  max_world_size: 32
  defaults:
    resources:
      world_size: 16
    training:
      launcher: torchrun
  constraints:
    world_size_multiple_of: 4
cpu_small:
  accelerators:
    - type: cpu
      count: 1
  max_world_size: 2
"""

# Permissive-but-meaningful schema: optimizer required, world_size integer.
SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["experiment_name", "training", "resources"],
    "properties": {
        "experiment_name": {"type": "string"},
        "training": {
            "type": "object",
            "required": ["optimizer"],
            "properties": {"lr": {"type": "number"}},
        },
        "resources": {
            "type": "object",
            "properties": {"world_size": {"type": "integer"}},
        },
    },
}

ALL_FLAGS = ["--base", "--overrides", "--fragments", "--manifest", "--flags",
             "--schema", "--hardware", "--env", "--out"]


def make_case(tmp_path, manifest, files=None, base=BASE, defaults=DEFAULTS,
              global_flags="{}", env="ENV=prod\n", hardware=HARDWARE, schema=None,
              fragments=None):
    d = tmp_path / "in"
    ov = d / "overrides"
    fr = d / "fragments"
    ov.mkdir(parents=True)
    fr.mkdir()
    out = tmp_path / "result"
    out.mkdir()
    (d / "base.yaml").write_text(base, encoding="utf-8")
    if defaults is not None:
        (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    (d / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (d / "env.list").write_text(env, encoding="utf-8")
    if hardware is not None:
        (d / "hardware.yaml").write_text(hardware, encoding="utf-8")
    schema = SCHEMA if schema is None else schema
    if schema is not False:
        (d / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    for name, content in (fragments or {}).items():
        (fr / name).write_text(content, encoding="utf-8")
    for rel, content in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    (d / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    args = {
        "--base": str(d / "base.yaml"),
        "--overrides": str(ov),
        "--fragments": str(fr),
        "--manifest": str(d / "runs_manifest.csv"),
        "--flags": str(d / "global_flags.json"),
        "--schema": str(d / "schema.json"),
        "--hardware": str(d / "hardware.yaml"),
        "--env": str(d / "env.list"),
        "--out": str(out),
    }
    return args, out


def run_cli(args, order=None):
    argv = []
    for k in (order or ALL_FLAGS):
        argv += [k, args[k]]
    return subprocess.run(
        [sys.executable, str(PROG)] + argv,
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def ok(args, order=None):
    p = run_cli(args, order)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    return p


def assert_error(proc, code=None):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    lines = [l for l in proc.stderr.strip().splitlines() if l.strip()]
    assert lines, proc.stderr
    env = json.loads(lines[-1])
    assert isinstance(env["error"]["code"], str) and env["error"]["code"]
    assert isinstance(env["error"]["message"], str) and env["error"]["message"]
    if code is not None:
        assert env["error"]["code"] == code, env
    return env


def load_summary(out):
    return json.loads((out / "summary.json").read_text(encoding="utf-8"))


def load_run(out, run_id):
    return json.loads((out / "out" / (run_id + ".json")).read_text(encoding="utf-8"))


def has_run(out, run_id):
    return (out / "out" / (run_id + ".json")).is_file()


def violations(out):
    text = (out / "violations.ndjson").read_text(encoding="utf-8")
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def run_entry(summary, run_id):
    for r in summary["runs"]:
        if r["run_id"] == run_id:
            return r
    raise AssertionError("run %s not in summary" % run_id)


def check_violation_shape(v):
    assert set(v.keys()) == {"run_id", "code", "message", "path"}, v
    assert isinstance(v["message"], str) and v["message"]
    assert isinstance(v["path"], str)


def graded_warning_lines(out):
    text = (out / "warnings.txt").read_text(encoding="utf-8")
    return [l for l in text.splitlines()
            if l.startswith("CONFLICT ") or l.startswith("FRAGMENT_DEPRECATED ")]


EMPTY = "{}\n"


# ------------------------------------------------------------ Example 1


def test_example1_hardware_default_injection(tmp_path):
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n", {"o.yaml": EMPTY})
    ok(args)
    assert load_run(out, "r1") == {
        "experiment_name": "resnet",
        "training": {"optimizer": "adam", "lr": 0.1, "batch_size": 64,
                     "launcher": "torchrun"},
        "resources": {"profile": "gpu_xlarge", "world_size": 16},
    }
    assert graded_warning_lines(out) == []
    assert violations(out) == []
    s = load_summary(out)
    assert s["runs"] == [{"run_id": "r1", "status": "ok", "warnings": 0, "conflicts": 0,
                          "notes": None}]


def test_profile_without_defaults_injects_nothing(tmp_path):
    base = BASE.replace("gpu_xlarge", "cpu_small")
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, base=base)
    ok(args)
    assert load_run(out, "r1") == {
        "experiment_name": "resnet",
        "training": {"optimizer": "adam", "lr": 0.1, "batch_size": 64},
        "resources": {"profile": "cpu_small"},
    }


def test_all_flags_any_order(tmp_path):
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n", {"o.yaml": EMPTY})
    ok(args, order=list(reversed(ALL_FLAGS)))
    assert load_run(out, "r1")["resources"]["world_size"] == 16


# ------------------------------------------------------------ layering


def test_hardware_defaults_beat_overrides_defaults(tmp_path):
    defaults = "training:\n  batch_size: 64\n  launcher: mpirun\nresources:\n  world_size: 8\n"
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, defaults=defaults)
    ok(args)
    spec = load_run(out, "r1")
    assert spec["training"]["launcher"] == "torchrun"
    assert spec["resources"]["world_size"] == 16


def test_hardware_defaults_beat_base(tmp_path):
    base = BASE + "  world_size: 4\n"
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, base=base)
    ok(args)
    assert load_run(out, "r1")["resources"]["world_size"] == 16


def test_run_override_beats_hardware_defaults(tmp_path):
    files = {"o.yaml": "resources:\n  world_size: 8\ntraining:\n  launcher: deepspeed\n"}
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n", files)
    ok(args)
    spec = load_run(out, "r1")
    assert spec["resources"]["world_size"] == 8
    assert spec["training"]["launcher"] == "deepspeed"


def test_run_flags_and_global_flags_beat_hardware_defaults(tmp_path):
    files = {"o.yaml": EMPTY, "f.json": '{"resources": {"world_size": 24}}'}
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\nr2,o.yaml,\n"
    args, out = make_case(tmp_path, manifest, files,
                          global_flags='{"training": {"launcher": "slurm"}}')
    ok(args)
    s1 = load_run(out, "r1")
    s2 = load_run(out, "r2")
    assert s1["resources"]["world_size"] == 24
    assert s2["resources"]["world_size"] == 16
    assert s1["training"]["launcher"] == "slurm"
    assert s2["training"]["launcher"] == "slurm"


def test_hardware_defaults_isolated_per_run(tmp_path):
    files = {"a.yaml": "resources:\n  world_size: 4\n", "b.yaml": EMPTY}
    manifest = "run_id,override_path\nra,a.yaml\nrb,b.yaml\n"
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert load_run(out, "ra")["resources"]["world_size"] == 4
    assert load_run(out, "rb")["resources"]["world_size"] == 16


def test_profile_resolved_via_env_interpolation(tmp_path):
    base = BASE.replace("gpu_xlarge", "${HW_PROFILE}")
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, base=base, env="HW_PROFILE=gpu_xlarge\n")
    ok(args)
    spec = load_run(out, "r1")
    assert spec["resources"] == {"profile": "gpu_xlarge", "world_size": 16}
    assert spec["training"]["launcher"] == "torchrun"


def test_default_profile_fallback(tmp_path):
    base = """\
experiment_name: resnet
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 8
"""
    hardware = "default_profile: gpu_xlarge\n" + HARDWARE
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, base=base, hardware=hardware)
    ok(args)
    spec = load_run(out, "r1")
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"
    assert violations(out) == []


# ------------------------------------------------------------ UNKNOWN_PROFILE


def test_unknown_profile_is_run_failure(tmp_path):
    files = {"o.yaml": EMPTY}
    base_bad = BASE.replace("gpu_xlarge", "${HW}")
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, files, base=base_bad, env="HW=tpu_v9\n")
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    assert not has_run(out, "r1")
    v = violations(out)
    assert len(v) == 1
    check_violation_shape(v[0])
    assert v[0]["run_id"] == "r1" and v[0]["code"] == "UNKNOWN_PROFILE"
    s = load_summary(out)
    assert s["total_runs"] == 1 and s["succeeded"] == 0 and s["failed"] == 1
    assert run_entry(s, "r1")["status"] == "error"


def test_no_profile_and_no_default_profile(tmp_path):
    base = """\
experiment_name: resnet
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 8
"""
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, base=base)
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    assert not has_run(out, "r1")
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("r1", "UNKNOWN_PROFILE")]
    check_violation_shape(v[0])


# ------------------------------------------------------------ HARDWARE_CONSTRAINT


def test_max_world_size_exceeded_by_global_flags(tmp_path):
    files = {"o.yaml": EMPTY}
    manifest = "run_id,override_path\nr1,o.yaml\nr2,o.yaml\n"
    args, out = make_case(tmp_path, manifest, files,
                          global_flags='{"resources": {"world_size": 64}}')
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    assert not has_run(out, "r1") and not has_run(out, "r2")
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [
        ("r1", "HARDWARE_CONSTRAINT"), ("r2", "HARDWARE_CONSTRAINT")]
    for x in v:
        check_violation_shape(x)
    s = load_summary(out)
    assert s["succeeded"] == 0 and s["failed"] == 2


def test_max_world_size_boundary_and_multiple_of(tmp_path):
    files = {
        "eq.yaml": "resources:\n  world_size: 32\n",
        "over.yaml": "resources:\n  world_size: 36\n",
        "notmult.yaml": "resources:\n  world_size: 6\n",
        "mult.yaml": "resources:\n  world_size: 12\n",
    }
    manifest = ("run_id,override_path\n"
                "eq,eq.yaml\nover,over.yaml\nnotmult,notmult.yaml\nmult,mult.yaml\n")
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert has_run(out, "eq") and has_run(out, "mult")
    assert not has_run(out, "over") and not has_run(out, "notmult")
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [
        ("over", "HARDWARE_CONSTRAINT"), ("notmult", "HARDWARE_CONSTRAINT")]
    s = load_summary(out)
    assert [r["status"] for r in s["runs"]] == ["ok", "error", "error", "ok"]
    assert s["succeeded"] == 2 and s["failed"] == 2


def test_constraint_checked_after_final_merge(tmp_path):
    # Run override sets an invalid value; global flags fix it -> run succeeds.
    files = {"o.yaml": "resources:\n  world_size: 100\n"}
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n", files,
                          global_flags='{"resources": {"world_size": 8}}')
    ok(args)
    assert load_run(out, "r1")["resources"]["world_size"] == 8
    assert violations(out) == []


def test_constraint_uses_selected_profile(tmp_path):
    # world_size 16 is fine for gpu_xlarge but exceeds cpu_small's max (2).
    files = {"o.yaml": "resources:\n  world_size: 16\n"}
    manifest = "run_id,override_path\nr1,o.yaml\n"
    (tmp_path / "x").mkdir()
    args, out = make_case(tmp_path / "x", manifest, files)
    ok(args)
    assert has_run(out, "r1")
    (tmp_path / "c").mkdir()
    args2, out2 = make_case(tmp_path / "c", manifest, files,
                            base=BASE.replace("gpu_xlarge", "cpu_small"))
    p = run_cli(args2)
    assert_error(p, "RUN_FAILURE")
    assert not has_run(out2, "r1")
    assert [(x["run_id"], x["code"]) for x in violations(out2)] == [
        ("r1", "HARDWARE_CONSTRAINT")]


# ------------------------------------------------------------ SCHEMA_ERROR


def test_example2_schema_violation_two_errors(tmp_path):
    base = """\
experiment_name: resnet
training:
  lr: 0.1
resources:
  profile: gpu_xlarge
"""
    files = {
        "alpha.yaml": "training:\n  optimizer: adam\n",
        "beta.yaml": "resources:\n  world_size: \"x\"\n",
    }
    manifest = "run_id,override_path\nalpha,alpha.yaml\nbeta,beta.yaml\n"
    hardware = HARDWARE.replace("    world_size_multiple_of: 4\n", "")
    args, out = make_case(tmp_path, manifest, files, base=base, hardware=hardware)
    ok(args)
    assert has_run(out, "alpha")
    assert not has_run(out, "beta")
    v = violations(out)
    assert len(v) == 2
    for x in v:
        check_violation_shape(x)
        assert x["run_id"] == "beta" and x["code"] == "SCHEMA_ERROR"
    by_path = {x["path"]: x for x in v}
    assert "/resources/world_size" in by_path
    assert "integer" in by_path["/resources/world_size"]["message"]
    others = [x for x in v if x["path"] != "/resources/world_size"]
    assert len(others) == 1
    assert others[0]["path"] in ("/training", "/training/optimizer")
    assert "optimizer" in others[0]["message"]
    s = load_summary(out)
    assert run_entry(s, "alpha")["status"] == "ok"
    assert run_entry(s, "beta")["status"] == "error"
    assert s["succeeded"] == 1 and s["failed"] == 1


def test_schema_error_path_is_json_pointer_into_arrays(tmp_path):
    schema = dict(SCHEMA)
    schema["properties"] = dict(SCHEMA["properties"])
    schema["properties"]["tags"] = {"type": "array", "items": {"type": "string"}}
    files = {"o.yaml": "tags: [ok, 5, fine]\n"}
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n", files,
                          schema=schema)
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    v = violations(out)
    assert len(v) == 1
    check_violation_shape(v[0])
    assert v[0]["code"] == "SCHEMA_ERROR" and v[0]["run_id"] == "r1"
    assert v[0]["path"] == "/tags/1"


def test_schema_root_error_path(tmp_path):
    schema = dict(SCHEMA)
    schema["required"] = SCHEMA["required"] + ["owner"]
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, schema=schema)
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    v = violations(out)
    assert len(v) == 1
    assert v[0]["code"] == "SCHEMA_ERROR"
    assert v[0]["path"] in ("", "/", "/owner")
    assert "owner" in v[0]["message"]


def test_schema_sees_hardware_defaults(tmp_path):
    schema = json.loads(json.dumps(SCHEMA))
    schema["properties"]["training"]["required"] = ["optimizer", "launcher"]
    schema["properties"]["resources"]["required"] = ["world_size"]
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n",
                          {"o.yaml": EMPTY}, schema=schema)
    ok(args)
    assert violations(out) == []
    assert load_run(out, "r1")["resources"]["world_size"] == 16


def test_schema_validates_after_env_interpolation(tmp_path):
    schema = json.loads(json.dumps(SCHEMA))
    schema["properties"]["experiment_name"] = {"type": "string", "pattern": "^prod-"}
    base = BASE.replace("experiment_name: resnet", "experiment_name: \"${NAME}-resnet\"")
    files = {"o.yaml": EMPTY}
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, files, base=base, schema=schema,
                          env="NAME=prod\n")
    ok(args)
    assert load_run(out, "r1")["experiment_name"] == "prod-resnet"

    sub = tmp_path / "second"
    sub.mkdir()
    args2, out2 = make_case(sub, manifest, files, base=base, schema=schema,
                            env="NAME=dev\n")
    p = run_cli(args2)
    assert_error(p, "RUN_FAILURE")
    v = violations(out2)
    assert len(v) == 1
    assert v[0]["code"] == "SCHEMA_ERROR"
    assert v[0]["path"] == "/experiment_name"


def test_failed_run_keeps_warning_and_conflict_counts(tmp_path):
    files = {
        "ok.yaml": EMPTY,
        "bad.yaml": "training:\n  lr: fast\n  optimizer: sgd\n",
        "bad.json": '{"training": {"optimizer": {"name": "sgd"}}}',
    }
    manifest = "run_id,override_path,flags_path\nalpha,ok.yaml,\nbeta,bad.yaml,bad.json\n"
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert not has_run(out, "beta")
    s = load_summary(out)
    b = run_entry(s, "beta")
    assert b["status"] == "error"
    # lr: number in base -> string in bad.yaml; optimizer: string -> object.
    assert b["conflicts"] == 2
    assert b["warnings"] >= 2
    lines = graded_warning_lines(out)
    assert "CONFLICT beta /training/optimizer bad.yaml -> bad.json" in lines
    v = violations(out)
    assert [(x["run_id"], x["code"], x["path"]) for x in v] == [
        ("beta", "SCHEMA_ERROR", "/training/lr")]


def test_all_runs_schema_fail_exit_1_outputs_written(tmp_path):
    files = {"o.yaml": "training:\n  lr: high\n"}
    manifest = "run_id,override_path\nr1,o.yaml\nr2,o.yaml\n"
    args, out = make_case(tmp_path, manifest, files)
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    s = load_summary(out)
    assert s["total_runs"] == 2 and s["succeeded"] == 0 and s["failed"] == 2
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [
        ("r1", "SCHEMA_ERROR"), ("r2", "SCHEMA_ERROR")]
    assert not (out / "out").exists() or list((out / "out").iterdir()) == []


def test_prior_validation_still_applies(tmp_path):
    files = {"good.yaml": EMPTY, "missing_ref.yaml": EMPTY}
    manifest = "run_id,override_path\ngood,good.yaml\ngone,does_not_exist.yaml\n"
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("gone", "MISSING_FILE")]


# ------------------------------------------------------------ missing inputs


def test_missing_schema_file_deterministic_error(tmp_path):
    outs = []
    for i in range(2):
        sub = tmp_path / ("t%d" % i)
        sub.mkdir()
        args, out = make_case(sub, "run_id,override_path\nr1,o.yaml\n",
                              {"o.yaml": EMPTY}, schema=False)
        p = run_cli(args)
        env = assert_error(p)
        assert not has_run(out, "r1")
        outs.append(env["error"]["code"])
    assert outs[0] == outs[1]


def test_missing_hardware_file_deterministic_error(tmp_path):
    outs = []
    for i in range(2):
        sub = tmp_path / ("t%d" % i)
        sub.mkdir()
        args, out = make_case(sub, "run_id,override_path\nr1,o.yaml\n",
                              {"o.yaml": EMPTY}, hardware=None)
        p = run_cli(args)
        env = assert_error(p)
        assert not has_run(out, "r1")
        outs.append(env["error"]["code"])
    assert outs[0] == outs[1]


def test_deterministic_outputs(tmp_path):
    files = {"a.yaml": EMPTY, "b.yaml": "resources:\n  world_size: 6\n",
             "c.yaml": "training:\n  lr: x\n"}
    manifest = "run_id,override_path\na,a.yaml\nb,b.yaml\nc,c.yaml\n"
    results = []
    for i in range(2):
        sub = tmp_path / ("t%d" % i)
        sub.mkdir()
        args, out = make_case(sub, manifest, files)
        ok(args)
        results.append(tuple((out / n).read_bytes() for n in
                             ("summary.json", "warnings.txt", "violations.ndjson",
                              "out/a.json")))
    assert results[0] == results[1]
