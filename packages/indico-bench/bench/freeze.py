"""Phase 1, last step: freeze the accepted and validated candidates into tasks/Txx/, with their cards.

Task ids follow the order of types (draw.TYPES) and, within a type, the draw order. The mini-pilot tasks are drawn from
the frozen tasks with the same seed. Usage: python -m bench.freeze
"""
import json
import random
import shutil

from .draw import SEED, TYPES
from .prepare import CAND
from .runner import TASKS
from .config import PKG

CARD = '''# {id} · {title}
- Type: {type}
- Source: PR #{pr}, issue {issues}, merged {merged}
- Start commit: {start}
- Reference commit (squash of the PR): {reference}
- Text given to the agent: `ticket.md` (the issue as written; links to PRs, commits and code lines, and images removed)
- Prepared answers to likely questions: none. The agent cannot ask; it is told to decide and state its assumptions.
- Hidden tests: {hidden_desc}
{hidden_hashes}
- Modules touched by the reference solution: {modules}
- Touches code the ticket does not name: {unnamed}
- Caps: {turns} turns, {minutes} minutes, {usd} dollars
- Oracle validation: {n_hidden} hidden tests ({n_fail} fail at start, all pass with the reference, stable over 3+2 runs); regression set of {n_reg} tests
'''


def main():
    draw = json.loads((PKG / 'records/phase1/draw.json').read_text())
    accepted = []
    for t in TYPES:
        for pr in draw['draw_order'][t]:
            d = CAND / f'pr{pr}'
            a = d / 'authoring.json'
            o = d / 'oracle.json'
            if a.exists() and json.loads(a.read_text())['status'] == 'accepted' and o.exists() and json.loads(o.read_text())['valid']:
                accepted.append((t, pr))
    tf = PKG / 'records/phase1/targets.json'
    targets = {k: v for k, v in json.loads(tf.read_text()).items() if not k.startswith('$')} if tf.exists() else draw['task_targets']
    chosen, per_type = [], {}
    for t, pr in accepted:
        if per_type.get(t, 0) < targets[t]:
            chosen.append((t, pr))
            per_type[t] = per_type.get(t, 0) + 1
    if TASKS.exists():
        shutil.rmtree(TASKS)
    index = []
    for i, (t, pr) in enumerate(chosen, 1):
        tid = f'T{i:02d}'
        src = CAND / f'pr{pr}'
        dst = TASKS / tid
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns('quick.json'))
        task = json.loads((dst / 'task.json').read_text())
        orc = json.loads((dst / 'oracle.json').read_text())
        task['id'] = tid
        task['hidden_tests'] = orc['hidden_tests']
        (dst / 'task.json').write_text(json.dumps(task, indent=1))
        title = (dst / 'ticket.md').read_text().splitlines()[0].lstrip('# ').strip()
        hashes = '\n'.join(f'  - `{p}` sha256 {h}' for p, h in orc['hidden_sha256'].items())
        desc = ('the test functions the reference PR added or changed, in the PR\'s test files' if task['hidden_source'] == 'pr'
                else 'written by the bench against the ticket\'s behaviour, `hidden/`')
        (dst / 'task.md').write_text(CARD.format(
            id=tid, title=title, type=t, pr=pr, issues=', '.join(f'#{n}' for n in (task['issue'] if isinstance(task['issue'], list) else [task['issue']])), merged=task['merged_at'],
            start=task['start'], reference=task['reference'], hidden_desc=desc, hidden_hashes=hashes,
            modules=', '.join(task['modules']), unnamed='yes' if task['touches_unnamed_code'] else 'no',
            turns=task['caps']['turns'], minutes=task['caps']['minutes'], usd=task['caps']['usd'],
            n_hidden=len(orc['hidden_tests']), n_fail=len(orc['hidden_fail_at_start']), n_reg=len(orc['regression_set'])))
        index.append({'id': tid, 'pr': pr, 'type': t, 'merged_at': task['merged_at'], 'modules': task['modules'],
                      'touches_unnamed_code': task['touches_unnamed_code'], 'title': title})
    ids = [x['id'] for x in index]
    mini = sorted(random.Random(SEED).sample(ids, 3)) if len(ids) >= 3 else ids
    summary = {'seed': SEED, 'targets': targets, 'per_type': per_type, 'tasks': index, 'mini_pilot': mini,
               'main_batch': [i for i in ids if i not in mini],
               'unnamed_share': sum(x['touches_unnamed_code'] for x in index) / max(len(index), 1)}
    (TASKS / 'index.json').write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != 'tasks'}, indent=1))


if __name__ == '__main__':
    main()
