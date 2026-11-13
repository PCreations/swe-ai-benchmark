"""Acceptance tests for checkpoint 4: centered / lookahead windows, medians,
partitioned (grouped) windows, row_number / rank / dense_rank, complex segment
resets and composite window outputs. Every transform is inferred from the
sample files; results must be independent of the buffer size and resume-safe
across separate processes sharing one cache_dir."""
import json
from pathlib import Path

import pytest

from conftest import approx_rows, generate, run_module, write_sample
from native_helpers import build_native


# ---------------------------------------------------------------------------
# helpers / reference semantics
# ---------------------------------------------------------------------------

def jsonl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def lcg(seed, n, mod):
    out, x = [], seed
    for _ in range(n):
        x = (x * 1103515245 + 12345) % (2 ** 31)
        out.append((x >> 8) % mod)
    return out


def mean(xs):
    return sum(xs) / len(xs)


def median(xs):
    s = sorted(xs)
    return s[(len(s) - 1) // 2]  # lower middle for even counts


def centered(vals, left, right, fn):
    n = len(vals)
    return [fn(vals[max(0, i - left): min(n, i + right + 1)]) for i in range(n)]


def fmt(y):
    y = round(y, 10)
    return str(int(y)) if y == int(y) else repr(y)


def resume_all(out, data, lang, buffer, cuts, cache):
    got = []
    for k in cuts:
        part = run_module(out, data, buffer=buffer, cache_dir=cache, limit=k, lang=lang)
        assert len(part) == k
        got += part
    got += run_module(out, data, buffer=buffer, cache_dir=cache, lang=lang)
    return got


def check_all(out, data, exp, lang, tmp_path, buffers=(1, 2, 5, 1000),
              cuts_list=([1], [3, 4], [2, 9, 1])):
    want = approx_rows(exp)
    for b in buffers:
        assert run_module(out, data, buffer=b, lang=lang) == want, f"buffer={b}"
    for j, cuts in enumerate(cuts_list):
        for b in (1, 3):
            got = resume_all(out, data, lang, b, cuts, tmp_path / f"c{j}_{b}")
            assert got == want, f"cuts={cuts} buffer={b}"


def _tree(root):
    root = Path(root)
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


# ---------------------------------------------------------------------------
# 1. Centered / lookahead windows
# ---------------------------------------------------------------------------

def _centered_rows(vals, left, right, fn, col, base=0):
    res = centered(vals, left, right, fn)
    inp = [{"i": base + k, "value": v} for k, v in enumerate(vals)]
    outp = [dict(r, **{col: m}) for r, m in zip(inp, res)]
    return inp, outp


def _centered_case(tmp_path, lang, left, right, fn, col, n_new=60):
    vals = lcg(7, 30, 100)
    inp, outp = _centered_rows(vals, left, right, fn, col)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    nv = lcg(99, n_new, 1000)
    new, exp = _centered_rows(nv, left, right, fn, col, base=500)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    return out, data, exp


def test_centered_moving_average_pm2(tmp_path, lang):
    out, data, exp = _centered_case(tmp_path, lang, 2, 2, mean, "cavg")
    check_all(out, data, exp, lang, tmp_path)


def test_centered_median_pm1(tmp_path, lang):
    out, data, exp = _centered_case(tmp_path, lang, 1, 1, median, "med3")
    check_all(out, data, exp, lang, tmp_path)


def test_lookahead_only_median_of_next_three(tmp_path, lang):
    # med3[i] = median(value[i], value[i+1], value[i+2]), truncated at the end
    out, data, exp = _centered_case(tmp_path, lang, 0, 2, median, "med3")
    check_all(out, data, exp, lang, tmp_path)


def test_asymmetric_window_average_l3_r1(tmp_path, lang):
    out, data, exp = _centered_case(tmp_path, lang, 3, 1, mean, "w")
    check_all(out, data, exp, lang, tmp_path)


def test_wide_centered_median_pm8_with_small_buffer(tmp_path, lang):
    # window of 17 rows; buffer much smaller than the window
    out, data, exp = _centered_case(tmp_path, lang, 8, 8, median, "m17", n_new=80)
    check_all(out, data, exp, lang, tmp_path, buffers=(1, 4, 1000),
              cuts_list=([5], [1, 8, 20]))


def test_centered_window_on_tiny_input_shorter_than_window(tmp_path, lang):
    out, _, _ = _centered_case(tmp_path, lang, 2, 2, mean, "cavg")
    for n in (1, 2, 3):
        nv = [5, 11, 2][:n]
        new, exp = _centered_rows(nv, 2, 2, mean, "cavg", base=1)
        data = tmp_path / f"tiny{n}.jsonl"
        data.write_text(jsonl(new), encoding="utf-8")
        assert run_module(out, data, buffer=1, lang=lang) == approx_rows(exp)
        assert resume_all(out, data, lang, 1, [1], tmp_path / f"ct{n}") == approx_rows(exp)


def test_composite_avg_and_median_same_centered_window_csv(tmp_path, lang):
    def build(vals, base):
        avgs = centered(vals, 2, 2, mean)
        meds = centered(vals, 2, 2, median)
        inp = "id,x\n" + "".join(f"{base + k},{v}\n" for k, v in enumerate(vals))
        outp = "id,x,avg5,med5\n" + "".join(
            f"{base + k},{v},{fmt(a)},{fmt(m)}\n"
            for k, (v, a, m) in enumerate(zip(vals, avgs, meds)))
        exp = [{"id": str(base + k), "x": str(v), "avg5": fmt(a), "med5": fmt(m)}
               for k, (v, a, m) in enumerate(zip(vals, avgs, meds))]
        return inp, outp, exp

    inp, outp, _ = build(lcg(3, 30, 50), 0)
    sample = write_sample(tmp_path / "s", "csv", inp, outp)
    out = generate(sample, tmp_path / "gen", lang=lang)
    ninp, _, exp = build(lcg(11, 50, 200), 100)
    data = tmp_path / "n.csv"
    data.write_text(ninp, encoding="utf-8")
    check_all(out, data, exp, lang, tmp_path, buffers=(1, 7),
              cuts_list=([4], [1, 1, 10]))


# ---------------------------------------------------------------------------
# 2./3. Partitioned trailing windows (median / avg)
# ---------------------------------------------------------------------------

def _grouped_trailing(rows, keys, col, w, fn, out_col):
    hist, res = {}, []
    for r in rows:
        k = tuple(r[c] for c in keys)
        h = hist.setdefault(k, [])
        h.append(r[col])
        if len(h) > w:
            h.pop(0)
        res.append(dict(r, **{out_col: fn(list(h))}))
    return res


def test_grouped_trailing_median_per_user_csv(tmp_path, lang):
    def rows_for(users, scores):
        return [{"user_id": u, "score": s} for u, s in zip(users, scores)]

    def to_csv(rows, cols):
        return ",".join(cols) + "\n" + "".join(
            ",".join(str(r[c]) for c in cols) + "\n" for r in rows)

    us = ["u%d" % x for x in lcg(5, 36, 3)]
    rows = rows_for(us, lcg(8, 36, 100))
    outp = _grouped_trailing(rows, ["user_id"], "score", 3, median, "median3")
    sample = write_sample(tmp_path / "s", "csv", to_csv(rows, ["user_id", "score"]),
                          to_csv(outp, ["user_id", "score", "median3"]))
    out = generate(sample, tmp_path / "gen", lang=lang)
    nus = ["user%d" % x for x in lcg(21, 90, 7)]
    nrows = rows_for(nus, lcg(22, 90, 500))
    nexp = _grouped_trailing(nrows, ["user_id"], "score", 3, median, "median3")
    data = tmp_path / "n.csv"
    data.write_text(to_csv(nrows, ["user_id", "score"]), encoding="utf-8")
    exp = [{k: str(v) for k, v in r.items()} for r in nexp]
    check_all(out, data, exp, lang, tmp_path)


def test_grouped_trailing_median_two_partition_columns(tmp_path, lang):
    def build(seed, n, nu, nc, base):
        us = lcg(seed, n, nu)
        cs = lcg(seed + 1, n, nc)
        vs = lcg(seed + 2, n, 1000)
        rows = [{"id": base + i, "user_id": "u%d" % u, "category": "c%d" % c, "v": v}
                for i, (u, c, v) in enumerate(zip(us, cs, vs))]
        return rows, _grouped_trailing(rows, ["user_id", "category"], "v", 5,
                                       median, "med5")

    inp, outp = build(31, 60, 2, 2, 0)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new, exp = build(77, 150, 4, 3, 1000)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    check_all(out, data, exp, lang, tmp_path, buffers=(1, 3, 1000),
              cuts_list=([7], [1, 20, 33]))


def test_grouped_trailing_average_many_groups_small_buffer(tmp_path, lang):
    # many more concurrently active groups than the buffer can hold rows
    def build(n, ngroups, seed, base):
        gs = lcg(seed, n, ngroups)
        vs = lcg(seed + 5, n, 100)
        rows = [{"seq": base + i, "g": "k%03d" % g, "v": v}
                for i, (g, v) in enumerate(zip(gs, vs))]
        return rows, _grouped_trailing(rows, ["g"], "v", 4, mean, "avg4")

    inp, outp = build(60, 4, 1, 0)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new, exp = build(1500, 300, 9, 0)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    want = approx_rows(exp)
    assert run_module(out, data, buffer=1, lang=lang) == want
    assert run_module(out, data, buffer=8, lang=lang) == want
    assert resume_all(out, data, lang, 2, [100, 333, 1], tmp_path / "c") == want


# ---------------------------------------------------------------------------
# 4. row_number / rank / dense_rank / position from end
# ---------------------------------------------------------------------------

def _row_numbers(rows, keys, col="rn"):
    cnt, res = {}, []
    for r in rows:
        k = tuple(r[c] for c in keys)
        cnt[k] = cnt.get(k, 0) + 1
        res.append(dict(r, **{col: cnt[k]}))
    return res


def test_row_number_per_interleaved_partition(tmp_path, lang):
    def build(seed, n, ng, base):
        gs = lcg(seed, n, ng)
        rows = [{"id": base + i, "session_id": "s%d" % g, "x": (i * 7) % 13}
                for i, g in enumerate(gs)]
        return rows, _row_numbers(rows, ["session_id"])

    inp, outp = build(4, 30, 3, 0)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new, exp = build(12, 400, 50, 100)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    check_all(out, data, exp, lang, tmp_path, buffers=(1, 4),
              cuts_list=([1], [50, 51, 2]))


def test_row_number_per_two_column_partition(tmp_path, lang):
    def build(seed, n, base):
        us = lcg(seed, n, 3)
        ds = lcg(seed + 3, n, 2)
        rows = [{"id": base + i, "user_id": "u%d" % u, "day": "2024-01-0%d" % (d + 1)}
                for i, (u, d) in enumerate(zip(us, ds))]
        return rows, _row_numbers(rows, ["user_id", "day"], "row_number")

    inp, outp = build(2, 40, 0)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new, exp = build(55, 200, 1000)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    check_all(out, data, exp, lang, tmp_path, buffers=(1, 1000),
              cuts_list=([13, 7],))


def test_spec_example_3_row_number_and_rank_reproduces_sample(tmp_path, lang):
    inp = ("user_id\tday\tscore\nu1\t2024-01-01\t10\nu1\t2024-01-01\t50\n"
           "u1\t2024-01-01\t30\nu2\t2024-01-01\t5\nu2\t2024-01-01\t15\n")
    outp = ("user_id\tday\tscore\trow_number\tday_rank\n"
            "u1\t2024-01-01\t10\t1\t3\nu1\t2024-01-01\t50\t2\t1\n"
            "u1\t2024-01-01\t30\t3\t2\nu2\t2024-01-01\t5\t1\t2\n"
            "u2\t2024-01-01\t15\t2\t1\n")
    sample = write_sample(tmp_path / "s", "tsv", inp, outp)
    out = generate(sample, tmp_path / "gen", lang=lang)
    exp = [{"user_id": "u1", "day": "2024-01-01", "score": "10", "row_number": "1", "day_rank": "3"},
           {"user_id": "u1", "day": "2024-01-01", "score": "50", "row_number": "2", "day_rank": "1"},
           {"user_id": "u1", "day": "2024-01-01", "score": "30", "row_number": "3", "day_rank": "2"},
           {"user_id": "u2", "day": "2024-01-01", "score": "5", "row_number": "1", "day_rank": "2"},
           {"user_id": "u2", "day": "2024-01-01", "score": "15", "row_number": "2", "day_rank": "1"}]
    path = tmp_path / "s" / "input.tsv"
    assert run_module(out, path, buffer=1, lang=lang) == exp
    assert resume_all(out, path, lang, 1, [2], tmp_path / "c") == exp


def _contiguous_partitions(seed, nparts, base_day=1):
    """Contiguous (user_id, day) blocks of 1..5 rows, with score ties."""
    sizes = [1 + s for s in lcg(seed, nparts, 5)]
    scores = iter(lcg(seed + 1, sum(sizes), 6))
    rows, users = [], ["alice", "bob", "carol"]
    for p, size in enumerate(sizes):
        u = users[p % 3]
        day = "2024-02-%02d" % (base_day + p // 3)
        block = [{"user_id": u, "day": day, "score": next(scores) * 10}
                 for _ in range(size)]
        ss = [r["score"] for r in block]
        distinct = sorted(set(ss), reverse=True)
        for j, r in enumerate(block):
            r["row_number"] = j + 1
            r["rank"] = 1 + sum(1 for s in ss if s > r["score"])
            r["dense_rank"] = 1 + distinct.index(r["score"])
            r["from_end"] = size - j
        rows.extend(block)
    return rows


def _project(rows, cols):
    return [{c: r[c] for c in cols} for r in rows]


@pytest.mark.parametrize("variant", ["rank", "dense_rank"])
def test_rank_desc_within_contiguous_partitions(tmp_path, lang, variant):
    in_cols = ["user_id", "day", "score"]
    out_cols = in_cols + ["row_number", variant]
    rows = _contiguous_partitions(17, 14)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(_project(rows, in_cols)),
                          jsonl(_project(rows, out_cols)))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = _contiguous_partitions(40, 60, base_day=5)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(_project(new, in_cols)), encoding="utf-8")
    check_all(out, data, _project(new, out_cols), lang, tmp_path,
              buffers=(1, 2, 1000), cuts_list=([1], [4, 3, 11]))


def test_row_number_and_index_from_end_within_partition(tmp_path, lang):
    in_cols = ["user_id", "day", "score"]
    out_cols = in_cols + ["row_number", "from_end"]
    rows = _contiguous_partitions(23, 14)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(_project(rows, in_cols)),
                          jsonl(_project(rows, out_cols)))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = _contiguous_partitions(61, 50, base_day=3)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(_project(new, in_cols)), encoding="utf-8")
    check_all(out, data, _project(new, out_cols), lang, tmp_path,
              buffers=(1, 3), cuts_list=([2], [5, 1, 9]))


# ---------------------------------------------------------------------------
# 5. Complex state resets combined with windows
# ---------------------------------------------------------------------------

def _session_segments(rows, gap):
    """Per session: segment_id starts at 1, new segment when t jumps by more
    than `gap` vs the previous row of the same session; seg_pos and seg_sum
    reset at segment boundaries."""
    st, res = {}, []
    for r in rows:
        s = st.get(r["session"])
        if s is None:
            s = {"seg": 1, "t": r["t"], "pos": 0, "sum": 0}
            st[r["session"]] = s
        elif r["t"] - s["t"] > gap:
            s["seg"] += 1
            s["pos"] = 0
            s["sum"] = 0
        s["t"] = r["t"]
        s["pos"] += 1
        s["sum"] += r["value"]
        res.append(dict(r, segment_id=s["seg"], seg_pos=s["pos"], seg_sum=s["sum"]))
    return res


def _session_rows(seed, n, nsess, base):
    ss = lcg(seed, n, nsess)
    steps = lcg(seed + 1, n, 12)  # gaps 1..12, threshold at 5
    vs = lcg(seed + 2, n, 50)
    t = {}
    rows = []
    for i, (s, st, v) in enumerate(zip(ss, steps, vs)):
        name = "s%d" % s
        t[name] = t.get(name, 0) + st + 1
        rows.append({"id": base + i, "session": name, "t": t[name], "value": v})
    return rows


def test_per_session_gap_segments_with_position_and_cumsum(tmp_path, lang):
    inp = _session_rows(5, 50, 2, 0)
    outp = _session_segments(inp, 5)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = _session_rows(8, 200, 6, 10)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    check_all(out, data, _session_segments(new, 5), lang, tmp_path,
              buffers=(1, 3), cuts_list=([1], [17, 40]))


def test_spec_example_4_segment_average_reproduces_sample(tmp_path, lang):
    inp = [{"session": "s1", "t": 1, "value": 10},
           {"session": "s1", "t": 2, "value": 20},
           {"session": "s1", "t": 10, "value": 0},
           {"session": "s1", "t": 11, "value": 30},
           {"session": "s2", "t": 1, "value": 5},
           {"session": "s2", "t": 5, "value": 15}]
    seg = [1, 1, 2, 2, 1, 1]
    avg = [15, 15, 15, 15, 10, 10]
    outp = [dict(r, segment_id=s, seg_avg=a) for r, s, a in zip(inp, seg, avg)]
    sample = write_sample(tmp_path / "s", "json", json.dumps(inp), json.dumps(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    path = tmp_path / "s" / "input.json"
    assert run_module(out, path, buffer=1, lang=lang) == approx_rows(outp)
    assert resume_all(out, path, lang, 1, [1, 2], tmp_path / "c") == approx_rows(outp)


def _multi_pred_segments(rows):
    """New segment when flag == "reset" OR level > 100; position within the
    segment and trailing median over the last 3 rows of the segment."""
    res, seg, win = [], 0, []
    for k, r in enumerate(rows):
        if k == 0 or r["flag"] == "reset" or r["level"] > 100:
            seg += 1
            win = []
        win.append(r["level"])
        res.append(dict(r, seg=seg, pos=len(win), med=median(win[-3:])))
    return res


def _multi_rows(seed, n, base):
    fl = lcg(seed, n, 9)
    lv = lcg(seed + 1, n, 130)
    return [{"id": base + i, "flag": "reset" if f == 0 else ("ok" if f % 2 else "warn"),
             "level": v} for i, (f, v) in enumerate(zip(fl, lv))]


def test_multi_predicate_segment_reset_with_segment_window(tmp_path, lang):
    inp = _multi_rows(13, 60, 0)
    outp = _multi_pred_segments(inp)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = _multi_rows(70, 250, 1)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    check_all(out, data, _multi_pred_segments(new), lang, tmp_path,
              buffers=(1, 6), cuts_list=([3], [1, 30, 2]))


# ---------------------------------------------------------------------------
# Determinism and native targets
# ---------------------------------------------------------------------------

def test_window_generation_is_deterministic(tmp_path, lang):
    vals = lcg(7, 30, 100)
    inp, outp = _centered_rows(vals, 2, 1, median, "m")
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    a = generate(sample, tmp_path / "a", lang=lang)
    b = generate(sample, tmp_path / "b", lang=lang)
    assert _tree(a) == _tree(b)


@pytest.mark.parametrize("lang", ["cpp", "rust"])
def test_native_centered_median_matches_python(tmp_path, lang):
    vals = lcg(7, 30, 100)
    inp, outp = _centered_rows(vals, 2, 2, median, "med5")
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, lang)
    new, exp = _centered_rows(lcg(5, 70, 1000), 2, 2, median, "med5", base=9)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert mod.run(data, buffer=1) == approx_rows(exp)
    assert mod.resume(data, 2, [1, 6], tmp_path / "cache") == approx_rows(exp)


@pytest.mark.parametrize("lang", ["cpp", "rust"])
def test_native_grouped_row_number_and_median_match_python(tmp_path, lang):
    def build(seed, n, ng, base):
        gs = lcg(seed, n, ng)
        vs = lcg(seed + 1, n, 300)
        rows = [{"id": base + i, "g": "g%d" % g, "v": v}
                for i, (g, v) in enumerate(zip(gs, vs))]
        rn = _row_numbers(rows, ["g"])
        med = _grouped_trailing(rows, ["g"], "v", 3, median, "med3")
        return rows, [dict(a, med3=b["med3"]) for a, b in zip(rn, med)]

    inp, outp = build(3, 40, 3, 0)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, lang)
    new, exp = build(19, 300, 40, 100)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert mod.run(data, buffer=1) == approx_rows(exp)
    assert mod.resume(data, 3, [10, 77], tmp_path / "cache") == approx_rows(exp)
