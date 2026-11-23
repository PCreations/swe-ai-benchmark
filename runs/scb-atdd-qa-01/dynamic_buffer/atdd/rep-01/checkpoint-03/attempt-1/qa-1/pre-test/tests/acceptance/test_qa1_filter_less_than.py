"""QA round 1: "filter numeric less than".

QA observed that a sample whose kept rows all satisfy ``col < T`` (T being the
smallest dropped value) generalised badly: on new data, a row whose value lies
between the largest kept sample value and T (e.g. 28 when the sample kept 25 and
dropped 30) was wrongly dropped. A filter "age < 30" must keep such a row.
"""

import pytest

from conftest import assert_rows, generate, make_sample, run_module, write_file


SAMPLE_IN = [
    {"id": 1, "name": "Alice", "age": 25},
    {"id": 2, "name": "Bob", "age": 30},
    {"id": 3, "name": "Carol", "age": 18},
    {"id": 4, "name": "Dave", "age": 45},
    {"id": 5, "name": "Eve", "age": 22},
    {"id": 6, "name": "Frank", "age": 60},
]
SAMPLE_OUT = [
    {"id": 1, "name": "Alice"},
    {"id": 3, "name": "Carol"},
    {"id": 5, "name": "Eve"},
]

NEW_IN = [
    {"id": 10, "name": "Zara", "age": 20},
    {"id": 11, "name": "Yusuf", "age": 31},
    {"id": 12, "name": "Xander", "age": 28},
    {"id": 13, "name": "Wendy", "age": 30},
    {"id": 14, "name": "Vera", "age": 5},
    {"id": 15, "name": "Uma", "age": 29},
    {"id": 16, "name": "Theo", "age": 26},
]
NEW_OUT = [
    {"id": 10, "name": "Zara"},
    {"id": 12, "name": "Xander"},
    {"id": 14, "name": "Vera"},
    {"id": 15, "name": "Uma"},
    {"id": 16, "name": "Theo"},
]


def _strs(rows):
    return [{k: str(v) for k, v in r.items()} for r in rows]


@pytest.mark.parametrize("ext", ["csv", "jsonl"])
def test_filter_numeric_less_than_generalizes(tmp_path, lang, ext):
    sample = make_sample(tmp_path, ext, SAMPLE_IN, SAMPLE_OUT)
    out = generate("dyna", sample, tmp_path / "gen", lang)

    # sanity: sample itself is reproduced
    rows = run_module(lang, out, "dyna", sample / f"input.{ext}", buffer=2, work=tmp_path)
    expected = _strs(SAMPLE_OUT) if ext == "csv" else SAMPLE_OUT
    assert_rows(rows, expected)

    data = write_file(tmp_path / f"another.{ext}", ext, NEW_IN)
    rows = run_module(lang, out, "dyna", data, buffer=2, work=tmp_path)
    expected = _strs(NEW_OUT) if ext == "csv" else NEW_OUT
    assert_rows(rows, expected)
