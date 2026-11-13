"""Additional checkpoint-4 tests: spec example 3 and windows combined with filters."""
import pytest

from test_windows import centered, mean, nums, resume_runs


def test_spec_example3_row_number_and_rank_tsv(gen, tmp_path):
    cols_in = ["user_id", "day", "score"]
    cols_out = cols_in + ["row_number", "day_rank"]
    inp = [["u1", "2024-01-01", "10"], ["u1", "2024-01-01", "50"], ["u1", "2024-01-01", "30"],
           ["u2", "2024-01-01", "5"], ["u2", "2024-01-01", "15"]]
    out = [r + [n, k] for r, n, k in zip(inp, ["1", "2", "3", "1", "2"], ["3", "1", "2", "2", "1"])]
    gen.build("tsv", inp, out, cols_in, cols_out)
    new = [["a", "d", "4"], ["a", "d", "9"], ["b", "d", "1"], ["c", "d", "7"], ["c", "d", "8"],
           ["c", "d", "2"]]
    p = gen.data("d.tsv", "tsv", new, cols_in)
    got = gen.run(p, buffer=1)
    assert [r["row_number"] for r in got] == ["1", "2", "1", "1", "2", "3"]
    assert [r["day_rank"] for r in got] == ["2", "1", "1", "2", "1", "3"]
    assert resume_runs(gen, p, 1, (1, 3), tmp_path / "c") == got


def test_centered_window_with_row_filter(gen, tmp_path):
    xs = [10, 40, 20, 70, 0, 30, 90, 50, 60, 10, 80, 20, 35, 45]
    flags = ["y", "n", "y", "y", "n", "y", "y", "n", "y", "y", "y", "n", "y", "y"]
    rows = [{"x": x, "keep": f} for x, f in zip(xs, flags)]
    avg = centered(xs, 1, 1, mean)
    out = [dict(r, cavg=a) for r, a in zip(rows, avg) if r["keep"] == "y"]
    gen.build("jsonl", rows, out)
    new_x = [(i * 37) % 101 for i in range(60)]
    new = [{"x": x, "keep": "n" if i % 4 == 1 else "y"} for i, x in enumerate(new_x)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = [a for r, a in zip(new, centered(new_x, 1, 1, mean)) if r["keep"] == "y"]
    full = gen.run(p, buffer=1)
    assert [r["x"] for r in full] == [r["x"] for r in new if r["keep"] == "y"]
    assert nums(full, "cavg") == pytest.approx(exp)
    assert resume_runs(gen, p, 2, (1, 7, 20), tmp_path / "c") == full
