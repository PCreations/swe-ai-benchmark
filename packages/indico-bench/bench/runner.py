"""One run = one task, one arm, one repetition, one fresh headless session; then the three oracles and the journal.

Usage:
  python -m bench.runner run <task-id> <arm> <repetition>      # one run (skipped if already recorded)
  python -m bench.runner batch <run-list.json> [--limit N]      # a shuffled run list, in order, stopping on failures
  python -m bench.runner list <name> <seed> <rep> <task-id>...  # writes runs/<name>.json, arms interleaved by the seed
  python -m bench.runner rescore <task-id> <attempt-dir> [label] # oracles again on start + final.diff
"""
import csv
import json
import random
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import arms, oracle, review, services, stage1, workspace
from .config import BENCH_ROOT, DATA, EFFORT, MODEL, PKG
from .session import MODEL_MISMATCH, SESSION_FAILED, USAGE_LIMIT, VISIBILITY_MISMATCH, Spec, launch, visibility

TASKS = PKG / 'tasks'
RUNS = DATA / 'runs'
JOURNAL = DATA / 'journal.csv'
INVALID = DATA / 'invalid.csv'
COLUMNS = ('run,task,arm,repetition,model_served,start,duration_min,turns,tokens_input,tokens_cache_write,tokens_cache_read,'
           'tokens_output,cost_usd,assumptions_noted,hidden_passed,hidden_total,regressions,defects_stage1,defects_stage2,'
           'defects_stage3,defects_stage4,review_score,lines_added,lines_removed,tests_added,cap_hit,valid,note').split(',')
DEFAULT_CAPS = {'turns': 150, 'minutes': 60, 'usd': 15}


def load_task(task_id):
    # Frozen tasks live in tasks/Txx; a candidate (candidates/pr<N>) can be run for the dry run only.
    d = TASKS / task_id if not task_id.startswith('pr') else PKG / 'candidates' / task_id
    task = json.loads((d / 'task.json').read_text())
    task['ticket'] = (d / 'ticket.md').read_text()
    o = json.loads((d / 'oracle.json').read_text())
    task['hidden_tests_resolved'] = o['hidden_tests']
    return task, d, o


def sh(ws, *args):
    return subprocess.run(['git', '-C', str(ws), *args], check=True, capture_output=True, text=True).stdout


def diff_stats(diff):
    added = removed = tests = 0
    for line in diff.splitlines():
        if line.startswith('+') and not line.startswith('+++'):
            added += 1
            tests += line.lstrip('+').lstrip().startswith(('def test_', 'async def test_'))
        elif line.startswith('-') and not line.startswith('---'):
            removed += 1
    return added, removed, tests


def record_invalid(run_id, attempt, error, reason):
    new = not INVALID.exists()
    with INVALID.open('a', newline='') as f:
        w = csv.writer(f)
        if new:
            w.writerow(['run', 'attempt', 'time', 'error', 'reason'])
        w.writerow([run_id, attempt, datetime.now(UTC).isoformat(timespec='seconds'), error, reason[:500]])


def append_journal(row):
    new = not JOURNAL.exists()
    with JOURNAL.open('a', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, '') for k in COLUMNS})


def run_one(task_id, arm_name, rep, attempt=1):
    """Returns ('done' | 'skipped' | 'invalid', detail)."""
    run_id = f'{task_id}-{arm_name}-r{rep}'
    out = RUNS / run_id
    if (out / 'result.json').exists():
        return 'skipped', run_id
    task, task_dir, orc = load_task(task_id)
    a = arms.arm(arm_name)
    caps = {**DEFAULT_CAPS, **task.get('caps', {})}
    att = out / f'attempt{attempt}'
    shutil.rmtree(att, ignore_errors=True)
    att.mkdir(parents=True)
    ws = BENCH_ROOT / 'ws' / run_id
    # Nothing but this run may be visible under /srv/bench: another workspace (a probe at a newer commit, another
    # run) could hold the solution or another arm's work.
    for sub in ('ws', 'cfg', 'home', 'tmp'):
        others = [p.name for p in (BENCH_ROOT / sub).glob('*') if p.name != run_id] if (BENCH_ROOT / sub).exists() else []
        if others:
            raise RuntimeError(f'{BENCH_ROOT / sub} holds other entries {others}: refusing to start {run_id}')
    workspace.build(task['start'], ws)
    initial = sh(ws, 'rev-parse', 'HEAD').strip()
    arms.install(a, ws)
    mem = arms.memory_files(ws)
    expected_mem = ['CLAUDE.md'] if a['guide'] else []
    db = f'run_{run_id.replace("-", "_").lower()}'
    uri = services.create_db(db)
    started = datetime.now(UTC)
    try:
        o = launch(Spec(run_id=run_id, workspace=ws, prompt=arms.prompt(a, task['ticket']), tools=arms.tools(a), model=MODEL,
                        effort=EFFORT, max_turns=caps['turns'], max_minutes=caps['minutes'], max_usd=caps['usd'], out_dir=att,
                        extra_env={'INDICO_TEST_DATABASE_URI': uri}))
    finally:
        services.drop_db(db)
    vis = visibility(o.init)
    exp = arms.expected_visibility(a)
    (att / 'visibility.json').write_text(json.dumps({'seen': vis, 'expected': exp, 'memory_files': mem}, indent=1))
    error, reason = o.error, o.reason
    if error is None and (any(vis[k] != v for k, v in exp.items()) or mem != expected_mem):
        error, reason = VISIBILITY_MISMATCH, f'seen {vis} / {mem}, expected {exp} / {expected_mem}'
    if error is None and not o.init:
        error, reason = SESSION_FAILED, 'no init event'
    if error is not None:
        record_invalid(run_id, attempt, error, reason)
        shutil.rmtree(ws, ignore_errors=True)
        return 'invalid', (error, reason)

    # Final state of the agent's work, as a commit of its repository (guide, skills and .venv are git-excluded).
    sh(ws, 'add', '-A')
    sh(ws, '-c', 'user.name=bench', '-c', 'user.email=bench@localhost', '-c', 'commit.gpgsign=false', 'commit', '-q',
       '--allow-empty', '--no-verify', '-m', 'bench: final state')
    diff = sh(ws, 'diff', '--binary', initial, 'HEAD')
    (att / 'final.diff').write_text(diff)
    added, removed, tests_added = diff_stats(diff)

    scored = oracle.score(oracle.oracle_run(ws, task, task_dir, att / 'oracle', f'o_{run_id.replace("-", "_").lower()}'), task,
                          {'regression_set': orc['regression_set']})
    (att / 'oracle.json').write_text(json.dumps(scored, indent=1))
    s1 = stage1.analyse(o.raw_path.read_text(), str(ws))
    (att / 'stage1.json').write_text(json.dumps(s1, indent=1))
    shutil.rmtree(ws, ignore_errors=True)
    rv = review.review(run_id, task['ticket'], diff, att / 'review')
    (att / 'review.json').write_text(json.dumps(rv, indent=1))

    usage = (o.result.get('modelUsage') or {}).get(MODEL, {})
    final_text = o.result.get('result') or ''
    rvd = rv['review'] or {}
    row = {
        'run': run_id, 'task': task_id, 'arm': arm_name, 'repetition': rep, 'model_served': '+'.join(o.served),
        'start': started.isoformat(timespec='seconds'), 'duration_min': round(o.duration_s / 60, 2),
        'turns': o.result.get('num_turns'), 'tokens_input': usage.get('inputTokens'),
        'tokens_cache_write': usage.get('cacheCreationInputTokens'), 'tokens_cache_read': usage.get('cacheReadInputTokens'),
        'tokens_output': usage.get('outputTokens'), 'cost_usd': o.result.get('total_cost_usd'),
        'assumptions_noted': int('assum' in final_text.lower()),
        'hidden_passed': scored['hidden_passed'], 'hidden_total': scored['hidden_total'], 'regressions': scored['regressions'],
        'defects_stage1': s1['defects_stage1'], 'defects_stage2': scored['hidden_total'] - scored['hidden_passed'],
        'defects_stage3': scored['regressions'], 'defects_stage4': len(rvd.get('defects', [])) if rv['review'] else '',
        'review_score': rvd.get('score', ''), 'lines_added': added, 'lines_removed': removed, 'tests_added': tests_added,
        'cap_hit': o.status if o.status in ('capped', 'timeout') else '', 'valid': 1,
        'note': '' if rv['review'] else f'review {rv["status"]} {rv["error"] or "unparsed"}',
    }
    result = {'row': row, 'attempt': attempt, 'session_status': o.status, 'session_reason': o.reason, 'oracle': scored,
              'stage1': s1, 'review': rv, 'review_cost_usd': rv.get('cost_usd'), 'caps': caps, 'arms_fingerprint': arms.fingerprint()}
    (out / 'result.json').write_text(json.dumps(result, indent=1))
    append_journal(row)
    return 'done', row


def rescore(task_id, attempt_dir, label='rescore'):
    """Re-runs the hidden-test and regression oracles on a recorded run: start commit + final.diff. Used to check that
    the oracles give the same result twice, and to rescore after an oracle fix. Writes <attempt>/oracle-<label>.json."""
    attempt_dir = Path(attempt_dir)
    task, task_dir, orc = load_task(task_id)
    ws = BENCH_ROOT / 'ws' / f'{label}-{attempt_dir.parent.name}'
    workspace.export_tree(task['start'], ws)
    workspace.init_repo(ws)
    diff = attempt_dir / 'final.diff'
    if diff.stat().st_size:
        subprocess.run(['git', '-C', str(ws), 'apply', '--binary', str(diff)], check=True)
    sh(ws, 'add', '-A')
    sh(ws, '-c', 'commit.gpgsign=false', 'commit', '-q', '--allow-empty', '-m', 'rescore')
    db = f'{label}_{attempt_dir.parent.name.replace("-", "_").lower()}'
    scored = oracle.score(oracle.oracle_run(ws, task, task_dir, attempt_dir / f'oracle-{label}', db), task,
                          {'regression_set': orc['regression_set']})
    shutil.rmtree(ws, ignore_errors=True)
    (attempt_dir / f'oracle-{label}.json').write_text(json.dumps(scored, indent=1))
    return scored


def apply_rescore(run_id, label):
    """Replaces a run's oracle results by those of a rescore (after an oracle fix) and keeps the old ones."""
    path = RUNS / run_id / 'result.json'
    res = json.loads(path.read_text())
    new = json.loads((RUNS / run_id / f'attempt{res["attempt"]}' / f'oracle-{label}.json').read_text())
    res.setdefault('oracle_history', []).append(res['oracle'])
    res['oracle'] = new
    row = res['row']
    row.update({'hidden_passed': new['hidden_passed'], 'hidden_total': new['hidden_total'], 'regressions': new['regressions'],
                'defects_stage2': new['hidden_total'] - new['hidden_passed'], 'defects_stage3': new['regressions']})
    row['note'] = (row.get('note', '') + f' rescored:{label}').strip()
    path.write_text(json.dumps(res, indent=1))


def rebuild_journal():
    """journal.csv is derived: one line per recorded run, from its result.json, in start order."""
    rows = sorted((json.loads(p.read_text())['row'] for p in RUNS.glob('*/result.json')), key=lambda r: r['start'])
    JOURNAL.unlink(missing_ok=True)
    for r in rows:
        append_journal(r)
    return len(rows)


PAUSES = (60, 300, 900)  # after a session that failed outright: 1, 5, then 15 minutes (as packages/no-net)


def batch(run_list, limit=None, max_consecutive_failures=3, max_attempts=3):
    runs = json.loads(Path(run_list).read_text())['runs']
    done = consecutive = 0
    for r in runs:
        if limit is not None and done >= limit:
            break
        run_dir = RUNS / f'{r["task"]}-{r["arm"]}-r{r["rep"]}'
        first = 1 + max((int(p.name[7:]) for p in run_dir.glob('attempt*') if p.name[7:].isdigit()), default=0)
        if (run_dir / 'result.json').exists():
            first = 1
        for attempt in range(first, first + max_attempts):
            status, detail = run_one(r['task'], r['arm'], r['rep'], attempt)
            print(f'{datetime.now(UTC):%H:%M:%S} {r["task"]}-{r["arm"]}-r{r["rep"]} attempt {attempt}: {status} {detail if status != "done" else ""}', flush=True)
            if status != 'invalid':
                consecutive = 0
                break
            consecutive += 1
            if detail[0] == USAGE_LIMIT:
                print(f'STOP: usage limit reached ({detail[1][:200]}); not launching more.', flush=True)
                return 4
            if consecutive >= max_consecutive_failures:
                print(f'STOP: {consecutive} invalid sessions in a row; not launching more. Last: {detail}', flush=True)
                return 2
            if detail[0] == SESSION_FAILED:
                time.sleep(PAUSES[min(attempt - 1, 2)])
            elif detail[0] == MODEL_MISMATCH:
                print('STOP: wrong model served; not launching more.', flush=True)
                return 3
        else:
            print(f'STOP: {r} invalid after {max_attempts} attempts', flush=True)
            return 2
        if status == 'done':
            done += 1
            try:  # back up after each run (data branch authorized at gate 0); a failed backup never stops the batch
                from .backup import main as backup
                label = f'run {r["task"]}-{r["arm"]}-r{r["rep"]}'
                print(f'backup: {backup(label)}', flush=True)
            except Exception as e:  # noqa: BLE001
                print(f'backup failed: {e}', flush=True)
    return 0


def make_list(name, seed, reps, task_ids, arm_names=('A', 'B', 'C')):
    runs = [{'task': t, 'arm': a, 'rep': r} for t in task_ids for a in arm_names for r in range(1, reps + 1)]
    random.Random(seed).shuffle(runs)
    path = PKG / 'runs' / f'{name}.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({'name': name, 'seed': seed, 'repetitions': reps, 'tasks': list(task_ids), 'runs': runs}, indent=1))
    return path


if __name__ == '__main__':
    cmd, *args = sys.argv[1:]
    if cmd == 'run':
        print(run_one(args[0], args[1], int(args[2])))
    elif cmd == 'batch':
        lim = int(args[args.index('--limit') + 1]) if '--limit' in args else None
        sys.exit(batch(args[0], lim))
    elif cmd == 'rescore':
        r = rescore(args[0], args[1], args[2] if len(args) > 2 else 'rescore')
        print(json.dumps({k: v for k, v in r.items() if k != 'regression_tests'}, indent=1))
    elif cmd == 'apply-rescore':
        apply_rescore(args[0], args[1])
        print(rebuild_journal(), 'rows')
    elif cmd == 'journal':
        print(rebuild_journal(), 'rows')
    elif cmd == 'list':
        print(make_list(args[0], int(args[1]), int(args[2]), args[3:]))
