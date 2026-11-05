"""Acceptance tests for checkpoint 2: multiple file formats and compression.

Supported formats: CSV, TSV, Parquet, JSON (column-oriented object), JSONL,
each optionally compressed with gz or bz2. Files sharing a table name but with
different suffixes/compressions are combined and must have the exact same
columns.

Only the public CLI is used: python query_files.py --data ... --sql ...
"""
import bz2
import gzip
import json
import shutil
from pathlib import Path

import pytest

from test_query_files import norm_rows, query, run

HERE = Path(__file__).resolve().parent
FMT = HERE / "data_formats"
MULTI = FMT / "multi"  # users.csv + users.parquet (spec example)
PARQUET_ITEMS = FMT / "parquet" / "items.parquet"

TSV_TEXT = "id\tname\tcity\n1\tAnn\tParis\n2\tBob\t\n3\tCid\tRome\n"
JSONL_TEXT = (
    '{"id": 1, "name": "Ann", "city": "Paris"}\n'
    '{"id": 2, "name": "Bob", "city": null}\n'
    '{"id": 3, "name": "Cid", "city": "Rome"}\n'
)
JSON_TEXT = json.dumps(
    {"id": [1, 2, 3], "name": ["Ann", "Bob", "Cid"], "city": ["Paris", None, "Rome"]}
)
CSV_TEXT = "id,name,city\n1,Ann,Paris\n2,Bob,\n3,Cid,Rome\n"

EXPECTED_PEOPLE = [(1, "Ann", "Paris"), (2, "Bob", "NULL"), (3, "Cid", "Rome")]


def write(path, text, comp=None):
    data = text.encode("utf-8")
    if comp == "gz":
        path = path.with_name(path.name + ".gz")
        path.write_bytes(gzip.compress(data))
    elif comp == "bz2":
        path = path.with_name(path.name + ".bz2")
        path.write_bytes(bz2.compress(data))
    else:
        path.write_bytes(data)
    return path


# ---------------------------------------------------------------- spec examples


def test_spec_group_by_across_csv_and_parquet():
    header, rows = query(
        "SELECT country, COUNT(*) as \"People\"\n"
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country",
        data=MULTI,
    )
    assert header == ["country", "People"]
    assert sorted(norm_rows(rows)) == [("AR", 3), ("FR", 1)]


def test_spec_distinct_car_limit_1():
    header, rows = query("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=MULTI)
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_spec_json_column_oriented_with_nulls(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "data.json").write_text(
        '{\n    "name":["A","B",null],\n    "country":["AR",null,"AR"]\n}\n'
    )
    header, rows = query("SELECT * FROM data", data=d)
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


# ---------------------------------------------------------------- csv + parquet union


def test_csv_and_parquet_rows_are_combined():
    _, rows = query("SELECT COUNT(*) AS n FROM users", data=MULTI)
    assert norm_rows(rows) == [(17,)]


def test_parquet_rows_queryable_with_filter_and_order():
    header, rows = query(
        "SELECT id, first_name FROM users WHERE id >= 45 AND country = 'AR' ORDER BY id",
        data=MULTI,
    )
    assert header == ["id", "first_name"]
    assert norm_rows(rows) == [
        (47, "Wilden"), (48, "Irita"), (49, "Juanita"), (50, "Olivia"),
    ]


def test_parquet_null_printed_as_NULL():
    _, rows = query("SELECT phone FROM users WHERE id = 48", data=MULTI)
    assert rows == [["NULL"]]


def test_group_by_spans_both_files():
    _, rows = query(
        "SELECT car, COUNT(*) AS n FROM users GROUP BY car ORDER BY car", data=MULTI
    )
    assert norm_rows(rows) == [
        ("Chevy", 2), ("Dodge", 1), ("Ferarri", 4), ("Ford", 4),
        ("Honda", 1), ("Mazda", 2), ("Toyota", 2),
    ]


# ---------------------------------------------------------------- single formats


def test_parquet_alone(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    shutil.copy(PARQUET_ITEMS, d / "items.parquet")
    header, rows = query("SELECT id, name, score FROM items ORDER BY id", data=d)
    assert header == ["id", "name", "score"]
    assert norm_rows(rows) == [
        (1, "a", 1.5), (2, "NULL", 2.25), (3, "c", "NULL"), (4, "d", 10),
    ]


def test_parquet_numeric_aggregates(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    shutil.copy(PARQUET_ITEMS, d / "items.parquet")
    _, rows = query(
        "SELECT SUM(score) AS s, MAX(id) AS m, COUNT(score) AS c FROM items", data=d
    )
    assert norm_rows(rows) == [(13.75, 4, 3)]


@pytest.mark.parametrize(
    "name,text",
    [
        ("people.tsv", TSV_TEXT),
        ("people.jsonl", JSONL_TEXT),
        ("people.json", JSON_TEXT),
        ("people.csv", CSV_TEXT),
    ],
)
@pytest.mark.parametrize("comp", [None, "gz", "bz2"])
def test_text_formats_plain_and_compressed(tmp_path, name, text, comp):
    d = tmp_path / "d"
    d.mkdir()
    write(d / name, text, comp)
    header, rows = query("SELECT id, name, city FROM people ORDER BY id", data=d)
    assert header == ["id", "name", "city"]
    assert norm_rows(rows) == EXPECTED_PEOPLE


@pytest.mark.parametrize(
    "name,text",
    [("people.tsv", TSV_TEXT), ("people.jsonl", JSONL_TEXT), ("people.json", JSON_TEXT)],
)
def test_numeric_comparison_in_new_formats(tmp_path, name, text):
    d = tmp_path / "d"
    d.mkdir()
    write(d / name, text)
    _, rows = query("SELECT name FROM people WHERE id > 1 ORDER BY id", data=d)
    assert rows == [["Bob"], ["Cid"]]


@pytest.mark.parametrize("comp", ["gz", "bz2"])
def test_compressed_parquet(tmp_path, comp):
    d = tmp_path / "d"
    d.mkdir()
    raw = PARQUET_ITEMS.read_bytes()
    packed = gzip.compress(raw) if comp == "gz" else bz2.compress(raw)
    (d / ("items.parquet." + comp)).write_bytes(packed)
    _, rows = query("SELECT name FROM items WHERE id = 4", data=d)
    assert rows == [["d"]]


def test_tsv_value_containing_comma(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "t.tsv").write_text("id\tlabel\n1\thello, world\n")
    header, rows = query("SELECT label FROM t", data=d)
    assert header == ["label"]
    assert rows == [["hello, world"]]


def test_nested_dir_with_compressed_file(tmp_path):
    d = tmp_path / "d"
    (d / "sub").mkdir(parents=True)
    write(d / "sub" / "people.jsonl", JSONL_TEXT, "gz")
    _, rows = query("SELECT name FROM sub.people WHERE id = 3", data=d)
    assert rows == [["Cid"]]


def test_join_across_formats(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    write(d / "people.tsv", TSV_TEXT, "bz2")
    shutil.copy(PARQUET_ITEMS, d / "items.parquet")
    _, rows = query(
        "SELECT p.name, i.score FROM people AS p INNER JOIN items AS i ON p.id = i.id "
        "ORDER BY p.id",
        data=d,
    )
    assert norm_rows(rows) == [("Ann", 1.5), ("Bob", 2.25), ("Cid", "NULL")]


# ---------------------------------------------------------------- same name, many files


def test_same_name_all_formats_combined(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "t.csv").write_text("id,v\n1,a\n")
    write(d / "t.tsv", "id\tv\n2\tb\n", "gz")
    write(d / "t.jsonl", '{"id": 3, "v": "c"}\n', "bz2")
    (d / "t.json").write_text('{"id": [4], "v": ["d"]}')
    write(d / "t.csv", "id,v\n5,e\n", "gz")
    header, rows = query("SELECT id, v FROM t ORDER BY id", data=d)
    assert header == ["id", "v"]
    assert norm_rows(rows) == [(1, "a"), (2, "b"), (3, "c"), (4, "d"), (5, "e")]


def test_same_name_different_columns_is_error(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "t.csv").write_text("id,v\n1,a\n")
    (d / "t.tsv").write_text("id\tw\n2\tb\n")
    res = run("SELECT id FROM t", data=d)
    assert res.returncode != 0


def test_same_name_extra_column_is_error(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "t.csv").write_text("id,v\n1,a\n")
    write(d / "t.jsonl", '{"id": 2, "v": "b", "extra": 1}\n', "gz")
    res = run("SELECT id FROM t", data=d)
    assert res.returncode != 0


def test_same_name_parquet_mismatch_is_error(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    shutil.copy(PARQUET_ITEMS, d / "items.parquet")
    (d / "items.csv").write_text("id,name\n9,z\n")
    res = run("SELECT id FROM items", data=d)
    assert res.returncode != 0


def test_unsupported_extension_still_ignored(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "t.csv").write_text("id\n1\n")
    (d / "notes.txt.gz").write_bytes(gzip.compress(b"id\n9\n"))
    (d / "x.xml").write_text("<id>1</id>")
    _, rows = query("SELECT id FROM t", data=d)
    assert norm_rows(rows) == [(1,)]
    assert run("SELECT id FROM notes", data=d).returncode != 0
    assert run("SELECT * FROM x", data=d).returncode != 0
