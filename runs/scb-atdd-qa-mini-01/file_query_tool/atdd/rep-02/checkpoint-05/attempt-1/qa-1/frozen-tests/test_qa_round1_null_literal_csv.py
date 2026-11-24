"""QA round 1 (checkpoint 5): recursive CTEs over CSV data where missing
manager ids are written as the literal ``NULL`` (exactly as in the spec's
example table ``|1|Alice|NULL|Engineering|120000|``).

QA observed "Row count mismatch: got 0, expected 8" for the recursive
hierarchy/level scenarios: the anchor ``WHERE manager_id IS NULL`` matched
nothing because the ``NULL`` token was loaded as the string 'NULL'.
"""
from conftest import norm_rows, parse_markdown, run_query

EMPLOYEES_CSV = (
    "id,name,manager_id,department,salary\n"
    "1,Alice,NULL,Engineering,120000\n"
    "2,Bob,1,Engineering,90000\n"
    "3,Charlie,1,Engineering,95000\n"
    "4,David,2,Engineering,80000\n"
    "5,Eve,4,Engineering,85000\n"
    "6,Frank,NULL,Sales,110000\n"
    "7,Grace,6,Sales,75000\n"
    "8,Henry,6,Sales,70000\n"
)


def _data(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "employees.csv").write_text(EMPLOYEES_CSV, encoding="utf-8")
    return d


def _ok(sql, data):
    res = run_query(sql, data=data, timeout=50)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def test_recursive_cte_level_with_null_literal(tmp_path):
    header, rows = _ok(
        "WITH RECURSIVE employee_hierarchy AS (\n"
        "    SELECT id, name, manager_id, department, salary, 0 as level\n"
        "    FROM employees\n    WHERE manager_id IS NULL\n\n    UNION ALL\n\n"
        "    SELECT e.id, e.name, e.manager_id, e.department, e.salary, eh.level + 1\n"
        "    FROM employees e\n"
        "    JOIN employee_hierarchy eh ON e.manager_id = eh.id\n)\n"
        "SELECT name, level, department, salary\nFROM employee_hierarchy\n"
        "ORDER BY department, level, name",
        _data(tmp_path),
    )
    assert header == ["name", "level", "department", "salary"]
    assert norm_rows(rows) == norm_rows([
        ["Alice", "0", "Engineering", "120000"],
        ["Bob", "1", "Engineering", "90000"],
        ["Charlie", "1", "Engineering", "95000"],
        ["David", "2", "Engineering", "80000"],
        ["Eve", "3", "Engineering", "85000"],
        ["Frank", "0", "Sales", "110000"],
        ["Grace", "1", "Sales", "75000"],
        ["Henry", "1", "Sales", "70000"],
    ])


def test_recursive_cte_hierarchy_root_with_null_literal(tmp_path):
    header, rows = _ok(
        "WITH RECURSIVE hierarchy AS (\n"
        "    SELECT id, name, id AS root_id, 0 AS depth FROM employees\n"
        "    WHERE manager_id IS NULL\n"
        "    UNION ALL\n"
        "    SELECT e.id, e.name, h.root_id, h.depth + 1\n"
        "    FROM employees e JOIN hierarchy h ON e.manager_id = h.id\n)\n"
        "SELECT name, root_id, depth FROM hierarchy ORDER BY id",
        _data(tmp_path),
    )
    assert header == ["name", "root_id", "depth"]
    assert norm_rows(rows) == norm_rows([
        ["Alice", "1", "0"],
        ["Bob", "1", "1"],
        ["Charlie", "1", "1"],
        ["David", "1", "2"],
        ["Eve", "1", "3"],
        ["Frank", "6", "0"],
        ["Grace", "6", "1"],
        ["Henry", "6", "1"],
    ])


def test_is_null_matches_null_literal_in_csv(tmp_path):
    header, rows = _ok(
        "SELECT name FROM employees WHERE manager_id IS NULL ORDER BY name",
        _data(tmp_path),
    )
    assert header == ["name"]
    assert rows == [["Alice"], ["Frank"]]
