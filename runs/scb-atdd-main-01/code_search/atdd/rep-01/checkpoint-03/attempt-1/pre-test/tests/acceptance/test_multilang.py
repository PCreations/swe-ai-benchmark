"""Acceptance tests for checkpoint 2: JavaScript and C++ support."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 30


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def write(base, rel, content):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return p


def m(rule_id, file, lang, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


SPEC_RULES = [
    {"id": "todo", "kind": "exact", "pattern": "TODO:"},
    {"id": "printf", "kind": "regex", "pattern": "\\bprintf\\s*\\(", "languages": ["cpp"]},
    {"id": "console-log", "kind": "regex", "pattern": "console\\.log\\s*\\(", "languages": ["javascript"]},
]


def build_spec_repo(repo):
    write(repo, "main.py", "TODO: fix\nprintf('x')\nconsole.log('x')\n")
    js_lines = ["// header", "function f() {", "  return 1;", "}", "  console.log('hi');", "printf('no');"]
    write(repo, "app.js", "\n".join(js_lines) + "\n")
    cpp_lines = ["#include <cstdio>"] + ["// filler"] * 40 + ["  printf(\"x\");", "console.log(1);"]
    write(repo, "src/engine.cpp", "\n".join(cpp_lines) + "\n")


def test_spec_example(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    proc = run(repo, SPEC_RULES, tmp_path)
    assert proc.returncode == 0, proc.stderr
    # The spec example lists these lines in a non-sorted order; output is
    # ordered by (file, line, col, rule_id) as established in checkpoint 1
    # and required by test_mixed_rules_ordering_across_languages.
    assert parse(proc) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("todo", "main.py", "python", 1, 1, 1, 6, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


EXT_LANG = [
    ("py", "python"),
    ("js", "javascript"),
    ("mjs", "javascript"),
    ("cjs", "javascript"),
    ("cc", "cpp"),
    ("cpp", "cpp"),
    ("cxx", "cpp"),
    ("hh", "cpp"),
    ("hpp", "cpp"),
    ("hxx", "cpp"),
]


@pytest.mark.parametrize("ext,lang", EXT_LANG)
def test_extension_maps_to_language(tmp_path, ext, lang):
    repo = tmp_path / "repo"
    write(repo, f"dir/file.{ext}", "x token\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", f"dir/file.{ext}", lang, 1, 3, 1, 8, "token")]


def test_all_extensions_together_sorted(tmp_path):
    repo = tmp_path / "repo"
    for ext, _ in EXT_LANG:
        write(repo, f"f.{ext}", "token\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    expected = [m("r", f"f.{ext}", lang, 1, 1, 1, 6, "token")
                for ext, lang in sorted(EXT_LANG)]
    assert parse(proc) == expected


@pytest.mark.parametrize("name", [
    "a.ts", "a.jsx", "a.tsx", "a.c", "a.h", "a.hxx.bak", "a.json", "a.txt",
    "js", "cpp", "a.cppx", "a.c++",
])
def test_unsupported_extensions_ignored(tmp_path, name):
    repo = tmp_path / "repo"
    write(repo, name, "token\n")
    write(repo, "keep.js", "token\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "keep.js", "javascript", 1, 1, 1, 6, "token")]


def test_rule_without_languages_applies_to_all(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "# NOTE\n")
    write(repo, "b.js", "// NOTE\n")
    write(repo, "c.cpp", "/* NOTE */\n")
    write(repo, "d.hpp", "NOTE\n")
    proc = run(repo, [{"id": "n", "kind": "exact", "pattern": "NOTE"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("n", "a.py", "python", 1, 3, 1, 7, "NOTE"),
        m("n", "b.js", "javascript", 1, 4, 1, 8, "NOTE"),
        m("n", "c.cpp", "cpp", 1, 4, 1, 8, "NOTE"),
        m("n", "d.hpp", "cpp", 1, 1, 1, 5, "NOTE"),
    ]


def _three_lang_repo(repo):
    write(repo, "a.py", "hit\n")
    write(repo, "b.mjs", "hit\n")
    write(repo, "c.cc", "hit\n")


def test_languages_javascript_only(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "hit", "languages": ["javascript"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "b.mjs", "javascript", 1, 1, 1, 4, "hit")]


def test_languages_cpp_only(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "hit", "languages": ["cpp"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "c.cc", "cpp", 1, 1, 1, 4, "hit")]


def test_languages_python_only_excludes_others(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "hit", "languages": ["python"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", "python", 1, 1, 1, 4, "hit")]


def test_languages_subset_of_two(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "h.t", "languages": ["python", "cpp"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.py", "python", 1, 1, 1, 4, "hit"),
        m("r", "c.cc", "cpp", 1, 1, 1, 4, "hit"),
    ]


def test_languages_all_three_explicit(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    rules = [{"id": "r", "kind": "exact", "pattern": "hit",
              "languages": ["cpp", "javascript", "python"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.py", "python", 1, 1, 1, 4, "hit"),
        m("r", "b.mjs", "javascript", 1, 1, 1, 4, "hit"),
        m("r", "c.cc", "cpp", 1, 1, 1, 4, "hit"),
    ]


def test_unknown_language_is_rejected(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    rules = [{"id": "r", "kind": "exact", "pattern": "hit", "languages": ["ruby"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_regex_flags_on_cpp_multiline(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "src/x.hxx", "#pragma once\nNAMESPACE foo {\nint a;\n}\n")
    rules = [{"id": "ns", "kind": "regex", "pattern": "^namespace \\w+ \\{.*?^\\}",
              "regex_flags": ["i", "m", "s"], "languages": ["cpp"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("ns", "src/x.hxx", "cpp", 2, 1, 4, 2, "NAMESPACE foo {\nint a;\n}"),
    ]


def test_mixed_rules_ordering_across_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "lib/util.cjs", "var x = require('x'); // FIXME\n")
    write(repo, "lib/util.cpp", "int x; // FIXME\n")
    write(repo, "Main.py", "x = 1  # FIXME\n")
    rules = [
        {"id": "z-fixme", "kind": "exact", "pattern": "FIXME"},
        {"id": "a-fixme", "kind": "regex", "pattern": "FIX\\w+", "languages": ["javascript", "cpp"]},
        {"id": "req", "kind": "regex", "pattern": "require\\(", "languages": ["javascript"]},
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("z-fixme", "Main.py", "python", 1, 10, 1, 15, "FIXME"),
        m("req", "lib/util.cjs", "javascript", 1, 9, 1, 17, "require("),
        m("a-fixme", "lib/util.cjs", "javascript", 1, 26, 1, 31, "FIXME"),
        m("z-fixme", "lib/util.cjs", "javascript", 1, 26, 1, 31, "FIXME"),
        m("a-fixme", "lib/util.cpp", "cpp", 1, 11, 1, 16, "FIXME"),
        m("z-fixme", "lib/util.cpp", "cpp", 1, 11, 1, 16, "FIXME"),
    ]


def test_encoding_option_applies_to_js_and_cpp(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.js", b"s = 'caf\xe9';\n")
    write(repo, "b.cpp", b"// caf\xe9\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "café"}]
    proc = run(repo, rules, tmp_path, extra_args=("--encoding", "latin-1"))
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.js", "javascript", 1, 6, 1, 10, "café"),
        m("r", "b.cpp", "cpp", 1, 4, 1, 8, "café"),
    ]
    proc2 = run(repo, rules, tmp_path)
    assert proc2.returncode == 0
    assert parse(proc2) == []
