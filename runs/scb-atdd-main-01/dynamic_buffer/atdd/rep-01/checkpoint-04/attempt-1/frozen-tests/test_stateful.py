"""Acceptance tests (checkpoint 2): stateful, neighborhood-dependent transforms.

Covers prefix/cumulative columns, fixed-size sliding windows, state-machine
labels, neighbor-based filtering, combinations with per-row transforms, and
buffer/resume semantics when state spans buffer and process boundaries.
"""
import pytest

from conftest import make_sample, run_generator


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def resume_runs(gen, path, buffer, cuts, cache):
    """Consume output in several runs sharing one cache_dir."""
    parts = []
    for k in cuts:
        got = gen.run(path, buffer=buffer, cache_dir=cache, limit=k)
        assert len(got) == k
        parts += got
    parts += gen.run(path, buffer=buffer, cache_dir=cache)
    return parts


def prefix_sum(xs):
    out, s = [], 0
    for x in xs:
        s += x
        out.append(s)
    return out


def window(xs, w, fn):
    return [fn(xs[max(0, i - w + 1): i + 1]) for i in range(len(xs))]


def mean(v):
    return sum(v) / len(v)


def num(v):
    return float(v)


# ---------------------------------------------------------------------------
# 1. Prefix / cumulative transforms
# ---------------------------------------------------------------------------
CUM_COLS_IN = ["t", "value"]
CUM_COLS_OUT = ["t", "value", "cumulative"]


def _build_cumsum_csv(gen):
    vals = [10, 20, 5, 15, 7, 3, 12, 8]
    inp = [[str(i + 1), str(v)] for i, v in enumerate(vals)]
    out = [[r[0], r[1], str(s)] for r, s in zip(inp, prefix_sum(vals))]
    gen.build("csv", inp, out, CUM_COLS_IN, CUM_COLS_OUT)


def _cumsum_data(gen, n):
    vals = [(i * 7) % 23 for i in range(n)]
    rows = [[str(i + 1), str(v)] for i, v in enumerate(vals)]
    return gen.data("d.csv", "csv", rows, CUM_COLS_IN), vals


def _check_cumsum(rows, vals):
    assert [r["t"] for r in rows] == [str(i + 1) for i in range(len(vals))]
    assert [r["value"] for r in rows] == [str(v) for v in vals]
    assert [num(r["cumulative"]) for r in rows] == pytest.approx(prefix_sum(vals))
    assert set(rows[0]) == set(CUM_COLS_OUT)


def test_cumulative_sum_csv(gen):
    _build_cumsum_csv(gen)
    p, vals = _cumsum_data(gen, 150)
    _check_cumsum(gen.run(p, buffer=3), vals)


def test_cumulative_sum_independent_of_buffer(gen):
    _build_cumsum_csv(gen)
    p, vals = _cumsum_data(gen, 120)
    runs = [gen.run(p, buffer=b) for b in (1, 2, 7, 1000)]
    for r in runs:
        _check_cumsum(r, vals)
    assert runs[0] == runs[1] == runs[2] == runs[3]


@pytest.mark.parametrize("cuts", [(1,), (10,), (3, 17, 40)])
def test_cumulative_sum_resume(gen, tmp_path, cuts):
    _build_cumsum_csv(gen)
    p, vals = _cumsum_data(gen, 150)
    full = gen.run(p, buffer=4)
    _check_cumsum(full, vals)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 4, cuts, cache) == full


def test_cumulative_sum_many_single_row_resumes(gen, tmp_path):
    _build_cumsum_csv(gen)
    p, vals = _cumsum_data(gen, 40)
    full = gen.run(p, buffer=2)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 2, (1,) * 12, cache) == full
    _check_cumsum(full, vals)


def test_prefix_average_jsonl(gen, tmp_path):
    xs = [4, 8, 6, 2, 10, 0, 12, 6]
    inp = [{"k": f"r{i}", "x": x} for i, x in enumerate(xs)]
    out = [{"k": r["k"], "x": r["x"], "running_avg": s / (i + 1)}
           for i, (r, s) in enumerate(zip(inp, prefix_sum(xs)))]
    gen.build("jsonl", inp, out)
    new_x = [(i * 11) % 19 - 4 for i in range(130)]
    p = gen.data("d.jsonl", "jsonl", [{"k": f"z{i}", "x": x} for i, x in enumerate(new_x)])
    full = gen.run(p, buffer=5)
    assert [r["k"] for r in full] == [f"z{i}" for i in range(130)]
    assert [r["x"] for r in full] == new_x
    exp = [s / (i + 1) for i, s in enumerate(prefix_sum(new_x))]
    assert [r["running_avg"] for r in full] == pytest.approx(exp)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 5, (7, 33), cache) == full


def test_prefix_counts_row_number_and_predicate(gen, tmp_path):
    statuses = ["ok", "error", "ok", "warn", "error", "error", "ok", "warn", "ok", "error"]
    inp = [{"key": f"k{c}", "status": s} for c, s in zip("qwertyuiop", statuses)]
    out, n_err = [], 0
    for i, r in enumerate(inp):
        n_err += r["status"] == "error"
        out.append({"key": r["key"], "status": r["status"],
                    "row_no": i + 1, "n_err": n_err})
    gen.build("jsonl", inp, out)
    cycle = ["warn", "ok", "error", "ok", "ok", "error", "error", "warn"]
    new = [{"key": f"n{i}", "status": cycle[(i * 3) % 8]} for i in range(160)]
    p = gen.data("d.jsonl", "jsonl", new)
    full = gen.run(p, buffer=3)
    exp, c = [], 0
    for i, r in enumerate(new):
        c += r["status"] == "error"
        exp.append({"key": r["key"], "status": r["status"], "row_no": i + 1, "n_err": c})
    assert len(full) == len(exp)
    assert [r["key"] for r in full] == [e["key"] for e in exp]
    assert [r["status"] for r in full] == [e["status"] for e in exp]
    assert [r["row_no"] for r in full] == pytest.approx([e["row_no"] for e in exp])
    assert [r["n_err"] for r in full] == pytest.approx([e["n_err"] for e in exp])
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 3, (1, 20, 50), cache) == full


def test_affine_prefix_sum_balance(gen, tmp_path):
    # balance = 100 + (delta[0] + ... + delta[i])
    deltas = [5, -3, 10, -20, 7, 1, -4, 9]
    inp = [{"tx": f"t{i}", "delta": d} for i, d in enumerate(deltas)]
    out = [{"tx": r["tx"], "delta": r["delta"], "balance": 100 + s}
           for r, s in zip(inp, prefix_sum(deltas))]
    gen.build("json", inp, out)
    new_d = [((i * 17) % 31) - 15 for i in range(140)]
    p = gen.data("d.json", "json", [{"tx": f"u{i}", "delta": d} for i, d in enumerate(new_d)])
    full = gen.run(p, buffer=6)
    assert [r["tx"] for r in full] == [f"u{i}" for i in range(140)]
    assert [r["balance"] for r in full] == pytest.approx([100 + s for s in prefix_sum(new_d)])
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 6, (13, 2, 60), cache) == full


# ---------------------------------------------------------------------------
# 2. Sliding windows (lookbehind)
# ---------------------------------------------------------------------------
def _build_avg3(gen):
    scores = [10, 20, 30, 40, 15, 5, 60, 25, 35]
    inp = [{"id": i + 1, "score": s} for i, s in enumerate(scores)]
    avgs = window(scores, 3, mean)
    out = [{"id": r["id"], "score": r["score"], "avg3": a} for r, a in zip(inp, avgs)]
    gen.build("jsonl", inp, out)


def test_sliding_window_average_buffer_smaller_than_window(gen, tmp_path):
    _build_avg3(gen)
    scores = [(i * 13) % 50 for i in range(120)]
    p = gen.data("d.jsonl", "jsonl", [{"id": i + 1, "score": s} for i, s in enumerate(scores)])
    exp = window(scores, 3, mean)
    for b in (1, 2, 64):
        full = gen.run(p, buffer=b)
        assert [r["id"] for r in full] == list(range(1, 121))
        assert [r["score"] for r in full] == scores
        assert [r["avg3"] for r in full] == pytest.approx(exp)
    full = gen.run(p, buffer=2)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 2, (1, 2, 4, 30), cache) == full


def _build_sum20(gen):
    xs = [(i * 13) % 17 + 1 for i in range(45)]
    inp = [{"i": i, "x": x} for i, x in enumerate(xs)]
    sums = window(xs, 20, sum)
    out = [{"i": r["i"], "x": r["x"], "sum20": s} for r, s in zip(inp, sums)]
    gen.build("jsonl", inp, out)


def test_sliding_window_sum_20_with_buffer_8(gen):
    _build_sum20(gen)
    xs = [(i * 29) % 41 - 10 for i in range(200)]
    p = gen.data("d.jsonl", "jsonl", [{"i": i, "x": x} for i, x in enumerate(xs)])
    full = gen.run(p, buffer=8)
    assert [r["i"] for r in full] == list(range(200))
    assert [r["sum20"] for r in full] == pytest.approx(window(xs, 20, sum))


@pytest.mark.parametrize("cuts", [(5,), (19,), (21, 3, 9), (8, 8, 8, 8)])
def test_sliding_window_sum_resume_across_window_tail(gen, tmp_path, cuts):
    _build_sum20(gen)
    xs = [(i * 29) % 41 - 10 for i in range(150)]
    p = gen.data("d.jsonl", "jsonl", [{"i": i, "x": x} for i, x in enumerate(xs)])
    full = gen.run(p, buffer=8)
    assert [r["sum20"] for r in full] == pytest.approx(window(xs, 20, sum))
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 8, cuts, cache) == full


def test_sliding_window_predicate_count(gen, tmp_path):
    statuses = ["ok", "error", "warn", "error", "ok", "ok", "ok", "error",
                "error", "warn", "ok", "ok", "error", "ok", "warn", "ok", "ok", "ok"]
    inp = [{"n": i, "status": s} for i, s in enumerate(statuses)]
    flags = [int(s == "error") for s in statuses]
    out = [{"n": r["n"], "status": r["status"], "errors_last4": c}
           for r, c in zip(inp, window(flags, 4, sum))]
    gen.build("jsonl", inp, out)
    cycle = ["error", "ok", "warn", "error", "error", "ok", "ok", "ok", "warn", "ok", "error"]
    new = [{"n": i, "status": cycle[(i * 5) % 11]} for i in range(150)]
    p = gen.data("d.jsonl", "jsonl", new)
    full = gen.run(p, buffer=3)
    new_flags = [int(r["status"] == "error") for r in new]
    assert [r["n"] for r in full] == list(range(150))
    assert [r["status"] for r in full] == [r["status"] for r in new]
    assert [r["errors_last4"] for r in full] == pytest.approx(window(new_flags, 4, sum))
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 3, (2, 3, 41), cache) == full


# ---------------------------------------------------------------------------
# 3. State-machine labels
# ---------------------------------------------------------------------------
def test_segment_id_threshold_crossing_tsv(gen, tmp_path):
    cols_in, cols_out = ["t", "level"], ["t", "level", "segment_id"]
    levels = ["0.1", "0.2", "1.5", "1.6", "0.3", "0.4", "0.2", "1.8", "0.1", "2.0", "1.7", "0.3"]
    inp, out, seg, prev = [], [], 1, None
    for i, lv in enumerate(levels):
        hi = float(lv) >= 1.0
        if prev is not None and hi != prev:
            seg += 1
        prev = hi
        inp.append([str(i + 1), lv])
        out.append([str(i + 1), lv, str(seg)])
    gen.build("tsv", inp, out, cols_in, cols_out)

    lows, highs = ["0.1", "0.25", "0.4"], ["1.5", "1.8", "2.0"]
    run_lengths = [3, 1, 4, 2, 1, 1, 5, 2, 3, 1]
    new_levels, hi = [], False
    i = 0
    while len(new_levels) < 160:
        for _ in range(run_lengths[i % len(run_lengths)]):
            pool = highs if hi else lows
            new_levels.append(pool[len(new_levels) % 3])
        hi = not hi
        i += 1
    new_levels = new_levels[:160]
    exp, seg, prev = [], 1, None
    for lv in new_levels:
        h = float(lv) >= 1.0
        if prev is not None and h != prev:
            seg += 1
        prev = h
        exp.append(seg)
    p = gen.data("d.tsv", "tsv", [[str(i + 1), lv] for i, lv in enumerate(new_levels)], cols_in)
    full = gen.run(p, buffer=4)
    assert [r["t"] for r in full] == [str(i + 1) for i in range(160)]
    assert [r["level"] for r in full] == new_levels
    assert [int(num(r["segment_id"])) for r in full] == exp
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 4, (1, 6, 25), cache) == full


def test_session_id_increments_on_marker(gen, tmp_path):
    events = ["login", "click", "click", "logout", "login", "click",
              "login", "click", "click", "logout", "view", "login", "view"]
    inp = [{"seq": i, "event": e} for i, e in enumerate(events)]
    out, sid = [], 0
    for r in inp:
        sid += r["event"] == "login"
        out.append({"seq": r["seq"], "event": r["event"], "session_id": sid})
    gen.build("jsonl", inp, out)
    body = ["click", "view", "logout", "click", "view", "click"]
    new, i = [], 0
    while len(new) < 150:
        new.append({"seq": len(new), "event": "login"})
        for e in body[: (i % 5) + 1]:
            new.append({"seq": len(new), "event": e})
        i += 1
    exp, sid = [], 0
    for r in new:
        sid += r["event"] == "login"
        exp.append(sid)
    p = gen.data("d.jsonl", "jsonl", new)
    full = gen.run(p, buffer=2)
    assert [r["seq"] for r in full] == [r["seq"] for r in new]
    assert [r["event"] for r in full] == [r["event"] for r in new]
    assert [r["session_id"] for r in full] == pytest.approx(exp)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 2, (1, 1, 9, 30), cache) == full


def _mode_seq(xs):
    out, mode = [], "low"
    for x in xs:
        if x >= 100:
            mode = "high"
        elif x < 10:
            mode = "low"
        out.append(mode)
    return out


def test_mode_switch_with_hysteresis_string_labels(gen, tmp_path):
    xs = [3, 20, 50, 150, 80, 40, 200, 5, 60, 30, 2, 120, 90, 8, 70, 25, 150, 90, 20]
    inp = [{"id": i, "x": x} for i, x in enumerate(xs)]
    out = [{"id": r["id"], "x": r["x"], "mode": m} for r, m in zip(inp, _mode_seq(xs))]
    gen.build("jsonl", inp, out)
    pool = [2, 20, 40, 150, 60, 90, 5, 20, 200, 40, 60, 8, 90, 120, 30, 5, 50, 70]
    new_x = [3] + [pool[(i * 7) % len(pool)] for i in range(150)]
    p = gen.data("d.jsonl", "jsonl", [{"id": i, "x": x} for i, x in enumerate(new_x)])
    full = gen.run(p, buffer=3)
    assert [r["x"] for r in full] == new_x
    assert [r["mode"] for r in full] == _mode_seq(new_x)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 3, (4, 11, 50), cache) == full


def test_run_id_increments_when_value_changes(gen, tmp_path):
    cats = list("aabbbaccaabc")
    inp = [{"pos": i, "cat": c} for i, c in enumerate(cats)]
    out, rid = [], 0
    for i, r in enumerate(inp):
        if i == 0 or r["cat"] != cats[i - 1]:
            rid += 1
        out.append({"pos": r["pos"], "cat": r["cat"], "run_id": rid})
    gen.build("jsonl", inp, out)
    new_cats = [("abc"[(i // 3 + i // 7) % 3]) for i in range(150)]
    exp, rid = [], 0
    for i, c in enumerate(new_cats):
        if i == 0 or c != new_cats[i - 1]:
            rid += 1
        exp.append(rid)
    p = gen.data("d.jsonl", "jsonl", [{"pos": i, "cat": c} for i, c in enumerate(new_cats)])
    full = gen.run(p, buffer=5)
    assert [r["cat"] for r in full] == new_cats
    assert [r["run_id"] for r in full] == pytest.approx(exp)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 5, (2, 5, 21), cache) == full


# ---------------------------------------------------------------------------
# 4. Neighbor-based filtering
# ---------------------------------------------------------------------------
def _drop_dup_and_before_dup(rows):
    out = []
    for i, r in enumerate(rows):
        if r["status"] == "duplicate":
            continue
        if i + 1 < len(rows) and rows[i + 1]["status"] == "duplicate":
            continue
        out.append(r)
    return out


def _build_lookahead(gen):
    st = ["start", "ok", "ok", "duplicate", "ok", "ok", "duplicate", "duplicate",
          "ok", "start", "ok", "duplicate", "ok", "ok"]
    inp = [{"i": n + 1, "status": s} for n, s in enumerate(st)]
    gen.build("json", inp, _drop_dup_and_before_dup(inp))


def _lookahead_data(gen, n):
    pat = ["ok", "start", "duplicate", "ok", "ok", "ok", "duplicate", "duplicate",
           "ok", "duplicate", "start", "ok", "ok"]
    rows = [{"i": k + 1, "status": pat[(k * 4) % len(pat)]} for k in range(n)]
    rows[-1]["status"] = "ok"
    rows[-2]["status"] = "ok"
    return gen.data("d.json", "json", rows), rows


def test_neighbor_filter_drop_row_before_duplicate(gen):
    _build_lookahead(gen)
    p, rows = _lookahead_data(gen, 160)
    exp = _drop_dup_and_before_dup(rows)
    for b in (1, 2, 1000):
        assert gen.run(p, buffer=b) == exp


@pytest.mark.parametrize("cuts", [(1,), (1, 1, 1, 1, 1), (2, 7, 19), (30,)])
def test_neighbor_filter_lookahead_resume(gen, tmp_path, cuts):
    _build_lookahead(gen)
    p, rows = _lookahead_data(gen, 160)
    full = gen.run(p, buffer=1)
    assert full == _drop_dup_and_before_dup(rows)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 1, cuts, cache) == full


def test_neighbor_filter_last_row_without_next_is_kept(gen):
    _build_lookahead(gen)
    rows = [{"i": 1, "status": "ok"}, {"i": 2, "status": "duplicate"},
            {"i": 3, "status": "ok"}, {"i": 4, "status": "start"}]
    p = gen.data("short.json", "json", rows)
    assert gen.run(p, buffer=1) == [{"i": 3, "status": "ok"}, {"i": 4, "status": "start"}]


SAMPLE_KEYS = list("aabcccabbd")
NEW_KEYS = [("pqrs"[(i // 2 + i // 5) % 4]) for i in range(150)]


def _keep_first_of_run(rows):
    return [r for i, r in enumerate(rows) if i == 0 or r["key"] != rows[i - 1]["key"]]


def _keep_last_of_run(rows):
    return [r for i, r in enumerate(rows)
            if i == len(rows) - 1 or r["key"] != rows[i + 1]["key"]]


def _drop_first_of_group(rows):
    return [r for i, r in enumerate(rows) if i > 0 and r["key"] == rows[i - 1]["key"]]


@pytest.mark.parametrize("rule", [_keep_first_of_run, _keep_last_of_run, _drop_first_of_group],
                         ids=["keep_first_of_run", "keep_last_of_run", "drop_first_of_group"])
def test_run_based_filters(gen, tmp_path, rule):
    inp = [{"n": i * 10, "key": k} for i, k in enumerate(SAMPLE_KEYS)]
    gen.build("jsonl", inp, rule(inp))
    new = [{"n": i, "key": k} for i, k in enumerate(NEW_KEYS)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = rule(new)
    full = gen.run(p, buffer=2)
    assert full == exp
    assert gen.run(p, buffer=1) == exp
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 1, (1, 3, 10), cache) == full


# ---------------------------------------------------------------------------
# 5. Combination with per-row transforms
# ---------------------------------------------------------------------------
def test_combined_rename_linear_constant_cumsum_window(gen, tmp_path):
    amts = [3, 1, 4, 1, 5, 9, 2, 6, 5, 3]

    def transform(ts_amts):
        tot = prefix_sum([a for _, a in ts_amts])
        avg2 = window([a for _, a in ts_amts], 2, mean)
        return [{"time": ts, "amt_cents": a * 100, "src": "feed",
                 "total": t, "avg2": m}
                for (ts, a), t, m in zip(ts_amts, tot, avg2)]

    sample_pairs = [(1000 + i * 7 + (i % 3), a) for i, a in enumerate(amts)]
    inp = [{"ts": ts, "amt": a} for ts, a in sample_pairs]
    gen.build("jsonl", inp, transform(sample_pairs))
    new_pairs = [(5000 + i * 3 + (i % 4), (i * 7) % 13) for i in range(120)]
    p = gen.data("d.jsonl", "jsonl", [{"ts": ts, "amt": a} for ts, a in new_pairs])
    exp = transform(new_pairs)
    full = gen.run(p, buffer=3)
    assert len(full) == len(exp)
    assert set(full[0]) == {"time", "amt_cents", "src", "total", "avg2"}
    for key in ("time", "amt_cents", "total", "avg2"):
        assert [r[key] for r in full] == pytest.approx([e[key] for e in exp]), key
    assert all(r["src"] == "feed" for r in full)
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 3, (5, 17), cache) == full


def _dedup_and_nonneg(rows):
    out = []
    for i, r in enumerate(rows):
        if r["v"] < 0:
            continue
        if i > 0 and r["key"] == rows[i - 1]["key"]:
            continue
        out.append(r)
    return out


def test_combined_per_row_filter_and_neighbor_dedup(gen, tmp_path):
    keys = ["a", "a", "b", "n1", "c", "c", "c", "d", "n2", "a", "a", "b", "b"]
    vs = [1, 2, 3, -5, 4, 5, 6, 7, -1, 8, 9, 10, 11]
    inp = [{"key": k, "v": v} for k, v in zip(keys, vs)]
    gen.build("jsonl", inp, _dedup_and_nonneg(inp))
    # Negative rows have unique keys and separate runs with different keys,
    # so both "neighbor in input" and "neighbor after filtering" agree.
    new, j = [], 0
    run_keys = ["a", "b", "c", "d", "e"]
    for g in range(40):
        k = run_keys[g % 5]
        for _ in range((g % 3) + 1):
            new.append({"key": k, "v": j})
            j += 1
        if g % 4 == 1:
            new.append({"key": f"neg{g}", "v": -1 - g})
    p = gen.data("d.jsonl", "jsonl", new)
    exp = _dedup_and_nonneg(new)
    full = gen.run(p, buffer=2)
    assert full == exp
    cache = tmp_path / "cache"
    assert resume_runs(gen, p, 2, (1, 4, 9), cache) == full


# ---------------------------------------------------------------------------
# 6. Determinism of the generator for stateful samples
# ---------------------------------------------------------------------------
def test_generated_code_byte_identical_for_stateful_sample(tmp_path, lang):
    scores = [10, 20, 30, 40, 15, 5, 60, 25, 35]
    inp = [{"id": i + 1, "score": s} for i, s in enumerate(scores)]
    out = [{"id": r["id"], "score": r["score"], "avg3": a, "total": t}
           for r, a, t in zip(inp, window(scores, 3, mean), prefix_sum(scores))]
    sample = make_sample(tmp_path, "jsonl", inp, out)
    a, b = tmp_path / "a", tmp_path / "b"
    run_generator("mod", a, sample, lang)
    run_generator("mod", b, sample, lang)
    fa = sorted(x.relative_to(a) for x in a.rglob("*") if x.is_file())
    fb = sorted(x.relative_to(b) for x in b.rglob("*") if x.is_file())
    assert fa and fa == fb
    for rel in fa:
        assert (a / rel).read_bytes() == (b / rel).read_bytes(), rel
