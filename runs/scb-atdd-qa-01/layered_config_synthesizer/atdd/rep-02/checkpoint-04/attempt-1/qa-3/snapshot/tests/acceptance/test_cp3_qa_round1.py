"""QA round 1 for checkpoint 3.

NOTE (QA cp3 round 2): the warnings.txt format assumed below (no trailing
newline, 0-byte empty file) was wrong. QA round 2 rejected it in every
checkpoint, so the byte expectations in this file now use the round-2 format
(see test_cp3_qa_round2.py).

QA rejected warnings.txt in every checkpoint: no-warning Part 1/2 runs wrote b"\n",
and manifest runs that have warnings wrote a trailing newline. Both fail, while
manifest runs without warnings (b"") were not reported. The only format that fits
all of this is "newline-delimited" in the strict sense: lines joined by "\n",
no trailing newline, and an empty (0-byte) file when there are no warnings.

QA also expects a per-run invalid flags file to be reported as
PARSE_ERROR "<path as written in the manifest> is invalid".
"""
import json

from test_part3 import M, BASE, HEADER  # noqa: F401
from conftest import parse_error


def raw_warnings(case):
    return (case.out / "warnings.txt").read_bytes()


def violations(case):
    text = (case.out / "violations.ndjson").read_text(encoding="utf-8")
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def setup_cp1(case, run_yaml=None):
    case.write("base.yaml", BASE)
    case.write("overrides/defaults.yaml", "")
    case.flags.write_text("{}", encoding="utf-8")
    if run_yaml is not None:
        case.write("overrides/run.yaml", run_yaml)


# --- checkpoint 1 / 2 regressions: empty warnings file -------------------------

def test_cp1_clean_run_warnings_file_is_empty(case):
    setup_cp1(case, "training:\n  lr: 0.1\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == b"\n"


def test_cp1_missing_flags_file_warnings_file_is_empty(case):
    case.write("base.yaml", BASE)
    case.write("overrides/defaults.yaml", "")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == b"\n"


def test_cp1_single_conflict_is_newline_terminated(case):
    setup_cp1(case, "training:\n  optimizer:\n    name: sgd\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == b"CONFLICT /training/optimizer base.yaml -> run.yaml\n"


def test_cp2_fragments_clean_warnings_file_is_empty(case):
    setup_cp1(case, "logging: \"{{fragment:log}}\"\n")
    frags = case.root / "fragments"
    case.write("fragments/log.yaml", "level: info\n")
    proc = case.run(case.default_args() + ["--fragments", str(frags)])
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == b"\n"


# --- checkpoint 3: warnings.txt ------------------------------------------------

def test_manifest_example1_conflict_is_newline_terminated(case):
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
    assert raw_warnings(case) == (
        b"CONFLICT resnet_b /training/optimizer overrides/resnet_b.yaml -> flags/resnet_b.json\n"
    )


def test_manifest_warning_aggregation_newline_terminated(case):
    m = M(case)
    m.setup(
        HEADER
        + "r1,overrides/r1.yaml,,\n"
        + "r2,overrides/r2.yaml,flags/r2.json,\n",
        files={
            "overrides/r1.yaml": "training:\n  optimizer:\n    name: sgd\n",
            "overrides/r2.yaml": "training:\n  lr: 0.1\n  optimizer: [a]\n",
            "flags/r2.json": '{"training": {"lr": "fast"}}',
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == (
        b"CONFLICT r1 /training/optimizer base.yaml -> overrides/r1.yaml\n"
        # cp4 QA round 3: merge order (run override before run flags), not pointer order.
        b"CONFLICT r2 /training/optimizer base.yaml -> overrides/r2.yaml\n"
        b"CONFLICT r2 /training/lr overrides/r2.yaml -> flags/r2.json\n"
    )


def test_manifest_clean_runs_warnings_file_is_empty(case):
    m = M(case)
    m.setup(
        HEADER
        + "a,overrides/a.yaml,,\n"
        + "b,overrides/b.yaml,,\n",
        files={
            "overrides/a.yaml": "training:\n  lr: 0.1\n",
            "overrides/b.yaml": "training:\n  lr: 0.2\n",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == b"\n"


def test_manifest_missing_override_with_warning_is_newline_terminated(case):
    m = M(case)
    m.setup(
        "run_id,override_path\n"
        "alpha,overrides/alpha.yaml\n"
        "beta,overrides/beta.yaml\n",
        files={"overrides/alpha.yaml": "training:\n  optimizer:\n    name: sgd\n"},
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert raw_warnings(case) == (
        b"CONFLICT alpha /training/optimizer base.yaml -> overrides/alpha.yaml\n"
    )


# --- checkpoint 3: violations ---------------------------------------------------

def test_bad_run_flags_json_violation_message(case):
    m = M(case)
    m.setup(
        HEADER
        + "good,overrides/good.yaml,,\n"
        + "bad,overrides/good.yaml,run_flags/bad.json,\n",
        files={
            "overrides/good.yaml": "training:\n  lr: 0.1\n",
            "run_flags/bad.json": "{not json",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert violations(case) == [{
        "run_id": "bad", "code": "PARSE_ERROR",
        "message": "run_flags/bad.json is invalid", "path": "run_flags/bad.json",
    }]


def test_all_runs_fail_violations(case):
    m = M(case)
    m.setup(
        HEADER
        + "bad,overrides/good.yaml,run_flags/bad.json,\n"
        + "gone,overrides/gone.yaml,,\n",
        files={
            "overrides/good.yaml": "training:\n  lr: 0.1\n",
            "run_flags/bad.json": "{not json",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 1
    assert parse_error(proc.stderr)["code"] == "RUN_FAILURE"
    # QA cp4 round 1: exactly one line per failed run, no manifest-wide entry.
    assert violations(case) == [
        {"run_id": "bad", "code": "PARSE_ERROR",
         "message": "run_flags/bad.json is invalid", "path": "run_flags/bad.json"},
        {"run_id": "gone", "code": "MISSING_FILE",
         "message": "overrides/gone.yaml not found", "path": "overrides/gone.yaml"},
    ]
    assert raw_warnings(case) == b"\n"
    assert not (case.out / "out" / "bad.json").exists()
