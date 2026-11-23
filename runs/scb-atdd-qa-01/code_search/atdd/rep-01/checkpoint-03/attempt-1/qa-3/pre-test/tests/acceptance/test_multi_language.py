"""Acceptance tests for checkpoint 2: JavaScript and C++ support."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 30


def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def run(root: Path, rules, tmp_path: Path):
    rules_file = tmp_path / "rules_input.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root), "--rules", str(rules_file)],
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n"), f"output must end with newline: {out!r}"
    return [json.loads(line) for line in out.split("\n")[:-1]]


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


def build_spec_repo(repo: Path):
    write(repo / "main.py", "TODO: write main\nprint('x')\n")
    write(
        repo / "app.js",
        "// app\n"
        "function f() {\n"
        "  return 1;\n"
        "}\n"
        "  console.log('hi');\n",
    )
    cpp_lines = ["// line %d" % i for i in range(1, 42)]
    cpp_lines.append('  printf("hello\\n");')
    write(repo / "src" / "engine.cpp", "\n".join(cpp_lines) + "\n")


def test_spec_example(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    # Same results as the spec example; ordered by the established
    # (file, line, col, rule_id) ordering from the previous checkpoint.
    assert parse(run(repo, SPEC_RULES, tmp_path)) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("todo", "main.py", "python", 1, 1, 1, 6, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


def test_spec_example_raw_output_lines(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    proc = run(repo, SPEC_RULES, tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 3
    for line in lines:
        obj = json.loads(line)
        assert set(obj) == {"rule_id", "file", "language", "start", "end", "match"}


@pytest.mark.parametrize(
    "filename,lang",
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
def test_extension_maps_to_language(tmp_path, filename, lang):
    repo = tmp_path / "repo"
    write(repo / filename, "x TOKEN\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("r", filename, lang, 1, 3, 1, 8, "TOKEN")
    ]


def test_all_extensions_together_sorted_by_path(tmp_path):
    repo = tmp_path / "repo"
    files = {
        "a.py": "python",
        "b.js": "javascript",
        "c.mjs": "javascript",
        "d.cjs": "javascript",
        "e.cc": "cpp",
        "f.cpp": "cpp",
        "g.cxx": "cpp",
        "h.hh": "cpp",
        "i.hpp": "cpp",
        "j.hxx": "cpp",
    }
    for name in files:
        write(repo / name, "TOKEN\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("r", name, lang, 1, 1, 1, 6, "TOKEN") for name, lang in sorted(files.items())
    ]


def test_unlisted_extensions_ignored(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "keep.cpp", "TOKEN\n")
    for name in [
        "a.c",
        "a.h",
        "a.ts",
        "a.jsx",
        "a.tsx",
        "a.json",
        "a.txt",
        "a.java",
        "a.js.bak",
        "a.cpp.orig",
        "a.hpp~",
        "js",
        "cpp",
    ]:
        write(repo / name, "TOKEN\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("r", "keep.cpp", "cpp", 1, 1, 1, 6, "TOKEN")
    ]


def _three_lang_repo(repo: Path):
    write(repo / "a.py", "TOKEN\n")
    write(repo / "b.js", "TOKEN\n")
    write(repo / "c.cpp", "TOKEN\n")


def test_omitted_languages_applies_to_all_three(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    rules = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("r", "a.py", "python", 1, 1, 1, 6, "TOKEN"),
        m("r", "b.js", "javascript", 1, 1, 1, 6, "TOKEN"),
        m("r", "c.cpp", "cpp", 1, 1, 1, 6, "TOKEN"),
    ]


def test_omitted_languages_regex_applies_to_all_three(tmp_path):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    rules = [{"id": "r", "kind": "regex", "pattern": "TOK\\w+"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("r", "a.py", "python", 1, 1, 1, 6, "TOKEN"),
        m("r", "b.js", "javascript", 1, 1, 1, 6, "TOKEN"),
        m("r", "c.cpp", "cpp", 1, 1, 1, 6, "TOKEN"),
    ]


@pytest.mark.parametrize(
    "languages,expected_files",
    [
        (["python"], ["a.py"]),
        (["javascript"], ["b.js"]),
        (["cpp"], ["c.cpp"]),
        (["javascript", "cpp"], ["b.js", "c.cpp"]),
        (["python", "cpp"], ["a.py", "c.cpp"]),
        (["python", "javascript"], ["a.py", "b.js"]),
        (["cpp", "javascript", "python"], ["a.py", "b.js", "c.cpp"]),
    ],
)
def test_languages_filter(tmp_path, languages, expected_files):
    repo = tmp_path / "repo"
    _three_lang_repo(repo)
    lang_of = {"a.py": "python", "b.js": "javascript", "c.cpp": "cpp"}
    rules = [{"id": "r", "kind": "exact", "pattern": "TOKEN", "languages": languages}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("r", f, lang_of[f], 1, 1, 1, 6, "TOKEN") for f in expected_files
    ]


def test_mixed_rules_ordering_across_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "lib" / "util.hpp", "int x; // FIXME\nint y;\n")
    write(repo / "web" / "index.mjs", "let FIXME = 1;\nexport default FIXME;\n")
    write(repo / "lib" / "a.py", "FIXME = 2\n")
    rules = [
        {"id": "z-all", "kind": "exact", "pattern": "FIXME"},
        {"id": "a-js", "kind": "regex", "pattern": "FIXME", "languages": ["javascript"]},
        {"id": "b-cpp", "kind": "regex", "pattern": "int \\w", "languages": ["cpp"]},
    ]
    assert parse(run(repo, rules, tmp_path)) == [
        m("z-all", "lib/a.py", "python", 1, 1, 1, 6, "FIXME"),
        m("b-cpp", "lib/util.hpp", "cpp", 1, 1, 1, 6, "int x"),
        m("z-all", "lib/util.hpp", "cpp", 1, 11, 1, 16, "FIXME"),
        m("b-cpp", "lib/util.hpp", "cpp", 2, 1, 2, 6, "int y"),
        m("a-js", "web/index.mjs", "javascript", 1, 5, 1, 10, "FIXME"),
        m("z-all", "web/index.mjs", "javascript", 1, 5, 1, 10, "FIXME"),
        m("a-js", "web/index.mjs", "javascript", 2, 16, 2, 21, "FIXME"),
        m("z-all", "web/index.mjs", "javascript", 2, 16, 2, 21, "FIXME"),
    ]


def test_cpp_multiline_regex_with_flags(tmp_path):
    repo = tmp_path / "repo"
    write(
        repo / "x.cc",
        "#include <cstdio>\n/* BEGIN\n   body\n   END */\nint main() {}\n",
    )
    rules = [
        {
            "id": "block",
            "kind": "regex",
            "pattern": "begin.*?end",
            "regex_flags": ["i", "s"],
            "languages": ["cpp"],
        }
    ]
    assert parse(run(repo, rules, tmp_path)) == [
        m("block", "x.cc", "cpp", 2, 4, 4, 7, "BEGIN\n   body\n   END")
    ]


def test_js_unicode_columns(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "u.cjs", "const s = 'héllo'; console.log(s);\n")
    rules = [{"id": "log", "kind": "exact", "pattern": "console.log(", "languages": ["javascript"]}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("log", "u.cjs", "javascript", 1, 20, 1, 32, "console.log(")
    ]


def test_matches_in_js_and_cpp_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "// NEEDLE\nconst s = \"NEEDLE\";\n")
    write(repo / "b.cxx", "/* NEEDLE */\nconst char* s = \"NEEDLE\";\n")
    rules = [{"id": "n", "kind": "exact", "pattern": "NEEDLE"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("n", "a.js", "javascript", 1, 4, 1, 10, "NEEDLE"),
        m("n", "a.js", "javascript", 2, 12, 2, 18, "NEEDLE"),
        m("n", "b.cxx", "cpp", 1, 4, 1, 10, "NEEDLE"),
        m("n", "b.cxx", "cpp", 2, 18, 2, 24, "NEEDLE"),
    ]


def test_deterministic_multi_language(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    write(repo / "z" / "more.hh", "TODO: header\n")
    write(repo / "y" / "more.cjs", "TODO: js\n")
    first = run(repo, SPEC_RULES, tmp_path)
    second = run(repo, SPEC_RULES, tmp_path)
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
    assert len(parse(first)) == 5
