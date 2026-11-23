"""QA round 3 (checkpoint 5): operator_precedence_matrix (checkpoint 3).

Five earlier rounds changed operator precedence, associativity, boolean
results and float precision, and the matrix still failed.  One explanation
fits all of that: the matrix's answer-key cells hold *formulas* written
without a cached value, which is what openpyxl and other generators produce.
The grader used the key's cached value (none) as the expected value, so no
submission could ever match, whatever the precedence rules.

When the answer-key cell is a formula with no cached result, the expected
value of a `computed` rule must come from evaluating that key formula on the
answer-key sheet.
"""
import pathlib
import re
import shutil
import zipfile

import pytest

from conftest import run_cli
from test_checkpoint3 import DATA, ann, make_case
from xlsx_builder import Formula

_NO_CACHE = "__no_cached_value__"

MATRIX = [
    ("A2+A3*A4", 14),
    ("(A2+A3)*A4", 20),
    ("A5-A2-A3", 5),
    ("A5/A2/A5", 0.5),
    ("A2^A3^A2", 512),
    ("-A2^A2", -4),
    ("A5-A2^A3*A1", 2),
    ("A2*A3+A4/A2-A1", 7),
    ("A1+A2*A3=A4+A3", True),
    ("A1+A2&A3", "33"),
]


def _strip_cached(path, variant):
    """Rewrite the worksheet XML so key formulas carry no cached value."""
    path = pathlib.Path(path)
    tmp = path.with_name(path.name + ".tmp")
    marker = f"<v>{_NO_CACHE}</v>".encode()
    repl = b"<v></v>" if variant == "empty" else b""
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename.startswith("xl/worksheets/"):
                data = re.sub(
                    rb'<c r="([A-Z]+\d+)" t="str">(<f>[^<]*</f>)' + re.escape(marker),
                    lambda m: b'<c r="' + m.group(1) + b'">' + m.group(2) + repl,
                    data,
                )
                assert marker not in data
            zout.writestr(info, data)
    shutil.move(str(tmp), str(path))


def _matrix_case(tmp_path, rows, variant, sub_formulas=None):
    key_cells = dict(DATA)
    sub_cells = dict(DATA)
    comments = {}
    checklist = []
    for i, (formula, expected) in enumerate(rows):
        coord = f"B{i + 1}"
        key_cells[coord] = Formula(formula, _NO_CACHE)
        sub_f = formula if sub_formulas is None else sub_formulas[i]
        sub_cells[coord] = Formula(sub_f, expected)
        comments[coord] = ann("computed", points=1)
        checklist.append(coord)
    key, sub = make_case(tmp_path, key_cells, sub_cells, comments, checklist)
    _strip_cached(key, variant)
    return key, sub


@pytest.mark.parametrize("variant", ["empty", "missing"])
def test_matrix_with_uncached_key_formulas(tmp_path, variant):
    key, sub = _matrix_case(tmp_path, MATRIX, variant)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == f"Assignment Score: {len(MATRIX)} / {len(MATRIX)}\n", res


@pytest.mark.parametrize("variant", ["empty", "missing"])
@pytest.mark.parametrize("formula,expected", MATRIX)
def test_single_uncached_key_formula(tmp_path, variant, formula, expected):
    key, sub = _matrix_case(tmp_path, [(formula, expected)], variant)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 1 / 1\n", (formula, res)


def test_uncached_key_formula_wrong_submission_rejected(tmp_path):
    # Key: A2+A3*A4 = 14; submission (A2+A3)*A4 = 20 must not match.
    key, sub = _matrix_case(
        tmp_path, [("A2+A3*A4", 14), ("A2^A3^A2", 512)], "empty",
        sub_formulas=["(A2+A3)*A4", "A2^A3^A2"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 1 / 2\n", res
