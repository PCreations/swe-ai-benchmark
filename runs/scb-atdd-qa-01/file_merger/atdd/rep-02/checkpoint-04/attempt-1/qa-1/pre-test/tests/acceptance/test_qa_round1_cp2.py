"""Acceptance tests reproducing checkpoint-2 QA round 1 failures.

QA: spec_correct/jsonl_nulls_loose and hidden/cross_file_type_inference.
A typed source (JSONL / Parquet) only holds integers (plus nulls) for a column
while a CSV source holds decimal values for the same column. The resolved type
must be able to hold all observed values (float), not int: the decimals must be
kept instead of being turned into nulls, and integers are rendered as floats.
"""

import json
from pathlib import Path

import pytest


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


def is_float_text(s):
    float(s)
    return "." in s or "e" in s.lower()


def amounts(res):
    header = res.rows[0]
    assert header == ["amount", "id"]
    return [(r[1], r[0]) for r in res.rows[1:]]


def check_float_column(res, expected):
    got = amounts(res)
    assert [g[0] for g in got] == [e[0] for e in expected]
    for (gid, gval), (eid, evalue) in zip(got, expected):
        if evalue is None:
            assert gval == "", f"id {gid}: expected null, got {gval!r}"
        else:
            assert gval != "", f"id {gid}: expected {evalue}, got null"
            assert is_float_text(gval), f"id {gid}: {gval!r} not rendered as float"
            assert float(gval) == evalue


@pytest.mark.parametrize("extra", [["--infer", "loose"], []])
def test_jsonl_int_and_null_with_csv_decimal(run, write_file, extra):
    j = write_file("a.jsonl", json.dumps({"id": 1, "amount": None}) + "\n"
                   + json.dumps({"id": 2, "amount": 1}) + "\n")
    c = write_file("b.csv", "id,amount\n3,2.5\n")
    res = ok(run(["--key", "id", *extra], [j, c]))
    check_float_column(res, [("1", None), ("2", 1.0), ("3", 2.5)])


def test_cross_file_jsonl_int_csv_float(run, write_file):
    j = write_file("a.jsonl", json.dumps({"id": 1, "amount": 10}) + "\n")
    c = write_file("b.csv", "id,amount\n2,\n3,2.5\n4,7.25\n")
    res = ok(run(["--key", "id"], [j, c]))
    check_float_column(res, [("1", 10.0), ("2", None), ("3", 2.5), ("4", 7.25)])


def test_cross_file_parquet_int_csv_float(run, write_file, tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    p = tmp_path / "a.parquet"
    pq.write_table(pa.table({"id": pa.array([1], pa.int64()),
                             "amount": pa.array([10], pa.int64())}), str(p))
    c = write_file("b.csv", "id,amount\n2,\n3,2.5\n4,7.25\n")
    res = ok(run(["--key", "id"], [str(p), c]))
    check_float_column(res, [("1", 10.0), ("2", None), ("3", 2.5), ("4", 7.25)])
