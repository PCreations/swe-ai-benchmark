"""QA round 1: WHERE must accept `column IN (literal, ...)`.

Team decision (QA report): IN is true when the value equals any listed
literal (same as ORed '='), for string and integer literals.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
TIMEOUT = 50

AR_BY_NAME = [
    ("AR", "Brady", "44"),
    ("AR", "Darin", "2"),
    ("AR", "Gaylene", "32"),
    ("AR", "Irita", "48"),
    ("AR", "Juanita", "49"),
    ("AR", "Mirelle", "5"),
    ("AR", "Olivia", "50"),
    ("AR", "Osmond", "33"),
    ("AR", "Othilia", "31"),
    ("AR", "Rori", "1"),
    ("AR", "Wilden", "47"),
]
CH_BY_NAME = [("CH", "Cristabel", "45"), ("CH", "Sheilah", "3")]


def run(sql):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(DATA), "--sql", sql],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def table(sql):
    res = run(sql)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, res.stdout
    cells = lambda l: [c.strip() for c in l[1:-1].split("|")]
    return cells(lines[0]), [tuple(cells(l)) for l in lines[2:]]


def test_in_string_list_order_by_multiple():
    header, rows = table(
        "SELECT country, first_name, id FROM users WHERE country IN ('AR','CH') "
        "ORDER BY country DESC, first_name ASC"
    )
    assert header == ["country", "first_name", "id"]
    assert rows == CH_BY_NAME + AR_BY_NAME


def test_in_with_column_alias():
    header, rows = table(
        "SELECT first_name AS name, country FROM users WHERE country IN ('AR','CH') "
        "ORDER BY name"
    )
    assert header == ["name", "country"]
    assert len(rows) == 13
    expected = sorted([(r[1], r[0]) for r in AR_BY_NAME + CH_BY_NAME])
    assert rows == expected


def test_in_integer_list():
    header, rows = table("SELECT id, first_name FROM users WHERE id IN (1, 2) ORDER BY id")
    assert header == ["id", "first_name"]
    assert rows == [("1", "Rori"), ("2", "Darin")]


def test_in_matches_ored_equality():
    _, with_in = table(
        "SELECT id FROM users WHERE country IN ('DE', 'FR') ORDER BY id"
    )
    _, with_or = table(
        "SELECT id FROM users WHERE country = 'DE' OR country = 'FR' ORDER BY id"
    )
    assert with_in == with_or == [("19",), ("43",), ("46",)]
