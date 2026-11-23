"""Acceptance tests for Part 3: multi-file ingest, formats, nulls, bad records."""
import gzip
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import MTL
from parquet_writer import write_parquet

approx = pytest.approx

HEADER = "timestamp,location,item,price,quantity,unit,category\n"
ROWS_A = (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n"
)
ROWS_B = (
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"
    "2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit\n"
)
ROWS_C = "2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy\n"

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

BAD_CODES = ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR",
             "TYPE_ERROR", "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH")


def pipeline(body, params=None, schema="WideSale", schemas=SCHEMA):
    text = schemas + "\npipeline P using " + schema + " {\n"
    if params is not None:
        text += "  params {\n" + params + "\n  }\n"
    return text + body + "\n}\n"


class Res:
    def __init__(self, p):
        self.code, self.stdout, self.stderr = p.returncode, p.stdout, p.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def mtl(tmp_path):
    """Run mtl.py with explicit inputs; cwd is tmp_path so relative paths/globs work."""
    def _run(dsl, inputs, args=()):
        dsl_path = tmp_path / "prog.mtl"
        dsl_path.write_text(dsl, encoding="utf-8")
        cmd = [sys.executable, str(MTL)]
        for i in inputs:
            cmd += ["--input", str(i)]
        cmd += ["--dsl", str(dsl_path)] + list(args)
        p = subprocess.run(cmd, input="", capture_output=True, text=True,
                           timeout=45, cwd=str(tmp_path))
        return Res(p)
    return _run


def write(path, text, gz=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    if gz:
        # mtime=0 keeps the bytes deterministic
        with open(path, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
                f.write(data)
    else:
        path.write_bytes(data)
    return path


def ok(r):
    assert r.code == 0, f"exit {r.code}, stderr={r.stderr!r}"
    return r.json()


def assert_error(r, code, kind):
    assert r.code == code, f"expected exit {code}, got {r.code}; stderr={r.stderr!r}"
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, r.stderr
    assert re.match(rf"^ERROR:{kind}:", lines[0]), lines[0]


def read_bad(path):
    path = Path(path)
    assert path.exists(), "bad records file was not created"
    recs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            assert isinstance(rec, dict)
            recs.append(rec)
    return recs


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def rec_code(rec):
    found = {s for s in _strings(rec) if s in BAD_CODES}
    assert len(found) == 1, f"expected one classification in {rec}"
    return found.pop()


def rec_line(rec):
    vals = [v for k, v in rec.items() if "line" in k.lower() and isinstance(v, int)
            and not isinstance(v, bool)]
    assert len(vals) == 1, f"expected one line number field in {rec}"
    return vals[0]


def rec_file(rec):
    vals = [v for k, v in rec.items()
            if ("file" in k.lower() or "path" in k.lower()) and isinstance(v, str)]
    assert len(vals) == 1, f"expected one file path field in {rec}"
    return vals[0]


GROUP_DSL = """window(1h)
group_by(['location'])
aggregate sum(price) as s, count(*) as n, median(quantity) as mq
"""

EXPECTED_GROUPS = [
    {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
     "location": "Lyon", "mq": 20.0, "n": 1, "s": 0.5},
    {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
     "location": "Paris", "mq": 10.0, "n": 1, "s": 1.5},
    {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
     "location": "Lyon", "mq": 4.0, "n": 1, "s": 1.0},
    {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
     "location": "Paris", "mq": 5.0, "n": 1, "s": 2.0},
    {"window_start": "2025-09-15T10:00:00Z", "window_end": "2025-09-15T11:00:00Z",
     "location": "Paris", "mq": 2.0, "n": 1, "s": 3.0},
]


# ------------------------------------------------------------ multiple inputs

def test_multiple_input_flags_union(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A)
    b = write(tmp_path / "b.csv", HEADER + ROWS_B + ROWS_C)
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n", [a, b]))
    assert out == {"n": 5, "s": approx(8.0)}


def test_order_independence_of_inputs(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_B)
    b = write(tmp_path / "b.csv", HEADER + ROWS_C + ROWS_A)
    r1 = mtl(GROUP_DSL, [a, b])
    r2 = mtl(GROUP_DSL, [b, a])
    assert ok(r1) == EXPECTED_GROUPS
    assert r1.stdout == r2.stdout


def test_order_independence_of_rows_within_files(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + ROWS_B + ROWS_C)
    rev = "".join(reversed((ROWS_A + ROWS_B + ROWS_C).splitlines(keepends=True)))
    b = write(tmp_path / "sub" / "b.csv", HEADER + rev)
    r1 = mtl(GROUP_DSL, [a])
    r2 = mtl(GROUP_DSL, [b])
    assert ok(r1) == EXPECTED_GROUPS
    assert r1.stdout == r2.stdout


def test_directory_input_non_recursive_by_default(mtl, tmp_path):
    d = tmp_path / "data"
    write(d / "a.csv", HEADER + ROWS_A)
    write(d / "b.csv", HEADER + ROWS_B)
    write(d / "nested" / "c.csv", HEADER + ROWS_C)
    out = ok(mtl("aggregate count(*) as n\n", [d]))
    assert out == {"n": 4}


def test_directory_input_recursive(mtl, tmp_path):
    d = tmp_path / "data"
    write(d / "a.csv", HEADER + ROWS_A)
    write(d / "b.csv", HEADER + ROWS_B)
    write(d / "nested" / "deeper" / "c.csv", HEADER + ROWS_C)
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n", [d], ["--recursive"]))
    assert out == {"n": 5, "s": approx(8.0)}


def test_glob_input(mtl, tmp_path):
    d = tmp_path / "data"
    write(d / "a.csv", HEADER + ROWS_A)
    write(d / "b.csv", HEADER + ROWS_B)
    write(d / "c.tsv", "timestamp\tlocation\titem\tprice\tquantity\tunit\tcategory\n"
          "2025-09-15T10:00:00Z\tParis\tmilk\t3.0\t2\tl\tdairy\n")
    out = ok(mtl("aggregate count(*) as n\n", ["data/*.csv"]))
    assert out == {"n": 4}


def test_overlapping_inputs_count_each_file_once(mtl, tmp_path):
    d = tmp_path / "data"
    a = write(d / "a.csv", HEADER + ROWS_A)
    write(d / "b.csv", HEADER + ROWS_B)
    out = ok(mtl("aggregate count(*) as n\n", [a, d, "data/*.csv"]))
    assert out == {"n": 4}


def test_identical_runs_identical_output(mtl, tmp_path):
    d = tmp_path / "data"
    write(d / "x.csv", HEADER + ROWS_C + ROWS_B)
    write(d / "y.csv.gz", HEADER + ROWS_A, gz=True)
    r1 = mtl(GROUP_DSL, [d])
    r2 = mtl(GROUP_DSL, [d])
    assert ok(r1) == EXPECTED_GROUPS
    assert r1.stdout == r2.stdout


# ------------------------------------------------------------ formats

def to_tsv(text):
    return text.replace(",", "\t")


def test_csv_gz_input(mtl, tmp_path):
    f = write(tmp_path / "a.csv.gz", HEADER + ROWS_A + ROWS_B + ROWS_C, gz=True)
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n", [f]))
    assert out == {"n": 5, "s": approx(8.0)}


def test_tsv_and_tsv_gz_inputs(mtl, tmp_path):
    a = write(tmp_path / "a.tsv", to_tsv(HEADER + ROWS_A))
    b = write(tmp_path / "b.tsv.gz", to_tsv(HEADER + ROWS_B + ROWS_C), gz=True)
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n", [a, b]))
    assert out == {"n": 5, "s": approx(8.0)}


def test_tsv_keeps_commas_in_values(mtl, tmp_path):
    f = write(tmp_path / "a.tsv",
              "timestamp\tlocation\titem\tprice\tquantity\tunit\tcategory\n"
              "2025-09-14T08:05:00Z\tParis, FR\tapple\t1.5\t10\tkg\tfruit\n")
    out = ok(mtl("group_by(location)\naggregate count(*) as n\n", [f]))
    assert out == [{"location": "Paris, FR", "n": 1}]


def test_extension_detection_is_case_insensitive(mtl, tmp_path):
    a = write(tmp_path / "A.CSV", HEADER + ROWS_A)
    b = write(tmp_path / "B.TSV.GZ", to_tsv(HEADER + ROWS_B), gz=True)
    out = ok(mtl("aggregate count(*) as n\n", [a, b]))
    assert out == {"n": 4}


def test_format_flag_forces_extensionless_file(mtl, tmp_path):
    f = write(tmp_path / "events", to_tsv(HEADER + ROWS_A + ROWS_B))
    out = ok(mtl("aggregate count(*) as n, sum(quantity) as q\n", [f], ["--format", "tsv"]))
    assert out == {"n": 4, "q": approx(39.0)}


def test_csv_quoting_rules(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER +
              '2025-09-14T08:05:00Z,"Paris, ""Centre""",apple,1.5,10,kg,fruit\n'
              '2025-09-14T08:20:00Z,"Ly\non",banana,0.5,20,kg,fruit\n')
    out = ok(mtl("group_by(location)\naggregate count(*) as n\n", [f]))
    assert out == [{"location": "Ly\non", "n": 1},
                   {"location": 'Paris, "Centre"', "n": 1}]


def test_extra_columns_ignored_in_pipeline(mtl, tmp_path):
    f = write(tmp_path / "a.csv",
              "extra,timestamp,location,item,price,quantity,unit,category,more\n"
              "zz,2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit,1\n")
    out = ok(mtl(pipeline("aggregate sum(revenue) as r"), [f]))
    assert out == {"r": approx(15.0)}


# ------------------------------------------------------------ null markers

NULLS_CSV = HEADER + (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:10:00Z,Paris,pear,,10,kg,fruit\n"
    "2025-09-14T08:15:00Z,Paris,plum,null,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Paris,kiwi,NULL,10,kg,fruit\n"
    "2025-09-14T08:25:00Z,Paris,fig,NaN,10,kg,fruit\n"
    "2025-09-14T08:30:00Z,Paris,lime,2.5,10,kg,fruit\n"
)


def test_default_null_markers(mtl, tmp_path):
    f = write(tmp_path / "a.csv", NULLS_CSV)
    out = ok(mtl("aggregate count(*) as n, count(price) as np, average(price) as a, "
                 "sum(price) as s, min(price) as mn\n", [f]))
    assert out == {"a": approx(2.0), "mn": approx(1.5), "n": 6, "np": 2, "s": approx(4.0)}


def test_default_null_markers_in_pipeline(mtl, tmp_path):
    f = write(tmp_path / "a.csv", NULLS_CSV)
    out = ok(mtl(pipeline("aggregate count(*) as n, count(price) as np, sum(revenue) as r"), [f]))
    assert out == {"n": 6, "np": 2, "r": approx(40.0)}


def test_null_markers_are_case_sensitive(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER +
              "2025-09-14T08:05:00Z,Paris,Null,1.5,10,kg,fruit\n"
              "2025-09-14T08:10:00Z,Paris,NULL,1.5,10,kg,fruit\n")
    out = ok(mtl(pipeline("aggregate count(*) as n, count(item) as ni"), [f]))
    assert out == {"n": 2, "ni": 1}


def test_custom_nulls_replace_defaults(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,NULL,1.5,10,kg,fruit\n"
        "2025-09-14T08:10:00Z,Paris,null,NA,10,kg,fruit\n"
        "2025-09-14T08:15:00Z,Paris,-,,10,kg,fruit\n"
        "2025-09-14T08:20:00Z,Paris,kiwi,2.5,10,,fruit\n"
    ))
    body = "aggregate count(*) as n, count(item) as ni, count(price) as np, count(unit) as nu"
    out = ok(mtl(pipeline(body), [f], ["--nulls", "NA,-"]))
    # NULL/null are now ordinary strings; '-' and 'NA' are null; empty stays null
    assert out == {"n": 4, "ni": 3, "np": 2, "nu": 3}


def test_custom_nulls_old_default_is_bad_value_for_float(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
        "2025-09-14T08:10:00Z,Paris,pear,NULL,10,kg,fruit\n"
    ))
    out = ok(mtl(pipeline("aggregate count(*) as n"), [f], ["--nulls", "NA"]))
    assert out == {"n": 1}


def test_all_null_aggregates_are_null(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,,10,kg,fruit\n"
        "2025-09-14T08:10:00Z,Paris,pear,NaN,10,kg,fruit\n"
    ))
    body = ("aggregate count(*) as n, count(price) as np, sum(price) as s, average(price) as a, "
            "min(price) as mn, max(price) as mx, median(price) as md, std(price) as sd, var(price) as v")
    out = ok(mtl(pipeline(body), [f]))
    assert out == {"a": None, "md": None, "mn": None, "mx": None, "n": 2, "np": 0,
                   "s": None, "sd": None, "v": None}


def test_null_filter_comparison_drops_row(mtl, tmp_path):
    f = write(tmp_path / "a.csv", NULLS_CSV)
    out = ok(mtl(pipeline("filter(price > 1.0)\naggregate count(*) as n"), [f]))
    assert out == {"n": 2}
    out = ok(mtl(pipeline("filter(!(price > 1.0))\naggregate count(*) as n"), [f]))
    assert out == {"n": 0}


def test_null_propagates_through_pre_calc_and_filter(mtl, tmp_path):
    f = write(tmp_path / "a.csv", NULLS_CSV)
    body = ('calc ok = price >= param("min_price") : bool @stage(pre)\n'
            "filter(ok)\naggregate count(*) as n, sum(revenue) as r")
    out = ok(mtl(pipeline(body, params="min_price: float = 0.0"), [f]))
    assert out == {"n": 2, "r": approx(40.0)}


def test_null_group_key_and_aggregation_by_group(mtl, tmp_path):
    f = write(tmp_path / "a.csv", NULLS_CSV)
    body = "group_by(['category'])\naggregate count(*) as n, count(price) as np"
    out = ok(mtl(pipeline(body), [f]))
    assert out == [{"category": "fruit", "n": 6, "np": 2}]


# ------------------------------------------------------------ type coercion

def test_int_field_rejects_float_representation(mtl, tmp_path):
    schemas = """schema S {
  timestamp: timestamp
  qty: int
}
"""
    f = write(tmp_path / "a.csv", "timestamp,qty\n"
              "2025-09-14T08:05:00Z,3\n"
              "2025-09-14T08:10:00Z,1.5\n"
              "2025-09-14T08:15:00Z,4\n")
    bad = tmp_path / "bad.jsonl"
    out = ok(mtl(pipeline("aggregate sum(qty) as s, count(*) as n", schema="S", schemas=schemas),
                 [f], ["--bad-records-out", str(bad)]))
    assert out == {"n": 2, "s": 7}
    recs = read_bad(bad)
    assert [rec_code(r) for r in recs] == ["PARSE_TYPE_MISMATCH"]
    assert rec_line(recs[0]) == 3


def test_float_accepts_int_and_bool_case_insensitive(mtl, tmp_path):
    schemas = """schema S {
  timestamp: timestamp
  price: float
  flag: bool
}
"""
    f = write(tmp_path / "a.csv", "timestamp,price,flag\n"
              "2025-09-14T08:05:00Z,3,TRUE\n"
              "2025-09-14T08:10:00Z,2,False\n"
              "2025-09-14T08:15:00Z,1.5,true\n")
    body = "filter(flag)\naggregate sum(price) as s, count(*) as n"
    out = ok(mtl(pipeline(body, schema="S", schemas=schemas), [f], ["--strict"]))
    assert out == {"n": 2, "s": approx(4.5)}


# ------------------------------------------------------------ bad records

MESSY_A = HEADER + (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"      # line 2 ok
    "2025-09-14T08:10:00Z,Paris,pear,abc,10,kg,fruit\n"       # line 3 bad price
    "not-a-time,Paris,plum,1.0,10,kg,fruit\n"                 # line 4 bad ts
    "2025-09-14T08:20:00Z,Lyon,kiwi,0.5,20,kg,fruit\n"        # line 5 ok
)
MESSY_B = HEADER + (
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"  # line 2 ok
    "2025-09-14T09:20:00Z,Lyon,leek,1.0,xx,kg,vegetable\n"    # line 3 bad quantity
)


def test_bad_records_skipped_in_non_strict(mtl, tmp_path):
    a = write(tmp_path / "a.csv", MESSY_A)
    b = write(tmp_path / "b.csv", MESSY_B)
    r = mtl(pipeline("aggregate count(*) as n, sum(revenue) as r"), [a, b])
    assert ok(r) == {"n": 3, "r": approx(35.0)}


def test_bad_records_skipped_in_legacy_dsl(mtl, tmp_path):
    a = write(tmp_path / "a.csv", MESSY_A)
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n", [a]))
    assert out == {"n": 2, "s": approx(2.0)}


def test_bad_records_out_jsonl(mtl, tmp_path):
    a = write(tmp_path / "a.csv", MESSY_A)
    b = write(tmp_path / "b.csv", MESSY_B)
    bad = tmp_path / "out" / "bad.jsonl"
    bad.parent.mkdir()
    # pass b before a: output must still be sorted by file then line
    r = mtl(pipeline("aggregate count(*) as n"), [b, a], ["--bad-records-out", str(bad)])
    assert ok(r) == {"n": 3}
    assert "PARSE_TYPE_MISMATCH" not in r.stdout
    recs = read_bad(bad)
    got = [(Path(rec_file(x)).name, rec_line(x), rec_code(x)) for x in recs]
    assert got == [
        ("a.csv", 3, "PARSE_TYPE_MISMATCH"),
        ("a.csv", 4, "TIMESTAMP_PARSE_ERROR"),
        ("b.csv", 3, "PARSE_TYPE_MISMATCH"),
    ]
    for x in recs:
        assert len(x) >= 5, f"expected file, line, code, message and context in {x}"
        assert any(isinstance(v, str) and v and v not in BAD_CODES
                   and not v.endswith(".csv") for v in x.values()), x


def test_bad_records_out_deterministic(mtl, tmp_path):
    a = write(tmp_path / "a.csv", MESSY_A)
    b = write(tmp_path / "b.csv", MESSY_B)
    bad1, bad2 = tmp_path / "bad1.jsonl", tmp_path / "bad2.jsonl"
    r1 = mtl(pipeline("aggregate count(*) as n"), [a, b], ["--bad-records-out", str(bad1)])
    r2 = mtl(pipeline("aggregate count(*) as n"), [b, a], ["--bad-records-out", str(bad2)])
    assert ok(r1) == ok(r2) == {"n": 3}
    assert bad1.read_bytes() == bad2.read_bytes()


def test_bad_records_out_not_created_without_bad_rows(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + ROWS_B)
    bad = tmp_path / "bad.jsonl"
    out = ok(mtl(pipeline("aggregate count(*) as n"), [a], ["--bad-records-out", str(bad)]))
    assert out == {"n": 4}
    assert not bad.exists()


def test_nan_is_null_not_bad_record(mtl, tmp_path):
    f = write(tmp_path / "a.csv", NULLS_CSV)
    bad = tmp_path / "bad.jsonl"
    out = ok(mtl(pipeline("aggregate count(*) as n"), [f], ["--bad-records-out", str(bad)]))
    assert out == {"n": 6}
    assert not bad.exists()


def test_strict_bad_value_is_type_error(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "2025-09-14T08:10:00Z,Paris,pear,abc,10,kg,fruit\n")
    assert_error(mtl(pipeline("aggregate count(*) as n"), [a], ["--strict"]), 2, "type_error")


def test_strict_bad_timestamp_is_type_error(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A + "yesterday,Paris,plum,1.0,10,kg,fruit\n")
    assert_error(mtl(pipeline("aggregate count(*) as n"), [a], ["--strict"]), 2, "type_error")


def test_pre_calc_runtime_error_is_bad_record(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
        "2025-09-14T08:10:00Z,Paris,pear,1.0,0,kg,fruit\n"
        "2025-09-14T08:15:00Z,Paris,plum,2.0,4,kg,fruit\n"
    ))
    body = "calc unit_price = price / quantity : float @stage(pre)\naggregate sum(unit_price) as s, count(*) as n"
    bad = tmp_path / "bad.jsonl"
    out = ok(mtl(pipeline(body), [f], ["--bad-records-out", str(bad)]))
    assert out == {"n": 2, "s": approx(0.65)}
    recs = read_bad(bad)
    assert [(rec_line(x), rec_code(x)) for x in recs] == [(3, "RUNTIME_ERROR")]


def test_pre_calc_runtime_error_strict_exits_4(mtl, tmp_path):
    f = write(tmp_path / "a.csv", HEADER + "2025-09-14T08:10:00Z,Paris,pear,1.0,0,kg,fruit\n")
    body = "calc unit_price = price / quantity : float @stage(pre)\naggregate sum(unit_price) as s"
    assert_error(mtl(pipeline(body), [f], ["--strict"]), 4, "runtime_error")


def test_missing_column_is_null_in_non_strict(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A)
    b = write(tmp_path / "b.csv", "timestamp,location,item,price,quantity,category\n"
              "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,vegetable\n")
    out = ok(mtl(pipeline("aggregate count(*) as n, count(unit) as nu, sum(revenue) as r"), [a, b]))
    assert out == {"n": 3, "nu": 2, "r": approx(35.0)}


def test_missing_column_is_type_error_in_strict(mtl, tmp_path):
    a = write(tmp_path / "a.csv", HEADER + ROWS_A)
    b = write(tmp_path / "b.csv", "timestamp,location,item,price,quantity,category\n"
              "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,vegetable\n")
    assert_error(mtl(pipeline("aggregate count(*) as n"), [a, b], ["--strict"]), 2, "type_error")


def test_timestamp_format_applies_to_all_text_files(mtl, tmp_path):
    hdr = "timestamp,location,item,price,quantity,unit,category\n"
    a = write(tmp_path / "a.csv", hdr + "14/09/2025 08:05,Paris,apple,1.5,10,kg,fruit\n")
    b = write(tmp_path / "b.tsv.gz", to_tsv(hdr + "14/09/2025 09:10,Lyon,leek,1.0,2,kg,veg\n"), gz=True)
    out = ok(mtl("window(1h)\naggregate count(*) as n\n", [a, b],
                 ["--timestamp-format", "%d/%m/%Y %H:%M", "--tz", "Europe/Paris"]))
    assert out == [
        {"window_start": "2025-09-14T06:00:00Z", "window_end": "2025-09-14T07:00:00Z", "n": 1},
        {"window_start": "2025-09-14T07:00:00Z", "window_end": "2025-09-14T08:00:00Z", "n": 1},
    ]


# ------------------------------------------------------------ parquet

def epoch(s, unit):
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    secs = int((dt - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds())
    return secs * {"ms": 1000, "us": 1_000_000, "ns": 1_000_000_000}[unit]


def sales_parquet(path, rows, unit="us", utc=True, price_kind="double", qty_kind="int64",
                  extra=None):
    cols = [
        ("timestamp", ("ts", unit, utc, [epoch(r[0], unit) if r[0] else None for r in rows])),
        ("location", ("string", [r[1] for r in rows])),
        ("item", ("string", [r[2] for r in rows])),
        ("price", (price_kind, [r[3] for r in rows])),
        ("quantity", (qty_kind, [r[4] for r in rows])),
        ("unit", ("string", [r[5] for r in rows])),
        ("category", ("string", [r[6] for r in rows])),
    ]
    if extra:
        cols.append(extra)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_parquet(path, cols)
    return path


PQ_ROWS = [
    ("2025-09-14T08:05:00Z", "Paris", "apple", 1.5, 10, "kg", "fruit"),
    ("2025-09-14T08:20:00Z", "Lyon", "banana", 0.5, 20, "kg", "fruit"),
    ("2025-09-14T09:10:00Z", "Paris", "carrot", 2.0, 5, "kg", "vegetable"),
    ("2025-09-14T09:40:00Z", "Lyon", "apple", 1.0, 4, "kg", "fruit"),
    ("2025-09-15T10:00:00Z", "Paris", "milk", 3.0, 2, "l", "dairy"),
]


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_parquet_basic(mtl, tmp_path, unit):
    f = sales_parquet(tmp_path / "s.parquet", PQ_ROWS, unit=unit)
    out = ok(mtl(GROUP_DSL, [f]))
    assert out == EXPECTED_GROUPS


def test_parquet_in_pipeline_with_int_widening(mtl, tmp_path):
    f = sales_parquet(tmp_path / "s.parquet", PQ_ROWS, qty_kind="int32")
    out = ok(mtl(pipeline("group_by(['category'])\naggregate sum(revenue) as r, count(*) as n"),
                 [f], ["--strict"]))
    assert out == [
        {"category": "dairy", "n": 1, "r": approx(6.0)},
        {"category": "fruit", "n": 3, "r": approx(29.0)},
        {"category": "vegetable", "n": 1, "r": approx(10.0)},
    ]


def test_parquet_mixed_with_csv_matches_all_csv(mtl, tmp_path):
    pq = sales_parquet(tmp_path / "mix" / "part.PARQUET", PQ_ROWS[:3])
    write(tmp_path / "mix" / "rest.csv.gz", HEADER + ROWS_B.splitlines(keepends=True)[1] + ROWS_C, gz=True)
    all_csv = write(tmp_path / "all.csv", HEADER + ROWS_A + ROWS_B + ROWS_C)
    r1 = mtl(GROUP_DSL, [tmp_path / "mix"])
    r2 = mtl(GROUP_DSL, [all_csv])
    assert ok(r1) == EXPECTED_GROUPS
    assert r1.stdout == r2.stdout
    assert pq.exists()


def test_parquet_naive_timestamp_uses_tz(mtl, tmp_path):
    rows = [("2025-09-14T08:05:00", "Paris", "apple", 1.5, 10, "kg", "fruit")]
    f = sales_parquet(tmp_path / "s.parquet", rows, utc=False)
    out = ok(mtl("window(1h)\naggregate count(*) as n\n", [f], ["--tz", "Europe/Paris"]))
    assert out == [{"window_start": "2025-09-14T06:00:00Z",
                    "window_end": "2025-09-14T07:00:00Z", "n": 1}]


def test_parquet_utc_timestamp_ignores_tz(mtl, tmp_path):
    rows = [("2025-09-14T08:05:00Z", "Paris", "apple", 1.5, 10, "kg", "fruit")]
    f = sales_parquet(tmp_path / "s.parquet", rows, utc=True)
    out = ok(mtl("window(1h)\naggregate count(*) as n\n", [f],
                 ["--tz", "Europe/Paris", "--timestamp-format", "%d/%m/%Y %H:%M"]))
    assert out == [{"window_start": "2025-09-14T08:00:00Z",
                    "window_end": "2025-09-14T09:00:00Z", "n": 1}]


def test_parquet_nulls(mtl, tmp_path):
    rows = [
        ("2025-09-14T08:05:00Z", "Paris", "apple", 1.5, 10, "kg", "fruit"),
        ("2025-09-14T08:10:00Z", "Paris", None, None, 10, None, "fruit"),
        ("2025-09-14T08:15:00Z", "Paris", "plum", 2.5, None, "kg", "fruit"),
    ]
    f = sales_parquet(tmp_path / "s.parquet", rows)
    body = ("aggregate count(*) as n, count(price) as np, count(item) as ni, "
            "count(quantity) as nq, sum(revenue) as r")
    out = ok(mtl(pipeline(body), [f]))
    assert out == {"n": 3, "ni": 2, "np": 2, "nq": 2, "r": approx(15.0)}


def test_parquet_extra_column_and_missing_column(mtl, tmp_path):
    f = tmp_path / "s.parquet"
    write_parquet(f, [
        ("timestamp", ("ts", "us", True, [epoch("2025-09-14T08:05:00Z", "us")])),
        ("location", ("string", ["Paris"])),
        ("item", ("string", ["apple"])),
        ("price", ("double", [1.5])),
        ("quantity", ("double", [10.0])),
        ("category", ("string", ["fruit"])),
        ("junk", ("bool", [True])),
    ])
    out = ok(mtl(pipeline("aggregate count(*) as n, count(unit) as nu, sum(revenue) as r"), [f]))
    assert out == {"n": 1, "nu": 0, "r": approx(15.0)}


def test_parquet_type_mismatch_non_strict(mtl, tmp_path):
    good = sales_parquet(tmp_path / "good.parquet", PQ_ROWS[:2])
    badf = sales_parquet(tmp_path / "zbad.parquet", [
        ("2025-09-14T09:10:00Z", "Paris", "carrot", True, 5, "kg", "vegetable"),
    ], price_kind="bool")
    bad = tmp_path / "bad.jsonl"
    out = ok(mtl(pipeline("aggregate count(*) as n, sum(revenue) as r"), [good, badf],
                 ["--bad-records-out", str(bad)]))
    assert out == {"n": 2, "r": approx(25.0)}
    recs = read_bad(bad)
    assert len(recs) == 1
    assert rec_code(recs[0]) == "PARQUET_TYPE_MISMATCH"
    assert Path(rec_file(recs[0])).name == "zbad.parquet"


def test_parquet_type_mismatch_strict(mtl, tmp_path):
    badf = sales_parquet(tmp_path / "bad.parquet", [
        ("2025-09-14T09:10:00Z", "Paris", "carrot", True, 5, "kg", "vegetable"),
    ], price_kind="bool")
    assert_error(mtl(pipeline("aggregate count(*) as n"), [badf], ["--strict"]), 2, "type_error")


def test_format_flag_forces_parquet_for_extensionless(mtl, tmp_path):
    f = sales_parquet(tmp_path / "blob", PQ_ROWS)
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n", [f], ["--format", "parquet"]))
    assert out == {"n": 5, "s": approx(8.0)}
