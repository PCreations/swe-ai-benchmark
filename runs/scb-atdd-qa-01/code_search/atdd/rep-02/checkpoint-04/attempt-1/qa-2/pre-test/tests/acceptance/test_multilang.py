"""Acceptance tests for checkpoint 2: JavaScript and C++ support."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 30

EXPECTED_KEYS = {"rule_id", "file", "language", "start", "end", "match"}


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse_output(proc):
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    result = []
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        assert set(obj.keys()) == EXPECTED_KEYS, obj
        result.append(obj)
    return result


def m(rule_id, file, lang, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


SPEC_RULES = [
    {"id": "todo", "kind": "exact", "pattern": "TODO:"},
    {"id": "printf", "kind": "regex", "pattern": "\\bprintf\\s*\\(", "languages": ["cpp"]},
    {"id": "console-log", "kind": "regex", "pattern": "console\\.log\\s*\\(", "languages": ["javascript"]},
]


def _spec_repo(repo):
    write(repo / "main.py", "# TODO: fix\nprint('x')\n")
    write(
        repo / "app.js",
        "const a = 1;\nfunction f() {\n  return a;\n}\n  console.log(a);\n",
    )
    cpp_lines = ["// line %d" % i for i in range(1, 42)]
    cpp_lines.append('  printf("hi");')
    write(repo / "src" / "engine.cpp", "\n".join(cpp_lines) + "\n")


def test_spec_example(tmp_path):
    repo = tmp_path / "repo"
    _spec_repo(repo)
    proc = run(repo, SPEC_RULES, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        # Spec example prints src/engine.cpp before main.py; the established
        # (checkpoint 1) ordering is lexicographic by file path, kept here.
        m("todo", "main.py", "python", 1, 3, 1, 8, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


def test_spec_example_exact_bytes(tmp_path):
    repo = tmp_path / "repo"
    _spec_repo(repo)
    proc = run(repo, SPEC_RULES, tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["file"] == "app.js"
    assert json.loads(lines[1])["file"] == "main.py"
    assert json.loads(lines[2])["file"] == "src/engine.cpp"


ALL_EXTS = [
    ("a.py", "python"),
    ("b.js", "javascript"),
    ("c.mjs", "javascript"),
    ("d.cjs", "javascript"),
    ("e.cc", "cpp"),
    ("f.cpp", "cpp"),
    ("g.cxx", "cpp"),
    ("h.hh", "cpp"),
    ("i.hpp", "cpp"),
    ("j.hxx", "cpp"),
]


def test_all_extensions_mapped_to_language(tmp_path):
    repo = tmp_path / "repo"
    for name, _ in ALL_EXTS:
        write(repo / name, "TOKEN\n")
    proc = run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("t", name, lang, 1, 1, 1, 6, "TOKEN") for name, lang in ALL_EXTS
    ]


def test_unlisted_extensions_not_scanned(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "keep.cpp", "TOKEN\n")
    for name in ["a.ts", "b.jsx", "c.c", "d.h", "e.json", "f.js.bak",
                 "g.cpp.orig", "h.c++", "i.txt", "js", "cpp", "k.mjsx"]:
        write(repo / name, "TOKEN\n")
    proc = run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("t", "keep.cpp", "cpp", 1, 1, 1, 6, "TOKEN")]


def test_omitted_languages_applies_to_all_three(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "x.py", "foo\n")
    write(repo / "y.js", "  foo\n")
    write(repo / "z.hpp", "    foo\n")
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("f", "x.py", "python", 1, 1, 1, 4, "foo"),
        m("f", "y.js", "javascript", 1, 3, 1, 6, "foo"),
        m("f", "z.hpp", "cpp", 1, 5, 1, 8, "foo"),
    ]


def _three_files(repo):
    write(repo / "a.py", "foo\n")
    write(repo / "b.mjs", "foo\n")
    write(repo / "c.cc", "foo\n")


def test_languages_javascript_only(tmp_path):
    repo = tmp_path / "repo"
    _three_files(repo)
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["javascript"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "b.mjs", "javascript", 1, 1, 1, 4, "foo")]


def test_languages_cpp_only(tmp_path):
    repo = tmp_path / "repo"
    _three_files(repo)
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["cpp"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "c.cc", "cpp", 1, 1, 1, 4, "foo")]


def test_languages_python_only_excludes_others(tmp_path):
    repo = tmp_path / "repo"
    _three_files(repo)
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["python"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "a.py", "python", 1, 1, 1, 4, "foo")]


def test_languages_subset_of_two(tmp_path):
    repo = tmp_path / "repo"
    _three_files(repo)
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["cpp", "python"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("f", "a.py", "python", 1, 1, 1, 4, "foo"),
        m("f", "c.cc", "cpp", 1, 1, 1, 4, "foo"),
    ]


def test_languages_all_three_explicit(tmp_path):
    repo = tmp_path / "repo"
    _three_files(repo)
    proc = run(
        repo,
        [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["python", "javascript", "cpp"]}],
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert [o["file"] for o in parse_output(proc)] == ["a.py", "b.mjs", "c.cc"]


def test_mixed_rules_same_position_ordered_by_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "m.cxx", "int foo;\n")
    rules = [
        {"id": "z-all", "kind": "exact", "pattern": "foo"},
        {"id": "a-cpp", "kind": "regex", "pattern": "fo+", "languages": ["cpp"]},
        {"id": "m-js", "kind": "exact", "pattern": "foo", "languages": ["javascript"]},
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("a-cpp", "m.cxx", "cpp", 1, 5, 1, 8, "foo"),
        m("z-all", "m.cxx", "cpp", 1, 5, 1, 8, "foo"),
    ]


def test_nested_dirs_ordering_across_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "src" / "b.js", "X\n")
    write(repo / "src" / "a.hh", "X\n")
    write(repo / "lib" / "z.py", "X\n")
    write(repo / "top.cjs", "X\n")
    proc = run(repo, [{"id": "x", "kind": "exact", "pattern": "X"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert [(o["file"], o["language"]) for o in parse_output(proc)] == [
        ("lib/z.py", "python"),
        ("src/a.hh", "cpp"),
        ("src/b.js", "javascript"),
        ("top.cjs", "javascript"),
    ]


def test_regex_flags_on_cpp_multiline(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.cpp", "/* START\nmiddle\nend */\nint main() {}\n")
    rules = [{"id": "blk", "kind": "regex", "pattern": "/\\*.*?\\*/", "regex_flags": ["s"], "languages": ["cpp"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("blk", "a.cpp", "cpp", 1, 1, 3, 7, "/* START\nmiddle\nend */"),
    ]


def test_regex_flags_im_on_javascript(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "// note\nVAR x = 1;\nvar y = 2;\n")
    rules = [{"id": "v", "kind": "regex", "pattern": "^var", "regex_flags": ["i", "m"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("v", "a.js", "javascript", 2, 1, 2, 4, "VAR"),
        m("v", "a.js", "javascript", 3, 1, 3, 4, "var"),
    ]


def test_non_ascii_in_javascript(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "const s = \"héllo wörld\";\n")
    proc = run(repo, [{"id": "w", "kind": "exact", "pattern": "wörld"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("w", "a.js", "javascript", 1, 18, 1, 23, "wörld")]


def test_encoding_option_applies_to_cpp(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.cpp").write_bytes("// café\n".encode("latin-1"))
    proc = run(repo, [{"id": "c", "kind": "exact", "pattern": "café"}], tmp_path, ["--encoding", "latin-1"])
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("c", "a.cpp", "cpp", 1, 4, 1, 8, "café")]


def test_undecodable_js_file_skipped(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "bad.js").write_bytes(b"foo \xff\xfe\n")
    write(repo / "good.js", "foo\n")
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "good.js", "javascript", 1, 1, 1, 4, "foo")]


def test_unknown_language_rejected(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.cpp", "foo\n")
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["c++"]}], tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""
