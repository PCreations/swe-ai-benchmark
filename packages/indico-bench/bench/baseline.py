"""Regression baseline at a commit: the whole suite, three times, in a fresh workspace and a fresh database each time.

A test that does not pass in all three runs is flaky (or broken in this environment) and is excluded for that commit.
Writes <out>/baseline.json. Usage: python -m bench.baseline <commit> <out-dir> [runs]
"""
import json
import sys
import time
from pathlib import Path

from . import services, suite, workspace


def baseline(commit, out, runs=3, ws=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    ws = Path(ws or out / 'ws')
    t0 = time.time()
    workspace.build(commit, ws)
    setup_s = round(time.time() - t0, 1)
    results = []
    for i in range(1, runs + 1):
        db = f'bl_{commit[:10]}_{i}'
        uri = services.create_db(db)
        try:
            results.append(suite.run(ws, uri, out / f'run{i}.xml'))
        finally:
            services.drop_db(db)
    names = set().union(*(r['tests'] for r in results))
    stable = sorted(n for n in names if all(r['tests'].get(n) == 'passed' for r in results))
    unstable = {n: [r['tests'].get(n, 'absent') for r in results] for n in sorted(names) if n not in stable}
    summary = {'commit': commit, 'workspace_setup_s': setup_s, 'runs': [{'exit': r['exit'], 'duration_s': r['duration_s'],
               'counts': {k: sum(1 for v in r['tests'].values() if v == k) for k in ('passed', 'failed', 'skipped')}} for r in results],
               'tests_total': len(names), 'stable_passing': stable, 'excluded': unstable}
    (out / 'baseline.json').write_text(json.dumps(summary, indent=1))
    return summary


if __name__ == '__main__':
    s = baseline(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 3)
    print(json.dumps({k: v for k, v in s.items() if k != 'stable_passing'}, indent=1))
