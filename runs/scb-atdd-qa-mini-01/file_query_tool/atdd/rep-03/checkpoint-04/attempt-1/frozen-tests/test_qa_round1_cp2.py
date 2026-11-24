"""QA round 1 (checkpoint 2) regressions.

1. json_null_values: ordering a JSON table on a column containing NULLs must
   put the non-NULL values first in ascending order (NULLS LAST), so the first
   row's ``name`` is ``A`` rather than ``NULL``.
2. split-json-tsv: a table split over ``users.json`` and ``users.tsv`` must be
   read in file-name order (``users.json`` before ``users.tsv``), just like the
   spec's ``users.csv`` + ``users.parquet`` example, so that
   ``SELECT DISTINCT car FROM users LIMIT 1`` yields ``Chevy``.
"""
import json

from conftest import norm_rows, query_ok

DATA_JSON = {"name": ["A", "B", None], "country": ["AR", None, "AR"]}

COLS = ["id", "first_name", "job", "country", "car", "phone"]
PART1 = [  # rows of the spec's users.csv
    [1, "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat"],
    [2, "Darin", "Marketing Assistant", "AR", "Ferarri", "BlackBerry"],
    [3, "Sheilah", "VP Accounting", "CH", "Ford", "Samsung"],
    [4, "Teodor", "Compensation Analyst", None, "Ferarri", "TCL"],
    [5, "Mirelle", "Assistant Manager", "AR", "Toyota", "Acer"],
    [19, "Darryl", "Physical Therapy Assistant", "FR", "Dodge", "ZTE"],
    [31, "Othilia", "Chemical Engineer", "AR", "Ferarri", "Sewon"],
    [32, "Gaylene", "Accounting Assistant I", "AR", "Toyota", "Microsoft"],
]
PART2 = [  # rows of the spec's users.parquet
    [33, "Osmond", "Nuclear Power Engineer", "AR", "Ford", "verykool"],
    [43, "Willard", "Speech Pathologist", "DE", "Honda", "Motorola"],
    [44, "Brady", "Editor", "AR", "Mazda", "Sony"],
    [45, "Cristabel", "Web Designer II", "CH", "Ferarri", "Samsung"],
    [46, "Joice", "Senior Quality Engineer", "DE", "Ford", "LG"],
    [47, "Wilden", "Financial Advisor", "AR", "Ford", "Motorola"],
    [48, "Irita", "Senior Developer", "AR", "Mazda", None],
    [49, "Juanita", "Account Coordinator", "AR", "Chevy", "Maxon"],
    [50, "Olivia", "Cost Accountant", "AR", "Ferarri", "Samsung"],
]


def _q(tmp_path, sql, data):
    sql_file = tmp_path / "q.sql"
    sql_file.write_text(sql)
    return query_ok(sql_file, data=data)


def _json_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "data.json").write_text(json.dumps(DATA_JSON, indent=4))
    return d


def test_json_null_values_order_by_nulls_last(tmp_path):
    d = _json_dir(tmp_path)
    header, rows = _q(tmp_path, "SELECT * FROM data ORDER BY name", d)
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


def test_json_null_values_order_by_other_column_nulls_last(tmp_path):
    d = _json_dir(tmp_path)
    _, rows = _q(tmp_path, "SELECT name, country FROM data ORDER BY country, name", d)
    assert rows == [["A", "AR"], ["NULL", "AR"], ["B", "NULL"]]


def _split_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    with open(d / "users.json", "w") as f:
        json.dump([dict(zip(COLS, r)) for r in PART1], f)
    lines = ["\t".join(COLS)]
    for r in PART2:
        lines.append("\t".join("" if v is None else str(v) for v in r))
    (d / "users.tsv").write_text("\n".join(lines) + "\n")
    return d


def test_split_json_tsv_distinct_limit_first_file_first(tmp_path):
    d = _split_dir(tmp_path)
    header, rows = _q(tmp_path, "SELECT DISTINCT car\nFROM users\nLIMIT 1", d)
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_split_json_tsv_row_order_and_union(tmp_path):
    d = _split_dir(tmp_path)
    _, rows = _q(tmp_path, "SELECT id, car FROM users", d)
    assert norm_rows(rows) == [(r[0], r[4]) for r in PART1 + PART2]


def test_split_json_tsv_group_by(tmp_path):
    d = _split_dir(tmp_path)
    _, rows = _q(
        tmp_path,
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country",
        d,
    )
    assert sorted(norm_rows(rows)) == [("AR", 3), ("FR", 1)]
