"""QA round 1: 'filter numeric greater than'.

The sample shows a `score > 50` filter where the boundary value 50 itself is
dropped. Applying the generated module to new data with values between the
boundary and the next kept sample value (51, 55) must keep those rows: the
inferred threshold must be the boundary shown in the sample, not a midpoint
between the largest dropped and the smallest kept value.
"""
import pytest

from conftest import LANGS, assert_rows_equal, generate, run_all, write_csv, write_jsonl


SAMPLE_ROWS = [
    [1, "Alice", 30],
    [2, "Bob", 50],
    [3, "Carol", 75],
    [4, "Dan", 90],
    [5, "Eve", 10],
    [6, "Finn", 65],
]
NEW_ROWS = [
    [100, "Zara", 55],
    [101, "Yuri", 50],
    [102, "Xander", 80],
    [103, "Wei", 51],
    [104, "Vic", 20],
]


def _make_sample(tmp_path, ext):
    sample = tmp_path / "sample"
    sample.mkdir()
    kept = [r for r in SAMPLE_ROWS if r[2] > 50]
    if ext == "csv":
        write_csv(sample / "input.csv", ["id", "name", "score"], SAMPLE_ROWS)
        write_csv(sample / "output.csv", ["id", "name"], [r[:2] for r in kept])
    else:
        write_jsonl(sample / "input.jsonl",
                    [{"id": i, "name": n, "score": s} for i, n, s in SAMPLE_ROWS])
        write_jsonl(sample / "output.jsonl", [{"id": i, "name": n} for i, n, _ in kept])
    return sample


@pytest.mark.parametrize("lang", LANGS)
def test_filter_numeric_greater_than_csv(tmp_path, lang):
    sample = _make_sample(tmp_path, "csv")
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, ["id", "name", "score"], NEW_ROWS)
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    assert_rows_equal(rows, [
        {"id": "100", "name": "Zara"},
        {"id": "102", "name": "Xander"},
        {"id": "103", "name": "Wei"},
    ])


@pytest.mark.parametrize("lang", LANGS)
def test_filter_numeric_greater_than_jsonl(tmp_path, lang):
    sample = _make_sample(tmp_path, "jsonl")
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    data = tmp_path / "new.jsonl"
    write_jsonl(data, [{"id": i, "name": n, "score": s} for i, n, s in NEW_ROWS])
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    assert_rows_equal(rows, [
        {"id": 100, "name": "Zara"},
        {"id": 102, "name": "Xander"},
        {"id": 103, "name": "Wei"},
    ])
