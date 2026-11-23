"""QA round 1 (stateful checkpoint): cumulative count and neighbor filters.

* cumulative count: the sample's `row_num` column equals both the row index
  and `id`. Since the sample explicitly adds a new output column whose values
  are 1..n, the inferred transform must be a prefix count (row number), not a
  copy of `id`. Applied to new data with ids 101.. it must yield 1, 2, 3, ...
* neighbor filter not equal: keep row i only if its `value` differs from row
  i-1's value (the first row has no predecessor and is dropped).
* neighbor filter equal: keep row i only if its `value` equals row i-1's value
  and differs from row i+1's value (last row of each run of duplicates,
  singleton runs dropped). Requires one-row lookbehind and lookahead.
Each case is also checked for buffer independence and resume safety.
"""
import pytest

from conftest import LANGS, assert_rows_equal, generate, run, run_all, write_csv


def _setup(tmp_path, lang, h_in, s_in, h_out, s_out, new_rows):
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", h_in, s_in)
    write_csv(sample / "output.csv", h_out, s_out)
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, h_in, new_rows)
    return out, data


def _check(tmp_path, lang, out, data, expected):
    for buf in (1, 2, 1024):
        assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
    cache = tmp_path / f"cache_{lang}"
    parts = run(lang, out, "dyna", [(str(data), 1), (str(data), 1), (str(data), -1)],
                buffer=1, cache_dir=cache)
    assert_rows_equal([r for p in parts for r in p], expected)


@pytest.mark.parametrize("lang", LANGS)
def test_cumulative_count_row_number(tmp_path, lang):
    out, data = _setup(
        tmp_path, lang,
        ["id", "name"], [[1, "Alice"], [2, "Bob"], [3, "Carol"], [4, "Dan"]],
        ["id", "name", "row_num"],
        [[1, "Alice", 1], [2, "Bob", 2], [3, "Carol", 3], [4, "Dan", 4]],
        [[101, "Eve"], [102, "Frank"], [103, "Grace"], [104, "Heidi"], [105, "Ivan"]],
    )
    expected = [
        {"id": "101", "name": "Eve", "row_num": "1"},
        {"id": "102", "name": "Frank", "row_num": "2"},
        {"id": "103", "name": "Grace", "row_num": "3"},
        {"id": "104", "name": "Heidi", "row_num": "4"},
        {"id": "105", "name": "Ivan", "row_num": "5"},
    ]
    _check(tmp_path, lang, out, data, expected)


@pytest.mark.parametrize("lang", LANGS)
def test_neighbor_filter_not_equal_previous(tmp_path, lang):
    out, data = _setup(
        tmp_path, lang,
        ["id", "value"], [[1, 10], [2, 20], [3, 20], [4, 30], [5, 30], [6, 40]],
        ["id", "value"], [[2, 20], [4, 30], [6, 40]],
        [[101, 40], [102, 50], [103, 60], [104, 60], [105, 70]],
    )
    expected = [
        {"id": "102", "value": "50"},
        {"id": "103", "value": "60"},
        {"id": "105", "value": "70"},
    ]
    _check(tmp_path, lang, out, data, expected)


@pytest.mark.parametrize("lang", LANGS)
def test_neighbor_filter_equal_previous_not_next(tmp_path, lang):
    out, data = _setup(
        tmp_path, lang,
        ["id", "value"],
        [[1, 10], [2, 10], [3, 10], [4, 20], [5, 30], [6, 30], [7, 40]],
        ["id", "value"], [[3, 10], [6, 30]],
        [[101, 60], [102, 60], [103, 70], [104, 80], [105, 80],
         [106, 90], [107, 90], [108, 90]],
    )
    expected = [
        {"id": "102", "value": "60"},
        {"id": "105", "value": "80"},
        {"id": "108", "value": "90"},
    ]
    _check(tmp_path, lang, out, data, expected)
