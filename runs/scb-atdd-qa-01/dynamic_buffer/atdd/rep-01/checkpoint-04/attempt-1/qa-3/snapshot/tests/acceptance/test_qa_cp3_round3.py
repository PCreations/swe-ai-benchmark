"""QA checkpoint 3, round 3: threshold bands where the label is a pure function
of the numeric value (value < 50 -> low, < 80 -> mid, else high).

Rules inferred only from the sample's switching rows left gaps: on new data an
unseen value could keep the previous band. The bands must tile the value line.
"""

import pytest

from conftest import generate, make_sample, run_module, write_file
from test_native_targets import BUILDERS, _need_cargo, _need_cxx
from test_stateful import _rows, check


def _ref(rows):
    return [dict(r, band="low" if r["value"] < 50 else ("mid" if r["value"] < 80 else "high"))
            for r in rows]


_SAMPLE = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [15, 45, 90, 30, 65, 120, 55, 10, 85, 70, 40, 100])]
_NEW = [{"id": 1000 + i, "value": v} for i, v in enumerate(
    [45, 120, 42, 95, 60, 20, 150, 75, 5, 82, 48, 58, 90, 44, 66, 130])]


def _sample(tmp_path):
    return make_sample(tmp_path / "s", "csv", _SAMPLE, _rows(_ref(_SAMPLE)))


@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_native_stateless_threshold_bands(tmp_path, target):
    (_need_cxx if target == "cpp" else _need_cargo)()
    gen = generate("dyna", _sample(tmp_path), tmp_path / "gen", target)
    h = BUILDERS[target](gen, "dyna", tmp_path)
    data = write_file(tmp_path / "data.csv", "csv", _NEW)
    expected = _rows(_ref(_NEW))
    check(h.run(data, buffer=2), expected, "csv")
    cache = tmp_path / "cache"
    first = h.run(data, buffer=2, cache_dir=cache, limit=3)
    check(first + h.run(data, buffer=2, cache_dir=cache), expected, "csv")


def test_interpreted_stateless_threshold_bands(tmp_path, lang):
    gen = generate("dyna", _sample(tmp_path), tmp_path / "gen", lang)
    data = write_file(tmp_path / "data.csv", "csv", _NEW)
    check(run_module(lang, gen, "dyna", data, buffer=2, work=tmp_path), _rows(_ref(_NEW)), "csv")
