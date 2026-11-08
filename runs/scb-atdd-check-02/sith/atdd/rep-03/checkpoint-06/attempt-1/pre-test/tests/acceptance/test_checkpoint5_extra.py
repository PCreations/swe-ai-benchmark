"""Extra checkpoint 5 tests: refactoring edge cases."""
import json

from conftest import run_sith
from test_checkpoint5 import exec_out, ok_json, run, root  # noqa: F401


def test_rename_keeps_import_alias(root):
    files = {"helper.py": "def make():\n    return 1\n",
             "main.py": "from helper import make as mk\nmk()\n"}
    d = ok_json(run(root, "rename", files, "helper.py", 1, 4, "--new-name", "build"))
    assert d["changed_files"]["main.py"] == "from helper import build as mk\nmk()\n"


def test_rename_submodule(root):
    files = {"pkg/__init__.py": "", "pkg/sub.py": "def g():\n    return 1\n",
             "main.py": "import pkg.sub\npkg.sub.g()\n"}
    d = ok_json(run(root, "rename", files, "main.py", 1, 11, "--new-name", "sub2"))
    assert d["renames"] == {"pkg/sub.py": "pkg/sub2.py"}
    assert d["changed_files"]["main.py"] == "import pkg.sub2\npkg.sub2.g()\n"


def test_extract_function_from_method_runs(root):
    src = ("class K:\n"
           "    def m(self, a):\n"
           "        b = a + 1\n"
           "        c = b * self.k\n"
           "        return c\n"
           "    k = 3\n"
           "\n"
           "print(K().m(1))\n")
    d = ok_json(run(root, "extract-function", {"m.py": src}, "m.py", 3, 8,
                    "--until", "4:22", "--name", "calc"))
    assert exec_out(d["changed_files"]["m.py"]) == [(6,)]


def test_extract_function_rejects_return(root):
    src = "def f(a):\n    b = a\n    return b\n"
    r = run(root, "extract-function", {"m.py": src}, "m.py", 2, 4,
            "--until", "3:12", "--name", "g")
    assert r.returncode == 1
    assert "changed_files" not in r.stdout


def test_inline_tuple_value_gets_parens(root):
    src = "t = 1, 2\nprint(t)\n"
    d = ok_json(run(root, "inline", {"m.py": src}, "m.py", 2, 6))
    assert exec_out(d["changed_files"]["m.py"]) == [((1, 2),)]


def test_errors_message_fields(root):
    (root / "m.py").write_text("def f(:\n")
    r = run_sith("errors", root / "m.py", cwd=root)
    assert r.returncode == 0
    errs = json.loads(r.stdout)["errors"]
    assert errs and errs[0]["line"] == 1
