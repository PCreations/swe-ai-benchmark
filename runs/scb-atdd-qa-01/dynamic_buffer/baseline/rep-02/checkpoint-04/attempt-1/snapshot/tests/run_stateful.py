"""Stateful-transform tests: python tests/run_stateful.py [case-filter]  (needs node)."""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_tests import write, run, rows_equal  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
GEN = os.path.join(os.path.dirname(HERE), 'dynamic_buffer.py')
TMP = tempfile.mkdtemp(prefix='dbst_', dir=os.environ.get('TMPDIR'))
STATUS = ['ok', 'ok', 'ok', 'duplicate', 'start']


def gen(n, rnd, textual):
    rows = []
    g = 'a'
    lvl_hi = False
    for i in range(n):
        if rnd.random() < 0.3:
            g = rnd.choice('abcd')
        if rnd.random() < 0.25:
            lvl_hi = not lvl_hi
        r = {'t': i + 1, 'value': rnd.randint(0, 50), 'grp': g,
             'level': round(rnd.uniform(1.2, 3.0) if lvl_hi else rnd.uniform(0, 0.9), 1),
             'status': rnd.choice(STATUS)}
        rows.append(r)
    return rows


def S(v, t):
    if not t:
        return v
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v) if not isinstance(v, float) else repr(v)


def ref_cumsum(rows, t):
    s = 0
    out = []
    for r in rows:
        s += r['value']
        out.append({'t': r['t'], 'value': r['value'], 'cumulative': s})
    return out


def ref_avg(W, nd=2):
    def f(rows, t):
        out = []
        for i, r in enumerate(rows):
            win = [x['value'] for x in rows[max(0, i - W + 1):i + 1]]
            m = sum(win) / len(win)
            out.append({'id': r['t'], 'score': r['value'], 'avg': round(m, nd) if nd is not None else m})
        return out
    return f


def ref_seg(rows, t):
    out = []
    seg = 1
    for i, r in enumerate(rows):
        if i and (r['level'] >= 1.0) != (rows[i - 1]['level'] >= 1.0):
            seg += 1
        out.append({'t': r['t'], 'level': r['level'], 'segment_id': seg})
    return out


def ref_dupfilter(rows, t):
    out = []
    for i, r in enumerate(rows):
        if r['status'] == 'duplicate':
            continue
        if i + 1 < len(rows) and rows[i + 1]['status'] == 'duplicate':
            continue
        out.append({'i': r['t'], 'status': r['status']})
    return out


def ref_first_of_run(rows, t):
    return [{'t': r['t'], 'grp': r['grp']} for i, r in enumerate(rows) if i == 0 or rows[i - 1]['grp'] != r['grp']]


def ref_last_of_run(rows, t):
    n = len(rows)
    return [{'t': r['t'], 'grp': r['grp'], 'v': r['value']} for i, r in enumerate(rows)
            if i == n - 1 or rows[i + 1]['grp'] != r['grp']]


def ref_ne_prev_strict(rows, t):
    # value != prev.value; no previous row => dropped
    return [{'t': r['t'], 'value': r['value']} for i, r in enumerate(rows)
            if i > 0 and rows[i - 1]['grp'] != r['grp']]


def ref_ne_next_strict(rows, t):
    # value != next.value; no next row => dropped
    n = len(rows)
    return [{'t': r['t'], 'grp': r['grp']} for i, r in enumerate(rows)
            if i < n - 1 and rows[i + 1]['grp'] != r['grp']]


def ref_drop_first_of_group(rows, t):
    return [{'t': r['t'], 'grp': r['grp']} for i, r in enumerate(rows) if i > 0 and rows[i - 1]['grp'] == r['grp']]


def ref_mode(rows, t):
    out = []
    m = 'idle'
    for r in rows:
        if r['level'] >= 2.0:
            m = 'high'
        elif r['level'] <= 0.3:
            m = 'low'
        out.append({'t': r['t'], 'level': r['level'], 'mode': m})
    return out


def ref_marker(rows, t):
    out = []
    s = 0
    for r in rows:
        if r['status'] == 'start':
            s += 1
        out.append({'t': r['t'], 'status': r['status'], 'session_id': s})
    return out


def ref_combo(rows, t):
    out = []
    s = 0
    for r in rows:
        if r['value'] < 10:
            continue
        s += r['value']
        out.append({'ts': r['t'], 'double': r['value'] * 2, 'running': s, 'src': 'x'})
    return out


def ref_change_session(rows, t):
    out = []
    s = 0
    for i, r in enumerate(rows):
        if i == 0 or r['grp'] != rows[i - 1]['grp']:
            s += 1
        out.append({'t': r['t'], 'grp': r['grp'], 'session': 'S' + str(s)})
    return out


def ref_count_pred(rows, t):
    out = []
    c = 0
    for r in rows:
        if r['status'] == 'ok':
            c += 1
        out.append({'t': r['t'], 'status': r['status'], 'n_ok': c})
    return out


def ref_winsum20(rows, t):
    out = []
    for i, r in enumerate(rows):
        out.append({'t': r['t'], 'value': r['value'], 's20': sum(x['value'] for x in rows[max(0, i - 19):i + 1])})
    return out


def ref_dedupe_value_cum(rows, t):
    out = []
    s = 0
    for i, r in enumerate(rows):
        if i > 0 and rows[i - 1]['grp'] == r['grp']:
            continue
        s += r['value']
        out.append({'t': r['t'], 'grp': r['grp'], 'cum': s, 'n': len(out) + 1})
    return out


def ref_ex4(rows, t):
    return [{'i': r['t'], 'status': r['status']} for r in rows if r['status'] != 'duplicate']


def ref_pre_cum(rows, t):
    out = []
    s = 0
    for r in rows:
        s += r['value']
        if r['status'] == 'ok':
            out.append({'t': r['t'], 'total': s})
    return out


def ref_rolling(rows, t):
    out = []
    for i, r in enumerate(rows):
        v = sum(x['value'] for x in rows[i - 3:i + 1]) / 4 if i >= 3 else None
        out.append({'t': r['t'], 'r4': ('' if v is None else S(v, True)) if t else v})
    return out


def ref_pmean(rows, t):
    out = []
    s = 0
    for i, r in enumerate(rows):
        s += r['value']
        out.append({'t': r['t'], 'pm': round(s / (i + 1), 3)})
    return out


def ref_toggle(rows, t):
    out = []
    st = 'off'
    for r in rows:
        if r['status'] == 'start':
            st = 'on' if st == 'off' else 'off'
        out.append({'t': r['t'], 'status': r['status'], 'sw': st})
    return out


EX1_IN = [{'t': 1, 'value': 10}, {'t': 2, 'value': 20}, {'t': 3, 'value': 5}, {'t': 4, 'value': 15}]
EX2_IN = [{'t': 1, 'value': 10}, {'t': 2, 'value': 20}, {'t': 3, 'value': 30}, {'t': 4, 'value': 40}]
EX3_IN = [{'t': i + 1, 'level': v} for i, v in enumerate([0.1, 0.2, 1.5, 1.6, 0.3, 0.4])]
EX4_IN = [{'t': 1, 'status': 'start'}, {'t': 2, 'status': 'ok'}, {'t': 3, 'status': 'ok'},
          {'t': 4, 'status': 'duplicate'}, {'t': 5, 'status': 'ok'}, {'t': 6, 'status': 'ok'},
          {'t': 7, 'status': 'duplicate'}, {'t': 8, 'status': 'start'}]

# name: (reference fn, fixed sample rows or sample size, formats)
CASES = {
    'cumsum': (ref_cumsum, EX1_IN, ('csv', 'json')),
    'avg3': (ref_avg(3, None), EX2_IN, ('jsonl', 'tsv')),
    'avg5': (ref_avg(5), 40, ('jsonl', 'csv')),
    'seg': (ref_seg, EX3_IN, ('tsv', 'jsonl')),
    'seg_big': (ref_seg, 40, ('csv',)),
    'ex4': (ref_ex4, [{'t': 1, 'status': 'start'}, {'t': 2, 'status': 'ok'}, {'t': 3, 'status': 'duplicate'},
                      {'t': 4, 'status': 'ok'}, {'t': 5, 'status': 'duplicate'}], ('json',)),
    'pre_cum': (ref_pre_cum, 30, ('csv', 'jsonl')),
    'rolling': (ref_rolling, 20, ('csv', 'jsonl')),
    'pmean': (ref_pmean, 20, ('jsonl', 'csv')),
    'toggle': (ref_toggle, 40, ('jsonl', 'csv')),
    'dupfilter': (ref_dupfilter, 30, ('json', 'csv')),
    'first_run': (ref_first_of_run, 30, ('csv', 'jsonl')),
    'last_run': (ref_last_of_run, 30, ('jsonl', 'tsv')),
    'ne_prev_strict': (ref_ne_prev_strict, 30, ('csv', 'jsonl')),
    'ne_next_strict': (ref_ne_next_strict, 30, ('csv', 'json')),
    'drop_first_grp': (ref_drop_first_of_group, 30, ('csv',)),
    'mode': (ref_mode, 40, ('jsonl', 'csv')),
    'marker': (ref_marker, 30, ('csv', 'json')),
    'combo': (ref_combo, 30, ('csv', 'jsonl')),
    'change_session': (ref_change_session, 30, ('tsv', 'json')),
    'count_pred': (ref_count_pred, 30, ('csv',)),
    'winsum20': (ref_winsum20, 60, ('jsonl',)),
    'dedupe_cum': (ref_dedupe_value_cum, 30, ('csv', 'jsonl')),
}

PY_DRV = r'''
import json, sys, itertools
sys.path.insert(0, sys.argv[1])
mod = __import__(sys.argv[2])
P = mod.DynamicPreprocessor
path, cache, plan = sys.argv[3], sys.argv[4], json.loads(sys.argv[5])
full = list(P(3)(path))
res = []
its = []
for buf, k in plan:
    it = P(buf, cache_dir=cache)(path)
    its.append(it)  # keep generators alive (not closed)
    if k >= 0:
        k = min(k, len(full) - len(res))
    res += list(itertools.islice(it, k)) if k >= 0 else list(it)
print(json.dumps({"full": full, "resumed": res}))
'''

JS_DRV = r'''
const [dir, name, path, cache, planS] = process.argv.slice(2);
const P = require(require('path').join(dir, name)).DynamicPreprocessor;
const full = [...P({ buffer: 3 })(path)];
const res = [];
for (let [buf, k] of JSON.parse(planS)) {
  const it = P({ buffer: buf, cache_dir: cache })(path);
  let got = 0;
  if (k >= 0) k = Math.min(k, full.length - res.length);
  while (k < 0 || got < k) { const n = it.next(); if (n.done) break; res.push(n.value); got++; }
}
console.log(JSON.stringify({ full, resumed: res }));
'''


LANGS = [x for x in os.environ.get('LANGS', 'python,javascript,cpp,rust').split(',') if x]


def typed(rows):
    return [sorted((k, type(v).__name__, v) for k, v in r.items()) for r in rows]


def main():
    flt = sys.argv[1] if len(sys.argv) > 1 else None
    open(os.path.join(TMP, 'd.py'), 'w').write(PY_DRV)
    open(os.path.join(TMP, 'd.js'), 'w').write(JS_DRV)
    total = fails = 0
    for name, (ref, sample, fmts) in CASES.items():
        if flt and flt not in name:
            continue
        for fmt in fmts:
            t = fmt in ('csv', 'tsv')
            rnd = random.Random(hash(name) & 0xffff)
            srows = [dict(r) for r in sample] if isinstance(sample, list) else gen(sample, random.Random(7), t)
            drows = gen(400, random.Random(11), t)
            if isinstance(sample, list):
                keys = list(srows[0].keys())
                drows = [{k: r[k] for k in keys} for r in drows]
            sout = ref(srows, t)
            dout = ref(drows, t)
            conv = (lambda rs: [{k: S(v, True) for k, v in r.items()} for r in rs]) if t else (lambda rs: rs)
            d = os.path.join(TMP, name + '_' + fmt)
            sd = os.path.join(d, 'sample')
            os.makedirs(sd)
            write(os.path.join(sd, 'input.' + fmt), fmt, conv(srows), list(srows[0].keys()))
            write(os.path.join(sd, 'output.' + fmt), fmt, conv(sout), list(sout[0].keys()))
            data = os.path.join(d, 'data.' + fmt)
            write(data, fmt, conv(drows), list(drows[0].keys()))
            exp = conv(dout)
            pyfull = None
            for lang in LANGS:
                total += 1
                g = os.path.join(d, 'g_' + lang)
                p = run([sys.executable, GEN, 'm_' + name, '--output', g, '--sample', sd, '--' + lang])
                run([sys.executable, GEN, 'm_' + name, '--output', g + '2', '--sample', sd, '--' + lang])
                fn = {'python': 'm_%s/__init__.py', 'javascript': 'm_%s.js', 'cpp': 'm_%s/dynamic_preprocessor.cpp',
                      'rust': 'm_%s/src/lib.rs'}[lang] % name
                same = open(os.path.join(g, fn)).read() == open(os.path.join(g + '2', fn)).read()
                plan = []
                left = len(dout)
                while left > 0:
                    k = min(left, rnd.randint(0, 40))
                    plan.append([rnd.randint(1, 9), k])
                    left -= k
                plan.append([5, -1])
                cache = os.path.join(d, 'c_' + lang)
                if lang == 'rust':
                    print('     (rust generated: %s)' % os.path.exists(os.path.join(g, fn)))
                    continue
                if lang == 'cpp':
                    exe = os.path.join(g, 'drv')
                    cp = run(['clang++', '-std=c++17', '-O1', '-Wall', '-DMODNS=m_' + name, '-I', os.path.join(g, 'm_' + name),
                              os.path.join(HERE, 'cpp_driver.cpp'), os.path.join(g, 'm_' + name, 'dynamic_preprocessor.cpp'), '-o', exe])
                    out = run([exe, data, cache, ';'.join('%d,%d' % (b, k) for b, k in plan)]).stdout
                    r = json.loads(out, object_hook=lambda o: float(o['f']) if list(o) == ['f'] else o)
                    order = lambda rows: [({k: x[k] for k in e} if pyfull is not None and set(x) == set(e) else x) for x, e in zip(rows, pyfull or rows)] + rows[len(pyfull or rows):]
                    r = {'full': order(r['full']), 'resumed': order(r['resumed'])}
                else:
                    drv = [sys.executable, os.path.join(TMP, 'd.py')] if lang == 'python' else ['node', os.path.join(TMP, 'd.js')]
                    r = json.loads(run(drv + [g, 'm_' + name, data, cache, json.dumps(plan)]).stdout)
                if lang == 'python':
                    pyfull = r['full']
                elif lang == 'cpp' and typed(r['full']) != typed(pyfull):
                    print('   cpp/python typed mismatch', [(a, b) for a, b in zip(r['full'], pyfull) if typed([a]) != typed([b])][:2])
                    same = False
                ok_full = rows_equal(r['full'], exp)
                ok_res = r['resumed'] == r['full']
                ok = ok_full and ok_res and same
                fails += not ok
                print('%s %-15s %-6s %-10s full=%s resume=%s determ=%s %s' % (
                    'OK ' if ok else 'FAIL', name, fmt, lang, ok_full, ok_res, same, p.stderr.strip()[:150]))
                if not ok_full:
                    bad = [(i, a, b) for i, (a, b) in enumerate(zip(r['full'], exp)) if a != b][:2]
                    print('   lens', len(r['full']), len(exp), bad)
    print('%d/%d passed' % (total - fails, total))
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == '__main__':
    main()
