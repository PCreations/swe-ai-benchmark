"""Checkpoint 2: multiple input formats (Parquet, TSV, JSON, JSONL) and
gz/bz2 compressed files. Files sharing a table name but differing in
suffix/compression are combined, and must have exactly the same columns.

Parquet fixtures are pre-generated binary files in data_formats/; every other
fixture is produced at test time with the standard library only.
"""
import bz2
import gzip
import json
import shutil
from collections import Counter
from pathlib import Path

from conftest import norm_rows, parse_markdown, read_csv, run_query

FMT = Path(__file__).resolve().parent / "data_formats"
SPLIT = FMT / "split"  # users.csv (ids 1..32) + users.parquet (ids 33..50)
PQ = FMT / "pq"  # stock.parquet


def ok(sql, **kw):
    res = run_query(sql, **kw)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def fails(sql, **kw):
    res = run_query(sql, **kw)
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
    return res


def same_multiset(a, b):
    return Counter(norm_rows(a)) == Counter(norm_rows(b))


def write(path, text, comp=None):
    data = text.encode("utf-8")
    if comp == "gz":
        data = gzip.compress(data, mtime=0)
    elif comp == "bz2":
        data = bz2.compress(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


PEOPLE_COLS = ["pid", "name", "city", "age"]
PEOPLE = [
    [1, "Ana", "Lima", 34],
    [2, "Ben", None, 19],
    [3, "Caro", "Quito", 51],
    [4, "Dan", "Lima", 27],
]


def tsv_text(cols, rows):
    out = ["\t".join(cols)]
    for r in rows:
        out.append("\t".join("" if v is None else str(v) for v in r))
    return "\n".join(out) + "\n"


def csv_text(cols, rows):
    out = [",".join(cols)]
    for r in rows:
        out.append(",".join("" if v is None else str(v) for v in r))
    return "\n".join(out) + "\n"


def jsonl_text(cols, rows):
    return "".join(json.dumps(dict(zip(cols, r))) + "\n" for r in rows)


def json_columns_text(cols, rows):
    return json.dumps({c: [r[i] for r in rows] for i, c in enumerate(cols)}, indent=4)


def json_records_text(cols, rows):
    return json.dumps([dict(zip(cols, r)) for r in rows], indent=2)


def expected_people(rows=PEOPLE):
    return [[str(v) if v is not None else "NULL" for v in r] for r in rows]


# ------------------------------------------------------------ spec examples

def test_spec_csv_and_parquet_group_by():
    header, rows = ok(
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country",
        data=SPLIT,
    )
    assert header == ["country", "People"]
    assert same_multiset(rows, [["AR", "3"], ["FR", "1"]])


def test_spec_distinct_limit_one():
    header, rows = ok("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=SPLIT)
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_spec_json_columns_with_nulls(tmp_path):
    write(
        tmp_path / "data.json",
        '{\n    "name":["A","B",null],\n    "country":["AR",null,"AR"]\n}\n',
    )
    header, rows = ok("SELECT * FROM data", data=tmp_path)
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


# ------------------------------------------------------------ csv + parquet union

def test_csv_and_parquet_rows_are_combined():
    header, rows = ok("SELECT id, first_name FROM users ORDER BY id", data=SPLIT)
    assert header == ["id", "first_name"]
    assert [r[0] for r in rows] == [
        "1", "2", "3", "4", "5", "19", "31", "32",
        "33", "43", "44", "45", "46", "47", "48", "49", "50",
    ]


def test_csv_and_parquet_numeric_filter_and_null():
    header, rows = ok(
        "SELECT id, phone FROM users WHERE id > 46 ORDER BY id DESC", data=SPLIT
    )
    assert header == ["id", "phone"]
    assert rows == [
        ["50", "Samsung"],
        ["49", "Maxon"],
        ["48", "NULL"],
        ["47", "Motorola"],
    ]


def test_csv_and_parquet_full_group_by_count():
    _, rows = ok("SELECT country, COUNT(*) AS n FROM users GROUP BY country", data=SPLIT)
    assert same_multiset(
        rows,
        [["NULL", "1"], ["AR", "11"], ["CH", "2"], ["DE", "2"], ["FR", "1"]],
    )


# ------------------------------------------------------------ parquet alone

def test_parquet_only_select_star():
    header, rows = ok("SELECT * FROM pq.stock", data=FMT)
    assert header == ["item", "qty", "price"]
    assert norm_rows(rows) == norm_rows(
        [["pen", "3", "1.5"], ["ink", "10", "0.25"], ["NULL", "7", "2"], ["cap", "NULL", "4.75"]]
    )


def test_parquet_numeric_aggregates():
    header, rows = ok(
        "SELECT SUM(qty) AS q, COUNT(qty) AS c, MAX(price) AS hi FROM stock",
        data=PQ,
    )
    assert header == ["q", "c", "hi"]
    assert norm_rows(rows) == norm_rows([["20", "3", "4.75"]])


def test_parquet_join_with_tsv(tmp_path):
    shutil.copy(PQ / "stock.parquet", tmp_path / "stock.parquet")
    write(tmp_path / "makers.tsv", "item\tmaker\npen\tAcme\nink\tInko\nglue\tStik\n")
    header, rows = ok(
        "SELECT s.item, m.maker, s.qty FROM stock AS s INNER JOIN makers AS m "
        "ON s.item = m.item ORDER BY s.qty",
        data=tmp_path,
    )
    assert header == ["item", "maker", "qty"]
    assert rows == [["pen", "Acme", "3"], ["ink", "Inko", "10"]]


# ------------------------------------------------------------ TSV

def test_tsv_basic(tmp_path):
    write(tmp_path / "people.tsv", tsv_text(PEOPLE_COLS, PEOPLE))
    header, rows = ok("SELECT * FROM people ORDER BY pid", data=tmp_path)
    assert header == PEOPLE_COLS
    assert rows == expected_people()


def test_tsv_values_with_commas_and_spaces(tmp_path):
    write(
        tmp_path / "notes.tsv",
        "k\ttext\n1\thello, world\n2\tVP Accounting, II\n",
    )
    header, rows = ok("SELECT text FROM notes WHERE k = 2", data=tmp_path)
    assert header == ["text"]
    assert rows == [["VP Accounting, II"]]


def test_tsv_numeric_comparison(tmp_path):
    write(tmp_path / "people.tsv", tsv_text(PEOPLE_COLS, PEOPLE))
    _, rows = ok("SELECT name FROM people WHERE age >= 27 ORDER BY age DESC", data=tmp_path)
    assert rows == [["Caro"], ["Ana"], ["Dan"]]


# ------------------------------------------------------------ JSON / JSONL

def test_json_records_list(tmp_path):
    write(tmp_path / "people.json", json_records_text(PEOPLE_COLS, PEOPLE))
    header, rows = ok("SELECT * FROM people ORDER BY pid", data=tmp_path)
    assert header == PEOPLE_COLS
    assert rows == expected_people()


def test_json_columns_numeric_where(tmp_path):
    write(tmp_path / "people.json", json_columns_text(PEOPLE_COLS, PEOPLE))
    header, rows = ok(
        "SELECT name, age FROM people WHERE age < 30 ORDER BY age", data=tmp_path
    )
    assert header == ["name", "age"]
    assert rows == [["Ben", "19"], ["Dan", "27"]]


def test_jsonl_basic_and_null(tmp_path):
    write(tmp_path / "people.jsonl", jsonl_text(PEOPLE_COLS, PEOPLE))
    header, rows = ok("SELECT name, city FROM people ORDER BY pid", data=tmp_path)
    assert header == ["name", "city"]
    assert rows == [["Ana", "Lima"], ["Ben", "NULL"], ["Caro", "Quito"], ["Dan", "Lima"]]


def test_jsonl_group_by_sum(tmp_path):
    write(tmp_path / "people.jsonl", jsonl_text(PEOPLE_COLS, PEOPLE))
    _, rows = ok(
        "SELECT city, SUM(age) AS total FROM people GROUP BY city", data=tmp_path
    )
    assert same_multiset(rows, [["Lima", "61"], ["Quito", "51"], ["NULL", "19"]])


def test_jsonl_float_values(tmp_path):
    write(
        tmp_path / "m.jsonl",
        '{"k": "a", "v": 1.25}\n{"k": "b", "v": 2.5}\n{"k": "c", "v": 0.75}\n',
    )
    _, rows = ok("SELECT SUM(v) AS s FROM m", data=tmp_path)
    assert norm_rows(rows) == norm_rows([["4.5"]])


# ------------------------------------------------------------ compression

def _compressed_cases():
    return [
        ("people.csv.gz", csv_text, "gz"),
        ("people.csv.bz2", csv_text, "bz2"),
        ("people.tsv.gz", tsv_text, "gz"),
        ("people.tsv.bz2", tsv_text, "bz2"),
        ("people.jsonl.gz", jsonl_text, "gz"),
        ("people.jsonl.bz2", jsonl_text, "bz2"),
        ("people.json.gz", json_records_text, "gz"),
        ("people.json.bz2", json_columns_text, "bz2"),
    ]


def test_compressed_text_formats(tmp_path):
    for fname, gen, comp in _compressed_cases():
        d = tmp_path / fname.replace(".", "_")
        write(d / fname, gen(PEOPLE_COLS, PEOPLE), comp)
        header, rows = ok("SELECT * FROM people ORDER BY pid", data=d)
        assert header == PEOPLE_COLS, fname
        assert rows == expected_people(), fname


def test_compressed_parquet(tmp_path):
    raw = (PQ / "stock.parquet").read_bytes()
    for comp, fn in (("gz", lambda b: gzip.compress(b, mtime=0)), ("bz2", bz2.compress)):
        d = tmp_path / comp
        d.mkdir()
        (d / f"stock.parquet.{comp}").write_bytes(fn(raw))
        header, rows = ok("SELECT item, qty FROM stock WHERE qty > 5 ORDER BY qty", data=d)
        assert header == ["item", "qty"], comp
        assert rows == [["NULL", "7"], ["ink", "10"]], comp


def test_compressed_in_nested_directory(tmp_path):
    write(tmp_path / "zone" / "people.tsv.bz2", tsv_text(PEOPLE_COLS, PEOPLE), "bz2")
    header, rows = ok("SELECT name FROM zone.people WHERE pid = 3", data=tmp_path)
    assert header == ["name"]
    assert rows == [["Caro"]]


# ------------------------------------------------------------ same name, many files

def test_same_table_across_formats_and_compressions(tmp_path):
    write(tmp_path / "people.csv", csv_text(PEOPLE_COLS, PEOPLE[:1]))
    write(tmp_path / "people.tsv.gz", tsv_text(PEOPLE_COLS, PEOPLE[1:2]), "gz")
    write(tmp_path / "people.jsonl.bz2", jsonl_text(PEOPLE_COLS, PEOPLE[2:3]), "bz2")
    write(tmp_path / "people.json", json_records_text(PEOPLE_COLS, PEOPLE[3:]))
    header, rows = ok("SELECT * FROM people ORDER BY pid", data=tmp_path)
    assert header == PEOPLE_COLS
    assert rows == expected_people()


def test_same_table_combined_counts(tmp_path):
    write(tmp_path / "people.csv", csv_text(PEOPLE_COLS, PEOPLE[:2]))
    write(tmp_path / "people.csv.gz", csv_text(PEOPLE_COLS, PEOPLE[2:]), "gz")
    _, rows = ok("SELECT COUNT(*) AS n, SUM(age) AS a FROM people", data=tmp_path)
    assert norm_rows(rows) == norm_rows([["4", "131"]])


def test_mismatched_columns_rejected(tmp_path):
    write(tmp_path / "people.csv", csv_text(PEOPLE_COLS, PEOPLE[:2]))
    # control: a TSV with identical columns is accepted and combined
    other = tmp_path / "other"
    write(other / "people.csv", csv_text(PEOPLE_COLS, PEOPLE[:2]))
    write(other / "people.tsv", tsv_text(PEOPLE_COLS, PEOPLE[2:]))
    _, rows = ok("SELECT COUNT(*) AS n FROM people", data=other)
    assert norm_rows(rows) == norm_rows([["4"]])
    write(
        tmp_path / "people.tsv",
        tsv_text(["pid", "name", "town", "age"], PEOPLE[2:]),
    )
    fails("SELECT pid FROM people", data=tmp_path)


def test_extra_column_rejected(tmp_path):
    write(tmp_path / "people.jsonl", jsonl_text(PEOPLE_COLS, PEOPLE[:2]))
    # control: the JSONL file on its own is a valid table
    _, rows = ok("SELECT name FROM people ORDER BY pid", data=tmp_path)
    assert rows == [["Ana"], ["Ben"]]
    write(
        tmp_path / "people.csv.gz",
        csv_text(PEOPLE_COLS + ["extra"], [r + ["x"] for r in PEOPLE[2:]]),
        "gz",
    )
    fails("SELECT name FROM people", data=tmp_path)


def test_missing_column_rejected_with_parquet(tmp_path):
    shutil.copy(PQ / "stock.parquet", tmp_path / "stock.parquet")
    # control: the parquet file on its own is a valid table
    _, rows = ok("SELECT COUNT(*) AS n FROM stock", data=tmp_path)
    assert norm_rows(rows) == norm_rows([["4"]])
    write(tmp_path / "stock.csv", "item,qty\nbolt,1\n")
    fails("SELECT item FROM stock", data=tmp_path)


def test_out_csv_from_compressed_json(tmp_path):
    d = tmp_path / "d"
    write(d / "people.json.gz", json_records_text(PEOPLE_COLS, PEOPLE), "gz")
    out = tmp_path / "o.csv"
    header, rows = ok("SELECT name, age FROM people ORDER BY age", data=d, out=out)
    assert rows == [["Ben", "19"], ["Dan", "27"], ["Ana", "34"], ["Caro", "51"]]
    h, r = read_csv(out)
    assert h == ["name", "age"]
    assert r == [["Ben", "19"], ["Dan", "27"], ["Ana", "34"], ["Caro", "51"]]
