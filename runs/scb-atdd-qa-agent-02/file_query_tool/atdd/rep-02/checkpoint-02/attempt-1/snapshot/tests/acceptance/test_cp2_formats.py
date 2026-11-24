"""Checkpoint 2: Parquet / TSV / JSON / JSONL inputs, gz/bz2 compression,
and same-name tables split across formats (columns must match exactly).

Fixtures are committed binary/text files; see make_format_fixtures.py.
"""
from test_query_files import HERE, ok, rows_of, run

FMT = HERE / "data_formats"

ALL_IDS = [1, 2, 3, 4, 5, 19, 31, 32, 33, 43, 44, 45, 46, 47, 48, 49, 50]


# ------------------------------------------------- csv + parquet same table

def test_spec_group_by_across_csv_and_parquet():
    sql = (
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    header, rows = ok(run(sql, data=FMT))
    assert header == ["country", "People"]
    assert sorted(rows) == rows_of(("AR", 3), ("FR", 1))


def test_spec_distinct_limit_one():
    header, rows = ok(run("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=FMT))
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_union_of_csv_and_parquet_rows_all_present():
    header, rows = ok(run("SELECT id FROM users ORDER BY id", data=FMT))
    assert header == ["id"]
    assert rows == rows_of(*[(i,) for i in ALL_IDS])


def test_count_star_across_csv_and_parquet():
    header, rows = ok(run("SELECT COUNT(*) AS c FROM users", data=FMT))
    assert rows == [["17"]]


def test_parquet_rows_select_star_column_order():
    header, rows = ok(run("SELECT * FROM users WHERE id = 45", data=FMT))
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert rows == [["45", "Cristabel", "Web Designer II", "CH", "Ferarri", "Samsung"]]


def test_parquet_integer_column_numeric_comparison():
    header, rows = ok(run(
        "SELECT id, first_name FROM users WHERE id > 45 AND id <= 47 ORDER BY id",
        data=FMT,
    ))
    assert rows == rows_of((46, "Joice"), (47, "Wilden"))


def test_parquet_null_printed_as_null():
    header, rows = ok(run("SELECT first_name, phone FROM users WHERE id = 48", data=FMT))
    assert rows == [["Irita", "NULL"]]


def test_null_from_csv_part_still_null():
    header, rows = ok(run("SELECT first_name, country FROM users WHERE id = 4", data=FMT))
    assert rows == [["Teodor", "NULL"]]


def test_group_by_count_spanning_both_files():
    sql = (
        "SELECT car, COUNT(*) AS n FROM users GROUP BY car "
        "ORDER BY COUNT(*) DESC, car ASC"
    )
    header, rows = ok(run(sql, data=FMT))
    assert rows == rows_of(
        ("Ferarri", 5), ("Ford", 4), ("Chevy", 2), ("Mazda", 2),
        ("Toyota", 2), ("Dodge", 1), ("Honda", 1),
    )


# ---------------------------------------------------------------- JSON

def test_spec_json_column_oriented_select_star():
    header, rows = ok(run("SELECT * FROM data", data=FMT))
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


def test_json_where_on_column():
    header, rows = ok(run("SELECT name FROM data WHERE country = 'AR'", data=FMT))
    assert header == ["name"]
    assert rows == [["A"], ["NULL"]]


def test_jsonl_select_and_null():
    header, rows = ok(run("SELECT id, kind, value FROM events ORDER BY id", data=FMT))
    assert header == ["id", "kind", "value"]
    assert rows == rows_of(
        (1, "click", 3.5), (2, "view", "NULL"), (3, "click", 1.5),
        (4, "buy", 10), (5, "view", 2),
    )


def test_jsonl_aggregate_numeric():
    header, rows = ok(run(
        "SELECT kind, SUM(value) AS total, COUNT(value) AS n FROM events "
        "GROUP BY kind ORDER BY kind",
        data=FMT,
    ))
    assert header == ["kind", "total", "n"]
    assert rows == rows_of(("buy", 10, 1), ("click", 5, 2), ("view", 2, 1))


def test_gzip_json():
    header, rows = ok(run("SELECT color, hex FROM colors ORDER BY color", data=FMT))
    assert header == ["color", "hex"]
    assert rows == [["blue", "#00f"], ["red", "#f00"]]


# ---------------------------------------------------------------- TSV

def test_nested_tsv_table_name_and_values():
    header, rows = ok(run(
        "SELECT order_id, amount, note FROM shop.orders ORDER BY order_id", data=FMT
    ))
    assert header == ["order_id", "amount", "note"]
    assert rows == rows_of(
        (100, 9.5, "first order"), (101, 20, "NULL"),
        (102, 7.25, "gift wrap"), (103, 12, "express, fragile"),
    )


def test_join_tsv_with_csv_parquet_table():
    sql = (
        "SELECT u.first_name, SUM(o.amount) AS spent FROM shop.orders AS o "
        "INNER JOIN users AS u ON o.user_id = u.id "
        "GROUP BY u.first_name ORDER BY u.first_name"
    )
    header, rows = ok(run(sql, data=FMT))
    assert header == ["first_name", "spent"]
    assert rows == rows_of(("Brady", 12), ("Osmond", 7.25), ("Rori", 29.5))


# -------------------------------------------------------- compression

def test_table_split_across_gz_tsv_and_bz2_jsonl():
    header, rows = ok(run(
        "SELECT host, SUM(cpu) AS total FROM metrics GROUP BY host ORDER BY host",
        data=FMT,
    ))
    assert header == ["host", "total"]
    assert rows == rows_of(("a", 50), ("b", 20), ("c", 30))


def test_bz2_csv_dotted_name_in_subdir():
    header, rows = ok(run(
        "SELECT region, SUM(amount) AS total FROM archive.q1_2024 "
        "GROUP BY region ORDER BY region",
        data=FMT,
    ))
    assert header == ["region", "total"]
    assert rows == rows_of(("north", 17), ("south", 25))


# ------------------------------------------------- column mismatch errors

def test_mismatch_csv_vs_parquet_missing_column_is_error():
    res = run("SELECT id FROM users", data=HERE / "data_mismatch_parquet")
    assert res.returncode != 0


def test_mismatch_csv_vs_gz_tsv_extra_column_is_error():
    res = run("SELECT id FROM users", data=HERE / "data_mismatch_tsv_gz")
    assert res.returncode != 0


def test_mismatch_json_vs_jsonl_renamed_column_is_error():
    res = run("SELECT name FROM data", data=HERE / "data_mismatch_jsonl")
    assert res.returncode != 0


# ---------------------------------------------------- regressions

def test_txt_still_not_a_table_with_new_formats():
    assert run("SELECT * FROM notes").returncode != 0


def test_original_csv_data_dir_unchanged():
    header, rows = ok(run("SELECT COUNT(*) AS c FROM users"))
    assert rows == [["17"]]
