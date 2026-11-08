"""Acceptance tests for JavaScript and C++ support (checkpoint 2)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"


def run(tmp_path, files, rules, extra_args=()):
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        cwd=str(tmp_path),
        timeout=60,
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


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
    {
        "id": "console-log",
        "kind": "regex",
        "pattern": "console\\.log\\s*\\(",
        "languages": ["javascript"],
    },
]


def test_spec_example(tmp_path):
    engine = "".join("// line %d\n" % i for i in range(1, 42)) + '  printf("x");\n'
    files = {
        "main.py": "TODO: fix\n",
        "app.js": "\n\n\n\n  console.log('hi');\n",
        "src/engine.cpp": engine,
    }
    got = parse(run(tmp_path, files, SPEC_RULES))
    # The spec's example listing shows these three matches in rule_id order,
    # which contradicts the ordering established in checkpoint 1 (file path,
    # line, col, rule_id) and reaffirmed by
    # test_mixed_rules_ordering_across_languages. The matches are the spec's;
    # only their order follows the established file-path ordering.
    assert got == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("todo", "main.py", "python", 1, 1, 1, 6, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


def test_spec_example_raw_output_format(tmp_path):
    files = {"app.js": "  console.log(1)\n"}
    proc = run(tmp_path, files, SPEC_RULES)
    assert proc.returncode == 0
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert list(obj.keys()) == ["rule_id", "file", "language", "start", "end", "match"]
    assert obj["language"] == "javascript"


@pytest.mark.parametrize(
    "name,lang",
    [
        ("a.py", "python"),
        ("a.js", "javascript"),
        ("a.mjs", "javascript"),
        ("a.cjs", "javascript"),
        ("a.cc", "cpp"),
        ("a.cpp", "cpp"),
        ("a.cxx", "cpp"),
        ("a.hh", "cpp"),
        ("a.hpp", "cpp"),
        ("a.hxx", "cpp"),
    ],
)
def test_each_extension_maps_to_language(tmp_path, name, lang):
    got = parse(run(tmp_path, {name: "TOKEN\n"}, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]))
    assert got == [m("t", name, lang, 1, 1, 1, 6, "TOKEN")]


def test_unsupported_extensions_ignored(tmp_path):
    files = {
        "a.js": "TOKEN\n",
        "b.ts": "TOKEN\n",
        "c.jsx": "TOKEN\n",
        "d.c": "TOKEN\n",
        "e.h": "TOKEN\n",
        "f.json": "TOKEN\n",
        "g.cpp.bak": "TOKEN\n",
        "h.kt": "TOKEN\n",  # was h.java; .java is a supported extension since checkpoint 5
        "i.txt": "TOKEN\n",
    }
    got = parse(run(tmp_path, files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]))
    assert got == [m("t", "a.js", "javascript", 1, 1, 1, 6, "TOKEN")]


def test_rule_without_languages_applies_to_all_three(tmp_path):
    files = {"a.py": "X\n", "b.js": "X\n", "c.cpp": "X\n"}
    got = parse(run(tmp_path, files, [{"id": "x", "kind": "exact", "pattern": "X"}]))
    assert got == [
        m("x", "a.py", "python", 1, 1, 1, 2, "X"),
        m("x", "b.js", "javascript", 1, 1, 1, 2, "X"),
        m("x", "c.cpp", "cpp", 1, 1, 1, 2, "X"),
    ]


@pytest.mark.parametrize(
    "langs,expected_files",
    [
        (["python"], ["a.py"]),
        (["javascript"], ["b.mjs"]),
        (["cpp"], ["c.hpp"]),
        (["javascript", "cpp"], ["b.mjs", "c.hpp"]),
        (["python", "javascript", "cpp"], ["a.py", "b.mjs", "c.hpp"]),
    ],
)
def test_language_filtering(tmp_path, langs, expected_files):
    files = {"a.py": "X\n", "b.mjs": "X\n", "c.hpp": "X\n"}
    got = parse(run(tmp_path, files, [{"id": "x", "kind": "exact", "pattern": "X", "languages": langs}]))
    assert [r["file"] for r in got] == expected_files


def test_mixed_rules_ordering_across_languages(tmp_path):
    files = {
        "lib/util.cc": "int b = 0; // NOTE\nNOTE\n",
        "index.cjs": "NOTE NOTE\n",
        "z.py": "NOTE\n",
    }
    rules = [
        {"id": "b-note", "kind": "exact", "pattern": "NOTE", "languages": ["cpp", "javascript"]},
        {"id": "a-note", "kind": "regex", "pattern": "NOTE"},
    ]
    got = parse(run(tmp_path, files, rules))
    assert got == [
        m("a-note", "index.cjs", "javascript", 1, 1, 1, 5, "NOTE"),
        m("b-note", "index.cjs", "javascript", 1, 1, 1, 5, "NOTE"),
        m("a-note", "index.cjs", "javascript", 1, 6, 1, 10, "NOTE"),
        m("b-note", "index.cjs", "javascript", 1, 6, 1, 10, "NOTE"),
        m("a-note", "lib/util.cc", "cpp", 1, 15, 1, 19, "NOTE"),
        m("b-note", "lib/util.cc", "cpp", 1, 15, 1, 19, "NOTE"),
        m("a-note", "lib/util.cc", "cpp", 2, 1, 2, 5, "NOTE"),
        m("b-note", "lib/util.cc", "cpp", 2, 1, 2, 5, "NOTE"),
        m("a-note", "z.py", "python", 1, 1, 1, 5, "NOTE"),
    ]


def test_regex_flags_in_cpp_multiline(tmp_path):
    files = {"x.cxx": "/* begin\nEND */\nint main() {}\n"}
    rules = [{"id": "c", "kind": "regex", "pattern": "/\\*.*?\\*/", "regex_flags": ["s"], "languages": ["cpp"]}]
    got = parse(run(tmp_path, files, rules))
    assert got == [m("c", "x.cxx", "cpp", 1, 1, 2, 7, "/* begin\nEND */")]


def test_encoding_applies_to_js_and_cpp(tmp_path):
    files = {"a.js": "caf\xe9\n".encode("latin-1"), "b.hh": "caf\xe9\n".encode("latin-1")}
    rules = [{"id": "e", "kind": "exact", "pattern": "caf\xe9"}]
    got = parse(run(tmp_path, files, rules, ("--encoding", "latin-1")))
    assert got == [
        m("e", "a.js", "javascript", 1, 1, 1, 5, "caf\xe9"),
        m("e", "b.hh", "cpp", 1, 1, 1, 5, "caf\xe9"),
    ]


def test_undecodable_js_file_skipped(tmp_path):
    files = {"bad.js": b"X \xff\xfe\n", "good.cpp": "X\n"}
    got = parse(run(tmp_path, files, [{"id": "x", "kind": "exact", "pattern": "X"}]))
    assert got == [m("x", "good.cpp", "cpp", 1, 1, 1, 2, "X")]
