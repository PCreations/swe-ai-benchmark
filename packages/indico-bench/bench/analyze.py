"""Section 9 analysis, descriptive (no decision thresholds, gate 2): paired comparisons of arms with bootstrap intervals.

Pairs: same task, same repetition, X (more framed) against Y (less framed): B-C, C-A, B-A.
Delivered defects of a run = stage 2 (hidden tests failed) + stage 3 (regressions) + stage 4 (review defects).
Main indicator: cost per delivered defect avoided = (cost_X - cost_Y) / (delivered_Y - delivered_X), on sums over pairs;
undefined when framing avoids no defect. Intervals: 95% percentile bootstrap, resampling TASKS (10,000 draws, fixed seed).
Usage: python -m bench.analyze [journal.csv] [--tasks T01,T03,...] > report.json
"""
import csv
import json
import random
import statistics as st
import sys
from collections import defaultdict

from .config import DATA

PAIRS = (('B', 'C'), ('C', 'A'), ('B', 'A'))
SEED = 20261130


def load(path, tasks=None):
    rows = [r for r in csv.DictReader(open(path)) if r['valid'] == '1' and (tasks is None or r['task'] in tasks)]
    for r in rows:
        r['cost'] = float(r['cost_usd'] or 0)
        r['dur'] = float(r['duration_min'] or 0)
        r['s2'], r['s3'] = int(r['defects_stage2'] or 0), int(r['defects_stage3'] or 0)
        r['s4'] = int(r['defects_stage4']) if r['defects_stage4'] not in ('', None) else 0
        r['s1'] = int(r['defects_stage1'] or 0)
        r['delivered'] = r['s2'] + r['s3'] + r['s4']
        r['tested_delivered'] = r['s2'] + r['s3']
        r['full'] = int(r['hidden_passed'] == r['hidden_total'] and r['regressions'] == '0')
        r['review'] = int(r['review_score']) if r['review_score'] else None
    return rows


def paired(rows, x, y):
    by = {(r['task'], r['repetition'], r['arm']): r for r in rows}
    out = defaultdict(list)
    for (t, rep, a), rx in by.items():
        if a == x and (t, rep, y) in by:
            out[t].append((rx, by[(t, rep, y)]))
    return out


def stats(pairs_by_task):
    ps = [p for v in pairs_by_task.values() for p in v]
    if not ps:
        return None
    dc = sum(x['cost'] - y['cost'] for x, y in ps)
    dd = sum(y['delivered'] - x['delivered'] for x, y in ps)
    dt = sum(y['tested_delivered'] - x['tested_delivered'] for x, y in ps)
    return {
        'pairs': len(ps),
        'cost_x_mean': st.mean(x['cost'] for x, _ in ps), 'cost_y_mean': st.mean(y['cost'] for _, y in ps),
        'cost_ratio': sum(x['cost'] for x, _ in ps) / max(sum(y['cost'] for _, y in ps), 1e-9),
        'delivered_avoided_per_pair': dd / len(ps),
        'tested_delivered_avoided_per_pair': dt / len(ps),
        'cost_per_delivered_defect_avoided': dc / dd if dd > 0 else None,
        'cost_per_tested_defect_avoided': dc / dt if dt > 0 else None,
        'stage1_diff_per_pair': sum(x['s1'] - y['s1'] for x, y in ps) / len(ps),
        'full_delivery_diff': sum(x['full'] - y['full'] for x, y in ps) / len(ps),
        'review_diff': st.mean(x['review'] - y['review'] for x, y in ps if x['review'] is not None and y['review'] is not None),
        'duration_diff_min': st.mean(x['dur'] - y['dur'] for x, y in ps),
    }


def bootstrap(pairs_by_task, key, n=10_000):
    rng = random.Random(SEED)
    tasks = sorted(pairs_by_task)
    vals = []
    for _ in range(n):
        sample = defaultdict(list)
        for i, t in enumerate(rng.choice(tasks) for _ in tasks):
            sample[f'{t}#{i}'] = pairs_by_task[t]
        s = stats(sample)
        if s and s[key] is not None:
            vals.append(s[key])
    if len(vals) < n * 0.5:
        return {'defined_in': len(vals) / n}
    vals.sort()
    return {'median': vals[len(vals) // 2], 'low': vals[int(len(vals) * 0.025)], 'high': vals[int(len(vals) * 0.975)],
            'defined_in': len(vals) / n}


def per_arm(rows):
    out = {}
    for a in 'ABC':
        rs = [r for r in rows if r['arm'] == a]
        if rs:
            out[a] = {'runs': len(rs), 'cost_mean': st.mean(r['cost'] for r in rs), 'duration_mean': st.mean(r['dur'] for r in rs),
                      'full_delivery_share': st.mean(r['full'] for r in rs), 'regressions_per_run': st.mean(r['s3'] for r in rs),
                      'hidden_failed_per_run': st.mean(r['s2'] for r in rs), 'review_defects_per_run': st.mean(r['s4'] for r in rs),
                      'stage1_per_run': st.mean(r['s1'] for r in rs),
                      'review_score_mean': st.mean(r['review'] for r in rs if r['review'] is not None),
                      'cap_hits': sum(1 for r in rs if r['cap_hit'])}
    return out


def discrimination(rows):
    """Per task: do the arms differ on tested defects (hidden + regressions)?"""
    out = {}
    for t in sorted({r['task'] for r in rows}):
        rs = [r for r in rows if r['task'] == t]
        out[t] = {a: [r['tested_delivered'] for r in rs if r['arm'] == a] for a in 'ABC'}
        out[t]['discriminates'] = len({x for a in 'ABC' for x in out[t][a]}) > 1
    return out


def main(path, tasks=None):
    rows = load(path, tasks)
    report = {'runs': len(rows), 'per_arm': per_arm(rows), 'discrimination': discrimination(rows), 'pairs': {}}
    for x, y in PAIRS:
        pb = paired(rows, x, y)
        report['pairs'][f'{x}-{y}'] = {
            'point': stats(pb),
            'bootstrap': {k: bootstrap(pb, k) for k in ('cost_ratio', 'delivered_avoided_per_pair', 'tested_delivered_avoided_per_pair',
                                                         'cost_per_delivered_defect_avoided', 'review_diff', 'full_delivery_diff')},
        }
    return report


if __name__ == '__main__':
    args = sys.argv[1:]
    tasks = set(args[args.index('--tasks') + 1].split(',')) if '--tasks' in args else None
    path = next((a for a in args if a.endswith('.csv')), str(DATA / 'journal.csv'))
    print(json.dumps(main(path, tasks), indent=1, default=str))
