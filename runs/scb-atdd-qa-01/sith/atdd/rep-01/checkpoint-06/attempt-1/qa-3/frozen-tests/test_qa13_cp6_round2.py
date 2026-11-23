"""QA round 2 (checkpoint 6) reproductions.

* env info: a Python answering the probe with pretty-printed (multi-line)
  JSON had its reported prefix ignored (the env directory was guessed).
* runtime attribute completion: attributes listed in a namespace entry must
  report the namespace type and ``"{type} (runtime)"``.
* smart_sys_path: a file inside a package can import the package by its
  full name (the parent of the outermost package is an import root); this
  is disabled by ``smart_sys_path=false``.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def run(args, cwd):
    return subprocess.run([sys.executable, SITH] + [str(a) for a in args],
                          capture_output=True, text=True, timeout=50,
                          cwd=str(cwd), stdin=subprocess.DEVNULL)


def run_json(args, cwd):
    proc = run(args, cwd)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(os.name == "nt", reason="shell script executable")
def test_env_info_reports_prefix_from_multiline_probe_answer(tmp_path):
    exe = tmp_path / "venv" / "bin" / "python"
    exe.parent.mkdir(parents=True)
    exe.write_text(
        "#!/bin/sh\ncat <<'J'\n{\n  \"version\": \"3.11.6\",\n"
        "  \"prefix\": \"/tmp/fakevenv\",\n  \"base_prefix\": \"/usr\",\n"
        "  \"sys_path\": [\"/tmp/fakevenv/lib\"]\n}\nJ\n", encoding="utf-8")
    exe.chmod(0o755)
    data = run_json(["env", "info", exe], tmp_path)
    info = data.get("environment", data) if isinstance(data, dict) else data
    assert info["prefix"] == "/tmp/fakevenv"
    assert info["version"] == "3.11.6"
    assert info["sys_path"] == ["/tmp/fakevenv/lib"]
    assert info["is_virtualenv"] is True


def test_runtime_attribute_completion_uses_namespace_type(tmp_path):
    src = tmp_path / "a.py"
    src.write_text("df.\n", encoding="utf-8")
    ns = tmp_path / "ns.json"
    ns.write_text(json.dumps([{"df": {"type": "DataFrame",
                                      "module": "nonexistent_mod_xyz",
                                      "attributes": ["head", "shape"]}}]),
                  encoding="utf-8")
    data = run_json(["complete", src, 1, 3, "--interpreter",
                     "--namespaces", ns], tmp_path)
    comps = {c["name"]: c for c in data["completions"]}
    assert set(comps) == {"head", "shape"}
    for c in comps.values():
        assert c["type"] == "DataFrame"
        assert c["description"] == "DataFrame (runtime)"


def test_smart_sys_path_package_parent_is_import_root(tmp_path):
    pkg = tmp_path / "proj" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "consts.py").write_text("VALUE = 1\n", encoding="utf-8")
    main = pkg / "main.py"
    main.write_text("from pkg import consts\nconsts.VA\n", encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    on = run_json(["complete", main, 2, 9, "--setting", "smart_sys_path=true"],
                  other)
    assert "VALUE" in [c["name"] for c in on["completions"]]
    default = run_json(["complete", main, 2, 9], other)
    assert "VALUE" in [c["name"] for c in default["completions"]]
    off = run_json(["complete", main, 2, 9, "--setting",
                    "smart_sys_path=false"], other)
    assert off["completions"] == []
