"""Acceptance tests: inferred transformations applied by the generated module."""
import pytest

from conftest import make_sample, run_generator

PEOPLE_COLS = ["id", "name", "age", "active"]
PEOPLE_IN = [
    ["1", "Alice", "30", "true"],
    ["2", "Bob", "19", "false"],
    ["3", "Carol", "25", "true"],
    ["4", "Dan", "18", "true"],
    ["5", "Eve", "40", "false"],
    ["6", "Frank", "21", "true"],
    ["7", "Grace", "20", "true"],
    ["8", "Heidi", "55", "true"],
    ["9", "Ivan", "35", "false"],
    ["10", "Judy", "17", "false"],
]


def keep_people(r):
    return int(r[2]) >= 21 and r[3] == "true"


def test_spec_example_filter_and_drop_columns(gen):
    out = [[r[0], r[1]] for r in PEOPLE_IN if keep_people(r)]
    gen.build("csv", PEOPLE_IN, out, PEOPLE_COLS, ["id", "name"])
    new = [
        ["100", "Zed", "45", "true"],
        ["101", "Yan", "12", "true"],
        ["102", "Xia", "60", "false"],
        ["103", "Wes", "33", "true"],
        ["104", "Val", "10", "false"],
    ]
    p = gen.data("another.csv", "csv", new, PEOPLE_COLS)
    assert gen.run(p, buffer=2) == [
        {"id": "100", "name": "Zed"},
        {"id": "103", "name": "Wes"},
    ]


def test_identity_csv_values_are_strings(gen):
    gen.build("csv", PEOPLE_IN, PEOPLE_IN, PEOPLE_COLS, PEOPLE_COLS)
    new = [["7", "Ann", "3", "false"], ["8", "Ben", "99", "true"]]
    p = gen.data("d.csv", "csv", new, PEOPLE_COLS)
    assert gen.run(p) == [
        {"id": "7", "name": "Ann", "age": "3", "active": "false"},
        {"id": "8", "name": "Ben", "age": "99", "active": "true"},
    ]


def test_jsonl_numeric_filter_preserves_types(gen):
    inp = [
        {"id": i, "amount": a, "flag": f, "note": n, "ratio": r}
        for i, (a, f, n, r) in enumerate([
            (50, True, "a", 0.5), (150, False, None, 1.5), (100, True, "c", 2.25),
            (101, True, None, 3.0), (300, False, "e", 0.125), (5, False, "f", 9.5),
            (999, True, "g", 7.75), (99, False, None, 4.5),
        ])
    ]
    out = [r for r in inp if r["amount"] > 100]
    gen.build("jsonl", inp, out)
    new = [
        {"id": 50, "amount": 500, "flag": False, "note": None, "ratio": 0.25},
        {"id": 51, "amount": 20, "flag": True, "note": "x", "ratio": 1.0},
        {"id": 52, "amount": 2000, "flag": True, "note": "y", "ratio": 6.5},
    ]
    p = gen.data("d.jsonl", "jsonl", new)
    assert gen.run(p) == [new[0], new[2]]


def test_json_string_inequality_filter(gen):
    statuses = ["ok", "error", "ok", "pending", "error", "ok", "retry", "error"]
    inp = [{"id": i, "status": s, "v": i * 10} for i, s in enumerate(statuses)]
    out = [r for r in inp if r["status"] != "error"]
    gen.build("json", inp, out)
    new = [
        {"id": 1, "status": "error", "v": 1},
        {"id": 2, "status": "new", "v": 2},
        {"id": 3, "status": "ok", "v": 3},
        {"id": 4, "status": "error", "v": 4},
    ]
    p = gen.data("d.json", "json", new)
    assert gen.run(p) == [new[1], new[2]]


def test_or_filter(gen):
    data = [
        (True, 10), (False, 10), (False, 2000), (True, 5000), (False, 999),
        (False, 1000), (True, 0), (False, 50), (False, 3000), (False, 1),
    ]
    inp = [{"id": i, "vip": v, "amount": a} for i, (v, a) in enumerate(data)]
    out = [r for r in inp if r["vip"] or r["amount"] >= 1000]
    gen.build("jsonl", inp, out)
    new = [
        {"id": 100, "vip": True, "amount": 3},
        {"id": 101, "vip": False, "amount": 4},
        {"id": 102, "vip": False, "amount": 8000},
        {"id": 103, "vip": False, "amount": 200},
    ]
    p = gen.data("d.jsonl", "jsonl", new)
    assert gen.run(p) == [new[0], new[2]]


def test_rename_copy_and_constant_columns(gen):
    names = ["ann", "bob", "cy", "dee", "eli"]
    scores = [7, 3, 20, 11, 4]
    inp = [{"uid": i + 1, "label": n, "score": scores[i]} for i, n in enumerate(names)]
    out = [
        {"user_id": r["uid"], "label": r["label"], "label_copy": r["label"],
         "score": r["score"], "source": "import"}
        for r in inp
    ]
    gen.build("jsonl", inp, out)
    new = [{"uid": 42, "label": "zz", "score": 3}, {"uid": 43, "label": "yy", "score": 4}]
    p = gen.data("d.jsonl", "jsonl", new)
    assert gen.run(p) == [
        {"user_id": 42, "label": "zz", "label_copy": "zz", "score": 3, "source": "import"},
        {"user_id": 43, "label": "yy", "label_copy": "yy", "score": 4, "source": "import"},
    ]


def test_numeric_linear_transform(gen):
    xs = [1, 4, 10, -3, 0, 7]
    inp = [{"k": f"r{i}", "x": x} for i, x in enumerate(xs)]
    out = [{"k": r["k"], "x": 3 * r["x"] - 2} for r in inp]
    gen.build("jsonl", inp, out)
    new = [{"k": "a", "x": 100}, {"k": "b", "x": -50}, {"k": "c", "x": 2}]
    p = gen.data("d.jsonl", "jsonl", new)
    rows = gen.run(p)
    assert [r["k"] for r in rows] == ["a", "b", "c"]
    assert [r["x"] for r in rows] == pytest.approx([298, -152, 4])
    assert set(rows[0]) == {"k", "x"}


def test_numeric_linear_transform_float_new_column(gen):
    cs = [0.0, 100.0, -40.0, 37.5, 20.0]
    inp = [{"city": f"c{i}", "celsius": c} for i, c in enumerate(cs)]
    out = [{"city": r["city"], "fahrenheit": r["celsius"] * 1.8 + 32} for r in inp]
    gen.build("json", inp, out)
    new = [{"city": "x", "celsius": 10.0}, {"city": "y", "celsius": -10.0}]
    p = gen.data("d.json", "json", new)
    rows = gen.run(p)
    assert [r["city"] for r in rows] == ["x", "y"]
    assert [r["fahrenheit"] for r in rows] == pytest.approx([50.0, 14.0])
    assert "celsius" not in rows[0]


def test_string_trim_lower_upper_tsv(gen):
    cols = ["name", "email", "code"]
    inp = [
        ["  Alice ", "Alice@Example.COM", "ab1"],
        ["Bob  ", "BOB@x.org", "Cd2"],
        ["   Carol", "carol@Y.net", "ef3"],
        [" Dan Smith ", "Dan@Z.io", "gH4"],
    ]
    out = [[r[0].strip(), r[1].lower(), r[2].upper()] for r in inp]
    gen.build("tsv", inp, out, cols, cols)
    new = [["  Zoe Q  ", "ZOE@Q.COM", "zz9"], ["Ed", "ed@e.e", "Mx"]]
    p = gen.data("d.tsv", "tsv", new, cols)
    assert gen.run(p) == [
        {"name": "Zoe Q", "email": "zoe@q.com", "code": "ZZ9"},
        {"name": "Ed", "email": "ed@e.e", "code": "MX"},
    ]


def test_prefix_and_suffix(gen):
    skus = ["A1", "B22", "C333", "D4", "E55"]
    inp = [{"sku": s, "file": f"doc{i}"} for i, s in enumerate(skus)]
    out = [{"sku": "SKU-" + r["sku"], "file": r["file"] + ".txt"} for r in inp]
    gen.build("json", inp, out)
    new = [{"sku": "Q9", "file": "report"}, {"sku": "ZZ", "file": "x"}]
    p = gen.data("d.json", "json", new)
    assert gen.run(p) == [
        {"sku": "SKU-Q9", "file": "report.txt"},
        {"sku": "SKU-ZZ", "file": "x.txt"},
    ]


def test_combine_two_columns(gen):
    cols = ["first", "last", "age"]
    inp = [["Ada", "Lovelace", "36"], ["Alan", "Turing", "41"],
           ["Grace", "Hopper", "85"], ["Linus", "Torvalds", "50"]]
    out = [[f"{r[0]} {r[1]}", r[2]] for r in inp]
    gen.build("csv", inp, out, cols, ["full_name", "age"])
    new = [["Barbara", "Liskov", "80"], ["Ken", "Thompson", "70"]]
    p = gen.data("d.csv", "csv", new, cols)
    assert gen.run(p) == [
        {"full_name": "Barbara Liskov", "age": "80"},
        {"full_name": "Ken Thompson", "age": "70"},
    ]


def test_split_column(gen):
    fulls = ["Ada Lovelace", "Alan Turing", "Grace Hopper", "Linus Torvalds"]
    inp = [{"id": i, "full": f} for i, f in enumerate(fulls)]
    out = [{"id": r["id"], "first": r["full"].split(" ")[0],
            "last": r["full"].split(" ")[1]} for r in inp]
    gen.build("jsonl", inp, out)
    new = [{"id": 9, "full": "Barbara Liskov"}, {"id": 10, "full": "Ken Thompson"}]
    p = gen.data("d.jsonl", "jsonl", new)
    assert gen.run(p) == [
        {"id": 9, "first": "Barbara", "last": "Liskov"},
        {"id": 10, "first": "Ken", "last": "Thompson"},
    ]


def test_filter_and_transform_combined(gen):
    cols = ["id", "name", "qty"]
    inp = [[str(i), f" Item{i} ", str(q)] for i, q in enumerate([5, 0, 12, 3, 0, 8, 1, 0])]
    out = [[r[0], r[1].strip().upper(), r[2]] for r in inp if int(r[2]) > 0]
    gen.build("csv", inp, out, cols, ["id", "name", "qty"])
    new = [["50", " pen ", "0"], ["51", " cup", "4"], ["52", "box ", "9"]]
    p = gen.data("d.csv", "csv", new, cols)
    assert gen.run(p) == [
        {"id": "51", "name": "CUP", "qty": "4"},
        {"id": "52", "name": "BOX", "qty": "9"},
    ]


def test_large_file_small_buffer(gen):
    inp = [{"n": i, "parity": "even" if i % 2 == 0 else "odd"} for i in range(20)]
    out = [{"n": r["n"]} for r in inp if r["parity"] == "even"]
    gen.build("jsonl", inp, out)
    new = [{"n": i, "parity": "even" if i % 2 == 0 else "odd"} for i in range(5000)]
    p = gen.data("big.jsonl", "jsonl", new)
    rows = gen.run(p, buffer=3)
    assert rows == [{"n": i} for i in range(0, 5000, 2)]


def test_generator_output_is_deterministic(tmp_path, lang):
    out = [[r[0], r[1]] for r in PEOPLE_IN if keep_people(r)]
    sample = make_sample(tmp_path, "csv", PEOPLE_IN, out, PEOPLE_COLS, ["id", "name"])
    a, b = tmp_path / "a", tmp_path / "b"
    run_generator("dyna", a, sample, lang)
    run_generator("dyna", b, sample, lang)

    def snapshot(d):
        return {str(p.relative_to(d)): p.read_bytes()
                for p in sorted(d.rglob("*")) if p.is_file()
                and "__pycache__" not in p.parts}

    sa, sb = snapshot(a), snapshot(b)
    assert sa, "nothing generated"
    assert sa == sb


def test_module_layout(tmp_path, lang):
    sample = make_sample(tmp_path, "csv", PEOPLE_IN, PEOPLE_IN, PEOPLE_COLS, PEOPLE_COLS)
    run_generator("mymod", tmp_path / "o", sample, lang)
    if lang == "python":
        assert (tmp_path / "o" / "mymod" / "__init__.py").is_file()
    else:
        assert (tmp_path / "o" / "mymod.js").is_file() or \
            (tmp_path / "o" / "mymod").is_dir()
