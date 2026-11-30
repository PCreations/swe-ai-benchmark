"""Export of the run data for the live dashboard (an attached CSV, re-uploaded as the batch progresses).
Usage: python -m bench.dashboard <out.csv>"""
import csv
import json
import sys

from .config import PKG
from .runner import RUNS

COLS = ('run', 'task', 'type', 'phase', 'arm', 'repetition', 'start', 'duration_min', 'turns', 'cost_usd', 'review_cost_usd',
        'hidden_passed', 'hidden_total', 'regressions', 'defects_stage1', 'defects_stage2', 'defects_stage3', 'defects_stage4',
        'delivered', 'review_score', 'rv_conventions', 'rv_reuse', 'rv_scope', 'rv_readability', 'rv_tests', 'rv_risk',
        'lines_added', 'lines_removed', 'tests_added', 'cap_hit')
TYPE_FR = {'multi-module feature': 'Fonctionnalité', 'symptom-only bug': 'Bug (symptôme)', 'changed rule': 'Règle modifiée',
           'small local task': 'Tâche locale'}


def main(out):
    idx = json.loads((PKG / 'tasks/index.json').read_text())
    types = {t['id']: TYPE_FR.get(t['type'], t['type']) for t in idx['tasks']}
    rows = []
    for p in RUNS.glob('*/result.json'):
        res = json.loads(p.read_text())
        r = dict(res['row'])
        r['type'] = types.get(r['task'], '')
        r['phase'] = 'Mini-pilote' if r['task'] in idx['mini_pilot'] else 'Lot principal'
        r['review_cost_usd'] = res.get('review_cost_usd') or 0
        s4 = int(r['defects_stage4']) if str(r['defects_stage4']) != '' else 0
        r['delivered'] = int(r['defects_stage2']) + int(r['defects_stage3']) + s4
        scores = ((res.get('review') or {}).get('review') or {}).get('scores') or {}
        for k in ('conventions', 'reuse', 'scope', 'readability', 'tests', 'risk'):
            r[f'rv_{k}'] = scores.get(k, '')
        rows.append(r)
    rows.sort(key=lambda r: r['start'])
    with open(out, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    return len(rows)


if __name__ == '__main__':
    print(main(sys.argv[1]))
