"""Inference of filters and column transformations, checked through the
generated module (Python and JavaScript)."""

import pytest

from conftest import assert_rows, generate, make_sample, run_module, write_file


def _csv(rows):
    """CSV/TSV values are parsed as strings."""
    return [{k: ("" if v is None else str(v).lower() if isinstance(v, bool) else str(v)) for k, v in r.items()} for r in rows]


CASES = {}

# --- spec example: filter (active == false OR age < 21 dropped) + drop columns
CASES["spec_example_csv"] = dict(
    ext="csv",
    sample_in=[
        {"id": 1, "name": "Alice", "age": 30, "active": True},
        {"id": 2, "name": "Bob", "age": 19, "active": False},
        {"id": 3, "name": "Carol", "age": 25, "active": True},
    ],
    sample_out=[
        {"id": 1, "name": "Alice"},
        {"id": 3, "name": "Carol"},
    ],
    new_in=[
        {"id": 10, "name": "Zed", "age": 28, "active": True},
        {"id": 11, "name": "Yan", "age": 19, "active": False},
        {"id": 12, "name": "Xia", "age": 30, "active": True},
        {"id": 13, "name": "Wu", "age": 19, "active": False},
        {"id": 14, "name": "Vic", "age": 25, "active": True},
    ],
    new_out=[
        {"id": 10, "name": "Zed"},
        {"id": 12, "name": "Xia"},
        {"id": 14, "name": "Vic"},
    ],
)

# --- identity with typed JSONL values (types must be preserved)
CASES["identity_jsonl"] = dict(
    ext="jsonl",
    sample_in=[
        {"id": 1, "name": "a", "score": 1.5, "ok": True, "note": None},
        {"id": 2, "name": "b", "score": 2.25, "ok": False, "note": "x"},
        {"id": 3, "name": "c", "score": -4.0, "ok": True, "note": "y"},
        {"id": 4, "name": "d", "score": 0.5, "ok": False, "note": None},
    ],
    sample_out=None,  # same as input
    new_in=[
        {"id": 7, "name": "Hello World", "score": 3.75, "ok": False, "note": None},
        {"id": 8, "name": "  spaced  ", "score": 100, "ok": True, "note": "z"},
    ],
    new_out=None,
)
CASES["identity_jsonl"]["sample_out"] = CASES["identity_jsonl"]["sample_in"]
CASES["identity_jsonl"]["new_out"] = CASES["identity_jsonl"]["new_in"]

# --- rename + drop on TSV
CASES["rename_drop_tsv"] = dict(
    ext="tsv",
    sample_in=[
        {"id": 1, "first_name": "Ann", "last_name": "Smith", "city": "Paris"},
        {"id": 2, "first_name": "Ben", "last_name": "Jones", "city": "Lyon"},
        {"id": 3, "first_name": "Cat", "last_name": "Brown", "city": "Nice"},
        {"id": 4, "first_name": "Dan", "last_name": "White", "city": "Lille"},
    ],
    sample_out=[
        {"id": 1, "given": "Ann", "city": "Paris"},
        {"id": 2, "given": "Ben", "city": "Lyon"},
        {"id": 3, "given": "Cat", "city": "Nice"},
        {"id": 4, "given": "Dan", "city": "Lille"},
    ],
    new_in=[
        {"id": 50, "first_name": "Eve", "last_name": "Black", "city": "Rome"},
        {"id": 51, "first_name": "Fay", "last_name": "Green", "city": "Oslo"},
    ],
    new_out=[
        {"id": 50, "given": "Eve", "city": "Rome"},
        {"id": 51, "given": "Fay", "city": "Oslo"},
    ],
)

# --- constant column on JSONL
CASES["constant_jsonl"] = dict(
    ext="jsonl",
    sample_in=[
        {"id": 1, "name": "a"},
        {"id": 2, "name": "b"},
        {"id": 3, "name": "c"},
        {"id": 4, "name": "d"},
    ],
    sample_out=[
        {"id": 1, "name": "a", "source": "import"},
        {"id": 2, "name": "b", "source": "import"},
        {"id": 3, "name": "c", "source": "import"},
        {"id": 4, "name": "d", "source": "import"},
    ],
    new_in=[{"id": 99, "name": "zz"}, {"id": 100, "name": "yy"}],
    new_out=[
        {"id": 99, "name": "zz", "source": "import"},
        {"id": 100, "name": "yy", "source": "import"},
    ],
)

# --- numeric linear transforms (renamed and in place)
CASES["linear_jsonl"] = dict(
    ext="jsonl",
    sample_in=[
        {"id": 1, "celsius": 0, "qty": 1},
        {"id": 2, "celsius": 10, "qty": 2},
        {"id": 3, "celsius": 20, "qty": 4},
        {"id": 4, "celsius": 30, "qty": 7},
        {"id": 5, "celsius": 100, "qty": 10},
        {"id": 6, "celsius": -5, "qty": 3},
    ],
    sample_out=[
        {"id": 1, "fahrenheit": 32, "qty": 1},
        {"id": 2, "fahrenheit": 50, "qty": 4},
        {"id": 3, "fahrenheit": 68, "qty": 10},
        {"id": 4, "fahrenheit": 86, "qty": 19},
        {"id": 5, "fahrenheit": 212, "qty": 28},
        {"id": 6, "fahrenheit": 23, "qty": 7},
    ],
    new_in=[
        {"id": 20, "celsius": -40, "qty": 5},
        {"id": 21, "celsius": 50, "qty": 100},
        {"id": 22, "celsius": 37, "qty": 0},
    ],
    new_out=[
        {"id": 20, "fahrenheit": -40, "qty": 13},
        {"id": 21, "fahrenheit": 122, "qty": 298},
        {"id": 22, "fahrenheit": 98.6, "qty": -2},
    ],
)

# --- string cleanup on CSV: strip / lower / upper
CASES["strings_csv"] = dict(
    ext="csv",
    sample_in=[
        {"id": 1, "name": "  Alice ", "email": "Alice@Example.COM", "code": "ab1"},
        {"id": 2, "name": " Bob", "email": "BOB@MAIL.org", "code": "Cd2"},
        {"id": 3, "name": "Carol   ", "email": "carol@Site.Net", "code": "eF3"},
        {"id": 4, "name": "  Dan  ", "email": "DaN@X.io", "code": "gh4"},
    ],
    sample_out=[
        {"id": 1, "name": "Alice", "email": "alice@example.com", "code": "AB1"},
        {"id": 2, "name": "Bob", "email": "bob@mail.org", "code": "CD2"},
        {"id": 3, "name": "Carol", "email": "carol@site.net", "code": "EF3"},
        {"id": 4, "name": "Dan", "email": "dan@x.io", "code": "GH4"},
    ],
    new_in=[
        {"id": 9, "name": "   Eve Ng  ", "email": "Eve@Corp.COM", "code": "xyz9"},
        {"id": 10, "name": "Fred", "email": "fred@corp.com", "code": "QrS"},
    ],
    new_out=[
        {"id": 9, "name": "Eve Ng", "email": "eve@corp.com", "code": "XYZ9"},
        {"id": 10, "name": "Fred", "email": "fred@corp.com", "code": "QRS"},
    ],
)

# --- copy column + numeric threshold filter on JSON
CASES["copy_filter_json"] = dict(
    ext="json",
    sample_in=[
        {"id": 1, "name": "a", "score": 10},
        {"id": 2, "name": "b", "score": 20},
        {"id": 3, "name": "c", "score": 45},
        {"id": 4, "name": "d", "score": 55},
        {"id": 5, "name": "e", "score": 70},
        {"id": 6, "name": "f", "score": 90},
    ],
    sample_out=[
        {"id": 4, "name": "d", "score": 55, "display_name": "d"},
        {"id": 5, "name": "e", "score": 70, "display_name": "e"},
        {"id": 6, "name": "f", "score": 90, "display_name": "f"},
    ],
    new_in=[
        {"id": 30, "name": "p", "score": 5},
        {"id": 31, "name": "q", "score": 95},
        {"id": 32, "name": "r", "score": 80},
        {"id": 33, "name": "s", "score": 15},
    ],
    new_out=[
        {"id": 31, "name": "q", "score": 95, "display_name": "q"},
        {"id": 32, "name": "r", "score": 80, "display_name": "r"},
    ],
)

# --- prefix / suffix on JSONL
CASES["prefix_suffix_jsonl"] = dict(
    ext="jsonl",
    sample_in=[
        {"id": 1, "user": "ann", "file": "report"},
        {"id": 2, "user": "bob", "file": "notes"},
        {"id": 3, "user": "cat", "file": "data"},
        {"id": 4, "user": "dan", "file": "todo"},
    ],
    sample_out=[
        {"id": 1, "user": "usr_ann", "file": "report.txt"},
        {"id": 2, "user": "usr_bob", "file": "notes.txt"},
        {"id": 3, "user": "usr_cat", "file": "data.txt"},
        {"id": 4, "user": "usr_dan", "file": "todo.txt"},
    ],
    new_in=[
        {"id": 8, "user": "eve", "file": "summary"},
        {"id": 9, "user": "frank", "file": "x"},
    ],
    new_out=[
        {"id": 8, "user": "usr_eve", "file": "summary.txt"},
        {"id": 9, "user": "usr_frank", "file": "x.txt"},
    ],
)

# --- string equality filter on CSV
CASES["string_filter_csv"] = dict(
    ext="csv",
    sample_in=[
        {"id": 1, "status": "active", "v": "a"},
        {"id": 2, "status": "inactive", "v": "b"},
        {"id": 3, "status": "pending", "v": "c"},
        {"id": 4, "status": "active", "v": "d"},
        {"id": 5, "status": "inactive", "v": "e"},
        {"id": 6, "status": "pending", "v": "f"},
        {"id": 7, "status": "active", "v": "g"},
    ],
    sample_out=[
        {"id": 1, "status": "active", "v": "a"},
        {"id": 4, "status": "active", "v": "d"},
        {"id": 7, "status": "active", "v": "g"},
    ],
    new_in=[
        {"id": 20, "status": "pending", "v": "p"},
        {"id": 21, "status": "active", "v": "q"},
        {"id": 22, "status": "inactive", "v": "r"},
        {"id": 23, "status": "active", "v": "s"},
    ],
    new_out=[
        {"id": 21, "status": "active", "v": "q"},
        {"id": 23, "status": "active", "v": "s"},
    ],
)

# --- AND filter on JSONL (country == FR and age >= 18)
CASES["and_filter_jsonl"] = dict(
    ext="jsonl",
    sample_in=[
        {"id": 1, "country": "FR", "age": 30},
        {"id": 2, "country": "FR", "age": 10},
        {"id": 3, "country": "US", "age": 40},
        {"id": 4, "country": "US", "age": 12},
        {"id": 5, "country": "FR", "age": 45},
        {"id": 6, "country": "DE", "age": 25},
        {"id": 7, "country": "FR", "age": 15},
        {"id": 8, "country": "FR", "age": 22},
    ],
    sample_out=[
        {"id": 1, "country": "FR", "age": 30},
        {"id": 5, "country": "FR", "age": 45},
        {"id": 8, "country": "FR", "age": 22},
    ],
    new_in=[
        {"id": 100, "country": "FR", "age": 35},
        {"id": 101, "country": "US", "age": 35},
        {"id": 102, "country": "FR", "age": 8},
        {"id": 103, "country": "DE", "age": 50},
        {"id": 104, "country": "FR", "age": 40},
    ],
    new_out=[
        {"id": 100, "country": "FR", "age": 35},
        {"id": 104, "country": "FR", "age": 40},
    ],
)


# --- splitting one column and combining two columns (JSONL)
CASES["split_concat_jsonl"] = dict(
    ext="jsonl",
    sample_in=[
        {"id": 1, "first": "Ann", "last": "Lee", "email": "ann@alpha.com"},
        {"id": 2, "first": "Bob", "last": "Kim", "email": "bob@beta.org"},
        {"id": 3, "first": "Cleo", "last": "Diaz", "email": "cleo@gamma.net"},
        {"id": 4, "first": "Dev", "last": "Patel", "email": "dev@delta.io"},
    ],
    sample_out=[
        {"id": 1, "full": "Ann Lee", "domain": "alpha.com"},
        {"id": 2, "full": "Bob Kim", "domain": "beta.org"},
        {"id": 3, "full": "Cleo Diaz", "domain": "gamma.net"},
        {"id": 4, "full": "Dev Patel", "domain": "delta.io"},
    ],
    new_in=[
        {"id": 9, "first": "Eva", "last": "Moss", "email": "eva@omega.dev"},
        {"id": 10, "first": "Finn", "last": "Ray", "email": "finn@zeta.co"},
    ],
    new_out=[
        {"id": 9, "full": "Eva Moss", "domain": "omega.dev"},
        {"id": 10, "full": "Finn Ray", "domain": "zeta.co"},
    ],
)


def _expected(case, key):
    rows = case[key]
    return _csv(rows) if case["ext"] in ("csv", "tsv") else rows


def _setup(tmp_path, name, lang):
    case = CASES[name]
    sample = make_sample(tmp_path, case["ext"], case["sample_in"], case["sample_out"])
    out = generate("dyna", sample, tmp_path / "gen", lang)
    return case, sample, out


@pytest.mark.parametrize("name", sorted(CASES))
def test_reproduces_sample_output(tmp_path, lang, name):
    case, sample, out = _setup(tmp_path, name, lang)
    rows = run_module(lang, out, "dyna", sample / f"input.{case['ext']}", buffer=2, work=tmp_path)
    assert_rows(rows, _expected(case, "sample_out"))


@pytest.mark.parametrize("name", sorted(CASES))
def test_generalizes_to_new_data(tmp_path, lang, name):
    case, sample, out = _setup(tmp_path, name, lang)
    data = write_file(tmp_path / f"another.{case['ext']}", case["ext"], case["new_in"])
    rows = run_module(lang, out, "dyna", data, buffer=2, work=tmp_path)
    assert_rows(rows, _expected(case, "new_out"))
