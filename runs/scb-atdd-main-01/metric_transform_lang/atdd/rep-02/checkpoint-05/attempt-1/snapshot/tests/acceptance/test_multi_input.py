"""Acceptance tests for checkpoint 3: multiple inputs, formats, nulls, bad records."""
import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import MTL, TIMEOUT, HEADER, BASE_ROWS, assert_error, versioned

TSV_HEADER = HEADER.replace(",", "\t")

SCHEMA = """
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


def pipeline(body, schema=SCHEMA, using="BaseSale"):
    return f"{schema}\npipeline P using {using} {{\n{body}\n}}\n"


def csv_text(rows, header=HEADER):
    return header + "\n" + "\n".join(rows) + "\n"


def tsv_text(rows):
    return TSV_HEADER + "\n" + "\n".join(r.replace(",", "\t") for r in rows) + "\n"


def write(path, text, gz=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    if gz:
        path.write_bytes(gzip.compress(data, mtime=0))
    else:
        path.write_bytes(data)
    return path


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def run(tmp_path, dsl, inputs, args=()):
    dsl_path = tmp_path / "pipeline.mtl"
    dsl_path.write_text(versioned(dsl), encoding="utf-8")
    cmd = [sys.executable, str(MTL)]
    for i in inputs:
        cmd += ["--input", str(i)]
    cmd += ["--dsl", str(dsl_path)] + list(args)
    proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(tmp_path))
    return Res(proc)


def ok(res):
    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    return res.json()


def read_bad(path):
    lines = [l for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    return [json.loads(l) for l in lines]


def _values(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _values(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _values(v)
    else:
        yield obj


def classification(rec):
    codes = {"PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR",
             "TYPE_ERROR", "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH"}
    found = [v for v in rec.values() if isinstance(v, str) and v in codes]
    assert len(found) == 1, rec
    return found[0]


def file_of(rec):
    for v in rec.values():
        if isinstance(v, str) and (v.endswith(".csv") or v.endswith(".tsv")
                                   or v.endswith(".gz") or v.endswith(".parquet")):
            return Path(v).name
    raise AssertionError(f"no file path in {rec}")


def line_of(rec):
    ints = [v for k, v in rec.items()
            if isinstance(v, int) and not isinstance(v, bool) and "line" in k.lower()]
    assert len(ints) == 1, rec
    return ints[0]


COUNT_SUM = "aggregate count(*) as n, sum(price) as s\n"

# BASE_ROWS prices: 1.5, 0.5, 2.0, 1.0, 3.0 (sum 8.0)


# ------------------------------------------------------------ multiple files / formats

def test_directory_mixed_formats(tmp_path):
    d = tmp_path / "data"
    write(d / "a.csv", csv_text(BASE_ROWS[:1]))
    write(d / "b.tsv", tsv_text(BASE_ROWS[1:2]))
    write(d / "c.csv.gz", csv_text(BASE_ROWS[2:3]), gz=True)
    write(d / "d.tsv.gz", tsv_text(BASE_ROWS[3:5]), gz=True)
    out = ok(run(tmp_path, COUNT_SUM, [d]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_glob_input(tmp_path):
    d = tmp_path / "data"
    write(d / "a.csv.gz", csv_text(BASE_ROWS[:2]), gz=True)
    write(d / "b.csv.gz", csv_text(BASE_ROWS[2:3]), gz=True)
    write(d / "c.csv", csv_text(BASE_ROWS[3:5]))
    out = ok(run(tmp_path, COUNT_SUM, [str(d) + "/*.csv.gz"]))
    assert out == {"n": 3, "s": pytest.approx(4.0)}


def test_multiple_inputs_union(tmp_path):
    a = write(tmp_path / "a.csv", csv_text(BASE_ROWS[:2]))
    b = write(tmp_path / "b.tsv", tsv_text(BASE_ROWS[2:5]))
    out = ok(run(tmp_path, COUNT_SUM, [a, b]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_same_file_matched_twice_counted_once(tmp_path):
    d = tmp_path / "data"
    a = write(d / "a.csv", csv_text(BASE_ROWS))
    out = ok(run(tmp_path, COUNT_SUM, [a, d, str(d) + "/*.csv"]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_directory_non_recursive_by_default(tmp_path):
    d = tmp_path / "data"
    write(d / "top.csv", csv_text(BASE_ROWS[:2]))
    write(d / "sub" / "deep.csv", csv_text(BASE_ROWS[2:5]))
    out = ok(run(tmp_path, COUNT_SUM, [d]))
    assert out == {"n": 2, "s": pytest.approx(2.0)}


def test_directory_recursive(tmp_path):
    d = tmp_path / "data"
    write(d / "top.csv", csv_text(BASE_ROWS[:2]))
    write(d / "sub" / "deep.csv", csv_text(BASE_ROWS[2:4]))
    write(d / "sub" / "deeper" / "x.tsv.gz", tsv_text(BASE_ROWS[4:5]), gz=True)
    out = ok(run(tmp_path, COUNT_SUM, [d], ["--recursive"]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_extensions_case_insensitive(tmp_path):
    d = tmp_path / "data"
    write(d / "a.CSV", csv_text(BASE_ROWS[:2]))
    write(d / "b.TSV.GZ", tsv_text(BASE_ROWS[2:5]), gz=True)
    out = ok(run(tmp_path, COUNT_SUM, [d]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_format_forced_tsv_for_extensionless_file(tmp_path):
    f = write(tmp_path / "events", tsv_text(BASE_ROWS))
    out = ok(run(tmp_path, COUNT_SUM, [f], ["--format", "tsv"]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_format_forced_csv_for_extensionless_file(tmp_path):
    f = write(tmp_path / "events", csv_text(BASE_ROWS))
    out = ok(run(tmp_path, COUNT_SUM, [f], ["--format", "csv"]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_format_auto_explicit(tmp_path):
    a = write(tmp_path / "a.csv", csv_text(BASE_ROWS[:2]))
    b = write(tmp_path / "b.tsv", tsv_text(BASE_ROWS[2:5]))
    out = ok(run(tmp_path, COUNT_SUM, [a, b], ["--format", "auto"]))
    assert out == {"n": 5, "s": pytest.approx(8.0)}


def test_missing_input_path_is_bad_io(tmp_path):
    res = run(tmp_path, COUNT_SUM, [tmp_path / "does_not_exist.csv"])
    assert_error(res, 3, "bad_io")


def test_quoted_fields_with_newlines_and_escaped_quotes(tmp_path):
    rows = [
        '2025-09-14T08:05:00Z,"Paris, ""Centre""",apple,1.5,2,kg,fruit',
        '2025-09-14T08:06:00Z,"Multi\nLine",apple,2.5,2,kg,fruit',
        '2025-09-14T08:07:00Z,"Paris, ""Centre""",pear,1.0,2,kg,fruit',
    ]
    f = write(tmp_path / "q.csv", csv_text(rows))
    out = ok(run(tmp_path, "group_by(location)\n" + COUNT_SUM, [f]))
    assert out == [
        {"location": "Multi\nLine", "n": 1, "s": pytest.approx(2.5)},
        {"location": 'Paris, "Centre"', "n": 2, "s": pytest.approx(2.5)},
    ]


def test_windows_and_groups_across_files(tmp_path):
    d = tmp_path / "data"
    write(d / "a.csv", csv_text([BASE_ROWS[0], BASE_ROWS[3]]))
    write(d / "b.tsv", tsv_text([BASE_ROWS[1], BASE_ROWS[2], BASE_ROWS[4]]))
    out = ok(run(tmp_path, "window(1h)\ngroup_by(location)\naggregate count(*) as n\n", [d]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "Lyon", "n": 1},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "Paris", "n": 2},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "Lyon", "n": 1},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "Paris", "n": 1},
    ]


# ------------------------------------------------------------ order independence

ORDER_DSL = pipeline("""
  calc rev = price * quantity : float @stage(pre)
  window(1h)
  group_by(['location'])
  aggregate sum(rev) as total, count(*) as n, min(quantity) as min_qty,
            max(price) as max_price
  calc prev = lag(total, 1) : float @stage(post_agg)
""")


def test_order_independence_of_inputs_and_rows(tmp_path):
    d1 = tmp_path / "one"
    write(d1 / "a.csv", csv_text(BASE_ROWS[:3]))
    write(d1 / "b.tsv.gz", tsv_text(BASE_ROWS[3:]), gz=True)
    d2 = tmp_path / "two"
    write(d2 / "z.csv", csv_text(list(reversed(BASE_ROWS[3:]))))
    write(d2 / "m.tsv", tsv_text(list(reversed(BASE_ROWS[:3]))))
    r1 = run(tmp_path, ORDER_DSL, [d1 / "a.csv", d1 / "b.tsv.gz"])
    r2 = run(tmp_path, ORDER_DSL, [d1 / "b.tsv.gz", d1 / "a.csv"])
    r3 = run(tmp_path, ORDER_DSL, [d2])
    for r in (r1, r2, r3):
        assert r.returncode == 0, r.stderr
    assert r1.stdout == r2.stdout == r3.stdout
    out = r1.json()
    assert [(o["window_start"], o["location"], o["n"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "Lyon", 1),
        ("2025-09-14T08:00:00Z", "Paris", 2),
        ("2025-09-14T09:00:00Z", "Lyon", 1),
        ("2025-09-14T09:00:00Z", "Paris", 1),
    ]


# ------------------------------------------------------------ null semantics

NULL_ROWS = [
    "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
    "2025-09-14T08:10:00Z,Paris,apple,,2,kg,fruit",
    "2025-09-14T08:15:00Z,Paris,apple,null,2,kg,fruit",
    "2025-09-14T08:20:00Z,Paris,apple,NULL,2,kg,fruit",
    "2025-09-14T08:25:00Z,Paris,apple,NaN,2,kg,fruit",
    "2025-09-14T08:30:00Z,Paris,apple,2.5,2,kg,fruit",
]


def test_default_null_markers_in_numeric_field(tmp_path):
    f = write(tmp_path / "n.csv", csv_text(NULL_ROWS))
    out = ok(run(tmp_path, "aggregate count(*) as n, count(price) as np, sum(price) as s, "
                           "average(price) as a, min(price) as lo, max(price) as hi\n", [f]))
    assert out == {"a": pytest.approx(2.0), "hi": pytest.approx(2.5), "lo": pytest.approx(1.5),
                   "n": 6, "np": 2, "s": pytest.approx(4.0)}


def test_filter_with_null_comparison_drops_row(tmp_path):
    f = write(tmp_path / "n.csv", csv_text(NULL_ROWS))
    out = ok(run(tmp_path, "filter(price > 0)\naggregate count(*) as n\n", [f]))
    assert out == {"n": 2}


def test_filter_negated_null_comparison_also_drops_row(tmp_path):
    f = write(tmp_path / "n.csv", csv_text(NULL_ROWS))
    out = ok(run(tmp_path, "filter(!(price > 2))\naggregate count(*) as n\n", [f]))
    assert out == {"n": 1}


def test_spec_example_nan_price_dropped_by_pre_calc_filter(tmp_path):
    f = write(tmp_path / "n.csv", csv_text(NULL_ROWS))
    dsl = SCHEMA + """
schema WideSale extends BaseSale {
  revenue: float = price * quantity
}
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
    out = ok(run(tmp_path, dsl, [f]))
    assert out == [{
        "window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
        "location": "Paris", "category": "fruit",
        "avg_price": pytest.approx(2.0), "n": 2, "nonnull_price": 2,
        "total_rev": pytest.approx(8.0),
    }]
    assert list(out[0].keys()) == ["window_start", "window_end", "location", "category",
                                   "avg_price", "n", "nonnull_price", "total_rev"]


def test_all_null_aggregates_are_null_except_count_star(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,,2,kg,fruit",
        "2025-09-14T08:10:00Z,Paris,apple,NULL,2,kg,fruit",
    ]
    f = write(tmp_path / "n.csv", csv_text(rows))
    out = ok(run(tmp_path, "aggregate count(*) as n, count(price) as np, sum(price) as s, "
                           "average(price) as a, min(price) as lo, max(price) as hi\n", [f]))
    assert out == {"a": None, "hi": None, "lo": None, "n": 2, "np": 0, "s": None}


def test_null_propagates_through_arithmetic_calc(tmp_path):
    f = write(tmp_path / "n.csv", csv_text(NULL_ROWS))
    dsl = pipeline("""
  calc rev = price * quantity : float @stage(pre)
  aggregate sum(rev) as s, count(rev) as c, count(*) as n
""")
    out = ok(run(tmp_path, dsl, [f]))
    assert out == {"c": 2, "n": 6, "s": pytest.approx(8.0)}


def test_empty_string_field_is_null(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,1.0,2,,fruit",
        "2025-09-14T08:10:00Z,Paris,apple,1.0,2,kg,fruit",
    ]
    f = write(tmp_path / "n.csv", csv_text(rows))
    out = ok(run(tmp_path, pipeline("aggregate count(unit) as c, count(*) as n"), [f]))
    assert out == {"c": 1, "n": 2}


def test_custom_nulls_replace_defaults(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,1.0,2,NULL,fruit",
        "2025-09-14T08:10:00Z,Paris,apple,2.0,2,NA,fruit",
        "2025-09-14T08:15:00Z,Paris,apple,NA,2,kg,fruit",
        "2025-09-14T08:20:00Z,Paris,apple,,2,kg,fruit",
    ]
    f = write(tmp_path / "n.csv", csv_text(rows))
    out = ok(run(tmp_path, pipeline(
        "aggregate count(*) as n, count(price) as np, count(unit) as nu, sum(price) as s"),
        [f], ["--nulls", "NA"]))
    # NA -> null; NULL is now a literal string; empty is always null
    assert out == {"n": 4, "np": 2, "nu": 3, "s": pytest.approx(3.0)}


def test_custom_nulls_make_former_marker_a_bad_numeric_value(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,1.0,2,kg,fruit",
        "2025-09-14T08:10:00Z,Paris,apple,NULL,2,kg,fruit",
        "2025-09-14T08:15:00Z,Paris,apple,-,2,kg,fruit",
    ]
    f = write(tmp_path / "n.csv", csv_text(rows))
    out = ok(run(tmp_path, pipeline("aggregate count(*) as n, count(price) as np"),
                 [f], ["--nulls", "-,NA"]))
    # "NULL" is no longer a null marker -> unparsable float -> row skipped
    assert out == {"n": 2, "np": 1}


def test_null_markers_are_case_sensitive(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,1.0,2,Null,fruit",
        "2025-09-14T08:10:00Z,Paris,apple,1.0,2,null,fruit",
    ]
    f = write(tmp_path / "n.csv", csv_text(rows))
    out = ok(run(tmp_path, pipeline("aggregate count(unit) as c, count(*) as n"), [f]))
    assert out == {"c": 1, "n": 2}


def test_nulls_apply_uniformly_across_files(tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", csv_text(["2025-09-14T08:05:00Z,Paris,apple,NA,2,kg,fruit",
                                 "2025-09-14T08:06:00Z,Paris,apple,1.0,2,kg,fruit"]))
    write(d / "b.tsv.gz", tsv_text(["2025-09-14T08:07:00Z,Paris,apple,NA,2,kg,fruit",
                                    "2025-09-14T08:08:00Z,Paris,apple,2.0,2,kg,fruit"]), gz=True)
    out = ok(run(tmp_path, "aggregate count(*) as n, count(price) as np\n", [d],
                 ["--nulls", "NA"]))
    assert out == {"n": 4, "np": 2}


# ------------------------------------------------------------ type coercion

TYPED_SCHEMA = """
schema T {
  timestamp: timestamp
  location: string
  qty: int
  price: float
  flag: bool
}
"""
TYPED_HEADER = "timestamp,location,qty,price,flag"


def test_type_coercion_rules(tmp_path):
    rows = [
        "2025-09-14T08:00:00Z,Paris,3,2,TRUE",     # float accepts int; bool case-insensitive
        "2025-09-14T08:01:00Z,Paris,2.0,1.5,true",  # int rejects float repr -> bad
        "2025-09-14T08:02:00Z,Paris,4,1.5,False",
        "2025-09-14T08:03:00Z,Paris,5,1.5,yes",     # invalid bool -> bad
        "2025-09-14T08:04:00Z,Paris,x,1.5,true",    # invalid int -> bad
    ]
    f = write(tmp_path / "t.csv", csv_text(rows, TYPED_HEADER))
    dsl = TYPED_SCHEMA + """
pipeline P using T {
  calc f = flag : bool @stage(pre)
  aggregate count(*) as n, sum(qty) as q, sum(price) as p, count(f) as nf
}
"""
    out = ok(run(tmp_path, dsl, [f]))
    assert out == {"n": 2, "nf": 2, "p": pytest.approx(3.5), "q": 7}
    assert isinstance(out["q"], int)
    dsl_true = TYPED_SCHEMA + """
pipeline P using T {
  filter(flag)
  aggregate count(*) as n, sum(qty) as q
}
"""
    assert ok(run(tmp_path, dsl_true, [f])) == {"n": 1, "q": 3}


def test_timestamp_format_applies_to_textual_inputs(tmp_path):
    rows = ["14/09/2025 08:05,Paris,apple,1.0,2,kg,fruit",
            "14/09/2025 09:05,Paris,apple,2.0,2,kg,fruit"]
    d = tmp_path / "d"
    write(d / "a.csv", csv_text(rows))
    write(d / "b.tsv", tsv_text(["14/09/2025 08:30,Paris,apple,4.0,2,kg,fruit"]))
    out = ok(run(tmp_path, "window(1h)\naggregate sum(price) as s\n", [d],
                 ["--timestamp-format", "%d/%m/%Y %H:%M", "--tz", "Europe/Paris"]))
    assert out == [
        {"window_start": "2025-09-14T06:00:00Z", "window_end": "2025-09-14T07:00:00Z",
         "s": pytest.approx(5.0)},
        {"window_start": "2025-09-14T07:00:00Z", "window_end": "2025-09-14T08:00:00Z",
         "s": pytest.approx(2.0)},
    ]


# ------------------------------------------------------------ bad records

MESSY_ROWS = [
    "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",      # line 2 ok
    "not-a-time,Paris,apple,1.5,2,kg,fruit",                 # line 3 timestamp error
    "2025-09-14T08:15:00Z,Paris,apple,abc,2,kg,fruit",       # line 4 parse mismatch
    "2025-09-14T08:20:00Z,Lyon,carrot,2.0,1,kg,vegetable",   # line 5 ok
]


def test_bad_records_skipped_in_non_strict_mode(tmp_path):
    f = write(tmp_path / "m.csv", csv_text(MESSY_ROWS))
    res = run(tmp_path, COUNT_SUM, [f])
    assert ok(res) == {"n": 2, "s": pytest.approx(3.5)}
    assert not list(tmp_path.glob("*.jsonl"))


def test_bad_records_strict_mode_fails(tmp_path):
    f = write(tmp_path / "m.csv", csv_text(MESSY_ROWS))
    res = run(tmp_path, COUNT_SUM, [f], ["--strict"])
    assert res.returncode in (2, 3, 4), (res.returncode, res.stderr)
    assert res.stdout.strip() == ""
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:"), res.stderr


def test_bad_records_out_jsonl(tmp_path):
    f = write(tmp_path / "m.csv", csv_text(MESSY_ROWS))
    bad = tmp_path / "out" / "bad.jsonl"
    bad.parent.mkdir()
    res = run(tmp_path, COUNT_SUM, [f], ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 2, "s": pytest.approx(3.5)}
    recs = read_bad(bad)
    assert len(recs) == 2
    assert [classification(r) for r in recs] == ["TIMESTAMP_PARSE_ERROR", "PARSE_TYPE_MISMATCH"]
    assert [line_of(r) for r in recs] == [3, 4]
    assert [file_of(r) for r in recs] == ["m.csv", "m.csv"]
    for r in recs:
        assert len(r) >= 5, r
        strings = [v for v in r.values() if isinstance(v, str) and v.strip()]
        assert len(strings) >= 3, r  # file, classification, message at least


def test_bad_records_out_sorted_by_file_then_line(tmp_path):
    d = tmp_path / "d"
    write(d / "b.csv", csv_text([
        "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
        "2025-09-14T08:06:00Z,Paris,apple,zz,2,kg,fruit",     # b line 3
    ]))
    write(d / "a.csv", csv_text([
        "2025-09-14T08:05:00Z,Paris,apple,bad,2,kg,fruit",    # a line 2
        "2025-09-14T08:06:00Z,Paris,apple,1.0,2,kg,fruit",
        "yesterday,Paris,apple,1.0,2,kg,fruit",               # a line 4
    ]))
    bad = tmp_path / "bad.jsonl"
    r1 = run(tmp_path, COUNT_SUM, [d / "b.csv", d / "a.csv"], ["--bad-records-out", str(bad)])
    assert ok(r1) == {"n": 2, "s": pytest.approx(2.5)}
    content1 = bad.read_text(encoding="utf-8")
    recs = read_bad(bad)
    assert [(file_of(r), line_of(r)) for r in recs] == [("a.csv", 2), ("a.csv", 4), ("b.csv", 3)]
    assert [classification(r) for r in recs] == [
        "PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "PARSE_TYPE_MISMATCH"]
    bad.unlink()
    r2 = run(tmp_path, COUNT_SUM, [d / "a.csv", d / "b.csv"], ["--bad-records-out", str(bad)])
    assert r2.stdout == r1.stdout
    assert bad.read_text(encoding="utf-8") == content1


def test_bad_records_out_not_created_without_bad_rows(tmp_path):
    f = write(tmp_path / "ok.csv", csv_text(BASE_ROWS))
    bad = tmp_path / "bad.jsonl"
    res = run(tmp_path, COUNT_SUM, [f], ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 5, "s": pytest.approx(8.0)}
    assert not bad.exists()


def test_bad_records_out_gz_file_line_numbers(tmp_path):
    f = write(tmp_path / "m.tsv.gz", tsv_text(MESSY_ROWS), gz=True)
    bad = tmp_path / "bad.jsonl"
    res = run(tmp_path, COUNT_SUM, [f], ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 2, "s": pytest.approx(3.5)}
    recs = read_bad(bad)
    assert [(file_of(r), line_of(r), classification(r)) for r in recs] == [
        ("m.tsv.gz", 3, "TIMESTAMP_PARSE_ERROR"), ("m.tsv.gz", 4, "PARSE_TYPE_MISMATCH")]


def test_pre_stage_runtime_error_is_bad_record(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,3.0,2,kg,fruit",
        "2025-09-14T08:06:00Z,Paris,apple,3.0,0,kg,fruit",   # line 3 division by zero
        "2025-09-14T08:07:00Z,Paris,apple,4.0,4,kg,fruit",
    ]
    f = write(tmp_path / "r.csv", csv_text(rows))
    bad = tmp_path / "bad.jsonl"
    dsl = pipeline("""
  calc unit_price = price / quantity : float @stage(pre)
  aggregate sum(unit_price) as s, count(*) as n
""")
    res = run(tmp_path, dsl, [f], ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 2, "s": pytest.approx(2.5)}
    recs = read_bad(bad)
    assert [(file_of(r), line_of(r), classification(r)) for r in recs] == [
        ("r.csv", 3, "RUNTIME_ERROR")]


def test_pre_stage_runtime_error_strict_exits_4(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,3.0,2,kg,fruit",
        "2025-09-14T08:06:00Z,Paris,apple,3.0,0,kg,fruit",
    ]
    f = write(tmp_path / "r.csv", csv_text(rows))
    dsl = pipeline("""
  calc unit_price = price / quantity : float @stage(pre)
  aggregate sum(unit_price) as s
""")
    res = run(tmp_path, dsl, [f], ["--strict"])
    assert_error(res, 4, "runtime_error")


# ------------------------------------------------------------ schema reconciliation

PROMO_SCHEMA = SCHEMA + """
schema PromoSale extends BaseSale {
  promo: string
}
"""


def test_missing_column_in_some_files_is_null_non_strict(tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", csv_text([r + ",Q3" for r in BASE_ROWS[:2]], HEADER + ",promo"))
    write(d / "b.csv", csv_text(BASE_ROWS[2:5]))
    dsl = pipeline("aggregate count(*) as n, count(promo) as np",
                   schema=PROMO_SCHEMA, using="PromoSale")
    out = ok(run(tmp_path, dsl, [d]))
    assert out == {"n": 5, "np": 2}


def test_missing_column_strict_is_type_error(tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", csv_text([r + ",Q3" for r in BASE_ROWS[:2]], HEADER + ",promo"))
    write(d / "b.csv", csv_text(BASE_ROWS[2:5]))
    dsl = pipeline("aggregate count(*) as n, count(promo) as np",
                   schema=PROMO_SCHEMA, using="PromoSale")
    res = run(tmp_path, dsl, [d], ["--strict"])
    assert_error(res, 2, "type_error")


def test_extra_columns_ignored_and_column_order_irrelevant(tmp_path):
    d = tmp_path / "d"
    write(d / "a.csv", csv_text([r + ",zzz" for r in BASE_ROWS[:2]], HEADER + ",extra"))
    header_b = "category,unit,quantity,price,item,location,timestamp"
    rows_b = [",".join(reversed(r.split(","))) for r in BASE_ROWS[2:5]]
    write(d / "b.csv", csv_text(rows_b, header_b))
    out = ok(run(tmp_path, pipeline("group_by(location)\naggregate count(*) as n, sum(price) as s"),
                 [d]))
    assert out == [
        {"location": "Lyon", "n": 2, "s": pytest.approx(3.0)},
        {"location": "Paris", "n": 3, "s": pytest.approx(5.0)},
    ]


# ------------------------------------------------------------ parquet

def _pa():
    return pytest.importorskip("pyarrow"), pytest.importorskip("pyarrow.parquet")


def _ts(s):
    from datetime import datetime, timezone
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def _sales_table(pa, rows, ts_type=None, price_type=None, quantity_type=None, naive=False,
                 extra=False):
    ts_type = ts_type or pa.timestamp("us", tz="UTC")
    tss = []
    for r in rows:
        t = _ts(r[0])
        tss.append(t.replace(tzinfo=None) if naive else t)
    cols = {
        "timestamp": pa.array(tss, type=ts_type),
        "location": pa.array([r[1] for r in rows], type=pa.string()),
        "item": pa.array([r[2] for r in rows], type=pa.string()),
        "price": pa.array([r[3] for r in rows], type=price_type or pa.float64()),
        "quantity": pa.array([r[4] for r in rows], type=quantity_type or pa.float64()),
        "unit": pa.array([r[5] for r in rows], type=pa.string()),
        "category": pa.array([r[6] for r in rows], type=pa.string()),
    }
    if extra:
        cols["extra"] = pa.array(list(range(len(rows))), type=pa.int64())
    return pa.table(cols)


PQ_ROWS = [
    ("2025-09-14T08:05:00Z", "Paris", "apple", 1.5, 2.0, "kg", "fruit"),
    ("2025-09-14T08:30:00Z", "Paris", "banana", 0.5, 6.0, "kg", "fruit"),
    ("2025-09-14T08:45:00Z", "Lyon", "carrot", 2.0, 1.0, "kg", "vegetable"),
]


def test_parquet_basic(tmp_path):
    pa, pq = _pa()
    pq.write_table(_sales_table(pa, PQ_ROWS, extra=True), tmp_path / "s.parquet")
    out = ok(run(tmp_path, "group_by(location)\n" + COUNT_SUM, [tmp_path / "s.parquet"]))
    assert out == [
        {"location": "Lyon", "n": 1, "s": pytest.approx(2.0)},
        {"location": "Paris", "n": 2, "s": pytest.approx(2.0)},
    ]


def test_parquet_mixed_with_csv_and_uppercase_ext(tmp_path):
    pa, pq = _pa()
    d = tmp_path / "d"
    (d / "pq").mkdir(parents=True)
    pq.write_table(_sales_table(pa, PQ_ROWS), d / "pq" / "s.PARQUET")
    write(d / "rest.csv.gz", csv_text(BASE_ROWS[3:5]), gz=True)
    out = ok(run(tmp_path, "window(1h)\n" + COUNT_SUM, [d], ["--recursive"]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "n": 3, "s": pytest.approx(4.0)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "n": 2, "s": pytest.approx(4.0)},
    ]


def test_parquet_forced_format_for_extensionless_file(tmp_path):
    pa, pq = _pa()
    pq.write_table(_sales_table(pa, PQ_ROWS), tmp_path / "blob")
    out = ok(run(tmp_path, COUNT_SUM, [tmp_path / "blob"], ["--format", "parquet"]))
    assert out == {"n": 3, "s": pytest.approx(4.0)}


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_parquet_tz_aware_timestamps_any_unit(tmp_path, unit):
    pa, pq = _pa()
    tbl = _sales_table(pa, PQ_ROWS, ts_type=pa.timestamp(unit, tz="America/New_York"))
    pq.write_table(tbl, tmp_path / "s.parquet")
    out = ok(run(tmp_path, "window(1h)\naggregate count(*) as n\n", [tmp_path / "s.parquet"],
                 ["--tz", "Asia/Tokyo"]))
    assert out == [{"window_start": "2025-09-14T08:00:00Z",
                    "window_end": "2025-09-14T09:00:00Z", "n": 3}]


def test_parquet_naive_timestamps_use_tz(tmp_path):
    pa, pq = _pa()
    tbl = _sales_table(pa, PQ_ROWS, ts_type=pa.timestamp("ms"), naive=True)
    pq.write_table(tbl, tmp_path / "s.parquet")
    out = ok(run(tmp_path, "window(1h)\naggregate count(*) as n\n", [tmp_path / "s.parquet"],
                 ["--tz", "Europe/Paris"]))
    # naive 08:xx in Europe/Paris (UTC+2) -> 06:xx UTC
    assert out == [{"window_start": "2025-09-14T06:00:00Z",
                    "window_end": "2025-09-14T07:00:00Z", "n": 3}]


def test_parquet_timestamp_format_flag_ignored(tmp_path):
    pa, pq = _pa()
    pq.write_table(_sales_table(pa, PQ_ROWS), tmp_path / "s.parquet")
    out = ok(run(tmp_path, "aggregate count(*) as n\n", [tmp_path / "s.parquet"],
                 ["--timestamp-format", "%d/%m/%Y %H:%M"]))
    assert out == {"n": 3}


def test_parquet_int_widened_to_float_and_int_field(tmp_path):
    pa, pq = _pa()
    tbl = pa.table({
        "timestamp": pa.array([_ts(r[0]) for r in PQ_ROWS], type=pa.timestamp("us", tz="UTC")),
        "location": pa.array([r[1] for r in PQ_ROWS]),
        "qty": pa.array([3, 4, 5], type=pa.int32()),
        "price": pa.array([2, 3, 4], type=pa.int64()),
        "flag": pa.array([True, False, True]),
    })
    pq.write_table(tbl, tmp_path / "t.parquet")
    dsl = TYPED_SCHEMA + """
pipeline P using T {
  filter(flag)
  aggregate sum(qty) as q, sum(price) as p, count(*) as n
}
"""
    out = ok(run(tmp_path, dsl, [tmp_path / "t.parquet"]))
    assert out == {"n": 2, "p": pytest.approx(6.0), "q": 8}
    assert isinstance(out["q"], int)
    assert isinstance(out["p"], float)


def test_parquet_nulls_excluded_from_aggregates(tmp_path):
    pa, pq = _pa()
    rows = [list(r) for r in PQ_ROWS]
    rows[1][3] = None
    rows[2][5] = None
    pq.write_table(_sales_table(pa, rows), tmp_path / "s.parquet")
    out = ok(run(tmp_path, "aggregate count(*) as n, count(price) as np, sum(price) as s, "
                           "count(unit) as nu\n", [tmp_path / "s.parquet"]))
    assert out == {"n": 3, "np": 2, "nu": 2, "s": pytest.approx(3.5)}


def test_parquet_type_mismatch_is_bad_record(tmp_path):
    pa, pq = _pa()
    rows = [list(r) for r in PQ_ROWS]
    tbl = _sales_table(pa, rows)
    # price stored as boolean cannot be reconciled with float
    tbl = tbl.set_column(tbl.schema.get_field_index("price"), "price",
                         pa.array([True, False, True]))
    pq.write_table(tbl, tmp_path / "bad.parquet")
    write(tmp_path / "good.csv", csv_text(BASE_ROWS[3:5]))
    bad = tmp_path / "bad.jsonl"
    res = run(tmp_path, COUNT_SUM, [tmp_path / "bad.parquet", tmp_path / "good.csv"],
              ["--bad-records-out", str(bad)])
    assert ok(res) == {"n": 2, "s": pytest.approx(4.0)}
    recs = read_bad(bad)
    assert len(recs) == 3
    assert {classification(r) for r in recs} == {"PARQUET_TYPE_MISMATCH"}
    assert {file_of(r) for r in recs} == {"bad.parquet"}


def test_parquet_type_mismatch_strict_fails(tmp_path):
    pa, pq = _pa()
    tbl = _sales_table(pa, PQ_ROWS)
    tbl = tbl.set_column(tbl.schema.get_field_index("price"), "price",
                         pa.array([True, False, True]))
    pq.write_table(tbl, tmp_path / "bad.parquet")
    res = run(tmp_path, COUNT_SUM, [tmp_path / "bad.parquet"], ["--strict"])
    assert res.returncode in (2, 3, 4), (res.returncode, res.stderr)
    assert res.stdout.strip() == ""


def test_parquet_order_independence(tmp_path):
    pa, pq = _pa()
    d = tmp_path / "d"
    d.mkdir()
    pq.write_table(_sales_table(pa, PQ_ROWS[:2]), d / "a.parquet")
    pq.write_table(_sales_table(pa, list(reversed(PQ_ROWS))[:1]), d / "b.parquet")
    write(d / "c.tsv", tsv_text(BASE_ROWS[3:5]))
    r1 = run(tmp_path, ORDER_DSL, [d / "a.parquet", d / "b.parquet", d / "c.tsv"])
    r2 = run(tmp_path, ORDER_DSL, [d / "c.tsv", d / "b.parquet", d / "a.parquet"])
    r3 = run(tmp_path, ORDER_DSL, [d])
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == r2.stdout == r3.stdout
