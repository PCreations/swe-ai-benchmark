import json

import pytest

from conftest import LANGS, assert_rows_equal, generate, run, run_all, write_csv, write_json, write_jsonl


@pytest.fixture
def gen(tmp_path):
    out = tmp_path / "gen"
    out.mkdir()

    def _gen(sample, lang, module="dyna"):
        generate(module, sample, out, lang)
        return out
    return _gen


@pytest.mark.parametrize("lang", LANGS)
def test_split_concat_prefix_linear_and_bool_filter(gen, tmp_path, lang):
    out = gen("strings_jsonl", lang)
    data = tmp_path / "new.jsonl"
    write_jsonl(data, [
        {"id": 7, "email": "eve@mail.com", "first": "Eve", "last": "Stone", "code": "q9",
         "temp_c": 20, "note": "a", "ok": True},
        {"id": 8, "email": "fay@zz.org", "first": "Fay", "last": "Ray", "code": "r1",
         "temp_c": 5, "note": None, "ok": False},
        {"id": 9, "email": "gus@b.co", "first": "Gus", "last": "Kim", "code": "s2",
         "temp_c": 40, "note": None, "ok": True},
    ])
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    assert_rows_equal(rows, [
        {"id": 7, "user": "eve", "domain": "mail.com", "full": "Eve Stone", "code": "ID-q9",
         "temp_f": 68.0, "note": "a"},
        {"id": 9, "user": "gus", "domain": "b.co", "full": "Gus Kim", "code": "ID-s2",
         "temp_f": 104.0, "note": None},
    ])


@pytest.mark.parametrize("lang", LANGS)
def test_csv_linear_transform_and_category_filter(gen, tmp_path, lang):
    out = gen("linear_csv", lang)
    data = tmp_path / "new.csv"
    write_csv(data, ["k", "v", "cat"], [["9", "100", "b"], ["10", "100", "e"], ["11", "30", "a"]])
    rows = run_all(lang, out, "dyna", str(data), buffer=2)
    assert rows == [{"k": "10", "v_scaled": "5", "cat": "e"},
                    {"k": "11", "v_scaled": "1.5", "cat": "a"}]


@pytest.mark.parametrize("lang", LANGS)
def test_large_json_array_streams_and_resumes(gen, tmp_path, lang):
    out = gen("filter_json", lang)
    data = tmp_path / "big.json"
    src = [{"id": i, "score": i % 101, "label": f'l "{i}" , [x] {{y}}'} for i in range(6000)]
    write_json(data, src)
    expected = [{"id": r["id"], "score": r["score"], "label": r["label"].upper()}
                for r in src if r["score"] >= 50]
    assert_rows_equal(run_all(lang, out, "dyna", str(data), buffer=16), expected)
    cache = tmp_path / "cache"
    cache.mkdir()
    a, b = run(lang, out, "dyna", [(str(data), 1234), (str(data), -1)], buffer=16, cache_dir=cache)
    assert_rows_equal(a + b, expected)
