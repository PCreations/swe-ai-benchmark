"""Protocol 0.7.0: an LLM QA engineer writes the bug report; the hidden tests still decide.

QA's verdict stays deterministic (``scb_atdd.qa.verdict``). When a delivery is rejected, a separate
``claude -p`` call plays a human QA engineer. Its workspace (never a developer's) holds:

* ``spec/``      the prepared specification of every checkpoint so far (the developer has it too);
* ``delivery/``  a copy of the delivered snapshot, which it may run to reproduce a problem;
* ``scenarios/`` the hidden tests and their data for checkpoints up to this one (confidential);
* ``results.json`` the failing scenarios with cleaned failure messages.

It writes ``qa_report.json``. The harness validates it before the developer sees anything: bounded
size, no test-code vocabulary, and no passage of 60+ characters copied from the scenarios unless the
specification contains it too. An issue that fails is dropped; with no valid issue left, or if the
QA call fails, the deterministic report (``scb_atdd.qa.report``) is used. The QA engineer's tokens
are recorded apart: they are not part of any developer cost.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from scb_atdd import qa as qa_mod

REPORT_FILE = "qa_report.json"
FIELDS = ("title", "steps", "expected", "observed", "spec_reference")
LABELS = {"steps": "Steps", "expected": "Expected", "observed": "Observed", "spec_reference": "Specification"}
FORBIDDEN = re.compile(r"def test_|\bassert\b|pytest|\.evaluation_tests|test_checkpoint_\d|conftest|scenarios/"
                       r"|\bfixture|parametri[sz]e", re.IGNORECASE)
COPY_WINDOW = 60
_CP = re.compile(r"checkpoint_(\d+)")


def _norm(text: str) -> str:
    return " ".join(text.split())


def prepare_workspace(ws: Path, *, problem_dir: Path, checkpoint: str, specs: dict[str, str], snapshot: Path,
                      evaluation_dir: Path, verdict: dict, message_chars: int = 1500) -> str:
    """Fresh QA workspace. Returns the scenarios' text (for the copy check)."""
    if ws.exists():
        shutil.rmtree(ws)
    (ws / "spec").mkdir(parents=True)
    for name, text in specs.items():
        (ws / "spec" / f"{name}.md").write_text(text)
    shutil.copytree(snapshot, ws / "delivery", symlinks=False)
    n = int(_CP.search(checkpoint).group(1))
    tests_src, tests_dst = problem_dir / "tests", ws / "scenarios"
    texts = []

    def keep(path: Path) -> bool:  # nothing about LATER checkpoints
        return not any((m := _CP.search(part)) and int(m.group(1)) > n for part in path.relative_to(tests_src).parts)

    for src in sorted(tests_src.rglob("*")) if tests_src.is_dir() else []:
        if "__pycache__" in src.parts or not keep(src):
            continue
        dst = tests_dst / src.relative_to(tests_src)
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        elif src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            if src.suffix == ".py":
                texts.append(src.read_text(errors="replace"))
    msgs = qa_mod._messages(evaluation_dir / "evaluation" / "report.json")
    failing = []
    for key in verdict["failing"]:
        group, _, name = key.partition(":")
        origin, _, kind = group.partition("-")
        failing.append({"scenario": qa_mod.readable(name), "test_id": name, "from": origin, "group": kind,
                        "message": qa_mod.failure_summary(msgs.get((origin, name), ""), message_chars)})
    (ws / "results.json").write_text(json.dumps({"checkpoint": checkpoint, "passed": verdict["passed"],
                                                "required": verdict["required"], "failing": failing}, indent=2))
    return "\n".join(texts)


def validate(raw: str, *, scenarios_text: str, spec_text: str, max_issues: int, issue_chars: int) -> tuple[list[dict], list[dict]]:
    """(kept issues, dropped issues with the reason)."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return [], [{"reason": "qa_report.json is not valid JSON"}]
    issues = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(issues, list):
        return [], [{"reason": "qa_report.json has no 'issues' list"}]
    scen, spec = _norm(scenarios_text), _norm(spec_text)
    kept, dropped = [], []
    for item in issues[: max_issues * 2]:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            dropped.append({"reason": "malformed issue"})
            continue
        issue = {k: str(item.get(k) or "").strip() for k in FIELDS}
        text = " ".join(issue.values())
        if len(text) > issue_chars:
            dropped.append({"title": issue["title"][:120], "reason": f"longer than {issue_chars} characters"})
            continue
        if FORBIDDEN.search(text):
            dropped.append({"title": issue["title"][:120], "reason": "test-code vocabulary"})
            continue
        flat = _norm(text)
        copied = next((flat[i:i + COPY_WINDOW] for i in range(0, max(0, len(flat) - COPY_WINDOW + 1))
                       if flat[i:i + COPY_WINDOW] in scen and flat[i:i + COPY_WINDOW] not in spec), None)
        if copied:
            dropped.append({"title": issue["title"][:120], "reason": "copied from the scenarios", "excerpt": copied})
            continue
        if len(kept) < max_issues:
            kept.append(issue)
    return kept, dropped


def render(verdict: dict, issues: list[dict], *, max_names: int = 20) -> str:
    """The text the developer receives: counts, QA's issues, then the failing scenarios' names."""
    lines = [f"QA ran its acceptance scenarios for this checkpoint and those of the earlier checkpoints: "
             f"{verdict['passed']} of {verdict['required']} pass, {len(verdict['failing'])} fail.", "",
             "QA's report:"]
    for i, issue in enumerate(issues, 1):
        lines.append(f"{i}. {issue['title']}")
        lines += [f"   {LABELS[k]}: {issue[k]}" for k in ("steps", "expected", "observed", "spec_reference") if issue[k]]
    names = sorted({qa_mod.readable(k.partition(":")[2]) for k in verdict["failing"]})
    lines += ["", f"Failing scenarios ({len(verdict['failing'])}): " + "; ".join(names[:max_names])
              + (" …" if len(names) > max_names else "")]
    return "\n".join(lines)
