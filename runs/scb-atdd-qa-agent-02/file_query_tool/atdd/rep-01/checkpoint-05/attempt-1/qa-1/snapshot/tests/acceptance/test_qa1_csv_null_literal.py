"""QA round 1 (checkpoint 5): a CSV cell whose text is exactly NULL is a null
value, like an empty cell.

The checkpoint 5 example data writes manager_id as NULL for Alice (1) and
Frank (6), and Example 3 anchors its recursive CTE on
'WHERE manager_id IS NULL'.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
TIMEOUT = 50

EMPLOYEES_CSV = """id,name,manager_id,department,salary
1,Alice,NULL,Engineering,120000
2,Bob,1,Engineering,90000
3,Charlie,1,Engineering,95000
4,David,2,Engineering,80000
5,Eve,4,Engineering,85000
6,Frank,NULL,Sales,110000
7,Grace,6,Sales,75000
8,Henry,6,Sales,70000
"""


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "employees.csv").write_text(EMPLOYEES_CSV)
    return d


def run(sql, data):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    cells = lambda l: [c.strip() for c in l[1:-1].split("|")]
    header = cells(lines[0])
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(v):
    v = str(v).strip()
    try:
        return round(float(v), 6)
    except ValueError:
        return v


def query(sql, data):
    res = run(sql, data)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    header, rows = parse_md(res.stdout)
    return header, [tuple(norm(c) for c in r) for r in rows]


def test_is_null_matches_literal_null_cells(data_dir):
    header, rows = query(
        "SELECT id FROM employees WHERE manager_id IS NULL ORDER BY id", data_dir
    )
    assert header == ["id"]
    assert rows == [(1,), (6,)]


def test_is_not_null_excludes_literal_null_cells(data_dir):
    header, rows = query(
        "SELECT id FROM employees WHERE manager_id IS NOT NULL ORDER BY id", data_dir
    )
    assert rows == [(2,), (3,), (4,), (5,), (7,), (8,)]


EXAMPLE3 = """
WITH RECURSIVE employee_hierarchy AS (
    SELECT
        id,
        name,
        manager_id,
        department,
        salary,
        0 as level
    FROM employees
    WHERE manager_id IS NULL

    UNION ALL

    SELECT
        e.id,
        e.name,
        e.manager_id,
        e.department,
        e.salary,
        eh.level + 1
    FROM employees e
    JOIN employee_hierarchy eh ON e.manager_id = eh.id
)
SELECT
    name,
    level,
    department,
    salary
FROM employee_hierarchy
ORDER BY department, level, name
"""


def test_example3_recursive_hierarchy_with_null_anchor(data_dir):
    header, rows = query(EXAMPLE3, data_dir)
    assert header == ["name", "level", "department", "salary"]
    assert rows == [
        ("Alice", 0, "Engineering", 120000),
        ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000),
        ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000),
        ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000),
        ("Henry", 1, "Sales", 70000),
    ]


ROOT_VARIANT = """
WITH RECURSIVE hierarchy AS (
    SELECT id, name, department, id as root_id, 0 as level
    FROM employees
    WHERE manager_id IS NULL
    UNION ALL
    SELECT e.id, e.name, e.department, eh.root_id, eh.level + 1
    FROM employees e
    JOIN hierarchy eh ON e.manager_id = eh.id
    WHERE eh.level < 10
)
SELECT name, level, department, root_id
FROM hierarchy
ORDER BY department, level, name
"""


def test_recursive_root_id_variant_with_null_anchor(data_dir):
    header, rows = query(ROOT_VARIANT, data_dir)
    assert header == ["name", "level", "department", "root_id"]
    assert rows == [
        ("Alice", 0, "Engineering", 1),
        ("Bob", 1, "Engineering", 1),
        ("Charlie", 1, "Engineering", 1),
        ("David", 2, "Engineering", 1),
        ("Eve", 3, "Engineering", 1),
        ("Frank", 0, "Sales", 6),
        ("Grace", 1, "Sales", 6),
        ("Henry", 1, "Sales", 6),
    ]
