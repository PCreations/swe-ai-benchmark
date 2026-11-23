"""QA round 3 regressions for checkpoint 4 (fix template expansion).

Spec: "each `$NAME` is replaced by the text of that capture" and "to render a
literal `$`, write `$$`". A `$` must therefore only reach the replacement when
the template contains `$$`. When an optional metavariable (`$B?`) is absent
from a match, the current implementation leaks the raw placeholder text
(`$B`) into the replacement - a literal dollar the template never asked for.
An absent optional capture has no text, so it expands to the empty string.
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
    return [json.loads(l) for l in proc.stdout.decode("utf-8").splitlines() if l]


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def fixes(results):
    return [(o["start"]["line"], o["replacement"], o["applied"], o["skipped_reason"])
            for o in results if o.get("event") == "fix"]


RULE = {
    "id": "foo-to-bar", "kind": "pattern", "pattern": "foo($A, $B?)", "languages": ["python"],
    "fix": {"kind": "replace", "template": "bar($A$$$B)"},
}


def test_fix_literal_dollar_absent_optional_capture_dry_run(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(1)\nfoo(1, 2)\n")
    results = parse(run(repo, [RULE], tmp_path, "--dry-run"))
    assert fixes(results) == [
        (1, "bar(1$)", False, None),
        (2, "bar(1$2)", False, None),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "foo(1)\nfoo(1, 2)\n"


def test_fix_literal_dollar_absent_optional_capture_apply(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "foo(1);\nfoo(1, 2);\n")
    rule = dict(RULE, languages=["javascript"], fix={"kind": "replace", "template": "bar($B)"})
    results = parse(run(repo, [rule], tmp_path, "--apply-fixes"))
    assert fixes(results) == [
        (1, "bar()", True, None),
        (2, "bar(2)", True, None),
    ]
    assert (repo / "a.js").read_text(encoding="utf-8") == "bar();\nbar(2);\n"
