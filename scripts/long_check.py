#!/usr/bin/env python3
"""Checks of one ticket of a long-horizon problem (no model call, no Docker).

    python scripts/long_check.py problems/long/cfgpipe 7 [--band 70 150] [--repeat 2]

For checkpoint N it verifies, with the problem's own pytest suite run against the reference solutions:

1. size: lines changed between solutions N-1 and N (non-blank, non-comment) are within the band;
2. green: solution N passes every applicable test of checkpoints 1..N, `--repeat` times;
3. red: the tests of checkpoint N, run on solution N-1, mostly fail (the passing ones are listed);
4. retired: every test retired at N fails on solution N (the change is real);
5. speed: no test takes more than `--max-test-seconds`.

Exit code 0 when all checks pass. Prints one JSON summary line last (`--json` prints only that line).
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def code_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def solution_files(sol: Path) -> dict[str, list[str]]:
    out = {}
    for f in sorted(sol.rglob("*")) if sol.is_dir() else []:
        if f.is_file() and "__pycache__" not in f.parts:
            try:
                out[f.relative_to(sol).as_posix()] = code_lines(f.read_text())
            except UnicodeDecodeError:
                pass
    return out


def churn(prev: Path, cur: Path) -> int:
    a, b = solution_files(prev), solution_files(cur)
    total = 0
    for name in set(a) | set(b):
        ops = difflib.SequenceMatcher(None, a.get(name, []), b.get(name, []), autojunk=False).get_opcodes()
        total += sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal")
    return total


_RESULT = re.compile(r"^(\S+::\S.*?) (PASSED|FAILED|ERROR)\b")
_DURATION = re.compile(r"^\s*([0-9.]+)s (?:call|setup|teardown)\s+(\S+)")


def run_pytest(problem: Path, solution: Path, files: list[str], checkpoint: int, entry: str,
               extra: list[str] | None = None, timeout: int = 1800) -> dict:
    """Run test files against a copy of one solution. Returns {passed, failed, slowest, exit}."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "ws"
        shutil.copytree(solution, work)
        # As the official evaluator does: only the test files of checkpoints 1..N are present
        # (the conftest reads the evaluated checkpoint from them).
        later = [f.name for f in (problem / "tests").glob("test_checkpoint_*.py")
                 if int(f.stem.rsplit("_", 1)[1]) > checkpoint]
        shutil.copytree(problem / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__", *later))
        cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-rA", "--durations=5",
               f"--entrypoint={sys.executable} {entry}", f"--checkpoint=checkpoint_{checkpoint}",
               *(extra or []), *[f"tests/{f}" for f in files]]
        proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=timeout)
    passed, failed, slowest = [], [], 0.0
    for line in proc.stdout.splitlines():
        if m := re.match(r"^(PASSED|FAILED|ERROR) (.+?)(?: - .*)?$", line):  # ids may contain spaces
            (passed if m.group(1) == "PASSED" else failed).append(m.group(2))
        elif m := _DURATION.match(line):
            slowest = max(slowest, float(m.group(1)))
    return {"passed": sorted(set(passed)), "failed": sorted(set(failed)), "slowest": slowest,
            "exit": proc.returncode, "tail": "\n".join(proc.stdout.splitlines()[-15:])}


def collect(problem: Path, solution: Path, n: int, k: int, entry: str) -> list[str]:
    """Test ids listed the way the official evaluator lists checkpoint k's tests while evaluating n."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "ws"
        shutil.copytree(solution, work)
        later = [f.name for f in (problem / "tests").glob("test_checkpoint_*.py")
                 if int(f.stem.rsplit("_", 1)[1]) > n]
        shutil.copytree(problem / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__", *later))
        proc = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q",
                               "--confcutdir=tests", f"--entrypoint={sys.executable} {entry}",
                               f"--checkpoint=checkpoint_{k}", "-k", f"checkpoint_{k}", "tests"],
                              cwd=work, capture_output=True, text=True, timeout=300)
    return [line.strip() for line in proc.stdout.splitlines() if line.startswith("tests/") and "::" in line]


def check(problem: Path, n: int, band: tuple[int, int], repeat: int, max_test_seconds: float,
          min_red: float, log=print) -> dict:
    entry = None
    for line in (problem / "config.yaml").read_text().splitlines():
        if line.startswith("entry_file:"):
            entry = line.split(":", 1)[1].strip() + ".py"
    sol, prev = problem / "solutions" / f"checkpoint_{n}", problem / "solutions" / f"checkpoint_{n - 1}"
    files = [f"test_checkpoint_{k}.py" for k in range(1, n + 1)]
    problems: list[str] = []
    for required in (sol, prev, problem / f"checkpoint_{n}.md", problem / "tests" / files[-1]):
        if not required.exists():
            problems.append(f"missing {required}")
    if problems:
        return {"checkpoint": n, "ok": False, "problems": problems}

    size = churn(prev, sol)
    if not band[0] <= size <= band[1]:
        problems.append(f"size: {size} changed lines, outside {band[0]}-{band[1]}")
    log(f"[size] {size} changed lines")

    green = None
    for i in range(repeat):
        green = run_pytest(problem, sol, files, n, entry)
        log(f"[green {i + 1}/{repeat}] {len(green['passed'])} passed, {len(green['failed'])} failed, "
            f"slowest {green['slowest']:.1f}s")
        if green["failed"] or green["exit"] != 0 or not green["passed"]:
            problems.append(f"green: reference fails {green['failed'][:8]} (exit {green['exit']})")
            log(green["tail"])
            break
        if green["slowest"] > max_test_seconds:
            problems.append(f"speed: slowest test {green['slowest']:.1f}s > {max_test_seconds}s")
    new_tests = [t for t in green["passed"] + green["failed"] if f"test_checkpoint_{n}.py" in t]

    red = run_pytest(problem, prev, [files[-1]], n, entry)
    total = len(red["passed"]) + len(red["failed"])
    share = len(red["failed"]) / total if total else 0.0
    log(f"[red] on the previous solution: {len(red['failed'])}/{total} of the new tests fail")
    if red["passed"]:
        log("      pass on the previous solution too: " + ", ".join(t.split("::", 1)[1] for t in red["passed"]))
    if share < min_red:
        problems.append(f"red: only {share:.0%} of the new tests fail on the previous solution (< {min_red:.0%})")

    retired = run_pytest(problem, sol, files[:-1], n - 1, entry, extra=[f"--only-retired-at={n}"])
    if retired["passed"]:
        problems.append(f"retired: still pass on the new reference: {retired['passed'][:8]}")
    log(f"[retired] {len(retired['failed'])} test(s) retired at {n}, {len(retired['passed'])} still passing")

    spec = (problem / f"checkpoint_{n}.md").read_text()
    # The official evaluator lists the earlier tests with `--checkpoint=<their checkpoint> -k <it>`,
    # then runs with `--checkpoint=<N>`: both must give the same set, or it reports missing tests.
    listed = set()
    for k in range(1, n + 1):
        listed |= set(collect(problem, sol, n, k, entry))
    ran = {t for t in green["passed"] + green["failed"]}
    if listed != ran:
        problems.append(f"collection: {len(listed - ran)} test(s) listed but not run, {len(ran - listed)} run but "
                        f"not listed, e.g. {sorted(listed ^ ran)[:4]}")
    if "deselected" in green["tail"]:
        problems.append("collection: the run reports deselected tests; the official evaluator counts a "
                        "deselected test as missing (retired tests must not be collected at all)")
    log(f"[collection] {len(listed)} listed per checkpoint, {len(ran)} run")

    return {"checkpoint": n, "ok": not problems, "problems": problems, "ref_churn": size,
            "spec_words": len(spec.split()), "new_tests": len(new_tests), "retired_tests": len(retired["failed"]),
            "tests_total": len(green["passed"]), "red_share": round(share, 3), "slowest_test_s": green["slowest"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("problem", type=Path)
    ap.add_argument("checkpoint", type=int)
    ap.add_argument("--band", type=int, nargs=2, default=(70, 150))
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--max-test-seconds", type=float, default=30.0)
    ap.add_argument("--min-red", type=float, default=0.6)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = check(a.problem, a.checkpoint, tuple(a.band), a.repeat, a.max_test_seconds, a.min_red,
                log=(lambda *_: None) if a.json else print)
    for p in res.get("problems", []):
        if not a.json:
            print("PROBLEM:", p)
    print(json.dumps(res, sort_keys=True))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
