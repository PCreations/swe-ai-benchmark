"""v2: freeze the accepted and validated Track L candidates into tasksL/Lxx, in draw order, up to each type's target.
Usage: python -m bench.freezeL"""
import json
import shutil

from .config import PKG
from .draw import TYPES

CAND = PKG / 'candidatesL'
OUT = PKG / 'tasksL'


def main():
    draw = json.loads((PKG / 'records/v2/drawL.json').read_text())
    chosen, per = [], {}
    for t in TYPES:
        for pr in draw['draw_order'][t]:
            d = CAND / f'pr{pr}'
            a, o = d / 'authoring.json', d / 'oracle.json'
            if per.get(t, 0) >= draw['task_targets'][t]:
                break
            if a.exists() and json.loads(a.read_text())['status'] == 'accepted' and o.exists() and json.loads(o.read_text())['valid']:
                chosen.append((t, pr))
                per[t] = per.get(t, 0) + 1
    if OUT.exists():
        shutil.rmtree(OUT)
    index = []
    for i, (t, pr) in enumerate(chosen, 1):
        tid = f'L{i:02d}'
        dst = OUT / tid
        shutil.copytree(CAND / f'pr{pr}', dst, ignore=shutil.ignore_patterns('quick.json', 'source.md'))
        task = json.loads((dst / 'task.json').read_text())
        orc = json.loads((dst / 'oracle.json').read_text())
        task['id'] = tid
        task['hidden_tests'] = orc['hidden_tests']
        (dst / 'task.json').write_text(json.dumps(task, indent=1))
        title = (dst / 'ticket.md').read_text().splitlines()[0].lstrip('# ').strip()
        (dst / 'task.md').write_text(
            f'# {tid} · {title}\n- Type: {t}\n- Source: PR #{pr}, merged {task["merged_at"]}\n- Start commit: {task["start"]}\n'
            f'- Reference commit: {task["reference"]}\n- Text given to the agent: `ticket.md` (product ticket rewritten from the PR '
            'and its issues, with acceptance criteria and an Expected interface)\n'
            f'- Hidden tests: {len(orc["hidden_tests"])} ({task["hidden_source"]}), sha256 ' + ', '.join(f'`{p}` {h[:16]}' for p, h in orc['hidden_sha256'].items()) +
            f'\n- Modules: {", ".join(task["modules"])}\n- Caps per implementation session: {task["caps"]}\n'
            f'- Regression set: {len(orc["regression_set"])} tests\n')
        index.append({'id': tid, 'pr': pr, 'type': t, 'merged_at': task['merged_at'], 'title': title})
    (OUT / 'index.json').write_text(json.dumps({'per_type': per, 'tasks': index}, indent=1))
    print(json.dumps({'per_type': per, 'tasks': [(x['id'], x['pr'], x['title'][:60]) for x in index]}, indent=1))


if __name__ == '__main__':
    main()
