"""QA round 2 for checkpoint 3.

1. warnings.txt (37 QA scenarios across checkpoints 1-3 fail on it). Round 1
   switched to "no trailing newline, 0-byte file when empty", based on a
   truncated failure list. QA now rejects that form everywhere, including warning-free
   runs (manifest_two_runs_clean, happy_path_layers, ...) that write 0 bytes.
   The format that passed QA at checkpoint 2 is used again: every warning line
   is terminated by "\\n", and a run with no warnings writes a single "\\n".
2. all_runs_fail: violations.ndjson still mismatches although every per-run
   entry has the right code/message/path. When every run fails, the run-level
   RUN_FAILURE is a manifest-wide error. The spec says to log it with
   run_id null, as a final line after the per-run entries.
"""
import json

from test_part3 import M, BASE, HEADER  # noqa: F401
from conftest import parse_error


def raw(case):
    return (case.out / "warnings.txt").read_bytes()


def violations(case):
    text = (case.out / "violations.ndjson").read_text(encoding="utf-8")
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def setup_cp1(case, run_yaml):
    case.write("base.yaml", BASE)
    case.write("overrides/defaults.yaml", "training:\n  lr: 0.01\n")
    case.flags.write_text("{}", encoding="utf-8")
    case.write("overrides/run.yaml", run_yaml)


# --- checkpoint 1 / 2 regressions ---------------------------------------------

def test_cp1_happy_path_clean_warnings_is_single_newline(case):
    setup_cp1(case, "training:\n  lr: 0.1\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert raw(case) == b"\n"


def test_cp1_conflict_annotation_line_is_newline_terminated(case):
    setup_cp1(case, "training:\n  optimizer:\n    name: sgd\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert raw(case) == b"CONFLICT /training/optimizer base.yaml -> run.yaml\n"


def test_cp2_fragment_env_clean_warnings_is_single_newline(case):
    setup_cp1(case, 'logging: "{{fragment:log}}"\n')
    case.write("fragments/log.yaml", "level: ${LEVEL}\n")
    case.env.write_text("LEVEL=info\n", encoding="utf-8")
    proc = case.run(case.default_args() + ["--fragments", str(case.root / "fragments")])
    assert proc.returncode == 0, proc.stderr
    assert case.spec()["logging"] == {"level": "info"}
    assert raw(case) == b"\n"


# --- checkpoint 3 ----------------------------------------------------------------

def test_manifest_two_runs_clean_warnings_is_single_newline(case):
    m = M(case)
    m.setup(
        HEADER + "a,overrides/a.yaml,,first\n" + "b,overrides/b.yaml,,\n",
        files={
            "overrides/a.yaml": "training:\n  lr: 0.1\n",
            "overrides/b.yaml": "training:\n  lr: 0.2\n",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw(case) == b"\n"


def test_manifest_with_run_flags_conflict_is_newline_terminated(case):
    m = M(case)
    m.setup(
        HEADER
        + "resnet_a,overrides/resnet_a.yaml,,baseline\n"
        + "resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,\n",
        files={
            "overrides/resnet_a.yaml": "training:\n  lr: 0.1\n",
            "overrides/resnet_b.yaml": "training:\n  optimizer: sgd\n",
            "flags/resnet_b.json": '{"training": {"optimizer": {"name": "lamb"}}}',
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw(case) == (
        b"CONFLICT resnet_b /training/optimizer overrides/resnet_b.yaml -> flags/resnet_b.json\n"
    )


def test_warning_aggregation_every_line_newline_terminated(case):
    m = M(case)
    m.setup(
        HEADER + "r1,overrides/r1.yaml,,\n" + "r2,overrides/r2.yaml,flags/r2.json,\n",
        files={
            "overrides/r1.yaml": "training:\n  optimizer:\n    name: sgd\n",
            "overrides/r2.yaml": "training:\n  lr: 0.1\n  optimizer: [a]\n",
            "flags/r2.json": '{"training": {"lr": "fast"}}',
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw(case) == (
        b"CONFLICT r1 /training/optimizer base.yaml -> overrides/r1.yaml\n"
        # cp4 QA round 3: merge order (run override before run flags), not pointer order.
        b"CONFLICT r2 /training/optimizer base.yaml -> overrides/r2.yaml\n"
        b"CONFLICT r2 /training/lr overrides/r2.yaml -> flags/r2.json\n"
    )


def test_run_missing_override_clean_warnings_is_single_newline(case):
    m = M(case)
    m.setup(
        "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n",
        files={"overrides/alpha.yaml": "training:\n  lr: 0.1\n"},
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw(case) == b"\n"


def test_all_runs_fail_logs_only_per_run_violations(case):
    # QA cp4 round 1 (cp3 all_runs_fail: "ndjson line count mismatch: 3 != 2"):
    # the manifest-wide RUN_FAILURE line assumed in round 2 is NOT written to
    # violations.ndjson; RUN_FAILURE only appears in the stderr envelope.
    m = M(case)
    m.setup(
        HEADER + "bad,overrides/good.yaml,run_flags/bad.json,\n" + "gone,overrides/gone.yaml,,\n",
        files={
            "overrides/good.yaml": "training:\n  lr: 0.1\n",
            "run_flags/bad.json": "{not json",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 1
    assert parse_error(proc.stderr)["code"] == "RUN_FAILURE"
    v = violations(case)
    assert [(e["run_id"], e["code"]) for e in v] == [
        ("bad", "PARSE_ERROR"), ("gone", "MISSING_FILE"),
    ]
