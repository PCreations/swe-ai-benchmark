"""QA feedback for checkpoint 3 (run manifest), round 2.

1. warning_aggregation (warnings.txt mismatch): within a run, warnings must be
   ordered lexicographically (spec: "within a run, order warnings
   lexicographically by JSON Pointer").  The program always emits the
   FRAGMENT_DEPRECATED lines of a run before its CONFLICT lines.  The scenario
   below is built so that both readings of the rule (sort full lines, or sort
   by pointer with the fragment notice keyed by the pointer where the
   fragment is inlined, here /zlogging) agree: CONFLICT lines come first.

2. all_runs_fail (violations.ndjson mismatch, after round 1 fixed parse-error
   messages): the violation `path` is "<json-pointer-or-file>".  For failures
   located inside the merged document (validation, interpolation) the path
   must be the JSON pointer of the offending value, not the override file.

3. interpolation_trimmed (checkpoint 2 regression, still failing after
   trimming around `=`, inside `${ }` and of quotes): env.list values must be
   trimmed of a trailing inline comment (`KEY=value   # comment` -> `value`).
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


def manifest_setup(tmp_path, manifest, files, base=BASE, env="", fragments=None,
                   meta=None, global_flags="{}"):
    root = tmp_path / "in"
    (root / "overrides").mkdir(parents=True)
    (root / "fragments").mkdir()
    (root / "base.yaml").write_text(base, encoding="utf-8")
    (root / "overrides" / "defaults.yaml").write_text(DEFAULTS, encoding="utf-8")
    (root / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (root / "env.list").write_text(env, encoding="utf-8")
    for name, content in (fragments or {}).items():
        (root / "fragments" / name).write_text(content, encoding="utf-8")
    if meta is not None:
        (root / "fragments" / "meta.yaml").write_text(meta, encoding="utf-8")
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
# 1. warning_aggregation
# ---------------------------------------------------------------------------


def test_warning_aggregation_order_across_runs(tmp_path):
    base = BASE + 'zlogging: "{{fragment:old_logger}}"\n'
    manifest = (
        "run_id,override_path,flags_path,notes\n"
        "run_b,overrides/b.yaml,flags/b.json,second\n"
        "run_a,overrides/a.yaml,flags/a.json,\n"
        "run_c,overrides/c.yaml,,clean\n"
    )
    files = {
        "overrides/a.yaml": "training:\n  sched: cosine\nalpha: 1\n",
        "flags/a.json": '{"training": {"sched": [1]}, "alpha": "one"}',
        "overrides/b.yaml": "training:\n  sched: cosine\n",
        "flags/b.json": '{"training": {"sched": {"kind": "step"}}}',
        "overrides/c.yaml": "training:\n  lr: 0.1\n",
    }
    args, out = manifest_setup(
        tmp_path, manifest, files, base=base,
        fragments={"old_logger.yaml": "level: INFO\n"},
        meta="old_logger:\n  deprecated_reason: legacy\n",
    )
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (out / "warnings.txt").read_bytes().decode("utf-8") == (
        "CONFLICT run_b /training/sched overrides/b.yaml -> flags/b.json\n"
        "FRAGMENT_DEPRECATED run_b old_logger legacy\n"
        "CONFLICT run_a /alpha overrides/a.yaml -> flags/a.json\n"
        "CONFLICT run_a /training/sched overrides/a.yaml -> flags/a.json\n"
        "FRAGMENT_DEPRECATED run_a old_logger legacy\n"
        "FRAGMENT_DEPRECATED run_c old_logger legacy\n"
    )
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert [(r["run_id"], r["warnings"], r["conflicts"]) for r in summary["runs"]] == [
        ("run_b", 2, 1), ("run_a", 3, 2), ("run_c", 1, 0),
    ]


# ---------------------------------------------------------------------------
# 2. all_runs_fail
# ---------------------------------------------------------------------------


def test_all_runs_fail_violation_paths_are_json_pointers(tmp_path):
    manifest = (
        "run_id,override_path\n"
        "noname,overrides/noname.yaml\n"
        "badenv,overrides/badenv.yaml\n"
        "badws,overrides/badws.yaml\n"
    )
    files = {
        "overrides/noname.yaml": "experiment_name: null\n",
        "overrides/badenv.yaml": 'training:\n  device: "${UNDEFINED_DEVICE}"\n',
        "overrides/badws.yaml": "resources:\n  world_size: 0\n",
    }
    args, out = manifest_setup(tmp_path, manifest, files)
    result = cli(args, tmp_path)
    assert result.returncode == 1
    err = json.loads(result.stderr.decode("utf-8").strip().splitlines()[-1])
    assert err["error"]["code"] == "RUN_FAILURE"
    got = [(v["run_id"], v["code"], v["path"]) for v in violations(out)
           if v["run_id"] is not None]  # manifest-wide RUN_FAILURE line allowed
    assert got == [
        ("noname", "MISSING_KEY", "/experiment_name"),
        ("badenv", "UNKNOWN_ENV_VAR", "/training/device"),
        ("badws", "INVALID_VALUE", "/resources/world_size"),
    ]
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["succeeded"] == 0 and summary["failed"] == 3


# ---------------------------------------------------------------------------
# 3. interpolation_trimmed (checkpoint 2 mode)
# ---------------------------------------------------------------------------

TRIM_BASE = """\
experiment_name: proj-${REGION}-${STAGE}
training:
  optimizer: ${OPT}
resources:
  accelerators:
    - type: ${GPU}
      count: 2
banner:
  text: "Running ${STAGE} in ${REGION}"
  audience: [sre, ml]
"""


def test_env_values_trimmed_of_inline_comments(tmp_path):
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
        "REGION = us-west\n"
        "STAGE=canary\n"
        "GPU=a100   # default accelerator\n"
        "OPT = adamw\t# tuned optimizer\n",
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
        "training": {"batch_size": 8, "optimizer": "adamw"},
    }
