"""Extra checks for checkpoint 4 behaviour not covered by the main suite."""
from conftest import ok, run_sith
from test_project import write_tree

SRC = ("class C:\n"                                  # 1
       "    def __init__(self, v):\n"                # 2
       "        self.v = v\n"                        # 3
       "    def get(self):\n"                        # 4
       "        return self.v\n"                     # 5
       "c = C(3)\n"                                  # 6
       "c.v\n"                                       # 7
       "def g(x):\n"                                 # 8
       "    return [x for x in range(3)]\n")         # 9


def run(root, *args):
    write_tree(root, {"m.py": SRC})
    return ok(run_sith(*args, "--project", root, cwd=root)).data


def test_references_instance_attribute(tmp_path):
    out = run(tmp_path, "references", tmp_path / "m.py", 7, 2)["references"]
    assert [(r["line"], r["column"], r["is_definition"]) for r in out] == [
        (3, 13, True), (5, 20, False), (7, 2, False)]


def test_references_comprehension_variable_is_separate_scope(tmp_path):
    out = run(tmp_path, "references", tmp_path / "m.py", 8, 6)["references"]
    assert [(r["line"], r["column"]) for r in out] == [(8, 6)]


def test_signature_builtin_function(tmp_path):
    write_tree(tmp_path, {"b.py": "sorted([1], )\n"})
    s = ok(run_sith("signatures", tmp_path / "b.py", 1, len("sorted([1], "),
                    cwd=tmp_path)).data["signatures"]
    assert [x["name"] for x in s] == ["sorted"]
    assert s[0]["params"][0] == "iterable"


def test_unknown_command_is_usage_error(tmp_path):
    write_tree(tmp_path, {"m.py": SRC})
    r = run_sith("names", tmp_path / "m.py", "--fuzzy", cwd=tmp_path)
    assert r.returncode == 1
