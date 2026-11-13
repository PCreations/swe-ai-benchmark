"""Additional regression tests: OR filters, csv numeric linear transforms,
json strings containing structural characters, chunk-spanning json arrays."""
import json

from conftest import generate, run_module, write_sample


def test_or_filter_not_overfit_on_identifier(tmp_path, lang):
    inp = ("id,dept,salary\n1,eng,50\n2,ops,120\n3,ops,40\n4,eng,10\n"
           "5,hr,90\n6,hr,150\n7,ops,99\n")
    outp = "id,dept,pay\n1,eng,110\n2,ops,250\n4,eng,30\n6,hr,310\n"
    sample = write_sample(tmp_path / "s", "csv", inp, outp)
    out = generate(sample, tmp_path / "gen", lang=lang)
    data = tmp_path / "n.csv"
    data.write_text("id,dept,salary\n1,ops,5\n2,eng,7\n3,hr,200\n4,hr,1\n",
                    encoding="utf-8")
    assert run_module(out, data, buffer=2, lang=lang) == [
        {"id": "2", "dept": "eng", "pay": "24"},
        {"id": "3", "dept": "hr", "pay": "410"},
    ]


def test_json_strings_with_braces_and_large_array(tmp_path, lang):
    inp = [{"a": 'x{y}"z]', "n": 1}, {"a": "b", "n": 2}]
    outp = [{"a": 'x{y}"z]', "n": 1, "tag": "t"}, {"a": "b", "n": 2, "tag": "t"}]
    sample = write_sample(tmp_path / "s", "json", json.dumps(inp), json.dumps(outp))
    out = generate(sample, tmp_path / "gen", lang=lang)
    rows = [{"a": "v{%d}\\\"é" % i, "n": i} for i in range(5000)]
    data = tmp_path / "big.json"
    data.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    got = run_module(out, data, buffer=7, lang=lang)
    assert got == [dict(r, tag="t") for r in rows]
