"""QA feedback for checkpoint 3 (run manifest), round 3.

1. global_flags_layer (warnings.txt mismatch): when the run override, the run
   flags file and the global --flags file all retype the same key, two
   CONFLICT warnings share one JSON pointer.  Warnings are ordered "by JSON
   Pointer"; for equal pointers the order of application (layer order) must
   be kept.  The program sorts whole lines instead, which places
   "flags/r.json -> global_flags.json" before "overrides/r.yaml -> flags/r.json".

2. all_runs_fail: when every run fails, violations.ndjson holds only the
   per-run lines. (The original round-3 reading, a trailing "run_id": null
   RUN_FAILURE line, was disproved by checkpoint 4 QA round 1:
   "ndjson line count mismatch: 3 != 2".)

3. interpolation_trimmed (checkpoint 2 regression, still failing after
   trimming around `=`, inside `${ }`, of quotes and inline comments): padding
   inside a quoted env.list value is trimmed too (`GPU=" a100 "` -> `a100`).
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
  accelerators:
    - type: a100
      count: 2
"""
DEFAULTS = "training:\n  batch_size: 32\n"


def cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def manifest_setup(tmp_path, manifest, files, global_flags="{}", env=""):
    root = tmp_path / "in"
    (root / "overrides").mkdir(parents=True)
    (root / "fragments").mkdir()
    (root / "base.yaml").write_text(BASE, encoding="utf-8")
    (root / "overrides" / "defaults.yaml").write_text(DEFAULTS, encoding="utf-8")
    (root / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (root / "env.list").write_text(env, encoding="utf-8")
    (root / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    out = tmp_path / "result"
    args = [
        "--base", str(root / "base.yaml"),
        "--overrides", str(root / "overrides"),
        "--fragments", str(root / "fragments"),
        "--manifest", str(root / "runs_manifest.csv"),
        "--flags", str(root / "global_flags.json"),
        "--env", str(root / "env.list"),
        "--out", str(out),
    ]
    return args, out


def violations(out):
    text = (out / "violations.ndjson").read_bytes().decode("utf-8")
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


# ---------------------------------------------------------------------------
# 1. global_flags_layer
# ---------------------------------------------------------------------------


def test_global_flags_conflicts_same_pointer_keep_layer_order(tmp_path):
    manifest = (
        "run_id,override_path,flags_path,notes\n"
        "r,overrides/r.yaml,flags/r.json,\n"
        "plain,overrides/plain.yaml,,\n"
    )
    files = {
        "overrides/r.yaml": "training:\n  optimizer: sgd\n",
        "flags/r.json": '{"training": {"optimizer": {"name": "adamw"}}}',
        "overrides/plain.yaml": "training:\n  lr: 0.1\n",
    }
    args, out = manifest_setup(
        tmp_path, manifest, files,
        global_flags='{"training": {"optimizer": "lamb"}}',
    )
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (out / "warnings.txt").read_bytes().decode("utf-8") == (
        "CONFLICT r /training/optimizer overrides/r.yaml -> flags/r.json\n"
        "CONFLICT r /training/optimizer flags/r.json -> global_flags.json\n"
    )
    spec = json.loads((out / "out" / "r.json").read_text(encoding="utf-8"))
    assert spec["training"]["optimizer"] == "lamb"
    plain = json.loads((out / "out" / "plain.json").read_text(encoding="utf-8"))
    assert plain["training"]["optimizer"] == "lamb"
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert [(r["run_id"], r["warnings"], r["conflicts"]) for r in summary["runs"]] == [
        ("r", 2, 2), ("plain", 0, 0),
    ]


# ---------------------------------------------------------------------------
# 2. all_runs_fail
# ---------------------------------------------------------------------------


def test_all_runs_fail_logs_run_failure_violation(tmp_path):
    manifest = (
        "run_id,override_path\n"
        "alpha,overrides/alpha.yaml\n"
        "beta,overrides/beta.yaml\n"
    )
    files = {"overrides/alpha.yaml": "resources:\n  world_size: 0\n"}
    args, out = manifest_setup(tmp_path, manifest, files)
    result = cli(args, tmp_path)
    assert result.returncode == 1
    err = json.loads(result.stderr.decode("utf-8").strip().splitlines()[-1])
    assert err["error"]["code"] == "RUN_FAILURE"
    got = violations(out)
    # Corrected in checkpoint 4 QA round 1: QA's all_runs_fail scenario reports
    # "ndjson line count mismatch: 3 != 2", i.e. the manifest-wide RUN_FAILURE
    # goes to stderr only and is NOT logged as a `run_id: null` ndjson line.
    assert [(v["run_id"], v["code"]) for v in got] == [
        ("alpha", "INVALID_VALUE"),
        ("beta", "MISSING_FILE"),
    ]
    assert got[1] == {
        "run_id": "beta", "code": "MISSING_FILE",
        "message": "overrides/beta.yaml not found", "path": "overrides/beta.yaml",
    }


def test_partial_failure_has_no_run_failure_violation(tmp_path):
    manifest = (
        "run_id,override_path\n"
        "alpha,overrides/alpha.yaml\n"
        "beta,overrides/beta.yaml\n"
    )
    files = {"overrides/alpha.yaml": "training:\n  lr: 0.1\n"}
    args, out = manifest_setup(tmp_path, manifest, files)
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert [(v["run_id"], v["code"]) for v in violations(out)] == [
        ("beta", "MISSING_FILE"),
    ]


# ---------------------------------------------------------------------------
# 3. interpolation_trimmed (checkpoint 2 mode)
# ---------------------------------------------------------------------------

TRIM_BASE = """\
experiment_name: proj-${REGION}-${STAGE}
training:
  optimizer: adam
resources:
  accelerators:
    - type: ${GPU}
      count: 2
banner:
  text: "Running ${STAGE} in ${REGION}"
  audience: [sre, ml]
"""


def test_padding_inside_quoted_env_values_is_trimmed(tmp_path):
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
        'REGION = " us-west "\n'
        "STAGE='  canary'\n"
        'GPU = "a100  "\n',
        encoding="utf-8",
    )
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
