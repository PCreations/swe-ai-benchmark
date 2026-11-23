"""QA round 2 (stateful checkpoint): neighbor filters, "not equal" and "equal".

Both scenarios use the same new data as QA's report (ids 101..108).

* neighbor filter not equal: keep row i only if row i+1 exists and
  value[i] != value[i+1]. Row i is dropped when its value equals the next
  row's value, and the last row is always dropped because it has no next row.
  The sample shows this clearly: its last row (40) is dropped, and a larger
  value (50) earlier in the sample is kept, so no per-row threshold can
  explain the drop. The current code keeps the last row of new data (QA saw
  ...105/70, 108/80 where 108 should be missing).
* neighbor filter equal: keep only the last row of each run of duplicates
  (value[i] == value[i-1] and, when row i+1 exists, value[i] != value[i+1]).
  Singletons are dropped. The sample has only runs of length 2, and its last
  run ends the file, so the last row of the file is kept. The current code
  infers "equal to previous" only, so on a run of three it keeps both 107 and
  108 (QA saw ...107/90, 108/90).
Each case also checks that the result does not depend on buffer size and that
resume works across runs.
"""
import pytest

from conftest import LANGS, assert_rows_equal, generate, run, run_all, write_csv


def _setup(tmp_path, lang, sample_in, sample_out, new_rows):
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", ["id", "value"], sample_in)
    write_csv(sample / "output.csv", ["id", "value"], sample_out)
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, ["id", "value"], new_rows)
    return out, data


def _check(tmp_path, lang, out, data, expected):
    for buf in (1, 2, 1024):
        assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
    cache = tmp_path / f"cache_{lang}"
    parts = run(lang, out, "dyna", [(str(data), 1), (str(data), 1), (str(data), -1)],
                buffer=1, cache_dir=cache)
    assert_rows_equal([r for p in parts for r in p], expected)


def _rows(start, values):
    return [[start + i, v] for i, v in enumerate(values)]


@pytest.mark.parametrize("lang", LANGS)
def test_neighbor_filter_not_equal_next_drops_last_row(tmp_path, lang):
    out, data = _setup(
        tmp_path, lang,
        _rows(1, [10, 10, 50, 20, 30, 30, 40]),
        [[2, 10], [3, 50], [4, 20], [6, 30]],
        _rows(101, [50, 50, 60, 70, 70, 80, 80, 80]),
    )
    expected = [
        {"id": "102", "value": "50"},
        {"id": "103", "value": "60"},
        {"id": "105", "value": "70"},
    ]
    _check(tmp_path, lang, out, data, expected)


@pytest.mark.parametrize("lang", LANGS)
def test_neighbor_filter_equal_keeps_last_of_duplicate_run(tmp_path, lang):
    out, data = _setup(
        tmp_path, lang,
        _rows(1, [5, 10, 10, 20, 30, 30, 40, 40]),
        [[3, 10], [6, 30], [8, 40]],
        _rows(101, [60, 60, 70, 80, 80, 90, 90, 90]),
    )
    expected = [
        {"id": "102", "value": "60"},
        {"id": "105", "value": "80"},
        {"id": "108", "value": "90"},
    ]
    _check(tmp_path, lang, out, data, expected)
