"""Protocol 0.4.0: the official hidden tests act as QA.

After each delivery the harness evaluates the snapshot. QA accepts the checkpoint when the agent
fails no hidden test that the reference solution passes (the reference set comes from
``scb-atdd calibrate``). Otherwise the agent gets a bug report, built here, and a fix round.

The report is what a QA engineer would write: the failing scenario (the hidden test's name, made
readable), where it comes from (this checkpoint or an earlier one, and its group), and a short,
cleaned failure message (expected vs actual). It never contains the test code, file paths or line
numbers, and it is bounded (``max_failures`` scenarios, ``message_chars`` per message).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_PATHS = re.compile(r"(?:/[\w.\-]+)*/?\.evaluation_tests[\w./\-]*(?::\d+)?|/workspace[\w./\-]*(?::\d+)?")
_FILE_CP = re.compile(r"checkpoint_(\d+)")


def _test_key(group: str, name: str) -> str:
    return f"{group}:{name}"


def outcomes(evaluation_json: Path) -> dict[str, bool]:
    """``group:test`` -> passed, for every hidden test of one evaluation."""
    data = json.loads(evaluation_json.read_text())
    out: dict[str, bool] = {}
    for group, result in (data.get("tests") or {}).items():
        for outcome, names in result.items():
            for name in names:
                out[_test_key(group, name)] = outcome == "passed" and out.get(_test_key(group, name), True)
    return out


def reference_failing(calibration_json: Path) -> set[str]:
    if not calibration_json.exists():
        return set()
    return set(json.loads(calibration_json.read_text()).get("reference_failing") or [])


def verdict(evaluation_json: Path, ref_failing: set[str]) -> dict:
    """QA accepts iff no hidden test that the reference passes is failing."""
    res = outcomes(evaluation_json)
    required = {k: ok for k, ok in res.items() if k not in ref_failing}
    failing = sorted(k for k, ok in required.items() if not ok)
    # An evaluation with no test at all is never accepted.
    return {"accepted": bool(res) and not failing, "required": len(required),
            "passed": len(required) - len(failing), "failing": failing,
            "ignored_reference_failures": len(res) - len(required)}


def _messages(report_json: Path) -> dict[tuple[str, str], str]:
    """(origin checkpoint, test name) -> raw failure message, from pytest's JSON report."""
    if not report_json.exists():
        return {}
    out = {}
    for t in json.loads(report_json.read_text()).get("tests") or []:
        nodeid = t.get("nodeid", "")
        file_part, _, name = nodeid.partition("::")
        m = _FILE_CP.search(file_part)
        origin = f"checkpoint_{m.group(1)}" if m else ""
        msg = ""
        for phase in ("call", "setup", "teardown"):
            crash = (t.get(phase) or {}).get("crash") or {}
            if crash.get("message"):
                msg = crash["message"]
                break
        out[(origin, name)] = msg
    return out


_DIFF_LINE = re.compile(r"^  ([-+]) (.*)$")
_EXPECTED = re.compile(r"(?i)\bexpected\b")


def failure_summary(message: str, limit: int) -> str:
    """What a QA engineer would report: the expected and obtained lines when pytest shows a diff
    (``-`` is the expected side: hidden tests write ``assert result == expected``), otherwise the
    message with its "expected" part kept when the start alone would hide it."""
    lines = (message or "").splitlines()
    diff = [(m.group(1), m.group(2)) for line in lines[1:] if (m := _DIFF_LINE.match(line))]
    if diff:
        head = lines[0].strip() if lines else ""
        if head.startswith(("assert '", 'assert "', "AssertionError: assert '", 'AssertionError: assert "')):
            head = ""  # the two full values, already summed up by the diff
        parts = [f"{'expected' if sign == '-' else 'obtained'}: {clean_message(text, limit // 2)}"
                 for sign, text in diff[:8]]
        text = (clean_message(head, limit // 4) + " | " if head else "") + "differing lines: " + " / ".join(parts)
        return clean_message(text, limit)
    text = clean_message(message, 10 ** 6)
    m = _EXPECTED.search(text)
    if len(text) > limit and m and m.start() > limit // 2:
        half = (limit - 3) // 2
        return clean_message(text[:half], half) + " … " + clean_message(text[m.start():], half)
    return clean_message(text, limit)


def clean_message(message: str, limit: int) -> str:
    text = _PATHS.sub("", message or "")
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def readable(name: str) -> str:
    base, bracket, rest = name.partition("[")
    base = base[5:] if base.startswith("test_") else base
    return base.replace("_", " ") + (f" [{rest}" if bracket else "")


def report(evaluation_dir: Path, v: dict, checkpoint: str, *, max_failures: int, message_chars: int,
           diffs: bool = False) -> str:
    """Bug report handed to the agent. Hidden-test material is limited to names and short messages."""
    msgs = _messages(evaluation_dir / "evaluation" / "report.json")
    n_fail = len(v["failing"])
    lines = [f"QA ran its acceptance scenarios for this checkpoint and those of the earlier checkpoints: "
             f"{v['passed']} of {v['required']} pass, {n_fail} fail.",
             f"Failing scenarios ({n_fail}{f', first {max_failures} listed' if n_fail > max_failures else ''}):"]
    order = {"core": 0, "functionality": 1, "error": 2, "regression": 3}

    def rank(key: str):
        group = key.partition(":")[0]
        origin, _, kind = group.partition("-")
        return (origin != checkpoint, order.get(kind.lower(), 4), key)

    for key in sorted(v["failing"], key=rank)[:max_failures]:
        group, _, name = key.partition(":")
        origin, _, kind = group.partition("-")
        where = "this checkpoint" if origin == checkpoint else origin.replace("_", " ")
        raw = msgs.get((origin, name), "")
        msg = failure_summary(raw, message_chars) if diffs else clean_message(raw, message_chars)
        lines.append(f"- [{where}, {kind.lower() or 'scenario'}] {readable(name)}" + (f": {msg}" if msg else ""))
    return "\n".join(lines)
