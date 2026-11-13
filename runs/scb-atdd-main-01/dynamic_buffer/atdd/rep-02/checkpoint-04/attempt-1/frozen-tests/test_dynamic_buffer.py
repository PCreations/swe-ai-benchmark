import json
from pathlib import Path

import pytest

from conftest import approx_rows, generate, run_module, write_sample


def jsonl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def read_csv_rows(text, sep=","):
    lines = [l for l in text.splitlines() if l]
    header = lines[0].split(sep)
    return [dict(zip(header, l.split(sep))) for l in lines[1:]]


# ---------------------------------------------------------------------------
# Spec example (csv): filter + drop columns
# ---------------------------------------------------------------------------

EXAMPLE_IN = "id,name,age,active\n1,Alice,30,true\n2,Bob,19,false\n3,Carol,25,true\n"
EXAMPLE_OUT = "id,name\n1,Alice\n3,Carol\n"


def test_spec_example_python_package_layout(tmp_path):
    sample = write_sample(tmp_path / "sample1", "csv", EXAMPLE_IN, EXAMPLE_OUT)
    out = generate(sample, tmp_path / "gen")
    assert (out / "dyna" / "__init__.py").is_file()


def test_spec_example_reproduces_sample_output(tmp_path, lang):
    sample = write_sample(tmp_path / "sample1", "csv", EXAMPLE_IN, EXAMPLE_OUT)
    out = generate(sample, tmp_path / "gen", lang=lang)
    rows = run_module(out, sample / "input.csv", buffer=2, lang=lang)
    assert rows == [{"id": "1", "name": "Alice"}, {"id": "3", "name": "Carol"}]


FILTER_IN = """id,name,age,active
1,Alice,30,true
2,Bob,19,false
3,Carol,25,true
4,Dan,45,false
5,Eve,18,true
6,Frank,21,true
7,Grace,20,true
8,Heidi,60,true
9,Ivan,33,false
10,Judy,22,true
11,Ken,17,true
12,Leo,50,true
"""
FILTER_OUT = """id,name
1,Alice
3,Carol
6,Frank
8,Heidi
10,Judy
12,Leo
"""


def test_filter_and_drop_generalizes_to_new_file(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "csv", FILTER_IN, FILTER_OUT)
    out = generate(sample, tmp_path / "gen", lang=lang)
    data = tmp_path / "another.csv"
    data.write_text(
        "id,name,age,active\n"
        "100,Zed,40,true\n"
        "101,Yan,15,true\n"
        "102,Xia,70,false\n"
        "103,Wes,35,true\n"
        "104,Val,10,false\n"
        "105,Uma,28,true\n",
        encoding="utf-8",
    )
    rows = run_module(out, data, buffer=2, lang=lang)
    assert rows == [
        {"id": "100", "name": "Zed"},
        {"id": "103", "name": "Wes"},
        {"id": "105", "name": "Uma"},
    ]


def test_csv_header_only_yields_nothing(tmp_path):
    sample = write_sample(tmp_path / "s", "csv", FILTER_IN, FILTER_OUT)
    out = generate(sample, tmp_path / "gen")
    data = tmp_path / "empty.csv"
    data.write_text("id,name,age,active\n", encoding="utf-8")
    assert run_module(out, data, buffer=4) == []


# ---------------------------------------------------------------------------
# jsonl: rename, trim, lower/upper, constant column
# ---------------------------------------------------------------------------

STR_IN = [
    {"id": 1, "first": "  Alice ", "city": "PaRis", "code": "ab"},
    {"id": 2, "first": "Bob  ", "city": "LONDON", "code": "Cd"},
    {"id": 3, "first": "\tCarol", "city": "berlin", "code": "eF"},
    {"id": 4, "first": " Dan", "city": "Madrid", "code": "gh"},
]
STR_OUT = [
    {"id": 1, "first_name": "Alice", "city": "paris", "code": "AB", "source": "import"},
    {"id": 2, "first_name": "Bob", "city": "london", "code": "CD", "source": "import"},
    {"id": 3, "first_name": "Carol", "city": "berlin", "code": "EF", "source": "import"},
    {"id": 4, "first_name": "Dan", "city": "madrid", "code": "GH", "source": "import"},
]


def test_jsonl_string_transforms_rename_constant(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(STR_IN), jsonl(STR_OUT))
    out = generate(sample, tmp_path / "gen", lang=lang)
    assert run_module(out, sample / "input.jsonl", lang=lang) == STR_OUT

    data = tmp_path / "new.jsonl"
    data.write_text(jsonl([
        {"id": 10, "first": "   Mallory  ", "city": "ROME", "code": "xy"},
        {"id": 11, "first": "Niaj", "city": "Oslo", "code": "Zz"},
    ]), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == [
        {"id": 10, "first_name": "Mallory", "city": "rome", "code": "XY", "source": "import"},
        {"id": 11, "first_name": "Niaj", "city": "oslo", "code": "ZZ", "source": "import"},
    ]


# ---------------------------------------------------------------------------
# jsonl: linear numeric transform + copy column
# ---------------------------------------------------------------------------

LIN_IN = [{"id": i, "temp_c": c} for i, c in enumerate([0, 10, 25, 100, -40, 37])]
LIN_OUT = [
    {"id": r["id"], "id_copy": r["id"], "temp_f": 2 * r["temp_c"] + 32}
    for r in LIN_IN
]


def test_jsonl_linear_transform_and_copy(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(LIN_IN), jsonl(LIN_OUT))
    out = generate(sample, tmp_path / "gen", lang=lang)
    data = tmp_path / "new.jsonl"
    data.write_text(jsonl([{"id": 50, "temp_c": 5}, {"id": 51, "temp_c": -3.5},
                           {"id": 52, "temp_c": 1000}]), encoding="utf-8")
    rows = run_module(out, data, lang=lang)
    assert rows == approx_rows([
        {"id": 50, "id_copy": 50, "temp_f": 42},
        {"id": 51, "id_copy": 51, "temp_f": 25.0},
        {"id": 52, "id_copy": 52, "temp_f": 2032},
    ])


def test_jsonl_fractional_linear_transform(tmp_path):
    inp = [{"k": i, "x": x} for i, x in enumerate([1, 2, 4, 10, -6])]
    outp = [{"k": r["k"], "x": 0.5 * r["x"] - 1.25} for r in inp]
    sample = write_sample(tmp_path / "s", "jsonl", jsonl(inp), jsonl(outp))
    out = generate(sample, tmp_path / "gen")
    data = tmp_path / "new.jsonl"
    data.write_text(jsonl([{"k": 9, "x": 3}, {"k": 8, "x": 100}]), encoding="utf-8")
    assert run_module(out, data) == approx_rows(
        [{"k": 9, "x": 0.25}, {"k": 8, "x": 48.75}])


# ---------------------------------------------------------------------------
# tsv: prefix / suffix, drop
# ---------------------------------------------------------------------------

TSV_IN = "sku\tqty\tlabel\tnote\n" + "".join(
    f"{s}\t{q}\t{l}\tn{i}\n"
    for i, (s, q, l) in enumerate([("A1", "3", "red"), ("B22", "10", "blue"),
                                   ("C3", "7", "green"), ("D9", "1", "black")]))
TSV_OUT = "sku\tqty\tlabel\n" + "".join(
    f"SKU-{s}\t{q}\t{l}_v1\n"
    for s, q, l in [("A1", "3", "red"), ("B22", "10", "blue"),
                    ("C3", "7", "green"), ("D9", "1", "black")])


def test_tsv_prefix_suffix_and_drop(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "tsv", TSV_IN, TSV_OUT)
    out = generate(sample, tmp_path / "gen", lang=lang)
    assert run_module(out, sample / "input.tsv", lang=lang) == read_csv_rows(TSV_OUT, "\t")
    data = tmp_path / "new.tsv"
    data.write_text("sku\tqty\tlabel\tnote\nZ0\t5\twhite\tx\nQ77\t2\tpink\ty\n",
                    encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == [
        {"sku": "SKU-Z0", "qty": "5", "label": "white_v1"},
        {"sku": "SKU-Q77", "qty": "2", "label": "pink_v1"},
    ]


# ---------------------------------------------------------------------------
# json array: numeric filter, primitive types preserved
# ---------------------------------------------------------------------------

JSON_IN = [
    {"id": 1, "score": 75, "flag": True, "tag": "a"},
    {"id": 2, "score": 10, "flag": False, "tag": "b"},
    {"id": 3, "score": 50, "flag": None, "tag": "c"},
    {"id": 4, "score": 49, "flag": True, "tag": None},
    {"id": 5, "score": 100, "flag": False, "tag": "e"},
    {"id": 6, "score": 30, "flag": None, "tag": "f"},
    {"id": 7, "score": 88.5, "flag": True, "tag": "g"},
]
JSON_OUT = [r for r in JSON_IN if r["score"] >= 50]


def test_json_array_filter_preserves_types(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "json", json.dumps(JSON_IN, indent=2),
                          json.dumps(JSON_OUT, indent=2))
    out = generate(sample, tmp_path / "gen", lang=lang)
    assert run_module(out, sample / "input.json", lang=lang) == JSON_OUT
    new = [
        {"id": 20, "score": 20, "flag": True, "tag": "x"},
        {"id": 21, "score": 80, "flag": None, "tag": None},
        {"id": 22, "score": 95.25, "flag": False, "tag": "z"},
        {"id": 23, "score": 0, "flag": True, "tag": "w"},
    ]
    data = tmp_path / "new.json"
    data.write_text(json.dumps(new), encoding="utf-8")
    assert run_module(out, data, buffer=1, lang=lang) == [new[1], new[2]]


# ---------------------------------------------------------------------------
# csv: combining two columns, splitting a column
# ---------------------------------------------------------------------------

def test_csv_combine_two_columns(tmp_path):
    names = [("Alice", "Smith"), ("Bob", "Jones"), ("Carol", "King"), ("Dan", "Brown")]
    inp = "id,first,last\n" + "".join(f"{i},{f},{l}\n" for i, (f, l) in enumerate(names))
    outp = "id,full_name\n" + "".join(f"{i},{f} {l}\n" for i, (f, l) in enumerate(names))
    sample = write_sample(tmp_path / "s", "csv", inp, outp)
    out = generate(sample, tmp_path / "gen")
    data = tmp_path / "n.csv"
    data.write_text("id,first,last\n9,Eve,Adams\n8,Frank,Moore\n", encoding="utf-8")
    assert run_module(out, data) == [
        {"id": "9", "full_name": "Eve Adams"},
        {"id": "8", "full_name": "Frank Moore"},
    ]


def test_csv_split_column(tmp_path):
    names = [("Alice", "Smith"), ("Bob", "Jones"), ("Carol", "King"), ("Dan", "Brown")]
    inp = "id,full\n" + "".join(f"{i},{f} {l}\n" for i, (f, l) in enumerate(names))
    outp = "id,first,last\n" + "".join(f"{i},{f},{l}\n" for i, (f, l) in enumerate(names))
    sample = write_sample(tmp_path / "s", "csv", inp, outp)
    out = generate(sample, tmp_path / "gen")
    data = tmp_path / "n.csv"
    data.write_text("id,full\n9,Eve Adams\n8,Frank Moore\n", encoding="utf-8")
    assert run_module(out, data) == [
        {"id": "9", "first": "Eve", "last": "Adams"},
        {"id": "8", "first": "Frank", "last": "Moore"},
    ]


# ---------------------------------------------------------------------------
# Determinism of generation
# ---------------------------------------------------------------------------

def _tree(root):
    root = Path(root)
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def test_generation_is_byte_for_byte_deterministic(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "csv", FILTER_IN, FILTER_OUT)
    a = generate(sample, tmp_path / "a", lang=lang)
    b = generate(sample, tmp_path / "b", lang=lang)
    ta, tb = _tree(a), _tree(b)
    assert ta and ta == tb


# ---------------------------------------------------------------------------
# Streaming, caching and resuming
# ---------------------------------------------------------------------------

def _big_csv(path, n, offset=0):
    lines = ["id,name,age,active"]
    for i in range(offset, offset + n):
        age = 10 + (i * 7) % 60
        active = "false" if i % 5 == 0 else "true"
        lines.append(f"{i},n{i},{age},{active}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    expected = []
    for i in range(offset, offset + n):
        age = 10 + (i * 7) % 60
        if i % 5 != 0 and age >= 21:
            expected.append({"id": str(i), "name": f"n{i}"})
    return expected


@pytest.fixture
def filter_module(tmp_path, lang):
    sample = write_sample(tmp_path / "s", "csv", FILTER_IN, FILTER_OUT)
    return generate(sample, tmp_path / "gen", lang=lang), lang


def test_streaming_large_file_small_buffer(tmp_path, filter_module):
    out, lang = filter_module
    data = tmp_path / "big.csv"
    expected = _big_csv(data, 20000)
    assert run_module(out, data, buffer=8, lang=lang) == expected


def test_cache_dir_is_used_and_full_runs_are_stable(tmp_path, filter_module):
    out, lang = filter_module
    data = tmp_path / "data.csv"
    expected = _big_csv(data, 300)
    cache = tmp_path / "cache"
    first = run_module(out, data, buffer=4, cache_dir=cache, lang=lang)
    assert first == expected
    assert cache.is_dir() and any(p.is_file() for p in cache.rglob("*"))
    # Complete cache: same result
    assert run_module(out, data, buffer=4, cache_dir=cache, lang=lang) == expected
    # Empty cache: same result
    assert run_module(out, data, buffer=4, cache_dir=tmp_path / "fresh", lang=lang) == expected
    assert run_module(out, data, buffer=4, lang=lang) == expected


@pytest.mark.parametrize("k", [1, 3, 10, 57])
def test_resume_after_interruption(tmp_path, filter_module, k):
    out, lang = filter_module
    data = tmp_path / "data.csv"
    expected = _big_csv(data, 300)
    cache = tmp_path / "cache"
    part1 = run_module(out, data, buffer=4, cache_dir=cache, limit=k, lang=lang)
    assert part1 == expected[:k]
    part2 = run_module(out, data, buffer=4, cache_dir=cache, lang=lang)
    assert part1 + part2 == expected


def test_resume_multiple_interruptions(tmp_path, filter_module):
    out, lang = filter_module
    data = tmp_path / "data.csv"
    expected = _big_csv(data, 300)
    cache = tmp_path / "cache"
    got = []
    got += run_module(out, data, buffer=3, cache_dir=cache, limit=5, lang=lang)
    got += run_module(out, data, buffer=3, cache_dir=cache, limit=20, lang=lang)
    got += run_module(out, data, buffer=3, cache_dir=cache, lang=lang)
    assert got == expected


def test_cache_namespaced_per_input_path(tmp_path, filter_module):
    out, lang = filter_module
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    exp_a = _big_csv(a, 200)
    exp_b = _big_csv(b, 150, offset=1000)
    cache = tmp_path / "cache"
    pa = run_module(out, a, buffer=4, cache_dir=cache, limit=7, lang=lang)
    pb = run_module(out, b, buffer=4, cache_dir=cache, limit=11, lang=lang)
    assert pa == exp_a[:7]
    assert pb == exp_b[:11]
    pa2 = run_module(out, a, buffer=4, cache_dir=cache, lang=lang)
    pb2 = run_module(out, b, buffer=4, cache_dir=cache, lang=lang)
    assert pa + pa2 == exp_a
    assert pb + pb2 == exp_b
