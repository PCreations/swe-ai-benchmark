"""QA round 1 (checkpoint 4): scenarios QA reported as failing.

* centered avg 5: centered +-2 average where the sample's value column is
  monotone (ids 1.., new data ids 101..).
* grouped centered avg: +-1 centered average per user_id (lookahead inside
  the partition, output in global input order).
* grouped sliding window: trailing avg3 per user with non-integral averages
  written at full precision in the sample.
* segment bounded window: per-session segments on a time gap; the sample's
  gaps are 1/2 (continue) and >= 7 (new segment); the new data (interleaved
  sessions) only uses gaps the sample disambiguates (<= 2 or >= 7).
"""
import pytest

from conftest import LANGS, NATIVE_LANGS, assert_rows_equal, generate, run, run_all, write_csv

ALL_LANGS = list(LANGS) + list(NATIVE_LANGS)


def fmt(x):
    return str(int(x)) if float(x).is_integer() else repr(float(x))


def grouped_window(keys, vals, left, right):
    pos = {}
    for i, k in enumerate(keys):
        pos.setdefault(k, []).append(i)
    res = [None] * len(keys)
    for ix in pos.values():
        for j, i in enumerate(ix):
            w = [vals[t] for t in ix[max(0, j - left): j + right + 1]]
            res[i] = fmt(sum(w) / len(w))
    return res


def setup(tmp_path, lang, header_in, out_col, s_rows, s_out, new_rows):
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", header_in, s_rows)
    write_csv(sample / "output.csv", header_in + [out_col], [r + [y] for r, y in zip(s_rows, s_out)])
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, header_in, new_rows)
    return out, data


def check(tmp_path, lang, out, data, expected):
    for buf in (1, 3, 1024):
        assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
    parts = run(lang, out, "dyna", [(str(data), k) for k in (1, 2, 3)] + [(str(data), -1)],
                buffer=2, cache_dir=tmp_path / "cache")
    assert_rows_equal([r for p in parts for r in p], expected)
    got = []
    for k in (2, 1, -1):
        (p,) = run(lang, out, "dyna", [(str(data), k)], buffer=1, cache_dir=tmp_path / "cache2")
        got += p
    assert_rows_equal(got, expected)


def as_dicts(header, rows):
    return [{h: str(v) for h, v in zip(header, r)} for r in rows]


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_centered_avg5_on_monotone_sample(tmp_path, lang):
    s_vals = [10, 20, 30, 40, 50, 60, 70, 80]
    n_vals = [5, 15, 25, 35, 45, 55, 70, 90]
    s_rows = [[i + 1, v] for i, v in enumerate(s_vals)]
    new_rows = [[101 + i, v] for i, v in enumerate(n_vals)]
    out, data = setup(tmp_path, lang, ["id", "value"], "avg5", s_rows,
                      grouped_window([0] * 8, s_vals, 2, 2), new_rows)
    exp = [r + [y] for r, y in zip(new_rows, grouped_window([0] * 8, n_vals, 2, 2))]
    check(tmp_path, lang, out, data, as_dicts(["id", "value", "avg5"], exp))


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_grouped_centered_avg3(tmp_path, lang):
    su = ["u1"] * 4 + ["u2"] * 4
    sv = [10, 20, 30, 40, 1, 2, 3, 4]
    nu = ["u1", "u1", "u1", "u2", "u1", "u2", "u3", "u2", "u1", "u3", "u2"]
    nv = [100, 200, 300, 10, 400, 20, 7, 60, 50, 8, 1]
    out, data = setup(tmp_path, lang, ["user_id", "value"], "centered_avg3",
                      [[u, v] for u, v in zip(su, sv)], grouped_window(su, sv, 1, 1),
                      [[u, v] for u, v in zip(nu, nv)])
    exp = [[u, v, y] for u, v, y in zip(nu, nv, grouped_window(nu, nv, 1, 1))]
    check(tmp_path, lang, out, data, as_dicts(["user_id", "value", "centered_avg3"], exp))


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_grouped_sliding_avg3_full_precision(tmp_path, lang):
    su = ["u1"] * 4 + ["u2"] * 4
    sv = [10, 20, 30, 45, 5, 15, 25, 40]
    nu = ["u1", "u2", "u1", "u3", "u2", "u1", "u3", "u1", "u2"]
    nv = [10, 7, 20, 100, 8, 30, 50, 41, 12]
    out, data = setup(tmp_path, lang, ["user_id", "score"], "avg3",
                      [[u, v] for u, v in zip(su, sv)], grouped_window(su, sv, 2, 0),
                      [[u, v] for u, v in zip(nu, nv)])
    exp = [[u, v, y] for u, v, y in zip(nu, nv, grouped_window(nu, nv, 2, 0))]
    assert "30.333333333333332" in [r[2] for r in exp]
    check(tmp_path, lang, out, data, as_dicts(["user_id", "score", "avg3"], exp))


def segments(events):
    st, res = {}, []
    for s, t, v in events:
        x = st.get(s)
        if x is None:
            x = st[s] = {"t": t, "seg": 1, "sum": 0}
        elif t - x["t"] >= 5:
            x.update(seg=x["seg"] + 1, sum=0)
        x["t"] = t
        x["sum"] += v
        res.append([s, t, v, x["seg"], x["sum"]])
    return res


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_segment_bounded_running_sum_gap_threshold(tmp_path, lang):
    sample = [("s1", 1, 100), ("s1", 3, 200), ("s1", 10, 50), ("s1", 12, 25), ("s1", 13, 5),
              ("s2", 1, 7), ("s2", 2, 8), ("s2", 20, 9), ("s2", 22, 1)]
    new = [("s1", 1, 100), ("s2", 2, 10), ("s1", 3, 200), ("s1", 10, 1), ("s2", 9, 20),
           ("s1", 20, 30), ("s2", 11, 5), ("s1", 21, 40), ("s2", 12, 6), ("s2", 40, 9)]
    s_out = segments(sample)
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    hdr = ["session", "t", "value"]
    write_csv(sample_dir / "input.csv", hdr, [list(e) for e in sample])
    write_csv(sample_dir / "output.csv", hdr + ["segment_id", "seg_sum"], s_out)
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample_dir, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, hdr, [list(e) for e in new])
    check(tmp_path, lang, out, data, as_dicts(hdr + ["segment_id", "seg_sum"], segments(new)))
