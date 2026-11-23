"""QA feedback for checkpoint 4 (schema validation & hardware policies), round 1.

1. unknown_profile / env_profile_missing: the UNKNOWN_PROFILE violation must read
   exactly "Profile <name> not found" with path "/resources/profile" (the name
   is the one resolved after env interpolation).
2. hardware_constraint_fail: a world_size_multiple_of violation must read
   exactly "world_size must be multiple of <n>" with path
   "/resources/world_size".
3. missing_schema_file: the MISSING_FILE envelope message must be exactly
   "schema.json not found" (no path appended).
4. interpolation_trimmed (checkpoint 2 regression, still failing after the
   env.list trimming fixes of earlier rounds): the string produced by env
   interpolation is trimmed, so `"  Running ${STAGE} in ${REGION}  "` becomes
   "Running canary in us-west".
5. all_runs_fail (checkpoint 3 regression): when every run fails,
   violations.ndjson holds only the per-run lines. The manifest-wide
   RUN_FAILURE goes to the stderr envelope only, with no extra `run_id: null`
   line (QA: "ndjson line count mismatch: 3 != 2"). This contradicts
   test_qa3_round3.test_all_runs_fail_logs_run_failure_violation, which has
   been corrected to match.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: exp
training:
  optimizer: adam
resources:
  profile: gpu_box
"""
DEFAULTS = "training:\n  batch_size: 32\n"
HARDWARE = """\
gpu_box:
  accelerators:
    - type: a100
      count: 4
  max_world_size: 64
  defaults:
    resources:
      world_size: 8
  constraints:
    world_size_multiple_of: 4
"""


def cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def setup_p4(tmp_path, manifest, files, env="", schema="{}", base=BASE,
             hardware=HARDWARE):
    root = tmp_path / "in"
    (root / "overrides").mkdir(parents=True)
    (root / "fragments").mkdir()
    (root / "base.yaml").write_text(base, encoding="utf-8")
    (root / "overrides" / "defaults.yaml").write_text(DEFAULTS, encoding="utf-8")
    (root / "global_flags.json").write_text("{}", encoding="utf-8")
    (root / "env.list").write_text(env, encoding="utf-8")
    if schema is not None:
        (root / "schema.json").write_text(schema, encoding="utf-8")
    (root / "hardware.yaml").write_text(hardware, encoding="utf-8")
    (root / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    out = tmp_path / "out"
    args = [
        "--base", str(root / "base.yaml"),
        "--overrides", str(root / "overrides"),
        "--fragments", str(root / "fragments"),
        "--manifest", str(root / "runs_manifest.csv"),
        "--flags", str(root / "global_flags.json"),
        "--schema", str(root / "schema.json"),
        "--hardware", str(root / "hardware.yaml"),
        "--env", str(root / "env.list"),
        "--out", str(out),
    ]
    return args, out


def violations(out):
    text = (out / "violations.ndjson").read_bytes().decode("utf-8")
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def statuses(out):
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    return {r["run_id"]: r["status"] for r in s["runs"]}


# ---------------------------------------------------------------------------
# 1. UNKNOWN_PROFILE messages
# ---------------------------------------------------------------------------


def test_unknown_profile_message(tmp_path):
    manifest = ("run_id,override_path\n"
                "good,overrides/good.yaml\n"
                "missing,overrides/missing.yaml\n")
    files = {
        "overrides/good.yaml": "training:\n  lr: 0.1\n",
        "overrides/missing.yaml": "resources:\n  profile: ghost_profile\n",
    }
    args, out = setup_p4(tmp_path, manifest, files)
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert statuses(out) == {"good": "ok", "missing": "error"}
    assert violations(out) == [{
        "run_id": "missing", "code": "UNKNOWN_PROFILE",
        "message": "Profile ghost_profile not found", "path": "/resources/profile",
    }]


def test_env_resolved_profile_missing_message(tmp_path):
    manifest = ("run_id,override_path\n"
                "good,overrides/good.yaml\n"
                "bad_env,overrides/bad_env.yaml\n")
    files = {
        "overrides/good.yaml": "{}\n",
        "overrides/bad_env.yaml": "resources:\n  profile: ${HW}\n",
    }
    args, out = setup_p4(tmp_path, manifest, files, env="HW=ghost\n")
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert statuses(out) == {"good": "ok", "bad_env": "error"}
    assert not (out / "out" / "bad_env.json").exists()
    assert violations(out) == [{
        "run_id": "bad_env", "code": "UNKNOWN_PROFILE",
        "message": "Profile ghost not found", "path": "/resources/profile",
    }]


# ---------------------------------------------------------------------------
# 2. HARDWARE_CONSTRAINT message
# ---------------------------------------------------------------------------


def test_world_size_multiple_of_message(tmp_path):
    manifest = ("run_id,override_path\n"
                "good,overrides/good.yaml\n"
                "bad_ws,overrides/bad_ws.yaml\n")
    files = {
        "overrides/good.yaml": "resources:\n  world_size: 12\n",
        "overrides/bad_ws.yaml": "resources:\n  world_size: 6\n",
    }
    args, out = setup_p4(tmp_path, manifest, files)
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert statuses(out) == {"good": "ok", "bad_ws": "error"}
    assert not (out / "out" / "bad_ws.json").exists()
    assert violations(out) == [{
        "run_id": "bad_ws", "code": "HARDWARE_CONSTRAINT",
        "message": "world_size must be multiple of 4", "path": "/resources/world_size",
    }]


# ---------------------------------------------------------------------------
# 3. Missing schema.json message
# ---------------------------------------------------------------------------


def test_missing_schema_file_exact_message(tmp_path):
    args, out = setup_p4(tmp_path, "run_id,override_path\na,overrides/a.yaml\n",
                         {"overrides/a.yaml": "{}\n"}, schema=None)
    result = cli(args, tmp_path)
    assert result.returncode == 1
    lines = [ln for ln in result.stderr.decode("utf-8").splitlines() if ln.strip()]
    assert json.loads(lines[-1]) == {
        "error": {"code": "MISSING_FILE", "message": "schema.json not found"}
    }


# ---------------------------------------------------------------------------
# 4. interpolation_trimmed (checkpoint 2 mode)
# ---------------------------------------------------------------------------

TRIM_BASE = """\
experiment_name: "  proj-${REGION}-${STAGE} "
training:
  optimizer: adam
resources:
  accelerators:
    - type: " ${GPU}  "
      count: 2
banner:
  text: "  Running ${STAGE} in ${REGION}  "
  audience: [sre, ml]
"""


def test_interpolated_strings_are_trimmed(tmp_path):
    inp = tmp_path / "in"
    (inp / "overrides").mkdir(parents=True)
    (inp / "fragments").mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (inp / "base.yaml").write_text(TRIM_BASE, encoding="utf-8")
    (inp / "overrides" / "defaults.yaml").write_text(
        "training:\n  batch_size: 8\n", encoding="utf-8")
    (inp / "flags.json").write_text("{}", encoding="utf-8")
    (inp / "env.list").write_text(
        "REGION=us-west\nSTAGE=canary\nGPU=a100\n", encoding="utf-8")
    result = cli([
        "--base", str(inp / "base.yaml"),
        "--overrides", str(inp / "overrides"),
        "--fragments", str(inp / "fragments"),
        "--flags", str(inp / "flags.json"),
        "--env", str(inp / "env.list"),
        "--out", str(out),
    ], tmp_path)
    assert result.returncode == 0, result.stderr
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec == {
        "banner": {"audience": ["sre", "ml"], "text": "Running canary in us-west"},
        "experiment_name": "proj-us-west-canary",
        "resources": {"accelerators": [{"count": 2, "type": "a100"}]},
        "training": {"batch_size": 8, "optimizer": "adam"},
    }


# ---------------------------------------------------------------------------
# 5. all_runs_fail (checkpoint 3 mode): no extra RUN_FAILURE ndjson line
# ---------------------------------------------------------------------------


def test_all_runs_fail_ndjson_has_only_per_run_lines(tmp_path):
    root = tmp_path / "in"
    (root / "overrides").mkdir(parents=True)
    (root / "fragments").mkdir()
    (root / "base.yaml").write_text(
        "experiment_name: exp\ntraining:\n  optimizer: adam\n", encoding="utf-8")
    (root / "overrides" / "defaults.yaml").write_text(DEFAULTS, encoding="utf-8")
    (root / "global_flags.json").write_text("{}", encoding="utf-8")
    (root / "env.list").write_text("", encoding="utf-8")
    (root / "runs_manifest.csv").write_text(
        "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n",
        encoding="utf-8")
    out = tmp_path / "out"
    result = cli([
        "--base", str(root / "base.yaml"),
        "--overrides", str(root / "overrides"),
        "--fragments", str(root / "fragments"),
        "--manifest", str(root / "runs_manifest.csv"),
        "--flags", str(root / "global_flags.json"),
        "--env", str(root / "env.list"),
        "--out", str(out),
    ], tmp_path)
    assert result.returncode == 1
    err = json.loads(result.stderr.decode("utf-8").strip().splitlines()[-1])
    assert err["error"]["code"] == "RUN_FAILURE"
    text = (out / "violations.ndjson").read_bytes().decode("utf-8")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert len(lines) == 2, text
    assert [(v["run_id"], v["code"]) for v in map(json.loads, lines)] == [
        ("alpha", "MISSING_FILE"), ("beta", "MISSING_FILE"),
    ]
