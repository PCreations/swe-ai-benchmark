"""QA round 2 (checkpoint 4): fatal_prereq_uses_unmet_dependency expects the
warning for a dependency outside the current sheet to say
'not on current sheet'.  Also a precedence matrix with spreadsheet semantics
(right-associative ^, unary minus binding looser than ^ -- corrected in
checkpoint-7 QA round 2, see test_qa14_round2_cp7)."""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case
from test_checkpoint4 import ann, make_case, run_report


def test_fatal_prereq_cross_sheet_dependency_warning_text(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["B2", "Other!B2"]), "B4": ann(4)},
        [("B2", None), ("B3", "F"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 7\n", res
    assert "not on current sheet" in res.stderr, res
    assert lines[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires "), lines
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4", lines


SPREADSHEET_MATRIX = [
    ("A2+A3*A4", 14),
    ("A2^A3^A2", 512),
    ("-A2^A2", -4),
    ("A5-A2^A3^A1", 2),
    ("-A3^A2+A1", -8),
    ("A2*-A3^A2", -18),
    ("A5/A2^A2", 2.5),
    ("A2^A3^A2=64", False),
    ("-A2^2=-4", True),
]


def test_spreadsheet_operator_precedence_matrix(tmp_path):
    failures = []
    for i, (formula, expected) in enumerate(SPREADSHEET_MATRIX):
        d = tmp_path / f"c{i}"
        d.mkdir()
        key, sub = computed_case(d, formula, expected)
        res = run_cli(key, sub)
        if res.returncode != 0 or res.stdout != "Assignment Score: 5 / 5\n":
            failures.append((formula, expected, res.stdout))
    assert not failures, failures
