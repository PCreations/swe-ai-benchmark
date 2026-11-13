"""Extra checkpoint-3 checks: numeric string formatting (round/repr rules) of
stateful columns must be identical between the Python and native targets."""
import pytest

from conftest import generate, run_module, write_sample
from native_helpers import build_native


def _fmt(y):
    y = round(y, 10)
    return str(int(y)) if y == int(y) else repr(y)


@pytest.mark.parametrize("lang", ["cpp", "rust"])
def test_native_csv_window_mean_number_formatting_matches_python(tmp_path, lang):
    vals = [1, 2, 4, 7, 3, 9]
    means = [sum(vals[max(0, i - 2): i + 1]) / len(vals[max(0, i - 2): i + 1])
             for i in range(len(vals))]
    inp = "i,x\n" + "".join(f"{i},{v}\n" for i, v in enumerate(vals))
    out = "i,x,m\n" + "".join(f"{i},{v},{_fmt(m)}\n"
                              for i, (v, m) in enumerate(zip(vals, means)))
    sample = write_sample(tmp_path / "s", "csv", inp, out)
    mod = build_native(sample, tmp_path, lang)
    py = generate(sample, tmp_path / "py")
    data = tmp_path / "d.csv"
    xs = [1, 2, 1e20, 3.5e-7, -0.1, 123456789.123, 7, 1e-9, 2, 5]
    data.write_text("i,x\n" + "".join(f"{i},{v}\n" for i, v in enumerate(xs)),
                    encoding="utf-8")
    expected = run_module(py, data, buffer=2)
    assert mod.run(data, buffer=2) == expected
    assert mod.resume(data, 2, [3], tmp_path / "cache") == expected
