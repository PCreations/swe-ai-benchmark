"""Additional checkpoint 3 tests: strict ordering, three-valued logic, ragged rows."""
from conftest import HEADER, assert_error
from test_multi_input import COUNT_SUM, csv_text, ok, read_bad, run, write


def test_strict_reports_first_bad_record_in_line_order(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
        "nope,Paris,apple,1.5,2,kg,fruit",          # line 3: timestamp error (first)
        "2025-09-14T08:06:00Z,Paris,apple,1.5,2,kg",  # line 4: ragged row
    ]
    f = write(tmp_path / "s.csv", csv_text(rows))
    res = run(tmp_path, COUNT_SUM, [f], ["--strict"])
    assert_error(res, 3, "bad_io")
    assert "line 3" in res.stderr


def test_ragged_row_is_bad_record(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
        "2025-09-14T08:06:00Z,Paris,apple,1.5,2,kg",
    ]
    f = write(tmp_path / "s.csv", csv_text(rows))
    bad = tmp_path / "bad.jsonl"
    assert ok(run(tmp_path, COUNT_SUM, [f], ["--bad-records-out", str(bad)])) == {
        "n": 1, "s": 1.5}
    recs = read_bad(bad)
    assert len(recs) == 1 and recs[0]["line"] == 3


def test_three_valued_and_or(tmp_path):
    rows = [
        "2025-09-14T08:05:00Z,Paris,apple,,2,kg,fruit",   # price null
        "2025-09-14T08:06:00Z,Lyon,apple,1.0,2,kg,fruit",
    ]
    f = write(tmp_path / "s.csv", csv_text(rows))
    # null | true -> true (kept); null & false -> false; null & true -> null (dropped)
    out = ok(run(tmp_path, "filter(price > 0 | location == 'Paris')\naggregate count(*) as n\n", [f]))
    assert out == {"n": 2}
    out = ok(run(tmp_path, "filter(!(price > 0 & location == 'Lyon'))\naggregate count(*) as n\n",
                 [f]))
    assert out == {"n": 1}  # Paris: !(null & false) = true; Lyon: !(true & true) = false
