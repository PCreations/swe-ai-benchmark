"""Protocols 0.7.0/0.7.1: an LLM QA engineer writes the bug report; the hidden tests still decide.

QA's verdict stays deterministic (``scb_atdd.qa.verdict``). When a delivery is rejected, a separate
``claude -p`` call plays a human QA engineer. Its workspace (never a developer's) holds:

* ``spec/``      the prepared specification of every checkpoint so far (the developer has it too);
* ``delivery/``  a copy of the delivered snapshot, which it may run to reproduce a problem;
* ``scenarios/`` the hidden tests and their data for checkpoints up to this one (confidential);
* ``results.json`` the failing scenarios with cleaned failure messages.

It writes ``qa_report.json``. The harness checks it before the developer sees anything: size, test-code
vocabulary, and any passage of 60+ characters copied from the scenarios that the specification does not
contain. ``qa.agent_filter`` decides what a failed check does:

* ``reject`` (0.7.0): the issue is dropped;
* ``audit`` (0.7.1): nothing is dropped; an oversize issue is truncated, and every check that fails is
  recorded as a flag in ``qa-agent-report.json`` (with the copied excerpt), for analysis afterwards.

With no issue left (or invalid JSON, or a failed QA call) the deterministic report
(``scb_atdd.qa.report``) is used. The QA engineer's tokens are recorded apart: they are not part of
any developer cost.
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
FILTERS = ("reject", "audit")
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


def _truncate(issue: dict, limit: int) -> dict:
    """Fields in order (the title first), each cut to what is left, so that the fields joined by single
    spaces (what the length check measures) fit in ``limit`` characters."""
    out, left = {}, limit - (len(FIELDS) - 1)
    for k in FIELDS:
        v = issue[k]
        if len(v) > left:
            v = v[: max(0, left - 1)].rstrip() + "…" if left > 0 else ""
        out[k] = v
        left -= len(v)
    return out


def _checks(text: str, scen: str, spec: str) -> list[dict]:
    flags = []
    if m := FORBIDDEN.search(text):
        flags.append({"reason": "test-code vocabulary", "match": m.group(0)})
    flat = _norm(text)
    copied = next((w for i in range(0, max(0, len(flat) - COPY_WINDOW + 1))
                   if (w := flat[i:i + COPY_WINDOW]) in scen and w not in spec), None)
    if copied:
        flags.append({"reason": "copied from the scenarios", "excerpt": copied})
    return flags


def validate(raw: str, *, scenarios_text: str, spec_text: str, max_issues: int, issue_chars: int,
             mode: str = "reject") -> tuple[list[dict], list[dict], list[dict]]:
    """(issues for the developer, dropped issues with the reason, flagged issues with their flags).

    ``reject``: an issue failing a check is dropped. ``audit``: only a malformed issue (or report) is
    dropped; the others are kept, truncated when too long, and flagged."""
    if mode not in FILTERS:
        raise ValueError(f"unknown QA agent filter {mode!r}")
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return [], [{"reason": "qa_report.json is not valid JSON"}], []
    issues = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(issues, list):
        return [], [{"reason": "qa_report.json has no 'issues' list"}], []
    scen, spec = _norm(scenarios_text), _norm(spec_text)
    kept, dropped, flagged = [], [], []
    for item in issues[: max_issues * 2]:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            dropped.append({"reason": "malformed issue"})
            continue
        issue = {k: str(item.get(k) or "").strip() for k in FIELDS}
        text = " ".join(issue.values())
        if mode == "reject":
            if len(text) > issue_chars:
                dropped.append({"title": issue["title"][:120], "reason": f"longer than {issue_chars} characters"})
                continue
            flags = _checks(text, scen, spec)
            if flags:
                dropped.append({"title": issue["title"][:120], **flags[0]})
                continue
            if len(kept) < max_issues:
                kept.append(issue)
            continue
        if len(kept) >= max_issues:
            dropped.append({"title": issue["title"][:120], "reason": f"more than {max_issues} issues"})
            continue
        flags = _checks(text, scen, spec)  # on what the QA engineer wrote, before any truncation
        if len(text) > issue_chars:
            issue = _truncate(issue, issue_chars)
            flags.append({"reason": f"truncated to {issue_chars} characters", "length": len(text)})
        if flags:
            flagged.append({"index": len(kept) + 1, "title": issue["title"][:120], "flags": flags})
        kept.append(issue)
    return kept, dropped, flagged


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
