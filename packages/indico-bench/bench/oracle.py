"""Oracles 6.1 (hidden acceptance tests) and 6.2 (regression suite), run by script after the session.

For each task there is one ORACLE TEST TREE: the test files of the start commit, where the test files the reference PR
changed are taken at the PR's version when the PR's tests are the hidden tests (those changes are part of the task),
plus the bench's own hidden test files (`tasks/<id>/hidden/`) when the bench wrote them; in that case the PR's test
changes are left out. Every oracle run lays that tree over some code:

  - baseline:   start code     + tree, 3 runs -> the regression set: tests that pass in all three;
  - validation: reference code + tree, 2 runs -> every hidden test passes (and fails at start: see the baseline);
  - scoring:    agent's code   + tree, 1 run  -> hidden tests passed, and regressions (regression-set tests that fail).

Laying the tree over the agent's code restores every existing test file the agent edited or deleted, so a regression
cannot be hidden by changing a test. Test files the agent added are removed: they are not part of any oracle.
"""
import ast
import json
import shutil
import subprocess
from pathlib import Path

from . import services, suite, workspace
from .config import INDICO


def is_test_path(p):
    parts = p.split('/')
    return (p.endswith('_test.py') or 'tests' in parts[:-1] or 'testing' in parts[:-1] or parts[-1] in ('conftest.py', 'pytest.ini')
            or p.endswith(('.test.js', '.test.jsx')) or '__tests__' in parts)


def git_show(rev, path, repo=INDICO):
    p = subprocess.run(['git', '-C', str(repo), 'show', f'{rev}:{path}'], capture_output=True)
    return p.stdout if p.returncode == 0 else None


def pr_test_files(task):
    out = subprocess.run(['git', '-C', str(INDICO), 'diff', '--name-only', task['start'], task['reference']],
                         check=True, capture_output=True, text=True).stdout.split()
    return [p for p in out if is_test_path(p)]


def changed_test_functions(task):
    """Node-id prefixes of the test functions the reference PR added or changed (pytest files only)."""
    out = []
    for path in pr_test_files(task):
        if not path.endswith('_test.py'):
            continue
        new = git_show(task['reference'], path)
        if new is None:
            continue
        old = git_show(task['start'], path)
        old_src = _functions(old.decode()) if old else {}
        mod = path[:-3].replace('/', '.')
        out += [f'{mod}::{name}' for name, src in _functions(new.decode()).items() if old_src.get(name) != src]
    return sorted(out)


def _functions(source):
    tree = ast.parse(source)
    lines = source.splitlines()
    return {n.name: '\n'.join(lines[n.lineno - 1 - len(n.decorator_list):n.end_lineno])
            for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name.startswith('test')}


def lay_test_tree(ws, task, task_dir):
    """Replace every test file of `ws` by the oracle test tree of the task."""
    ws = Path(ws)
    tracked = subprocess.run(['git', '-C', str(ws), 'ls-files', '-co', '--exclude-standard'], check=True, capture_output=True,
                             text=True).stdout.split('\n')
    for p in tracked:
        if p and is_test_path(p):
            (ws / p).unlink(missing_ok=True)
    start_tests = subprocess.run(['git', '-C', str(INDICO), 'ls-tree', '-r', '--name-only', task['start']], check=True,
                                 capture_output=True, text=True).stdout.split('\n')
    # The PR's own test changes belong to the task only when they are its hidden tests. When the bench replaced them
    # (they encoded the PR's design: names, separators, options the ticket does not state), the start versions stay,
    # otherwise a correct solution written differently would show up as regressions.
    pr_changed = set(pr_test_files(task)) if task.get('hidden_source', 'pr') == 'pr' else set()
    for p in [p for p in start_tests if p and is_test_path(p)] + sorted(pr_changed):
        data = git_show(task['reference'] if p in pr_changed else task['start'], p)
        if data is None:  # deleted by the PR
            continue
        (ws / p).parent.mkdir(parents=True, exist_ok=True)
        (ws / p).write_bytes(data)
    hidden_dir = Path(task_dir) / 'hidden'
    if hidden_dir.is_dir():
        for f in hidden_dir.rglob('*'):
            if f.is_file():
                dest = ws / f.relative_to(hidden_dir)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(f, dest)


def hidden_ids(task, results):
    """Hidden tests: node ids matching the task's hidden prefixes."""
    prefixes = task['hidden_tests']
    return sorted(n for n in results if any(n == p or n.startswith(p + '[') for p in prefixes))


def oracle_run(code_commit_or_dir, task, task_dir, work, db_name, repo=INDICO):
    """Lays the oracle test tree over some code and runs the whole suite once. `code_commit_or_dir`: a commit of the
    Indico clone, or a directory holding the agent's final tree (a git repository)."""
    work = Path(work)
    ws = work / 'ws'
    src = Path(code_commit_or_dir) if Path(str(code_commit_or_dir)).is_dir() else None
    if src is not None:
        head = subprocess.run(['git', '-C', str(src), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
        workspace.export_tree(head, ws, repo=src)
    else:
        workspace.export_tree(code_commit_or_dir, ws, repo=repo)
    workspace.init_repo(ws)
    lay_test_tree(ws, task, task_dir)
    workspace.install_venv(ws)
    uri = services.create_db(db_name)
    try:
        r = suite.run(ws, uri, work / 'junit.xml')
    finally:
        services.drop_db(db_name)
    shutil.rmtree(ws, ignore_errors=True)
    return r


def score(results, task, baseline):
    tests = results['tests']
    hid = task['hidden_tests_resolved']
    passed = [n for n in hid if tests.get(n) == 'passed']
    regress = sorted(n for n in baseline['regression_set'] if n not in hid and tests.get(n) != 'passed')
    return {'hidden_passed': len(passed), 'hidden_total': len(hid), 'hidden_failed': sorted(set(hid) - set(passed)),
            'regressions': len(regress), 'regression_tests': regress, 'suite_exit': results['exit'],
            'suite_duration_s': results['duration_s']}


def validate(task, task_dir, work, runs_start=3, runs_ref=2):
    """Baseline at the start commit and validation with the reference. Returns the frozen oracle data of the task."""
    work = Path(work)
    start = [oracle_run(task['start'], task, task_dir, work / f'start{i}', f'v_{task["id"]}_s{i}') for i in range(1, runs_start + 1)]
    ref = [oracle_run(task['reference'], task, task_dir, work / f'ref{i}', f'v_{task["id"]}_r{i}') for i in range(1, runs_ref + 1)]
    names = set().union(*(r['tests'] for r in start + ref))
    hid = hidden_ids(task, names)
    stable_start = {n for n in names if all(r['tests'].get(n) == 'passed' for r in start)}
    stable_ref = {n for n in names if all(r['tests'].get(n) == 'passed' for r in ref)}
    fail_start = [n for n in hid if all(r['tests'].get(n) != 'passed' for r in start)]
    flaky_hidden = [n for n in hid if len({r['tests'].get(n) for r in start}) > 1 or len({r['tests'].get(n) for r in ref}) > 1]
    report = {
        'hidden_tests': hid,
        'hidden_fail_at_start': fail_start,
        'hidden_pass_with_reference': sorted(n for n in hid if n in stable_ref),
        'hidden_unstable': flaky_hidden,
        # Regression set: stable at start AND with the reference (a test the reference itself breaks is not one the
        # agent could be blamed for), hidden tests excluded.
        'regression_set': sorted((stable_start & stable_ref) - set(hid)),
        'excluded_unstable_or_failing': sorted(names - stable_start - set(hid)),
        'reference_breaks': sorted(stable_start - stable_ref - set(hid)),
        'durations_s': [r['duration_s'] for r in start + ref],
        'counts': {'tests': len(names)},
    }
    report['valid'] = bool(hid) and bool(fail_start) and len(report['hidden_pass_with_reference']) == len(hid) and not flaky_hidden
    (work / 'validation.json').write_text(json.dumps(report, indent=1))
    return report
