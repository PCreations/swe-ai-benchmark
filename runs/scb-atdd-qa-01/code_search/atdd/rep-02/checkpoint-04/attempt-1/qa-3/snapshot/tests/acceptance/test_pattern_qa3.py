"""QA round 3 regressions for checkpoint 3 (pattern rules)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file)],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    return [json.loads(l) for l in out.splitlines() if l]


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def pos(line, col):
    return {"line": line, "col": col}


def caps(r):
    return {k: v["text"] for k, v in r["captures"].items()}


# ------------------------------------------------------------ optional metavar

def test_optional_import_alias_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "import os\nimport os as o\nfrom m import a\nfrom m import a as b\n")
    rules = [
        {"id": "imp", "kind": "pattern", "pattern": "import $M as $N?", "languages": ["python"]},
        {"id": "fimp", "kind": "pattern", "pattern": "from $M import $A as $B?", "languages": ["python"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["rule_id"], r["start"], r["end"], r["match"], caps(r)) for r in results] == [
        ("imp", pos(1, 1), pos(1, 10), "import os", {"$M": "os"}),
        ("imp", pos(2, 1), pos(2, 15), "import os as o", {"$M": "os", "$N": "o"}),
        ("fimp", pos(3, 1), pos(3, 16), "from m import a", {"$A": "a", "$M": "m"}),
        ("fimp", pos(4, 1), pos(4, 21), "from m import a as b", {"$A": "a", "$B": "b", "$M": "m"}),
    ]


def test_optional_except_alias_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "try:\n    pass\nexcept E:\n    pass\ntry:\n    pass\nexcept E as e:\n    pass\n")
    rules = [{"id": "exc", "kind": "pattern", "pattern": "try:\n    pass\nexcept $E as $N?:\n    pass",
              "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["start"], r["end"], caps(r)) for r in results] == [
        (pos(1, 1), pos(4, 9), {"$E": "E"}),
        (pos(5, 1), pos(8, 9), {"$E": "E", "$N": "e"}),
    ]


def test_optional_catch_binding_javascript(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "b.js", "try {} catch (e) {}\ntry {} catch {}\n")
    rules = [{"id": "c", "kind": "pattern", "pattern": "try {} catch ($E?) {}", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["start"], r["end"], r["match"], caps(r)) for r in results] == [
        (pos(1, 1), pos(1, 20), "try {} catch (e) {}", {"$E": "e"}),
        (pos(2, 1), pos(2, 16), "try {} catch {}", {}),
    ]


# ------------------------------------------------------------ language filtering

def test_language_filtering_logical_and_is_expression_in_cpp_and_js(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "if x and y:\n    pass\n")
    write(repo / "b.js", "if (x && y) {}\n")
    write(repo / "c.cpp", "void m() {\n  if (x && y) {}\n}\n")
    rules = [{"id": "and", "kind": "pattern", "pattern": "$A && $B", "languages": ["cpp", "javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["file"], r["language"], r["start"], r["end"], r["match"], caps(r)) for r in results] == [
        ("b.js", "javascript", pos(1, 5), pos(1, 11), "x && y", {"$A": "x", "$B": "y"}),
        ("c.cpp", "cpp", pos(2, 7), pos(2, 13), "x && y", {"$A": "x", "$B": "y"}),
    ]

