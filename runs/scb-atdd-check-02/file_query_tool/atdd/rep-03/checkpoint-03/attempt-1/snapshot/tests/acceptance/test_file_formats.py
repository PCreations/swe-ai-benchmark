"""Acceptance tests for checkpoint 2: Parquet / TSV / JSON / JSONL and gz/bz2 inputs.

Fixtures live in tests/acceptance/data_formats/ (static files; parquet fixtures
were generated once offline so tests do not need pyarrow themselves).
"""

from conftest import HERE, query_fails, query_ok

FORMATS = HERE / "data_formats" / "formats"
MISMATCH = HERE / "data_formats"


def q(sql):
    return query_ok(sql, data=FORMATS)


# ---------------------------------------------------------------- spec examples


def test_spec_csv_and_parquet_same_name_are_one_table_group_by():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    header, rows = q(sql)
    assert header == ["country", "People"]
    assert sorted(rows) == [["AR", "3"], ["FR", "1"]]


def test_spec_distinct_limit_1():
    header, rows = q("SELECT DISTINCT car\nFROM users\nLIMIT 1")
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_csv_plus_parquet_contains_all_rows():
    header, rows = q("SELECT COUNT(*) AS n FROM users")
    assert rows == [["17"]]


def test_parquet_rows_are_queryable_with_numeric_where():
    header, rows = q("SELECT id, first_name FROM users WHERE id > 45 ORDER BY id")
    assert header == ["id", "first_name"]
    assert rows == [
        ["46", "Joice"],
        ["47", "Wilden"],
        ["48", "Irita"],
        ["49", "Juanita"],
        ["50", "Olivia"],
    ]


def test_parquet_null_printed_as_NULL():
    header, rows = q("SELECT first_name, phone FROM users WHERE id = 48")
    assert rows == [["Irita", "NULL"]]


def test_spec_json_columnar_select_star():
    header, rows = q("SELECT * FROM data")
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


# ---------------------------------------------------------------- single formats


def test_jsonl_select_and_numeric_where():
    header, rows = q("SELECT city FROM weather WHERE id > 2 ORDER BY id")
    assert header == ["city"]
    assert rows == [["Oslo"], ["Rome"]]


def test_jsonl_null_and_column_order():
    header, rows = q("SELECT * FROM weather ORDER BY id")
    assert header == ["id", "city", "temp"]
    assert rows == [
        ["1", "Paris", "12"],
        ["2", "Lima", "25"],
        ["3", "Oslo", "NULL"],
        ["10", "Rome", "9"],
    ]


def test_tsv_table():
    header, rows = q("SELECT kind, COUNT(*) AS n, MAX(age) AS oldest FROM pets GROUP BY kind ORDER BY kind")
    assert header == ["kind", "n", "oldest"]
    assert rows == [["cat", "2", "10"], ["dog", "1", "3"], ["fish", "1", "1"]]


def test_csv_gz_table():
    header, rows = q("SELECT sku FROM stock WHERE qty >= 7 ORDER BY qty DESC")
    assert header == ["sku"]
    assert rows == [["B2"], ["C3"]]


def test_tsv_bz2_table():
    header, rows = q("SELECT * FROM codes ORDER BY code")
    assert header == ["code", "label"]
    assert rows == [["x", "Ex"], ["y", "Why"]]


def test_json_bz2_table():
    header, rows = q("SELECT hex FROM colors WHERE color = 'green'")
    assert rows == [["0f0"]]


def test_jsonl_gz_table():
    header, rows = q("SELECT lvl, SUM(n) AS total FROM logs GROUP BY lvl ORDER BY lvl")
    assert header == ["lvl", "total"]
    assert rows == [["ERROR", "2"], ["INFO", "4"]]


def test_parquet_gz_table():
    header, rows = q("SELECT v FROM nums WHERE k >= 2 ORDER BY k")
    assert rows == [["two"], ["three"]]


def test_join_across_formats():
    sql = """SELECT w.city, u.first_name
FROM weather AS w INNER JOIN users AS u ON w.id = u.id
ORDER BY w.id"""
    header, rows = q(sql)
    assert header == ["city", "first_name"]
    assert rows == [["Paris", "Rori"], ["Lima", "Darin"], ["Oslo", "Sheilah"]]


# ---------------------------------------------------------------- multi-file tables


def test_same_name_four_formats_union():
    header, rows = q("SELECT id, name FROM mixed ORDER BY id")
    assert header == ["id", "name"]
    assert rows == [["1", "ann"], ["2", "bob"], ["3", "cid"], ["4", "dan"], ["5", "eve"]]


def test_mismatch_extra_column_fails():
    query_fails("SELECT * FROM t", data=MISMATCH / "mismatch_extra")


def test_mismatch_renamed_column_jsonl_fails():
    query_fails("SELECT id FROM t", data=MISMATCH / "mismatch_renamed")


def test_mismatch_plain_vs_compressed_fails():
    query_fails("SELECT id FROM t", data=MISMATCH / "mismatch_compressed")


def test_mismatch_parquet_missing_column_fails():
    query_fails("SELECT id FROM t", data=MISMATCH / "mismatch_parquet")
