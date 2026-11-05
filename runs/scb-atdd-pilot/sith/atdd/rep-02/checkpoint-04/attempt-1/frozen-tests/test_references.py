"""Checkpoint 4: `references` subcommand."""
from cp4_helpers import proj  # noqa: F401


def locs(refs):
    return [(r["module_path"], r["line"], r["column"], r["is_definition"]) for r in refs]


VAR_SRC = (
    "x = 1\n"              # 1
    "print(x)\n"           # 2
    "def f():\n"           # 3
    "    x = 3\n"          # 4  local, unrelated
    "    return x\n"       # 5
    "y = x + 1\n"          # 6
)


def test_file_scope_variable_excludes_shadowing_local(proj):
    refs = proj.references(VAR_SRC.replace("print(x)", "print(<|>x)"))
    assert locs(refs) == [
        ("main.py", 1, 0, True),
        ("main.py", 2, 6, False),
        ("main.py", 6, 4, False),
    ]


def test_from_definition_site(proj):
    refs = proj.references("<|>" + VAR_SRC)
    assert [(r["line"], r["column"]) for r in refs] == [(1, 0), (2, 6), (6, 4)]


def test_local_variable_references(proj):
    src = VAR_SRC.replace("    return x", "    return <|>x")
    refs = proj.references(src)
    assert locs(refs) == [("main.py", 4, 4, True), ("main.py", 5, 11, False)]


def test_function_and_class_definitions(proj):
    src = (
        "def helper():\n"      # 1
        "    pass\n"           # 2
        "class K:\n"           # 3
        "    pass\n"           # 4
        "helper()\n"           # 5
        "k = K()\n"            # 6
        "<|>helper()\n"        # 7
    )
    refs = proj.references(src)
    assert locs(refs) == [
        ("main.py", 1, 4, True),
        ("main.py", 5, 0, False),
        ("main.py", 7, 0, False),
    ]
    refs = proj.references(src.replace("<|>", "").replace("k = K()", "k = <|>K()"))
    assert locs(refs) == [("main.py", 3, 6, True), ("main.py", 6, 4, False)]


def test_import_is_definition(proj):
    refs = proj.references("import os\nprint(os.sep)\n<|>os.getcwd()\n")
    assert locs(refs) == [
        ("main.py", 1, 7, True),
        ("main.py", 2, 6, False),
        ("main.py", 3, 0, False),
    ]


def test_parameter_references(proj):
    src = "def f(arg):\n    a = arg\n    return <|>arg\n"
    refs = proj.references(src)
    assert locs(refs) == [
        ("main.py", 1, 6, True),
        ("main.py", 2, 8, False),
        ("main.py", 3, 11, False),
    ]


def setup_project(proj):
    proj.write("helper.py", "def util():\n    pass\n")                     # util at (1,4)
    proj.write("other.py", "def util():\n    pass\nutil()\n")              # unrelated
    proj.write("user.py", "import helper\nhelper.util()\n")               # util at (2,7)


MAIN = "from helper import util\n<|>util()\n"


def test_default_scope_is_file(proj):
    setup_project(proj)
    refs = proj.references(MAIN)
    assert all(r["module_path"] == "main.py" for r in refs)
    assert locs(refs) == [("main.py", 1, 19, True), ("main.py", 2, 0, False)]


def test_explicit_file_scope(proj):
    setup_project(proj)
    refs = proj.references(MAIN, "--scope", "file")
    assert locs(refs) == [("main.py", 1, 19, True), ("main.py", 2, 0, False)]


def test_project_scope_same_symbol_only(proj):
    setup_project(proj)
    refs = proj.references(MAIN, "--scope", "project")
    assert locs(refs) == [
        ("helper.py", 1, 4, True),
        ("main.py", 1, 19, True),
        ("main.py", 2, 0, False),
        ("user.py", 2, 7, False),
    ]


def test_project_scope_from_definition_file(proj):
    setup_project(proj)
    proj.write("main.py", MAIN.replace("<|>", ""))
    refs = proj.references("def <|>util():\n    pass\n", "--scope", "project", rel="helper.py")
    got = locs(refs)
    assert ("helper.py", 1, 4, True) in got
    assert ("main.py", 2, 0, False) in got
    assert ("user.py", 2, 7, False) in got
    assert not any(r[0] == "other.py" for r in got)
    assert got == sorted(got, key=lambda r: (r[0], r[1], r[2]))
