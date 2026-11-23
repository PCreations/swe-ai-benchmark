"""QA round 2 regressions for checkpoint 4 (fixes).

In `--dry-run` mode the specification defines every fix line as a *preview*
with `"applied": false` and `"skipped_reason": null`. Conflict resolution
("skipped_reason": "overlap") is only described for `--apply-fixes`. The
current implementation also reports "overlap" in dry-run previews.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path, *flags):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file), *flags],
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


def m(rule_id, file, lang, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id, "file": file, "language": lang,
        "start": pos(sl, sc), "end": pos(el, ec), "match": text,
    }


def fx(rule_id, file, lang, sl, sc, el, ec, replacement, applied=False, reason=None):
    return {
        "event": "fix", "rule_id": rule_id, "file": file, "language": lang,
        "start": pos(sl, sc), "end": pos(el, ec), "replacement": replacement,
        "applied": applied, "skipped_reason": reason,
    }


# ------------------------------------------------------------ output ordering raw

def test_output_ordering_raw_dry_run_previews_have_null_skipped_reason(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo()\n")
    rules = [
        {"id": "zzz", "kind": "regex", "pattern": "foo", "languages": ["python"],
         "fix": {"kind": "replace", "template": "x"}},
        {"id": "aaa", "kind": "exact", "pattern": "foo()", "languages": ["python"],
         "fix": {"kind": "replace", "template": "y"}},
    ]
    proc = run(repo, rules, tmp_path, "--dry-run")
    assert parse(proc) == [
        m("aaa", "a.py", "python", 1, 1, 1, 6, "foo()"),
        fx("aaa", "a.py", "python", 1, 1, 1, 6, "y"),
        m("zzz", "a.py", "python", 1, 1, 1, 4, "foo"),
        fx("zzz", "a.py", "python", 1, 1, 1, 4, "x"),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "foo()\n"


def test_output_ordering_raw_dry_run_overlap_later_start(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(bar)\n")
    rules = [
        {"id": "outer", "kind": "exact", "pattern": "foo(bar)", "languages": ["python"],
         "fix": {"kind": "replace", "template": "X"}},
        {"id": "inner", "kind": "exact", "pattern": "bar", "languages": ["python"],
         "fix": {"kind": "replace", "template": "Y"}},
    ]
    assert parse(run(repo, rules, tmp_path, "--dry-run")) == [
        m("outer", "a.py", "python", 1, 1, 1, 9, "foo(bar)"),
        fx("outer", "a.py", "python", 1, 1, 1, 9, "X"),
        m("inner", "a.py", "python", 1, 5, 1, 8, "bar"),
        fx("inner", "a.py", "python", 1, 5, 1, 8, "Y"),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "foo(bar)\n"


# ------------------------------------------------------------ fix literal dollar

def test_fix_literal_dollar_dry_run_overlapping_previews(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", '$("div").hide();\n')
    rules = [
        {"id": "b-call", "kind": "pattern", "pattern": "$$($S)", "languages": ["javascript"],
         "fix": {"kind": "replace", "template": "jQuery($S)"}},
        {"id": "a-hide", "kind": "pattern", "pattern": "$$($S).hide()", "languages": ["javascript"],
         "fix": {"kind": "replace", "template": "$$($S).css(\"display\", \"none\") /* $$S */"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    fixes = [o for o in results if o.get("event") == "fix"]
    assert fixes == [
        fx("a-hide", "a.js", "javascript", 1, 1, 1, 16, '$("div").css("display", "none") /* $S */'),
        fx("b-call", "a.js", "javascript", 1, 1, 1, 9, 'jQuery("div")'),
    ]
    assert (repo / "a.js").read_text(encoding="utf-8") == '$("div").hide();\n'
