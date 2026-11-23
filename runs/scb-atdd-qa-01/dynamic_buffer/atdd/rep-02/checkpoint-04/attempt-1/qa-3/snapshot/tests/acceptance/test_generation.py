import json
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


# ---------------------------------------------------------------- samples reproduce

@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("sample,ext", [
    ("example_csv", "csv"),
    ("filter_csv", "csv"),
    ("transforms_jsonl", "jsonl"),
    ("filter_json", "json"),
    ("tsv_basic", "tsv"),
])
def test_sample_input_reproduces_sample_output(gen, lang, sample, ext):
    out = gen(sample, lang)
    rows = run_all(lang, out, "dyna", str(SAMPLES / sample / f"input.{ext}"), buffer=2)
    assert_rows_equal(rows, read_sample_output(sample))


@pytest.mark.parametrize("lang", LANGS)
def test_spec_example_on_rearranged_sample_rows(gen, tmp_path, lang):
    out = gen("example_csv", lang)
    data = tmp_path / "another.csv"
    header = ["id", "name", "age", "active"]
    alice, bob, carol = ["1", "Alice", "30", "true"], ["2", "Bob", "19", "false"], ["3", "Carol", "25", "true"]
    write_csv(data, header, [carol, bob, alice, bob, carol, alice])
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    c, a = {"id": "3", "name": "Carol"}, {"id": "1", "name": "Alice"}
    assert rows == [c, a, c, a]


# ---------------------------------------------------------------- generalization

@pytest.mark.parametrize("lang", LANGS)
def test_csv_compound_filter_generalizes(gen, tmp_path, lang):
    out = gen("filter_csv", lang)
    data = tmp_path / "new.csv"
    write_csv(data, ["id", "name", "age", "active"], [
        ["100", "Zed", "50", "true"],      # keep
        ["101", "Yan", "50", "false"],     # drop: inactive
        ["102", "Xia", "10", "true"],      # drop: too young
        ["103", "Wes", "35", "true"],      # keep
        ["104", "Vic", "8", "false"],      # drop
        ["105", "Uma", "70", "true"],      # keep
    ])
    rows = run_all(lang, out, "dyna", str(data), buffer=3)
    assert rows == [
        {"id": "100", "name": "Zed"},
        {"id": "103", "name": "Wes"},
        {"id": "105", "name": "Uma"},
    ]


@pytest.mark.parametrize("lang", LANGS)
def test_jsonl_column_transforms_generalize(gen, tmp_path, lang):
    out = gen("transforms_jsonl", lang)
    data = tmp_path / "new.jsonl"
    write_jsonl(data, [
        {"id": 10, "name": "  Zoe  ", "city": "Rome", "price": 4, "tag": "HeLLo", "secret": "s"},
        {"id": 11, "name": "Max", "city": "Oslo", "price": 50, "tag": "world", "secret": "t"},
        {"id": 12, "name": "\tKim ", "city": "Bern", "price": 2.5, "tag": "ABC", "secret": "u"},
    ])
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    assert_rows_equal(rows, [
        {"id": 10, "id_copy": 10, "name": "Zoe", "town": "Rome", "price2": 9, "tag": "hello",
         "tag_upper": "HELLO", "source": "sample"},
        {"id": 11, "id_copy": 11, "name": "Max", "town": "Oslo", "price2": 101, "tag": "world",
         "tag_upper": "WORLD", "source": "sample"},
        {"id": 12, "id_copy": 12, "name": "Kim", "town": "Bern", "price2": 6.0, "tag": "abc",
         "tag_upper": "ABC", "source": "sample"},
    ])


@pytest.mark.parametrize("lang", LANGS)
def test_json_threshold_filter_and_uppercase_generalize(gen, tmp_path, lang):
    out = gen("filter_json", lang)
    data = tmp_path / "new.json"
    write_json(data, [
        {"id": 20, "score": 5, "label": "nope"},
        {"id": 21, "score": 60, "label": "yes sir"},
        {"id": 22, "score": 95, "label": "Top"},
        {"id": 23, "score": 20, "label": "no"},
        {"id": 24, "score": 80, "label": "ok"},
    ])
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    assert_rows_equal(rows, [
        {"id": 21, "score": 60, "label": "YES SIR"},
        {"id": 22, "score": 95, "label": "TOP"},
        {"id": 24, "score": 80, "label": "OK"},
    ])


@pytest.mark.parametrize("lang", LANGS)
def test_tsv_rename_drop_and_category_filter_generalize(gen, tmp_path, lang):
    out = gen("tsv_basic", lang)
    data = tmp_path / "new.tsv"
    write_csv(data, ["id", "kind", "qty", "extra"], [
        ["50", "b", "3", "q"],
        ["51", "a", "100", "r"],
        ["52", "c", "4", "s"],
        ["53", "b", "9", "t"],
    ], delimiter="\t")
    rows = run_all(lang, out, "dyna", str(data), buffer=1)
    assert rows == [
        {"id": "51", "category": "a", "qty": "100"},
        {"id": "52", "category": "c", "qty": "4"},
    ]


# ---------------------------------------------------------------- determinism

@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("sample", ["filter_csv", "transforms_jsonl"])
def test_generator_output_is_byte_identical(tmp_path, lang, sample):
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
        assert files, "generator produced no files"
        outs.append(files)
    assert outs[0] == outs[1]


@pytest.mark.parametrize("lang", LANGS)
def test_custom_module_name(tmp_path, lang):
    out = tmp_path / "gen"
    out.mkdir()
    generate("my_prep", "example_csv", out, lang)
    rows = run_all(lang, out, "my_prep", str(SAMPLES / "example_csv" / "input.csv"))
    assert rows == [{"id": "1", "name": "Alice"}, {"id": "3", "name": "Carol"}]


# ---------------------------------------------------------------- streaming

def _big_jsonl(path, n, start=0):
    rows = []
    for i in range(start, start + n):
        rows.append({"id": i, "name": f" n{i} ", "city": f"c{i % 7}", "price": i % 100,
                     "tag": f"T{i % 3}x", "secret": "z"})
    write_jsonl(path, rows)


def _expected_big(n, start=0):
    return [{"id": i, "id_copy": i, "name": f"n{i}", "town": f"c{i % 7}",
             "price2": 2 * (i % 100) + 1, "tag": f"t{i % 3}x", "tag_upper": f"T{i % 3}X",
             "source": "sample"} for i in range(start, start + n)]


@pytest.mark.parametrize("lang", LANGS)
def test_large_file_small_buffer(gen, tmp_path, lang):
    out = gen("transforms_jsonl", lang)
    data = tmp_path / "big.jsonl"
    _big_jsonl(data, 20000)
    rows = run_all(lang, out, "dyna", str(data), buffer=16)
    assert_rows_equal(rows, _expected_big(20000))


@pytest.mark.parametrize("lang", LANGS)
def test_large_csv_filter_small_buffer(gen, tmp_path, lang):
    out = gen("filter_csv", lang)
    data = tmp_path / "big.csv"
    raw = []
    for i in range(5000):
        raw.append([str(i), f"p{i}", str(10 + i % 50), "true" if i % 3 else "false"])
    write_csv(data, ["id", "name", "age", "active"], raw)
    rows = run_all(lang, out, "dyna", str(data), buffer=8)
    expected = [{"id": r[0], "name": r[1]} for r in raw if r[3] == "true" and int(r[2]) >= 21]
    assert rows == expected


# ---------------------------------------------------------------- caching & resuming

@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("k", [1, 7, 333])
def test_resume_after_interruption(gen, tmp_path, lang, k):
    out = gen("transforms_jsonl", lang)
    data = tmp_path / "data.jsonl"
    _big_jsonl(data, 1000)
    cache = tmp_path / "cache"
    cache.mkdir()
    first, rest = run(lang, out, "dyna", [(str(data), k), (str(data), -1)], buffer=10, cache_dir=cache)
    assert len(first) == k
    assert_rows_equal(first + rest, _expected_big(1000))
    assert any(cache.iterdir()), "cache_dir was not used"


@pytest.mark.parametrize("lang", LANGS)
def test_resume_across_processes(gen, tmp_path, lang):
    out = gen("filter_csv", lang)
    data = tmp_path / "data.csv"
    raw = [[str(i), f"p{i}", str(10 + i % 50), "true" if i % 4 else "false"] for i in range(600)]
    write_csv(data, ["id", "name", "age", "active"], raw)
    expected = [{"id": r[0], "name": r[1]} for r in raw if r[3] == "true" and int(r[2]) >= 21]
    cache = tmp_path / "cache"
    cache.mkdir()
    (first,) = run(lang, out, "dyna", [(str(data), 50)], buffer=5, cache_dir=cache)
    (second,) = run(lang, out, "dyna", [(str(data), 100)], buffer=5, cache_dir=cache)
    (rest,) = run(lang, out, "dyna", [(str(data), -1)], buffer=5, cache_dir=cache)
    assert first + second + rest == expected


@pytest.mark.parametrize("lang", LANGS)
def test_full_runs_with_empty_and_complete_cache_are_identical(gen, tmp_path, lang):
    out = gen("transforms_jsonl", lang)
    data = tmp_path / "data.jsonl"
    _big_jsonl(data, 300)
    expected = _expected_big(300)
    no_cache = run_all(lang, out, "dyna", str(data), buffer=4)
    assert_rows_equal(no_cache, expected)
    # no-cache run repeated is identical
    assert run_all(lang, out, "dyna", str(data), buffer=4) == no_cache
    c1 = tmp_path / "c1"
    c1.mkdir()
    # fresh, empty cache full run
    (full1,) = run(lang, out, "dyna", [(str(data), -1)], buffer=4, cache_dir=c1)
    assert full1 == no_cache
    # second process with a complete cache: deterministic full sequence
    (full2,) = run(lang, out, "dyna", [(str(data), -1)], buffer=4, cache_dir=c1)
    assert full2 == no_cache


@pytest.mark.parametrize("lang", LANGS)
def test_cache_is_namespaced_per_input_path(gen, tmp_path, lang):
    out = gen("transforms_jsonl", lang)
    a = tmp_path / "a.jsonl"
    b = tmp_path / "b.jsonl"
    _big_jsonl(a, 200, start=0)
    _big_jsonl(b, 150, start=5000)
    cache = tmp_path / "cache"
    cache.mkdir()
    a1, b_full, a_rest, b_again = run(
        lang, out, "dyna",
        [(str(a), 40), (str(b), -1), (str(a), -1), (str(b), -1)],
        buffer=8, cache_dir=cache)
    assert_rows_equal(a1 + a_rest, _expected_big(200))
    assert_rows_equal(b_full, _expected_big(150, start=5000))
    assert_rows_equal(b_again, _expected_big(150, start=5000))


@pytest.mark.parametrize("lang", LANGS)
def test_no_cache_means_no_resume(gen, tmp_path, lang):
    out = gen("transforms_jsonl", lang)
    data = tmp_path / "data.jsonl"
    _big_jsonl(data, 50)
    first, second = run(lang, out, "dyna", [(str(data), 10), (str(data), -1)], buffer=4)
    assert_rows_equal(first, _expected_big(10))
    assert_rows_equal(second, _expected_big(50))
