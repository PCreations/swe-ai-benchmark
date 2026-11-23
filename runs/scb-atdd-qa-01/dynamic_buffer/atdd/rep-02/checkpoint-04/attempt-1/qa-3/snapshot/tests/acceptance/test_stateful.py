"""Checkpoint 2: stateful / neighborhood-dependent transforms.

Each test generates a module from a sample in samples/st_*, then checks:
  * the sample input reproduces the sample output,
  * the inferred rule generalizes to a longer, unseen file,
  * the output is independent of `buffer` (including buffer smaller than the window),
  * resuming with cache_dir (in one process and across processes) yields exactly
    the full single-pass output, even when state spans buffer/process boundaries.
"""
import os

import pytest

from conftest import (LANGS, SAMPLES, assert_rows_equal, generate, read_sample_output,
                      run, run_all, write_csv, write_json, write_jsonl)


@pytest.fixture
def gen(tmp_path):
    out = tmp_path / "gen"
    out.mkdir()

    def _gen(sample, lang, module="dyna"):
        generate(module, sample, out, lang)
        return out
    return _gen


def check_streaming(lang, out, data, expected, tmp_path):
    """Full runs with various buffers and multiple resume patterns must all equal `expected`."""
    path = str(data)
    for buf in (1, 2, 1000):
        assert_rows_equal(run_all(lang, out, "dyna", path, buffer=buf), expected)

    # Many resumes inside one process, small chunk sizes first (stops right
    # after rows whose emission depends on lookahead / carried state).
    cache = tmp_path / "cache_inproc"
    cache.mkdir()
    sizes = [1, 1, 1, 2, 1, 3, 5, 1, 7, 13, 2, 21]
    parts = run(lang, out, "dyna", [(path, k) for k in sizes] + [(path, -1)], buffer=3, cache_dir=cache)
    got = [r for p in parts for r in p]
    assert_rows_equal(got, expected)
    for p, k in zip(parts, sizes):
        assert len(p) == k

    # Resumes across separate processes, buffer=1.
    cache2 = tmp_path / "cache_proc"
    cache2.mkdir()
    got = []
    for k in (4, 1, 9, -1):
        (p,) = run(lang, out, "dyna", [(path, k)], buffer=1, cache_dir=cache2)
        got += p
    assert_rows_equal(got, expected)


# ---------------------------------------------------------------- sample reproduction

@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("sample,ext", [
    ("st_cumsum_csv", "csv"),
    ("st_avg3_jsonl", "jsonl"),
    ("st_segment_tsv", "tsv"),
    ("st_mode_jsonl", "jsonl"),
    ("st_next_drop_json", "json"),
    ("st_dedupe_csv", "csv"),
    ("st_window_sum_csv", "csv"),
    ("st_count_jsonl", "jsonl"),
    ("st_balance_jsonl", "jsonl"),
])
def test_stateful_sample_reproduces_output(gen, lang, sample, ext):
    out = gen(sample, lang)
    path = str(SAMPLES / sample / f"input.{ext}")
    expected = read_sample_output(sample)
    for buf in (1, 2, 64):
        assert_rows_equal(run_all(lang, out, "dyna", path, buffer=buf), expected)


# ---------------------------------------------------------------- prefix transforms

@pytest.mark.parametrize("lang", LANGS)
def test_cumulative_sum_generalizes_and_resumes(gen, tmp_path, lang):
    out = gen("st_cumsum_csv", lang)
    vals = [(i * 37) % 23 + 1 for i in range(150)]
    data = tmp_path / "data.csv"
    write_csv(data, ["t", "value"], [[i + 1, v] for i, v in enumerate(vals)])
    expected, s = [], 0
    for i, v in enumerate(vals):
        s += v
        expected.append({"t": str(i + 1), "value": str(v), "cumulative": str(s)})
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_prefix_sum_with_offset_generalizes_and_resumes(gen, tmp_path, lang):
    out = gen("st_balance_jsonl", lang)
    vals = [((i * 13) % 17) - 8 for i in range(120)]
    data = tmp_path / "data.jsonl"
    src = [{"tx": f"x{i}", "amount": v} for i, v in enumerate(vals)]
    write_jsonl(data, src)
    expected, s = [], 0
    for r in src:
        s += r["amount"]
        expected.append({"tx": r["tx"], "amount": r["amount"], "balance": 100 + s})
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_prefix_counts_generalize_and_resume(gen, tmp_path, lang):
    out = gen("st_count_jsonl", lang)
    levels = ["info", "error", "warn"]
    src = [{"id": 1000 + i * 3, "level": levels[(i * i + i // 3) % 3]} for i in range(130)]
    data = tmp_path / "data.jsonl"
    write_jsonl(data, src)
    expected, errs = [], 0
    for i, r in enumerate(src):
        errs += r["level"] == "error"
        expected.append({"id": r["id"], "level": r["level"], "row_no": i + 1, "errors": errs})
    check_streaming(lang, out, data, expected, tmp_path)


# ---------------------------------------------------------------- sliding windows

@pytest.mark.parametrize("lang", LANGS)
def test_sliding_average_generalizes_and_resumes(gen, tmp_path, lang):
    out = gen("st_avg3_jsonl", lang)
    src = [{"id": i + 1, "score": (i * 29) % 50} for i in range(140)]
    data = tmp_path / "data.jsonl"
    write_jsonl(data, src)
    expected = []
    for i, r in enumerate(src):
        win = [x["score"] for x in src[max(0, i - 2): i + 1]]
        expected.append({"id": r["id"], "score": r["score"], "avg3": sum(win) / len(win)})
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_window_sum_larger_than_buffer_with_per_row_transform(gen, tmp_path, lang):
    out = gen("st_window_sum_csv", lang)
    xs = [(i * 7) % 11 + 1 for i in range(160)]
    data = tmp_path / "data.csv"
    write_csv(data, ["t", "x"], [[i + 1, x] for i, x in enumerate(xs)])
    expected = []
    for i, x in enumerate(xs):
        expected.append({"t": str(i + 1), "x": str(x), "x2": str(2 * x),
                         "sum5": str(sum(xs[max(0, i - 4): i + 1]))})
    check_streaming(lang, out, data, expected, tmp_path)


# ---------------------------------------------------------------- state machines

@pytest.mark.parametrize("lang", LANGS)
def test_segment_id_on_threshold_crossings(gen, tmp_path, lang):
    out = gen("st_segment_tsv", lang)
    lows, highs = ["0.05", "0.1", "0.25", "0.4", "0"], ["1.5", "2", "3.75", "9.9"]
    levels, high = [], False
    for i in range(170):
        levels.append((highs if high else lows)[i % (4 if high else 5)])
        if (i * 7) % 5 == 0:
            high = not high
    data = tmp_path / "data.tsv"
    write_csv(data, ["t", "level"], [[i + 1, lv] for i, lv in enumerate(levels)], delimiter="\t")
    expected, seg, prev = [], 1, None
    for i, lv in enumerate(levels):
        is_high = float(lv) >= 1.0
        if prev is not None and is_high != prev:
            seg += 1
        prev = is_high
        expected.append({"t": str(i + 1), "level": lv, "segment_id": str(seg)})
    assert int(expected[-1]["segment_id"]) > 10  # many transitions exercised
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_mode_state_machine_on_markers(gen, tmp_path, lang):
    out = gen("st_mode_jsonl", lang)
    events = ["none", "start", "none", "stop", "stop", "none", "start", "start", "none", "none", "stop"]
    src = [{"t": i + 1, "event": events[(i * 3 + i // 4) % len(events)]} for i in range(150)]
    src[0]["event"] = "none"
    data = tmp_path / "data.jsonl"
    write_jsonl(data, src)
    expected, mode = [], "idle"
    for r in src:
        if r["event"] == "start":
            mode = "active"
        elif r["event"] == "stop":
            mode = "idle"
        expected.append({"t": r["t"], "event": r["event"], "mode": mode})
    check_streaming(lang, out, data, expected, tmp_path)


# ---------------------------------------------------------------- neighbor filtering

@pytest.mark.parametrize("lang", LANGS)
def test_drop_row_when_next_row_matches(gen, tmp_path, lang):
    out = gen("st_next_drop_json", lang)
    statuses = ["ok", "fail", "retry", "ok", "ok", "retry", "fail", "fail", "ok", "retry", "retry"]
    src = [{"i": i + 1, "status": statuses[(i * 5 + i // 7) % len(statuses)]} for i in range(160)]
    src[-1]["status"] = "fail"   # last row: no next row -> kept
    src[-2]["status"] = "ok"
    data = tmp_path / "data.json"
    write_json(data, src)
    expected = [r for k, r in enumerate(src)
                if not (k + 1 < len(src) and src[k + 1]["status"] == "retry")]
    assert expected[-1] == {"i": 160, "status": "fail"}
    assert len(expected) < len(src)
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_drop_consecutive_duplicates_keeps_first_of_run(gen, tmp_path, lang):
    out = gen("st_dedupe_csv", lang)
    readings = [((i // ((i % 3) + 1)) * 3) % 7 for i in range(180)]
    data = tmp_path / "data.csv"
    write_csv(data, ["t", "reading"], [[i + 1, r] for i, r in enumerate(readings)])
    expected = [{"t": str(i + 1), "reading": str(r)} for i, r in enumerate(readings)
                if i == 0 or readings[i - 1] != r]
    assert 10 < len(expected) < len(readings)
    check_streaming(lang, out, data, expected, tmp_path)


@pytest.mark.parametrize("lang", LANGS)
def test_next_row_filter_last_row_and_tiny_files(gen, tmp_path, lang):
    out = gen("st_next_drop_json", lang)
    cases = [
        ([], []),
        ([{"i": 1, "status": "fail"}], [{"i": 1, "status": "fail"}]),
        ([{"i": 1, "status": "fail"}, {"i": 2, "status": "retry"}], [{"i": 2, "status": "retry"}]),
        ([{"i": 1, "status": "ok"}, {"i": 2, "status": "ok"}],
         [{"i": 1, "status": "ok"}, {"i": 2, "status": "ok"}]),
    ]
    for n, (src, expected) in enumerate(cases):
        data = tmp_path / f"tiny{n}.json"
        write_json(data, src)
        for buf in (1, 4):
            assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=buf), expected)
        cache = tmp_path / f"c{n}"
        cache.mkdir()
        # One row per run until every output row is consumed, then a final
        # run that drains the rest (per spec, runs stop once all rows are consumed;
        # a run after an exhausted pass starts over, as in checkpoint 1).
        ops = [(str(data), 1)] * len(expected) + [(str(data), -1)]
        parts = run(lang, out, "dyna", ops, buffer=1, cache_dir=cache)
        assert_rows_equal([r for p in parts for r in p], expected)


# ---------------------------------------------------------------- determinism

@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("sample", ["st_avg3_jsonl", "st_segment_tsv", "st_next_drop_json"])
def test_stateful_generator_output_is_byte_identical(tmp_path, lang, sample):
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
