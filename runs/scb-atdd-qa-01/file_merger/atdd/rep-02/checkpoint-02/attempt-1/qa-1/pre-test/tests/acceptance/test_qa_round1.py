"""Acceptance tests reproducing QA round 1 failures."""

import pytest


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


# QA: spec_correct/cross_family_coercion
# A column whose values are "1" and "true" parses entirely as bool ("1" is a
# valid bool per spec, and bool has higher priority than int), so inference must
# pick bool rather than fall back to string. A column mixing a date and a float
# has no common type and stays string.
def test_inferred_bool_int_mix_coerces_to_bool(run, write_file):
    a = write_file(
        "a.csv",
        "id,mixed_bool_int,mixed_date_float\n"
        "2,true,3.14\n"
        "1,1,2024-01-01\n",
    )
    res = ok(run(["--key", "id"], [a]))
    assert res.rows[0] == ["id", "mixed_bool_int", "mixed_date_float"]
    assert res.rows[1] == ["1", "true", "2024-01-01"]
    assert res.rows[2] == ["2", "true", "3.14"]


def test_inferred_bool_int_mix_with_zero_coerces_to_bool(run, write_file):
    a = write_file("a.csv", "id,b\n1,0\n2,FALSE\n3,1\n4,true\n")
    res = ok(run(["--key", "id"], [a]))
    assert res.rows[0] == ["b", "id"]
    vals = [r[0] for r in res.rows[1:]]
    assert vals == ["false", "false", "true", "true"]


# QA: spec_errors/bool_nonstandard_strict
# Bool accepts standard true/false plus 1/0; other words such as "yes"/"no" are
# cast failures and must make --on-type-error fail exit non-zero.
@pytest.mark.parametrize("value", ["yes", "no"])
def test_bool_nonstandard_value_fails_in_fail_mode(run, write_file, value):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "b", "type": "bool"},
    ]})
    a = write_file("a.csv", f"id,b\n1,true\n2,{value}\n3,0\n")
    res = run(["--key", "id", "--schema", schema, "--on-type-error", "fail"], [a])
    assert res.returncode != 0
    assert res.stderr.strip() != ""


@pytest.mark.parametrize("value", ["yes", "no"])
def test_bool_nonstandard_value_coerced_to_null(run, write_file, value):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "b", "type": "bool"},
    ]})
    a = write_file("a.csv", f"id,b\n1,{value}\n")
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert res.text == "id,b\n1,\n"
