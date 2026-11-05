import keyword

from conftest import by_name, names


def group(name, is_kw):
    if is_kw:
        return 3
    if name.startswith("__") and name.endswith("__"):
        return 2
    if name.startswith("_"):
        return 1
    return 0


def test_keyword_completion(sith):
    comps = sith.complete("whi<|>\n")
    w = by_name(comps, "while")
    assert w == {"name": "while", "complete": "le", "type": "keyword", "description": "while"}


def test_keywords_filtered_by_prefix(sith):
    comps = sith.complete("de<|>\n")
    kws = [c["name"] for c in comps if c["type"] == "keyword"]
    assert "def" in kws
    assert "del" in kws
    assert "class" not in kws


def test_keyword_fuzzy(sith):
    comps = sith.complete("cnt<|>\n", "--fuzzy")
    kws = [c["name"] for c in comps if c["type"] == "keyword"]
    assert "continue" in kws


def test_keywords_after_names(sith):
    src = "import_thing = 1\nimp<|>\n"
    got = names(sith.complete(src))
    assert "import_thing" in got and "import" in got
    assert got.index("import_thing") < got.index("import")


def test_ordering_groups(sith):
    src = (
        "zeta_x = 1\n"
        "Alpha_x = 1\n"
        "beta_x = 1\n"
        "_Priv_x = 1\n"
        "_apriv_x = 1\n"
        "__dund_x__ = 1\n"
        "__adund_x__ = 1\n"
        "\n"
        "<|>\n"
    )
    comps = sith.complete(src)
    got = names(comps)
    mine = [n for n in got if n.endswith("_x") or n.endswith("_x__")]
    assert mine == ["Alpha_x", "beta_x", "zeta_x", "_apriv_x", "_Priv_x", "__adund_x__", "__dund_x__"]


def test_full_ordering_invariant(sith):
    src = "my_var = 1\n_my_priv = 2\n__my_dunder__ = 3\n\n<|>\n"
    comps = sith.complete(src)
    keys = [
        (group(c["name"], c["type"] == "keyword"), c["name"].lower())
        for c in comps
    ]
    assert keys == sorted(keys)
    kw_names = {c["name"] for c in comps if c["type"] == "keyword"}
    # keywords in kwlist that make sense in name context
    for k in ("if", "for", "while", "def", "class", "return", "import"):
        assert k in kw_names
    for k in kw_names:
        assert keyword.iskeyword(k) or k in getattr(keyword, "softkwlist", [])
