"""Checkpoint 2: Parquet / TSV / JSON / JSONL inputs, gz & bz2 compression,
and tables split across several files with the same name."""
from conftest import HERE, norm, norm_rows, query_ok, read_csv, run_query

FMT = HERE / "data_formats"
MISMATCH = HERE / "data_mismatch"
MISMATCH_ORDER = HERE / "data_mismatch2"


def q(sql, **kw):
    return query_ok(sql, data=FMT, **kw)


# ---------- spec examples: users.csv + users.parquet ----------

def test_spec_group_by_across_csv_and_parquet():
    header, rows = q(
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert sorted(norm_rows(rows)) == [("AR", 3), ("FR", 1)]


def test_spec_distinct_limit_one():
    header, rows = q("SELECT DISTINCT car\nFROM users\nLIMIT 1")
    assert header == ["car"]
    assert len(rows) == 1
    assert rows[0][0] in {"Chevy", "Ferarri", "Ford", "Toyota", "Dodge", "Honda", "Mazda"}


def test_union_of_csv_and_parquet_rows():
    _, rows = q("SELECT COUNT(*) AS n, MIN(id) AS lo, MAX(id) AS hi, SUM(id) AS s FROM users")
    assert norm_rows(rows) == [(17, 1, 50, 502)]


def test_parquet_rows_selectable_and_numeric_compare():
    _, rows = q("SELECT id, first_name FROM users WHERE id > 45 ORDER BY id")
    assert norm_rows(rows) == [(46, "Joice"), (47, "Wilden"), (48, "Irita"), (49, "Juanita"), (50, "Olivia")]


def test_parquet_null_printed_as_null():
    _, rows = q("SELECT first_name, phone FROM users WHERE id = 48")
    assert rows == [["Irita", "NULL"]]
    _, rows = q("SELECT first_name FROM users WHERE phone IS NULL")
    assert rows == [["Irita"]]


def test_distinct_across_files_sorted():
    _, rows = q("SELECT DISTINCT car FROM users ORDER BY car")
    assert rows == [[c] for c in ["Chevy", "Dodge", "Ferarri", "Ford", "Honda", "Mazda", "Toyota"]]


def test_join_csv_parquet_table_with_tsv_table():
    _, rows = q(
        "SELECT u.first_name, s.sides FROM users AS u INNER JOIN shapes AS s "
        "ON u.id = s.sides ORDER BY u.id"
    )
    assert norm_rows(rows) == [("Sheilah", 3), ("Teodor", 4)]


def test_output_file_with_parquet_source(tmp_out):
    header, rows = q("SELECT id, phone FROM users WHERE id >= 47 ORDER BY id", out=tmp_out)
    h, r = read_csv(tmp_out)
    assert h == ["id", "phone"]
    assert [norm(x[0]) for x in r] == [47, 48, 49, 50]
    assert r[0][1] == "Motorola" and r[2][1] == "Maxon"


# ---------- standalone parquet ----------

def test_parquet_floats_and_nulls():
    header, rows = q("SELECT sku, price, qty FROM stock ORDER BY sku")
    assert header == ["sku", "price", "qty"]
    assert norm_rows(rows) == [("a", 1.5, 2), ("b", "NULL", 5), ("c", 10.25, "NULL"), ("d", 3, 1)]


def test_parquet_aggregates():
    _, rows = q("SELECT SUM(price) AS p, COUNT(qty) AS c, MAX(qty) AS m FROM stock")
    assert norm_rows(rows) == [(14.75, 3, 5)]


# ---------- JSON ----------

def test_spec_json_column_oriented():
    header, rows = q("SELECT * FROM data")
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


def test_json_where_is_null():
    _, rows = q("SELECT name FROM data WHERE country IS NULL")
    assert rows == [["B"]]
    _, rows = q("SELECT COUNT(*) AS n FROM data WHERE country = 'AR'")
    assert norm_rows(rows) == [(2,)]


def test_jsonl_records():
    header, rows = q("SELECT ev, user, ms FROM events ORDER BY ms")
    assert header == ["ev", "user", "ms"]
    non_null = [r for r in rows if r[2] != "NULL"]
    assert norm_rows(non_null) == [("login", 2, 80), ("login", 1, 120)]
    assert len(rows) == 3
    assert ["logout", "1", "NULL"] in rows


def test_jsonl_group_by():
    _, rows = q("SELECT ev, COUNT(*) AS n FROM events GROUP BY ev ORDER BY ev")
    assert norm_rows(rows) == [("login", 2), ("logout", 1)]


# ---------- TSV ----------

def test_tsv_basic_and_comma_in_value():
    header, rows = q("SELECT city, population, note FROM cities ORDER BY population DESC")
    assert header == ["city", "population", "note"]
    assert norm_rows(rows) == [
        ("Paris", 2100000, "capital, France"),
        ("Lyon", 513000, "NULL"),
        ("Nice", 342000, "coast"),
    ]


def test_tsv_numeric_filter():
    _, rows = q("SELECT city FROM cities WHERE population < 600000 ORDER BY city")
    assert rows == [["Lyon"], ["Nice"]]


# ---------- compression ----------

def test_gz_csv():
    header, rows = q("SELECT color, hex FROM colors ORDER BY color")
    assert header == ["color", "hex"]
    assert rows == [["blue", "#0000ff"], ["green", "#00ff00"], ["red", "#ff0000"]]


def test_bz2_tsv():
    _, rows = q("SELECT shape FROM shapes WHERE sides > 3 ORDER BY sides")
    assert rows == [["square"], ["hexagon"]]


def test_gz_jsonl():
    _, rows = q("SELECT pet, legs FROM pets ORDER BY legs")
    assert norm_rows(rows) == [("bird", 2), ("cat", 4)]


def test_bz2_json():
    _, rows = q("SELECT fruit, kg FROM fruit ORDER BY kg DESC")
    assert norm_rows(rows) == [("kiwi", 7), ("apple", 3)]


def test_compressed_in_subdir_with_dotted_name():
    _, rows = q(
        "SELECT k, SUM(v) AS t FROM nested.metrics_2024 GROUP BY k ORDER BY k"
    )
    assert norm_rows(rows) == [("x", 6), ("y", 2)]


# ---------- one table across many formats/compressions ----------

def test_table_split_across_formats():
    header, rows = q("SELECT oid, item, qty FROM orders ORDER BY oid")
    assert header == ["oid", "item", "qty"]
    assert norm_rows(rows) == [
        (1, "pen", 3), (2, "ink", 10), (3, "pad", 7),
        (4, "pen", 20), (5, "clip", 1), (6, "ink", 2),
    ]


def test_table_split_across_formats_aggregate():
    _, rows = q("SELECT item, SUM(qty) AS total FROM orders GROUP BY item ORDER BY total DESC")
    assert norm_rows(rows) == [("pen", 23), ("ink", 12), ("pad", 7), ("clip", 1)]


def test_table_split_star_columns():
    header, rows = q("SELECT * FROM orders WHERE qty >= 10 ORDER BY oid")
    assert header == ["oid", "item", "qty"]
    assert norm_rows(rows) == [(2, "ink", 10), (4, "pen", 20)]


# ---------- column mismatch between same-named files ----------

def test_mismatched_columns_is_error():
    res = run_query("SELECT * FROM things", data=MISMATCH)
    assert res.returncode != 0
    assert "| a" not in res.stdout


def test_mismatched_column_order_is_error():
    res = run_query("SELECT a FROM things", data=MISMATCH_ORDER)
    assert res.returncode != 0
