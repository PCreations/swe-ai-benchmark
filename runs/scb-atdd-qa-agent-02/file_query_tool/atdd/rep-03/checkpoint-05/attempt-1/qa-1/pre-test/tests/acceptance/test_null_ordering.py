"""QA round 1: NULL ordering in ORDER BY.

Team decision (not defined by the spec): NULL sorts after every non-NULL
value, i.e. NULLs come last in ascending order and first in descending order.
"""
import json

from conftest import check, run_query

JSON_ROWS = [
    {"name": "A", "country": "AR"},
    {"name": "B", "country": None},
    {"name": None, "country": "AR"},
]


def _setup(tmp_path, files, query):
    data = tmp_path / "data"
    data.mkdir()
    for name, content in files.items():
        (data / name).write_text(content, encoding="utf-8")
    sql = tmp_path / "query.sql"
    sql.write_text(query, encoding="utf-8")
    return data, sql


def test_json_order_by_asc_puts_null_last(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"data.json": json.dumps(JSON_ROWS)},
        "SELECT name, country FROM data ORDER BY name",
    )
    check(
        run_query(sql, data=data),
        ["name", "country"],
        [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]],
        ordered=True,
    )


def test_json_order_by_explicit_asc_puts_null_last(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"data.json": json.dumps(JSON_ROWS)},
        "SELECT name, country FROM data ORDER BY name ASC",
    )
    check(
        run_query(sql, data=data),
        ["name", "country"],
        [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]],
        ordered=True,
    )


def test_json_order_by_desc_puts_null_first(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"data.json": json.dumps(JSON_ROWS)},
        "SELECT name, country FROM data ORDER BY name DESC",
    )
    check(
        run_query(sql, data=data),
        ["name", "country"],
        [["NULL", "AR"], ["B", "NULL"], ["A", "AR"]],
        ordered=True,
    )


def test_csv_empty_cell_sorts_last_ascending(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"people.csv": "id,name\n1,Bob\n2,\n3,Alice\n"},
        "SELECT id, name FROM people ORDER BY name",
    )
    check(
        run_query(sql, data=data),
        ["id", "name"],
        [["3", "Alice"], ["1", "Bob"], ["2", "NULL"]],
        ordered=True,
    )


def test_csv_null_numeric_sorts_last_ascending(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"nums.csv": "k,v\na,5\nb,\nc,-3\n"},
        "SELECT k, v FROM nums ORDER BY v",
    )
    check(
        run_query(sql, data=data),
        ["k", "v"],
        [["c", "-3"], ["a", "5"], ["b", "NULL"]],
        ordered=True,
    )


def test_null_last_in_secondary_sort_key(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.jsonl": "\n".join(json.dumps(r) for r in [
            {"g": "x", "v": None},
            {"g": "x", "v": 2},
            {"g": "y", "v": 1},
            {"g": "x", "v": 1},
        ]) + "\n"},
        "SELECT g, v FROM t ORDER BY g, v",
    )
    check(
        run_query(sql, data=data),
        ["g", "v"],
        [["x", "1"], ["x", "2"], ["x", "NULL"], ["y", "1"]],
        ordered=True,
    )
