"""Phase 1, step 4: seeded random draw of candidates within each type (no hand-picking).

Eligible candidates of each type are shuffled with the fixed seed; the draw order is recorded. Oracle validation then
proceeds in that order, and the first valid candidates of each type become tasks, up to the type's target.
Usage: python -m bench.draw <classify.json>... > records/phase1/draw.json
"""
import json
import random
import sys

SEED = 20261130
TYPES = ('multi-module feature', 'symptom-only bug', 'changed rule', 'refactor or dependency upgrade', 'small local task')
SHARES = (0.30, 0.20, 0.20, 0.15, 0.15)


def targets(n, available=TYPES):
    """Largest-remainder apportionment of n over the type shares (ties broken by the order of TYPES). A type with no
    eligible candidate gets nothing; its share is redistributed in proportion to the other shares."""
    shares = [s if t in available else 0 for t, s in zip(TYPES, SHARES, strict=True)]
    raw = [n * s / sum(shares) for s in shares]
    out = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: (-(raw[i] - out[i]), i))[: n - sum(out)]:
        out[i] += 1
    return dict(zip(TYPES, out, strict=True))


def draw(classified):
    rng = random.Random(SEED)
    out = {}
    for t in TYPES:
        pool = sorted((c for c in classified if c['eligible'] and c['type'] == t), key=lambda c: c['pr'])
        rng.shuffle(pool)
        out[t] = [c['pr'] for c in pool]
    return out


if __name__ == '__main__':
    classified = [c for f in sys.argv[1:] for c in json.load(open(f))]
    order = draw(classified)
    available = [t for t in TYPES if order[t]]
    cand_t, task_t = targets(30, available), targets(18, available)
    print(json.dumps({'seed': SEED, 'candidate_targets': cand_t, 'task_targets': task_t,
                      'eligible_per_type': {t: len(v) for t, v in order.items()},
                      'draw_order': order,
                      'candidates': {t: v[:cand_t[t]] for t, v in order.items()}}, indent=1))
