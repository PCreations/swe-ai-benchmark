"""Checkpoint 3: multiple inputs, formats, order independence, nulls, bad records.

Fixtures live in data/v3 (regenerate with data/v3/_generate.py, needs pyarrow).

multi/ tree (all rows quantity=1; prices are powers of two so sums identify files):
  a.csv            08:05 NYC 1   | 09:10 SF 2
  b.tsv            08:30 SF 4    | 09:40 NYC 8     (shuffled columns + extra col)
  c.csv.gz         10:00 NYC 16
  d.tsv.gz         10:20 SF 32
  sub/e.csv        08:50 NYC 64
  sub/f.parquet    09:05 SF 128
  sub/deeper/g.tsv 10:45 NYC 256
"""
import json
import re
import subprocess
import sys

import pytest

from conftest import DATA, MTL, ROOT, Result, versioned

V3 = DATA / "v3"
MULTI = V3 / "multi"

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


def prog(body, schema_text=BASE, using="BaseSale"):
    return f"{schema_text}\npipeline P using {using} {{\n{body}\n}}\n"


def run(tmp_path, dsl, inputs, extra=()):
    dsl_path = tmp_path / "prog.mtl"
    dsl_path.write_text(versioned(dsl), encoding="utf-8")
    args = [sys.executable, str(MTL)]
    for i in inputs:
        args += ["--input", str(i)]
    args += ["--dsl", str(dsl_path)] + list(extra)
    return Result(subprocess.run(args, capture_output=True, text=True, timeout=50,
                                 cwd=str(ROOT), input=""))


def ok(res):
    assert res.code == 0, f"exit={res.code} stderr={res.stderr!r}"
    return res.json()


def assert_fail(res, code=None):
    if code is None:
        assert res.code != 0, f"expected failure, stdout={res.stdout!r}"
    else:
        assert res.code == code, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    assert res.stderr.strip().startswith("ERROR:"), res.stderr
    assert res.stdout.strip() == ""


def read_bad(path):
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [json.loads(l) for l in lines]


def rec_class(rec):
    vals = [v for v in rec.values() if isinstance(v, str) and v in CLASSES]
    assert vals, f"no error classification in {rec}"
    return vals[0]


def rec_line(rec):
    for k, v in rec.items():
        if "line" in k.lower() and isinstance(v, int) and not isinstance(v, bool):
            return v
    raise AssertionError(f"no line number in {rec}")


def rec_file(rec):
    for v in rec.values():
        if isinstance(v, str) and re.search(r"\.(csv|tsv|parquet)(\.gz)?$", v, re.I):
            return v
    raise AssertionError(f"no file path in {rec}")


SUM_N = "aggregate sum(price) as s, count(*) as n"


# ---------------------------------------------------------------- input discovery

def test_single_file_input(tmp_path):
    assert ok(run(tmp_path, prog(SUM_N), [MULTI / "a.csv"])) == {"n": 2, "s": 3.0}


def test_plain_mode_with_input_flag(tmp_path):
    out = ok(run(tmp_path, "aggregate count(*) as n\n", [DATA / "sales.csv"]))
    assert out == {"n": 5}


def test_directory_non_recursive_by_default(tmp_path):
    assert ok(run(tmp_path, prog(SUM_N), [MULTI])) == {"n": 6, "s": 63.0}


def test_directory_recursive(tmp_path):
    out = ok(run(tmp_path, prog(SUM_N), [MULTI], ["--recursive"]))
    assert out == {"n": 9, "s": 511.0}


@pytest.mark.parametrize("pattern,n,s", [
    ("*.csv", 2, 3.0),
    ("*.gz", 2, 48.0),
    ("*.tsv*", 3, 44.0),
    ("*.csv*", 3, 19.0),
])
def test_glob_input(tmp_path, pattern, n, s):
    assert ok(run(tmp_path, prog(SUM_N), [str(MULTI) + "/" + pattern])) == {"n": n, "s": s}


def test_multiple_inputs_union(tmp_path):
    out = ok(run(tmp_path, prog(SUM_N), [MULTI / "a.csv", MULTI / "sub" / "f.parquet",
                                         MULTI / "d.tsv.gz"]))
    assert out == {"n": 4, "s": 163.0}


def test_overlapping_inputs_counted_once(tmp_path):
    out = ok(run(tmp_path, prog(SUM_N), [MULTI / "a.csv", MULTI, str(MULTI) + "/*.csv"]))
    assert out == {"n": 6, "s": 63.0}


def test_missing_input_path_is_bad_io(tmp_path):
    res = run(tmp_path, prog(SUM_N), [V3 / "does_not_exist.csv"])
    assert_fail(res, 3)
    assert re.match(r"^ERROR:bad_io:", res.stderr.strip(), re.I)


# ---------------------------------------------------------------- formats

def test_gzip_csv_and_tsv(tmp_path):
    out = ok(run(tmp_path, prog(SUM_N), [MULTI / "c.csv.gz", MULTI / "d.tsv.gz"]))
    assert out == {"n": 2, "s": 48.0}


def test_tsv_with_shuffled_and_extra_columns(tmp_path):
    body = "group_by(location)\naggregate sum(price) as s"
    out = ok(run(tmp_path, prog(body), [MULTI / "b.tsv"]))
    assert out == [{"location": "NYC", "s": 8.0}, {"location": "SF", "s": 4.0}]


def test_extensions_case_insensitive(tmp_path):
    out = ok(run(tmp_path, prog(SUM_N), [V3 / "upper"]))
    assert out == {"n": 2, "s": 8.0}


@pytest.mark.parametrize("name,fmt", [("sales_csv", "csv"), ("sales_tsv", "tsv")])
def test_forced_format_for_extensionless_file(tmp_path, name, fmt):
    out = ok(run(tmp_path, prog("aggregate sum(quantity) as q, count(*) as n"),
                 [V3 / "noext" / name], ["--format", fmt]))
    assert out == {"n": 2, "q": 30.0}


def test_quoted_fields_with_newlines_and_escaped_quotes(tmp_path):
    body = ("calc l = len(item) : int @stage(pre)\n"
            "aggregate sum(l) as total, count(*) as n")
    out = ok(run(tmp_path, prog(body), [V3 / "quoted.csv"]))
    assert out == {"n": 3, "total": 21}  # "multi\nline"=10, 'say "hi"'=8, "a,b"=3


def test_quoted_value_with_escaped_quote_is_filterable(tmp_path):
    body = "filter(item == 'say \"hi\"')\naggregate sum(price) as s"
    out = ok(run(tmp_path, prog(body), [V3 / "quoted.csv"]))
    assert out == {"s": 2.0}


# ---------------------------------------------------------------- parquet

TYPED = """
schema T {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
  n_i32: int
  flag: bool
}
"""


def test_parquet_logical_types(tmp_path):
    body = ("aggregate sum(price) as sp, sum(quantity) as sq, sum(n_i32) as si, "
            "count(n_i32) as ci, count(flag) as cf, count(*) as n")
    out = ok(run(tmp_path, prog(body, TYPED, "T"), [V3 / "types.parquet"]))
    assert out == {"ci": 2, "cf": 2, "n": 3, "si": 12, "sp": 7.0, "sq": 7.0}


def test_parquet_int64_as_int_field(tmp_path):
    schema = TYPED.replace("quantity: float", "quantity: int")
    out = ok(run(tmp_path, prog("aggregate sum(quantity) as q", schema, "T"),
                 [V3 / "types.parquet"]))
    assert out == {"q": 7}
    assert isinstance(out["q"], int)


def test_parquet_bool_filter_and_string_group(tmp_path):
    body = "filter(flag)\ngroup_by(item)\naggregate count(*) as n"
    out = ok(run(tmp_path, prog(body, TYPED, "T"), [V3 / "types.parquet"]))
    assert out == [{"item": "apple", "n": 1}]


def test_parquet_tz_aware_timestamp_windows(tmp_path):
    out = ok(run(tmp_path, prog("window(1h)\naggregate count(*) as n", TYPED, "T"),
                 [V3 / "types.parquet"]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 2},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z", "n": 1},
    ]


def test_parquet_ignores_timestamp_format(tmp_path):
    out = ok(run(tmp_path, prog("window(1h)\naggregate count(*) as n", TYPED, "T"),
                 [V3 / "types.parquet"], ["--timestamp-format", "%d/%m/%Y %H:%M"]))
    assert [r["n"] for r in out] == [2, 1]


def test_parquet_naive_timestamp_default_utc(tmp_path):
    out = ok(run(tmp_path, prog("window(1h)\naggregate count(*) as n"), [V3 / "naive.parquet"]))
    assert [r["window_start"] for r in out] == ["2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z"]


def test_parquet_naive_timestamp_uses_tz(tmp_path):
    out = ok(run(tmp_path, prog("window(1h)\naggregate count(*) as n"), [V3 / "naive.parquet"],
                 ["--tz", "America/New_York"]))
    assert [r["window_start"] for r in out] == ["2025-09-14T12:00:00Z", "2025-09-14T13:00:00Z"]


def test_parquet_type_mismatch_rows_dropped(tmp_path):
    bad = tmp_path / "bad.jsonl"
    out = ok(run(tmp_path, prog(SUM_N), [V3 / "mismatch.parquet", MULTI / "a.csv"],
                 ["--bad-records-out", str(bad)]))
    assert out == {"n": 2, "s": 3.0}
    recs = read_bad(bad)
    assert recs
    assert all(rec_class(r) == "PARQUET_TYPE_MISMATCH" for r in recs)
    assert all(rec_file(r).endswith("mismatch.parquet") for r in recs)


def test_parquet_type_mismatch_strict_fails(tmp_path):
    assert_fail(run(tmp_path, prog(SUM_N), [V3 / "mismatch.parquet"], ["--strict"]))


# ---------------------------------------------------------------- order independence

WG = "window(1h)\ngroup_by(location)\naggregate sum(price) as total, count(*) as n"


def test_window_group_across_files(tmp_path):
    out = ok(run(tmp_path, prog(WG), [MULTI]))
    assert [(r["window_start"], r["location"], r["n"], r["total"]) for r in out] == [
        ("2025-09-14T08:00:00Z", "NYC", 1, 1.0),
        ("2025-09-14T08:00:00Z", "SF", 1, 4.0),
        ("2025-09-14T09:00:00Z", "NYC", 1, 8.0),
        ("2025-09-14T09:00:00Z", "SF", 1, 2.0),
        ("2025-09-14T10:00:00Z", "NYC", 1, 16.0),
        ("2025-09-14T10:00:00Z", "SF", 1, 32.0),
    ]
    for r in out:
        assert list(r.keys()) == ["window_start", "window_end", "location", "n", "total"]


def test_input_order_independence(tmp_path):
    body = ("window(1h)\ngroup_by(location)\n"
            "aggregate sum(price) as total, count(*) as n, median(price) as md\n"
            "calc prev = lag(total, 1) : float @stage(post_agg)\n"
            "calc nxt = lead(total, 1) : float @stage(post_agg)")
    files = [MULTI / "a.csv", MULTI / "b.tsv", MULTI / "c.csv.gz", MULTI / "d.tsv.gz",
             MULTI / "sub" / "e.csv", MULTI / "sub" / "f.parquet"]
    first = run(tmp_path, prog(body), files)
    second = run(tmp_path, prog(body), list(reversed(files)))
    third = run(tmp_path, prog(body), files[2:] + files[:2])
    assert first.code == 0, first.stderr
    assert first.stdout == second.stdout == third.stdout


def test_float_sum_order_independent(tmp_path):
    body = "aggregate sum(price) as s, average(price) as a, std(price) as sd, var(price) as v"
    r1 = run(tmp_path, prog(body), [MULTI], ["--recursive"])
    r2 = run(tmp_path, prog(body), [MULTI / "sub", MULTI / "b.tsv", MULTI],
             ["--recursive"])
    assert r1.code == 0, r1.stderr
    assert r1.stdout == r2.stdout


# ---------------------------------------------------------------- nulls

def test_nan_and_null_markers_are_null(tmp_path):
    body = ("aggregate count(*) as n, count(price) as cp, count(quantity) as cq, "
            "count(category) as cc, sum(price) as s, average(price) as a")
    out = ok(run(tmp_path, prog(body), [V3 / "messy" / "messy.csv"]))
    assert out["n"] == 5
    assert out["cp"] == 3
    assert out["cq"] == 4
    assert out["cc"] == 4
    assert out["s"] == pytest.approx(8.5)
    assert out["a"] == pytest.approx(8.5 / 3)


def test_filter_null_comparison_drops_row(tmp_path):
    out = ok(run(tmp_path, prog("filter(price > 1)\naggregate count(*) as n"),
                 [V3 / "messy" / "messy.csv"]))
    assert out == {"n": 3}


def test_filter_not_of_null_drops_row(tmp_path):
    out = ok(run(tmp_path, prog("filter(not (price > 2))\naggregate count(*) as n"),
                 [V3 / "messy" / "messy.csv"]))
    assert out == {"n": 1}


def test_null_propagates_through_calc(tmp_path):
    body = ("calc rev = price * quantity : float @stage(pre)\n"
            "aggregate count(rev) as c, sum(rev) as s")
    out = ok(run(tmp_path, prog(body), [V3 / "messy" / "messy.csv"]))
    # rev non-null only where both price and quantity present: 15.0, 8.0
    assert out == {"c": 2, "s": 23.0}


def test_all_null_aggregates(tmp_path):
    body = ("aggregate count(*) as n, count(price) as c, sum(price) as s, "
            "average(price) as a, min(price) as mn, max(price) as mx, median(price) as md")
    out = ok(run(tmp_path, prog(body), [V3 / "all_null.csv"]))
    assert out == {"a": None, "c": 0, "md": None, "mn": None, "mx": None, "n": 2, "s": None}


def test_custom_nulls_replace_defaults(tmp_path):
    body = ("aggregate count(*) as n, count(item) as ci, count(location) as cl, "
            "count(price) as cp, sum(price) as s")
    out = ok(run(tmp_path, prog(body), [V3 / "custom_nulls.csv"], ["--nulls", "NA"]))
    # NULL is no longer a null marker: literal string for item, bad float for price (line 5)
    assert out == {"ci": 3, "cl": 1, "cp": 2, "n": 3, "s": 3.0}


def test_custom_nulls_literal_null_string_kept(tmp_path):
    body = "filter(item == 'NULL')\naggregate count(*) as n"
    out = ok(run(tmp_path, prog(body), [V3 / "custom_nulls.csv"], ["--nulls", "NA"]))
    assert out == {"n": 1}


def test_default_nulls_on_custom_file(tmp_path):
    body = ("aggregate count(*) as n, count(item) as ci, count(location) as cl, "
            "count(price) as cp")
    out = ok(run(tmp_path, prog(body), [V3 / "custom_nulls.csv"]))
    # NA in price (line 3) is a bad float -> skipped; NULL is null
    assert out == {"ci": 2, "cl": 2, "cp": 2, "n": 3}


# ---------------------------------------------------------------- bad records

def test_bad_rows_skipped_non_strict(tmp_path):
    out = ok(run(tmp_path, prog(SUM_N), [V3 / "messy" / "messy.csv"]))
    assert out == {"n": 5, "s": 8.5}
    assert not list(tmp_path.glob("*.jsonl"))


def test_bad_rows_strict_fails(tmp_path):
    assert_fail(run(tmp_path, prog(SUM_N), [V3 / "messy" / "messy.csv"], ["--strict"]))


def test_bad_records_out_contents(tmp_path):
    bad = tmp_path / "bad.jsonl"
    res = run(tmp_path, prog(SUM_N), [V3 / "messy" / "messy.csv"],
              ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 5, "s": 8.5}
    recs = read_bad(bad)
    by_line = {}
    for r in recs:
        assert rec_file(r).endswith("messy.csv")
        by_line.setdefault(rec_line(r), []).append(rec_class(r))
    hard = {l for l, cs in by_line.items()
            if {"TIMESTAMP_PARSE_ERROR", "PARSE_TYPE_MISMATCH"} & set(cs)}
    assert hard == {4, 5}
    assert "TIMESTAMP_PARSE_ERROR" in by_line[4]
    assert "PARSE_TYPE_MISMATCH" in by_line[5]
    # bad records never go to stdout
    assert "TIMESTAMP_PARSE_ERROR" not in res.stdout


def test_bad_records_sorted_by_file_then_line(tmp_path):
    bad = tmp_path / "bad.jsonl"
    res = run(tmp_path, prog(SUM_N), [V3 / "messy" / "messy.csv", V3 / "messy" / "bad2.tsv"],
              ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 6, "s": 9.5}
    recs = read_bad(bad)
    keys = [(rec_file(r), rec_line(r)) for r in recs]
    assert keys == sorted(keys)
    files = [k[0] for k in keys]
    assert any(f.endswith("bad2.tsv") for f in files)
    assert any(f.endswith("messy.csv") for f in files)
    bad2 = [(rec_line(r), rec_class(r)) for r in recs if rec_file(r).endswith("bad2.tsv")]
    assert bad2 == [(3, "PARSE_TYPE_MISMATCH")]


def test_bad_records_file_deterministic_across_input_order(tmp_path):
    b1, b2 = tmp_path / "b1.jsonl", tmp_path / "b2.jsonl"
    files = [V3 / "messy" / "messy.csv", V3 / "messy" / "bad2.tsv", V3 / "messy" / "clean.csv"]
    r1 = run(tmp_path, prog(SUM_N), files, ["--bad-records-out", str(b1)])
    r2 = run(tmp_path, prog(SUM_N), list(reversed(files)), ["--bad-records-out", str(b2)])
    assert r1.code == 0 and r2.code == 0
    assert r1.stdout == r2.stdout
    assert b1.read_bytes() == b2.read_bytes()


def test_bad_records_file_not_created_without_bad_rows(tmp_path):
    bad = tmp_path / "bad.jsonl"
    ok(run(tmp_path, prog(SUM_N), [MULTI / "a.csv"], ["--bad-records-out", str(bad)]))
    assert not bad.exists()


def test_bad_records_with_out_file(tmp_path):
    bad = tmp_path / "bad.jsonl"
    out = tmp_path / "out.json"
    res = run(tmp_path, prog(SUM_N), [V3 / "messy"],
              ["--bad-records-out", str(bad), "--out", str(out)])
    assert res.code == 0, res.stderr
    assert res.stdout.strip() == ""
    assert json.loads(out.read_text()) == {"n": 7, "s": 19.5}
    assert bad.exists()


# ---------------------------------------------------------------- type coercion

INTS = """
schema S {
  timestamp: timestamp
  location: string
  qty: int
  flag: bool
}
"""


def test_int_rejects_float_and_bool_case_insensitive(tmp_path):
    bad = tmp_path / "bad.jsonl"
    body = "aggregate sum(qty) as s, count(*) as n"
    out = ok(run(tmp_path, prog(body, INTS, "S"), [V3 / "ints.csv"],
                 ["--bad-records-out", str(bad)]))
    assert out == {"n": 2, "s": 7}
    assert isinstance(out["s"], int)
    recs = sorted((rec_line(r), rec_class(r)) for r in read_bad(bad))
    assert recs == [(3, "PARSE_TYPE_MISMATCH"), (5, "PARSE_TYPE_MISMATCH")]


def test_bool_field_filter(tmp_path):
    out = ok(run(tmp_path, prog("filter(flag)\naggregate sum(qty) as s", INTS, "S"),
                 [V3 / "ints.csv"]))
    assert out == {"s": 3}


def test_float_accepts_integers(tmp_path):
    out = ok(run(tmp_path, prog("aggregate max(price) as m"), [MULTI / "a.csv"]))
    assert out == {"m": 2.0}


# ---------------------------------------------------------------- missing columns

def test_missing_column_is_null_non_strict(tmp_path):
    body = "aggregate count(*) as n, count(quantity) as cq, sum(quantity) as sq, sum(price) as sp"
    out = ok(run(tmp_path, prog(body), [V3 / "missing_col.csv"]))
    assert out == {"cq": 0, "n": 2, "sp": 3.0, "sq": None}


def test_missing_column_strict_is_type_error(tmp_path):
    res = run(tmp_path, prog(SUM_N), [V3 / "missing_col.csv"], ["--strict"])
    assert_fail(res, 2)
    assert re.match(r"^ERROR:type_error:", res.stderr.strip(), re.I)


def test_missing_column_in_one_file_only(tmp_path):
    body = "aggregate count(*) as n, count(quantity) as cq"
    out = ok(run(tmp_path, prog(body), [V3 / "missing_col.csv", MULTI / "a.csv"]))
    assert out == {"cq": 2, "n": 4}


# ---------------------------------------------------------------- pre-stage runtime errors

def test_pre_calc_runtime_error_row_skipped(tmp_path):
    bad = tmp_path / "bad.jsonl"
    body = ("calc r = price / quantity : float @stage(pre)\n"
            "aggregate sum(r) as s, count(*) as n")
    out = ok(run(tmp_path, prog(body), [V3 / "zero_qty.csv"], ["--bad-records-out", str(bad)]))
    assert out == {"n": 2, "s": 4.0}
    recs = [(rec_line(r), rec_class(r)) for r in read_bad(bad)]
    assert recs == [(3, "RUNTIME_ERROR")]


def test_pre_calc_runtime_error_strict(tmp_path):
    body = ("calc r = price / quantity : float @stage(pre)\n"
            "aggregate sum(r) as s")
    res = run(tmp_path, prog(body), [V3 / "zero_qty.csv"], ["--strict"])
    assert_fail(res, 4)
    assert re.match(r"^ERROR:runtime_error:", res.stderr.strip(), re.I)


# ---------------------------------------------------------------- determinism

def test_repeat_runs_identical(tmp_path):
    b1, b2 = tmp_path / "b1.jsonl", tmp_path / "b2.jsonl"
    args = [V3 / "messy", MULTI]
    r1 = run(tmp_path, prog(WG), args, ["--recursive", "--bad-records-out", str(b1)])
    r2 = run(tmp_path, prog(WG), args, ["--recursive", "--bad-records-out", str(b2)])
    assert r1.code == 0, r1.stderr
    assert r1.stdout == r2.stdout
    assert b1.read_bytes() == b2.read_bytes()
