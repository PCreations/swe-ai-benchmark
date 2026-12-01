"""Export of the v2 run data for the live v2 dashboard. Usage: python -m bench.dashboard2 <out.csv>"""
import csv
import json
import sys

from .config import DATA, PKG

COLS = ('run', 'track', 'task', 'title', 'arm', 'repetition', 'start', 'agent_cost_usd', 'impl_cost_usd', 'fix_cost_usd', 'qa_cost_usd',
        'total_cost_usd', 'agent_minutes', 'agent_turns', 'qa_rounds', 'qa_bugs_r1', 'qa_bugs_r2', 'qa_bugs_total',
        'hidden_passed', 'hidden_total', 'regressions', 'chain_regressions', 'defects_stage1', 'defects_hidden', 'defects_regression',
        'delivered', 'lines_added', 'tests_added', 'cap_hit')


def titles():
    out = {}
    idx = json.loads((PKG / 'tasksL/index.json').read_text())
    for t in idx['tasks']:
        out[t['id']] = t['title']
    for k in range(1, 8):
        f = PKG / f'trackS/S{k}/ticket.md'
        if f.exists():
            out[f'S{k}'] = f.read_text().splitlines()[0].lstrip('# ').strip()
    return out


def main(out):
    tt = titles()
    rows = []
    for p in (DATA / 'runs2').glob('*/result.json'):
        r = dict(json.loads(p.read_text())['row'])
        r['title'] = tt.get(r['task'], '')
        r['total_cost_usd'] = round(sum(float(r.get(k) or 0) for k in ('agent_cost_usd', 'qa_cost_usd')), 4)
        # Runs recorded before the review was dropped: delivered defects recomputed without it.
        r['delivered'] = int(r.get('defects_hidden') or 0) + int(r.get('defects_regression') or 0)
        rows.append(r)
    rows.sort(key=lambda r: r['start'])
    with open(out, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    return len(rows)


if __name__ == '__main__':
    print(main(sys.argv[1]))
