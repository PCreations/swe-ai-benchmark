"""Checkpoint 2: multiple file formats (parquet, tsv, json, jsonl) and
compressed files (gz, bz2). Files sharing a table name but differing in
suffix/compression are combined, and must have exactly the same columns."""
from pathlib import Path

from conftest import assert_rows, check, parse_csv_file, run_query

FMT = Path(__file__).resolve().parent / "formats_data"
MULTI = FMT / "multi"
COMPRESSED = FMT / "compressed"


def fails(res):
    assert res.returncode != 0, (
        f"expected failure\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )


# ---------- spec examples: users.csv + users.parquet ----------

def test_spec_group_by_over_csv_and_parquet():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    check(run_query(sql, data=MULTI), ["country", "People"], [["AR", "3"], ["FR", "1"]])


def test_spec_distinct_limit_1():
    sql = "SELECT DISTINCT car\nFROM users\nLIMIT 1"
    check(run_query(sql, data=MULTI), ["car"], [["Chevy"]], ordered=True)


def test_csv_and_parquet_rows_are_unioned():
    res = run_query("SELECT COUNT(*) AS n, SUM(id) AS s, MAX(id) AS hi FROM users", data=MULTI)
    check(res, ["n", "s", "hi"], [["17", "502", "50"]])


def test_parquet_rows_filterable_and_numeric():
    sql = "SELECT first_name FROM users WHERE id > 40 AND country = 'DE' ORDER BY id"
    check(run_query(sql, data=MULTI), ["first_name"], [["Willard"], ["Joice"]], ordered=True)


def test_parquet_null_printed_as_null():
    sql = "SELECT first_name, phone FROM users WHERE id = 48"
    check(run_query(sql, data=MULTI), ["first_name", "phone"], [["Irita", "NULL"]])


def test_null_count_across_csv_and_parquet():
    sql = "SELECT COUNT(country) AS c, COUNT(phone) AS p FROM users"
    check(run_query(sql, data=MULTI), ["c", "p"], [["16", "16"]])


def test_parquet_only_table():
    sql = "SELECT id, first_name FROM staff WHERE car = 'Mazda' ORDER BY id DESC"
    check(
        run_query(sql, data=FMT / "parquet_only"),
        ["id", "first_name"],
        [["48", "Irita"], ["44", "Brady"]],
        ordered=True,
    )


def test_multi_format_out_file(tmp_path):
    out = tmp_path / "o.csv"
    sql = "SELECT id, first_name FROM users WHERE car = 'Honda' OR car = 'Dodge' ORDER BY id"
    expected = [["19", "Darryl"], ["43", "Willard"]]
    check(run_query(sql, data=MULTI, out=out), ["id", "first_name"], expected, ordered=True)
    header, rows = parse_csv_file(out)
    assert header == ["id", "first_name"]
    assert_rows(rows, expected, ordered=True)


# ---------- JSON / JSONL / TSV ----------

def test_spec_json_select_star():
    check(
        run_query("SELECT * FROM data", data=FMT / "json"),
        ["name", "country"],
        [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]],
        ordered=True,
    )


def test_json_null_skipped_by_count():
    sql = "SELECT country, COUNT(name) AS n FROM data GROUP BY country"
    check(
        run_query(sql, data=FMT / "json"),
        ["country", "n"],
        [["AR", "1"], ["NULL", "1"]],
    )


def test_jsonl_records():
    sql = "SELECT kind, SUM(id) AS ids, COUNT(amount) AS c FROM events GROUP BY kind ORDER BY kind"
    check(
        run_query(sql, data=FMT / "jsonl"),
        ["kind", "ids", "c"],
        [["buy", "4", "1"], ["click", "4", "2"], ["view", "2", "0"]],
        ordered=True,
    )


def test_jsonl_null_printed():
    check(
        run_query("SELECT id, amount FROM events WHERE id = 2", data=FMT / "jsonl"),
        ["id", "amount"],
        [["2", "NULL"]],
    )


def test_tsv_values_with_commas_and_spaces():
    check(
        run_query("SELECT sku, label, qty FROM items ORDER BY sku", data=FMT / "tsv"),
        ["sku", "label", "qty"],
        [["a1", "red, big", "4"], ["b2", "blue small", "6"], ["c3", "green", "NULL"]],
        ordered=True,
    )


def test_tsv_numeric_aggregate():
    check(run_query("SELECT SUM(qty) AS s FROM items", data=FMT / "tsv"), ["s"], [["10"]])


# ---------- compression ----------

ALL_ORDERS = [
    ["1", "ann", "10"],
    ["2", "bob", "20"],
    ["3", "cid", "30"],
    ["4", "ann", "40"],
    ["5", "dee", "50"],
    ["6", "bob", "60"],
]


def test_compressed_and_plain_variants_unioned():
    check(
        run_query("SELECT oid, customer, total FROM orders ORDER BY oid", data=COMPRESSED),
        ["oid", "customer", "total"],
        ALL_ORDERS,
        ordered=True,
    )


def test_compressed_group_by():
    sql = "SELECT customer, SUM(total) AS t FROM orders GROUP BY customer ORDER BY customer"
    check(
        run_query(sql, data=COMPRESSED),
        ["customer", "t"],
        [["ann", "50"], ["bob", "80"], ["cid", "30"], ["dee", "50"]],
        ordered=True,
    )


def test_bz2_csv_alone():
    check(run_query("SELECT oid, msg FROM logs", data=COMPRESSED), ["oid", "msg"], [["1", "ok"]])


def test_join_across_compressed_tables():
    sql = """SELECT o.oid, o.customer, r.amount
FROM orders AS o INNER JOIN refunds AS r ON o.oid = r.oid
ORDER BY o.oid"""
    check(
        run_query(sql, data=COMPRESSED),
        ["oid", "customer", "amount"],
        [["2", "bob", "5"], ["4", "ann", "15"]],
        ordered=True,
    )


def test_compression_suffix_not_part_of_table_name():
    fails(run_query("SELECT * FROM logs_csv", data=COMPRESSED))
    fails(run_query("SELECT * FROM orders_csv", data=COMPRESSED))


def test_compressed_file_in_nested_dir(tmp_path):
    import gzip

    sub = tmp_path / "zone"
    sub.mkdir()
    (sub / "pts.tsv.gz").write_bytes(gzip.compress(b"k\tv\nx\t1\ny\t2\n", mtime=0))
    check(run_query("SELECT k FROM zone.pts WHERE v = 2", data=tmp_path), ["k"], [["y"]])


# ---------- column mismatch between same-named files ----------

def _each_file_alone_loads(src, table, tmp_path):
    import shutil

    for f in sorted(src.iterdir()):
        d = tmp_path / ("alone_" + f.name.replace(".", "_"))
        d.mkdir()
        shutil.copy(f, d / f.name)
        res = run_query(f"SELECT COUNT(*) AS n FROM {table}", data=d)
        if f.name.split(".")[0] == table:
            check(res, ["n"], [["1"]])


def test_mismatched_columns_csv_tsv_is_error(tmp_path):
    _each_file_alone_loads(FMT / "mismatch", "users", tmp_path)
    fails(run_query("SELECT id FROM users", data=FMT / "mismatch"))


def test_same_columns_different_formats_accepted(tmp_path):
    # a matching pair (same columns, different formats) must not be rejected
    import gzip

    (tmp_path / "t.csv").write_text("a,b\n1,2\n")
    (tmp_path / "t.tsv.gz").write_bytes(gzip.compress(b"a\tb\n3\t4\n", mtime=0))
    check(run_query("SELECT a, b FROM t ORDER BY a", data=tmp_path), ["a", "b"],
          [["1", "2"], ["3", "4"]], ordered=True)


def test_mismatched_columns_gz_csv_vs_parquet_is_error(tmp_path):
    _each_file_alone_loads(FMT / "mismatch_parquet", "people", tmp_path)
    fails(run_query("SELECT id FROM people", data=FMT / "mismatch_parquet"))


def test_mismatched_columns_jsonl_vs_json_gz_is_error(tmp_path):
    _each_file_alone_loads(FMT / "mismatch_json", "t", tmp_path)
    fails(run_query("SELECT a FROM t", data=FMT / "mismatch_json"))
