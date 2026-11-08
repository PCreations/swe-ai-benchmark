"""Acceptance tests for checkpoint 2: multiple file formats and compression."""

from conftest import ACCEPTANCE_DIR, norm_rows, query_ok, read_csv, run_query

FMT = ACCEPTANCE_DIR / "data_formats"
MISMATCH = ACCEPTANCE_DIR / "data_mismatch"


def as_set(rows):
    return sorted(norm_rows(rows), key=repr)


def q(sql):
    return query_ok(sql, data=FMT)


# ---------------------------------------------------------------- spec examples


def test_spec_csv_and_parquet_combined_group_by():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    header, rows = q(sql)
    assert header == ["country", "People"]
    assert as_set(rows) == as_set([["AR", "3"], ["FR", "1"]])


def test_spec_distinct_car_limit_1():
    header, rows = q("SELECT DISTINCT car\nFROM users\nLIMIT 1")
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_spec_columnar_json_with_nulls():
    header, rows = q("SELECT * FROM data")
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


# ---------------------------------------------------------------- combining


def test_csv_and_parquet_rows_are_unioned():
    header, rows = q("SELECT COUNT(*) AS n FROM users")
    assert header == ["n"]
    assert norm_rows(rows) == norm_rows([["17"]])


def test_parquet_rows_are_queryable_with_numeric_filter():
    header, rows = q("SELECT id, first_name FROM users WHERE id >= 46 AND id < 49 ORDER BY id")
    assert header == ["id", "first_name"]
    assert norm_rows(rows) == norm_rows([["46", "Joice"], ["47", "Wilden"], ["48", "Irita"]])


def test_parquet_null_printed_as_null():
    header, rows = q("SELECT first_name, phone FROM users WHERE id = 48")
    assert header == ["first_name", "phone"]
    assert rows == [["Irita", "NULL"]]


def test_order_across_csv_and_parquet():
    header, rows = q("SELECT id FROM users WHERE country = 'CH' OR country = 'DE' ORDER BY id DESC")
    assert norm_rows(rows) == norm_rows([["46"], ["45"], ["43"], ["3"]])


# ---------------------------------------------------------------- TSV


def test_tsv_values_with_commas_and_spaces():
    header, rows = q("SELECT id, label, score FROM events ORDER BY id")
    assert header == ["id", "label", "score"]
    assert norm_rows(rows) == norm_rows(
        [["1", "foo, bar", "10"], ["2", "baz qux", "20"], ["3", "NULL", "30"]]
    )


def test_tsv_numeric_aggregate():
    header, rows = q("SELECT SUM(score) AS s FROM events WHERE score > 10")
    assert header == ["s"]
    assert norm_rows(rows) == norm_rows([["50"]])


# ---------------------------------------------------------------- JSON / JSONL


def test_json_where_is_null_filter_via_equality():
    header, rows = q("SELECT name FROM data WHERE country = 'AR'")
    assert header == ["name"]
    assert as_set(rows) == as_set([["A"], ["NULL"]])


def test_jsonl_records():
    header, rows = q("SELECT id, product, amount FROM payments ORDER BY amount")
    assert header == ["id", "product", "amount"]
    assert norm_rows(rows) == norm_rows(
        [
            ["1", "CPU", "5.5"],
            ["33", "CPU", "8"],
            ["45", "NULL", "12.5"],
            ["4", "TPU", "20"],
            ["4", "GPU", "100.25"],
        ]
    )


def test_jsonl_count_column_skips_null():
    header, rows = q("SELECT COUNT(product) AS c, COUNT(*) AS t FROM payments")
    assert norm_rows(rows) == norm_rows([["4", "5"]])


def test_join_across_formats():
    sql = """SELECT u.first_name, SUM(p.amount) AS spent
FROM payments AS p INNER JOIN users AS u ON p.id = u.id
GROUP BY u.first_name
ORDER BY spent DESC"""
    header, rows = q(sql)
    assert header == ["first_name", "spent"]
    assert norm_rows(rows) == norm_rows(
        [["Teodor", "120.25"], ["Cristabel", "12.5"], ["Osmond", "8"], ["Rori", "5.5"]]
    )


# ---------------------------------------------------------------- compression


def test_gzip_only_table():
    header, rows = q("SELECT x, y FROM solo ORDER BY x")
    assert header == ["x", "y"]
    assert norm_rows(rows) == norm_rows([["1", "one"], ["2", "two"]])


def test_compressed_files_of_mixed_formats_are_combined():
    sql = """SELECT region, SUM(amount) AS total
FROM sales
GROUP BY region
ORDER BY region"""
    header, rows = q(sql)
    assert header == ["region", "total"]
    assert norm_rows(rows) == norm_rows(
        [["north", "110"], ["north,east", "1"], ["south", "7"], ["west", "1000"]]
    )


def test_compressed_count():
    header, rows = q("SELECT COUNT(*) AS n FROM sales")
    assert norm_rows(rows) == norm_rows([["6"]])


def test_nested_parquet_table():
    header, rows = q("SELECT k, v FROM nested.metrics ORDER BY k")
    assert header == ["k", "v"]
    assert norm_rows(rows) == norm_rows([["a", "1.5"], ["b", "2.5"], ["c", "NULL"]])


def test_out_csv_with_mixed_sources(tmp_path):
    out = tmp_path / "res.csv"
    res = run_query("SELECT id, first_name FROM users WHERE id = 1 OR id = 50 ORDER BY id",
                    data=FMT, out=out)
    assert res.returncode == 0, res.stderr
    assert read_csv(out) == [["id", "first_name"], ["1", "Rori"], ["50", "Olivia"]]


# ---------------------------------------------------------------- column mismatch


def test_same_name_different_columns_is_error():
    res = run_query("SELECT id FROM items", data=MISMATCH)
    assert res.returncode != 0


def test_same_name_compressed_vs_parquet_different_columns_is_error():
    res = run_query("SELECT a FROM things", data=MISMATCH)
    assert res.returncode != 0
