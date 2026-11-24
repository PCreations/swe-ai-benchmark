"""QA round 1 (checkpoint 2) regressions.

json_null_values: "Row 0 field name mismatch: got None, expected A" -- when the
spec's data.json is sorted on a column containing NULL, NULL must sort after
the non-NULL values in ascending order (NULLS LAST), so row 0 is 'A'.

split-json-tsv: "Row 0 field car mismatch: got Ford, expected Chevy" -- when a
table is split across users.json and users.tsv, the files must be read in file
name order (users.json before users.tsv), as in the spec example where
users.csv rows come before users.parquet rows (DISTINCT car LIMIT 1 -> Chevy).
Previously files were ordered by format (tsv before json).
"""
import json

from test_query_files import norm_rows, query_ok

COLS = ["id", "first_name", "job", "country", "car", "phone"]
FIRST = [
    (1, "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat"),
    (2, "Darin", "Marketing Assistant", "AR", "Ferarri", "BlackBerry"),
    (3, "Sheilah", "VP Accounting", "CH", "Ford", "Samsung"),
    (4, "Teodor", "Compensation Analyst", None, "Ferarri", "TCL"),
    (5, "Mirelle", "Assistant Manager", "AR", "Toyota", "Acer"),
    (19, "Darryl", "Physical Therapy Assistant", "FR", "Dodge", "ZTE"),
    (31, "Othilia", "Chemical Engineer", "AR", "Ferarri", "Sewon"),
    (32, "Gaylene", "Accounting Assistant I", "AR", "Toyota", "Microsoft"),
]
SECOND = [
    (33, "Osmond", "Nuclear Power Engineer", "AR", "Ford", "verykool"),
    (43, "Willard", "Speech Pathologist", "DE", "Honda", "Motorola"),
    (44, "Brady", "Editor", "AR", "Mazda", "Sony"),
    (45, "Cristabel", "Web Designer II", "CH", "Ferarri", "Samsung"),
    (46, "Joice", "Senior Quality Engineer", "DE", "Ford", "LG"),
    (47, "Wilden", "Financial Advisor", "AR", "Ford", "Motorola"),
    (48, "Irita", "Senior Developer", "AR", "Mazda", None),
    (49, "Juanita", "Account Coordinator", "AR", "Chevy", "Maxon"),
    (50, "Olivia", "Cost Accountant", "AR", "Ferarri", "Samsung"),
]

SPEC_JSON = '{\n    "name":["A","B",null],\n    "country":["AR",null,"AR"]\n}\n'


def _write_spec_json(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "data.json").write_text(SPEC_JSON)
    return d


def test_json_null_values_order_by_nulls_last(tmp_path):
    d = _write_spec_json(tmp_path)
    header, rows = query_ok("SELECT * FROM data ORDER BY name", data=d)
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


def test_json_null_values_order_by_other_column_nulls_last(tmp_path):
    d = _write_spec_json(tmp_path)
    _, rows = query_ok("SELECT name, country FROM data ORDER BY country, name", data=d)
    assert rows == [["A", "AR"], ["NULL", "AR"], ["B", "NULL"]]


def _write_split_json_tsv(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    records = [dict(zip(COLS, r)) for r in FIRST]
    (d / "users.json").write_text(json.dumps(records, indent=2))
    lines = ["\t".join(COLS)]
    for r in SECOND:
        lines.append("\t".join("" if v is None else str(v) for v in r))
    (d / "users.tsv").write_text("\n".join(lines) + "\n")
    return d


def test_split_json_tsv_distinct_limit_follows_file_name_order(tmp_path):
    d = _write_split_json_tsv(tmp_path)
    header, rows = query_ok("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=d)
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_split_json_tsv_select_star_row_order(tmp_path):
    d = _write_split_json_tsv(tmp_path)
    header, rows = query_ok("SELECT * FROM users", data=d)
    assert header == COLS
    expected = [tuple("NULL" if v is None else v for v in r) for r in FIRST + SECOND]
    assert norm_rows(rows) == expected

