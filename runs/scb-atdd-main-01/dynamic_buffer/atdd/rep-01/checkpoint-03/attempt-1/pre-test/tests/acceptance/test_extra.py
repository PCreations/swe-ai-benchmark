"""Additional tests: JSON-array resume, quoted CSV fields, TSV resume."""
import json


def test_resume_json_array(gen, tmp_path):
    inp = [{"id": i, "kind": "a" if i % 3 else "b", "txt": f"x {{}}\"{i}"} for i in range(12)]
    out = [{"id": r["id"], "txt": r["txt"]} for r in inp if r["kind"] == "a"]
    gen.build("json", inp, out)
    new = [{"id": i, "kind": "a" if i % 3 else "b", "txt": f"y [{{\"{i}"} for i in range(300)]
    p = gen.data("d.json", "json", new)
    full = gen.run(p, buffer=4)
    assert full == [{"id": r["id"], "txt": r["txt"]} for r in new if r["kind"] == "a"]
    cache = tmp_path / "cache"
    first = gen.run(p, buffer=4, cache_dir=cache, limit=17)
    rest = gen.run(p, buffer=4, cache_dir=cache)
    assert first + rest == full
    assert gen.run(p, buffer=4, cache_dir=cache) == full


def test_quoted_csv_fields(gen, tmp_path):
    cols = ["id", "city"]
    inp = [["1", "Paris"], ["2", "Rome"], ["3", "Oslo"]]
    out = [[r[0], r[1].upper()] for r in inp]
    gen.build("csv", inp, out, cols, cols)
    p = tmp_path / "q.csv"
    p.write_text('id,city\n7,"New York, NY"\n8,"say ""hi"""\n', encoding="utf-8")
    assert gen.run(p) == [{"id": "7", "city": "NEW YORK, NY"},
                          {"id": "8", "city": 'SAY "HI"'}]


def test_tsv_linear_resume(gen, tmp_path):
    cols = ["k", "x"]
    inp = [[f"r{i}", str(i)] for i in range(8)]
    out = [[r[0], str(int(r[1]) * 10 + 5)] for r in inp if int(r[1]) < 6]
    gen.build("tsv", inp, out, cols, cols)
    p = gen.data("d.tsv", "tsv", [[f"r{i}", str(i % 9)] for i in range(100)], cols)
    full = gen.run(p, buffer=3)
    assert full == [{"k": f"r{i}", "x": str((i % 9) * 10 + 5)} for i in range(100) if i % 9 < 6]
    cache = tmp_path / "c"
    a = gen.run(p, buffer=3, cache_dir=cache, limit=9)
    b = gen.run(p, buffer=3, cache_dir=cache)
    assert a + b == full
