"""QA round 3 (checkpoint 4) reproductions.

* segment bounded window: spec Example 4 shape. ``seg_avg`` / ``seg_sum`` is
  the aggregate over the *whole* current segment (every row of a segment
  carries the same value, e.g. 15 for both rows of s1's first segment in the
  spec), so rows must be held until their segment closes (next row of the
  same session starts a new segment, or end of input). Segments are per
  session and start when ``t`` jumps by >= 5 (the sample's continuation gaps
  are <= 4 and break gaps are >= 8, new data stays within those ranges).
"""
import pytest

from conftest import LANGS, NATIVE_LANGS, assert_rows_equal, generate, run, run_all, write_csv, write_json

ALL_LANGS = list(LANGS) + list(NATIVE_LANGS)


def fmt(x):
    return str(int(x)) if float(x).is_integer() else repr(float(x))


def seg_totals(events, agg):
    st, res, acc = {}, [], {}
    for s, t, v in events:
        x = st.get(s)
        if x is None:
            x = st[s] = {"t": t, "seg": 1}
        elif t - x["t"] >= 5:
            x["seg"] += 1
        x["t"] = t
        acc.setdefault((s, x["seg"]), []).append(v)
        res.append([s, t, v, x["seg"]])
    return [r + [agg(acc[(r[0], r[3])])] for r in res]


def check(tmp_path, lang, out, data, expected):
    for buf in (1, 3, 1024):
        assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
    parts = run(lang, out, "dyna", [(str(data), k) for k in (1, 2, 3)] + [(str(data), -1)],
                buffer=2, cache_dir=tmp_path / "cache")
    assert_rows_equal([r for p in parts for r in p], expected)


SAMPLE = [("s1", 1, 100), ("s1", 3, 200), ("s1", 11, 50), ("s1", 12, 25), ("s1", 13, 5),
          ("s2", 1, 7), ("s2", 2, 8), ("s2", 20, 9), ("s2", 22, 1)]
NEW = [("s1", 1, 100), ("s2", 2, 10), ("s1", 3, 200), ("s1", 4, 1), ("s2", 12, 20),
       ("s1", 20, 30), ("s2", 13, 5), ("s1", 21, 40), ("s2", 14, 6), ("s2", 40, 9)]


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_whole_segment_sum_csv(tmp_path, lang):
    hdr = ["session", "t", "value"]
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    write_csv(sample_dir / "input.csv", hdr, [list(e) for e in SAMPLE])
    write_csv(sample_dir / "output.csv", hdr + ["segment_id", "seg_sum"], seg_totals(SAMPLE, sum))
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample_dir, out, lang)
    data = tmp_path / "new.csv"
    write_csv(data, hdr, [list(e) for e in NEW])
    expected = [{h: str(v) for h, v in zip(hdr + ["segment_id", "seg_sum"], r)}
                for r in seg_totals(NEW, sum)]
    assert expected[0]["seg_sum"] == "301"
    check(tmp_path, lang, out, data, expected)


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_spec_example4_whole_segment_avg_json(tmp_path, lang):
    hdr = ["session", "t", "value"]
    ex_in = [("s1", 1, 10), ("s1", 2, 20), ("s1", 10, 0), ("s1", 11, 30), ("s2", 1, 5), ("s2", 5, 15)]
    avg = lambda xs: sum(xs) / len(xs)
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    write_json(sample_dir / "input.json", [dict(zip(hdr, e)) for e in ex_in])
    write_json(sample_dir / "output.json",
               [dict(zip(hdr + ["segment_id", "seg_avg"], r[:4] + [int(r[4])]))
                for r in seg_totals(ex_in, avg)])
    out = tmp_path / "gen"
    out.mkdir()
    generate("dyna", sample_dir, out, lang)
    new = [("s1", 1, 10), ("s2", 1, 4), ("s1", 2, 20), ("s1", 3, 60), ("s2", 4, 8),
           ("s1", 12, 1), ("s2", 30, 2), ("s1", 13, 3), ("s2", 31, 4)]
    data = tmp_path / "new.json"
    write_json(data, [dict(zip(hdr, e)) for e in new])
    expected = [dict(zip(hdr + ["segment_id", "seg_avg"], r)) for r in seg_totals(new, avg)]
    assert expected[0]["seg_avg"] == 30
    check(tmp_path, lang, out, data, expected)
