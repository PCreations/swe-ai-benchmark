"""Acceptance tests for checkpoint 3: multi-file inputs, formats, nulls, bad records."""
import gzip
import json
import shutil
from pathlib import Path

import pytest
from pytest import approx

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
SALES_CSV = HERE / "sales.csv"

HEADER = "timestamp,location,item,price,quantity,unit,category"

BASE = """
schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
"""

CLASSES = {
    "PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR",
    "TYPE_ERROR", "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH",
}


def pipeline(body, schema_text=BASE, schema="BaseSale"):
    return schema_text + f"\npipeline P using {schema} {{\n{body}\n}}\n"


def rows_csv(*rows, header=HEADER):
    return header + "\n" + "".join(r + "\n" for r in rows)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_gz(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
            f.write(text.encode("utf-8"))
    return path


def to_tsv(text):
    return text.replace(",", "\t")


def ok(res):
    assert res.code == 0, (res.code, res.stdout, res.stderr)
    return res.json()


def assert_error(res, code):
    assert res.code == code, (res.code, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    assert lines[0].lower().startswith("error:"), lines[0]


def read_bad(path):
    recs = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    for r in recs:
        assert isinstance(r, dict), r
    return recs


def classification(rec):
    found = [v for v in rec.values() if isinstance(v, str) and v in CLASSES]
    assert len(found) == 1, rec
    return found[0]


def file_of(rec):
    """The value referencing the source file (path string)."""
    for v in rec.values():
        if isinstance(v, str) and (v.endswith(".csv") or v.endswith(".tsv") or v.endswith(".gz")
                                   or v.endswith(".parquet")):
            return Path(v).name
    raise AssertionError(f"no file path in {rec}")


def has_line(rec, line):
    return any(v == line and isinstance(v, int) and not isinstance(v, bool) for v in rec.values())


S1 = "2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit"
S2 = "2025-09-14T08:20:00Z,NYC,banana,0.5,20,kg,fruit"
S3 = "2025-09-14T09:10:00Z,SF,apple,2.0,5,kg,fruit"
S4 = "2025-09-14T09:40:00Z,SF,carrot,1.0,8,kg,vegetable"
S5 = "2025-09-14T10:15:00Z,NYC,carrot,1.25,4,kg,vegetable"

SIMPLE = "aggregate count(*) as n, sum(price) as s\n"


# ---------------- inputs: files, directories, globs ----------------

def test_input_flag_single_csv(mtl):
    assert ok(mtl(SIMPLE, [SALES_CSV])) == {"n": 5, "s": approx(6.25)}


def test_multiple_inputs_union(mtl, tmp_path):
    a = write(tmp_path / "a.csv", rows_csv(S1, S2))
    b = write(tmp_path / "b.csv", rows_csv(S3, S4, S5))
    assert ok(mtl(SIMPLE, [a, b])) == {"n": 5, "s": approx(6.25)}


def test_same_file_matched_twice_counted_once(mtl, tmp_path):
    a = write(tmp_path / "d" / "a.csv", rows_csv(S1, S2))
    out = ok(mtl(SIMPLE, [a, tmp_path / "d" / "*.csv", tmp_path / "d"]))
    assert out == {"n": 2, "s": approx(2.0)}


def test_glob_input(mtl, tmp_path):
    write(tmp_path / "d" / "a.csv", rows_csv(S1))
    write(tmp_path / "d" / "b.csv", rows_csv(S2, S3))
    write(tmp_path / "d" / "c.tsv", to_tsv(rows_csv(S4)))
    out = ok(mtl(SIMPLE, [str(tmp_path / "d" / "*.csv")]))
    assert out == {"n": 3, "s": approx(4.0)}


def test_glob_input_relative_to_cwd(mtl, tmp_path):
    write(tmp_path / "d" / "a.csv", rows_csv(S1))
    write(tmp_path / "d" / "b.csv", rows_csv(S2))
    out = ok(mtl(SIMPLE, ["d/*.csv"], cwd=tmp_path))
    assert out == {"n": 2, "s": approx(2.0)}


def test_directory_non_recursive_by_default(mtl, tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", rows_csv(S1))
    write(d / "b.tsv", to_tsv(rows_csv(S2)))
    write(d / "sub" / "c.csv", rows_csv(S3))
    shutil.copy(DATA / "sales.parquet", d / "sub" / "deep.parquet")
    assert ok(mtl(SIMPLE, [d])) == {"n": 2, "s": approx(2.0)}


def test_directory_recursive(mtl, tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", rows_csv(S1))
    write(d / "b.tsv", to_tsv(rows_csv(S2)))
    write(d / "sub" / "c.csv", rows_csv(S3))
    write_gz(d / "sub" / "deeper" / "e.csv.gz", rows_csv(S4))
    out = ok(mtl(SIMPLE, [d], args=["--recursive"]))
    assert out == {"n": 4, "s": approx(5.0)}


def test_nonexistent_input_is_io_error(mtl, tmp_path):
    assert_error(mtl(SIMPLE, [tmp_path / "nope.csv"]), 3)


def test_missing_input_flag_fails(mtl, tmp_path):
    res = mtl(SIMPLE, [])
    assert res.code != 0
    assert res.stdout.strip() == ""


# ---------------- formats ----------------

def test_tsv(mtl, tmp_path):
    p = write(tmp_path / "x.tsv", to_tsv(rows_csv(S1, S2, S3)))
    assert ok(mtl(SIMPLE, [p])) == {"n": 3, "s": approx(4.0)}


def test_csv_gz(mtl, tmp_path):
    p = write_gz(tmp_path / "x.csv.gz", rows_csv(S1, S2, S3, S4, S5))
    assert ok(mtl(SIMPLE, [p])) == {"n": 5, "s": approx(6.25)}


def test_tsv_gz(mtl, tmp_path):
    p = write_gz(tmp_path / "x.tsv.gz", to_tsv(rows_csv(S4, S5)))
    assert ok(mtl(SIMPLE, [p])) == {"n": 2, "s": approx(2.25)}


def test_extensions_case_insensitive(mtl, tmp_path):
    a = write(tmp_path / "A.CSV", rows_csv(S1))
    b = write_gz(tmp_path / "B.TSV.GZ", to_tsv(rows_csv(S2)))
    c = tmp_path / "C.PARQUET"
    shutil.copy(DATA / "sales.parquet", c)
    assert ok(mtl(SIMPLE, [a, b, c])) == {"n": 7, "s": approx(8.25)}


def test_format_forced_csv_for_extensionless(mtl, tmp_path):
    p = write(tmp_path / "data", rows_csv(S1, S2))
    assert ok(mtl(SIMPLE, [p], args=["--format", "csv"])) == {"n": 2, "s": approx(2.0)}


def test_format_forced_tsv_for_extensionless(mtl, tmp_path):
    p = write(tmp_path / "data", to_tsv(rows_csv(S1, S2, S3)))
    assert ok(mtl(SIMPLE, [p], args=["--format", "tsv"])) == {"n": 3, "s": approx(4.0)}


def test_format_forced_parquet_for_extensionless(mtl, tmp_path):
    p = tmp_path / "blob"
    shutil.copy(DATA / "sales.parquet", p)
    assert ok(mtl(SIMPLE, [p], args=["--format", "parquet"])) == {"n": 5, "s": approx(6.25)}


def test_quoted_fields_with_commas_quotes_and_newlines(mtl, tmp_path):
    text = (
        HEADER + "\n"
        '2025-09-14T08:05:00Z,NYC,"app\nle, ""red""",1.5,10,kg,fruit\n'
        + S2 + "\n"
    )
    p = write(tmp_path / "q.csv", text)
    dsl = "filter('red' in item)\naggregate count(*) as n, sum(price) as s\n"
    assert ok(mtl(dsl, [p])) == {"n": 1, "s": approx(1.5)}
    assert ok(mtl(SIMPLE, [p])) == {"n": 2, "s": approx(2.0)}


def test_parquet_matches_csv(mtl):
    dsl = "window(1h)\ngroup_by(location)\naggregate sum(price) as s, sum(quantity) as q, count(*) as n\n"
    a = ok(mtl(dsl, [SALES_CSV]))
    b = ok(mtl(dsl, [DATA / "sales.parquet"]))
    assert a == b
    assert len(b) == 3


def test_parquet_int_widened_to_float(mtl):
    out = ok(mtl(pipeline("  aggregate sum(quantity) as q, average(quantity) as aq"),
                 [DATA / "sales.parquet"]))
    assert out["q"] == approx(47.0)
    assert out["aq"] == approx(9.4)


def test_csv_and_parquet_mixed(mtl):
    out = ok(mtl(SIMPLE, [SALES_CSV, DATA / "sales.parquet"]))
    assert out == {"n": 10, "s": approx(12.5)}


def test_parquet_naive_timestamp_uses_tz(mtl):
    dsl = "window(1h)\naggregate count(*) as n\n"
    out = ok(mtl(dsl, [DATA / "naive.parquet"], args=["--tz", "America/New_York"]))
    assert out == [{"window_start": "2025-09-14T12:00:00Z",
                    "window_end": "2025-09-14T13:00:00Z", "n": 2}]
    out = ok(mtl(dsl, [DATA / "naive.parquet"]))
    assert out == [{"window_start": "2025-09-14T08:00:00Z",
                    "window_end": "2025-09-14T09:00:00Z", "n": 2}]


def test_parquet_tz_aware_timestamp_normalized_to_utc(mtl):
    dsl = "window(1h)\naggregate count(*) as n, sum(price) as s\n"
    out = ok(mtl(dsl, [DATA / "paris_ns.parquet"], args=["--tz", "Asia/Tokyo"]))
    assert out == [{"window_start": "2025-09-14T08:00:00Z",
                    "window_end": "2025-09-14T09:00:00Z", "n": 1, "s": approx(4.0)}]


def test_timestamp_format_does_not_affect_parquet(mtl):
    out = ok(mtl(SIMPLE, [DATA / "sales.parquet"], args=["--timestamp-format", "%d/%m/%Y %H:%M"]))
    assert out == {"n": 5, "s": approx(6.25)}


def test_parquet_float32_price(mtl):
    out = ok(mtl(SIMPLE, [DATA / "naive.parquet"]))
    assert out == {"n": 2, "s": approx(5.0)}


# ---------------- order independence / determinism ----------------

def _three_files(tmp_path):
    # float sums depend on addition order: (0.1+0.2)+0.3 != 0.1+(0.2+0.3)
    a = write(tmp_path / "a.csv", rows_csv("2025-09-14T08:00:00Z,X,i,0.1,1,kg,c"))
    b = write(tmp_path / "b.csv", rows_csv("2025-09-14T08:10:00Z,X,i,0.2,1,kg,c"))
    c = write(tmp_path / "c.csv", rows_csv("2025-09-14T08:20:00Z,X,i,0.3,1,kg,c"))
    return a, b, c


def test_order_independence_byte_identical(mtl, tmp_path):
    a, b, c = _three_files(tmp_path)
    dsl = "group_by(location)\naggregate sum(price) as s, average(price) as m, std(price) as sd, count(*) as n\n"
    outs = {mtl(dsl, order).stdout for order in ([a, b, c], [c, b, a], [b, a, c], [c, a, b])}
    assert len(outs) == 1, outs
    out = json.loads(outs.pop())
    assert out[0]["n"] == 3 and out[0]["s"] == approx(0.6)


def test_order_independence_rows_within_file(mtl, tmp_path):
    rows = ["2025-09-14T08:00:00Z,X,i,0.1,1,kg,c",
            "2025-09-14T08:10:00Z,X,i,0.2,1,kg,c",
            "2025-09-14T08:20:00Z,X,i,0.3,1,kg,c",
            "2025-09-14T09:20:00Z,Y,i,0.7,1,kg,c"]
    p1 = write(tmp_path / "p1" / "x.csv", rows_csv(*rows))
    p2 = write(tmp_path / "p2" / "x.csv", rows_csv(*reversed(rows)))
    p3 = write(tmp_path / "p3" / "x.csv", rows_csv(rows[1], rows[3], rows[2], rows[0]))
    dsl = "window(1h)\ngroup_by(location)\naggregate sum(price) as s, median(price) as md, count(*) as n\n"
    outs = {mtl(dsl, [p]).stdout for p in (p1, p2, p3)}
    assert len(outs) == 1, outs


def test_order_independence_with_lag(mtl, tmp_path):
    a = write(tmp_path / "a.csv", rows_csv(S1, S2))
    b = write(tmp_path / "b.csv", rows_csv(S3, S5))
    c = write(tmp_path / "c.csv", rows_csv(S4))
    body = (
        "  window(1h)\n"
        "  aggregate sum(price) as s\n"
        "  calc prev = lag(s, 1) : float @stage(post_agg)\n"
    )
    dsl = pipeline(body)
    r1 = mtl(dsl, [a, b, c])
    r2 = mtl(dsl, [c, a, b])
    assert r1.code == 0, r1.stderr
    assert r1.stdout == r2.stdout
    out = r1.json()
    assert [o["prev"] for o in out] == [None, approx(2.0), approx(3.0)]


def test_repeated_runs_identical(mtl, tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", rows_csv(S1, S2))
    write_gz(d / "b.csv.gz", rows_csv(S3))
    write(d / "c.tsv", to_tsv(rows_csv(S4, S5)))
    dsl = "window(1h)\ngroup_by(location, category)\naggregate sum(price) as s, count(*) as n\n"
    outs = {mtl(dsl, [d]).stdout for _ in range(3)}
    assert len(outs) == 1


# ---------------- null semantics ----------------

NULLY = rows_csv(
    "2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,c",
    "2025-09-14T08:10:00Z,NYC,b,,1,null,c",
    "2025-09-14T08:20:00Z,NYC,c,NULL,1,NULL,c",
    "2025-09-14T08:30:00Z,NYC,d,NaN,1,kg,c",
    "2025-09-14T08:40:00Z,NYC,e,3.0,1,kg,c",
)


def test_default_null_markers(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    dsl = pipeline("  aggregate count(*) as n, count(price) as cp, count(unit) as cu, "
                   "sum(price) as s, average(price) as a, min(price) as lo")
    out = ok(mtl(dsl, [p]))
    assert out == {"a": approx(2.0), "cp": 2, "cu": 3, "lo": approx(1.0), "n": 5, "s": approx(4.0)}


def test_all_null_aggregates_are_null(mtl, tmp_path):
    p = write(tmp_path / "n.csv", rows_csv(
        "2025-09-14T08:10:00Z,NYC,b,,1,kg,c",
        "2025-09-14T08:20:00Z,NYC,c,NULL,1,kg,c",
    ))
    dsl = pipeline("  aggregate count(*) as n, count(price) as cp, sum(price) as s, "
                   "average(price) as a, median(price) as md, min(price) as lo, max(price) as hi, "
                   "std(price) as sd, var(price) as v")
    out = ok(mtl(dsl, [p]))
    assert out == {"a": None, "cp": 0, "hi": None, "lo": None, "md": None, "n": 2,
                   "s": None, "sd": None, "v": None}


def test_filter_null_comparison_drops_row(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    assert ok(mtl(pipeline("  filter(price > 0)\n  aggregate count(*) as n"), [p])) == {"n": 2}
    assert ok(mtl(pipeline("  filter(!(price > 0))\n  aggregate count(*) as n"), [p])) == {"n": 0}
    assert ok(mtl(pipeline("  filter(price == price)\n  aggregate count(*) as n"), [p])) == {"n": 2}


def test_three_valued_or_and(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    # null | true -> true ; null & false -> false ; null & true -> null
    assert ok(mtl(pipeline("  filter(price > 2 | location == 'NYC')\n  aggregate count(*) as n"),
                  [p])) == {"n": 5}
    assert ok(mtl(pipeline("  filter(!(price > 2 & location == 'SF'))\n  aggregate count(*) as n"),
                  [p])) == {"n": 5}
    assert ok(mtl(pipeline("  filter(price > 0 & location == 'NYC')\n  aggregate count(*) as n"),
                  [p])) == {"n": 2}


def test_functions_propagate_null(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    body = (
        "  calc r = round(price) : float @stage(pre)\n"
        "  calc rev = price * quantity : float @stage(pre)\n"
        "  aggregate count(r) as cr, sum(rev) as srev, count(*) as n"
    )
    assert ok(mtl(pipeline(body), [p])) == {"cr": 2, "n": 5, "srev": approx(4.0)}


def test_schema_calc_null_propagation(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    schema = BASE + "\nschema W extends BaseSale {\n  revenue: float = price * quantity\n}\n"
    body = "  aggregate sum(revenue) as r, count(revenue) as c, count(*) as n"
    assert ok(mtl(pipeline(body, schema, "W"), [p])) == {"c": 2, "n": 5, "r": approx(4.0)}


def test_custom_nulls_replace_defaults(mtl, tmp_path):
    p = write(tmp_path / "n.csv", rows_csv(
        "2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,c",
        "2025-09-14T08:10:00Z,NYC,b,NA,1,NA,c",
        "2025-09-14T08:20:00Z,NYC,c,,1,NULL,c",
        "2025-09-14T08:30:00Z,NYC,d,2.0,1,null,c",
        "2025-09-14T08:40:00Z,NYC,e,NULL,1,kg,c",
    ))
    dsl = pipeline("  aggregate count(*) as n, count(price) as cp, count(unit) as cu, sum(price) as s")
    out = ok(mtl(dsl, [p], args=["--nulls", "NA"]))
    # row e: 'NULL' no longer a null marker -> unparsable float -> bad record, skipped.
    # unit 'NULL'/'null' are ordinary strings now; empty field still null.
    assert out == {"cp": 2, "cu": 3, "n": 4, "s": approx(3.0)}


def test_custom_nulls_multiple_markers(mtl, tmp_path):
    p = write(tmp_path / "n.csv", rows_csv(
        "2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,c",
        "2025-09-14T08:10:00Z,NYC,b,-,1,kg,c",
        "2025-09-14T08:20:00Z,NYC,c,missing,1,kg,c",
    ))
    dsl = pipeline("  aggregate count(*) as n, count(price) as cp")
    assert ok(mtl(dsl, [p], args=["--nulls", "-,missing"])) == {"cp": 1, "n": 3}


def test_parquet_nulls(mtl):
    dsl = pipeline("  aggregate count(*) as n, count(price) as cp, average(price) as a, "
                   "count(category) as cc")
    assert ok(mtl(dsl, [DATA / "nulls.parquet"])) == {"a": approx(2.0), "cc": 2, "cp": 2, "n": 3}


def test_count_col_with_group_and_window(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    dsl = "window(1h)\ngroup_by(location)\naggregate count(price) as cp, count(*) as n\n"
    assert ok(mtl(dsl, [p])) == [{"window_start": "2025-09-14T08:00:00Z",
                                  "window_end": "2025-09-14T09:00:00Z",
                                  "location": "NYC", "cp": 2, "n": 5}]


# ---------------- type coercion ----------------

TYPED = """
schema T {
  timestamp: timestamp
  location: string
  qty: int
  price: float
  flag: bool
}
"""
TYPED_HEADER = "timestamp,location,qty,price,flag"


def test_int_rejects_float_text_float_accepts_int(mtl, tmp_path):
    p = write(tmp_path / "t.csv", rows_csv(
        "2025-09-14T08:00:00Z,A,3,2,true",
        "2025-09-14T08:10:00Z,A,4.0,2.5,false",
        "2025-09-14T08:20:00Z,A,5,1e1,TRUE",
        header=TYPED_HEADER,
    ))
    dsl = pipeline("  aggregate count(*) as n, sum(qty) as q, sum(price) as s", TYPED, "T")
    out = ok(mtl(dsl, [p]))
    assert out == {"n": 2, "q": 8, "s": approx(12.0)}
    assert isinstance(out["q"], int)


def test_bool_case_insensitive_and_invalid(mtl, tmp_path):
    p = write(tmp_path / "t.csv", rows_csv(
        "2025-09-14T08:00:00Z,A,1,1,TRUE",
        "2025-09-14T08:10:00Z,A,1,1,False",
        "2025-09-14T08:20:00Z,A,1,1,True",
        "2025-09-14T08:30:00Z,A,1,1,yes",
        header=TYPED_HEADER,
    ))
    dsl = pipeline("  filter(flag)\n  aggregate count(*) as n", TYPED, "T")
    assert ok(mtl(dsl, [p])) == {"n": 2}
    dsl = pipeline("  aggregate count(*) as n", TYPED, "T")
    assert ok(mtl(dsl, [p])) == {"n": 3}


# ---------------- bad records: non-strict skip / strict fail ----------------

def test_non_strict_skips_bad_rows_silently(mtl, tmp_path):
    p = write(tmp_path / "b.csv", rows_csv(S1, "2025-09-14T08:20:00Z,NYC,banana,abc,20,kg,fruit",
                                           "not-a-time,SF,apple,2.0,5,kg,fruit", S4))
    res = mtl(SIMPLE, [p])
    assert ok(res) == {"n": 2, "s": approx(2.5)}
    assert res.stderr.strip() == ""


def test_strict_parse_type_mismatch_fails(mtl, tmp_path):
    p = write(tmp_path / "b.csv", rows_csv(S1, "2025-09-14T08:20:00Z,NYC,banana,abc,20,kg,fruit"))
    assert_error(mtl(SIMPLE, [p], args=["--strict"]), 2)


def test_strict_timestamp_error_fails(mtl, tmp_path):
    p = write(tmp_path / "b.csv", rows_csv(S1, "yesterday,NYC,banana,0.5,20,kg,fruit"))
    res = mtl(SIMPLE, [p], args=["--strict"])
    assert res.code != 0 and res.stdout.strip() == ""
    assert_error(res, 2)


def test_strict_clean_data_ok(mtl, tmp_path):
    p = write(tmp_path / "ok.csv", rows_csv(S1, S2))
    assert ok(mtl(SIMPLE, [p], args=["--strict"])) == {"n": 2, "s": approx(2.0)}


def test_strict_nulls_are_not_bad(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    out = ok(mtl(pipeline("  aggregate count(*) as n, count(price) as cp"), [p], args=["--strict"]))
    assert out == {"cp": 2, "n": 5}


def test_pre_calc_runtime_error_non_strict_drops_row(mtl, tmp_path):
    p = write(tmp_path / "r.csv", rows_csv(S1, "2025-09-14T08:20:00Z,NYC,banana,0.5,0,kg,fruit", S3))
    body = "  calc unit_price = price / quantity : float @stage(pre)\n  aggregate count(*) as n, sum(price) as s"
    assert ok(mtl(pipeline(body), [p])) == {"n": 2, "s": approx(3.5)}


def test_pre_calc_runtime_error_strict(mtl, tmp_path):
    p = write(tmp_path / "r.csv", rows_csv(S1, "2025-09-14T08:20:00Z,NYC,banana,0.5,0,kg,fruit", S3))
    body = "  calc unit_price = price / quantity : float @stage(pre)\n  aggregate count(*) as n"
    assert_error(mtl(pipeline(body), [p], args=["--strict"]), 4)


def test_missing_column_non_strict_is_null(mtl, tmp_path):
    p = write(tmp_path / "m.csv", rows_csv(
        "2025-09-14T08:00:00Z,NYC,a,1.0,1,kg",
        "2025-09-14T08:10:00Z,NYC,b,2.0,1,kg",
        header="timestamp,location,item,price,quantity,unit",
    ))
    dsl = pipeline("  aggregate count(*) as n, count(category) as cc, sum(price) as s")
    assert ok(mtl(dsl, [p])) == {"cc": 0, "n": 2, "s": approx(3.0)}


def test_missing_column_strict_is_type_error(mtl, tmp_path):
    p = write(tmp_path / "m.csv", rows_csv(
        "2025-09-14T08:00:00Z,NYC,a,1.0,1,kg",
        header="timestamp,location,item,price,quantity,unit",
    ))
    assert_error(mtl(pipeline("  aggregate count(*) as n"), [p], args=["--strict"]), 2)


def test_header_case_sensitive(mtl, tmp_path):
    p = write(tmp_path / "m.csv", rows_csv(
        "2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,c",
        header="timestamp,location,item,Price,quantity,unit,category",
    ))
    dsl = pipeline("  aggregate count(*) as n, count(price) as cp")
    assert ok(mtl(dsl, [p])) == {"cp": 0, "n": 1}


def test_extra_columns_ignored(mtl, tmp_path):
    p = write(tmp_path / "e.csv", rows_csv(
        "zzz,2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,c,more",
        header="junk,timestamp,location,item,price,quantity,unit,category,junk2",
    ))
    assert ok(mtl(pipeline("  aggregate count(*) as n, sum(price) as s"), [p])) == {"n": 1, "s": approx(1.0)}


def test_files_with_different_column_orders(mtl, tmp_path):
    a = write(tmp_path / "a.csv", rows_csv(S1))
    b = write(tmp_path / "b.csv", rows_csv(
        "fruit,kg,20,0.5,banana,NYC,2025-09-14T08:20:00Z",
        header="category,unit,quantity,price,item,location,timestamp",
    ))
    out = ok(mtl("aggregate count(*) as n, sum(price) as s, sum(quantity) as q\n", [a, b]))
    assert out == {"n": 2, "q": approx(30), "s": approx(2.0)}


def test_parquet_missing_column_non_strict(mtl):
    dsl = pipeline("  aggregate count(*) as n, count(category) as cc")
    assert ok(mtl(dsl, [DATA / "missing_category.parquet"])) == {"cc": 0, "n": 2}


def test_parquet_missing_column_strict(mtl):
    res = mtl(pipeline("  aggregate count(*) as n"), [DATA / "missing_category.parquet"], args=["--strict"])
    assert_error(res, 2)


def test_parquet_type_mismatch_non_strict(mtl):
    out = ok(mtl(SIMPLE, [DATA / "sales.parquet", DATA / "mismatch.parquet"]))
    assert out == {"n": 5, "s": approx(6.25)}


def test_parquet_type_mismatch_strict(mtl):
    res = mtl(SIMPLE, [DATA / "sales.parquet", DATA / "mismatch.parquet"], args=["--strict"])
    assert res.code != 0
    assert res.stdout.strip() == ""


# ---------------- bad records output ----------------

def test_bad_records_jsonl(mtl, tmp_path):
    a = write(tmp_path / "in" / "a.csv", rows_csv(
        S1,                                                       # line 2 ok
        "2025-09-14T08:20:00Z,NYC,banana,abc,20,kg,fruit",        # line 3 parse
        S3,                                                       # line 4 ok
        "garbage-ts,SF,carrot,1.0,8,kg,vegetable",                # line 5 ts
    ))
    b = write(tmp_path / "in" / "b.csv", rows_csv(
        "2025-09-14T10:15:00Z,NYC,carrot,1.25,x4,kg,vegetable",   # line 2 parse
        S2,                                                       # line 3 ok
    ))
    bad = tmp_path / "out" / "bad.jsonl"
    bad.parent.mkdir()
    res = mtl(SIMPLE, [b, a], args=["--bad-records-out", bad])
    assert ok(res) == {"n": 3, "s": approx(4.0)}
    assert "PARSE_TYPE_MISMATCH" not in res.stdout
    recs = read_bad(bad)
    assert len(recs) == 3
    assert [file_of(r) for r in recs] == ["a.csv", "a.csv", "b.csv"]
    assert [classification(r) for r in recs] == [
        "PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "PARSE_TYPE_MISMATCH"]
    assert has_line(recs[0], 3)
    assert has_line(recs[1], 5)
    assert has_line(recs[2], 2)
    for r in recs:
        # a diagnostic message string beyond file path and classification
        strs = [v for v in r.values() if isinstance(v, str)]
        assert len(strs) >= 3, r


def test_bad_records_deterministic_across_input_order(mtl, tmp_path):
    a = write(tmp_path / "a.csv", rows_csv("2025-09-14T08:20:00Z,NYC,banana,abc,20,kg,fruit", S1))
    b = write(tmp_path / "b.csv", rows_csv(S2, "bad,NYC,x,1,1,kg,c"))
    bad1, bad2 = tmp_path / "bad1.jsonl", tmp_path / "bad2.jsonl"
    r1 = mtl(SIMPLE, [a, b], args=["--bad-records-out", bad1])
    r2 = mtl(SIMPLE, [b, a], args=["--bad-records-out", bad2])
    assert r1.code == 0 and r2.code == 0
    assert r1.stdout == r2.stdout
    assert bad1.read_text() == bad2.read_text()


def test_bad_records_not_created_when_clean(mtl, tmp_path):
    bad = tmp_path / "bad.jsonl"
    res = mtl(SIMPLE, [SALES_CSV], args=["--bad-records-out", bad])
    assert ok(res) == {"n": 5, "s": approx(6.25)}
    assert not bad.exists()


def test_nulls_are_not_bad_records(mtl, tmp_path):
    p = write(tmp_path / "n.csv", NULLY)
    bad = tmp_path / "bad.jsonl"
    res = mtl(pipeline("  aggregate count(*) as n"), [p], args=["--bad-records-out", bad])
    assert ok(res) == {"n": 5}
    assert not bad.exists()


def test_bad_records_runtime_error(mtl, tmp_path):
    p = write(tmp_path / "r.csv", rows_csv(S1, "2025-09-14T08:20:00Z,NYC,banana,0.5,0,kg,fruit"))
    bad = tmp_path / "bad.jsonl"
    body = "  calc unit_price = price / quantity : float @stage(pre)\n  aggregate count(*) as n"
    assert ok(mtl(pipeline(body), [p], args=["--bad-records-out", bad])) == {"n": 1}
    recs = read_bad(bad)
    assert len(recs) == 1
    assert classification(recs[0]) == "RUNTIME_ERROR"
    assert file_of(recs[0]) == "r.csv"
    assert has_line(recs[0], 3)


def test_bad_records_int_parse(mtl, tmp_path):
    p = write(tmp_path / "t.csv", rows_csv(
        "2025-09-14T08:00:00Z,A,3,2,true",
        "2025-09-14T08:10:00Z,A,4.5,2.5,false",
        header=TYPED_HEADER,
    ))
    bad = tmp_path / "bad.jsonl"
    assert ok(mtl(pipeline("  aggregate count(*) as n", TYPED, "T"), [p],
                  args=["--bad-records-out", bad])) == {"n": 1}
    recs = read_bad(bad)
    assert [classification(r) for r in recs] == ["PARSE_TYPE_MISMATCH"]
    assert has_line(recs[0], 3)


def test_bad_records_parquet_mismatch(mtl, tmp_path):
    bad = tmp_path / "bad.jsonl"
    res = mtl(SIMPLE, [DATA / "mismatch.parquet", DATA / "sales.parquet"],
              args=["--bad-records-out", bad])
    assert ok(res) == {"n": 5, "s": approx(6.25)}
    recs = read_bad(bad)
    assert len(recs) == 2
    for r in recs:
        assert classification(r) == "PARQUET_TYPE_MISMATCH"
        assert file_of(r) == "mismatch.parquet"


def test_bad_records_with_gz_and_tsv(mtl, tmp_path):
    a = write_gz(tmp_path / "a.csv.gz", rows_csv(S1, "2025-09-14T08:20:00Z,NYC,banana,oops,20,kg,fruit"))
    b = write(tmp_path / "b.tsv", to_tsv(rows_csv("nope,SF,apple,2.0,5,kg,fruit", S4)))
    bad = tmp_path / "bad.jsonl"
    assert ok(mtl(SIMPLE, [b, a], args=["--bad-records-out", bad])) == {"n": 2, "s": approx(2.5)}
    recs = read_bad(bad)
    assert [file_of(r) for r in recs] == ["a.csv.gz", "b.tsv"]
    assert [classification(r) for r in recs] == ["PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR"]
    assert has_line(recs[0], 3) and has_line(recs[1], 2)


# ---------------- mixed example from spec ----------------

def test_spec_mixed_ingest_example(mtl, tmp_path):
    d = tmp_path / "data"
    write_gz(d / "a.csv.gz", rows_csv(
        S1, S2,
        "2025-09-14T08:30:00Z,NYC,kiwi,NaN,3,kg,fruit",       # null price -> dropped by filter
        "broken,NYC,kiwi,1.0,3,kg,fruit",                     # timestamp error
    ))
    pq_dir = d / "parquet" / "nested"
    pq_dir.mkdir(parents=True)
    shutil.copy(DATA / "paris_ns.parquet", pq_dir / "p.parquet")
    shutil.copy(DATA / "mismatch.parquet", pq_dir / "m.parquet")
    schema = BASE + "\nschema WideSale extends BaseSale {\n  revenue: float = price * quantity\n}\n"
    body = """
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
"""
    bad = tmp_path / "tmp" / "bad.jsonl"
    bad.parent.mkdir()
    res = mtl(pipeline(body, schema, "WideSale"),
              [str(d / "*.csv.gz"), d / "parquet"],
              args=["--recursive", "--format", "auto", "--nulls", "NULL,NaN",
                    "--bad-records-out", bad])
    out = ok(res)
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "NYC", "category": "fruit",
         "avg_price": approx(1.0), "n": 2, "nonnull_price": 2, "total_rev": approx(25.0)},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "PAR", "category": "fruit",
         "avg_price": approx(4.0), "n": 1, "nonnull_price": 1, "total_rev": approx(8.0)},
    ]
    recs = read_bad(bad)
    assert sorted(classification(r) for r in recs) == [
        "PARQUET_TYPE_MISMATCH", "PARQUET_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR"]
