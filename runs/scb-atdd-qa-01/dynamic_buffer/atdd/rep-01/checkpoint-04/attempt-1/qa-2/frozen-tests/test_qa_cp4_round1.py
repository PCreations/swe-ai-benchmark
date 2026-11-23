"""QA checkpoint 4, round 1: grouped centered windows, grouped sliding windows
whose sample groups are no longer than the window, row_number over a two-column
partition with a high-cardinality key, and whole-segment aggregates.

Each scenario is inferred from a small sample, checked on the sample, then on
new interleaved data with several buffer sizes, and across resumes.
"""

import pytest

from conftest import generate, make_sample, run_module, write_file
from test_stateful import _rows, check


def _lower_median(vals):
    s = sorted(vals)
    return s[(len(s) - 1) // 2]


def _avg(vals):
    return sum(vals) / len(vals)


def grouped_centered(rows, key, col, L, R, out, fn=_avg):
    members = {}
    for i, r in enumerate(rows):
        members.setdefault(r[key], []).append(i)
    res = [None] * len(rows)
    for ix in members.values():
        for p, i in enumerate(ix):
            win = [rows[x][col] for x in ix[max(0, p - L): p + R + 1]]
            res[i] = dict(rows[i], **{out: fn(win)})
    return res


def grouped_trailing(rows, keys, col, w, out, fn):
    hist, res = {}, []
    for r in rows:
        h = hist.setdefault(tuple(r[k] for k in keys), [])
        h.append(r[col])
        res.append(dict(r, **{out: fn(h[-w:], len(h))}))
    return res


def segment_totals(rows, gap, out, fn):
    """Per session: new segment when t jumps by >= gap; `out` aggregates the
    whole current segment (every row of the segment gets the same value)."""
    st, seg_rows, res = {}, {}, []
    for r in rows:
        s = st.get(r["session"])
        if s is None or r["t"] - s["t"] >= gap:
            s = {"seg": 1 if s is None else s["seg"] + 1}
        s["t"] = r["t"]
        st[r["session"]] = s
        res.append(dict(r, segment_id=s["seg"]))
        seg_rows.setdefault((r["session"], s["seg"]), []).append(len(res) - 1)
    for ix in seg_rows.values():
        v = fn([rows[i]["value"] for i in ix])
        for i in ix:
            res[i][out] = v
    return res


def _users(n, users, start=1):
    return [{"user_id": users[(k * k * 5 + k * 3 + k // 7) % len(users)],
             "value": ((k * k * 7 + k * 11) % 50) * 10} for k in range(start, start + n)]


SCENARIOS = {
    # centered window must be computed inside each user's own rows
    "grouped_centered_avg": (
        [{"user_id": u, "value": v} for u, v in [
            ("u1", 100), ("u1", 200), ("u1", 300), ("u1", 400), ("u2", 10), ("u2", 20),
            ("u2", 30), ("u2", 60)]],
        _users(60, ["u1", "u2", "u3"]),
        lambda rows: grouped_centered(rows, "user_id", "value", 1, 1, "centered_avg3")),
    # every sample group has exactly 3 rows: window size comes from `avg3`
    "grouped_sliding_avg3": (
        [{"user_id": u, "score": s} for u, s in [
            ("u1", 10), ("u1", 20), ("u1", 30), ("u2", 5), ("u2", 15), ("u2", 25)]],
        [{"user_id": r["user_id"], "score": r["value"]} for r in _users(60, ["u1", "u2", "u3"])],
        lambda rows: grouped_trailing(rows, ["user_id"], "score", 3, "avg3",
                                      lambda w, n: _avg(w))),
    "grouped_sliding_median3": (
        [{"user_id": u, "score": s} for u, s in [
            ("u1", 10), ("u1", 20), ("u1", 100), ("u2", 5), ("u2", 15), ("u2", 25)]],
        [{"user_id": r["user_id"], "score": r["value"]} for r in _users(60, ["u1", "u2", "u3"])],
        lambda rows: grouped_trailing(rows, ["user_id"], "score", 3, "median3",
                                      lambda w, n: _lower_median(w))),
    # category has 3 distinct values in a 6-row sample
    "row_number_multi_key": (
        [{"user_id": u, "category": c, "value": v} for u, c, v in [
            ("u1", "A", 100), ("u1", "B", 200), ("u1", "C", 300), ("u1", "A", 400),
            ("u2", "A", 500), ("u1", "B", 600), ("u2", "A", 700)]],
        [{"user_id": r["user_id"], "category": "ABC"[k % 3], "value": r["value"]}
         for k, r in enumerate(_users(60, ["u1", "u2", "u3"]))],
        lambda rows: grouped_trailing(rows, ["user_id", "category"], "value", 1, "row_num",
                                      lambda w, n: n)),
    # spec example 4 style: aggregate over the whole current segment
    "segment_bounded_sum": (
        [{"session": a, "t": t, "value": v} for a, t, v in [
            ("s1", 1, 100), ("s1", 3, 200), ("s1", 10, 50), ("s1", 11, 30), ("s1", 12, 20),
            ("s2", 1, 5), ("s2", 4, 15), ("s2", 9, 25), ("s2", 10, 35)]],
        [{"session": "s%d" % (1 + (k * 7 // 3) % 3), "t": k * 2 + (6 if k % 5 == 0 else 0) + 6 * (k // 5),
          "value": (k * 13) % 40} for k in range(60)],
        lambda rows: segment_totals(rows, 5, "seg_sum", sum)),
    "segment_bounded_avg": (
        [{"session": a, "t": t, "value": v} for a, t, v in [
            ("s1", 1, 10), ("s1", 2, 20), ("s1", 10, 0), ("s1", 11, 30), ("s2", 1, 5),
            ("s2", 5, 15), ("s2", 12, 40), ("s2", 13, 60)]],
        [{"session": "s%d" % (1 + (k * 7 // 3) % 3), "t": k * 2 + (6 if k % 5 == 0 else 0) + 6 * (k // 5),
          "value": (k * 13) % 40} for k in range(60)],
        lambda rows: segment_totals(rows, 7, "seg_avg", _avg)),
}


def _setup(tmp_path, lang, name):
    sample_in, new_in, ref = SCENARIOS[name]
    sample = make_sample(tmp_path / "s", "csv", sample_in, _rows(ref(sample_in)))
    gen = generate("dyna", sample, tmp_path / "gen", lang)
    return sample, gen


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_cp4_qa_reproduces_sample(tmp_path, lang, name):
    sample, gen = _setup(tmp_path, lang, name)
    sample_in, _, ref = SCENARIOS[name]
    got = run_module(lang, gen, "dyna", sample / "input.csv", buffer=2, work=tmp_path)
    check(got, _rows(ref(sample_in)), "csv")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_cp4_qa_generalizes(tmp_path, lang, name):
    _, gen = _setup(tmp_path, lang, name)
    _, new_in, ref = SCENARIOS[name]
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    expected = _rows(ref(new_in))
    for buf in (1, 2, 7, 1024):
        check(run_module(lang, gen, "dyna", data, buffer=buf, work=tmp_path), expected, "csv")
    cache = tmp_path / "cache"
    first = run_module(lang, gen, "dyna", data, buffer=2, cache_dir=cache, limit=11, work=tmp_path)
    rest = run_module(lang, gen, "dyna", data, buffer=2, cache_dir=cache, work=tmp_path)
    check(first + rest, expected, "csv")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_cp4_qa_native_targets(tmp_path, target, name):
    from test_native_targets import BUILDERS, _need_cargo, _need_cxx
    (_need_cxx if target == "cpp" else _need_cargo)()
    sample_in, new_in, ref = SCENARIOS[name]
    sample = make_sample(tmp_path / "s", "csv", sample_in, _rows(ref(sample_in)))
    gen = generate("dyna", sample, tmp_path / "gen", target)
    h = BUILDERS[target](gen, "dyna", tmp_path)
    check(h.run(sample / "input.csv", buffer=2), _rows(ref(sample_in)), "csv")
    data = write_file(tmp_path / "data.csv", "csv", new_in)
    expected = _rows(ref(new_in))
    check(h.run(data, buffer=1), expected, "csv")
    cache = tmp_path / "cache"
    first = h.run(data, buffer=2, cache_dir=cache, limit=11)
    check(first + h.run(data, buffer=2, cache_dir=cache), expected, "csv")
