"""QA checkpoint 3, round 1: finite-state-machine labels driven by numeric
thresholds over CSV input, for the native (C++ / Rust) targets.

QA observed that for CSV samples where a state label (e.g. `band` low/mid/high,
or `state` A/B) switches when the numeric `value` column crosses thresholds,
the C++ and Rust modules never leave the initial state, while Python/JS do.
CSV cells are strings ('15'), so the generated predicate must compare them
numerically, exactly like the Python/JS targets do.
"""

import pytest

from conftest import generate, make_sample, run_module, write_file
from test_native_targets import BUILDERS, _need_cargo, _need_cxx
from test_stateful import _rows, check, fsm


def _bands_ref(rows):
    # value >= 100 -> high, value <= 40 -> low, 80 <= value < 100 -> mid, else keep
    return fsm(rows, "band", "low",
               [(lambda r: r["value"] >= 100, "high"),
                (lambda r: r["value"] <= 40, "low"),
                (lambda r: 80 <= r["value"] < 100, "mid")])


_BAND_SAMPLE = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [15, 45, 90, 120, 60, 30, 150, 70, 85, 50, 10, 95, 55, 130, 35, 65, 100, 40, 80, 20])]


def _band_new(n):
    # only values whose band the sample determines unambiguously (no 70<x<80, 95<x<100)
    vals = [5, 25, 45, 60, 62, 82, 90, 92, 105, 140, 170, 55, 38, 66]
    return [{"id": 1000 + i, "value": vals[(i * i * 5 + i * 3 + i // 7) % len(vals)]}
            for i in range(1, n + 1)]


def _toggle_ref(rows):
    # value >= 250 -> B, value <= 150 -> A, else keep
    return fsm(rows, "state", "A",
               [(lambda r: r["value"] >= 250, "B"),
                (lambda r: r["value"] <= 150, "A")])


_TOGGLE_SAMPLE = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [200, 210, 220, 260, 230, 200, 140, 190, 240, 300, 180, 120, 220, 255, 160, 100, 205])]


def _toggle_new(n):
    vals = [120, 160, 200, 240, 260, 300, 150, 180, 220, 250, 90, 230]
    return [{"id": 2000 + i, "value": vals[(i * i * 5 + i * 3 + i // 7) % len(vals)]}
            for i in range(1, n + 1)]


# Same toggle, but every sample value is distinct (a measurement column, not an
# id): numeric thresholds must still be usable as state-machine rules.
_TOGGLE_UNIQUE_SAMPLE = [{"id": 101 + i, "value": v} for i, v in enumerate(
    [200, 210, 220, 260, 230, 205, 140, 190, 240, 300, 180, 120, 225, 255, 160, 100, 215])]


def _toggle_unique_new(n):
    # avoid the undetermined gaps 140 < x < 160 and 240 < x < 255
    vals = [120, 170, 200, 235, 260, 300, 130, 180, 220, 280, 90, 230]
    return [{"id": 3000 + i, "value": vals[(i * i * 5 + i * 3 + i // 7) % len(vals)]}
            for i in range(1, n + 1)]


SCENARIOS = {
    "toggle_unique_values": (_TOGGLE_UNIQUE_SAMPLE, _toggle_unique_new(200), _toggle_ref),
    "threshold_bands": (_BAND_SAMPLE, _band_new(200), _bands_ref),
    "toggle_label": (_TOGGLE_SAMPLE, _toggle_new(200), _toggle_ref),
}


def _sample(tmp_path, name):
    sample_in, new_in, ref = SCENARIOS[name]
    sample_out = _rows(ref(sample_in))
    # sanity: the scenario really exercises transitions
    assert len({r[k] for r in sample_out for k in r if k in ("band", "state")}) >= 2
    return make_sample(tmp_path / "s", "csv", sample_in, sample_out), new_in, ref


@pytest.mark.parametrize("name", sorted(SCENARIOS))
@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_native_csv_numeric_state_machine(tmp_path, target, name):
    (_need_cxx if target == "cpp" else _need_cargo)()
    sample, new_in, ref = _sample(tmp_path, name)
    gen = generate("dyna", sample, tmp_path / "gen", target)
    h = BUILDERS[target](gen, "dyna", tmp_path)
    # reproduces the sample
    check(h.run(sample / "input.csv", buffer=2), _rows(ref(SCENARIOS[name][0])), "csv")
    # generalises to new data, independent of buffer
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    expected = _rows(ref(new_in))
    for buffer in (1, 4, 1024):
        check(h.run(data, buffer=buffer), expected, "csv")
    # resume across processes
    cache = tmp_path / "cache"
    first = h.run(data, buffer=4, cache_dir=cache, limit=5)
    assert len(first) == 5
    check(first + h.run(data, buffer=4, cache_dir=cache), expected, "csv")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_csv_numeric_state_machine_interpreted(tmp_path, lang, name):
    sample, new_in, ref = _sample(tmp_path, name)
    gen = generate("dyna", sample, tmp_path / "gen", lang)
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    check(run_module(lang, gen, "dyna", data, buffer=4, work=tmp_path), _rows(ref(new_in)), "csv")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_native_csv_state_machine_matches_python(tmp_path, name):
    """The C++ target produces exactly the same rows as the Python target."""
    _need_cxx()
    sample, new_in, _ = _sample(tmp_path, name)
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    pygen = generate("dyna", sample, tmp_path / "genpy", "python")
    py_rows = run_module("python", pygen, "dyna", data, buffer=4, work=tmp_path)
    gen = generate("dyna", sample, tmp_path / "gen", "cpp")
    h = BUILDERS["cpp"](gen, "dyna", tmp_path)
    check(h.run(data, buffer=4), py_rows, "csv")
