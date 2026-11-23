"""Acceptance tests for Part 3: multiple inputs, formats, nulls, bad records."""
import gzip
import json
import re
import shutil
import subprocess
import sys

from _mtl_version import versioned
from pathlib import Path

import pytest

approx = pytest.approx

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"
DATA = Path(__file__).resolve().parent / "data"

HEADER = "timestamp,location,item,price,quantity,unit,category\n"
ROWS_A = (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n"
)
ROWS_B = (
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"
    "2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit\n"
    "2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy\n"
)
# Same 5 rows as the committed sales_utc.parquet fixture.

SCHEMA = """schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

schema WideSale extends BaseSale {
  revenue: float = price * quantity
}
"""

SIMPLE = SCHEMA + """
pipeline P using WideSale {
  aggregate count(*) as n, count(price) as np, sum(revenue) as rev,
            sum(price) as sp, average(price) as ap
}
"""

GROUPED = SCHEMA + """
pipeline P using WideSale {
  window(1h)
  group_by(['location', 'category'])
  aggregate sum(revenue) as total_rev,
            average(price) as avg_price,
            count(*) as n,
            count(price) as nonnull_price
}
"""

MIXED_INGEST = SCHEMA + """
pipeline MixedIngest using WideSale {
  params {
    min_price: float = 0.0
  }

  calc ok = price >= param("min_price") : bool @stage(pre)
  filter(ok)

  window(1h)
  group_by(['location', 'category'])
  aggregate sum(revenue) as total_rev,
            average(price) as avg_price,
            count(*) as n,
            count(price) as nonnull_price
}
"""


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def mtl(tmp_path):
    def _run(inputs, dsl, args=()):
        dsl_path = tmp_path / "prog.mtl"
        dsl_path.write_text(versioned(dsl), encoding="utf-8")
        cmd = [sys.executable, str(MTL)]
        for i in inputs:
            cmd += ["--input", str(i)]
        cmd += ["--dsl", str(dsl_path)] + list(args)
        proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                              timeout=45, cwd=str(tmp_path))
        return Result(proc)
    return _run


def ok(r):
    assert r.code == 0, f"exit {r.code}, stderr={r.stderr!r}"
    return r.json()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_gz(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(filename="", mode="wb", fileobj=open(path, "wb"), mtime=0) as f:
        f.write(text.encode("utf-8"))
    return path


def copy_fixture(name, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(DATA / name, dest)
    return dest


def flat_values(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from flat_values(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from flat_values(v)
    else:
        yield obj


def read_bad(path):
    assert path.exists(), "bad-records file was not created"
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    recs = [json.loads(l) for l in lines]
    for r in recs:
        assert isinstance(r, dict)
    return recs


CLASSES = {"PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR", "TYPE_ERROR",
           "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH"}


def classification(rec):
    found = [v for v in flat_values(rec) if isinstance(v, str) and v in CLASSES]
    assert found, f"no error classification in {rec}"
    return found[0]


def has_file(rec, name):
    return any(isinstance(v, str) and v.endswith(name) for v in flat_values(rec))


def has_line(rec, line):
    return any(type(v) is int and v == line for v in flat_values(rec))


# ---------------- multiple inputs ----------------

def test_two_input_files_are_unioned(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A)
    b = write(tmp_path / "b.csv", HEADER + ROWS_B)
    out = ok(mtl([a, b], SIMPLE))
    assert out == {"n": 5, "np": 5, "rev": approx(45.0), "sp": approx(8.0), "ap": approx(1.6)}


def test_input_order_does_not_change_output(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_B)  # later timestamps in alphabetically first file
    b = write(tmp_path / "b.csv", HEADER + ROWS_A)
    r1 = mtl([a, b], GROUPED)
    r2 = mtl([b, a], GROUPED)
    assert r1.code == 0 and r2.code == 0, (r1.stderr, r2.stderr)
    assert r1.stdout == r2.stdout
    out = r1.json()
    assert [(o["window_start"], o["location"], o["category"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "Lyon", "fruit"),
        ("2025-09-14T08:00:00Z", "Paris", "fruit"),
        ("2025-09-14T09:00:00Z", "Lyon", "fruit"),
        ("2025-09-14T09:00:00Z", "Paris", "vegetable"),
        ("2025-09-15T10:00:00Z", "Paris", "dairy"),
    ]
    assert list(out[0].keys()) == ["window_start", "window_end", "location", "category",
                                   "avg_price", "n", "nonnull_price", "total_rev"]


def test_row_order_within_files_does_not_change_output(mtl, tmp_path):
    rows = (ROWS_A + ROWS_B).splitlines(keepends=True)
    a = write(tmp_path / "x" / "a.csv", HEADER + "".join(rows))
    b = write(tmp_path / "y" / "a.csv", HEADER + "".join(reversed(rows)))
    r1, r2 = mtl([a], GROUPED), mtl([b], GROUPED)
    assert r1.code == 0, r1.stderr
    assert r1.stdout == r2.stdout


def test_glob_input(mtl, tmp_path):
    write(tmp_path / "d" / "a.csv", HEADER + ROWS_A)
    write(tmp_path / "d" / "b.csv", HEADER + ROWS_B)
    out = ok(mtl([str(tmp_path / "d" / "*.csv")], SIMPLE))
    assert out["n"] == 5


def test_file_matched_twice_counted_once(mtl, tmp_path):
    a = write(tmp_path / "d" / "a.csv", HEADER + ROWS_A)
    write(tmp_path / "d" / "b.csv", HEADER + ROWS_B)
    out = ok(mtl([a, str(tmp_path / "d" / "*.csv"), tmp_path / "d"], SIMPLE))
    assert out["n"] == 5


def test_directory_non_recursive_by_default(mtl, tmp_path):
    write(tmp_path / "d" / "a.csv", HEADER + ROWS_A)
    write(tmp_path / "d" / "sub" / "b.csv", HEADER + ROWS_B)
    assert ok(mtl([tmp_path / "d"], SIMPLE))["n"] == 2


def test_directory_recursive(mtl, tmp_path):
    write(tmp_path / "d" / "a.csv", HEADER + ROWS_A)
    write(tmp_path / "d" / "sub" / "deeper" / "b.csv", HEADER + ROWS_B)
    out = ok(mtl([tmp_path / "d"], SIMPLE, ["--recursive"]))
    assert out["n"] == 5
    assert out["rev"] == approx(45.0)


def test_missing_input_path_is_io_error(mtl, tmp_path):
    r = mtl([tmp_path / "nope.csv"], SIMPLE)
    assert r.code == 3, r.stderr
    assert re.match(r"^ERROR:bad_io:", r.stderr.strip())


def test_repeated_runs_identical(mtl, tmp_path):
    write(tmp_path / "d" / "a.csv", HEADER + ROWS_A)
    write_gz(tmp_path / "d" / "b.csv.gz", HEADER + ROWS_B)
    copy_fixture("sales_utc.parquet", tmp_path / "d" / "c.parquet")
    runs = [mtl([tmp_path / "d"], GROUPED) for _ in range(2)]
    assert runs[0].code == 0, runs[0].stderr
    assert len(runs[0].json()) > 0
    assert runs[0].stdout == runs[1].stdout


# ---------------- formats ----------------

def test_csv_gz(mtl, tmp_path):
    a = write_gz(tmp_path / "a.csv.gz", HEADER + ROWS_A + ROWS_B)
    assert ok(mtl([a], SIMPLE))["rev"] == approx(45.0)


def test_tsv_and_tsv_gz(mtl, tmp_path):
    a = write(tmp_path / "a.tsv", (HEADER + ROWS_A).replace(",", "\t"))
    b = write_gz(tmp_path / "b.tsv.gz", (HEADER + ROWS_B).replace(",", "\t"))
    out = ok(mtl([a, b], SIMPLE))
    assert out["n"] == 5 and out["rev"] == approx(45.0)


def test_tsv_commas_are_data(mtl, tmp_path):
    text = ("timestamp\tlocation\titem\tprice\tquantity\tunit\tcategory\n"
            "2025-09-14T08:05:00Z\tParis, FR\tapple\t1.5\t10\tkg\tfruit\n")
    a = write(tmp_path / "a.tsv", text)
    dsl = SCHEMA + "pipeline P using BaseSale {\n group_by(location)\n aggregate count(*) as n\n}\n"
    assert ok(mtl([a], dsl)) == [{"location": "Paris, FR", "n": 1}]


def test_extensions_case_insensitive(mtl, tmp_path):
    a = write(tmp_path / "A.CSV", HEADER + ROWS_A)
    b = write_gz(tmp_path / "B.Csv.GZ", HEADER + ROWS_B)
    assert ok(mtl([a, b], SIMPLE))["n"] == 5


def test_quoted_newline_and_escaped_quote_in_gz(mtl, tmp_path):
    text = HEADER + '2025-09-14T08:05:00Z,Paris,"big ""red""\napple",1.5,10,kg,fruit\n' + ROWS_B
    a = write_gz(tmp_path / "a.csv.gz", text)
    out = ok(mtl([a], SCHEMA + "pipeline P using BaseSale {\n group_by(location)\n aggregate count(*) as n, max(price) as mx\n}\n"))
    assert out == [{"location": "Lyon", "mx": approx(1.0), "n": 1},
                   {"location": "Paris", "mx": approx(3.0), "n": 3}]


@pytest.mark.parametrize("fmt,sep", [("tsv", "\t"), ("csv", ",")])
def test_format_forced_for_extensionless_file(mtl, tmp_path, fmt, sep):
    a = write(tmp_path / "events", (HEADER + ROWS_A + ROWS_B).replace(",", sep))
    out = ok(mtl([a], SIMPLE, ["--format", fmt]))
    assert out["n"] == 5 and out["rev"] == approx(45.0)


def test_parquet_matches_csv(mtl, tmp_path):
    p = copy_fixture("sales_utc.parquet", tmp_path / "p" / "sales.parquet")
    c = write(tmp_path / "c" / "sales.csv", HEADER + ROWS_A + ROWS_B)
    rp = mtl([p], GROUPED)
    rc = mtl([c], GROUPED)
    assert rp.code == 0, rp.stderr
    assert rp.json() == rc.json()
    assert ok(mtl([p], SIMPLE)) == {"n": 5, "np": 5, "rev": approx(45.0), "sp": approx(8.0), "ap": approx(1.6)}


def test_parquet_extra_column_not_accessible(mtl, tmp_path):
    p = copy_fixture("sales_utc.parquet", tmp_path / "sales.parquet")
    dsl = SCHEMA + "pipeline P using BaseSale {\n filter(store == 's1')\n aggregate count(*) as n\n}\n"
    r = mtl([p], dsl)
    assert r.code in (1, 2), (r.code, r.stderr)


def test_mixed_csv_gz_and_parquet_directory(mtl, tmp_path):
    write_gz(tmp_path / "data" / "a.csv.gz", HEADER + ROWS_A)
    copy_fixture("sales_utc.parquet", tmp_path / "data" / "parquet" / "s.parquet")
    out = ok(mtl([str(tmp_path / "data" / "*.csv.gz"), tmp_path / "data" / "parquet"], SIMPLE,
                 ["--recursive", "--format", "auto"]))
    assert out["n"] == 7
    assert out["rev"] == approx(45.0 + 25.0)


def test_parquet_naive_timestamp_uses_tz(mtl, tmp_path):
    p = copy_fixture("sales_naive.parquet", tmp_path / "n.parquet")
    dsl = SCHEMA + "pipeline P using BaseSale {\n window(1h)\n aggregate count(*) as n\n}\n"
    out = ok(mtl([p], dsl, ["--tz", "Europe/Paris"]))
    assert out == [{"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 1}]


def test_parquet_timestamp_format_ignored_for_parquet(mtl, tmp_path):
    p = copy_fixture("sales_utc.parquet", tmp_path / "s.parquet")
    out = ok(mtl([p], SIMPLE, ["--timestamp-format", "%d/%m/%Y %H:%M"]))
    assert out["n"] == 5


def test_parquet_ns_tz_timestamps_nulls_and_int32(mtl, tmp_path):
    p = copy_fixture("sales_nulls.parquet", tmp_path / "s.parquet")
    dsl = SCHEMA + """pipeline P using WideSale {
  window(1h)
  aggregate count(*) as n, count(price) as np, average(price) as ap,
            sum(quantity) as q, sum(revenue) as rev
}
"""
    out = ok(mtl([p], dsl))
    assert out == [{"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
                    "ap": approx(4.0), "n": 2, "np": 1, "q": approx(9.0), "rev": approx(12.0)}]


def test_parquet_int_and_bool_types(mtl, tmp_path):
    p = copy_fixture("typed.parquet", tmp_path / "t.parquet")
    dsl = """schema T {
  timestamp: timestamp
  location: string
  n: int
  flag: bool
}
pipeline P using T {
  filter(flag)
  aggregate sum(n) as s, count(*) as c
}
"""
    out = ok(mtl([p], dsl))
    assert out == {"c": 2, "s": 41}
    assert type(out["s"]) is int


def test_parquet_type_mismatch_rows_dropped_and_logged(mtl, tmp_path):
    good = copy_fixture("sales_utc.parquet", tmp_path / "a_good.parquet")
    bad = copy_fixture("sales_bad_type.parquet", tmp_path / "b_bad.parquet")
    bad_out = tmp_path / "bad.jsonl"
    r = mtl([good, bad], SIMPLE, ["--bad-records-out", str(bad_out)])
    out = ok(r)
    assert out["n"] == 5
    recs = read_bad(bad_out)
    assert len(recs) == 2
    assert all(classification(x) == "PARQUET_TYPE_MISMATCH" for x in recs)
    assert all(has_file(x, "b_bad.parquet") for x in recs)


def test_parquet_type_mismatch_strict_fails(mtl, tmp_path):
    bad = copy_fixture("sales_bad_type.parquet", tmp_path / "b_bad.parquet")
    r = mtl([bad], SIMPLE, ["--strict"])
    assert r.code in (2, 4), r.stderr
    assert r.stdout.strip() == ""
    assert r.stderr.startswith("ERROR:")


# ---------------- nulls ----------------

NULLY = HEADER + (
    "2025-09-14T08:05:00Z,Paris,apple,1.0,1,kg,fruit\n"
    "2025-09-14T08:06:00Z,Paris,apple,,1,kg,fruit\n"
    "2025-09-14T08:07:00Z,Paris,apple,null,1,kg,fruit\n"
    "2025-09-14T08:08:00Z,Paris,apple,NULL,1,kg,fruit\n"
    "2025-09-14T08:09:00Z,Paris,apple,NaN,1,kg,fruit\n"
    "2025-09-14T08:10:00Z,Paris,apple,3.0,1,kg,fruit\n"
)


def test_default_null_markers(mtl, tmp_path):
    a = write(tmp_path / "a.csv", NULLY)
    bad_out = tmp_path / "bad.jsonl"
    out = ok(mtl([a], SIMPLE, ["--bad-records-out", str(bad_out)]))
    assert out == {"n": 6, "np": 2, "rev": approx(4.0), "sp": approx(4.0), "ap": approx(2.0)}
    assert not bad_out.exists()


def test_null_filter_drops_row(mtl, tmp_path):
    a = write(tmp_path / "a.csv", NULLY)
    dsl = SCHEMA + "pipeline P using BaseSale {\n filter(price < 100)\n aggregate count(*) as n\n}\n"
    assert ok(mtl([a], dsl)) == {"n": 2}
    dsl = SCHEMA + "pipeline P using BaseSale {\n filter(!(price < 100))\n aggregate count(*) as n\n}\n"
    assert ok(mtl([a], dsl)) == {"n": 0}


def test_mixed_ingest_example_drops_nan_price(mtl, tmp_path):
    a = write(tmp_path / "a.csv", NULLY)
    out = ok(mtl([a], MIXED_INGEST))
    assert out == [{"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
                    "location": "Paris", "category": "fruit",
                    "avg_price": approx(2.0), "n": 2, "nonnull_price": 2, "total_rev": approx(4.0)}]


def test_all_null_aggregates(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,null,1,kg,fruit\n"))
    dsl = SCHEMA + """pipeline P using BaseSale {
  aggregate count(*) as n, count(price) as np, sum(price) as s, average(price) as a,
            min(price) as mn, max(price) as mx, median(price) as md
}
"""
    assert ok(mtl([a], dsl)) == {"a": None, "md": None, "mn": None, "mx": None,
                                 "n": 2, "np": 0, "s": None}


def test_null_propagates_through_schema_calc(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,2.0,,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,2.0,3,kg,fruit\n"))
    dsl = SCHEMA + "pipeline P using WideSale {\n aggregate count(revenue) as c, sum(revenue) as s, count(*) as n\n}\n"
    assert ok(mtl([a], dsl)) == {"c": 1, "n": 2, "s": approx(6.0)}


def test_custom_nulls_replace_defaults(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,1.0,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,NA,1,kg,fruit\n"
        "2025-09-14T08:07:00Z,Paris,apple,,1,kg,fruit\n"
        "2025-09-14T08:08:00Z,Paris,apple,null,1,kg,fruit\n"
        "2025-09-14T08:09:00Z,Paris,null,2.0,1,kg,fruit\n"))
    bad_out = tmp_path / "bad.jsonl"
    dsl = SCHEMA + "pipeline P using BaseSale {\n group_by(item)\n aggregate count(*) as n, count(price) as np\n}\n"
    out = ok(mtl([a], dsl, ["--nulls", "NA", "--bad-records-out", str(bad_out)]))
    # 'NA' and '' are null; 'null' in a float column is now a parse error (row dropped);
    # 'null' in a string column is the literal text "null".
    assert out == [{"item": "apple", "n": 3, "np": 1}, {"item": "null", "n": 1, "np": 1}]
    recs = read_bad(bad_out)
    assert len(recs) == 1
    assert classification(recs[0]) == "PARSE_TYPE_MISMATCH"
    assert has_line(recs[0], 5)


def test_default_null_marker_in_string_column(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,NULL,1.0,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,1.0,1,kg,fruit\n"))
    dsl = SCHEMA + "pipeline P using BaseSale {\n aggregate count(item) as c, count(*) as n\n}\n"
    assert ok(mtl([a], dsl)) == {"c": 1, "n": 2}


# ---------------- coercion & bad records ----------------

def test_unparsable_float_skipped_non_strict(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "2025-09-14T08:30:00Z,Paris,x,abc,1,kg,fruit\n")
    out = ok(mtl([a], SIMPLE))
    assert out["n"] == 2


def test_unparsable_float_strict_is_type_error(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "2025-09-14T08:30:00Z,Paris,x,abc,1,kg,fruit\n")
    r = mtl([a], SIMPLE, ["--strict"])
    assert r.code == 2, r.stderr
    assert r.stdout.strip() == ""
    assert re.match(r"^ERROR:type_error:", r.stderr.strip())


def test_timestamp_parse_error_logged(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "not-a-time,Paris,x,1.0,1,kg,fruit\n")
    bad_out = tmp_path / "bad.jsonl"
    r = mtl([a], SIMPLE, ["--bad-records-out", str(bad_out)])
    assert ok(r)["n"] == 2
    recs = read_bad(bad_out)
    assert len(recs) == 1
    rec = recs[0]
    assert classification(rec) == "TIMESTAMP_PARSE_ERROR"
    assert has_file(rec, "a.csv")
    assert has_line(rec, 4)
    assert "TIMESTAMP_PARSE_ERROR" not in r.stdout


def test_timestamp_format_with_bad_row(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + (
        "14/09/2025 08:05,Paris,apple,1.0,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,2.0,1,kg,fruit\n"))
    bad_out = tmp_path / "bad.jsonl"
    out = ok(mtl([a], SIMPLE, ["--timestamp-format", "%d/%m/%Y %H:%M", "--bad-records-out", str(bad_out)]))
    assert out["n"] == 1 and out["sp"] == approx(1.0)
    assert classification(read_bad(bad_out)[0]) == "TIMESTAMP_PARSE_ERROR"


def test_int_rejects_float_float_accepts_int_bool_case_insensitive(mtl, tmp_path):
    a = write(tmp_path / "a.csv", (
        "timestamp,location,n,f,flag\n"
        "2025-09-14T08:00:00Z,A,1,3,TRUE\n"
        "2025-09-14T08:00:00Z,A,2.5,1.5,true\n"
        "2025-09-14T08:00:00Z,A,4,2.5,False\n"
        "2025-09-14T08:00:00Z,A,8,1,maybe\n"))
    dsl = """schema T {
  timestamp: timestamp
  location: string
  n: int
  f: float
  flag: bool
}
pipeline P using T {
  aggregate count(*) as c, sum(n) as sn, sum(f) as sf, count(flag) as cf
}
"""
    bad_out = tmp_path / "bad.jsonl"
    out = ok(mtl([a], dsl, ["--bad-records-out", str(bad_out)]))
    assert out == {"c": 2, "cf": 2, "sf": approx(5.5), "sn": 5}
    recs = read_bad(bad_out)
    assert [classification(x) for x in recs] == ["PARSE_TYPE_MISMATCH", "PARSE_TYPE_MISMATCH"]
    assert has_line(recs[0], 3) and has_line(recs[1], 5)


def test_bad_records_sorted_by_file_then_line(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + "bad-ts,Paris,x,1.0,1,kg,fruit\n" + ROWS_A
              + "2025-09-14T08:30:00Z,Paris,x,oops,1,kg,fruit\n")
    b = write(tmp_path / "b.csv", HEADER + "2025-09-14T08:30:00Z,Paris,x,oops,1,kg,fruit\n"
              + "also-bad,Paris,x,1.0,1,kg,fruit\n")
    outs = []
    for order in ([b, a], [a, b]):
        bad_out = tmp_path / "bad.jsonl"
        if bad_out.exists():
            bad_out.unlink()
        r = mtl(order, SIMPLE, ["--bad-records-out", str(bad_out)])
        assert ok(r)["n"] == 2
        outs.append(bad_out.read_text(encoding="utf-8"))
        recs = read_bad(bad_out)
        assert len(recs) == 4
        expected = [("a.csv", 2, "TIMESTAMP_PARSE_ERROR"), ("a.csv", 5, "PARSE_TYPE_MISMATCH"),
                    ("b.csv", 2, "PARSE_TYPE_MISMATCH"), ("b.csv", 3, "TIMESTAMP_PARSE_ERROR")]
        for rec, (f, line, cls) in zip(recs, expected):
            assert has_file(rec, f), rec
            assert has_line(rec, line), rec
            assert classification(rec) == cls
    assert outs[0] == outs[1]


def test_pre_stage_runtime_error_row_dropped(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "2025-09-14T08:30:00Z,Paris,x,1.0,0,kg,fruit\n")
    dsl = SCHEMA + """pipeline P using BaseSale {
  calc unit_price = price / quantity : float @stage(pre)
  aggregate count(*) as n
}
"""
    bad_out = tmp_path / "bad.jsonl"
    assert ok(mtl([a], dsl, ["--bad-records-out", str(bad_out)])) == {"n": 2}
    recs = read_bad(bad_out)
    assert len(recs) == 1
    assert classification(recs[0]) == "RUNTIME_ERROR"
    assert has_line(recs[0], 4)


def test_pre_stage_runtime_error_strict(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "2025-09-14T08:30:00Z,Paris,x,1.0,0,kg,fruit\n")
    dsl = SCHEMA + """pipeline P using BaseSale {
  calc unit_price = price / quantity : float @stage(pre)
  aggregate count(*) as n
}
"""
    r = mtl([a], dsl, ["--strict"])
    assert r.code == 4, r.stderr
    assert re.match(r"^ERROR:runtime_error:", r.stderr.strip())


def test_no_bad_records_file_when_clean(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A)
    bad_out = tmp_path / "bad.jsonl"
    ok(mtl([a], SIMPLE, ["--bad-records-out", str(bad_out)]))
    assert not bad_out.exists()


def test_missing_column_is_null_non_strict(mtl, tmp_path):
    a = write(tmp_path / "a.csv", "timestamp,location,item,price,unit,category\n"
              "2025-09-14T08:05:00Z,Paris,apple,1.5,kg,fruit\n")
    b = write(tmp_path / "b.csv", HEADER + "2025-09-14T08:06:00Z,Paris,apple,2.0,4,kg,fruit\n")
    out = ok(mtl([a, b], SIMPLE))
    assert out == {"n": 2, "np": 2, "rev": approx(8.0), "sp": approx(3.5), "ap": approx(1.75)}


def test_missing_column_strict_is_type_error(mtl, tmp_path):
    a = write(tmp_path / "a.csv", "timestamp,location,item,price,unit,category\n"
              "2025-09-14T08:05:00Z,Paris,apple,1.5,kg,fruit\n")
    r = mtl([a], SIMPLE, ["--strict"])
    assert r.code == 2, r.stderr
    assert re.match(r"^ERROR:type_error:", r.stderr.strip())
