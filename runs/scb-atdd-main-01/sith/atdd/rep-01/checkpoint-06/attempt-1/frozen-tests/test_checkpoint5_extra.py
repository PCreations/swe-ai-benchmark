"""Additional checks for checkpoint 5 refactorings."""
import json

from conftest import run_sith


def _json(r):
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return json.loads(r.stdout)


def test_inline_unary_base_of_power_gets_parens(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("z = -2\nprint(z ** 2)\n")
    data = _json(run_sith("inline", p, 1, 0, "--project", tmp_path, cwd=tmp_path))
    assert data["changed_files"] == {"m.py": "print((-2) ** 2)\n"}


def test_extract_function_from_method_goes_before_class(tmp_path):
    p = tmp_path / "k.py"
    p.write_text("class K:\n    def m(self, a):\n        b = a * 2\n        c = b + 1\n"
                 "        return c\n\nprint(K().m(1))\n")
    data = _json(run_sith("extract-function", p, 3, 0, "--until", "4:17", "--name", "calc",
                          "--project", tmp_path, cwd=tmp_path))
    new = data["changed_files"]["k.py"]
    assert new.startswith("def calc(a):\n")
    assert "        c = calc(a)\n" in new


def test_rename_module_updates_dotted_attribute_usage(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "mod.py").write_text("X = 1\n")
    p = tmp_path / "u.py"
    p.write_text("import pkg.mod\nprint(pkg.mod.X)\n")
    data = _json(run_sith("rename", p, 1, 11, "--new-name", "mod2", "--project", tmp_path,
                          cwd=tmp_path))
    assert data["renames"] == {"pkg/mod.py": "pkg/mod2.py"}
    assert data["changed_files"] == {"u.py": "import pkg.mod2\nprint(pkg.mod2.X)\n"}


def test_errors_reports_unclosed_paren(tmp_path):
    p = tmp_path / "e.py"
    p.write_text("x = (1,\n")
    data = _json(run_sith("errors", p, cwd=tmp_path))
    assert len(data["errors"]) == 1
    assert data["errors"][0]["line"] == 1
