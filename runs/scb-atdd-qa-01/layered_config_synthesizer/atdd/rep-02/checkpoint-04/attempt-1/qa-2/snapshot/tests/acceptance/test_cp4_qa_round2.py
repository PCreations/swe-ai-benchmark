"""QA round 2 for checkpoint 4.

summary_warning_counts (cp4) and warning_aggregation (cp3 regression) still
fail on warnings.txt. Line terminators, intra-run ordering and failed-run
warnings were handled in earlier rounds, so this round looks at the source
labels in CONFLICT lines.

In manifest mode the shared defaults layer is labelled
"overrides/defaults.yaml". Part 1, which passes QA, labels the same layer
"defaults.yaml" ("CONFLICT /training/schedule defaults.yaml -> run.yaml", see
test_qa_round1.py). The per-run files are labelled by their manifest path
("overrides/r1.yaml", "flags/r1.json"), and that passes QA (resnet_b in the
cp3 happy path). So a conflict where the shared defaults lose to a run layer
must name the loser "defaults.yaml", as in Part 1.
"""
import json

from test_part3 import M, BASE as P3_BASE, HEADER as P3_HEADER
from test_part4 import HEADER, W, ok


def _summary(case):
    return json.loads((case.out / "summary.json").read_text(encoding="utf-8"))


def test_cp3_aggregation_defaults_conflict_label(case):
    m = M(case)
    m.setup(
        P3_HEADER + "r1,overrides/r1.yaml,,\nr2,overrides/r2.yaml,flags/r2.json,\n",
        base=P3_BASE,
        defaults="training:\n  schedule:\n    warmup: 1\n",
        files={
            "overrides/r1.yaml": "training:\n  schedule: cosine\n",
            "overrides/r2.yaml": "training:\n  lr: 0.1\n",
            "flags/r2.json": '{"training": {"schedule": [1, 2]}}',
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT r1 /training/schedule defaults.yaml -> overrides/r1.yaml\n"
        b"CONFLICT r2 /training/schedule defaults.yaml -> flags/r2.json\n"
    )
    s = _summary(case)
    assert [(r["run_id"], r["warnings"], r["conflicts"]) for r in s["runs"]] == [
        ("r1", 1, 1), ("r2", 1, 1)]


def test_cp3_defaults_conflict_with_global_flags_label(case):
    m = M(case)
    m.setup(
        P3_HEADER + "r1,overrides/r1.yaml,,\n",
        base=P3_BASE,
        defaults="tags:\n  team: ml\n",
        global_flags='{"tags": "none"}',
        files={"overrides/r1.yaml": ""},
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT r1 /tags defaults.yaml -> global_flags.json\n"
    )


def test_cp4_summary_warning_counts_defaults_label(case):
    w = W(case)
    w.setup(
        HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
        defaults="training:\n  schedule:\n    warmup: 1\n",
        files={
            "overrides/alpha.yaml": "training:\n  schedule: linear\n",
            # beta fails schema validation (batch_size must be an integer)
            "overrides/beta.yaml": 'training:\n  schedule: cosine\n  batch_size: "x"\n',
        },
    )
    ok(w.run())
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT alpha /training/schedule defaults.yaml -> overrides/alpha.yaml\n"
        b"CONFLICT beta /training/schedule defaults.yaml -> overrides/beta.yaml\n"
    )
    s = _summary(case)
    assert [(r["run_id"], r["status"], r["warnings"], r["conflicts"]) for r in s["runs"]] == [
        ("alpha", "ok", 1, 1), ("beta", "error", 1, 1)]
