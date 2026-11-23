"""Checkpoint 4: advanced window functions and multi-dimensional state.

Every test builds a sample (input/output) in a temp dir, generates a module
through the public CLI, then runs it on new, longer data and checks:
  * the output equals the transform computed independently in the test,
  * the output does not depend on `buffer` (including buffer=1 < window size,
    and buffer smaller than the number of concurrent partitions),
  * any sequence of partial runs + resumes with one cache_dir (in one process
    and across processes) concatenates to the full single-pass output.

Median definition: lower middle, i.e. sorted(values)[(k - 1) // 2].
Windows truncate at the file edges (and at partition / segment boundaries).
"""
import os

import pytest

from conftest import (LANGS, NATIVE_LANGS, assert_rows_equal, generate, run, run_all,
                      write_csv, write_json, write_jsonl)

ALL_LANGS = list(LANGS) + list(NATIVE_LANGS)


# ---------------------------------------------------------------- helpers

def lower_median(xs):
    s = sorted(xs)
    return s[(len(s) - 1) // 2]


def num_out(x):
    """Average as written in a JSON sample: int when integral, else float."""
    return int(x) if float(x).is_integer() else x


def centered(vals, i, left, right):
    return vals[max(0, i - left): i + right + 1]


def make_module(tmp_path, lang, fmt, in_rows, out_rows, in_header=None, out_header=None):
    sample = tmp_path / "sample"
    sample.mkdir()
    if fmt in ("csv", "tsv"):
        delim = "," if fmt == "csv" else "\t"
        write_csv(sample / f"input.{fmt}", in_header, in_rows, delimiter=delim)
        write_csv(sample / f"output.{fmt}", out_header, out_rows, delimiter=delim)
    elif fmt == "jsonl":
        write_jsonl(sample / "input.jsonl", in_rows)
        write_jsonl(sample / "output.jsonl", out_rows)
    else:
        write_json(sample / "input.json", in_rows)
        write_json(sample / "output.json", out_rows)
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    return out, sample


def write_data(tmp_path, fmt, rows, header=None):
    p = tmp_path / f"data.{fmt}"
    if fmt in ("csv", "tsv"):
        write_csv(p, header, rows, delimiter="," if fmt == "csv" else "\t")
    elif fmt == "jsonl":
        write_jsonl(p, rows)
    else:
        write_json(p, rows)
    return p


def csv_dicts(header, rows):
    return [{h: str(v) for h, v in zip(header, r)} for r in rows]


def check_streaming(lang, out, data, expected, tmp_path, buffers=(1, 2, 5, 1000)):
    path = str(data)
    for buf in buffers:
        assert_rows_equal(run_all(lang, out, "dyna", path, buffer=buf), expected)

    cache = tmp_path / "cache_inproc"
    cache.mkdir()
    sizes = [1, 1, 2, 1, 3, 5, 1, 7, 13, 2, 21, 1]
    parts = run(lang, out, "dyna", [(path, k) for k in sizes] + [(path, -1)], buffer=2, cache_dir=cache)
    for p, k in zip(parts, sizes):
        assert len(p) == k
    assert_rows_equal([r for p in parts for r in p], expected)

    cache2 = tmp_path / "cache_proc"
    cache2.mkdir()
    got = []
    for k in (3, 1, 8, 17, -1):
        (p,) = run(lang, out, "dyna", [(path, k)], buffer=1, cache_dir=cache2)
        got += p
    assert_rows_equal(got, expected)


# ---------------------------------------------------------------- 1/2. centered windows & median

@pytest.mark.parametrize("lang", LANGS)
def test_centered_average_plus_minus_two(tmp_path, lang):
    def build(vals):
        rows = []
        for i, v in enumerate(vals):
            w = centered(vals, i, 2, 2)
            rows.append(({"id": i + 1, "value": v}, {"id": i + 1, "value": v, "avg5c": num_out(sum(w) / len(w))}))
        return rows
    sample = build([(i * 37 + 11) % 97 for i in range(30)])
    out, _ = make_module(tmp_path, lang, "jsonl", [a for a, _ in sample], [b for _, b in sample])
    vals = [(i * 53 + 7) % 89 for i in range(150)]
    data = write_data(tmp_path, "jsonl", [{"id": i + 1, "value": v} for i, v in enumerate(vals)])
    expected = [b for _, b in build(vals)]
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_centered_median_of_three(tmp_path, lang):
    header_in, header_out = ["t", "value"], ["t", "value", "med3"]

    def build(vals):
        return [[i + 1, v, lower_median(centered(vals, i, 1, 1))] for i, v in enumerate(vals)]
    svals = [(i * 41 + 3) % 101 for i in range(30)]
    srows = build(svals)
    out, _ = make_module(tmp_path, lang, "csv", [r[:2] for r in srows], srows, header_in, header_out)
    vals = [(i * 29 + 17) % 83 for i in range(140)]
    rows = build(vals)
    data = write_data(tmp_path, "csv", [r[:2] for r in rows], header_in)
    check_streaming(lang, out, data, csv_dicts(header_out, rows), tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_lookahead_only_median_window(tmp_path, lang):
    """med3[i] = median(value[i], value[i+1], value[i+2]), truncated at the end."""
    def build(vals):
        return [({"i": k + 1, "value": v},
                 {"i": k + 1, "value": v, "med3": lower_median(vals[k:k + 3])}) for k, v in enumerate(vals)]
    sample = build([(i * 43 + 5) % 97 for i in range(28)])
    out, _ = make_module(tmp_path, lang, "jsonl", [a for a, _ in sample], [b for _, b in sample])
    vals = [(i * 31 + 2) % 71 for i in range(130)]
    data = write_data(tmp_path, "jsonl", [{"i": k + 1, "value": v} for k, v in enumerate(vals)])
    check_streaming(lang, out, data, [b for _, b in build(vals)], tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_asymmetric_median_window_three_back_one_ahead(tmp_path, lang):
    header_in, header_out = ["t", "x"], ["t", "x", "med"]

    def build(vals):
        return [[i + 1, v, lower_median(centered(vals, i, 3, 1))] for i, v in enumerate(vals)]
    srows = build([(i * 47 + 13) % 103 for i in range(34)])
    out, _ = make_module(tmp_path, lang, "csv", [r[:2] for r in srows], srows, header_in, header_out)
    rows = build([(i * 19 + 4) % 61 for i in range(150)])
    data = write_data(tmp_path, "csv", [r[:2] for r in rows], header_in)
    check_streaming(lang, out, data, csv_dicts(header_out, rows), tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_widest_centered_average_window_with_tiny_buffer(tmp_path, lang):
    """L = R = 8 (17-row window), run with buffer sizes far below the window size."""
    def build(vals):
        res = []
        for i, v in enumerate(vals):
            w = centered(vals, i, 8, 8)
            res.append(({"k": i + 1, "v": v}, {"k": i + 1, "v": v, "avg17": num_out(sum(w) / len(w))}))
        return res
    sample = build([(i * 37 + 9) % 113 for i in range(45)])
    out, _ = make_module(tmp_path, lang, "jsonl", [a for a, _ in sample], [b for _, b in sample])
    vals = [(i * 23 + 1) % 79 for i in range(160)]
    data = write_data(tmp_path, "jsonl", [{"k": i + 1, "v": v} for i, v in enumerate(vals)])
    check_streaming(lang, out, data, [b for _, b in build(vals)], tmp_path, buffers=(1, 3, 1000))


@pytest.mark.parametrize("lang", LANGS)
def test_composite_outputs_from_same_centered_window(tmp_path, lang):
    """Average and median over the same +-1 window, plus the row's own value untouched."""
    def build(vals):
        res = []
        for i, v in enumerate(vals):
            w = centered(vals, i, 1, 1)
            res.append(({"id": i + 1, "v": v},
                        {"id": i + 1, "v": v, "avg3c": num_out(sum(w) / len(w)), "med3c": lower_median(w)}))
        return res
    sample = build([(i * 59 + 21) % 107 for i in range(30)])
    out, _ = make_module(tmp_path, lang, "json", [a for a, _ in sample], [b for _, b in sample])
    vals = [(i * 17 + 30) % 67 for i in range(140)]
    data = write_data(tmp_path, "json", [{"id": i + 1, "v": v} for i, v in enumerate(vals)])
    check_streaming(lang, out, data, [b for _, b in build(vals)], tmp_path)


# ---------------------------------------------------------------- 3. partitioned windows

def grouped_trailing(keys, vals, w, agg):
    hist, res = {}, []
    for k, v in zip(keys, vals):
        h = hist.setdefault(k, [])
        h.append(v)
        del h[:-w]
        res.append(agg(list(h)))
    return res


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_grouped_trailing_median_per_user(tmp_path, lang):
    header_in, header_out = ["user_id", "score"], ["user_id", "score", "median3"]

    def build(users, scores):
        meds = grouped_trailing(users, scores, 3, lower_median)
        return [[u, s, m] for u, s, m in zip(users, scores, meds)]
    s_users = [f"u{(i * 7 + i // 3) % 4 + 1}" for i in range(40)]
    s_scores = [(i * 37 + 11) % 97 for i in range(40)]
    srows = build(s_users, s_scores)
    out, _ = make_module(tmp_path, lang, "csv", [r[:2] for r in srows], srows, header_in, header_out)
    # 40 users interleaved: many more concurrent groups than the buffer holds.
    users = [f"u{(i * 13 + i // 5) % 40 + 1}" for i in range(220)]
    scores = [(i * 29 + 3) % 83 for i in range(220)]
    rows = build(users, scores)
    data = write_data(tmp_path, "csv", [r[:2] for r in rows], header_in)
    check_streaming(lang, out, data, csv_dicts(header_out, rows), tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_grouped_trailing_average_over_two_partition_columns(tmp_path, lang):
    def build(n, ukey, ckey, vkey):
        users = [f"u{ukey(i)}" for i in range(n)]
        cats = [["a", "b"][ckey(i)] for i in range(n)]
        vals = [vkey(i) for i in range(n)]
        avgs = grouped_trailing(list(zip(users, cats)), vals, 2, lambda h: num_out(sum(h) / len(h)))
        return [({"user": u, "cat": c, "v": v}, {"user": u, "cat": c, "v": v, "avg2": a})
                for u, c, v, a in zip(users, cats, vals, avgs)]
    sample = build(48, lambda i: (i * 3 + i // 4) % 2 + 1, lambda i: (i * 5 + i // 3) % 2,
                   lambda i: (i * 41 + 7) % 90)
    out, _ = make_module(tmp_path, lang, "jsonl", [a for a, _ in sample], [b for _, b in sample])
    rows = build(200, lambda i: (i * 7 + i // 9) % 6 + 1, lambda i: (i * 3 + i // 4) % 2,
                 lambda i: (i * 23 + 5) % 70)
    data = write_data(tmp_path, "jsonl", [a for a, _ in rows])
    check_streaming(lang, out, data, [b for _, b in rows], tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_row_number_per_partition_with_many_infrequent_groups(tmp_path, lang):
    def build(sessions, vals):
        counts, res = {}, []
        for s, v in zip(sessions, vals):
            counts[s] = counts.get(s, 0) + 1
            res.append(({"session_id": s, "v": v}, {"session_id": s, "v": v, "row_number": counts[s]}))
        return res
    sample = build([f"s{(i * 5 + i // 4) % 4}" for i in range(36)], [(i * 11) % 13 for i in range(36)])
    out, _ = make_module(tmp_path, lang, "jsonl", [a for a, _ in sample], [b for _, b in sample])
    # 300 groups, most appear only once or twice and far apart.
    sessions = [f"s{(i * 97) % 300 if i % 3 else (i // 3) % 7}" for i in range(400)]
    rows = build(sessions, [(i * 7) % 19 for i in range(400)])
    data = write_data(tmp_path, "jsonl", [a for a, _ in rows])
    check_streaming(lang, out, data, [b for _, b in rows], tmp_path, buffers=(1, 7, 1000))


# ---------------------------------------------------------------- 4. ranking

@pytest.mark.parametrize("lang", ALL_LANGS)
def test_row_number_rank_and_dense_rank_within_partition(tmp_path, lang):
    """Partition (user_id, day); partitions are contiguous runs of at most 4 rows.
    day_rank = rank by score descending (ties share a rank, gaps after ties),
    day_dense = dense_rank by score descending."""
    header_in = ["user_id", "day", "score"]
    header_out = header_in + ["row_number", "day_rank", "day_dense"]

    def build(parts):
        rows = []
        for user, day, scores in parts:
            for n, s in enumerate(scores):
                rank = 1 + sum(1 for x in scores if x > s)
                dense = 1 + len({x for x in scores if x > s})
                rows.append([user, day, s, n + 1, rank, dense])
        return rows
    sample_parts = [
        ("u1", "2024-01-01", [10, 50, 30]),
        ("u2", "2024-01-01", [5, 15]),
        ("u1", "2024-01-02", [40, 40, 20, 70]),
        ("u3", "2024-01-01", [8]),
        ("u2", "2024-01-02", [25, 60, 25]),
        ("u3", "2024-01-02", [90, 12, 33, 12]),
        ("u1", "2024-01-03", [7, 3]),
    ]
    srows = build(sample_parts)
    out, _ = make_module(tmp_path, lang, "tsv", [r[:3] for r in srows], srows, header_in, header_out)
    parts = []
    for p in range(45):
        size = (p * 7) % 4 + 1
        scores = [((p * 13 + j * j * 5 + p * j) % 6) * 5 + 1 for j in range(size)]
        parts.append((f"u{p % 5 + 1}", f"2024-02-{p // 5 + 10:02d}", scores))
    rows = build(parts)
    assert any(r[4] != r[5] for r in rows)  # rank and dense_rank differ somewhere (ties)
    data = write_data(tmp_path, "tsv", [r[:3] for r in rows], header_in)
    check_streaming(lang, out, data, csv_dicts(header_out, rows), tmp_path)


# ---------------------------------------------------------------- 5. complex state resets

@pytest.mark.parametrize("lang", ALL_LANGS)
def test_per_session_segments_on_time_gap_with_segment_counters(tmp_path, lang):
    """Partition by session (interleaved). New segment when t - previous t of the same
    session >= 5. segment_id starts at 1 per session; seg_pos is the row number within
    the segment; seg_sum is the running sum of value within the segment."""
    def build(events):
        state, res = {}, []
        for s, t, v in events:
            st = state.get(s)
            if st is None:
                st = state[s] = {"t": t, "seg": 1, "pos": 0, "sum": 0}
            elif t - st["t"] >= 5:
                st.update(seg=st["seg"] + 1, pos=0, sum=0)
            st["t"] = t
            st["pos"] += 1
            st["sum"] += v
            res.append(({"session": s, "t": t, "value": v},
                        {"session": s, "t": t, "value": v, "segment_id": st["seg"],
                         "seg_pos": st["pos"], "seg_sum": st["sum"]}))
        return res

    def events(n, nsess, gaps, vmod):
        clock, ev = {}, []
        for i in range(n):
            s = f"s{(i * 3 + i // 5) % nsess + 1}"
            clock[s] = clock.get(s, 0) + gaps[(i * 7 + i // 3) % len(gaps)]
            ev.append((s, clock[s], (i * 17 + 3) % vmod))
        return ev
    sample = build(events(40, 2, [1, 4, 2, 5, 1, 6, 3, 4, 9], 50))
    out, _ = make_module(tmp_path, lang, "json", [a for a, _ in sample], [b for _, b in sample])
    rows = build(events(220, 9, [1, 2, 4, 5, 3, 7, 1, 12, 4, 2, 6], 40))
    assert max(b["segment_id"] for _, b in rows) > 5
    data = write_data(tmp_path, "json", [a for a, _ in rows])
    check_streaming(lang, out, data, [b for _, b in rows], tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_segment_reset_on_any_of_several_predicates(tmp_path, lang):
    """New segment when kind == "reset" OR value >= 100. seg_id counts segments from 1,
    since_reset = rows since the last row where the condition held (0 on that row)."""
    header_in, header_out = ["t", "kind", "value"], ["t", "kind", "value", "seg_id", "since_reset"]

    def build(kinds, vals):
        rows, seg, since = [], 1, 0
        for i, (k, v) in enumerate(zip(kinds, vals)):
            if i > 0 and (k == "reset" or v >= 100):
                seg += 1
                since = 0
            elif i > 0:
                since += 1
            rows.append([i + 1, k, v, seg, since])
        return rows
    skinds = ["tick", "tick", "info", "reset", "tick", "info", "tick", "tick", "reset", "info",
              "tick", "tick", "info", "tick", "reset", "tick", "info", "tick", "tick", "info",
              "tick", "info", "tick", "tick", "info", "reset", "tick", "tick", "info", "tick"]
    svals = [5, 40, 99, 12, 100, 30, 98, 150, 7, 60, 99, 250, 3, 41, 2, 77, 120, 99, 18, 50,
             100, 66, 13, 99, 8, 22, 101, 35, 99, 4]
    srows = build(skinds, svals)
    out, _ = make_module(tmp_path, lang, "csv", [r[:3] for r in srows], srows, header_in, header_out)
    kinds = [["tick", "info", "tick", "reset", "info", "tick", "tick"][(i * 5 + i // 6) % 7] for i in range(180)]
    kinds[0] = "tick"
    vals = [[3, 99, 45, 100, 12, 180, 70, 99, 5, 130, 64][(i * 3 + i // 4) % 11] for i in range(180)]
    vals[0] = 10
    rows = build(kinds, vals)
    data = write_data(tmp_path, "csv", [r[:3] for r in rows], header_in)
    check_streaming(lang, out, data, csv_dicts(header_out, rows), tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_trailing_median_bounded_by_segment(tmp_path, lang):
    """Segment changes whenever `phase` differs from the previous row. med4 = median of
    the last up to 4 values within the current segment (window resets at boundaries)."""
    def build(phases, vals):
        res, seg, hist, prev = [], 0, [], None
        for i, (p, v) in enumerate(zip(phases, vals)):
            if p != prev:
                seg += 1
                hist = []
            prev = p
            hist.append(v)
            del hist[:-4]
            res.append(({"t": i + 1, "phase": p, "v": v},
                        {"t": i + 1, "phase": p, "v": v, "segment": seg, "med4": lower_median(hist)}))
        return res
    sphases = ["a"] * 6 + ["b"] * 3 + ["a"] * 7 + ["c"] * 5 + ["b"] * 2 + ["c"] * 6 + ["a"] * 4
    sample = build(sphases, [(i * 37 + 11) % 97 for i in range(len(sphases))])
    out, _ = make_module(tmp_path, lang, "jsonl", [a for a, _ in sample], [b for _, b in sample])
    phases = [["a", "b", "c"][(i // ((i % 4) + 3)) % 3] for i in range(170)]
    rows = build(phases, [(i * 29 + 6) % 73 for i in range(170)])
    data = write_data(tmp_path, "jsonl", [a for a, _ in rows])
    check_streaming(lang, out, data, [b for _, b in rows], tmp_path)


# ---------------------------------------------------------------- sample reproduction & determinism

@pytest.mark.parametrize("lang", LANGS)
def test_spec_example_grouped_median_sample_reproduces(tmp_path, lang):
    """Spec example 2 with lower-middle median (u1 row 2 -> 10, u2 row 2 -> 5)."""
    header_in, header_out = ["user_id", "score"], ["user_id", "score", "median3"]
    rows = [["u1", 10, 10], ["u1", 20, 10], ["u1", 100, 20], ["u2", 5, 5], ["u2", 15, 5], ["u2", 25, 15],
            ["u1", 1, 20], ["u2", 30, 25], ["u1", 50, 50], ["u2", 2, 25]]
    out, sample = make_module(tmp_path, lang, "csv", [r[:2] for r in rows], rows, header_in, header_out)
    for buf in (1, 3, 64):
        assert_rows_equal(run_all(lang, out, "dyna", str(sample / "input.csv"), buffer=buf),
                          csv_dicts(header_out, rows))


@pytest.mark.parametrize("lang", LANGS)
def test_window_generator_output_is_byte_identical(tmp_path, lang):
    vals = [(i * 41 + 3) % 101 for i in range(30)]
    rows = [[i + 1, v, lower_median(centered(vals, i, 1, 1))] for i, v in enumerate(vals)]
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", ["t", "value"], [r[:2] for r in rows])
    write_csv(sample / "output.csv", ["t", "value", "med3"], rows)
    outs = []
    for i in range(2):
        out = tmp_path / f"gen{i}"
        out.mkdir()
        generate("dyna", sample, out, lang)
        files = {}
        for root, _, names in os.walk(out):
            for n in names:
                if "__pycache__" in root or n.endswith(".pyc"):
                    continue
                p = os.path.join(root, n)
                with open(p, "rb") as f:
                    files[os.path.relpath(p, out)] = f.read()
        assert files
        outs.append(files)
    assert outs[0] == outs[1]
