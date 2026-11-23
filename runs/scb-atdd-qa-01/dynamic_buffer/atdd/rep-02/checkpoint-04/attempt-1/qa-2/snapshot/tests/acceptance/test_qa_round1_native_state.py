"""QA round 1 (native checkpoint): state-label columns inferred from the sample.

QA saw the generated module emit ``None`` for the label column ("band" /
"state") on new data with ids 101.. (C++ and Rust reported). Reproduced via the
public CLI; the same defect is visible on every target, so all targets are
exercised (the spec requires identical behavior across languages).

* threshold bands: the label is "low" / "mid" / "high" depending on which value
  range the row falls in. The new data only uses values that lie clearly inside
  the ranges shown by the sample (no value falls in a gap between bands), so
  the expected labels are unambiguous.
* toggle label: a two-state machine that flips between "off" and "on" on every
  row, starting with "off". Ids are consecutive and the first id is odd in both
  the sample and the new data, so even an id-parity reading gives the same
  labels. Resume via cache_dir must restore the toggle state.
"""
import pytest

from conftest import LANGS, NATIVE_LANGS, assert_rows_equal, generate, run, run_all, write_csv

ALL_LANGS = list(LANGS) + list(NATIVE_LANGS)


def _setup(tmp_path, lang, col, sample_in, sample_out, new_rows):
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", ["id", "value"], sample_in)
    write_csv(sample / "output.csv", ["id", "value", col], sample_out)
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, ["id", "value"], new_rows)
    return out, data


def _check(tmp_path, lang, out, data, expected):
    for buf in (1, 4, 1024):
        assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
    cache = tmp_path / f"cache_{lang}"
    parts = run(lang, out, "dyna", [(str(data), 2), (str(data), 3), (str(data), -1)],
                buffer=4, cache_dir=cache)
    assert_rows_equal([r for p in parts for r in p], expected)


def _band(v):
    return "low" if v <= 20 else ("mid" if v <= 60 else "high")


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_state_threshold_bands(tmp_path, lang):
    sample_vals = [10, 40, 80, 20, 55, 95, 5, 60, 85, 0, 45, 100]
    sample_in = [[i + 1, v] for i, v in enumerate(sample_vals)]
    sample_out = [[i + 1, v, _band(v)] for i, v in enumerate(sample_vals)]
    new_vals = [15, 45, 90, 12, 50, 85, 3, 58, 99, 18, 42, 88]
    out, data = _setup(tmp_path, lang, "band", sample_in, sample_out,
                       [[101 + i, v] for i, v in enumerate(new_vals)])
    expected = [{"id": str(101 + i), "value": str(v), "band": _band(v)}
                for i, v in enumerate(new_vals)]
    _check(tmp_path, lang, out, data, expected)


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_state_toggle_label(tmp_path, lang):
    sample_vals = [100, 110, 120, 130, 140, 150, 160, 170]
    sample_in = [[i + 1, v] for i, v in enumerate(sample_vals)]
    sample_out = [[i + 1, v, "off" if i % 2 == 0 else "on"] for i, v in enumerate(sample_vals)]
    new_vals = [200 + 10 * i for i in range(11)]
    out, data = _setup(tmp_path, lang, "state", sample_in, sample_out,
                       [[101 + i, v] for i, v in enumerate(new_vals)])
    expected = [{"id": str(101 + i), "value": str(v), "state": "off" if i % 2 == 0 else "on"}
                for i, v in enumerate(new_vals)]
    _check(tmp_path, lang, out, data, expected)
