"""Acceptance tests for checkpoint 2: JavaScript and C++ support."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parents[2] / "code_search.py"


def run(root, rules, tmp_path, extra=()):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROG), str(root), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=50,
    )


def parse(proc):
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def make_tree(tmp_path, files):
    root = tmp_path / "repo"
    root.mkdir()
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
    return root


def m(rule_id, file, lang, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


NEEDLE = {"id": "n", "kind": "exact", "pattern": "needle"}

SPEC_RULES = [
    {"id": "todo", "kind": "exact", "pattern": "TODO:"},
    {"id": "printf", "kind": "regex", "pattern": "\\bprintf\\s*\\(", "languages": ["cpp"]},
    {
        "id": "console-log",
        "kind": "regex",
        "pattern": "console\\.log\\s*\\(",
        "languages": ["javascript"],
    },
]


def test_spec_example(tmp_path):
    engine = "\n" * 41 + '  printf("hi");\n'
    root = make_tree(
        tmp_path,
        {
            "main.py": "TODO: fix\nprint('x')\n",
            "app.js": "// a\n// b\n// c\nfunction f() {\n  console.log('x');\n}\n",
            "src/engine.cpp": engine,
        },
    )
    proc = run(root, SPEC_RULES, tmp_path)
    assert proc.returncode == 0, proc.stderr
    # The spec's sample output lists src/engine.cpp before main.py, which
    # contradicts the established ordering (file path, line, col, rule_id) that
    # this specification does not change and that other tests here enforce.
    assert parse(proc) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("todo", "main.py", "python", 1, 1, 1, 6, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


@pytest.mark.parametrize("ext", [".js", ".mjs", ".cjs"])
def test_javascript_extensions(tmp_path, ext):
    root = make_tree(tmp_path, {"f" + ext: "x needle\n"})
    proc = run(root, [NEEDLE], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("n", "f" + ext, "javascript", 1, 3, 1, 9, "needle")]


@pytest.mark.parametrize("ext", [".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"])
def test_cpp_extensions(tmp_path, ext):
    root = make_tree(tmp_path, {"f" + ext: "x needle\n"})
    proc = run(root, [NEEDLE], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("n", "f" + ext, "cpp", 1, 3, 1, 9, "needle")]


def test_unlisted_extensions_ignored(tmp_path):
    root = make_tree(
        tmp_path,
        {
            "a.c": "needle\n",
            "b.h": "needle\n",
            "c.ts": "needle\n",
            "d.jsx": "needle\n",
            "e.json": "needle\n",
            "f.c++": "needle\n",
            "g.txt": "needle\n",
            "h.cpp.bak": "needle\n",
            "ok.cpp": "needle\n",
        },
    )
    proc = run(root, [NEEDLE], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("n", "ok.cpp", "cpp", 1, 1, 1, 7, "needle")]


def test_default_languages_all_three(tmp_path):
    root = make_tree(
        tmp_path,
        {"a.py": "needle\n", "b.js": "needle\n", "c.hpp": "needle\n"},
    )
    proc = run(root, [NEEDLE], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("n", "a.py", "python", 1, 1, 1, 7, "needle"),
        m("n", "b.js", "javascript", 1, 1, 1, 7, "needle"),
        m("n", "c.hpp", "cpp", 1, 1, 1, 7, "needle"),
    ]


FILES3 = {"a.py": "needle\n", "b.mjs": "needle\n", "c.cc": "needle\n"}


@pytest.mark.parametrize(
    "langs,expected",
    [
        (["python"], [("a.py", "python")]),
        (["javascript"], [("b.mjs", "javascript")]),
        (["cpp"], [("c.cc", "cpp")]),
        (["javascript", "cpp"], [("b.mjs", "javascript"), ("c.cc", "cpp")]),
        (["cpp", "python"], [("a.py", "python"), ("c.cc", "cpp")]),
        (
            ["python", "javascript", "cpp"],
            [("a.py", "python"), ("b.mjs", "javascript"), ("c.cc", "cpp")],
        ),
    ],
)
def test_language_filtering(tmp_path, langs, expected):
    root = make_tree(tmp_path, FILES3)
    rule = dict(NEEDLE, languages=langs)
    proc = run(root, [rule], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("n", f, lang, 1, 1, 1, 7, "needle") for f, lang in expected]


def test_mixed_rules_ordering_across_languages(tmp_path):
    root = make_tree(
        tmp_path,
        {
            "z.py": "needle\n",
            "lib/util.cxx": "int needle = 0;\n",
            "lib/index.cjs": "const needle = 1;\n",
            "A.js": "needle();\n",
        },
    )
    rules = [
        {"id": "js-only", "kind": "exact", "pattern": "needle", "languages": ["javascript"]},
        {"id": "all", "kind": "exact", "pattern": "needle"},
        {"id": "cpp-only", "kind": "regex", "pattern": "int\\s+\\w+", "languages": ["cpp"]},
    ]
    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("all", "A.js", "javascript", 1, 1, 1, 7, "needle"),
        m("js-only", "A.js", "javascript", 1, 1, 1, 7, "needle"),
        m("all", "lib/index.cjs", "javascript", 1, 7, 1, 13, "needle"),
        m("js-only", "lib/index.cjs", "javascript", 1, 7, 1, 13, "needle"),
        m("cpp-only", "lib/util.cxx", "cpp", 1, 1, 1, 11, "int needle"),
        m("all", "lib/util.cxx", "cpp", 1, 5, 1, 11, "needle"),
        m("all", "z.py", "python", 1, 1, 1, 7, "needle"),
    ]


def test_cpp_multiline_regex(tmp_path):
    src = "#include <cstdio>\nint main() {\n  return 0;\n}\n"
    root = make_tree(tmp_path, {"m.cpp": src})
    rules = [{"id": "body", "kind": "regex", "pattern": "\\{.*?\\}", "regex_flags": ["s"]}]
    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("body", "m.cpp", "cpp", 2, 12, 4, 2, "{\n  return 0;\n}")]


def test_js_encoding_and_undecodable_skip(tmp_path):
    root = make_tree(
        tmp_path,
        {
            "good.js": "const s = 'café';\n".encode("latin-1"),
            "bad.cpp": b"\xff\xfe needle \x80\n",
        },
    )
    rules = [{"id": "cafe", "kind": "exact", "pattern": "café"}, NEEDLE]
    proc = run(root, rules, tmp_path, extra=["--encoding", "latin-1"])
    assert proc.returncode == 0, proc.stderr
    out = parse(proc)
    assert m("cafe", "good.js", "javascript", 1, 12, 1, 16, "café") in out

    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == []


@pytest.mark.parametrize("bad", [["java"], ["JavaScript"], ["c++"], ["js"], ["CPP"]])
def test_invalid_language_rejected(tmp_path, bad):
    root = make_tree(tmp_path, {"a.js": "needle\n"})
    rule = dict(NEEDLE, languages=bad)
    proc = run(root, [rule], tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""
