"""Export of the v2 run data for the live v2 dashboard.
Usage: python -m bench.dashboard2 <runs2.csv> [<plan2.csv> <run-list.json>]"""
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
    out['P8'] = 'Sonde de dette : S8 implémentée par le bras A sur le code de la chaîne'
    return out


def main(out):
    tt = titles()
    rows = []
    for p in (DATA / 'runs2').glob('*/result.json'):
        r = dict(json.loads(p.read_text())['row'])
        if r['track'] == 'P':  # debt probe: its own line, not step S8 of the chain's arm
            r['task'] = 'P8'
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




def _task(e):
    return e.get('task') or ('P8' if e['track'] == 'P' else f'S{e["step"]}')


def plan(out, run_list):
    """One row per planned run of a v2 run list, with its state: done, running, invalid or to do."""
    lists = [json.loads((PKG / x).read_text()) if not x.startswith('/') else json.loads(open(x).read()) for x in str(run_list).split(',')]
    entries = {}
    for lst in lists:
        for e in lst['runs']:
            entries[(_task(e), e['arm'], e['rep'])] = (lst['name'], e)
    tt = titles()
    running = None
    for p in sorted((DATA / 'runs2').glob('*'), key=lambda p: p.stat().st_mtime):
        if p.is_dir() and not (p / 'result.json').exists() and not (p / 'invalid.json').exists():
            running = p.name
    rows = []
    for name, e in entries.values():
        task = _task(e)
        run_id = f'{task}-{e["arm"]}-r{e["rep"]}'
        d = DATA / 'runs2' / run_id
        row = {'run': run_id, 'list': name, 'track': e['track'], 'task': task, 'title': tt.get(task, ''), 'arm': e['arm'],
               'repetition': e['rep'], 'state': 'à faire', 'agent_cost_usd': '', 'delivered': '', 'qa_bugs_total': ''}
        if (d / 'result.json').exists():
            r = json.loads((d / 'result.json').read_text())['row']
            row.update(state='terminé', agent_cost_usd=r['agent_cost_usd'], qa_bugs_total=r['qa_bugs_total'],
                       delivered=int(r.get('defects_hidden') or 0) + int(r.get('defects_regression') or 0))
        elif (d / 'invalid.json').exists():
            row['state'] = 'invalide'
        elif run_id == running:
            row['state'] = 'en cours'
        rows.append(row)
    with open(out, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return len(rows)


if __name__ == '__main__':
    print(main(sys.argv[1]))
    if len(sys.argv) > 3:
        print(plan(sys.argv[2], sys.argv[3]))
