"""Extra checkpoint-2 tests: the spec's literal examples, group-boundary
filters, stateful columns combined with per-row filters, and generator speed
on larger samples."""
import json
import time

from conftest import approx_rows, generate, run_module, write_sample


def jsonl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def resume_all(out, data, lang, buffer, cuts, cache):
    got = []
    for k in cuts:
        got += run_module(out, data, buffer=buffer, cache_dir=cache, limit=k, lang=lang)
    got += run_module(out, data, buffer=buffer, cache_dir=cache, lang=lang)
    return got


def test_spec_example_3_segment_ids(tmp_path, lang):
    inp = "t\tlevel\n1\t0.1\n2\t0.2\n3\t1.5\n4\t1.6\n5\t0.3\n6\t0.4\n"
    outp = ("t\tlevel\tsegment_id\n1\t0.1\t1\n2\t0.2\t1\n3\t1.5\t2\n4\t1.6\t2\n"
            "5\t0.3\t3\n6\t0.4\t3\n")
    sample = write_sample(tmp_path / "s", "tsv", inp, outp)
    out = generate(sample, tmp_path / "gen", lang=lang)
    data = tmp_path / "n.tsv"
    data.write_text("t\tlevel\n1\t2.0\n2\t0.1\n3\t0.2\n4\t1.9\n5\t1.8\n",
                    encoding="utf-8")
    exp = [{"t": "1", "level": "2.0", "segment_id": "1"},
           {"t": "2", "level": "0.1", "segment_id": "2"},
           {"t": "3", "level": "0.2", "segment_id": "2"},
           {"t": "4", "level": "1.9", "segment_id": "3"},
           {"t": "5", "level": "1.8", "segment_id": "3"}]
    assert run_module(out, data, buffer=1, lang=lang) == exp
    assert resume_all(out, data, lang, 1, [1, 2], tmp_path / "c") == exp


def test_spec_example_4_drop_duplicates(tmp_path, lang):
    inp = [{"i": 1, "status": "start"}, {"i": 2, "status": "ok"},
           {"i": 3, "status": "duplicate"}, {"i": 4, "status": "ok"},
           {"i": 5, "status": "duplicate"}]
    outp = [inp[0], inp[1], inp[3]]
    sample = write_sample(tmp_path / "s", "json", json.dumps(inp), json.dumps(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    assert run_module(out, tmp_path / "s" / "input.json", buffer=1, lang=lang) == outp


def test_drop_first_row_of_each_group(tmp_path, lang):
    keys = ["a", "a", "a", "b", "b", "c", "c", "c", "d", "a", "a"]
    inp = [{"id": i, "g": k} for i, k in enumerate(keys)]
    outp = [r for i, r in enumerate(inp) if i > 0 and keys[i - 1] == keys[i]]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    nk = ["x", "y", "y", "y", "x", "x", "z", "w", "w", "x"] * 4
    new = [{"id": 50 + i, "g": k} for i, k in enumerate(nk)]
    exp = [r for i, r in enumerate(new) if i > 0 and nk[i - 1] == nk[i]]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=2, lang=lang) == exp
    assert resume_all(out, data, lang, 1, [1, 3, 4], tmp_path / "c") == exp


def test_window_mean_with_per_row_filter_and_rename(tmp_path, lang):
    # avg over the last 2 *input* rows; rows with kind == "skip" are dropped
    kinds = ["a", "skip", "a", "b", "skip", "a", "b", "b", "skip", "a"]
    vals = [4, 8, 6, 2, 10, 0, 6, 8, 2, 4]

    def build(ks, vs, base):
        inp, outp = [], []
        for i, (k, v) in enumerate(zip(ks, vs)):
            inp.append({"n": base + i, "kind": k, "v": v})
            win = vs[max(0, i - 1): i + 1]
            if k != "skip":
                outp.append({"n": base + i, "value": v,
                             "avg2": sum(win) / len(win)})
        return inp, outp

    inp, outp = build(kinds, vals, 0)
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    nk = [["a", "b", "skip"][(i * 5) % 3] for i in range(45)]
    nv = [(i * 7) % 11 for i in range(45)]
    new, exp = build(nk, nv, 100)
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == approx_rows(exp)
    assert resume_all(out, data, lang, 2, [2, 7], tmp_path / "c") == approx_rows(exp)


def test_generator_fast_on_wide_sample(tmp_path, lang):
    inp, outp = [], []
    for i in range(60):
        r = {"a": (i * 7) % 13, "b": "k%d" % (i % 5), "c": (i * 3) % 17,
             "d": "v%d" % ((i * 11) % 9)}
        inp.append(r)
        outp.append(dict(r, junk="z%d" % ((i * i * 31) % 97)))
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    t0 = time.time()
    generate(sample, tmp_path / "gen", lang=lang)
    assert time.time() - t0 < 30
