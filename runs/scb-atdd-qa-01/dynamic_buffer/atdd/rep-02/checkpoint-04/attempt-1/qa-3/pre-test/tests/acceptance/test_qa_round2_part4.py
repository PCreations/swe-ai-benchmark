"""QA round 2 (checkpoint 4) reproductions.

* grouped sliding window: spec Example 2 shape, where each user has exactly 3
  sample rows. A 3-row window and an expanding average agree on that sample,
  and the column name ("avg3") identifies the 3-row window. New data has more
  than 3 rows per user, so the two readings differ.
* segment bounded window: per-session segments on a time gap. The sample's
  continuation gaps are <= 2 and its break gaps are >= 7. The spec's rule
  is "t jumps by >= 5". New data uses gaps 3/4 (same segment) and 5/6/9
  (new segment).
* cache resume state machine: the input file is rewritten with identical
  content between partial runs (as a harness that copies or regenerates the
  data file does). Resuming must continue from the cached position.
"""
import pytest

from conftest import LANGS, NATIVE_LANGS, assert_rows_equal, generate, run, run_all, write_csv

ALL_LANGS = list(LANGS) + list(NATIVE_LANGS)


def fmt(x):
    return str(int(x)) if float(x).is_integer() else repr(float(x))


def trailing_avg(keys, vals, w):
    hist, res = {}, []
    for k, v in zip(keys, vals):
        h = hist.setdefault(k, [])
        h.append(v)
        win = h[-w:]
        res.append(fmt(sum(win) / len(win)))
    return res


def check(tmp_path, lang, out, data, expected):
    for buf in (1, 3, 1024):
        assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
    parts = run(lang, out, "dyna", [(str(data), k) for k in (1, 2, 3)] + [(str(data), -1)],
                buffer=2, cache_dir=tmp_path / "cache")
    assert_rows_equal([r for p in parts for r in p], expected)


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_grouped_avg3_from_three_rows_per_user(tmp_path, lang):
    su = ["u1", "u1", "u1", "u2", "u2", "u2"]
    sv = [10, 20, 30, 5, 15, 25]
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", ["user_id", "score"], list(zip(su, sv)))
    write_csv(sample / "output.csv", ["user_id", "score", "avg3"],
              [(u, v, a) for u, v, a in zip(su, sv, trailing_avg(su, sv, 3))])
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    nu = ["u1", "u1", "u1", "u2", "u1", "u2", "u2", "u2", "u3", "u1"]
    nv = [10, 20, 30, 1, 40, 2, 4, 8, 7, 100]
    data = tmp_path / "new.csv"
    write_csv(data, ["user_id", "score"], list(zip(nu, nv)))
    expected = [{"user_id": u, "score": str(v), "avg3": a} for u, v, a in zip(nu, nv, trailing_avg(nu, nv, 3))]
    assert expected[4]["avg3"] == "30"  # 4th u1 row: window (20,30,40), not cumulative 25
    check(tmp_path, lang, out, data, expected)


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
def test_segment_running_sum_gap_threshold_five(tmp_path, lang):
    sample = [("s1", 1, 100), ("s1", 3, 200), ("s1", 10, 50), ("s1", 12, 25), ("s1", 13, 5),
              ("s2", 1, 7), ("s2", 2, 8), ("s2", 20, 9), ("s2", 22, 1)]
    new = [("s1", 1, 100), ("s1", 3, 200), ("s2", 2, 10), ("s1", 7, 1), ("s1", 12, 30),
           ("s2", 5, 20), ("s2", 11, 5), ("s1", 16, 40), ("s2", 15, 6), ("s2", 24, 9)]
    hdr = ["session", "t", "value"]
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    write_csv(sample_dir / "input.csv", hdr, [list(e) for e in sample])
    write_csv(sample_dir / "output.csv", hdr + ["segment_id", "seg_sum"], segments(sample))
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample_dir, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, hdr, [list(e) for e in new])
    expected = [{h: str(v) for h, v in zip(hdr + ["segment_id", "seg_sum"], r)} for r in segments(new)]
    check(tmp_path, lang, out, data, expected)


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_resume_after_input_file_rewritten_with_same_content(tmp_path, lang):
    def build(n):
        return [[f"X{i + 1}", i + 1, i // 4 + 1] for i in range(n)]
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "input.csv", ["data", "id"], [r[:2] for r in build(16)])
    write_csv(sample / "output.csv", ["data", "id", "segment"], build(16))
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample, out, lang)
    rows = build(30)
    expected = [{"data": d, "id": str(i), "segment": str(s)} for d, i, s in rows]
    data = tmp_path / "data.csv"
    cache = tmp_path / "cache"
    got = []
    for k in (5, 3, 9, -1):
        write_csv(data, ["data", "id"], [r[:2] for r in rows])  # identical content, new mtime
        (p,) = run(lang, out, "dyna", [(str(data), k)], buffer=2, cache_dir=cache)
        got += p
    assert_rows_equal(got, expected)
