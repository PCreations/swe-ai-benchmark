"""Part 4 (windows / partitions / ranks) end-to-end tests:
python tests/run_p4.py [case ...]      (LANGS=python,javascript,cpp FMTS=...)"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_tests import write, as_fmt, PY, ROOT  # noqa: E402
from run_stateful import PY_DRIVER, JS_DRIVER  # noqa: E402
from run_native import typed  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CXX = os.environ.get('CXX', 'c++')


def gen(n, seed):
    rnd = random.Random(seed)
    clock = {}
    rows = []
    for i in range(n):
        u = rnd.choice(['u1', 'u2', 'u3', 'u4', 'u5'])
        clock[u] = clock.get(u, 0) + (100 if rnd.random() < 0.15 else 1)
        rows.append({'id': i + 1, 'user': u, 'day': rnd.choice(['d1', 'd2']),
                     't': clock[u], 'value': rnd.randint(0, 50) * 6,
                     'score': rnd.randint(0, 100)})
    return rows


def med(xs):
    xs = sorted(xs)
    return xs[(len(xs) - 1) // 2]


def groups(rows, key):
    g = {}
    for i, r in enumerate(rows):
        g.setdefault(key(r), []).append(i)
    return g.values()


def segments(rows, key, reset):
    out = []
    for idx in groups(rows, key):
        cur = []
        for k, i in enumerate(idx):
            if k and reset(rows[idx[k - 1]], rows[i]):
                out.append(cur)
                cur = []
            cur.append(i)
        out.append(cur)
    return out


def frame(rows, segs, L, R, fn, name, res):
    for seg in segs:
        for p, i in enumerate(seg):
            lo = 0 if L is None else max(0, p - L)
            hi = len(seg) if R is None else min(len(seg), p + R + 1)
            res[i][name] = fn([rows[k] for k in seg[lo:hi]], rows[i], p, seg)


def rank(col, desc, dense=False):
    def f(fr, cur, p, seg):
        better = [r[col] for r in fr if (r[col] > cur[col] if desc else r[col] < cur[col])]
        return len(set(better) if dense else better) + 1
    return f


ALL = lambda r: 0  # noqa: E731
USER = lambda r: r['user']  # noqa: E731
GAP = lambda a, b: b['t'] - a['t'] >= 50  # noqa: E731


def expected(name, rows):
    res = [{'id': r['id'], 'user': r['user'], 'day': r['day'], 't': r['t'], 'value': r['value'],
            'score': r['score']} for r in rows]
    one = [list(range(len(rows)))]
    if name == 'cmed':
        frame(rows, one, 1, 1, lambda fr, c, p, s: med([r['value'] for r in fr]), 'med3', res)
        frame(rows, one, 1, 1, lambda fr, c, p, s: sum(r['value'] for r in fr) // len(fr),
              'avg3', res)
    elif name == 'lead':
        frame(rows, one, 0, 3, lambda fr, c, p, s: min(r['score'] for r in fr), 'lead_min4', res)
        frame(rows, one, 8, 8, lambda fr, c, p, s: med([r['score'] for r in fr]), 'med17', res)
    elif name == 'gmed':
        segs = segments(rows, USER, lambda a, b: False)
        frame(rows, segs, 2, 0, lambda fr, c, p, s: med([r['score'] for r in fr]), 'median3', res)
        frame(rows, segs, 2, 2, lambda fr, c, p, s: med([r['value'] for r in fr]), 'cmed5', res)
    elif name == 'rank':
        segs = segments(rows, lambda r: (r['user'], r['day']), lambda a, b: False)
        frame(rows, segs, None, 0, lambda fr, c, p, s: len(fr), 'row_number', res)
        frame(rows, segs, None, None, rank('score', True), 'day_rank', res)
    elif name == 'wrank':
        segs = segments(rows, USER, lambda a, b: False)
        frame(rows, segs, 3, 0, rank('value', False, True), 'drank4', res)
        frame(rows, segs, 0, None, lambda fr, c, p, s: len(fr), 'to_end', res)
    elif name == 'seg':
        segs = segments(rows, USER, GAP)
        sid = {}
        for idx in groups(rows, USER):
            k = 1
            for j, i in enumerate(idx):
                if j and GAP(rows[idx[j - 1]], rows[i]):
                    k += 1
                sid[i] = k
        for i in range(len(rows)):
            res[i]['segment_id'] = sid[i]
        frame(rows, segs, None, 0, lambda fr, c, p, s: len(fr), 'pos', res)
        frame(rows, segs, None, None, lambda fr, c, p, s: max(r['value'] for r in fr),
              'seg_max', res)
        frame(rows, segs, 4, 0, lambda fr, c, p, s: med([r['score'] for r in fr]), 'seg_med5',
              res)
    elif name == 'seg2':
        rst = lambda a, b: GAP(a, b) or b['score'] >= 90  # noqa: E731
        segs = segments(rows, USER, rst)
        for idx in groups(rows, USER):
            k = 1
            for j, i in enumerate(idx):
                if j and rst(rows[idx[j - 1]], rows[i]):
                    k += 1
                res[i]['sid'] = k
        frame(rows, segs, None, 0, lambda fr, c, p, s: sum(r['value'] for r in fr), 'seg_cum',
              res)
        frame(rows, segs, 0, None, lambda fr, c, p, s: len(fr) - 1, 'left', res)
    elif name == 'filt':
        keep = [i for i, r in enumerate(rows) if r['score'] >= 20]
        sub = [rows[i] for i in keep]
        res2 = [res[i] for i in keep]
        segs = segments(sub, USER, lambda a, b: False)
        frame(sub, segs, 1, 1, lambda fr, c, p, s: med([r['value'] for r in fr]), 'cmed3', res2)
        frame(sub, segs, None, 0, lambda fr, c, p, s: len(fr), 'n', res2)
        return res2
    return res


CASES = ['cmed', 'lead', 'gmed', 'rank', 'wrank', 'seg', 'seg2', 'filt']


def main():
    names = sys.argv[1:] or CASES
    fmts = os.environ.get('FMTS', 'csv,jsonl,json,tsv').split(',')
    langs = os.environ.get('LANGS', 'python,javascript,cpp').split(',')
    tmp = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
    drv_o = None
    fails = total = 0
    for name in names:
        sample, data_rows = gen(60, 11), gen(500, 12)
        sout = expected(name, sample)
        dexp = expected(name, data_rows)
        for fmt in fmts:
            sdir = os.path.join(tmp, name + '_' + fmt)
            os.makedirs(sdir)
            cols = list(sample[0].keys())
            write(os.path.join(sdir, 'input.' + fmt), fmt, sample, cols)
            write(os.path.join(sdir, 'output.' + fmt), fmt, sout, list(sout[0].keys()))
            data = os.path.join(sdir, 'data.' + fmt)
            write(data, fmt, data_rows, cols)
            exp = as_fmt(dexp, fmt)
            ref = None
            for lang in langs:
                total += 1
                g = os.path.join(sdir, 'gen_' + lang)
                p = subprocess.run([PY, os.path.join(ROOT, 'dynamic_buffer.py'), 'mod',
                                    '--output', g, '--sample', sdir, '--' + lang],
                                   capture_output=True, text=True)
                if p.returncode:
                    fails += 1
                    print('GEN FAIL', name, fmt, lang, p.stderr[-800:])
                    continue
                cache = os.path.join(sdir, 'cache_' + lang)
                if lang == 'python':
                    cmd = [PY, '-c', PY_DRIVER, g, data, cache]
                elif lang == 'javascript':
                    cmd = ['node', '-e', JS_DRIVER, g, data, cache]
                else:
                    if drv_o is None:
                        drv_o = os.path.join(tmp, 'driver.o')
                        subprocess.run([CXX, '-std=c++17', '-O1', '-c',
                                        os.path.join(HERE, 'native', 'driver.cpp'),
                                        '-I', os.path.join(g, 'mod'), '-o', drv_o], check=True)
                    exe = os.path.join(sdir, 'drv')
                    r = subprocess.run([CXX, '-std=c++17', '-O1', '-Wall', '-I',
                                        os.path.join(g, 'mod'), drv_o,
                                        os.path.join(g, 'mod', 'dynamic_preprocessor.cpp'),
                                        '-o', exe], capture_output=True, text=True)
                    if r.returncode:
                        fails += 1
                        print('COMPILE FAIL', name, fmt, r.stderr[-1500:])
                        continue
                    cmd = [exe, data, cache]
                p = subprocess.run(cmd, capture_output=True, text=True)
                if p.returncode:
                    fails += 1
                    print('RUN FAIL', name, fmt, lang, p.stderr[-800:])
                    continue
                res = json.loads(p.stdout)
                want = exp
                if lang == 'cpp':
                    want = ref
                    if want is None:
                        print('SKIP cpp (no python ref)', name, fmt)
                        continue
                if lang == 'python':
                    ref = typed(res['b1']) if res['b1'] == exp else None
                bad = [k for k, v in res.items() if v != want]
                if bad:
                    fails += 1
                    v = res[bad[0]]
                    diff = [(i, x, y) for i, (x, y) in enumerate(zip(v, want)) if x != y][:2]
                    print('FAIL', name, fmt, lang, bad, 'len', len(v), len(want), diff)
                    if lang == 'python':
                        src = open(os.path.join(g, 'mod', 'core.py')).read()
                        line = [ln for ln in src.splitlines() if ln.startswith('SPEC =')][0]
                        print('   ', line[:1500])
    print('%d/%d passed' % (total - fails, total))
    shutil.rmtree(tmp)


if __name__ == '__main__':
    main()
