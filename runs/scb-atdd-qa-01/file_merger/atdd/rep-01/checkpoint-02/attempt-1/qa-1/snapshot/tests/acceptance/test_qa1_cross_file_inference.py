"""QA round 1: schema inference across heterogeneous inputs.

When a typed source (JSONL) only shows integers for a column and another
source (CSV) holds float values for the same column, the inferred type must
be able to hold all observed values (float). Previously the authoritative
strategy picked ``int`` from the JSONL file and the CSV's float cells were
lost (coerced to null).
"""
import pytest

from conftest import parse


def rows_of(text):
    rows = parse(text)
    header = rows[0]
    return header, [dict(zip(header, r)) for r in rows[1:]]


@pytest.mark.parametrize("infer", ["strict", "loose"])
def test_jsonl_nulls_and_ints_with_csv_float_infers_float(runner, infer):
    a = runner.write("a.jsonl", '{"id":1,"amount":null}\n{"id":2,"amount":1}\n')
    b = runner.write("b.csv", "id,amount\n3,2.5\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--infer", infer, a, b)
    header, rows = rows_of(r.stdout)
    assert header == ["amount", "id"]
    assert [(x["id"], x["amount"]) for x in rows] == [
        ("1", ""),
        ("2", "1.0"),
        ("3", "2.5"),
    ]


def test_cross_file_type_inference_jsonl_int_csv_floats(runner):
    a = runner.write("a.jsonl", '{"id":1,"amount":10}\n')
    b = runner.write("b.csv", "id,amount\n2,\n3,20.5\n4,7.25\n")
    r = runner.run_ok("--output", "-", "--key", "id", a, b)
    header, rows = rows_of(r.stdout)
    assert header == ["amount", "id"]
    assert [(x["id"], x["amount"]) for x in rows] == [
        ("1", "10.0"),
        ("2", ""),
        ("3", "20.5"),
        ("4", "7.25"),
    ]
    assert r.stderr == ""


def test_cross_file_type_inference_values_not_lost_with_fail_policy(runner):
    # With --on-type-error fail, a wrongly inferred int type would abort;
    # the correct float inference must merge cleanly.
    a = runner.write("a.jsonl", '{"id":1,"amount":10}\n')
    b = runner.write("b.csv", "id,amount\n2,3.5\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--on-type-error", "fail", a, b)
    _, rows = rows_of(r.stdout)
    assert [(x["id"], x["amount"]) for x in rows] == [("1", "10.0"), ("2", "3.5")]
