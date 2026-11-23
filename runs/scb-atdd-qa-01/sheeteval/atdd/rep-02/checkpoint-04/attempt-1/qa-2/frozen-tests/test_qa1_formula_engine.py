"""QA round 1 (checkpoint 3): circular reference warning wording and
exponentiation associativity / operator precedence."""
import pytest

from conftest import run_cli
from test_checkpoint3 import DATA, computed_case, error_case, score_line
from xlsx_builder import Formula


# ------------------------------------------------ circular reference warning


def test_self_reference_warning_mentions_circular_reference(tmp_path):
    key, sub = error_case(tmp_path, "B2+1")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "circular reference" in res.stderr.lower(), res.stderr
    assert "B2" in res.stderr, res.stderr


def test_indirect_circular_warning_mentions_circular_reference(tmp_path):
    key, sub = error_case(
        tmp_path, "C1+1",
        extra_sub={"C1": Formula("C2*2", 0), "C2": Formula("B2-1", 0)},
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "circular reference" in res.stderr.lower(), res.stderr


def test_range_circular_warning_mentions_circular_reference(tmp_path):
    key, sub = error_case(tmp_path, "SUM(A1:B3)", mode="penalty")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "circular reference" in res.stderr.lower(), res.stderr


# ------------------------------------------------ exponent associativity


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("2^3^2", 64),
        ("A2^A3^A2", 64),
        ("A2^A2^A3", 64),
        ("A4^A1^A5", 1048576),
    ],
)
def test_exponent_is_left_associative(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_exponent_right_associative_result_is_rejected(tmp_path):
    # Corrected in QA round 4: spreadsheet `^` is left-associative, so
    # 2^(3^2) = 512 is the wrong answer for 2^3^2.
    key, sub = computed_case(tmp_path, "A2^A3^A2", 512)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n", res


# ------------------------------------------------ precedence matrix


PRECEDENCE_MATRIX = [
        ("A2+A3*A4", 14),
        ("A2*A3+A4", 10),
        ("A5-A4/A2", 8),
        ("A2*A3^A2", 18),
        ("A3^A2*A2", 18),
        ("A2*2^3^2", 128),
        ("A1+2^3^2-A5", 55),
        ("(2^3)^2", 64),
        ("2^(3^2)", 512),
        ("A5/A2^A2^A1", 2.5),
        ("A5-A4-A3+A2", 5),
        ("A5/A2*A2", 10),
        ("-A3+A5*A2", 17),
        ("A2^3^2>500", 0),
        ("A1+A2*A3=A4+A3", 1),
        ("A2^A3^A2=64", 1),
]


def test_operator_precedence_matrix(tmp_path):
    failures = []
    for i, (formula, expected) in enumerate(PRECEDENCE_MATRIX):
        case_dir = tmp_path / f"case{i}"
        case_dir.mkdir()
        key, sub = computed_case(case_dir, formula, expected)
        res = run_cli(key, sub)
        if res.returncode != 0 or res.stdout != "Assignment Score: 5 / 5\n":
            failures.append((formula, expected, res))
    assert not failures, failures
