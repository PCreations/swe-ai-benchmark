"""Acceptance tests for checkpoint 2: multiple file formats and compression.

Supported: .csv, .tsv, .parquet, .json, .jsonl, each optionally compressed
with .gz or .bz2. Files with the same table name but different
suffixes/compressions are combined, and must have exactly the same columns.

Data fixtures (static, under data/):
  formats/          users.csv + users.parquet (spec example)
  json_example/     data.json (columnar JSON, spec example)
  mixed/            sales.{tsv, tsv.gz, csv.bz2}; events.{jsonl, jsonl.gz, json.bz2};
                    regions.json.gz; codes.csv.gz; scores.parquet;
                    deep/zone/spots.tsv.bz2
  mismatch_*/       same table name, different columns -> error
"""
from test_query_files import HERE, assert_ordered, assert_unordered, query, run, norm_rows

DATA = HERE / "data"
FORMATS = DATA / "formats"
JSON_EX = DATA / "json_example"
MIXED = DATA / "mixed"


# --------------------------------------------------------------------------- spec examples
def test_spec_csv_and_parquet_combined_group_by():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    assert_unordered(sql, ["country", "People"], [["AR", "3"], ["FR", "1"]], data=FORMATS)


def test_spec_distinct_limit_one():
    assert_ordered("SELECT DISTINCT car\nFROM users\nLIMIT 1", ["car"], [["Chevy"]], data=FORMATS)


def test_spec_json_columnar_select_star():
    assert_ordered(
        "SELECT * FROM data",
        ["name", "country"],
        [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]],
        data=JSON_EX,
    )


# --------------------------------------------------------------------------- csv + parquet union
def test_csv_and_parquet_rows_all_present():
    assert_ordered("SELECT COUNT(*) AS n FROM users", ["n"], [["17"]], data=FORMATS)


def test_parquet_rows_queryable_with_numeric_filter():
    assert_unordered(
        "SELECT first_name FROM users WHERE id >= 48",
        ["first_name"], [["Irita"], ["Juanita"], ["Olivia"]], data=FORMATS,
    )


def test_parquet_null_printed_as_null():
    assert_ordered("SELECT phone FROM users WHERE id = 48", ["phone"], [["NULL"]], data=FORMATS)


def test_csv_and_parquet_order_by_spans_both_files():
    assert_ordered(
        "SELECT id FROM users WHERE id > 30 AND id < 46 ORDER BY id DESC",
        ["id"], [["45"], ["44"], ["43"], ["33"], ["32"], ["31"]], data=FORMATS,
    )


def test_csv_and_parquet_select_star_columns():
    h, r = query("SELECT * FROM users WHERE id = 33", data=FORMATS)
    assert h == ["id", "first_name", "job", "country", "car", "phone"]
    assert norm_rows(r) == norm_rows([["33", "Osmond", "Nuclear Power Engineer", "AR", "Ford", "verykool"]])


def test_parquet_only_table():
    assert_ordered(
        "SELECT pid, score FROM scores ORDER BY pid",
        ["pid", "score"], [["1", "1.5"], ["2", "NULL"], ["3", "4"]], data=MIXED,
    )


# --------------------------------------------------------------------------- tsv / compression
def test_tsv_plain_gz_and_csv_bz2_combined():
    assert_ordered(
        "SELECT sid, region, amount FROM sales ORDER BY sid",
        ["sid", "region", "amount"],
        [["1", "north", "10.5"], ["2", "south", "NULL"], ["3", "north", "4.5"],
         ["4", "east", "7"], ["5", "south", "3"], ["6", "north", "2"]],
        data=MIXED,
    )


def test_combined_compressed_aggregates():
    assert_ordered(
        "SELECT COUNT(*) AS n, COUNT(amount) AS c, SUM(amount) AS s FROM sales",
        ["n", "c", "s"], [["6", "5", "27"]], data=MIXED,
    )


def test_compressed_group_by():
    assert_unordered(
        "SELECT region, SUM(amount) AS total FROM sales GROUP BY region",
        ["region", "total"], [["north", "17"], ["south", "3"], ["east", "7"]], data=MIXED,
    )


def test_gz_csv_only_table():
    assert_ordered("SELECT code, n FROM codes ORDER BY n", ["code", "n"], [["x", "1"], ["y", "2"]], data=MIXED)


def test_nested_bz2_tsv_table_name():
    assert_ordered(
        "SELECT spot FROM deep.zone.spots WHERE depth > 20", ["spot"], [["wreck"]], data=MIXED,
    )


# --------------------------------------------------------------------------- json / jsonl
def test_jsonl_plain_gz_and_json_bz2_combined():
    assert_ordered(
        "SELECT eid, kind, sid FROM events ORDER BY eid",
        ["eid", "kind", "sid"],
        [["100", "click", "1"], ["101", "view", "NULL"], ["102", "click", "3"],
         ["103", "buy", "5"], ["104", "view", "6"]],
        data=MIXED,
    )


def test_json_gz_columnar_with_null():
    assert_ordered(
        "SELECT region, label FROM regions ORDER BY region",
        ["region", "label"], [["east", "NULL"], ["north", "N"], ["south", "S"]], data=MIXED,
    )


def test_join_across_formats():
    sql = """SELECT e.eid, s.region, r.label
FROM events AS e INNER JOIN sales AS s ON e.sid = s.sid
INNER JOIN regions AS r ON s.region = r.region
ORDER BY e.eid"""
    assert_ordered(
        sql, ["eid", "region", "label"],
        [["100", "north", "N"], ["102", "north", "N"], ["103", "south", "S"], ["104", "north", "N"]],
        data=MIXED,
    )


def test_where_like_on_jsonl():
    assert_unordered("SELECT eid FROM events WHERE kind LIKE 'cl%'", ["eid"], [["100"], ["102"]], data=MIXED)


def test_out_file_from_compressed_source(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT sid, region FROM sales WHERE sid >= 5 ORDER BY sid", data=MIXED, out=out)
    assert res.returncode == 0, res.stderr
    assert out.read_text().splitlines() == ["sid,region", "5,south", "6,north"]


# --------------------------------------------------------------------------- column mismatch
def test_mismatched_column_names_csv_vs_jsonl_is_error():
    assert run("SELECT id FROM things", data=DATA / "mismatch_name").returncode != 0


def test_mismatched_extra_column_csv_vs_tsv_gz_is_error():
    assert run("SELECT id FROM things", data=DATA / "mismatch_extra").returncode != 0


def test_mismatched_columns_csv_vs_parquet_is_error():
    assert run("SELECT id FROM things", data=DATA / "mismatch_parquet").returncode != 0
