"""Checkpoint 2, QA round 1 regressions.

Three scenarios QA reported as failing, reproduced through the public
interface (generator CLI + generated Python / JavaScript module):

* cumulative count: ``row_num`` is a prefix row count (1, 2, 3, ...). The
  sample ids happen to be 1..n, but on new data (ids 101..) the count must
  restart at 1 instead of copying ``id``.
* combined filter + cumsum: rows with ``status == "void"`` are dropped and
  ``running_total`` is the cumulative sum of ``amount`` over the kept rows
  (``status`` is not part of the output).
* neighbor filter "not equal": a row is kept only if it has a previous row and
  its ``value`` differs from the previous row's ``value`` (the sample shows the
  first row being dropped, and a repeated value being dropped).
"""

import pytest

from conftest import generate, make_sample, run_module, write_file


def _strs(rows):
    return [{k: str(v) for k, v in r.items()} for r in rows]


def _num_rows(rows):
    """CSV cells are text; compare numerically where possible ("15" == "15.0")."""
    res = []
    for r in rows:
        d = {}
        for k, v in r.items():
            try:
                d[k] = float(v)
            except (TypeError, ValueError):
                d[k] = v
        res.append(d)
    return res


def _check(actual, expected):
    assert _num_rows(actual) == _num_rows(_strs(expected)), f"Actual: {actual}\nExpected: {expected}"


def _run_case(tmp_path, lang, sample_in, sample_out, new_in, new_out, buffer=2):
    sample = make_sample(tmp_path, "csv", sample_in, sample_out)
    out = generate("dyna", sample, tmp_path / "gen", lang)
    # sample is reproduced
    rows = run_module(lang, out, "dyna", sample / "input.csv", buffer=buffer, work=tmp_path)
    _check(rows, sample_out)
    # generalises to new data
    data = write_file(tmp_path / "another.csv", "csv", new_in)
    rows = run_module(lang, out, "dyna", data, buffer=buffer, work=tmp_path)
    _check(rows, new_out)
    return out, data


# ---------------------------------------------------------------- cumulative count

COUNT_SAMPLE_IN = [
    {"id": 1, "name": "Alice"},
    {"id": 2, "name": "Bob"},
    {"id": 3, "name": "Carol"},
    {"id": 4, "name": "Dave"},
]
COUNT_SAMPLE_OUT = [dict(r, row_num=i + 1) for i, r in enumerate(COUNT_SAMPLE_IN)]
COUNT_NEW_IN = [
    {"id": 101, "name": "Eve"},
    {"id": 102, "name": "Frank"},
    {"id": 103, "name": "Grace"},
    {"id": 104, "name": "Heidi"},
    {"id": 105, "name": "Ivan"},
]
COUNT_NEW_OUT = [dict(r, row_num=i + 1) for i, r in enumerate(COUNT_NEW_IN)]


def test_cumulative_count_restarts_on_new_data(tmp_path, lang):
    _run_case(tmp_path, lang, COUNT_SAMPLE_IN, COUNT_SAMPLE_OUT, COUNT_NEW_IN, COUNT_NEW_OUT)


# ---------------------------------------------------------------- filter + cumsum

CUMSUM_SAMPLE_IN = [
    {"id": 1, "amount": 100, "status": "ok"},
    {"id": 2, "amount": 50, "status": "void"},
    {"id": 3, "amount": 200, "status": "ok"},
    {"id": 4, "amount": 25, "status": "ok"},
    {"id": 5, "amount": 75, "status": "void"},
    {"id": 6, "amount": 10, "status": "ok"},
]
CUMSUM_SAMPLE_OUT = [
    {"id": 1, "amount": 100, "running_total": 100},
    {"id": 3, "amount": 200, "running_total": 300},
    {"id": 4, "amount": 25, "running_total": 325},
    {"id": 6, "amount": 10, "running_total": 335},
]
CUMSUM_NEW_IN = [
    {"id": 101, "amount": 50, "status": "ok"},
    {"id": 102, "amount": 75, "status": "ok"},
    {"id": 103, "amount": 30, "status": "void"},
    {"id": 104, "amount": 25, "status": "ok"},
    {"id": 105, "amount": 40, "status": "void"},
    {"id": 106, "amount": 5, "status": "ok"},
]
CUMSUM_NEW_OUT = [
    {"id": 101, "amount": 50, "running_total": 50},
    {"id": 102, "amount": 75, "running_total": 125},
    {"id": 104, "amount": 25, "running_total": 150},
    {"id": 106, "amount": 5, "running_total": 155},
]


def test_combined_filter_cumsum(tmp_path, lang):
    _run_case(tmp_path, lang, CUMSUM_SAMPLE_IN, CUMSUM_SAMPLE_OUT, CUMSUM_NEW_IN, CUMSUM_NEW_OUT)


@pytest.mark.parametrize("k", [1, 2, 3])
def test_combined_filter_cumsum_resume(tmp_path, lang, k):
    sample = make_sample(tmp_path, "csv", CUMSUM_SAMPLE_IN, CUMSUM_SAMPLE_OUT)
    out = generate("dyna", sample, tmp_path / "gen", lang)
    data = write_file(tmp_path / "another.csv", "csv", CUMSUM_NEW_IN)
    cache = tmp_path / "cache"
    first = run_module(lang, out, "dyna", data, buffer=1, cache_dir=cache, limit=k, work=tmp_path)
    rest = run_module(lang, out, "dyna", data, buffer=1, cache_dir=cache, work=tmp_path)
    _check(first + rest, CUMSUM_NEW_OUT)


# ---------------------------------------------------------------- neighbor filter "not equal"

NEQ_SAMPLE_IN = [
    {"id": 1, "value": 100},
    {"id": 2, "value": 150},
    {"id": 3, "value": 150},
    {"id": 4, "value": 200},
]
NEQ_SAMPLE_OUT = [
    {"id": 2, "value": 150},
    {"id": 4, "value": 200},
]
NEQ_NEW_IN = [
    {"id": 101, "value": 40},
    {"id": 102, "value": 50},
    {"id": 103, "value": 60},
    {"id": 104, "value": 60},
    {"id": 105, "value": 70},
]
NEQ_NEW_OUT = [
    {"id": 102, "value": 50},
    {"id": 103, "value": 60},
    {"id": 105, "value": 70},
]


def test_neighbor_filter_not_equal_previous(tmp_path, lang):
    _run_case(tmp_path, lang, NEQ_SAMPLE_IN, NEQ_SAMPLE_OUT, NEQ_NEW_IN, NEQ_NEW_OUT)
