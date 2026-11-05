import json
import os
import subprocess
import sys

SITH = os.path.join(os.path.dirname(__file__), "..", "..", "sith.py")


def sith(*args, cwd=None):
    return subprocess.run([sys.executable, SITH, *[str(a) for a in args]],
                          capture_output=True, cwd=cwd)


def test_namespace_attributes_completion(tmp_path):
    ns = tmp_path / "ns.json"
    ns.write_text(json.dumps([{"np": {"type": "module", "attributes": ["array", "arange", "zeros"]}}]))
    src = tmp_path / "m.py"
    src.write_text("np.ar\n")
    proc = sith("complete", src, 1, 5, "--interpreter", "--namespaces", ns)
    assert proc.returncode == 0, proc.stderr
    assert [c["name"] for c in json.loads(proc.stdout)["completions"]] == ["arange", "array"]


def test_project_config_setting_used_and_cli_overrides(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps({"case_insensitive": False}))
    src = tmp_path / "m.py"
    src.write_text("Zqval = 1\nzqval = 2\nzqv\n")
    out = json.loads(sith("complete", src, 3, 3).stdout)["completions"]
    assert [c["name"] for c in out] == ["zqval"]
    out = json.loads(sith("complete", src, 3, 3, "--setting", "case_insensitive=true").stdout)
    assert [c["name"] for c in out["completions"]] == ["Zqval", "zqval"]


def test_context_on_def_header_is_outer_scope(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("class A:\n    def m(self):\n        pass\n")
    out = json.loads(sith("context", src, 2, 8).stdout)["context"]
    assert out == [{"name": "A", "type": "class", "line": 1, "column": 0}]


def test_namespaces_file_must_be_array(tmp_path):
    ns = tmp_path / "ns.json"
    ns.write_text("{}")
    src = tmp_path / "m.py"
    src.write_text("x\n")
    proc = sith("infer", src, 1, 0, "--interpreter", "--namespaces", ns)
    assert proc.returncode == 1 and proc.stdout == b""
