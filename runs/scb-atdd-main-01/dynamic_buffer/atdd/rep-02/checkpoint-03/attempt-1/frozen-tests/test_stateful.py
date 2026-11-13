"""Acceptance tests for checkpoint 2: stateful / neighborhood-dependent
transforms (prefix aggregates, sliding windows, state machines, neighbor-based
filtering), including buffer independence and resume-safety via cache_dir."""
import json
from pathlib import Path

import pytest

from conftest import approx_rows, generate, run_module, write_sample


def jsonl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def csv_text(header, rows, sep=","):
    return sep.join(header) + "\n" + "".join(
        sep.join(str(r[h]) for h in header) + "\n" for r in rows)


def _tree(root):
    root = Path(root)
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


def check_resume(out, data, expected, lang, buffer, cuts, tmp_path, name="cache"):
    """Consume the output in several runs (each a new process) sharing one cache."""
    cache = tmp_path / name
    got = []
    for k in cuts:
        part = run_module(out, data, buffer=buffer, cache_dir=cache, limit=k, lang=lang)
        assert len(part) == k
        got += part
    got += run_module(out, data, buffer=buffer, cache_dir=cache, lang=lang)
    assert got == expected


# ---------------------------------------------------------------------------
# Prefix / cumulative sum (csv) -- spec example 1
# ---------------------------------------------------------------------------

CUM_IN = "t,value\n1,10\n2,20\n3,5\n4,15\n5,7\n6,3\n"
CUM_OUT = "t,value,cumulative\n1,10,10\n2,20,30\n3,5,35\n4,15,50\n5,7,57\n6,3,60\n"


def _cum_data(path, n):
    rows, total, expected = [], 0, []
    for i in range(n):
        v = (i * 37) % 23 - 5
        total += v
        rows.append({"t": i + 1, "value": v})
        expected.append({"t": str(i + 1), "value": str(v), "cumulative": str(total)})
    path.write_text(csv_text(["t", "value"], rows), encoding="utf-8")
    return expected


@pytest.fixture
def cum_module(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "csv", CUM_IN, CUM_OUT)
    return generate(sample, tmp_path / "gen", lang=lang), lang


def test_cumulative_sum_reproduces_sample(tmp_path, cum_module):
    out, lang = cum_module
    rows = run_module(out, tmp_path / "s" / "input.csv", buffer=2, lang=lang)
    assert rows == [
        {"t": "1", "value": "10", "cumulative": "10"},
        {"t": "2", "value": "20", "cumulative": "30"},
        {"t": "3", "value": "5", "cumulative": "35"},
        {"t": "4", "value": "15", "cumulative": "50"},
        {"t": "5", "value": "7", "cumulative": "57"},
        {"t": "6", "value": "3", "cumulative": "60"},
    ]


@pytest.mark.parametrize("buffer", [1, 3, 1000])
def test_cumulative_sum_independent_of_buffer(tmp_path, cum_module, buffer):
    out, lang = cum_module
    data = tmp_path / "data.csv"
    expected = _cum_data(data, 250)
    assert run_module(out, data, buffer=buffer, lang=lang) == expected


@pytest.mark.parametrize("cuts", [[1], [7], [4, 33], [2, 50, 100]])
def test_cumulative_sum_resume(tmp_path, cum_module, cuts):
    out, lang = cum_module
    data = tmp_path / "data.csv"
    expected = _cum_data(data, 200)
    check_resume(out, data, expected, lang, 3, cuts, tmp_path)


def test_cumulative_sum_complete_cache_rerun_is_stable(tmp_path, cum_module):
    out, lang = cum_module
    data = tmp_path / "data.csv"
    expected = _cum_data(data, 120)
    cache = tmp_path / "cache"
    assert run_module(out, data, buffer=4, cache_dir=cache, lang=lang) == expected
    assert run_module(out, data, buffer=4, cache_dir=cache, lang=lang) == expected


# ---------------------------------------------------------------------------
# Scaled prefix sum (a * S + b) and prefix counts (jsonl)
# ---------------------------------------------------------------------------

def test_scaled_prefix_sum_with_offset(tmp_path, lang):
    vals = [3, -1, 4, 1, 5, 9, 2]
    inp, outp, s = [], [], 0
    for i, v in enumerate(vals):
        s += v
        inp.append({"k": i * 10, "amount": v})
        outp.append({"k": i * 10, "amount": v, "balance": 2 * s + 100})
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new_vals = [10, 20, -50, 7, 0, 1]
    new, exp, s = [], [], 0
    for i, v in enumerate(new_vals):
        s += v
        new.append({"k": 500 + i, "amount": v})
        exp.append({"k": 500 + i, "amount": v, "balance": 2 * s + 100})
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == approx_rows(exp)


def test_prefix_row_count(tmp_path, lang):
    ids = [17, 4, 99, 23, 8, 61]
    inp = [{"id": x, "v": "x%d" % x} for x in ids]
    outp = [dict(r, n=i + 1) for i, r in enumerate(inp)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = [{"id": 1000 - 3 * i, "v": "y%d" % i} for i in range(40)]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    exp = [dict(r, n=i + 1) for i, r in enumerate(new)]
    assert run_module(out, data, buffer=3, lang=lang) == exp
    check_resume(out, data, exp, lang, 2, [5, 11], tmp_path)


def test_prefix_count_of_predicate(tmp_path, lang):
    statuses = ["ok", "error", "ok", "ok", "error", "warn", "error", "ok"]
    inp, outp, c = [], [], 0
    for i, s in enumerate(statuses):
        c += s == "error"
        inp.append({"id": i, "status": s})
        outp.append({"id": i, "status": s, "errors": c})
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    pattern = ["warn", "error", "error", "ok", "ok", "ok", "error"]
    new, exp, c = [], [], 0
    for i in range(70):
        s = pattern[(i * 3) % len(pattern)]
        c += s == "error"
        new.append({"id": 100 + i, "status": s})
        exp.append({"id": 100 + i, "status": s, "errors": c})
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=4, lang=lang) == exp
    check_resume(out, data, exp, lang, 4, [9, 30], tmp_path)


# ---------------------------------------------------------------------------
# Sliding windows (jsonl) -- spec example 2
# ---------------------------------------------------------------------------

def _window(vals, w, fn):
    return [fn(vals[max(0, i - w + 1): i + 1]) for i in range(len(vals))]


def mean(xs):
    return sum(xs) / len(xs)


AVG_SCORES = [10, 20, 30, 40, 10, 70, 0, 50, 20]


@pytest.fixture
def avg3_module(tmp_path, lang):
    inp = [{"id": i + 1, "score": s} for i, s in enumerate(AVG_SCORES)]
    avgs = _window(AVG_SCORES, 3, mean)
    outp = [dict(r, avg3=a) for r, a in zip(inp, avgs)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    return generate(sample, tmp_path / "gen", lang=lang), lang


def _avg3_data(path, n):
    scores = [(i * 13) % 31 for i in range(n)]
    rows = [{"id": i + 1, "score": s} for i, s in enumerate(scores)]
    path.write_text(jsonl(rows), encoding="utf-8")
    return [dict(r, avg3=a) for r, a in zip(rows, _window(scores, 3, mean))]


def test_window_mean_reproduces_spec_example(tmp_path, avg3_module):
    out, lang = avg3_module
    data = tmp_path / "ex.jsonl"
    data.write_text(jsonl([{"id": 1, "score": 10}, {"id": 2, "score": 20},
                           {"id": 3, "score": 30}, {"id": 4, "score": 40}]),
                    encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == approx_rows([
        {"id": 1, "score": 10, "avg3": 10},
        {"id": 2, "score": 20, "avg3": 15},
        {"id": 3, "score": 30, "avg3": 20},
        {"id": 4, "score": 40, "avg3": 30},
    ])


@pytest.mark.parametrize("buffer", [1, 2, 64])
def test_window_mean_buffer_smaller_than_window(tmp_path, avg3_module, buffer):
    out, lang = avg3_module
    data = tmp_path / "d.jsonl"
    expected = _avg3_data(data, 150)
    assert run_module(out, data, buffer=buffer, lang=lang) == approx_rows(expected)


@pytest.mark.parametrize("cuts", [[1], [2], [5, 1, 40]])
def test_window_mean_resume(tmp_path, avg3_module, cuts):
    out, lang = avg3_module
    data = tmp_path / "d.jsonl"
    expected = _avg3_data(data, 100)
    cache = tmp_path / "cache"
    got = []
    for k in cuts:
        got += run_module(out, data, buffer=2, cache_dir=cache, limit=k, lang=lang)
    got += run_module(out, data, buffer=2, cache_dir=cache, lang=lang)
    assert got == approx_rows(expected)


def test_window_sum_larger_than_buffer_with_resume(tmp_path, lang):
    w = 5
    vals = [4, 8, 15, 16, 23, 42, 1, 2, 3, 7, 11, 0]
    inp = [{"seq": i, "x": v} for i, v in enumerate(vals)]
    outp = [dict(r, sum5=s) for r, s in zip(inp, _window(vals, w, sum))]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new_vals = [(i * 7) % 19 - 3 for i in range(90)]
    new = [{"seq": 1000 + i, "x": v} for i, v in enumerate(new_vals)]
    exp = [dict(r, sum5=s) for r, s in zip(new, _window(new_vals, w, sum))]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=2, lang=lang) == approx_rows(exp)
    check_resume(out, data, exp, lang, 2, [3, 4, 20], tmp_path)


def test_window_count_of_predicate(tmp_path, lang):
    w = 4
    flags = ["y", "n", "y", "y", "n", "n", "n", "y", "y", "n", "y"]
    inp = [{"i": i, "flag": f} for i, f in enumerate(flags)]
    counts = _window([f == "y" for f in flags], w, lambda xs: sum(xs))
    outp = [dict(r, recent_y=c) for r, c in zip(inp, counts)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new_flags = ["y" if (i * 5) % 7 < 3 else "n" for i in range(60)]
    new = [{"i": 200 + i, "flag": f} for i, f in enumerate(new_flags)]
    cnt = _window([f == "y" for f in new_flags], w, lambda xs: sum(xs))
    exp = [dict(r, recent_y=c) for r, c in zip(new, cnt)]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == exp
    check_resume(out, data, exp, lang, 3, [2, 13], tmp_path)


# ---------------------------------------------------------------------------
# State machines -- spec example 3
# ---------------------------------------------------------------------------

SEG_IN = "t\tlevel\n1\t0.1\n2\t0.2\n3\t1.5\n4\t1.6\n5\t0.3\n6\t0.4\n7\t0.2\n8\t1.7\n"
SEG_OUT = ("t\tlevel\tsegment_id\n1\t0.1\t1\n2\t0.2\t1\n3\t1.5\t2\n4\t1.6\t2\n"
           "5\t0.3\t3\n6\t0.4\t3\n7\t0.2\t3\n8\t1.7\t4\n")


def test_segment_id_threshold_crossing(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "tsv", SEG_IN, SEG_OUT)
    out = generate(sample, tmp_path / "gen", lang=lang)
    levels = ["0.3", "1.9", "2.0", "0.1", "1.5", "0.2", "0.4", "0.1", "1.6", "1.8"]
    seg, prev_hi, rows, exp = 1, None, [], []
    for i in range(80):
        lv = levels[(i * 3) % len(levels)]
        hi = float(lv) >= 1.0
        if prev_hi is not None and hi != prev_hi:
            seg += 1
        prev_hi = hi
        rows.append({"t": i + 1, "level": lv})
        exp.append({"t": str(i + 1), "level": lv, "segment_id": str(seg)})
    data = tmp_path / "n.tsv"
    data.write_text(csv_text(["t", "level"], rows, "\t"), encoding="utf-8")
    assert run_module(out, data, buffer=3, lang=lang) == exp
    check_resume(out, data, exp, lang, 2, [1, 6, 25], tmp_path)


def test_session_id_on_value_change(tmp_path, lang):
    users = ["a", "a", "b", "b", "b", "a", "c", "c", "a"]
    inp, outp, sid = [], [], 0
    for i, u in enumerate(users):
        if i == 0 or u != users[i - 1]:
            sid += 1
        inp.append({"ts": 100 + i, "user": u})
        outp.append({"ts": 100 + i, "user": u, "session_id": sid})
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    names = ["zed", "zed", "yan", "zed", "xia", "xia", "xia", "wes"]
    new, exp, sid = [], [], 0
    for i in range(64):
        u = names[i % len(names)]
        if i == 0 or u != new[-1]["user"]:
            sid += 1
        new.append({"ts": 5000 + i, "user": u})
        exp.append({"ts": 5000 + i, "user": u, "session_id": sid})
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=2, lang=lang) == exp
    check_resume(out, data, exp, lang, 1, [2, 3, 17], tmp_path)


def test_mode_label_switches_on_markers(tmp_path, lang):
    trans = {"start": "active", "stop": "idle"}

    def label(events):
        mode, res = "idle", []
        for e in events:
            mode = trans.get(e, mode)
            res.append(mode)
        return res

    events = ["tick", "tick", "start", "tick", "tick", "stop", "tick",
              "start", "stop", "tick"]
    inp = [{"n": i, "event": e} for i, e in enumerate(events)]
    outp = [dict(r, mode=m) for r, m in zip(inp, label(events))]
    sample = write_sample(tmp_path / "s", "json", json.dumps(inp), json.dumps(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    cycle = ["tick", "start", "tick", "tick", "tick", "start", "stop",
             "tick", "stop", "tick", "tick"]
    new_events = [cycle[(i * 4) % len(cycle)] for i in range(55)]
    new = [{"n": 300 + i, "event": e} for i, e in enumerate(new_events)]
    exp = [dict(r, mode=m) for r, m in zip(new, label(new_events))]
    data = tmp_path / "n.json"
    data.write_text(json.dumps(new), encoding="utf-8")
    assert run_module(out, data, buffer=2, lang=lang) == exp
    check_resume(out, data, exp, lang, 2, [3, 8, 19], tmp_path)


# ---------------------------------------------------------------------------
# Neighbor-based filtering -- spec example 4
# ---------------------------------------------------------------------------

def _drop_dup_and_predecessor(rows):
    out = []
    for i, r in enumerate(rows):
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        if r["status"] == "dup":
            continue
        if nxt is not None and nxt["status"] == "dup":
            continue
        out.append(r)
    return out


def test_drop_row_when_next_row_matches(tmp_path, lang):
    st = ["ok", "ok", "dup", "ok", "ok", "dup", "dup", "ok", "start", "ok", "dup", "ok"]
    inp = [{"i": i + 1, "status": s} for i, s in enumerate(st)]
    outp = _drop_dup_and_predecessor(inp)
    sample = write_sample(tmp_path / "s", "json", json.dumps(inp, indent=1),
                          json.dumps(outp, indent=1))
    out = generate(sample, tmp_path / "gen", lang=lang)
    pat = ["ok", "dup", "ok", "start", "ok", "ok", "dup", "dup", "ok"]
    new = [{"i": 100 + i, "status": pat[(i * 2) % len(pat)]} for i in range(90)]
    new.append({"i": 999, "status": "ok"})  # last row: no next row -> kept
    exp = _drop_dup_and_predecessor(new)
    data = tmp_path / "n.json"
    data.write_text(json.dumps(new), encoding="utf-8")
    for b in (1, 2, 50):
        assert run_module(out, data, buffer=b, lang=lang) == exp
    check_resume(out, data, exp, lang, 1, [1, 1, 4, 9], tmp_path)
    check_resume(out, data, exp, lang, 3, [2, 10], tmp_path, name="cache2")


def _runs_first(rows, key):
    return [r for i, r in enumerate(rows) if i == 0 or rows[i - 1][key] != r[key]]


def _runs_last(rows, key):
    return [r for i, r in enumerate(rows)
            if i == len(rows) - 1 or rows[i + 1][key] != r[key]]


KEYS = ["a", "a", "b", "c", "c", "c", "a", "d", "d", "e"]
NEW_KEYS = ["p", "p", "q", "p", "r", "r", "r", "s", "q", "q", "t"]


def _new_key_rows():
    return [{"id": 700 + i, "key": NEW_KEYS[(i * 2) % len(NEW_KEYS)] if i % 3 else
             NEW_KEYS[i % len(NEW_KEYS)]} for i in range(75)]


def test_keep_first_row_of_each_run(tmp_path, lang):
    inp = [{"id": i, "key": k} for i, k in enumerate(KEYS)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp),
                          jsonl(_runs_first(inp, "key")))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = _new_key_rows()
    exp = _runs_first(new, "key")
    assert len(exp) < len(new)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == exp
    check_resume(out, data, exp, lang, 2, [1, 5, 12], tmp_path)


def test_keep_last_row_of_each_run(tmp_path, lang):
    inp = [{"id": i, "key": k} for i, k in enumerate(KEYS)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp),
                          jsonl(_runs_last(inp, "key")))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new = _new_key_rows()
    exp = _runs_last(new, "key")
    assert len(exp) < len(new)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == exp
    check_resume(out, data, exp, lang, 2, [1, 5, 12], tmp_path)


# ---------------------------------------------------------------------------
# Combination with per-row transforms; determinism
# ---------------------------------------------------------------------------

def test_rename_drop_constant_with_cumulative(tmp_path, lang):
    vals = [5, 1, 8, 2, 6, 3]
    inp, outp, s = [], [], 0
    for i, v in enumerate(vals):
        s += v
        inp.append({"id": i + 1, "qty": v, "note": "n%d" % i})
        outp.append({"id": i + 1, "quantity": v, "total": s, "src": "feed"})
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    new, exp, s = [], [], 0
    for i in range(50):
        v = (i * 11) % 9
        s += v
        new.append({"id": 900 + i, "qty": v, "note": "z"})
        exp.append({"id": 900 + i, "quantity": v, "total": s, "src": "feed"})
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=3, lang=lang) == approx_rows(exp)
    check_resume(out, data, exp, lang, 3, [4, 21], tmp_path)


def test_stateful_generation_is_deterministic(tmp_path, lang):
    inp = [{"id": i + 1, "score": s} for i, s in enumerate(AVG_SCORES)]
    outp = [dict(r, avg3=a) for r, a in zip(inp, _window(AVG_SCORES, 3, mean))]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    a = generate(sample, tmp_path / "a", lang=lang)
    b = generate(sample, tmp_path / "b", lang=lang)
    ta, tb = _tree(a), _tree(b)
    assert ta and ta == tb
