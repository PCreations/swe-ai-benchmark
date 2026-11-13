"""Acceptance tests (checkpoint 4): advanced windows and multi-dimensional state.

Covers centered / lookahead windows (avg, median), lower-middle median,
partitioned (grouped) windows and counters keyed by 1 or 2 columns,
rank / dense_rank / distance-from-end within contiguous partitions,
multi-predicate and gap-threshold segment resets combined with per-segment
state, composite outputs from the same window, and buffer/resume semantics
for all of the above (Python + JavaScript targets; C++ when available).
"""
import pytest

from conftest import run_generator, make_sample


# ---------------------------------------------------------------------------
# helpers (reference semantics)
# ---------------------------------------------------------------------------
def resume_runs(gen, path, buffer, cuts, cache):
    parts = []
    for k in cuts:
        got = gen.run(path, buffer=buffer, cache_dir=cache, limit=k)
        assert len(got) == k
        parts += got
    parts += gen.run(path, buffer=buffer, cache_dir=cache)
    return parts


def mean(v):
    return sum(v) / len(v)


def lower_median(v):
    s = sorted(v)
    return s[(len(s) - 1) // 2]


def centered(xs, L, R, fn):
    n = len(xs)
    return [fn(xs[max(0, i - L): min(n, i + R + 1)]) for i in range(n)]


def grouped_trailing(rows, keys, col, w, fn):
    hist, out = {}, []
    for r in rows:
        k = tuple(r[c] for c in keys)
        h = hist.setdefault(k, [])
        h.append(r[col])
        out.append(fn(h[-w:]))
    return out


def grouped_row_number(rows, keys):
    cnt, out = {}, []
    for r in rows:
        k = tuple(r[c] for c in keys)
        cnt[k] = cnt.get(k, 0) + 1
        out.append(cnt[k])
    return out


def contiguous_groups(rows, keys):
    groups, cur = [], []
    for r in rows:
        if cur and tuple(r[c] for c in keys) != tuple(cur[-1][c] for c in keys):
            groups.append(cur)
            cur = []
        cur.append(r)
    if cur:
        groups.append(cur)
    return groups


def rank_desc(vals):
    return [1 + sum(1 for o in vals if o > v) for v in vals]


def dense_rank_desc(vals):
    distinct = sorted(set(vals), reverse=True)
    return [distinct.index(v) + 1 for v in vals]


def nums(rows, col):
    return [float(r[col]) for r in rows]


# ---------------------------------------------------------------------------
# 1. Centered / symmetric windows
# ---------------------------------------------------------------------------
CAVG_X = [10, 40, 20, 70, 0, 30, 90, 50, 60, 10, 80, 20]


def _build_centered_avg(gen):
    inp = [{"i": i + 1, "x": x} for i, x in enumerate(CAVG_X)]
    avg = centered(CAVG_X, 1, 1, mean)
    out = [dict(r, cavg=a) for r, a in zip(inp, avg)]
    gen.build("jsonl", inp, out)


def _centered_avg_data(gen, n=140):
    xs = [(i * 37) % 101 - 20 for i in range(n)]
    rows = [{"i": i + 1, "x": x} for i, x in enumerate(xs)]
    return gen.data("d.jsonl", "jsonl", rows), rows, xs


def test_centered_avg_pm1_truncated_at_edges(gen):
    _build_centered_avg(gen)
    p, rows, xs = _centered_avg_data(gen)
    exp = centered(xs, 1, 1, mean)
    for b in (1, 2, 1000):
        got = gen.run(p, buffer=b)
        assert [r["i"] for r in got] == [r["i"] for r in rows]
        assert [r["x"] for r in got] == xs
        assert nums(got, "cavg") == pytest.approx(exp)
        assert set(got[0]) == {"i", "x", "cavg"}


def test_centered_avg_short_inputs(gen):
    _build_centered_avg(gen)
    one = gen.data("one.jsonl", "jsonl", [{"i": 1, "x": 7}])
    got = gen.run(one, buffer=1)
    assert len(got) == 1 and float(got[0]["cavg"]) == pytest.approx(7)
    two = gen.data("two.jsonl", "jsonl", [{"i": 1, "x": 4}, {"i": 2, "x": 10}])
    got = gen.run(two, buffer=1)
    assert nums(got, "cavg") == pytest.approx([7, 7])


@pytest.mark.parametrize("cuts", [(1,), (1, 1, 1, 1), (5, 23, 61), (139,)])
def test_centered_avg_resume(gen, tmp_path, cuts):
    _build_centered_avg(gen)
    p, rows, xs = _centered_avg_data(gen)
    full = gen.run(p, buffer=2)
    assert nums(full, "cavg") == pytest.approx(centered(xs, 1, 1, mean))
    assert resume_runs(gen, p, 2, cuts, tmp_path / "cache") == full


MED_X = [5, 90, 12, 3, 77, 41, 8, 66, 25, 100, 1, 54, 33, 70, 19, 48]


def _build_centered_median5(gen):
    inp = [{"id": f"r{i}", "v": v} for i, v in enumerate(MED_X)]
    med = centered(MED_X, 2, 2, lower_median)
    out = [dict(r, med5=m) for r, m in zip(inp, med)]
    gen.build("json", inp, out)


def test_centered_median_pm2_buffer_smaller_than_window(gen, tmp_path):
    _build_centered_median5(gen)
    vs = [(i * 53) % 97 for i in range(150)]
    rows = [{"id": f"n{i}", "v": v} for i, v in enumerate(vs)]
    p = gen.data("d.json", "json", rows)
    exp = centered(vs, 2, 2, lower_median)
    full = gen.run(p, buffer=1)
    assert [r["id"] for r in full] == [r["id"] for r in rows]
    assert nums(full, "med5") == pytest.approx(exp)
    assert gen.run(p, buffer=3) == full
    assert gen.run(p, buffer=500) == full
    assert resume_runs(gen, p, 1, (1, 2, 3, 17, 50), tmp_path / "c") == full


def test_lookahead_only_median3_csv(gen, tmp_path):
    xs = [10, 100, 30, 20, 40, 5, 60, 55, 15, 80, 70, 25]
    cols_in, cols_out = ["i", "value"], ["i", "value", "med3"]
    inp = [[str(i + 1), str(x)] for i, x in enumerate(xs)]
    med = centered(xs, 0, 2, lower_median)
    out = [r + [str(m)] for r, m in zip(inp, med)]
    gen.build("csv", inp, out, cols_in, cols_out)
    new = [(i * 29) % 83 for i in range(120)]
    p = gen.data("d.csv", "csv", [[str(i + 1), str(x)] for i, x in enumerate(new)], cols_in)
    exp = centered(new, 0, 2, lower_median)
    full = gen.run(p, buffer=1)
    assert [r["i"] for r in full] == [str(i + 1) for i in range(120)]
    assert nums(full, "med3") == pytest.approx(exp)
    assert gen.run(p, buffer=64) == full
    assert resume_runs(gen, p, 2, (1, 118, 1), tmp_path / "c") == full


def test_wide_centered_window_l8_r8(gen, tmp_path):
    xs = [(i * 17) % 41 for i in range(30)]
    inp = [{"k": i, "x": x} for i, x in enumerate(xs)]
    out = [dict(r, wavg=a) for r, a in zip(inp, centered(xs, 8, 8, mean))]
    gen.build("jsonl", inp, out)
    new = [(i * 13) % 59 - 7 for i in range(200)]
    p = gen.data("d.jsonl", "jsonl", [{"k": i, "x": x} for i, x in enumerate(new)])
    full = gen.run(p, buffer=4)
    assert [r["k"] for r in full] == list(range(200))
    assert nums(full, "wavg") == pytest.approx(centered(new, 8, 8, mean))
    assert resume_runs(gen, p, 4, (3, 9, 40), tmp_path / "c") == full


def test_asymmetric_window_l3_r1_median_even_counts(gen):
    xs = [8, 3, 50, 21, 9, 14, 70, 2, 33, 61, 5, 18, 44]
    inp = [{"x": x, "tag": "t%d" % i} for i, x in enumerate(xs)]
    out = [dict(r, m=v) for r, v in zip(inp, centered(xs, 3, 1, lower_median))]
    gen.build("jsonl", inp, out)
    new = [(i * 31) % 67 for i in range(100)]
    p = gen.data("d.jsonl", "jsonl", [{"x": x, "tag": "n%d" % i} for i, x in enumerate(new)])
    exp = centered(new, 3, 1, lower_median)
    for b in (1, 5):
        assert nums(gen.run(p, buffer=b), "m") == pytest.approx(exp)


# ---------------------------------------------------------------------------
# 2. Partitioned (grouped) windows
# ---------------------------------------------------------------------------
GROUP_IN = ["user_id", "score"]
GROUP_OUT = ["user_id", "score", "median3"]
SAMPLE_USERS = ["u1", "u2", "u1", "u1", "u3", "u2", "u1", "u2", "u3", "u1", "u2", "u3", "u3", "u1"]
SAMPLE_SCORES = [10, 5, 20, 100, 7, 15, 40, 25, 70, 30, 1, 2, 50, 60]


def _build_grouped_median(gen):
    rows = [{"user_id": u, "score": s} for u, s in zip(SAMPLE_USERS, SAMPLE_SCORES)]
    med = grouped_trailing(rows, ["user_id"], "score", 3, lower_median)
    inp = [[r["user_id"], str(r["score"])] for r in rows]
    out = [row + [str(m)] for row, m in zip(inp, med)]
    gen.build("csv", inp, out, GROUP_IN, GROUP_OUT)


def _grouped_data(gen, n, ngroups):
    rows = [{"user_id": "g%d" % ((i * 7 + i // 3) % ngroups), "score": (i * 41) % 97}
            for i in range(n)]
    p = gen.data("d.csv", "csv", [[r["user_id"], str(r["score"])] for r in rows], GROUP_IN)
    return p, rows


def test_grouped_trailing_median_per_user(gen):
    _build_grouped_median(gen)
    p, rows = _grouped_data(gen, 200, 9)
    exp = grouped_trailing(rows, ["user_id"], "score", 3, lower_median)
    for b in (1, 4, 1000):
        got = gen.run(p, buffer=b)
        assert [r["user_id"] for r in got] == [r["user_id"] for r in rows]
        assert [r["score"] for r in got] == [str(r["score"]) for r in rows]
        assert nums(got, "median3") == pytest.approx(exp)


def test_grouped_window_many_groups_small_buffer_resume(gen, tmp_path):
    _build_grouped_median(gen)
    p, rows = _grouped_data(gen, 900, 300)
    exp = grouped_trailing(rows, ["user_id"], "score", 3, lower_median)
    full = gen.run(p, buffer=2)
    assert nums(full, "median3") == pytest.approx(exp)
    assert resume_runs(gen, p, 2, (1, 299, 7, 350), tmp_path / "c") == full


def test_grouped_row_number_two_key_partition(gen, tmp_path):
    a = ["x", "y", "x", "x", "y", "x", "y", "y", "x", "x", "y", "x"]
    b = ["p", "p", "q", "p", "q", "q", "p", "q", "p", "q", "p", "p"]
    inp = [{"a": ai, "b": bi, "v": i * 3} for i, (ai, bi) in enumerate(zip(a, b))]
    rn = grouped_row_number(inp, ["a", "b"])
    out = [dict(r, rn=n) for r, n in zip(inp, rn)]
    gen.build("jsonl", inp, out)
    new = [{"a": "abc"[(i * 5) % 3 if i % 4 else 0], "b": "pqr"[(i // 2) % 3], "v": i}
           for i in range(180)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = [dict(r, rn=n) for r, n in zip(new, grouped_row_number(new, ["a", "b"]))]
    full = gen.run(p, buffer=1)
    assert full == exp
    assert resume_runs(gen, p, 3, (1, 10, 77), tmp_path / "c") == full


def test_grouped_composite_avg_and_median_same_window(gen, tmp_path):
    users = ["a", "b", "a", "c", "a", "b", "a", "c", "b", "a", "c", "b", "a", "c"]
    vals = [4, 10, 8, 1, 30, 2, 6, 9, 50, 12, 3, 7, 0, 21]
    inp = [{"user": u, "val": v} for u, v in zip(users, vals)]
    avg = grouped_trailing(inp, ["user"], "val", 4, mean)
    med = grouped_trailing(inp, ["user"], "val", 4, lower_median)
    rn = grouped_row_number(inp, ["user"])
    out = [dict(r, avg4=a_, med4=m, n=k) for r, a_, m, k in zip(inp, avg, med, rn)]
    gen.build("jsonl", inp, out)
    new = [{"user": "u%d" % ((i * 3) % 11), "val": (i * 19) % 43} for i in range(250)]
    p = gen.data("d.jsonl", "jsonl", new)
    full = gen.run(p, buffer=3)
    assert [r["user"] for r in full] == [r["user"] for r in new]
    assert nums(full, "avg4") == pytest.approx(grouped_trailing(new, ["user"], "val", 4, mean))
    assert nums(full, "med4") == pytest.approx(
        grouped_trailing(new, ["user"], "val", 4, lower_median))
    assert [int(r["n"]) for r in full] == grouped_row_number(new, ["user"])
    assert resume_runs(gen, p, 3, (2, 31, 100), tmp_path / "c") == full


def test_grouped_centered_avg_per_partition(gen, tmp_path):
    """Centered +-1 window evaluated among rows of the same key only."""
    def ref(rows):
        idx = {}
        for j, r in enumerate(rows):
            idx.setdefault(r["k"], []).append(j)
        out = [None] * len(rows)
        for js in idx.values():
            xs = [rows[j]["x"] for j in js]
            for j, a in zip(js, centered(xs, 1, 1, mean)):
                out[j] = a
        return out
    keys = ["a", "a", "b", "a", "b", "b", "a", "b", "a", "a", "b", "b", "a"]
    xs = [1, 9, 100, 5, 300, 200, 13, 50, 21, 2, 400, 10, 8]
    inp = [{"k": k, "x": x} for k, x in zip(keys, xs)]
    out = [dict(r, cavg=a) for r, a in zip(inp, ref(inp))]
    gen.build("jsonl", inp, out)
    # bounded gap between consecutive rows of the same key (lookahead <= 8)
    new = [{"k": "abc"[i % 3] if i % 7 else "abc"[(i + 1) % 3], "x": (i * 23) % 71}
           for i in range(120)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = ref(new)
    full = gen.run(p, buffer=1)
    assert [r["k"] for r in full] == [r["k"] for r in new]
    assert nums(full, "cavg") == pytest.approx(exp)
    assert resume_runs(gen, p, 2, (1, 5, 40), tmp_path / "c") == full


# ---------------------------------------------------------------------------
# 3. Ranking and positional functions within contiguous partitions
# ---------------------------------------------------------------------------
RANK_IN = ["user_id", "day", "score"]
RANK_OUT = ["user_id", "day", "score", "row_number", "day_rank"]


def _rank_ref(rows):
    out = []
    for g in contiguous_groups(rows, ["user_id", "day"]):
        rk = rank_desc([int(r["score"]) for r in g])
        for n, (r, k) in enumerate(zip(g, rk), 1):
            out.append(dict(r, row_number=n, day_rank=k))
    return out


def test_rank_desc_within_two_key_partition_tsv(gen, tmp_path):
    sample = [("u1", "d1", 10), ("u1", "d1", 50), ("u1", "d1", 30),
              ("u1", "d2", 7), ("u1", "d2", 3),
              ("u2", "d1", 5), ("u2", "d1", 15),
              ("u2", "d2", 40), ("u2", "d2", 90), ("u2", "d2", 20), ("u2", "d2", 60),
              ("u3", "d2", 8), ("u3", "d2", 4)]
    rows = [dict(zip(RANK_IN, (u, d, str(s)))) for u, d, s in sample]
    ref = _rank_ref(rows)
    gen.build("tsv", [[r[c] for c in RANK_IN] for r in rows],
              [[str(r[c]) for c in RANK_OUT] for r in ref], RANK_IN, RANK_OUT)
    new, i = [], 0
    for g in range(40):
        size = 1 + (g * 3) % 5
        for _ in range(size):
            new.append({"user_id": "u%d" % (g // 2), "day": "d%d" % ((g + g // 2) % 2),
                        "score": str((i * 37) % 101)})
            i += 1
    p = gen.data("d.tsv", "tsv", [[r[c] for c in RANK_IN] for r in new], RANK_IN)
    exp = _rank_ref(new)
    full = gen.run(p, buffer=1)
    assert [r["score"] for r in full] == [r["score"] for r in new]
    assert [int(float(r["row_number"])) for r in full] == [r["row_number"] for r in exp]
    assert [int(float(r["day_rank"])) for r in full] == [r["day_rank"] for r in exp]
    assert gen.run(p, buffer=100) == full
    assert resume_runs(gen, p, 2, (1, 2, 9, 33), tmp_path / "c") == full


def _team_ranks(rows):
    out = []
    for g in contiguous_groups(rows, ["team"]):
        pts = [r["pts"] for r in g]
        for r, rk, dr in zip(g, rank_desc(pts), dense_rank_desc(pts)):
            out.append(dict(r, rnk=rk, drnk=dr))
    return out


def test_rank_and_dense_rank_with_ties(gen, tmp_path):
    teams = ["A"] * 5 + ["B"] * 4 + ["C"] * 3 + ["D"] * 2
    pts = [10, 30, 10, 20, 30, 5, 5, 5, 9, 7, 8, 7, 1, 2]
    inp = [{"team": t, "pts": p} for t, p in zip(teams, pts)]
    gen.build("jsonl", inp, _team_ranks(inp))
    new, i = [], 0
    for g in range(35):
        for _ in range(1 + (g * 5) % 6):
            new.append({"team": "T%d" % g, "pts": (i * 7) % 5})
            i += 1
    p = gen.data("d.jsonl", "jsonl", new)
    exp = _team_ranks(new)
    full = gen.run(p, buffer=2)
    assert [r["pts"] for r in full] == [r["pts"] for r in new]
    assert [int(r["rnk"]) for r in full] == [r["rnk"] for r in exp]
    assert [int(r["drnk"]) for r in full] == [r["drnk"] for r in exp]
    assert resume_runs(gen, p, 1, (1, 4, 20), tmp_path / "c") == full


def _from_end(rows):
    out = []
    for g in contiguous_groups(rows, ["grp"]):
        n = len(g)
        for j, r in enumerate(g):
            out.append(dict(r, pos=j + 1, from_end=n - j))
    return out


def test_position_and_distance_from_group_end(gen, tmp_path):
    grp = list("aaabccccdeeffff")
    inp = [{"grp": g, "v": i} for i, g in enumerate(grp)]
    gen.build("jsonl", inp, _from_end(inp))
    new, i = [], 0
    for g in range(50):
        for _ in range(1 + (g * 7) % 6):
            new.append({"grp": "g%d" % g, "v": i})
            i += 1
    p = gen.data("d.jsonl", "jsonl", new)
    exp = _from_end(new)
    full = gen.run(p, buffer=1)
    assert [(r["v"], int(r["pos"]), int(r["from_end"])) for r in full] == \
        [(r["v"], r["pos"], r["from_end"]) for r in exp]
    assert gen.run(p, buffer=9) == full
    assert resume_runs(gen, p, 1, (1, 1, 2, 3, 50), tmp_path / "c") == full


# ---------------------------------------------------------------------------
# 4. Complex state resets combined with per-segment state
# ---------------------------------------------------------------------------
def _gap_segments(rows, gap=5):
    last, seg, pos, tot, out = {}, {}, {}, {}, []
    for r in rows:
        s = r["session"]
        if s not in last or r["t"] - last[s] >= gap:
            seg[s] = seg.get(s, 0) + 1
            pos[s] = 0
            tot[s] = 0
        last[s] = r["t"]
        pos[s] += 1
        tot[s] += r["value"]
        out.append(dict(r, segment_id=seg[s], seg_pos=pos[s], seg_sum=tot[s]))
    return out


def test_gap_threshold_segments_per_session(gen, tmp_path):
    spec = [("s1", 1, 10), ("s2", 1, 5), ("s1", 2, 20), ("s1", 10, 0), ("s2", 5, 15),
            ("s1", 11, 30), ("s2", 10, 3), ("s1", 15, 8), ("s2", 11, 4), ("s1", 20, 6),
            ("s2", 18, 9), ("s1", 22, 1), ("s2", 20, 2), ("s1", 31, 7), ("s2", 24, 12)]
    inp = [{"session": s, "t": t, "value": v} for s, t, v in spec]
    gen.build("json", inp, _gap_segments(inp))
    clock = {"s1": 0, "s2": 0, "s3": 0}
    new = []
    for i in range(200):
        s = "s%d" % (1 + (i * 2 + i // 5) % 3)
        clock[s] += [1, 4, 5, 2, 9, 3, 6, 1][(i * 3) % 8]
        new.append({"session": s, "t": clock[s], "value": (i * 13) % 17})
    p = gen.data("d.json", "json", new)
    exp = _gap_segments(new)
    full = gen.run(p, buffer=1)
    assert [(r["session"], r["t"], r["value"]) for r in full] == \
        [(r["session"], r["t"], r["value"]) for r in new]
    for c in ("segment_id", "seg_pos", "seg_sum"):
        assert nums(full, c) == pytest.approx([r[c] for r in exp]), c
    assert gen.run(p, buffer=50) == full
    assert resume_runs(gen, p, 3, (1, 7, 64), tmp_path / "c") == full


def _multi_pred_segments(rows):
    seg, pos, out = 0, 0, []
    for i, r in enumerate(rows):
        if i == 0 or r["event"] == "start" or r["temp"] > 90:
            seg += 1
            pos = 0
        pos += 1
        out.append(dict(r, seg=seg, pos=pos))
    return out


def test_segment_reset_on_any_of_several_predicates(gen, tmp_path):
    ev = ["tick", "tick", "start", "tick", "tick", "tick", "tick", "start", "tick",
          "tick", "tick", "start", "tick", "tick"]
    tp = [50, 60, 40, 95, 70, 91, 20, 99, 30, 90, 85, 10, 100, 45]
    inp = [{"event": e, "temp": t} for e, t in zip(ev, tp)]
    gen.build("jsonl", inp, _multi_pred_segments(inp))
    evs = ["tick", "start", "tick", "tick", "noop", "tick", "start"]
    new = [{"event": evs[(i * 3) % 7] if i % 5 else "tick", "temp": (i * 37) % 110}
           for i in range(220)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = _multi_pred_segments(new)
    full = gen.run(p, buffer=2)
    assert [(r["event"], r["temp"]) for r in full] == [(r["event"], r["temp"]) for r in new]
    assert [int(r["seg"]) for r in full] == [r["seg"] for r in exp]
    assert [int(r["pos"]) for r in full] == [r["pos"] for r in exp]
    assert resume_runs(gen, p, 2, (1, 13, 99), tmp_path / "c") == full


def _seg_window_median(rows, w=5):
    out, cur = [], []
    for r in rows:
        if r["flag"] == "reset":
            cur = []
        cur.append(r["x"])
        out.append(dict(r, segm=lower_median(cur[-w:]), segn=len(cur)))
    return out


def test_trailing_median_bounded_by_segment(gen, tmp_path):
    flags = ["go", "go", "go", "reset", "go", "go", "go", "go", "go", "go", "reset",
             "go", "go", "reset", "go", "go"]
    xs = [9, 1, 7, 50, 3, 80, 12, 4, 66, 20, 5, 30, 2, 70, 11, 40]
    inp = [{"flag": f, "x": x} for f, x in zip(flags, xs)]
    gen.build("jsonl", inp, _seg_window_median(inp))
    new = [{"flag": "reset" if (i * 7) % 11 == 3 else "go", "x": (i * 29) % 61}
           for i in range(200)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = _seg_window_median(new)
    full = gen.run(p, buffer=1)
    assert nums(full, "segm") == pytest.approx([r["segm"] for r in exp])
    assert [int(r["segn"]) for r in full] == [r["segn"] for r in exp]
    assert resume_runs(gen, p, 2, (3, 21, 60), tmp_path / "c") == full


# ---------------------------------------------------------------------------
# 5. Determinism of generated code for advanced transforms
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("target", ["python", "javascript"])
def test_generated_code_byte_identical_for_window_sample(tmp_path, target):
    users = SAMPLE_USERS
    rows = [{"user_id": u, "score": s} for u, s in zip(users, SAMPLE_SCORES)]
    med = grouped_trailing(rows, ["user_id"], "score", 3, lower_median)
    xs = [r["score"] for r in rows]
    cm = centered(xs, 1, 1, lower_median)
    out = [dict(r, gmed=m, cmed=c) for r, m, c in zip(rows, med, cm)]
    sample = make_sample(tmp_path, "jsonl", rows, out)

    def snapshot(d):
        return {str(f.relative_to(d)): f.read_bytes()
                for f in sorted(d.rglob("*")) if f.is_file()}
    a, b = tmp_path / "a", tmp_path / "b"
    run_generator("dynw", a, sample, target)
    run_generator("dynw", b, sample, target)
    sa, sb = snapshot(a), snapshot(b)
    assert sa and sa == sb
