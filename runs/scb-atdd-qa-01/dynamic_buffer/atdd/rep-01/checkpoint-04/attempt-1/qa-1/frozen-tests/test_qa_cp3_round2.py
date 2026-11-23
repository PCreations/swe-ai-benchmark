"""QA checkpoint 3, round 2: state-machine labels driven by numeric thresholds,
where the sample's measurement column contains *repeated* values.

With duplicates in the sample, the generator used to pick exact-value equality
predicates (e.g. `value == "80"` -> mid) instead of numeric thresholds/bands,
so on new data a value of 90 was labelled `high` instead of `mid`, and toggles
never switched on unseen values. Thresholds must be inferred for every target.
"""

import pytest

from conftest import generate, make_sample, run_module, write_file
from test_native_targets import BUILDERS, _need_cargo, _need_cxx
from test_stateful import _rows, check, fsm


def _bands_ref(rows):
    return fsm(rows, "band", "low",
               [(lambda r: r["value"] >= 100, "high"),
                (lambda r: r["value"] <= 40, "low"),
                (lambda r: 80 <= r["value"] < 100, "mid")])


def _toggle_ref(rows):
    return fsm(rows, "state", "A",
               [(lambda r: r["value"] >= 250, "B"),
                (lambda r: r["value"] <= 150, "A")])


# repeated values: 80, 90, 120, 30, 60 appear more than once
_BAND_SAMPLE = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [15, 45, 90, 120, 60, 30, 120, 60, 80, 60, 30, 90, 60, 150, 30, 65, 100, 45, 80, 15])]
# 100 is the sample maximum, so `value == 100` and `value >= 100` select the same rows
_BAND_SAMPLE_MAX = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [15, 45, 90, 100, 60, 30, 85, 60, 100, 50, 30, 95, 60, 30, 65, 100, 45, 80, 15])]
_TOGGLE_SAMPLE = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [200, 210, 220, 260, 220, 200, 140, 200, 220, 300, 200, 140, 220, 260, 200, 100, 210])]


def _new(vals, start, n=150):
    return [{"id": start + i, "value": vals[(i * i * 5 + i * 3 + i // 7) % len(vals)]}
            for i in range(1, n + 1)]


SCENARIOS = {
    "bands_dup": (_BAND_SAMPLE, _new([5, 25, 35, 50, 55, 62, 82, 88, 90, 92, 105, 140, 170, 38], 1000),
                  _bands_ref),
    "bands_max": (_BAND_SAMPLE_MAX, _new([5, 25, 35, 50, 55, 62, 82, 88, 90, 92, 100, 38], 4000),
                  _bands_ref),
    "toggle_dup": (_TOGGLE_SAMPLE, _new([120, 130, 140, 200, 210, 260, 280, 300, 90, 220], 2000),
                   _toggle_ref),
}


def _sample(tmp_path, name):
    sample_in, new_in, ref = SCENARIOS[name]
    return make_sample(tmp_path / "s", "csv", sample_in, _rows(ref(sample_in))), new_in, ref


@pytest.mark.parametrize("name", sorted(SCENARIOS))
@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_native_numeric_fsm_with_repeated_values(tmp_path, target, name):
    (_need_cxx if target == "cpp" else _need_cargo)()
    sample, new_in, ref = _sample(tmp_path, name)
    gen = generate("dyna", sample, tmp_path / "gen", target)
    h = BUILDERS[target](gen, "dyna", tmp_path)
    check(h.run(sample / "input.csv", buffer=2), _rows(ref(SCENARIOS[name][0])), "csv")
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    expected = _rows(ref(new_in))
    check(h.run(data, buffer=4), expected, "csv")
    cache = tmp_path / "cache"
    first = h.run(data, buffer=4, cache_dir=cache, limit=5)
    check(first + h.run(data, buffer=4, cache_dir=cache), expected, "csv")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_interpreted_numeric_fsm_with_repeated_values(tmp_path, lang, name):
    sample, new_in, ref = _sample(tmp_path, name)
    gen = generate("dyna", sample, tmp_path / "gen", lang)
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    check(run_module(lang, gen, "dyna", data, buffer=4, work=tmp_path), _rows(ref(new_in)), "csv")
