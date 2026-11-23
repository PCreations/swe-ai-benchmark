"""Ad-hoc test harness: python tests/run_tests.py  (needs node for JS checks)."""
import csv
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GEN = os.path.join(ROOT, 'dynamic_buffer.py')
TMP = tempfile.mkdtemp(prefix='dbtest_', dir=os.environ.get('TMPDIR'))
NAMES = ['Alice', 'Bob', 'Carol', 'Dave', 'Eve', 'Frank', 'Grace', 'Heidi', 'Ivan', 'Judy']
CITIES = ['Paris', 'London', 'Berlin', 'Madrid', 'Rome']


def write(path, fmt, rows, cols):
    if fmt in ('csv', 'tsv'):
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f, delimiter=',' if fmt == 'csv' else '\t', lineterminator='\n')
            w.writerow(cols)
            for r in rows:
                w.writerow([r[c] for c in cols])
    elif fmt == 'jsonl':
        with open(path, 'w', encoding='utf-8') as f:
            for r in rows:
                f.write(json.dumps(r) + '\n')
    else:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(rows, f, indent=2)


def gen_rows(n, fmt, rnd):
    rows = []
    for i in range(n):
        r = {
            'id': i + 1,
            'name': rnd.choice(NAMES),
            'last': rnd.choice(NAMES).upper(),
            'age': rnd.randint(10, 70),
            'score': round(rnd.uniform(0, 100), 2),
            'active': rnd.random() < 0.6,
            'city': '  ' + rnd.choice(CITIES) + ' ',
        }
        rows.append(r)
    if fmt in ('csv', 'tsv'):
        rows = [{k: (('true' if v else 'false') if isinstance(v, bool) else str(v)) for k, v in r.items()} for r in rows]
    return rows


def num(v):
    return float(v)


CASES = {
    'example': (lambda r: str(r['active']).lower() == 'true' and num(r['age']) >= 21,
                lambda r, t: {'id': r['id'], 'name': r['name']}),
    'rename_const': (lambda r: r['name'] != 'Bob',
                     lambda r, t: {'ident': r['id'], 'name': r['name'], 'src': 'web', 'city': r['city'].strip().lower()}),
    'linear': (lambda r: num(r['score']) > 50 or num(r['age']) < 20,
               lambda r, t: {'id': r['id'], 'age2': (lambda v: str(int(v)) if t else int(v))(num(r['age']) * 2 + 1),
                             'score_pct': (lambda v: repr(v) if t else v)(round(num(r['score']) / 100, 4))}),
    'strings': (lambda r: True,
                lambda r, t: {'id': r['id'], 'full': r['name'] + ' ' + r['last'], 'tag': 'user_' + str(r['id']),
                              'up': r['name'].upper(), 'copy': r['name']}),
    'fahr': (lambda r: num(r['score']) != 0 and r['city'].strip() != 'Rome',
             lambda r, t: {'id': r['id'], 'f': (lambda v: repr(v) if t else v)(num(r['score']) * 1.8 + 32),
                           'city': r['city'].strip().upper(), 'k': 'v1'}),
    'or_filter': (lambda r: (num(r['age']) >= 60 and str(r['active']).lower() == 'false') or r['city'].strip() == 'Paris',
                  lambda r, t: {'name': r['name'].lower(), 'age_m': (lambda v: str(int(v)) if t else int(v))(num(r['age']) * 12)}),
    'split': (lambda r: num(r['age']) <= 40 and r['name'] in ('Alice', 'Bob', 'Carol', 'Dave', 'Eve'),
              lambda r, t: {'first': r['full'].split(' ')[0], 'second': r['full'].split(' ')[1].lower()}),
}


def prep_split(rows):
    for r in rows:
        r['full'] = r['name'] + ' ' + r['last']
    return rows


def make_case(name, fmt, n, seed):
    rnd = random.Random(seed)
    rows = gen_rows(n, fmt, rnd)
    if name == 'split':
        rows = prep_split(rows)
    keep, tr = CASES[name]
    t = fmt in ('csv', 'tsv')
    out = [tr(r, t) for r in rows if keep(r)]
    return rows, out


def run(cmd, **kw):
    p = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if p.returncode != 0:
        raise RuntimeError('%s failed:\n%s\n%s' % (cmd, p.stdout, p.stderr))
    return p


PY_DRIVER = r'''
import json, sys, itertools
sys.path.insert(0, sys.argv[1])
mod = __import__(sys.argv[2])
P = mod.DynamicPreprocessor
path, cache = sys.argv[3], sys.argv[4]
full = list(P(3)(path))
k = len(full) // 2
a = list(itertools.islice(P(5, cache_dir=cache)(path), k))
it = P(4, cache_dir=cache)(path)
b = []
for row in it:
    b.append(row)
c = list(P(7, cache_dir=cache)(path))
print(json.dumps({"full": full, "resumed": a + b, "again": c}))
'''

JS_DRIVER = r'''
const [dir, name, path, cache] = process.argv.slice(2);
const mod = require(require('path').join(dir, name));
const P = mod.DynamicPreprocessor;
const full = [...P({ buffer: 3 })(path)];
const k = Math.floor(full.length / 2);
const a = [];
const pre = new P({ buffer: 5, cache_dir: cache });
if (k > 0) for (const r of pre(path)) { a.push(r); if (a.length >= k) break; }
const b = [...P({ buffer: 4, cache_dir: cache })(path)];
const c = [...P({ buffer: 7, cache_dir: cache })(path)];
console.log(JSON.stringify({ full, resumed: a.concat(b), again: c }));
'''


def close(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) < 1e-9
    return a == b


def rows_equal(got, exp):
    if len(got) != len(exp):
        return False
    for g, e in zip(got, exp):
        if list(g.keys()) != list(e.keys()) or not all(close(g[k], e[k]) for k in e):
            return False
    return True


def main():
    with open(os.path.join(TMP, 'drv.py'), 'w') as f:
        f.write(PY_DRIVER)
    with open(os.path.join(TMP, 'drv.js'), 'w') as f:
        f.write(JS_DRIVER)
    fails = 0
    total = 0
    for name in CASES:
        for fmt in ('csv', 'tsv', 'jsonl', 'json'):
            d = os.path.join(TMP, name + '_' + fmt)
            sd = os.path.join(d, 'sample')
            os.makedirs(sd)
            n_sample = 3 if name == 'example' else 60
            if name == 'example':
                rows = [{'id': '1', 'name': 'Alice', 'age': '30', 'active': 'true'},
                        {'id': '2', 'name': 'Bob', 'age': '19', 'active': 'false'},
                        {'id': '3', 'name': 'Carol', 'age': '25', 'active': 'true'}]
                if fmt not in ('csv', 'tsv'):
                    rows = [{'id': 1, 'name': 'Alice', 'age': 30, 'active': True},
                            {'id': 2, 'name': 'Bob', 'age': 19, 'active': False},
                            {'id': 3, 'name': 'Carol', 'age': 25, 'active': True}]
                keep, tr = CASES[name]
                out = [tr(r, False) for r in rows if keep(r)]
                trows, tout = rows, out
            else:
                rows, out = make_case(name, fmt, n_sample, 1)
                trows, tout = make_case(name, fmt, 500, 2)
            write(os.path.join(sd, 'input.' + fmt), fmt, rows, list(rows[0].keys()))
            write(os.path.join(sd, 'output.' + fmt), fmt, out, list(out[0].keys()))
            data = os.path.join(d, 'data.' + fmt)
            write(data, fmt, trows, list(trows[0].keys()))
            pyfull = None
            for lang in [x for x in os.environ.get('LANGS', 'python,javascript,cpp').split(',') if x]:
                total += 1
                gdir = os.path.join(d, 'gen_' + lang)
                p = run([sys.executable, GEN, 'mod_' + name, '--output', gdir, '--sample', sd, '--' + lang])
                p2 = run([sys.executable, GEN, 'mod_' + name, '--output', gdir + '2', '--sample', sd, '--' + lang])
                fn = {'python': 'mod_%s/__init__.py', 'javascript': 'mod_%s.js', 'cpp': 'mod_%s/dynamic_preprocessor.cpp'}[lang] % name
                same = open(os.path.join(gdir, fn)).read() == open(os.path.join(gdir + '2', fn)).read()
                cache = os.path.join(d, 'cache_' + lang)
                if lang == 'cpp':
                    exe = os.path.join(gdir, 'drv')
                    run(['clang++', '-std=c++17', '-O1', '-DMODNS=mod_' + name, '-I', os.path.join(gdir, 'mod_' + name),
                         os.path.join(HERE, 'cpp_driver.cpp'), os.path.join(gdir, 'mod_' + name, 'dynamic_preprocessor.cpp'), '-o', exe])
                    out = run([exe, data, cache, '4,5;7,-1']).stdout
                    res = json.loads(out, object_hook=lambda o: float(o['f']) if list(o) == ['f'] else o)
                    ty = lambda rows: [sorted((k, type(v).__name__, v) for k, v in x.items()) for x in rows]
                    ok_full = ty(res['full']) == ty(pyfull)
                    ok_res = res['resumed'] == res['full']
                    if not ok_full:
                        print('   cpp', [(a, b) for a, b in zip(res['full'], pyfull) if ty([a]) != ty([b])][:2])
                    status = 'OK ' if (ok_full and ok_res and same) else 'FAIL'
                    fails += status == 'FAIL'
                    print('%s %-13s %-6s %-10s full=%s resume=%s determ=%s' % (status, name, fmt, lang, ok_full, ok_res, same))
                    continue
                if lang == 'python':
                    r = run([sys.executable, os.path.join(TMP, 'drv.py'), gdir, 'mod_' + name, data, cache])
                else:
                    r = run(['node', os.path.join(TMP, 'drv.js'), gdir, 'mod_' + name, data, cache])
                res = json.loads(r.stdout)
                if lang == 'python':
                    pyfull = res['full']
                ok_full = rows_equal(res['full'], tout)
                ok_res = res['resumed'] == res['full'] and res['again'] == res['full']
                status = 'OK ' if (ok_full and ok_res and same) else 'FAIL'
                if status == 'FAIL':
                    fails += 1
                print('%s %-13s %-6s %-10s full=%s resume=%s determ=%s %s' % (
                    status, name, fmt, lang, ok_full, ok_res, same, p.stderr.strip()[:200]))
                if not ok_full:
                    for g, e in list(zip(res['full'], tout))[:2]:
                        print('   got', g, '\n   exp', e)
                    print('   lens', len(res['full']), len(tout))
    print('%d/%d passed' % (total - fails, total))
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == '__main__':
    main()
