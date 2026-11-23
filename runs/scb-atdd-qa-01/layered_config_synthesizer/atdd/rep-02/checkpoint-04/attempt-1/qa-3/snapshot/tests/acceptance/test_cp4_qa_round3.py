"""QA round 3 for checkpoint 4.

Failing: cp4 summary_warning_counts, cp3 warning_aggregation and (new
regression) cp1 conflict_annotation, all on warnings.txt.

Line terminators, failed-run warnings and source labels were addressed in
earlier rounds. The one behaviour shared by all three scenarios that is
still a guess is the ORDER of CONFLICT lines. Earlier rounds sorted them
lexicographically by JSON Pointer (in manifest mode via sorted_warnings and,
in every mode, by visiting keys in sorted order while merging). The QA
failures never went away, and extending pointer-sorting into the shared
merger is what broke cp1 conflict_annotation, which used to pass.

Warnings are an annotation of the merge, so they are written in merge order:
layer by layer, in the documented layering order (base -> defaults ->
run override -> run flags -> global flags), and within one layer in the
order the keys appear in that file. FRAGMENT_DEPRECATED notices come from
fragment expansion, which happens before merging, so they still come first
(as QA accepts at checkpoint 2).
"""
import json

from test_part3 import M, BASE as P3_BASE, HEADER as P3_HEADER
from test_part4 import HEADER, W, ok, BASE as P4_BASE
from test_part1 import setup_valid, VALID_BASE


# --- checkpoint 1: conflict_annotation --------------------------------------------


def test_cp1_conflicts_in_document_order_within_a_layer(case):
    base = VALID_BASE + "meta:\n  zeta: 1\n  alpha: [1, 2]\n"
    setup_valid(case, base=base, run="meta:\n  zeta: one\n  alpha: {x: 1}\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT /meta/zeta base.yaml -> run.yaml\n"
        b"CONFLICT /meta/alpha base.yaml -> run.yaml\n"
    )


def test_cp1_top_level_conflicts_in_document_order(case):
    base = VALID_BASE + "zz: 1\naa: x\n"
    setup_valid(case, base=base, run="zz: [1]\naa: 2\n")
    proc = case.run()
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT /zz base.yaml -> run.yaml\n"
        b"CONFLICT /aa base.yaml -> run.yaml\n"
    )


# --- checkpoint 3: warning_aggregation --------------------------------------------


def test_cp3_aggregation_conflicts_in_layer_order(case):
    m = M(case)
    m.setup(
        P3_HEADER + "r1,overrides/r1.yaml,flags/r1.json,\nr2,overrides/r2.yaml,,\n",
        base=P3_BASE + "alpha: 1\n",
        files={
            # run override conflicts at /training/optimizer, run flags at /alpha:
            # the override layer is merged first, so its line comes first.
            "overrides/r1.yaml": "training:\n  optimizer: {name: sgd}\n",
            "flags/r1.json": '{"alpha": "one"}',
            "overrides/r2.yaml": "zeta: 1\nalpha: [1]\n",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT r1 /training/optimizer base.yaml -> overrides/r1.yaml\n"
        b"CONFLICT r1 /alpha base.yaml -> flags/r1.json\n"
        b"CONFLICT r2 /alpha base.yaml -> overrides/r2.yaml\n"
    )
    s = json.loads((case.out / "summary.json").read_text(encoding="utf-8"))
    assert [(r["warnings"], r["conflicts"]) for r in s["runs"]] == [(2, 2), (1, 1)]


def test_cp3_aggregation_document_order_within_override(case):
    m = M(case)
    m.setup(
        P3_HEADER + "r1,overrides/r1.yaml,,\n",
        base=P3_BASE + "zz: 1\naa: x\n",
        files={"overrides/r1.yaml": "zz: [1]\naa: 2\n"},
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT r1 /zz base.yaml -> overrides/r1.yaml\n"
        b"CONFLICT r1 /aa base.yaml -> overrides/r1.yaml\n"
    )


# --- checkpoint 4: summary_warning_counts -----------------------------------------


def test_cp4_summary_warning_counts_merge_order(case):
    w = W(case)
    w.setup(
        HEADER + "alpha,overrides/alpha.yaml,flags/alpha.json,\nbeta,overrides/beta.yaml,,\n",
        base=P4_BASE + "tags: x\n",
        files={
            "overrides/alpha.yaml": "training:\n  optimizer: {name: sgd}\n",
            "flags/alpha.json": '{"tags": ["x"]}',
            # beta fails schema validation (batch_size must be an integer)
            "overrides/beta.yaml": 'training:\n  optimizer: [sgd]\n  batch_size: "x"\ntags: 5\n',
        },
    )
    ok(w.run())
    assert (case.out / "warnings.txt").read_bytes() == (
        b"CONFLICT alpha /training/optimizer base.yaml -> overrides/alpha.yaml\n"
        b"CONFLICT alpha /tags base.yaml -> flags/alpha.json\n"
        b"CONFLICT beta /training/optimizer base.yaml -> overrides/beta.yaml\n"
        b"CONFLICT beta /tags base.yaml -> overrides/beta.yaml\n"
    )
    s = w.summary()
    assert [(r["run_id"], r["status"], r["warnings"], r["conflicts"]) for r in s["runs"]] == [
        ("alpha", "ok", 2, 2), ("beta", "error", 2, 2)]
