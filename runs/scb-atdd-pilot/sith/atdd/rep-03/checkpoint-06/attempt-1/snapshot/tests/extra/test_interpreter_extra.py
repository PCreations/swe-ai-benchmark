"""Additional checks for interpreter mode, settings and context."""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def sith(*args):
    return subprocess.run([sys.executable, SITH, *[str(a) for a in args]],
                          capture_output=True, cwd=ROOT, timeout=60)


def test_invalid_namespaces_file_fails(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("x\n")
    ns = tmp_path / "ns.json"
    ns.write_text("{not json")
    proc = sith("complete", src, 1, 1, "--interpreter", "--namespaces", ns)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_infer_on_number_literal_is_empty(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("y = 12\n")
    proc = sith("infer", src, 1, 4)
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"definitions": []}


def test_context_blank_indented_line_inside_function(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("def f():\n    a = 1\n    \n    return a\n")
    proc = sith("context", src, 3, 4)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["context"] == [
        {"name": "f", "type": "function", "line": 1, "column": 0}]


def test_runtime_attribute_not_used_when_static_name_exists(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("import os\nos.zz\n")
    ns = tmp_path / "ns.json"
    ns.write_text(json.dumps([{"os": {"type": "module", "attributes": ["zzfake"]}}]))
    proc = sith("complete", src, 2, 5, "--interpreter", "--namespaces", ns)
    assert proc.returncode == 0
    assert "zzfake" not in [c["name"] for c in json.loads(proc.stdout)["completions"]]
