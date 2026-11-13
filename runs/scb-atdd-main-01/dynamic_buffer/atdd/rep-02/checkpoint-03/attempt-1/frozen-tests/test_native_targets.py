"""Acceptance tests for checkpoint 3: C++ (--cpp) and Rust (--rust) targets.

Each generated module is compiled together with a small harness (see
native_helpers.py) that uses only the public API mandated by the spec and
prints the produced rows as JSON. Results must match the same semantics as
the Python/JavaScript targets, including buffer independence and resume via
cache_dir across separate processes."""
import json
import re
from pathlib import Path

import pytest

from conftest import write_sample
from native_helpers import (
    approx_rows, build_native, generate_lang, require_toolchain, run_generator,
)


def jsonl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def csv_text(header, rows, sep=","):
    return sep.join(header) + "\n" + "".join(
        sep.join(str(r[h]) for h in header) + "\n" for r in rows)


def _tree(root):
    root = Path(root)
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _crate_lib_name(text):
    """Library name of a Cargo manifest: [lib] name, else [package] name."""
    try:
        import tomllib
    except ImportError:  # Python < 3.11
        tomllib = None
    if tomllib is not None:
        manifest = tomllib.loads(text)
        lib = manifest.get("lib", {})
        return lib.get("name", manifest["package"]["name"].replace("-", "_"))
    sections, cur = {}, None
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.match(r"^\[([^\]]+)\]$", line)
        if m:
            cur = m.group(1).strip()
            continue
        m = re.match(r'^name\s*=\s*"([^"]*)"$', line)
        if m and cur is not None:
            sections.setdefault(cur, m.group(1))
    if "lib" in sections:
        return sections["lib"]
    return sections["package"].replace("-", "_")


@pytest.fixture(params=["cpp", "rust"])
def native(request):
    return request.param


EXAMPLE_IN = "id,name,age,active\n1,Alice,30,true\n2,Bob,19,false\n3,Carol,25,true\n"
EXAMPLE_OUT = "id,name\n1,Alice\n3,Carol\n"

CUM_IN = "t,value\n1,10\n2,20\n3,5\n4,15\n5,7\n6,3\n"
CUM_OUT = "t,value,cumulative\n1,10,10\n2,20,30\n3,5,35\n4,15,50\n5,7,57\n6,3,60\n"


# ---------------------------------------------------------------------------
# CLI / layout
# ---------------------------------------------------------------------------

def test_cpp_layout_files(tmp_path):
    sample = write_sample(tmp_path / "s", "csv", CUM_IN, CUM_OUT)
    out = generate_lang(sample, tmp_path / "gen", "dynacpp", "cpp")
    assert (out / "dynacpp" / "dynamic_preprocessor.h").is_file()
    assert (out / "dynacpp" / "dynamic_preprocessor.cpp").is_file()
    header = (out / "dynacpp" / "dynamic_preprocessor.h").read_text(encoding="utf-8")
    assert "namespace dynacpp" in header
    assert "DynamicPreprocessor" in header


def test_rust_layout_and_crate_name(tmp_path):
    sample = write_sample(tmp_path / "s", "csv", CUM_IN, CUM_OUT)
    out = generate_lang(sample, tmp_path / "gen", "dynars", "rust")
    crate = out / "dynars"
    assert (crate / "Cargo.toml").is_file()
    assert (crate / "src" / "lib.rs").is_file()
    assert _crate_lib_name((crate / "Cargo.toml").read_text(encoding="utf-8")) == "dynars"
    lib_rs = (crate / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "pub mod api" in lib_rs


@pytest.mark.parametrize("flags", [
    [], ["--cpp", "--rust"], ["--python", "--cpp"], ["--javascript", "--rust"],
])
def test_exactly_one_target_flag_required(tmp_path, flags):
    sample = write_sample(tmp_path / "s", "csv", EXAMPLE_IN, EXAMPLE_OUT)
    proc = run_generator("dyna", tmp_path / "gen", sample, flags)
    assert proc.returncode != 0


@pytest.mark.parametrize("lang", ["cpp", "rust"])
def test_native_generation_is_deterministic(tmp_path, lang):
    inp = [{"id": i + 1, "score": s} for i, s in enumerate([10, 20, 30, 40, 10, 70])]
    avgs = [sum(x["score"] for x in inp[max(0, i - 2): i + 1]) / len(inp[max(0, i - 2): i + 1])
            for i in range(len(inp))]
    outp = [dict(r, avg3=a) for r, a in zip(inp, avgs)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    a = generate_lang(sample, tmp_path / "a", "dyna", lang)
    b = generate_lang(sample, tmp_path / "b", "dyna", lang)
    ta, tb = _tree(a), _tree(b)
    assert ta and ta == tb


# ---------------------------------------------------------------------------
# Per-row transforms
# ---------------------------------------------------------------------------

def test_native_filter_and_drop_spec_example(tmp_path, native):
    sample = write_sample(tmp_path / "s", "csv", EXAMPLE_IN, EXAMPLE_OUT)
    mod = build_native(sample, tmp_path, native, module="dynacpp" if native == "cpp" else "dynars")
    assert mod.run(sample / "input.csv", buffer=2) == [
        {"id": "1", "name": "Alice"}, {"id": "3", "name": "Carol"}]
    empty = tmp_path / "empty.csv"
    empty.write_text("id,name,age,active\n", encoding="utf-8")
    assert mod.run(empty, buffer=4) == []


def test_native_filter_generalizes_to_new_file(tmp_path, native):
    from test_dynamic_buffer import FILTER_IN, FILTER_OUT
    sample = write_sample(tmp_path / "s", "csv", FILTER_IN, FILTER_OUT)
    mod = build_native(sample, tmp_path, native)
    data = tmp_path / "another.csv"
    data.write_text("id,name,age,active\n100,Zed,40,true\n101,Yan,15,true\n"
                    "102,Xia,70,false\n103,Wes,35,true\n104,Val,10,false\n"
                    "105,Uma,28,true\n", encoding="utf-8")
    assert mod.run(data, buffer=1) == [{"id": "100", "name": "Zed"},
                                       {"id": "103", "name": "Wes"},
                                       {"id": "105", "name": "Uma"}]


def test_native_string_and_linear_transforms(tmp_path, native):
    inp = [
        {"id": 1, "first": "  Alice ", "city": "PaRis", "price": 10},
        {"id": 2, "first": "Bob  ", "city": "LONDON", "price": 3},
        {"id": 3, "first": "\tCarol", "city": "berlin", "price": 7},
        {"id": 4, "first": " Dan", "city": "Madrid", "price": 0},
    ]
    outp = [{"id": r["id"], "first_name": r["first"].strip(), "city": r["city"].lower(),
             "price": r["price"], "total": r["price"] * 2 + 1} for r in inp]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, native)
    new = [{"id": 10, "first": " Émile ", "city": "ZüRICH", "price": 100},
           {"id": 11, "first": "x", "city": "Q", "price": -4}]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert mod.run(data, buffer=1) == [
        {"id": 10, "first_name": "Émile", "city": "zürich", "price": 100, "total": 201},
        {"id": 11, "first_name": "x", "city": "q", "price": -4, "total": -7},
    ]


JSON_IN = [
    {"id": 1, "score": 50, "flag": True, "tag": "a"},
    {"id": 2, "score": 10.5, "flag": False, "tag": "b"},
    {"id": 3, "score": 75, "flag": None, "tag": None},
    {"id": 4, "score": 49.9, "flag": True, "tag": "d"},
    {"id": 5, "score": 100, "flag": False, "tag": "e"},
    {"id": 6, "score": 30, "flag": None, "tag": "f"},
    {"id": 7, "score": 88.5, "flag": True, "tag": "g"},
]
JSON_OUT = [r for r in JSON_IN if r["score"] >= 50]


def test_native_json_preserves_value_types(tmp_path, native):
    sample = write_sample(tmp_path / "s", "json", json.dumps(JSON_IN, indent=2),
                          json.dumps(JSON_OUT, indent=2))
    mod = build_native(sample, tmp_path, native)
    got = mod.run(sample / "input.json")
    assert got == JSON_OUT
    # Ints stay ints, floats stay floats, bools/nulls/strings preserved.
    assert [type(r["score"]) for r in got] == [type(r["score"]) for r in JSON_OUT]
    assert [type(r["flag"]) for r in got] == [type(r["flag"]) for r in JSON_OUT]
    new = [
        {"id": 20, "score": 20, "flag": True, "tag": "x"},
        {"id": 21, "score": 80, "flag": None, "tag": None},
        {"id": 22, "score": 95.25, "flag": False, "tag": "say \"hi\"\\"},
        {"id": 23, "score": 0, "flag": True, "tag": "w"},
    ]
    data = tmp_path / "new.json"
    data.write_text(json.dumps(new), encoding="utf-8")
    assert mod.run(data, buffer=1) == [new[1], new[2]]


# ---------------------------------------------------------------------------
# Prefix / cumulative (csv)
# ---------------------------------------------------------------------------

def _cum_data(path, n):
    rows, total, expected = [], 0, []
    for i in range(n):
        v = (i * 37) % 23 - 5
        total += v
        rows.append({"t": i + 1, "value": v})
        expected.append({"t": str(i + 1), "value": str(v), "cumulative": str(total)})
    path.write_text(csv_text(["t", "value"], rows), encoding="utf-8")
    return expected


def test_native_cumulative_sum_buffer_and_resume(tmp_path, native):
    sample = write_sample(tmp_path / "s", "csv", CUM_IN, CUM_OUT)
    mod = build_native(sample, tmp_path, native)
    assert mod.run(sample / "input.csv", buffer=2) == [
        {"t": "1", "value": "10", "cumulative": "10"},
        {"t": "2", "value": "20", "cumulative": "30"},
        {"t": "3", "value": "5", "cumulative": "35"},
        {"t": "4", "value": "15", "cumulative": "50"},
        {"t": "5", "value": "7", "cumulative": "57"},
        {"t": "6", "value": "3", "cumulative": "60"},
    ]
    data = tmp_path / "big.csv"
    expected = _cum_data(data, 300)
    for buffer in (1, 3, 1000):
        assert mod.run(data, buffer=buffer) == expected
    assert mod.resume(data, 4, [5], tmp_path / "c1") == expected
    assert mod.resume(data, 3, [2, 50, 100], tmp_path / "c2") == expected
    # A complete cache re-run is stable.
    assert mod.run(data, buffer=4, cache_dir=tmp_path / "c3") == expected
    assert mod.run(data, buffer=4, cache_dir=tmp_path / "c3") == expected


def test_native_open_resets_state(tmp_path, native):
    sample = write_sample(tmp_path / "s", "csv", CUM_IN, CUM_OUT)
    mod = build_native(sample, tmp_path, native)
    data = tmp_path / "d.csv"
    expected = _cum_data(data, 40)
    first, second = mod.run(data, buffer=4, limit=7 if native == "cpp" else -1,
                            mode="reopen")
    assert first == expected[: len(first)]
    assert second == expected


# ---------------------------------------------------------------------------
# Sliding window (jsonl) -- spec example 2
# ---------------------------------------------------------------------------

def _window_mean(vals, w):
    out = []
    for i in range(len(vals)):
        xs = vals[max(0, i - w + 1): i + 1]
        out.append(sum(xs) / len(xs))
    return out


def test_native_window_mean_buffer_and_resume(tmp_path, native):
    scores = [10, 20, 30, 40, 10, 70, 0, 50, 20]
    inp = [{"id": i + 1, "score": s} for i, s in enumerate(scores)]
    outp = [dict(r, avg3=a) for r, a in zip(inp, _window_mean(scores, 3))]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, native, module="dynars")
    ex = tmp_path / "ex.jsonl"
    ex.write_text(jsonl([{"id": 1, "score": 10}, {"id": 2, "score": 20},
                         {"id": 3, "score": 30}, {"id": 4, "score": 40}]),
                  encoding="utf-8")
    assert mod.run(ex, buffer=1) == approx_rows([
        {"id": 1, "score": 10, "avg3": 10.0}, {"id": 2, "score": 20, "avg3": 15.0},
        {"id": 3, "score": 30, "avg3": 20.0}, {"id": 4, "score": 40, "avg3": 30.0}])
    big = [(i * 13) % 31 for i in range(200)]
    rows = [{"id": i + 1, "score": s} for i, s in enumerate(big)]
    data = tmp_path / "large.jsonl"
    data.write_text(jsonl(rows), encoding="utf-8")
    expected = approx_rows([dict(r, avg3=a) for r, a in zip(rows, _window_mean(big, 3))])
    for buffer in (1, 2, 64):
        assert mod.run(data, buffer=buffer) == expected
    assert mod.resume(data, 4, [1, 2, 37], tmp_path / "cache") == expected


def test_native_window_larger_than_buffer_resume(tmp_path, native):
    w = 5
    vals = [3, 1, 4, 1, 5, 9, 2, 6, 5, 3, 5, 8]
    sums = [sum(vals[max(0, i - w + 1): i + 1]) for i in range(len(vals))]
    inp = [{"i": i, "x": v} for i, v in enumerate(vals)]
    outp = [dict(r, s5=s) for r, s in zip(inp, sums)]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, native)
    nv = [(i * 7) % 11 for i in range(90)]
    rows = [{"i": 1000 + i, "x": v} for i, v in enumerate(nv)]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(rows), encoding="utf-8")
    exp = [dict(r, s5=sum(nv[max(0, i - w + 1): i + 1])) for i, r in enumerate(rows)]
    assert mod.run(data, buffer=2) == exp
    assert mod.resume(data, 2, [3, 4, 20], tmp_path / "cache") == exp


# ---------------------------------------------------------------------------
# State machines
# ---------------------------------------------------------------------------

def test_native_segment_ids_tsv(tmp_path, native):
    inp = "t\tlevel\n1\t0.1\n2\t0.2\n3\t1.5\n4\t1.6\n5\t0.3\n6\t0.4\n"
    outp = ("t\tlevel\tsegment_id\n1\t0.1\t1\n2\t0.2\t1\n3\t1.5\t2\n4\t1.6\t2\n"
            "5\t0.3\t3\n6\t0.4\t3\n")
    sample = write_sample(tmp_path / "s", "tsv", inp, outp)
    mod = build_native(sample, tmp_path, native)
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
    assert mod.run(data, buffer=3) == exp
    assert mod.resume(data, 1, [1, 6, 25], tmp_path / "cache") == exp


def test_native_mode_label_state_machine(tmp_path, native):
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
    mod = build_native(sample, tmp_path, native)
    pat = ["tick", "start", "tick", "tick", "stop", "stop", "tick", "start"]
    nev = [pat[(i * 5) % len(pat)] for i in range(60)]
    new = [{"n": 100 + i, "event": e} for i, e in enumerate(nev)]
    data = tmp_path / "n.json"
    data.write_text(json.dumps(new), encoding="utf-8")
    exp = [dict(r, mode=m) for r, m in zip(new, label(nev))]
    assert mod.run(data, buffer=2) == exp
    assert mod.resume(data, 3, [4, 11], tmp_path / "cache") == exp


# ---------------------------------------------------------------------------
# Neighbor-based filtering
# ---------------------------------------------------------------------------

def test_native_drop_first_row_of_each_group(tmp_path, native):
    keys = ["a", "a", "a", "b", "b", "c", "c", "c", "d", "a", "a"]
    inp = [{"id": i, "g": k} for i, k in enumerate(keys)]
    outp = [r for i, r in enumerate(inp) if i > 0 and keys[i - 1] == keys[i]]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, native)
    nk = ["x", "y", "y", "y", "x", "x", "z", "w", "w", "x"] * 4
    new = [{"id": 50 + i, "g": k} for i, k in enumerate(nk)]
    exp = [r for i, r in enumerate(new) if i > 0 and nk[i - 1] == nk[i]]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert mod.run(data, buffer=2) == exp
    assert mod.resume(data, 1, [1, 3, 4], tmp_path / "cache") == exp


def test_native_keep_last_row_of_each_run_lookahead(tmp_path, native):
    keys = ["a", "a", "b", "c", "c", "c", "a", "d", "d", "b"]
    inp = [{"id": i, "k": k} for i, k in enumerate(keys)]
    outp = [r for i, r in enumerate(inp) if i == len(keys) - 1 or keys[i + 1] != keys[i]]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, native)
    nk = ["p", "p", "p", "q", "r", "r", "p", "q", "q"] * 5
    new = [{"id": 900 + i, "k": k} for i, k in enumerate(nk)]
    exp = [r for i, r in enumerate(new) if i == len(nk) - 1 or nk[i + 1] != nk[i]]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    assert mod.run(data, buffer=1) == exp
    assert mod.resume(data, 1, [1, 2, 5], tmp_path / "cache") == exp


# ---------------------------------------------------------------------------
# Cross-target consistency
# ---------------------------------------------------------------------------

def test_native_matches_python_target_on_combined_pipeline(tmp_path, native):
    from conftest import generate, run_module
    vals = [5, 3, 8, 1, 9, 2, 7, 4]
    inp = [{"ID": i, "amount": v, "Name": " n%d " % i} for i, v in enumerate(vals)]
    outp, s = [], 0
    for i, v in enumerate(vals):
        s += v
        outp.append({"id": i, "amount": v, "name": "n%d" % i, "running": s})
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    mod = build_native(sample, tmp_path, native)
    py_out = generate(sample, tmp_path / "gen_py", lang="python")
    new = [{"ID": 70 + i, "amount": (i * 11) % 17, "Name": "  Row%d" % i}
           for i in range(50)]
    data = tmp_path / "n.jsonl"
    data.write_text(jsonl(new), encoding="utf-8")
    py_rows = run_module(py_out, data, buffer=3)
    assert len(py_rows) == 50
    assert mod.run(data, buffer=3) == py_rows
    assert mod.resume(data, 2, [9], tmp_path / "cache") == py_rows
