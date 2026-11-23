"""QA feedback for checkpoint 3 (run manifest), round 1.

Observations from QA's report and how they are reproduced here:

1. Part-1 regressions (array_replace, canonical_ordering, defaults_backfill,
   env_passthrough, profile_only_resources, duplicate_base_last_wins,
   missing_flags_file, unknown_override_file_ignored, yaml_anchors_resolved):
   every one is a scenario *without* warnings, and QA reports
   `out/warnings.txt mismatch`, while Part-1 scenarios that do emit warnings
   pass.  The program currently writes a lone "\\n" for an empty warnings
   file, so QA expects a truly empty file (0 bytes) when there are no
   warnings.  (This replaces the hedged `in (b"", b"\\n")` assertions of
   test_qa_round2.py, which are kept unchanged since they also accept b"".)

2. Manifest scenarios with no warnings at all (manifest_two_runs_clean,
   manifest_without_notes_column, manifest_relative_paths,
   notes_column_variants, run_missing_override = spec Example 2) fail on
   `out/warnings.txt` only, after spec files, summary.json and
   violations.ndjson matched.  The program writes an empty file there, so
   QA expects the Part-1 convention "trailing newline and no text": "\\n".

3. bad_flags_json: QA's expected violation is
   {"run_id": "bad", "code": "PARSE_ERROR",
    "message": "run_flags/bad.json is invalid", "path": "run_flags/bad.json"}.
   The program currently reports "... could not be parsed: <detail>".

4. all_runs_fail: violations.ndjson mismatch; reproduced with runs failing
   on unparsable inputs (the same "<path> is invalid" message format), plus
   the RUN_FAILURE exit contract.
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
experiment_name: exp
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 2
"""
DEFAULTS = """\
training:
  batch_size: 32
resources:
  world_size: 1
"""


def cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


# ---------------------------------------------------------------------------
# Part 1 mode: no warnings -> empty warnings.txt
# ---------------------------------------------------------------------------


def part1_setup(tmp_path, base=BASE, run=None, flags="{}", env="", extra=None):
    inp = tmp_path / "in"
    ov = inp / "overrides"
    ov.mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir()
    (inp / "base.yaml").write_text(base, encoding="utf-8")
    (ov / "defaults.yaml").write_text(DEFAULTS, encoding="utf-8")
    if run is not None:
        (ov / "run.yaml").write_text(run, encoding="utf-8")
    if flags is not None:
        (inp / "flags.json").write_text(flags, encoding="utf-8")
    (inp / "env.list").write_text(env, encoding="utf-8")
    for name, content in (extra or {}).items():
        (ov / name).write_text(content, encoding="utf-8")
    args = [
        "--base", str(inp / "base.yaml"),
        "--overrides", str(ov),
        "--flags", str(inp / "flags.json"),
        "--env", str(inp / "env.list"),
        "--out", str(out),
    ]
    return args, out


PART1_CLEAN = {
    "array_replace": dict(
        run="resources:\n  accelerators:\n    - type: h100\n      count: 8\n"),
    "canonical_ordering": dict(
        base="zeta: 1\nexperiment_name: exp\ntraining:\n  z: 1\n  a: 2\n"
             "resources:\n  profile: std\n"),
    "defaults_backfill": dict(base="experiment_name: exp\ntraining:\n  optimizer: adam\n"
                                   "resources:\n  profile: std\n"),
    "env_passthrough": dict(env="FOO=bar\nBAZ=qux=1\n"),
    "profile_only_resources": dict(
        base="experiment_name: exp\ntraining:\n  optimizer: adam\nresources:\n  profile: p\n"),
    "missing_flags_file": dict(flags=None),
    "unknown_override_file_ignored": dict(
        extra={"other.yaml": "experiment_name: nope\n", "notes.txt": "x"}),
    "yaml_anchors_resolved": dict(
        base="experiment_name: exp\ncommon: &acc\n  type: a100\n  count: 4\n"
             "training:\n  optimizer: adam\nresources:\n  accelerators:\n    - *acc\n"),
}


@pytest.mark.parametrize("scenario", sorted(PART1_CLEAN))
def test_part1_no_warnings_writes_empty_file(tmp_path, scenario):
    args, out = part1_setup(tmp_path, **PART1_CLEAN[scenario])
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (out / "final_spec.json").is_file()
    assert (out / "warnings.txt").read_bytes() == b""


def test_part1_duplicate_base_last_wins_empty_warnings(tmp_path):
    args, out = part1_setup(tmp_path)
    first = tmp_path / "first.yaml"
    first.write_text("experiment_name: wrong\n", encoding="utf-8")
    result = cli(["--base", str(first)] + args, tmp_path)
    assert result.returncode == 0, result.stderr
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec["experiment_name"] == "exp"
    assert (out / "warnings.txt").read_bytes() == b""


def test_part1_with_warnings_still_newline_terminated(tmp_path):
    args, out = part1_setup(tmp_path, run="training:\n  optimizer:\n    name: sgd\n")
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    text = (out / "warnings.txt").read_bytes().decode("utf-8")
    assert text.endswith("\n") and text.strip().startswith("CONFLICT /training/optimizer")


# ---------------------------------------------------------------------------
# Manifest mode
# ---------------------------------------------------------------------------


def manifest_setup(tmp_path, manifest, files, global_flags="{}"):
    root = tmp_path / "in"
    (root / "overrides").mkdir(parents=True)
    (root / "fragments").mkdir()
    (root / "base.yaml").write_text(BASE, encoding="utf-8")
    (root / "overrides" / "defaults.yaml").write_text(DEFAULTS, encoding="utf-8")
    (root / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (root / "env.list").write_text("", encoding="utf-8")
    mdir = root / "manifest"
    mdir.mkdir()
    (mdir / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    for rel, content in files.items():
        p = mdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    out = tmp_path / "result"
    args = [
        "--base", str(root / "base.yaml"),
        "--overrides", str(root / "overrides"),
        "--fragments", str(root / "fragments"),
        "--manifest", str(mdir / "runs_manifest.csv"),
        "--flags", str(root / "global_flags.json"),
        "--env", str(root / "env.list"),
        "--out", str(out),
    ]
    return args, out


def violations(out):
    text = (out / "violations.ndjson").read_bytes().decode("utf-8")
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


CLEAN_MANIFESTS = {
    "two_runs_clean": (
        "run_id,override_path,flags_path,notes\n"
        "resnet_a,overrides/resnet_a.yaml,,baseline\n"
        "resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,\n",
        {"overrides/resnet_a.yaml": "training:\n  lr: 0.1\n",
         "overrides/resnet_b.yaml": "training:\n  lr: 0.2\n",
         "flags/resnet_b.json": '{"training": {"lr": 0.3}}'},
    ),
    "without_notes_column": (
        "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n",
        {"overrides/alpha.yaml": "training:\n  lr: 0.1\n",
         "overrides/beta.yaml": "training:\n  lr: 0.2\n"},
    ),
    "relative_paths": (
        "run_id,override_path,flags_path\nr1,sub/dir/r1.yaml,../manifest/sub/r1.json\n",
        {"sub/dir/r1.yaml": "training:\n  lr: 0.1\n",
         "sub/r1.json": '{"training": {"lr": 0.5}}'},
    ),
    "notes_variants": (
        'run_id,override_path,flags_path,notes\n'
        'a,o/a.yaml,,"quoted, with comma"\n'
        'b,o/b.yaml,,\n',
        {"o/a.yaml": "training:\n  lr: 0.1\n", "o/b.yaml": "training:\n  lr: 0.2\n"},
    ),
}


@pytest.mark.parametrize("scenario", sorted(CLEAN_MANIFESTS))
def test_manifest_without_warnings_writes_single_newline(tmp_path, scenario):
    manifest, files = CLEAN_MANIFESTS[scenario]
    args, out = manifest_setup(tmp_path, manifest, files)
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["failed"] == 0
    assert all(r["warnings"] == 0 for r in summary["runs"])
    assert violations(out) == []
    assert (out / "warnings.txt").read_bytes() == b"\n"


def test_example2_missing_override_warnings_single_newline(tmp_path):
    args, out = manifest_setup(
        tmp_path,
        "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n",
        {"overrides/alpha.yaml": "training:\n  lr: 0.1\n"},
    )
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (out / "out" / "alpha.json").is_file()
    assert not (out / "out" / "beta.json").exists()
    assert violations(out) == [{
        "run_id": "beta", "code": "MISSING_FILE",
        "message": "overrides/beta.yaml not found", "path": "overrides/beta.yaml",
    }]
    assert (out / "warnings.txt").read_bytes() == b"\n"


def test_bad_flags_json_violation_message(tmp_path):
    args, out = manifest_setup(
        tmp_path,
        "run_id,override_path,flags_path\n"
        "good,overrides/good.yaml,\n"
        "bad,overrides/bad.yaml,run_flags/bad.json\n",
        {"overrides/good.yaml": "training:\n  lr: 0.1\n",
         "overrides/bad.yaml": "training:\n  lr: 0.2\n",
         "run_flags/bad.json": '{"training": {"lr": 0.3,,}'},
    )
    result = cli(args, tmp_path)
    assert result.returncode == 0, result.stderr
    assert not (out / "out" / "bad.json").exists()
    assert violations(out) == [{
        "run_id": "bad", "code": "PARSE_ERROR",
        "message": "run_flags/bad.json is invalid", "path": "run_flags/bad.json",
    }]


def test_all_runs_fail_violations_and_run_failure(tmp_path):
    args, out = manifest_setup(
        tmp_path,
        "run_id,override_path,flags_path\n"
        "one,overrides/one.yaml,flags/one.json\n"
        "two,overrides/two.yaml,\n",
        {"overrides/one.yaml": "training:\n  lr: 0.1\n",
         "flags/one.json": "not json at all",
         "overrides/two.yaml": "training: [unclosed\n"},
    )
    result = cli(args, tmp_path)
    assert result.returncode == 1
    err = json.loads(result.stderr.decode("utf-8"))
    assert err["error"]["code"] == "RUN_FAILURE"
    assert not list((out / "out").glob("*.json")) if (out / "out").exists() else True
    # A trailing manifest-wide RUN_FAILURE line (run_id null) is allowed.
    assert [v for v in violations(out) if v["run_id"] is not None] == [
        {"run_id": "one", "code": "PARSE_ERROR",
         "message": "flags/one.json is invalid", "path": "flags/one.json"},
        {"run_id": "two", "code": "PARSE_ERROR",
         "message": "overrides/two.yaml is invalid", "path": "overrides/two.yaml"},
    ]
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert [r["status"] for r in summary["runs"]] == ["error", "error"]
