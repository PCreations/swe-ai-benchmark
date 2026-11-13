"""End-to-end tests for stateful / neighbor transforms: python tests/run_stateful.py [case ...]"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_tests import write, as_fmt, PY, ROOT  # noqa: E402


def gen(n, seed):
    rnd = random.Random(seed)
    ids = rnd.sample(range(1000, 9999), n)
    rows = []
    grp = 'A'
    import math
    for i in range(n):
        if rnd.random() < 0.3:
            grp = rnd.choice('ABC')
        rows.append({
            'id': ids[i],
            't': i + 1,
            'value': rnd.randint(0, 40),
            'score': round(rnd.uniform(0, 100), 1),
            'level': round(max(0.0, min(100.0, 50 + 40 * math.sin(i / 5.0) + rnd.uniform(-12, 12))), 1),
            'status': rnd.choice(['ok', 'ok', 'ok', 'dup', 'start', 'stop']),
            'group': grp,
            'flag': 1 if rnd.random() < 0.4 else 0,
        })
    return rows


def r2(x):
    return round(x, 2)


def cum(key, fn):
    def f(rows):
        acc = []
        out = []
        for r in rows:
            acc.append(r[key])
            out.append(fn(acc))
        return out
    return f


def win(key, W, fn):
    def f(rows):
        out = []
        for i in range(len(rows)):
            out.append(fn([r[key] for r in rows[max(0, i - W + 1):i + 1]]))
        return out
    return f


def seg_change(key):
    def f(rows):
        out = []
        s = 1
        for i, r in enumerate(rows):
            if i and r[key] != rows[i - 1][key]:
                s += 1
            out.append(s)
        return out
    return f


def seg_flip(rows):
    out = []
    s = 0
    for i, r in enumerate(rows):
        if i and (r['level'] >= 50) != (rows[i - 1]['level'] >= 50):
            s += 1
        out.append(s)
    return out


def fsm(rows):
    out = []
    st = 'idle'
    for r in rows:
        if r['status'] == 'start':
            st = 'active'
        elif r['status'] == 'stop':
            st = 'idle'
        out.append(st)
    return out


def fsm_thr(rows):
    out = []
    st = 'low'
    for r in rows:
        if r['level'] >= 60:
            st = 'high'
        elif r['level'] < 30:
            st = 'low'
        out.append(st)
    return out


def nb_drop_next_dup(rows):
    return [r for i, r in enumerate(rows) if r['status'] != 'dup' and
            not (i + 1 < len(rows) and rows[i + 1]['status'] == 'dup')]


def nb_first_in_run(rows):
    return [r for i, r in enumerate(rows) if i == 0 or rows[i - 1]['group'] != r['group']]


def nb_last_in_run(rows):
    return [r for i, r in enumerate(rows) if i + 1 == len(rows) or rows[i + 1]['group'] != r['group']]


def nb_drop_first_of_group(rows):
    return [r for i, r in enumerate(rows) if i > 0 and rows[i - 1]['group'] == r['group']]


def base(r):
    return {'id': r['id'], 'value': r['value']}


# name -> (row filter, neighbor filter, list of (col, fn over kept rows), base mapper)
CASES = {
    'cumsum': (None, None, [('cumulative', cum('value', sum))], base),
    'prefix_count': (None, None, [('row_num', lambda rows: list(range(1, len(rows) + 1)))], base),
    'count_pred': (None, None, [('n_ok', cum('status', lambda a: sum(1 for x in a if x == 'ok')))],
                   lambda r: {'id': r['id'], 'status': r['status']}),
    'cummean': (None, None, [('avg', cum('score', lambda a: r2(sum(a) / len(a))))],
                lambda r: {'id': r['id'], 'score': r['score']}),
    'win_sum5': (None, None, [('s5', win('value', 5, sum))], base),
    'win_mean3': (None, None, [('m3', win('value', 3, lambda a: r2(sum(a) / len(a))))], base),
    'win_mean20': (None, None, [('m20', win('score', 20, lambda a: r2(sum(a) / len(a))))],
                   lambda r: {'id': r['id'], 'score': r['score']}),
    'win_max4': (None, None, [('mx4', win('value', 4, max))], base),
    'win_count_flag': (None, None, [('nf', win('flag', 6, lambda a: sum(1 for x in a if x)))],
                       lambda r: {'id': r['id'], 'flag': r['flag']}),
    'seg_change': (None, None, [('segment_id', seg_change('group'))],
                   lambda r: {'id': r['id'], 'group': r['group']}),
    'seg_flip': (None, None, [('segment_id', seg_flip)],
                 lambda r: {'t': r['t'], 'level': r['level']}),
    'fsm_marker': (None, None, [('mode', fsm)], lambda r: {'id': r['id'], 'status': r['status']}),
    'fsm_thr': (None, None, [('mode', fsm_thr)], lambda r: {'id': r['id'], 'level': r['level']}),
    'nb_next_dup': (None, nb_drop_next_dup, [],
                    lambda r: {'id': r['id'], 'status': r['status']}),
    'nb_first_run': (None, nb_first_in_run, [], lambda r: {'id': r['id'], 'group': r['group']}),
    'nb_last_run': (None, nb_last_in_run, [], lambda r: {'id': r['id'], 'group': r['group']}),
    'nb_drop_first': (None, nb_drop_first_of_group, [],
                      lambda r: {'id': r['id'], 'group': r['group']}),
    'combo': (lambda r: r['value'] > 10, None,
              [('running', cum('value', sum)), ('n', lambda rows: list(range(1, len(rows) + 1)))],
              lambda r: {'id': r['id'], 'v2': r['value'] * 2, 'tag': 'x'}),
    'all_scope_cumsum': ('ALL', lambda r: r['value'] > 10, [('running', cum('value', sum))], base),
    'flt_and_nb': (lambda r: r['status'] != 'stop', nb_last_in_run,
                   [('c', cum('value', sum))], lambda r: {'id': r['id'], 'group': r['group']}),
    'cummax_lag': (None, None, [('best', cum('score', max)),
                                ('prev_v', lambda rows: [''] + [r['value'] for r in rows[:-1]])],
                   base),
    'win_min7_full': (None, None, [('mn7', lambda rows: [
        (min(r['value'] for r in rows[i - 6:i + 1]) if i >= 6 else None)
        for i in range(len(rows))])], base),
    'combo_nb_seg': (None, nb_first_in_run, [('k', seg_change('status'))],
                     lambda r: {'id': r['id'], 'group': r['group'], 'status': r['status']}),
}


def expected(case, rows):
    flt, nb, stateful, mp = CASES[case]
    if flt == 'ALL':
        outs = [mp(r) for r in rows]
        for col, fn in stateful:
            for o, v in zip(outs, fn(rows)):
                o[col] = v
        return [o for o, r in zip(outs, rows) if nb(r)]
    kept = [r for r in rows if flt is None or flt(r)]
    if nb is not None:
        kept = nb(kept)
    outs = [mp(r) for r in kept]
    for col, fn in stateful:
        vals = fn(kept)
        for o, v in zip(outs, vals):
            o[col] = v
    return outs


PY_DRIVER = r'''
import sys, json, itertools
sys.path.insert(0, sys.argv[1])
from mod import DynamicPreprocessor
data, cache = sys.argv[2], sys.argv[3]
res = {}
for b in (1, 2, 7, 1000):
    res['b%d' % b] = list(DynamicPreprocessor(buffer=b)(data))
for b, chunks in ((1, [1, 2, 5]), (3, [4, 1, 13]), (2, [0, 9, 3])):
    d = cache + '_%d' % b
    got = []
    for k in chunks:
        it = DynamicPreprocessor(buffer=b, cache_dir=d)(data)
        got += list(itertools.islice(it, k))
        it.close()
    got += list(DynamicPreprocessor(buffer=b, cache_dir=d)(data))
    res['resume%d' % b] = got
print(json.dumps(res))
'''

JS_DRIVER = r'''
const { DynamicPreprocessor } = require(process.argv[1] + '/mod');
const data = process.argv[2], cache = process.argv[3];
const res = {};
for (const b of [1, 2, 7, 1000]) res['b' + b] = Array.from(DynamicPreprocessor({ buffer: b })(data));
for (const [b, chunks] of [[1, [1, 2, 5]], [3, [4, 1, 13]], [2, [0, 9, 3]]]) {
  const d = cache + '_' + b;
  let got = [];
  for (const k of chunks) {
    const it = DynamicPreprocessor({ buffer: b, cache_dir: d })(data);
    let n = 0;
    while (n < k) { const x = it.next(); if (x.done) break; got.push(x.value); n++; }
    it.return();
  }
  got = got.concat(Array.from(DynamicPreprocessor({ buffer: b, cache_dir: d })(data)));
  res['resume' + b] = got;
}
console.log(JSON.stringify(res));
'''


def main():
    names = sys.argv[1:] or list(CASES)
    fmts = os.environ.get('FMTS', 'csv,jsonl,json,tsv').split(',')
    tmp = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
    fails = total = 0
    for name in names:
        for fmt in fmts:
            sample = gen(60, 11)
            data_rows = gen(400, 12)
            cols = list(sample[0].keys())
            sdir = os.path.join(tmp, name + '_' + fmt)
            os.makedirs(sdir)
            sout = expected(name, sample)
            write(os.path.join(sdir, 'input.' + fmt), fmt, sample, cols)
            write(os.path.join(sdir, 'output.' + fmt), fmt, sout, list(sout[0].keys()))
            data = os.path.join(sdir, 'data.' + fmt)
            write(data, fmt, data_rows, cols)
            exp = as_fmt(expected(name, data_rows), fmt)
            for lang in ('python', 'javascript'):
                total += 1
                gdir = os.path.join(sdir, 'gen_' + lang)
                r = subprocess.run([PY, os.path.join(ROOT, 'dynamic_buffer.py'), 'mod', '--output',
                                    gdir, '--sample', sdir, '--' + lang], capture_output=True,
                                   text=True)
                if r.returncode:
                    fails += 1
                    print('GEN FAIL', name, fmt, lang, r.stderr[-800:])
                    continue
                cache = os.path.join(sdir, 'cache_' + lang)
                if lang == 'python':
                    cmd = [PY, '-c', PY_DRIVER, gdir, data, cache]
                else:
                    cmd = ['node', '-e', JS_DRIVER, gdir, data, cache]
                p = subprocess.run(cmd, capture_output=True, text=True)
                if p.returncode:
                    fails += 1
                    print('RUN FAIL', name, fmt, lang, p.stderr[-800:])
                    continue
                res = json.loads(p.stdout)
                bad = [k for k, v in res.items() if v != exp]
                if bad:
                    fails += 1
                    v = res[bad[0]]
                    diff = [(i, g, e) for i, (g, e) in enumerate(zip(v, exp)) if g != e][:2]
                    print('FAIL', name, fmt, lang, bad, 'len', len(v), len(exp), diff)
                    if lang == 'python':
                        src = open(os.path.join(gdir, 'mod', 'core.py')).read()
                        line = [ln for ln in src.splitlines() if ln.startswith('SPEC =')][0]
                        print('   ', line[:700])
    print('%d/%d passed' % (total - fails, total))
    shutil.rmtree(tmp)


if __name__ == '__main__':
    main()
