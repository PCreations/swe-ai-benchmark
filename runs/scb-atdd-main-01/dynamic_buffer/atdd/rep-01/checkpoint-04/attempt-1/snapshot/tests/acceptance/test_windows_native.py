"""Checkpoint 4 on native targets (C++ / Rust): advanced windows, grouped state.

Reuses the compiled harness from test_native.py; results are checked against
explicit expectations and against the Python target.
"""
import pytest

from test_native import NATIVE, NativeGen, assert_same_as_python, norm_rows  # noqa: F401
from test_windows import (centered, contiguous_groups, grouped_row_number,
                          grouped_trailing, lower_median, mean, nums, rank_desc)


@pytest.fixture(params=NATIVE)
def ngen(tmp_path, request):
    return NativeGen(tmp_path, request.param)


def resume_runs(ngen, path, buffer, cuts, cache):
    parts = []
    for k in cuts:
        got = ngen.run(path, buffer=buffer, cache_dir=cache, limit=k)
        assert len(got) == k
        parts += got
    return parts + ngen.run(path, buffer=buffer, cache_dir=cache)


def test_native_centered_median_and_avg(ngen, tmp_path):
    xs = [5, 90, 12, 3, 77, 41, 8, 66, 25, 100, 1, 54, 33, 70, 19, 48]
    inp = [{"id": i, "v": v} for i, v in enumerate(xs)]
    med = centered(xs, 2, 2, lower_median)
    avg = centered(xs, 1, 1, mean)
    out = [dict(r, med5=m, cavg=a) for r, m, a in zip(inp, med, avg)]
    ngen.build("jsonl", inp, out, module="dynwin")
    vs = [(i * 53) % 97 for i in range(150)]
    p = ngen.data("d.jsonl", "jsonl", [{"id": i, "v": v} for i, v in enumerate(vs)])
    full = ngen.run(p, buffer=1)
    assert [int(r["id"]) for r in full] == list(range(150))
    assert nums(full, "med5") == pytest.approx(centered(vs, 2, 2, lower_median))
    assert nums(full, "cavg") == pytest.approx(centered(vs, 1, 1, mean))
    assert ngen.run(p, buffer=64) == full
    assert_same_as_python(ngen, p, full)
    assert resume_runs(ngen, p, 2, (1, 1, 7, 60), tmp_path / "c") == full


def test_native_grouped_median_and_row_number(ngen, tmp_path):
    users = ["u1", "u2", "u1", "u1", "u3", "u2", "u1", "u2", "u3", "u1", "u2", "u3", "u3", "u1"]
    scores = [10, 5, 20, 100, 7, 15, 40, 25, 70, 30, 1, 2, 50, 60]
    inp = [{"user_id": u, "score": s} for u, s in zip(users, scores)]
    med = grouped_trailing(inp, ["user_id"], "score", 3, lower_median)
    rn = grouped_row_number(inp, ["user_id"])
    out = [dict(r, median3=m, rn=n) for r, m, n in zip(inp, med, rn)]
    ngen.build("jsonl", inp, out, module="dyngrp")
    new = [{"user_id": "g%d" % ((i * 7 + i // 3) % 300), "score": (i * 41) % 97}
           for i in range(900)]
    p = ngen.data("d.jsonl", "jsonl", new)
    full = ngen.run(p, buffer=2)
    assert [r["user_id"] for r in full] == [r["user_id"] for r in new]
    assert nums(full, "median3") == pytest.approx(
        grouped_trailing(new, ["user_id"], "score", 3, lower_median))
    assert [int(r["rn"]) for r in full] == grouped_row_number(new, ["user_id"])
    assert_same_as_python(ngen, p, full)
    assert resume_runs(ngen, p, 2, (1, 299, 350), tmp_path / "c") == full


def test_native_rank_within_contiguous_partition(ngen, tmp_path):
    def ref(rows):
        out = []
        for g in contiguous_groups(rows, ["team"]):
            for r, k in zip(g, rank_desc([r["pts"] for r in g])):
                out.append(dict(r, rnk=k))
        return out
    teams = ["A"] * 4 + ["B"] * 3 + ["C"] * 5 + ["D"] * 2
    pts = [10, 40, 20, 30, 5, 9, 7, 8, 1, 6, 3, 2, 11, 12]
    inp = [{"team": t, "pts": x} for t, x in zip(teams, pts)]
    ngen.build("jsonl", inp, ref(inp), module="dynrank")
    new, i = [], 0
    for g in range(40):
        for _ in range(1 + (g * 5) % 6):
            new.append({"team": "T%d" % g, "pts": (i * 37) % 101})
            i += 1
    p = ngen.data("d.jsonl", "jsonl", new)
    full = ngen.run(p, buffer=1)
    assert [int(r["rnk"]) for r in full] == [r["rnk"] for r in ref(new)]
    assert_same_as_python(ngen, p, full)
    assert resume_runs(ngen, p, 1, (1, 3, 20), tmp_path / "c") == full
