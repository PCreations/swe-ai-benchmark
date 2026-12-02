"""v2 runner: implementation session, then up to K rounds of (deployment, browser QA, fix session), then the oracles.

Two kinds of run:
  - Track L: one large ticket, from the PR's parent commit (tasksL/<id>, prepared and validated like v1 tasks);
  - Track S: one step of the chained feature (trackS/S<k>), from the code the same arm and repetition left at step k-1
    (a per-chain git repository under <data>/chains/), or from the pinned commit for S1.
Usage:
  python -m bench.runner2 L <task-id> <arm> <rep>
  python -m bench.runner2 S <arm> <rep> [--upto k]
  python -m bench.runner2 batch <run-list.json>
"""
import csv
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import arms, oracle, services, stage1, suite, workspace
from .config import BENCH_ROOT, DATA, EFFORT, INDICO, MODEL, PIN, PKG, PORT, QA_ROOT, locked
from .deploy import Deployment, build_assets, node_modules_cache
from .qa import FIX_PROMPT, qa_session
from .session import SESSION_FAILED, USAGE_LIMIT, VISIBILITY_MISMATCH, Spec, launch, visibility

RUNS2 = DATA / 'runs2'
JOURNAL2 = DATA / 'journal2.csv'
CHAINS = DATA / 'chains'
TRACK_S = PKG / 'trackS'
TASKS_L = PKG / 'tasksL'
K_ROUNDS = 2
IMPL_CAPS = {'turns': 500, 'minutes': 180, 'usd': 50}
FIX_CAPS = {'turns': 250, 'minutes': 90, 'usd': 25}
CLIENT_SUFFIXES = ('.js', '.jsx', '.ts', '.tsx', '.scss', '.css', '.html', '.tpl', '.svg')
COLUMNS = ('run,track,task,arm,repetition,model_served,start,agent_cost_usd,impl_cost_usd,fix_cost_usd,qa_cost_usd,'
           'agent_minutes,agent_turns,qa_rounds,qa_bugs_r1,qa_bugs_r2,qa_bugs_total,hidden_passed,hidden_total,regressions,'
           'chain_regressions,defects_stage1,defects_qa,defects_hidden,defects_regression,delivered,'
           'lines_added,lines_removed,tests_added,cap_hit,valid,note').split(',')


class Invalid(Exception):
    def __init__(self, error, reason):
        super().__init__(f'{error}: {reason}')
        self.error, self.reason = error, reason


def git(ws, *args):
    return subprocess.run(['git', '-C', str(ws), *args], check=True, capture_output=True, text=True).stdout


def snapshot(ws, message):
    git(ws, 'add', '-A')
    git(ws, '-c', 'user.name=bench', '-c', 'user.email=bench@localhost', '-c', 'commit.gpgsign=false', 'commit', '-q', '--allow-empty',
        '--no-verify', '-m', message)
    return git(ws, 'rev-parse', 'HEAD').strip()


def session(run_id, label, ws, a, prompt, caps, out_dir, uri):
    """One implementer session (implementation or fix); raises Invalid for a cause outside the agent."""
    o = launch(Spec(run_id=f'{run_id}-{label}', workspace=ws, prompt=prompt, tools=arms.tools(a), model=MODEL, effort=EFFORT,
                    max_turns=caps['turns'], max_minutes=caps['minutes'], max_usd=caps['usd'], out_dir=out_dir,
                    extra_env={'INDICO_TEST_DATABASE_URI': uri}, extra_deny=(str(QA_ROOT),)))
    vis = visibility(o.init)
    exp = arms.expected_visibility(a)
    mem = arms.memory_files(ws)
    if o.error is not None:
        raise Invalid(o.error, o.reason)
    if not o.init:
        raise Invalid(SESSION_FAILED, 'no init event')
    if any(vis[k] != v for k, v in exp.items()) or mem != (['CLAUDE.md'] if a['guide'] else []):
        raise Invalid(VISIBILITY_MISMATCH, f'seen {vis} / {mem}')
    return o


def with_method(a, body):
    parts = [body.strip()]
    if a['instruction']:
        parts.append(a['instruction'])
    parts.append(arms.DEF['closing'])
    return '\n\n'.join(parts)


def deploy(repo, commit, name, start_commit, start_repo, qa_config=None, qa_clock=None):
    """Deployment of a committed state: exported tree, venv, node modules, web assets (rebuilt only when client files
    changed since the start commit, else copied from the start commit's build), running Indico."""
    root = DATA / 'deploy' / name
    shutil.rmtree(root, ignore_errors=True)
    ws = root / 'ws'
    workspace.export_tree(commit, ws, repo=repo)
    workspace.init_repo(ws)
    workspace.install_venv(ws)
    with locked('build'):  # one build at a time across parallel workers (shared caches, CPU)
        nm = node_modules_cache(ws)
        changed = subprocess.run(['git', '-C', str(repo), 'diff', '--name-only', start_commit, commit], capture_output=True, text=True).stdout.split() \
            if Path(repo) == Path(start_repo) else ['?.js']
        cache = DATA / 'assets' / start_commit
        if not any(p.endswith(CLIENT_SUFFIXES) for p in changed) and (cache / 'dist').exists():
            shutil.copytree(cache / 'dist', ws / 'indico/web/static/dist', copy_function=shutil.copy2)
            built = {'ok': True, 'seconds': 0, 'reused': True}
        else:
            built = build_assets(ws, nm)
            if built['ok'] and not any(p.endswith(CLIENT_SUFFIXES) for p in changed) and not (cache / 'dist').exists():
                shutil.copytree(ws / 'indico/web/static/dist', cache / 'dist')
    dep = Deployment(ws, name, PORT, PORT + 1000, extra_conf=qa_config, clock=qa_clock)
    dep.build = built
    if not built['ok']:
        return dep, 'assets build failed: ' + built.get('tail', '')[-500:]
    try:
        dep.start()
    except Exception as e:  # noqa: BLE001 - a delivery that does not deploy is a QA finding, not an invalid run
        dep.stop()
        return dep, f'application does not start: {str(e)[-800:]}'
    return dep, None


def not_deployable_report(reason):
    return ('## Bug 1: The application cannot be started\n**Steps to reproduce**\n1. Deploy the delivered version and open the '
            f'application.\n**Expected**\nThe application starts and serves its pages.\n**Observed**\n{reason}\n')


def run_unit(run_id, track, task_label, a_name, rep, ticket, ws_source, test_tree, regression_set, chain_prev_hidden=None, chain_repo=None,
             qa_config=None, row_arm=None, qa_clock=None):
    """ws_source: (repo, commit) to start from. test_tree: callable(ws) laying the oracle test files. Returns the row."""
    a = arms.arm(a_name)
    out = RUNS2 / run_id
    out.mkdir(parents=True, exist_ok=True)
    for sub in ('ws', 'cfg', 'home', 'tmp'):
        others = [p.name for p in (BENCH_ROOT / sub).glob('*') if not p.name.startswith(run_id)] if (BENCH_ROOT / sub).exists() else []
        if others:
            raise RuntimeError(f'{BENCH_ROOT / sub} holds other entries {others}: refusing to start {run_id}')
    ws = BENCH_ROOT / 'ws' / run_id
    repo, commit = ws_source
    workspace.export_tree(commit, ws, repo=repo)
    initial = workspace.init_repo(ws)
    workspace.install_venv(ws)
    arms.install(a, ws)
    db = f'r2_{run_id}'.replace('-', '_').lower()
    uri = services.create_db(db)
    started = datetime.now(UTC)
    sessions, qa_rounds = [], []
    try:
        o = session(run_id, 'impl', ws, a, arms.prompt(a, ticket), IMPL_CAPS, out / 'impl', uri)
        sessions.append(('impl', o))
        for rnd in range(1, K_ROUNDS + 1):
            head = snapshot(ws, f'bench: delivery {rnd}')
            dep, failure = deploy(ws, head, f'{run_id}-d{rnd}', initial, ws, qa_config=qa_config, qa_clock=qa_clock)
            try:
                if failure:
                    qa = {'status': 'not_deployed', 'report': not_deployable_report(failure), 'bugs': 1, 'cost_usd': 0}
                    (out / f'qa{rnd}').mkdir(exist_ok=True)
                    (out / f'qa{rnd}' / 'qa-report.md').write_text(qa['report'])
                else:
                    qa = qa_session(run_id, rnd, ticket, dep, out / f'qa{rnd}')
                    if qa['error'] == USAGE_LIMIT:
                        raise Invalid(USAGE_LIMIT, 'QA session')
                    if qa['report'] is None:
                        raise Invalid('QA_NO_REPORT', f'QA round {rnd} ended without a report twice ({qa["status"]})')
            finally:
                dep.stop()
            qa_rounds.append({k: v for k, v in qa.items() if k != 'report'} | {'assets': getattr(dep, 'build', {})})
            if not qa.get('bugs'):
                break
            o = session(run_id, f'fix{rnd}', ws, a, with_method(a, FIX_PROMPT.format(report=qa['report'].strip(), ticket=ticket.strip())),
                        FIX_CAPS, out / f'fix{rnd}', uri)
            sessions.append((f'fix{rnd}', o))
    except Invalid as e:
        (out / 'invalid.json').write_text(json.dumps({'error': e.error, 'reason': e.reason, 'at': datetime.now(UTC).isoformat()}))
        shutil.rmtree(ws, ignore_errors=True)
        services.drop_db(db)
        raise
    finally:
        services.drop_db(db)
    final = snapshot(ws, 'bench: final state')
    diff = git(ws, 'diff', '--binary', initial, final)
    (out / 'final.diff').write_text(diff)
    added = sum(1 for ln in diff.splitlines() if ln.startswith('+') and not ln.startswith('+++'))
    removed = sum(1 for ln in diff.splitlines() if ln.startswith('-') and not ln.startswith('---'))
    tests_added = sum(1 for ln in diff.splitlines() if ln.startswith('+') and ln[1:].lstrip().startswith(('def test_', 'async def test_')))

    # Oracles on the final state: the oracle test tree laid over the agent's code, the whole suite once.
    ows = DATA / 'oracle2' / run_id / 'ws'
    workspace.export_tree(final, ows, repo=ws)
    workspace.init_repo(ows)
    test_tree(ows)
    workspace.install_venv(ows)
    odb = f'o2_{run_id}'.replace('-', '_').lower()
    ouri = services.create_db(odb)
    try:
        res = suite.run(ows, ouri, out / 'oracle' / 'junit.xml')
    finally:
        services.drop_db(odb)
    shutil.rmtree(ows.parent, ignore_errors=True)
    tests = res['tests']
    hidden = sorted(test_tree.hidden_ids(tests))
    passed = [n for n in hidden if tests[n] == 'passed']
    regress = sorted(n for n in regression_set if tests.get(n) != 'passed')
    chain_regress = sorted(n for n in (chain_prev_hidden or []) if tests.get(n) != 'passed')
    (out / 'oracle.json').write_text(json.dumps({'hidden': {n: tests[n] for n in hidden}, 'regressions': regress,
                                                  'chain_regressions': chain_regress, 'suite_duration_s': res['duration_s']}, indent=1))

    if chain_repo is not None:
        if not (Path(chain_repo) / '.git').exists():
            Path(chain_repo).mkdir(parents=True, exist_ok=True)
            subprocess.run(['git', 'init', '-q', str(chain_repo)], check=True)
        # A rerun of a superseded step: keep the earlier code under refs/superseded/, then record the new one.
        if subprocess.run(['git', '-C', str(chain_repo), 'rev-parse', '-q', '--verify', f'refs/heads/{run_id}'], capture_output=True).returncode == 0:
            n = 1
            while subprocess.run(['git', '-C', str(chain_repo), 'rev-parse', '-q', '--verify', f'refs/superseded/{run_id}-{n}'], capture_output=True).returncode == 0:
                n += 1
            subprocess.run(['git', '-C', str(chain_repo), 'update-ref', f'refs/superseded/{run_id}-{n}', f'refs/heads/{run_id}'], check=True)
            subprocess.run(['git', '-C', str(chain_repo), 'update-ref', '-d', f'refs/heads/{run_id}'], check=True)
        subprocess.run(['git', '-C', str(chain_repo), 'fetch', '-q', str(ws), f'{final}:refs/heads/{run_id}'], check=True)

    s1 = {'defects_stage1': 0}
    for label, o in sessions:
        r = stage1.analyse(o.raw_path.read_text(), str(ws))
        s1['defects_stage1'] += r['defects_stage1']
    shutil.rmtree(ws, ignore_errors=True)

    def cost(o):
        return o.result.get('total_cost_usd') or 0

    impl_cost = cost(sessions[0][1])
    fix_cost = sum(cost(o) for label, o in sessions[1:])
    qa_cost = sum(q.get('cost_usd') or 0 for q in qa_rounds)
    bugs = [q.get('bugs') or 0 for q in qa_rounds]
    row = {
        'run': run_id, 'track': track, 'task': task_label, 'arm': a_name, 'repetition': rep,
        'model_served': '+'.join(sorted({m for _, o in sessions for m in o.served})), 'start': started.isoformat(timespec='seconds'),
        'agent_cost_usd': round(impl_cost + fix_cost, 4), 'impl_cost_usd': round(impl_cost, 4), 'fix_cost_usd': round(fix_cost, 4),
        'qa_cost_usd': round(qa_cost, 4),
        'agent_minutes': round(sum(o.duration_s for _, o in sessions) / 60, 2), 'agent_turns': sum(o.result.get('num_turns') or 0 for _, o in sessions),
        'qa_rounds': len(qa_rounds), 'qa_bugs_r1': bugs[0] if bugs else '', 'qa_bugs_r2': bugs[1] if len(bugs) > 1 else '',
        'qa_bugs_total': sum(bugs), 'hidden_passed': len(passed), 'hidden_total': len(hidden), 'regressions': len(regress),
        'chain_regressions': len(chain_regress), 'defects_stage1': s1['defects_stage1'], 'defects_qa': sum(bugs),
        'defects_hidden': len(hidden) - len(passed), 'defects_regression': len(regress) + len(chain_regress),
        'lines_added': added, 'lines_removed': removed, 'tests_added': tests_added,
        'cap_hit': '+'.join(f'{label}:{o.status}' for label, o in sessions if o.status in ('capped', 'timeout')), 'valid': 1,
        'note': '',
    }
    # Delivered defects: what the oracles find after the loop (no review: dropped by the owner on 2026-12-01).
    row['delivered'] = row['defects_hidden'] + row['defects_regression']
    if row_arm is not None:  # debt probe: the implementer is arm A, the row belongs to the chain's arm
        row['arm'] = row_arm
        row['note'] = (row['note'] + f' probe implemented by arm {a_name}').strip()
    (out / 'result.json').write_text(json.dumps({'row': row, 'qa_rounds': qa_rounds, 'final_commit': final,
                                                 'sessions': [{'label': lb, 'status': o.status, 'cost': cost(o), 'turns': o.result.get('num_turns'),
                                                               'minutes': round(o.duration_s / 60, 2)} for lb, o in sessions]}, indent=1))
    with locked('journal'):
        new = not JOURNAL2.exists()
        with JOURNAL2.open('a', newline='') as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            if new:
                w.writeheader()
            w.writerow({k: row.get(k, '') for k in COLUMNS})
    return row, final, passed


class TestTree:
    """Lays the oracle test files of a unit over a tree: the test files of a base commit, plus hidden test dirs."""

    def __init__(self, base_commit, hidden_dirs, pr_task=None):
        self.base_commit, self.hidden_dirs, self.pr_task = base_commit, [Path(d) for d in hidden_dirs], pr_task
        # The hidden tests of the unit: every test of its own hidden files (the last dir), or the PR's listed tests.
        self.prefixes = []
        if self.hidden_dirs:
            own = self.hidden_dirs[-1]
            self.prefixes += [str(f.relative_to(own))[:-3].replace('/', '.') + '::' for f in own.rglob('*_test.py')]
        if pr_task and pr_task.get('hidden_source') == 'pr':
            self.prefixes += list(pr_task['hidden_tests'])

    def hidden_ids(self, tests):
        return [n for n in tests if any(n.startswith(p) if p.endswith('::') else (n == p or n.startswith(p + '[')) for p in self.prefixes)]

    def __call__(self, ws):
        task = self.pr_task or {'start': self.base_commit, 'reference': self.base_commit, 'hidden_source': 'bench'}
        oracle.lay_test_tree(ws, task, Path('/nonexistent'))
        for d in self.hidden_dirs:
            for f in d.rglob('*'):
                if f.is_file():
                    dest = Path(ws) / f.relative_to(d)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(f, dest)


def run_l(task_id, a_name, rep):
    d = TASKS_L / task_id
    task = json.loads((d / 'task.json').read_text())
    orc = json.loads((d / 'oracle.json').read_text())
    run_id = f'{task_id}-{a_name}-r{rep}'
    if (RUNS2 / run_id / 'result.json').exists():
        return 'skipped', run_id
    tree = TestTree(task['start'], [d / 'hidden'] if (d / 'hidden').is_dir() else [], pr_task={**task, 'hidden_tests': orc['hidden_tests']})
    row, _, _ = run_unit(run_id, 'L', task_id, a_name, rep, (d / 'ticket.md').read_text(), (INDICO, task['start']), tree, orc['regression_set'],
                         qa_config=task.get('qa_config'))
    return 'done', row


def run_s(a_name, rep, upto=7):
    """The chain of one arm and repetition, step by step, resuming after the last recorded step. Step k starts from
    the final state the same chain left at step k-1 (kept in <data>/chains/<arm>-r<rep>/repo)."""
    chain = CHAINS / f'{a_name}-r{rep}'
    chain.mkdir(parents=True, exist_ok=True)
    state_f = chain / 'state.json'
    state = json.loads(state_f.read_text()) if state_f.exists() else {'heads': {}, 'passed_hidden': []}
    baseline = json.loads((DATA / 'phase0/baseline-pin/baseline.json').read_text())['stable_passing']
    results = []
    for k in range(1, upto + 1):
        if str(k) in state['heads']:
            continue
        run_id = f'S{k}-{a_name}-r{rep}'
        source = (INDICO, PIN) if k == 1 else (chain / 'repo', state['heads'][str(k - 1)])
        tree = TestTree(PIN, [TRACK_S / f'S{j}' / 'hidden' for j in range(1, k + 1)])
        task = json.loads((TRACK_S / f'S{k}' / 'task.json').read_text())
        row, final, passed = run_unit(run_id, 'S', f'S{k}', a_name, rep, (TRACK_S / f'S{k}' / 'ticket.md').read_text(), source, tree,
                                      baseline, chain_prev_hidden=state['passed_hidden'], chain_repo=chain / 'repo',
                                      qa_config=task.get('qa_config'), qa_clock=task.get('qa_clock'))
        state['heads'][str(k)] = final
        state['passed_hidden'] = sorted(set(state['passed_hidden']) | set(passed))
        state_f.write_text(json.dumps(state, indent=1))
        results.append(row)
    return results


def run_probe(chain_arm, rep, implementer='A'):
    """Debt probe: S8 implemented by a neutral agent (arm A) on the S7 code of one chain. Its cost, QA findings,
    hidden-test failures and regressions of S1-S7 measure what the chain's code costs the next developer."""
    chain = CHAINS / f'{chain_arm}-r{rep}'
    state = json.loads((chain / 'state.json').read_text())
    if '7' not in state['heads']:
        raise RuntimeError(f'chain {chain_arm}-r{rep} has no S7 yet')
    run_id = f'P8-{chain_arm}-r{rep}'
    if (RUNS2 / run_id / 'result.json').exists():
        return 'skipped', run_id
    baseline = json.loads((DATA / 'phase0/baseline-pin/baseline.json').read_text())['stable_passing']
    tree = TestTree(PIN, [TRACK_S / f'S{j}' / 'hidden' for j in range(1, 9)])
    row, _, _ = run_unit(run_id, 'P', 'S8', implementer, rep, (TRACK_S / 'S8' / 'ticket.md').read_text(), (chain / 'repo', state['heads']['7']),
                         tree, baseline, chain_prev_hidden=state['passed_hidden'], row_arm=chain_arm)
    return 'done', row


def batch(run_list, max_attempts=3):
    """Entries: {"track": "L", "task", "arm", "rep"} or {"track": "S", "arm", "rep", "step"} (runs the chain up to
    that step). Stops at the first usage-limit refusal; a session that fails outright is retried after a pause."""
    from .backup import main as backup
    for e in json.loads(Path(run_list).read_text())['runs']:
        label = f'{e["track"]} {e.get("task") or ("S8 probe" if e["track"] == "P" else "S" + str(e["step"]))} {e["arm"]} r{e["rep"]}'
        for attempt in range(1, max_attempts + 1):
            try:
                if e['track'] == 'L':
                    status, _ = run_l(e['task'], e['arm'], e['rep'])
                elif e['track'] == 'P':
                    status, _ = run_probe(e['arm'], e['rep'])
                else:
                    run_s(e['arm'], e['rep'], e['step'])
                    status = 'done'
                print(f'{datetime.now(UTC):%H:%M:%S} {label}: {status}', flush=True)
                break
            except Invalid as inv:
                print(f'{datetime.now(UTC):%H:%M:%S} {label} attempt {attempt}: invalid {inv.error} {inv.reason[:200]}', flush=True)
                if inv.error == USAGE_LIMIT:
                    print('STOP: usage limit reached; not launching more.', flush=True)
                    return 4
                if attempt == max_attempts:
                    print(f'STOP: {label} invalid after {max_attempts} attempts', flush=True)
                    return 2
                if inv.error == SESSION_FAILED:
                    __import__('time').sleep((60, 300, 900)[attempt - 1])
        try:
            with locked('backup'):
                print(f'backup: {backup(f"v2 {label}")}', flush=True)
        except Exception as ex:  # noqa: BLE001
            print(f'backup failed: {ex}', flush=True)
    return 0


def make_list(name, seed, reps, l_tasks, s_steps, arm_names=('A', 'B', 'C', 'Q')):
    """Shuffled run list. Track S entries keep their order within a chain (step k after step k-1)."""
    import random
    rng = random.Random(seed)
    l_runs = [{'track': 'L', 'task': t, 'arm': a, 'rep': r} for t in l_tasks for a in arm_names for r in range(1, reps + 1)]
    rng.shuffle(l_runs)
    chains = {(a, r): [{'track': 'S', 'arm': a, 'rep': r, 'step': k} for k in range(1, s_steps + 1)] for a in arm_names for r in range(1, reps + 1)}
    out = list(l_runs)
    for key in sorted(chains):
        for e in chains[key]:  # insert each step after its predecessor, at a random later position
            prev = max((i for i, x in enumerate(out) if x.get('track') == 'S' and (x['arm'], x['rep']) == key), default=-1)
            out.insert(rng.randint(prev + 1, len(out)), e)
    path = PKG / 'runs' / f'{name}.json'
    path.write_text(json.dumps({'name': name, 'seed': seed, 'repetitions': reps, 'l_tasks': list(l_tasks), 's_steps': s_steps,
                                'arms': list(arm_names), 'runs': out}, indent=1))
    return path


if __name__ == '__main__':
    cmd, *args = sys.argv[1:]
    if cmd == 'L':
        print(run_l(args[0], args[1], int(args[2])))
    elif cmd == 'S':
        print(run_s(args[0], int(args[1]), int(args[args.index('--upto') + 1]) if '--upto' in args else 7))
    elif cmd == 'batch':
        sys.exit(batch(args[0]))
