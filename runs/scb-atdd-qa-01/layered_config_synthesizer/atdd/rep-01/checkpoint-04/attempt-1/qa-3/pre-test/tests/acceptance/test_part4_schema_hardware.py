"""Acceptance tests for Part 4: hardware profiles & JSON Schema validation.

Driven exclusively through the CLI with the full flag set:
    python synth_configs.py --base ... --overrides ... --fragments ... \
        --manifest ... --flags ... --schema ... --hardware ... --env ... --out ...
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: exp-${STAGE}
training:
  optimizer: adam
resources:
  profile: gpu_xlarge
"""
DEFAULTS = """\
training:
  batch_size: 32
"""
ENV = "STAGE=prod\nHW=gpu_xlarge\n"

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
    world_size_multiple_of: 8
cpu_small:
  accelerators:
    - type: cpu
      count: 4
  max_world_size: 4
  defaults:
    training:
      launcher: local
"""

PERMISSIVE_SCHEMA = "{}"

STRICT_SCHEMA = json.dumps({
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["experiment_name", "training", "resources"],
    "properties": {
        "experiment_name": {"type": "string"},
        "training": {
            "type": "object",
            "required": ["optimizer", "launcher"],
            "properties": {
                "optimizer": {"type": "string"},
                "launcher": {"type": "string"},
                "batch_size": {"type": "integer"},
                "lr": {"type": "number"},
            },
        },
        "resources": {
            "type": "object",
            "properties": {
                "world_size": {"type": "integer"},
                "profile": {"type": "string"},
            },
        },
    },
})


def setup(tmp_path, manifest, files=None, base=BASE, defaults=DEFAULTS,
          global_flags="{}", env=ENV, schema=PERMISSIVE_SCHEMA, hardware=HARDWARE):
    inp = tmp_path / "inputs"
    ov = inp / "shared"
    ov.mkdir(parents=True)
    frag = inp / "fragments"
    frag.mkdir()
    mdir = inp / "manifest_dir"
    mdir.mkdir()
    out = tmp_path / "result"
    (inp / "base.yaml").write_text(base, encoding="utf-8")
    (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    (inp / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (inp / "env.list").write_text(env, encoding="utf-8")
    if schema is not None:
        (inp / "schema.json").write_text(schema, encoding="utf-8")
    if hardware is not None:
        (inp / "hardware.yaml").write_text(hardware, encoding="utf-8")
    (mdir / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    for rel, content in (files or {}).items():
        p = mdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return {
        "base": inp / "base.yaml",
        "overrides": ov,
        "fragments": frag,
        "manifest": mdir / "runs_manifest.csv",
        "flags": inp / "global_flags.json",
        "schema": inp / "schema.json",
        "hardware": inp / "hardware.yaml",
        "env": inp / "env.list",
        "out": out,
    }


def cli(paths, cwd):
    args = []
    for name in ("base", "overrides", "fragments", "manifest", "flags",
                 "schema", "hardware", "env", "out"):
        args += [f"--{name}", str(paths[name])]
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def run(tmp_path, manifest, **kwargs):
    paths = setup(tmp_path, manifest, **kwargs)
    return cli(paths, tmp_path), paths


def summary(paths):
    return json.loads((paths["out"] / "summary.json").read_text(encoding="utf-8"))


def statuses(paths):
    return {r["run_id"]: r["status"] for r in summary(paths)["runs"]}


def violations(paths):
    text = (paths["out"] / "violations.ndjson").read_bytes().decode("utf-8")
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def run_violations(paths, run_id, code=None):
    return [v for v in violations(paths)
            if v.get("run_id") == run_id and (code is None or v.get("code") == code)]


def warning_lines(paths):
    text = (paths["out"] / "warnings.txt").read_bytes().decode("utf-8")
    return [ln for ln in text.splitlines() if ln.strip()]


def spec(paths, run_id):
    text = (paths["out"] / "out" / f"{run_id}.json").read_bytes().decode("utf-8")
    assert text.endswith("\n")
    return json.loads(text)


def spec_exists(paths, run_id):
    return (paths["out"] / "out" / f"{run_id}.json").exists()


def assert_ok(result, paths):
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    for name in ("summary.json", "warnings.txt", "violations.ndjson"):
        assert (paths["out"] / name).is_file(), name


def err_envelope(result):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert lines, "expected an error envelope on stderr"
    envelope = json.loads(lines[-1])
    assert set(envelope) == {"error"}
    e = envelope["error"]
    assert isinstance(e["code"], str) and e["code"]
    assert isinstance(e["message"], str) and e["message"].strip()
    return e


ONE_RUN = "run_id,override_path\nalpha,overrides/alpha.yaml\n"
TWO_RUNS = ("run_id,override_path\nalpha,overrides/alpha.yaml\n"
            "beta,overrides/beta.yaml\n")


# ---------------------------------------------------------------------------
# CLI acceptance
# ---------------------------------------------------------------------------


def test_full_invocation_accepted_and_outputs_written(tmp_path):
    result, paths = run(tmp_path, ONE_RUN,
                        files={"overrides/alpha.yaml": "training:\n  lr: 0.1\n"})
    assert_ok(result, paths)
    assert summary(paths)["runs"][0]["status"] == "ok"
    assert violations(paths) == []
    assert spec_exists(paths, "alpha")


# ---------------------------------------------------------------------------
# Hardware default injection (Example 1)
# ---------------------------------------------------------------------------


def test_example1_hardware_defaults_injected(tmp_path):
    result, paths = run(tmp_path, ONE_RUN,
                        files={"overrides/alpha.yaml": "training:\n  lr: 0.1\n"})
    assert_ok(result, paths)
    assert spec(paths, "alpha") == {
        "experiment_name": "exp-prod",
        "training": {"optimizer": "adam", "batch_size": 32, "lr": 0.1,
                     "launcher": "torchrun"},
        "resources": {"profile": "gpu_xlarge", "world_size": 16},
    }
    assert warning_lines(paths) == []
    assert summary(paths)["runs"][0] == {
        "run_id": "alpha", "status": "ok", "warnings": 0, "conflicts": 0,
        "notes": None,
    }


def test_profile_selected_by_run_override(tmp_path):
    base = "experiment_name: e\ntraining:\n  optimizer: adam\nresources:\n  profile: cpu_small\n"
    result, paths = run(tmp_path, TWO_RUNS, base=base, files={
        "overrides/alpha.yaml": "resources:\n  profile: gpu_xlarge\n",
        "overrides/beta.yaml": "training:\n  lr: 0.2\n",
    })
    assert_ok(result, paths)
    a = spec(paths, "alpha")
    assert a["resources"] == {"profile": "gpu_xlarge", "world_size": 16}
    assert a["training"]["launcher"] == "torchrun"
    b = spec(paths, "beta")
    assert b["resources"] == {"profile": "cpu_small"}
    assert b["training"]["launcher"] == "local"


def test_run_override_beats_hardware_defaults(tmp_path):
    result, paths = run(tmp_path, ONE_RUN, files={
        "overrides/alpha.yaml": "resources:\n  world_size: 8\ntraining:\n  launcher: deepspeed\n",
    })
    assert_ok(result, paths)
    s = spec(paths, "alpha")
    assert s["resources"]["world_size"] == 8
    assert s["training"]["launcher"] == "deepspeed"


def test_global_flags_beat_hardware_defaults(tmp_path):
    result, paths = run(tmp_path, ONE_RUN,
                        files={"overrides/alpha.yaml": "{}\n"},
                        global_flags='{"resources": {"world_size": 24}}')
    assert_ok(result, paths)
    assert spec(paths, "alpha")["resources"]["world_size"] == 24


def test_hardware_defaults_beat_shared_defaults(tmp_path):
    defaults = "training:\n  batch_size: 32\n  launcher: mpirun\n"
    result, paths = run(tmp_path, ONE_RUN, defaults=defaults,
                        files={"overrides/alpha.yaml": "{}\n"})
    assert_ok(result, paths)
    assert spec(paths, "alpha")["training"]["launcher"] == "torchrun"


def test_profile_resolved_after_env_interpolation(tmp_path):
    base = "experiment_name: e\ntraining:\n  optimizer: adam\nresources:\n  profile: ${HW}\n"
    result, paths = run(tmp_path, ONE_RUN, base=base,
                        files={"overrides/alpha.yaml": "{}\n"})
    assert_ok(result, paths)
    s = spec(paths, "alpha")
    assert s["resources"] == {"profile": "gpu_xlarge", "world_size": 16}
    assert s["training"]["launcher"] == "torchrun"


def test_default_profile_used_when_profile_absent(tmp_path):
    base = ("experiment_name: e\ntraining:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: a100\n      count: 8\n")
    hardware = HARDWARE + "default_profile: gpu_xlarge\n"
    result, paths = run(tmp_path, ONE_RUN, base=base, hardware=hardware,
                        files={"overrides/alpha.yaml": "{}\n"})
    assert_ok(result, paths)
    s = spec(paths, "alpha")
    assert s["resources"]["world_size"] == 16
    assert s["training"]["launcher"] == "torchrun"


# ---------------------------------------------------------------------------
# Hardware failures
# ---------------------------------------------------------------------------


def test_unknown_profile_is_run_failure(tmp_path):
    result, paths = run(tmp_path, TWO_RUNS, files={
        "overrides/alpha.yaml": "{}\n",
        "overrides/beta.yaml": "resources:\n  profile: tpu_v9\n",
    })
    assert_ok(result, paths)
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}
    assert spec_exists(paths, "alpha")
    assert not spec_exists(paths, "beta")
    vs = run_violations(paths, "beta", "UNKNOWN_PROFILE")
    assert len(vs) >= 1
    assert isinstance(vs[0]["message"], str) and vs[0]["message"].strip()
    assert set(vs[0]) >= {"run_id", "code", "message", "path"}
    assert run_violations(paths, "alpha") == []
    s = summary(paths)
    assert s["total_runs"] == 2 and s["succeeded"] == 1 and s["failed"] == 1


def test_missing_profile_without_default_profile_is_unknown_profile(tmp_path):
    base = ("experiment_name: e\ntraining:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: a100\n      count: 8\n")
    manifest = TWO_RUNS
    result, paths = run(tmp_path, manifest, base=base, files={
        "overrides/alpha.yaml": "resources:\n  profile: cpu_small\n",
        "overrides/beta.yaml": "{}\n",
    })
    assert_ok(result, paths)
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}
    assert run_violations(paths, "beta", "UNKNOWN_PROFILE")
    assert not spec_exists(paths, "beta")


def test_max_world_size_exceeded(tmp_path):
    result, paths = run(tmp_path, TWO_RUNS, files={
        "overrides/alpha.yaml": "resources:\n  world_size: 32\n",
        "overrides/beta.yaml": "resources:\n  world_size: 40\n",
    })
    assert_ok(result, paths)
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}
    assert spec(paths, "alpha")["resources"]["world_size"] == 32
    assert not spec_exists(paths, "beta")
    assert run_violations(paths, "beta", "HARDWARE_CONSTRAINT")
    assert run_violations(paths, "alpha") == []


def test_world_size_multiple_of_violated(tmp_path):
    result, paths = run(tmp_path, TWO_RUNS, files={
        "overrides/alpha.yaml": "resources:\n  world_size: 24\n",
        "overrides/beta.yaml": "resources:\n  world_size: 12\n",
    })
    assert_ok(result, paths)
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}
    assert not spec_exists(paths, "beta")
    assert run_violations(paths, "beta", "HARDWARE_CONSTRAINT")


def test_constraint_checked_after_global_flags(tmp_path):
    result, paths = run(tmp_path, TWO_RUNS, files={
        "overrides/alpha.yaml": "resources:\n  world_size: 8\n",
        "overrides/beta.yaml": "resources:\n  world_size: 8\n",
    }, global_flags='{"resources": {"world_size": 64}}')
    err_envelope(result)
    assert statuses(paths) == {"alpha": "error", "beta": "error"}
    assert run_violations(paths, "alpha", "HARDWARE_CONSTRAINT")
    assert run_violations(paths, "beta", "HARDWARE_CONSTRAINT")


# ---------------------------------------------------------------------------
# Schema validation (Example 2)
# ---------------------------------------------------------------------------


def test_example2_schema_violation_two_errors(tmp_path):
    base = "experiment_name: e\ntraining:\n  batch_size: 4\nresources:\n  profile: cpu_small\n"
    result, paths = run(tmp_path, TWO_RUNS, base=base, schema=STRICT_SCHEMA, files={
        "overrides/alpha.yaml": "training:\n  optimizer: adam\n",
        "overrides/beta.yaml": "training:\n  lr: fast\n",
    })
    assert_ok(result, paths)
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}
    assert spec_exists(paths, "alpha")
    assert not spec_exists(paths, "beta")
    vs = run_violations(paths, "beta")
    assert len(vs) == 2, vs
    for v in vs:
        assert set(v) == {"run_id", "code", "message", "path"}
        assert v["code"] == "SCHEMA_ERROR"
        assert isinstance(v["message"], str) and v["message"].strip()
        assert v["path"] == "" or v["path"].startswith("/")
    paths_seen = sorted(v["path"] for v in vs)
    assert "/training/lr" in paths_seen
    other = [p for p in paths_seen if p != "/training/lr"]
    assert other in (["/training"], ["/training/optimizer"])
    assert run_violations(paths, "alpha") == []
    s = summary(paths)
    assert s["succeeded"] == 1 and s["failed"] == 1


def test_schema_type_error_pointer(tmp_path):
    result, paths = run(tmp_path, TWO_RUNS, schema=STRICT_SCHEMA, files={
        "overrides/alpha.yaml": "{}\n",
        "overrides/beta.yaml": "training:\n  batch_size: big\n",
    })
    assert_ok(result, paths)
    vs = run_violations(paths, "beta")
    assert vs == [{"run_id": "beta", "code": "SCHEMA_ERROR",
                   "message": vs[0]["message"], "path": "/training/batch_size"}]
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}


def test_schema_validated_after_hardware_injection(tmp_path):
    # launcher is required by the schema and only provided by hardware defaults.
    result, paths = run(tmp_path, ONE_RUN, schema=STRICT_SCHEMA,
                        files={"overrides/alpha.yaml": "{}\n"})
    assert_ok(result, paths)
    assert violations(paths) == []
    assert spec(paths, "alpha")["training"]["launcher"] == "torchrun"


def test_schema_validated_after_env_interpolation(tmp_path):
    schema = json.dumps({
        "type": "object",
        "properties": {"experiment_name": {"type": "string", "pattern": "^exp-prod$"}},
    })
    result, paths = run(tmp_path, ONE_RUN, schema=schema,
                        files={"overrides/alpha.yaml": "{}\n"})
    assert_ok(result, paths)
    assert spec(paths, "alpha")["experiment_name"] == "exp-prod"


def test_schema_nested_array_pointer(tmp_path):
    schema = json.dumps({
        "type": "object",
        "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
    })
    result, paths = run(tmp_path, TWO_RUNS, schema=schema, files={
        "overrides/alpha.yaml": "tags: [a, b]\n",
        "overrides/beta.yaml": "tags: [a, 3]\n",
    })
    assert_ok(result, paths)
    vs = run_violations(paths, "beta")
    assert [(v["code"], v["path"]) for v in vs] == [("SCHEMA_ERROR", "/tags/1")]


def test_all_runs_fail_schema_exit_1_run_failure(tmp_path):
    schema = json.dumps({"type": "object", "required": ["dataset"]})
    result, paths = run(tmp_path, TWO_RUNS, schema=schema, files={
        "overrides/alpha.yaml": "{}\n",
        "overrides/beta.yaml": "{}\n",
    })
    e = err_envelope(result)
    assert e["code"] == "RUN_FAILURE"
    assert statuses(paths) == {"alpha": "error", "beta": "error"}
    assert run_violations(paths, "alpha", "SCHEMA_ERROR")
    assert run_violations(paths, "beta", "SCHEMA_ERROR")
    assert not spec_exists(paths, "alpha")
    assert not spec_exists(paths, "beta")


def test_failed_schema_run_keeps_conflict_counts(tmp_path):
    schema = json.dumps({
        "type": "object",
        "properties": {"training": {"properties": {"optimizer": {"type": "string"}}}},
    })
    manifest = ("run_id,override_path,flags_path\nalpha,overrides/alpha.yaml,\n"
                "beta,overrides/beta.yaml,flags/beta.json\n")
    result, paths = run(tmp_path, manifest, schema=schema, files={
        "overrides/alpha.yaml": "{}\n",
        "overrides/beta.yaml": "training:\n  optimizer: sgd\n",
        "flags/beta.json": '{"training": {"optimizer": {"name": "lamb"}}}',
    })
    assert_ok(result, paths)
    runs = {r["run_id"]: r for r in summary(paths)["runs"]}
    assert runs["beta"]["status"] == "error"
    assert runs["beta"]["conflicts"] == 1
    assert runs["beta"]["warnings"] >= 1
    assert runs["alpha"] == {"run_id": "alpha", "status": "ok", "warnings": 0,
                             "conflicts": 0, "notes": None}
    assert run_violations(paths, "beta", "SCHEMA_ERROR")


def test_prior_validation_still_applies(tmp_path):
    # Missing override file is still a per-run failure.
    result, paths = run(tmp_path, TWO_RUNS, files={"overrides/alpha.yaml": "{}\n"})
    assert_ok(result, paths)
    assert statuses(paths) == {"alpha": "ok", "beta": "error"}
    assert run_violations(paths, "beta")
    assert not spec_exists(paths, "beta")


# ---------------------------------------------------------------------------
# Missing inputs
# ---------------------------------------------------------------------------


def test_missing_schema_file_is_error(tmp_path):
    paths = setup(tmp_path, ONE_RUN, files={"overrides/alpha.yaml": "{}\n"}, schema=None)
    first = cli(paths, tmp_path)
    err_envelope(first)
    assert not spec_exists(paths, "alpha")
    second = cli(paths, tmp_path)
    assert second.returncode == first.returncode
    assert second.stderr == first.stderr


def test_missing_hardware_file_is_error(tmp_path):
    paths = setup(tmp_path, ONE_RUN, files={"overrides/alpha.yaml": "{}\n"}, hardware=None)
    first = cli(paths, tmp_path)
    err_envelope(first)
    assert not spec_exists(paths, "alpha")
    second = cli(paths, tmp_path)
    assert second.returncode == first.returncode
    assert second.stderr == first.stderr
