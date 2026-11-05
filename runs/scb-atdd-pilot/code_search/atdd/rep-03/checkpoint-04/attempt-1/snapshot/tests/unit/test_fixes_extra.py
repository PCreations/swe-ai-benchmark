"""Additional selector / fix tests (beyond the acceptance suite)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))

from conftest import Runner  # noqa: E402


def test_cpp_include_selector_excludes_trailing_newline(tmp_path):
    r = Runner(tmp_path)
    r.write("a.cpp", "#include <x>\nint y;\n")
    res = r.matches([{"id": "i", "kind": "selector", "selector": "import"}])
    assert [(x["match"], x["end"]) for x in res] == [
        ("#include <x>", {"line": 1, "col": 13}),
    ]


def test_python_plain_parameters_are_selected(tmp_path):
    r = Runner(tmp_path)
    r.write("a.py", "def f(a, b=1):\n    pass\n")
    res = r.matches([{"id": "p", "kind": "selector", "selector": "parameter"}])
    assert [x["match"] for x in res] == ["a", "b=1"]


def test_unknown_placeholder_left_verbatim(tmp_path):
    r = Runner(tmp_path)
    r.write("a.py", "foo\n")
    res = r.matches([{"id": "r", "kind": "exact", "pattern": "foo",
                      "fix": {"kind": "replace", "template": "$NOPE-$MATCH"}}],
                    ["--dry-run"])
    assert res[1]["replacement"] == "$NOPE-foo"


def test_apply_preserves_crlf_and_encoding(tmp_path):
    r = Runner(tmp_path)
    path = r.write("a.py", "x = 'é'\r\nold\r\n", encoding="latin-1")
    r.matches([{"id": "r", "kind": "exact", "pattern": "old",
                "fix": {"kind": "replace", "template": "new"}}],
              ["--apply-fixes", "--encoding", "latin-1"])
    assert path.read_bytes() == "x = 'é'\r\nnew\r\n".encode("latin-1")


def test_fix_must_be_object(tmp_path):
    r = Runner(tmp_path)
    r.write("a.py", "foo\n")
    proc = r.run([{"id": "r", "kind": "exact", "pattern": "foo", "fix": "bar"}])
    assert proc.returncode != 0 and proc.stdout == b""
