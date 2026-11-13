"""Acceptance tests: Parquet / TSV / JSON / JSONL inputs and gz / bz2 compression."""
import csv
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
FMT = HERE / "data_formats"
MISMATCH = HERE / "data_mismatch"
USERS_CSV = HERE / "data" / "users.csv"
TIMEOUT = 50


def run(sql, data=FMT, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_md(stdout):
    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    header = _cells(lines[0])
    sep = _cells(lines[1])
    assert all(c and set(c) <= set("-:") for c in sep), f"bad separator:\n{stdout}"
    rows = [_cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"ragged row {r} vs {header}"
    return header, rows


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def users():
    with open(USERS_CSV, newline="") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


ALL_IDS = sorted(int(r[0]) for r in users()[1])


# ------------------------------------------------------------- spec examples


def test_spec_csv_plus_parquet_group_by():
    header, rows = query(
        "SELECT country, COUNT(*) as \"People\"\nFROM users\n"
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert sorted(rows) == [["AR", "3"], ["FR", "1"]]


def test_spec_distinct_limit():
    header, rows = query("SELECT DISTINCT car\nFROM users\nLIMIT 1")
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_spec_json_columnar_select_star():
    header, rows = query("SELECT * FROM data")
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


# ------------------------------------------------------------- csv + parquet union


def test_csv_and_parquet_rows_are_combined():
    _, rows = query("SELECT COUNT(*) AS n FROM users")
    assert rows == [["17"]]
    _, rows = query("SELECT id FROM users ORDER BY id")
    assert [int(r[0]) for r in rows] == ALL_IDS


def test_union_numeric_filter_spans_both_files():
    _, rows = query("SELECT id, first_name FROM users WHERE id >= 31 AND id <= 43 ORDER BY id")
    assert rows == [["31", "Othilia"], ["32", "Gaylene"], ["33", "Osmond"], ["43", "Willard"]]


def test_union_aggregates():
    _, rows = query("SELECT MIN(id) AS lo, MAX(id) AS hi, SUM(id) AS s FROM users")
    assert rows == [["1", "50", str(sum(ALL_IDS))]]


# ------------------------------------------------------------- parquet


def test_parquet_only_table():
    header, rows = query("SELECT id, first_name, car FROM only_parquet WHERE id = 3")
    assert header == ["id", "first_name", "car"]
    assert rows == [["3", "Sheilah", "Ford"]]


def test_parquet_select_star_header_order():
    header, rows = query("SELECT * FROM only_parquet WHERE id = 1")
    assert header == users()[0]
    assert rows == [users()[1][0]]


def test_parquet_integer_ordering_is_numeric():
    _, rows = query("SELECT id FROM only_parquet WHERE id < 20 ORDER BY id DESC")
    assert rows == [["19"], ["5"], ["4"], ["3"], ["2"], ["1"]]


def test_parquet_nulls_printed_as_null():
    _, rows = query("SELECT phone FROM only_parquet WHERE id = 48")
    assert rows == [["NULL"]]
    _, rows = query("SELECT country FROM only_parquet WHERE id = 4")
    assert rows == [["NULL"]]


def test_parquet_group_by_having():
    _, rows = query(
        "SELECT car, COUNT(*) AS n FROM only_parquet GROUP BY car "
        "HAVING COUNT(*) >= 4 ORDER BY car"
    )
    assert rows == [["Ferarri", "5"], ["Ford", "4"]]


def test_parquet_out_csv(tmp_path):
    out = tmp_path / "o.csv"
    query("SELECT id, first_name FROM only_parquet WHERE id <= 2 ORDER BY id", out=out)
    with open(out, newline="") as f:
        assert list(csv.reader(f)) == [["id", "first_name"], ["1", "Rori"], ["2", "Darin"]]


# ------------------------------------------------------------- tsv


def test_tsv_table():
    _, rows = query("SELECT COUNT(*) AS n FROM people")
    assert rows == [["17"]]
    _, rows = query("SELECT job, country FROM people WHERE id = 3")
    assert rows == [["VP Accounting", "CH"]]


def test_tsv_like_and_numeric():
    _, rows = query(
        "SELECT id FROM people WHERE job LIKE '%Engineer%' AND id > 30 ORDER BY id"
    )
    assert rows == [["31"], ["33"], ["46"]]


# ------------------------------------------------------------- compression


def test_gzip_csv():
    _, rows = query("SELECT COUNT(*) AS n FROM gz_people")
    assert rows == [["17"]]
    _, rows = query("SELECT first_name FROM gz_people WHERE id = 50")
    assert rows == [["Olivia"]]


def test_bz2_tsv():
    _, rows = query("SELECT COUNT(*) AS n FROM bz_people")
    assert rows == [["17"]]
    _, rows = query("SELECT job FROM bz_people WHERE id = 45")
    assert rows == [["Web Designer II"]]


def test_gzip_jsonl():
    header, rows = query("SELECT k, v FROM zipped WHERE k = 6")
    assert header == ["k", "v"]
    assert rows == [["6", "six"]]


def test_bz2_json_columnar():
    _, rows = query("SELECT v FROM zipped_cols ORDER BY k DESC")
    assert rows == [["two"], ["one"]]


def test_compressed_copy_in_fresh_dir(tmp_path):
    import gzip

    d = tmp_path / "d"
    d.mkdir()
    with open(USERS_CSV, "rb") as src, gzip.open(d / "u.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    _, rows = query("SELECT COUNT(*) AS n FROM u WHERE country = 'AR'", data=d)
    assert rows == [["11"]]


# ------------------------------------------------------------- jsonl


def test_jsonl_records():
    header, rows = query("SELECT * FROM items ORDER BY sku")
    assert header == ["sku", "label", "qty"]
    assert rows == [["1", "pen", "10"], ["2", "ink", "NULL"], ["3", "NULL", "7"]]


def test_jsonl_aggregates_skip_null():
    _, rows = query("SELECT SUM(qty) AS s, COUNT(qty) AS c, COUNT(*) AS n FROM items")
    assert rows == [["17", "2", "3"]]


# ------------------------------------------------------------- mixed formats


def test_nested_table_from_all_formats():
    _, rows = query("SELECT COUNT(*) AS n FROM nested.mix")
    assert rows == [["17"]]
    _, rows = query("SELECT id FROM nested.mix ORDER BY id")
    assert [int(r[0]) for r in rows] == ALL_IDS


def test_nested_mix_values_and_nulls():
    _, rows = query("SELECT first_name, country, phone FROM nested.mix WHERE id = 4 OR id = 48 ORDER BY id")
    assert rows == [["Teodor", "NULL", "TCL"], ["Irita", "AR", "NULL"]]


def test_join_across_formats():
    _, rows = query(
        "SELECT p.first_name, m.car FROM only_parquet AS p "
        "INNER JOIN nested.mix AS m ON p.id = m.id WHERE p.id > 46 ORDER BY p.id"
    )
    assert rows == [
        ["Wilden", "Ford"],
        ["Irita", "Mazda"],
        ["Juanita", "Chevy"],
        ["Olivia", "Ferarri"],
    ]


# ------------------------------------------------------------- column mismatch


def test_mismatch_extra_column_is_error():
    res = run("SELECT a FROM t", data=MISMATCH / "extra_col")
    assert res.returncode != 0


def test_mismatch_renamed_column_is_error():
    res = run("SELECT a FROM t", data=MISMATCH / "renamed_col")
    assert res.returncode != 0
