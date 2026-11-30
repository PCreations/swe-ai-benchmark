"""Full oracle validation of every accepted candidate that has no oracle.json yet, N at a time.
Usage: python -m bench.validate_all [N]"""
import json
import sys
from concurrent.futures import ProcessPoolExecutor

from .prepare import CAND, validate


def todo():
    for d in sorted(CAND.iterdir()):
        a = d / 'authoring.json'
        if a.exists() and json.loads(a.read_text())['status'] == 'accepted' and not (d / 'oracle.json').exists():
            yield d


def one(d):
    try:
        r = validate(d)
        return d.name, r['valid'], len(r['hidden_tests']), len(r['hidden_fail_at_start']), r['reference_breaks'][:5], r['durations_s']
    except Exception as e:  # noqa: BLE001
        return d.name, 'ERROR', repr(e)[:300]


if __name__ == '__main__':
    with ProcessPoolExecutor(int(sys.argv[1]) if len(sys.argv) > 1 else 2) as ex:
        for res in ex.map(one, list(todo())):
            print(*res, flush=True)
