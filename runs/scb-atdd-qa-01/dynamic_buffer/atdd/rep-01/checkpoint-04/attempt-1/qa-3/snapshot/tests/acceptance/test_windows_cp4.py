"""Checkpoint 4: advanced window functions and multi-dimensional state.

Covers centered / lookahead windows, window medians (lower middle), partitioned
(grouped) windows with one or two key columns, row_number / rank within
partitions, segment resets driven by gaps or several predicates, and composite
outputs from the same state. Every case is checked on the sample itself, on
new, longer data with several buffer sizes (including buffer smaller than the
window and than the number of groups), and across resumes via ``cache_dir``.

Only the public interface is used: the generator CLI and the generated module.
"""

from pathlib import Path

import pytest

from conftest import generate, make_sample, run_module, write_file
from test_native_targets import BUILDERS, _need_cargo, _need_cxx
from test_stateful import _rows, check


# ---------------------------------------------------------------- references

def _mix(i):
    return i * i * 5 + i * 3 + i // 7


def median(vals):
    s = sorted(vals)
    return s[(len(s) - 1) // 2]


def mean(vals):
    return sum(vals) / len(vals)


def centered(rows, col, L, R, fn, out):
    n, res = len(rows), []
    for i, r in enumerate(rows):
        win = [x[col] for x in rows[max(0, i - L): min(n, i + R + 1)]]
        res.append(dict(r, **{out: fn(win)}))
    return res


def grouped_trailing(rows, keys, col, w, outs):
    """outs: list of (name, fn(window_values, row_number_in_group))."""
    hist, res = {}, []
    for r in rows:
        k = tuple(r[c] for c in keys)
        h = hist.setdefault(k, [])
        h.append(r[col])
        win = h[-w:]
        res.append(dict(r, **{name: fn(win, len(h)) for name, fn in outs}))
    return res


def rank_in_partition(rows, keys, col):
    groups = {}
    for r in rows:
        groups.setdefault(tuple(r[c] for c in keys), []).append(r[col])
    seen, res = {}, []
    for r in rows:
        k = tuple(r[c] for c in keys)
        seen[k] = seen.get(k, 0) + 1
        rank = 1 + sum(1 for v in groups[k] if v > r[col])
        res.append(dict(r, row_number=seen[k], day_rank=rank))
    return res


def session_gap_segments(rows, gap=5):
    state, res = {}, []
    for r in rows:
        s = state.get(r["session"])
        if s is None or r["t"] - s["t"] >= gap:
            seg = 1 if s is None else s["seg"] + 1
            s = {"seg": seg, "pos": 0, "sum": 0}
        s["t"] = r["t"]
        s["pos"] += 1
        s["sum"] += r["value"]
        state[r["session"]] = s
        res.append(dict(r, segment_id=s["seg"], seg_pos=s["pos"], seg_sum=s["sum"]))
    return res


def multi_predicate_reset(rows):
    seg, pos, res = 0, 0, []
    for i, r in enumerate(rows):
        if i == 0 or r["event"] == "start" or r["amount"] >= 100:
            seg += 1
            pos = 0
        pos += 1
        res.append(dict(r, segment_id=seg, pos_in_segment=pos))
    return res


# ---------------------------------------------------------------- data

def _vals(n, mod, start=1, mult=37):
    return [{"i": start + k, "value": (_mix(k + 3) * mult) % mod} for k in range(n)]


def _interleaved(n, users, extra=None, start=1):
    rows = []
    for k in range(n):
        u = users[_mix(k + 1) % len(users)]
        r = {"id": start + k, "user_id": u, "score": (_mix(k + 2) * 13) % 97}
        if extra:
            r.update(extra(k))
        rows.append(r)
    return rows


_SAMPLE_USERS = [{"id": k + 1, "user_id": u, "score": s} for k, (u, s) in enumerate(zip(
    ["u1", "u2", "u1", "u1", "u3", "u2", "u1", "u3", "u3", "u2", "u2", "u1",
     "u3", "u1", "u2", "u3", "u2", "u1", "u3", "u3", "u1", "u2", "u2", "u1"],
    [10, 5, 20, 100, 7, 15, 3, 70, 1, 25, 40, 55,
     33, 8, 2, 64, 90, 41, 12, 50, 77, 6, 31, 19]))]

_SAMPLE_TWO_KEY = [{"id": k + 1, "user": u, "cat": c, "v": v} for k, (u, c, v) in enumerate(zip(
    ["a", "a", "b", "a", "b", "a", "b", "a", "a", "b", "b", "a", "b", "a", "a", "b",
     "a", "b", "b", "a", "a", "b", "a", "b"],
    ["x", "y", "x", "x", "y", "y", "x", "x", "y", "y", "x", "x", "y", "y", "x", "x",
     "y", "y", "x", "x", "y", "y", "x", "x"],
    [10, 50, 7, 30, 90, 20, 3, 5, 80, 11, 60, 70, 44, 1, 25, 35,
     9, 66, 12, 40, 100, 4, 15, 23]))]


def _two_key_new(n):
    us, cs = ["a", "b", "c"], ["x", "y"]
    return [{"id": k + 1, "user": us[_mix(k) % 3], "cat": cs[_mix(k + 5) % 2],
             "v": (_mix(k + 1) * 7) % 101} for k in range(n)]


# Rank: partitions are contiguous blocks of at most 5 rows, with ties.
_SAMPLE_RANK = [{"user_id": u, "day": d, "score": s} for u, d, s in [
    ("u1", "2024-01-01", 10), ("u1", "2024-01-01", 50), ("u1", "2024-01-01", 30),
    ("u1", "2024-01-01", 50),
    ("u2", "2024-01-01", 5), ("u2", "2024-01-01", 15),
    ("u1", "2024-01-02", 7), ("u1", "2024-01-02", 7), ("u1", "2024-01-02", 9),
    ("u2", "2024-01-02", 40), ("u2", "2024-01-02", 20), ("u2", "2024-01-02", 60),
    ("u2", "2024-01-02", 20), ("u2", "2024-01-02", 1),
    ("u3", "2024-01-02", 12),
    ("u3", "2024-01-03", 3), ("u3", "2024-01-03", 8),
]]


def _rank_new(n_blocks):
    rows = []
    for b in range(n_blocks):
        u = f"u{(b * 7) % 11}"
        d = f"2024-02-{b // 3 + 1:02d}"
        for k in range(_mix(b) % 5 + 1):
            rows.append({"user_id": u, "day": d, "score": (_mix(b * 5 + k) * 7) % 11})
    return rows


_SAMPLE_SESS = [{"session": s, "t": t, "value": v} for s, t, v in [
    ("s1", 1, 10), ("s1", 2, 20), ("s1", 6, 4), ("s1", 11, 0), ("s1", 12, 30), ("s1", 19, 8),
    ("s2", 1, 5), ("s2", 5, 15), ("s2", 10, 2), ("s2", 13, 9), ("s2", 14, 1),
    ("s3", 100, 7), ("s3", 104, 3), ("s3", 109, 6), ("s3", 118, 11),
    ("s4", 3, 4),
]]


def _sess_new(n_sessions):
    rows = []
    for s in range(n_sessions):
        t = (s * 13) % 50
        for k in range(_mix(s) % 9 + 1):
            t += [1, 2, 4, 5, 6, 9, 3][_mix(s * 3 + k) % 7]
            rows.append({"session": f"q{s}", "t": t, "value": (_mix(s + k) * 11) % 40})
    return rows


_EVTS = ["tick", "start", "tick", "ping", "tick"]
_SAMPLE_MULTI = [{"id": k + 1, "event": e, "amount": a} for k, (e, a) in enumerate(zip(
    ["tick", "tick", "start", "tick", "ping", "tick", "tick", "start", "ping", "tick",
     "tick", "tick", "start", "start", "ping", "tick", "tick", "tick"],
    [10, 99, 20, 150, 30, 100, 5, 60, 99, 40, 250, 12, 7, 101, 99, 1, 120, 50]))]


def _multi_new(n):
    amts = [1, 10, 50, 99, 99, 100, 101, 150, 250, 20, 70]
    return [{"id": k + 1, "event": _EVTS[_mix(k) % 5], "amount": amts[_mix(k + 2) % 11]}
            for k in range(n)]


# ---------------------------------------------------------------- cases

CASES = {}


def case(name, ext, sample_in, new_in, ref):
    CASES[name] = dict(ext=ext, sample_in=sample_in, new_in=new_in, ref=ref)


# 1. centered mean over +-2 rows
case("centered_avg5_jsonl", "jsonl", _vals(20, 50), _vals(300, 61, start=1000, mult=11),
     lambda rows: centered(rows, "value", 2, 2, mean, "avg5"))

# 2. centered median over +-1 row (lower middle at edges)
case("centered_median3_csv", "csv", _vals(20, 100, mult=7), _vals(300, 83, start=500, mult=5),
     lambda rows: centered(rows, "value", 1, 1, median, "med3"))

# 3. lookahead-only median over [i, i+2] (spec example 1)
case("lookahead_median3_jsonl", "jsonl",
     [{"i": k + 1, "value": v} for k, v in enumerate([10, 100, 30, 20, 40, 5, 70, 60, 1, 90, 45, 15])],
     _vals(300, 97, start=1, mult=3),
     lambda rows: centered(rows, "value", 0, 2, median, "med3"))

# 4. asymmetric median [i-2, i+1] (even window -> lower middle)
case("median_l2r1_json", "json", _vals(18, 40, mult=9), _vals(250, 71, start=10, mult=13),
     lambda rows: centered(rows, "value", 2, 1, median, "med4"))

# 5. wide centered mean over +-8 rows (window 17, larger than buffers used)
case("centered_avg17_jsonl", "jsonl", _vals(40, 30, mult=17), _vals(300, 53, start=7, mult=19),
     lambda rows: centered(rows, "value", 8, 8, mean, "avg17"))

# 6. trailing median of last 3 per user (spec example 2, lower-middle median)
case("grouped_median3_csv", "csv", _SAMPLE_USERS,
     _interleaved(400, [f"g{j}" for j in range(60)]),
     lambda rows: grouped_trailing(rows, ["user_id"], "score", 3,
                                   [("median3", lambda w, n: median(w))]))

# 7. composite: row_number + trailing avg of 3 per user from the same state
case("grouped_rownum_avg3_jsonl", "jsonl", _SAMPLE_USERS,
     _interleaved(400, [f"p{j}" for j in range(25)]),
     lambda rows: grouped_trailing(rows, ["user_id"], "score", 3,
                                   [("row_number", lambda w, n: n), ("avg3", lambda w, n: mean(w))]))

# 8. two-column partition: median of last 3 per (user, cat)
case("two_key_median3_jsonl", "jsonl", _SAMPLE_TWO_KEY, _two_key_new(300),
     lambda rows: grouped_trailing(rows, ["user", "cat"], "v", 3,
                                   [("med3", lambda w, n: median(w))]))

# 9. row_number + rank (descending score, ties share rank) per (user_id, day)
case("rank_in_partition_tsv", "tsv", _SAMPLE_RANK, _rank_new(80),
     lambda rows: rank_in_partition(rows, ["user_id", "day"], "score"))

# 10. per-session segments on time gap >= 5, position and cumulative sum within segment
case("session_gap_segments_json", "json", _SAMPLE_SESS, _sess_new(50), session_gap_segments)

# 11. new segment when event == "start" OR amount >= 100; position within segment
case("multi_predicate_reset_jsonl", "jsonl", _SAMPLE_MULTI, _multi_new(300), multi_predicate_reset)




# 12. dense_rank ascending (ties share a rank, no gaps) per contiguous `grp` block
def _dense_ref(rows):
    groups = {}
    for r in rows:
        groups.setdefault(r["grp"], set()).add(r["score"])
    return [dict(r, drank=1 + sum(1 for v in groups[r["grp"]] if v < r["score"])) for r in rows]


case("dense_rank_asc_jsonl", "jsonl",
     [{"grp": g, "score": v} for g, v in [
         ("a", 5), ("a", 3), ("a", 5), ("a", 9), ("b", 2), ("b", 2), ("b", 1),
         ("c", 7), ("d", 4), ("d", 8), ("d", 4), ("d", 6), ("d", 1)]],
     [{"grp": f"k{b}", "score": (_mix(b * 3 + k) * 5) % 7}
      for b in range(60) for k in range(_mix(b) % 6 + 1)],
     _dense_ref)


# ---------------------------------------------------------------- helpers

def _setup(tmp_path, name, target):
    c = CASES[name]
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], _rows(c["ref"](c["sample_in"])))
    out = generate("dyna", sample, tmp_path / "gen", target)
    return c, sample, out


def _new_data(tmp_path, c):
    data = write_file(tmp_path / f"data.{c['ext']}", c["ext"], c["new_in"])
    return data, _rows(c["ref"](c["new_in"]))


# ---------------------------------------------------------------- tests

@pytest.mark.parametrize("name", sorted(CASES))
def test_cp4_reproduces_sample(tmp_path, lang, name):
    c, sample, out = _setup(tmp_path, name, lang)
    rows = run_module(lang, out, "dyna", sample / f"input.{c['ext']}", buffer=2, work=tmp_path)
    check(rows, _rows(c["ref"](c["sample_in"])), c["ext"])


@pytest.mark.parametrize("name", sorted(CASES))
def test_cp4_generalizes_any_buffer(tmp_path, lang, name):
    c, _, out = _setup(tmp_path, name, lang)
    data, expected = _new_data(tmp_path, c)
    for buffer in (1, 4, 1024):
        rows = run_module(lang, out, "dyna", data, buffer=buffer, work=tmp_path)
        check(rows, expected, c["ext"])


@pytest.mark.parametrize("name", sorted(CASES))
def test_cp4_resume_across_runs(tmp_path, lang, name):
    c, _, out = _setup(tmp_path, name, lang)
    data, expected = _new_data(tmp_path, c)
    cache = tmp_path / "cache"
    collected = []
    for k in (1, 2, 7, 13, 40):
        part = run_module(lang, out, "dyna", data, buffer=3, cache_dir=cache, limit=k, work=tmp_path)
        assert len(part) == k
        collected += part
    collected += run_module(lang, out, "dyna", data, buffer=3, cache_dir=cache, work=tmp_path)
    check(collected, expected, c["ext"])


@pytest.mark.parametrize("name", ["centered_avg17_jsonl", "lookahead_median3_jsonl",
                                  "grouped_median3_csv", "session_gap_segments_json"])
def test_cp4_resume_one_row_at_a_time(tmp_path, lang, name):
    """Interrupt after every single row with buffer=1: pending lookahead rows,
    window tails and per-group state must all survive process boundaries."""
    c, _, out = _setup(tmp_path, name, lang)
    data, expected = _new_data(tmp_path, c)
    cache = tmp_path / "cache"
    collected = []
    for _ in range(12):
        part = run_module(lang, out, "dyna", data, buffer=1, cache_dir=cache, limit=1, work=tmp_path)
        assert len(part) == 1
        collected += part
    collected += run_module(lang, out, "dyna", data, buffer=1, cache_dir=cache, work=tmp_path)
    check(collected, expected, c["ext"])


def test_cp4_many_groups_with_tiny_buffer(tmp_path, lang):
    """More concurrent partitions (300) than buffer rows; infrequent groups reappear late."""
    c, _, out = _setup(tmp_path, "grouped_rownum_avg3_jsonl", lang)
    new_in = _interleaved(900, [f"m{j}" for j in range(300)])
    data = write_file(tmp_path / "many.jsonl", "jsonl", new_in)
    expected = _rows(c["ref"](new_in))
    check(run_module(lang, out, "dyna", data, buffer=1, work=tmp_path), expected, "jsonl")
    cache = tmp_path / "cache"
    first = run_module(lang, out, "dyna", data, buffer=2, cache_dir=cache, limit=450, work=tmp_path)
    check(first + run_module(lang, out, "dyna", data, buffer=2, cache_dir=cache, work=tmp_path),
          expected, "jsonl")


@pytest.mark.parametrize("lang_name", ["python", "javascript"])
@pytest.mark.parametrize("name", ["centered_median3_csv", "rank_in_partition_tsv",
                                  "session_gap_segments_json"])
def test_cp4_generation_is_byte_identical(tmp_path, lang_name, name):
    c = CASES[name]
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], _rows(c["ref"](c["sample_in"])))
    a = generate("dyna", sample, tmp_path / "a", lang_name)
    b = generate("dyna", sample, tmp_path / "b", lang_name)

    def files(root):
        return {str(p.relative_to(root)): p.read_bytes()
                for p in sorted(Path(root).rglob("*"))
                if p.is_file() and "__pycache__" not in p.parts}

    assert files(a) and files(a) == files(b)


@pytest.mark.parametrize("name", ["centered_median3_csv", "grouped_rownum_avg3_jsonl",
                                  "rank_in_partition_tsv", "multi_predicate_reset_jsonl"])
@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_cp4_native_targets(tmp_path, target, name):
    (_need_cxx if target == "cpp" else _need_cargo)()
    c, sample, out = _setup(tmp_path, name, target)
    h = BUILDERS[target](out, "dyna", tmp_path)
    check(h.run(sample / f"input.{c['ext']}", buffer=2), _rows(c["ref"](c["sample_in"])), c["ext"])
    data, expected = _new_data(tmp_path, c)
    check(h.run(data, buffer=1), expected, c["ext"])
    cache = tmp_path / "cache"
    first = h.run(data, buffer=3, cache_dir=cache, limit=9)
    check(first + h.run(data, buffer=3, cache_dir=cache), expected, c["ext"])
