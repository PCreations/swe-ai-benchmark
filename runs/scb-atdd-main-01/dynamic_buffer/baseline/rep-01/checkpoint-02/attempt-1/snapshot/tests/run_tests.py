"""Ad-hoc end-to-end tests: python tests/run_tests.py"""
import csv
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def write(path, fmt, rows, cols):
    with open(path, 'w', encoding='utf-8', newline='') as f:
        if fmt in ('csv', 'tsv'):
            w = csv.writer(f, delimiter=',' if fmt == 'csv' else '\t', lineterminator='\n')
            w.writerow(cols)
            for r in rows:
                w.writerow(['' if r.get(c) is None else r.get(c) for c in cols])
        elif fmt == 'jsonl':
            for r in rows:
                f.write(json.dumps(r) + '\n')
        else:
            json.dump(rows, f, indent=1)


def as_fmt(rows, fmt):
    if fmt in ('csv', 'tsv'):
        def s(v):
            if v is None:
                return ''
            if isinstance(v, bool):
                return 'true' if v else 'false'
            return str(v)
        return [{k: s(v) for k, v in r.items()} for r in rows]
    return rows


def gen_people(n, seed):
    rnd = random.Random(seed)
    firsts = ['Alice', 'Bob', 'Carol', 'Dave', 'Eve', 'Frank', 'Grace', 'Heidi']
    lasts = ['Smith', 'Jones', 'Brown', 'Lee']
    rows = []
    for i in range(n):
        rows.append({
            'id': i + 1,
            'name': '  %s %s ' % (rnd.choice(firsts), rnd.choice(lasts)) if rnd.random() < .5
            else '%s %s' % (rnd.choice(firsts), rnd.choice(lasts)),
            'age': rnd.randint(10, 70),
            'active': rnd.random() < 0.6,
            'city': rnd.choice(['Paris', 'LONDON', 'berlin', 'Rome']),
            'score': round(rnd.uniform(0, 100), 1),
            'email': '%s@example.com' % rnd.choice(['ann', 'bo', 'cy']),
        })
    return rows


def T(f):
    return f


CASES = {
    'filter_drop': (lambda r: r['active'] and r['age'] >= 21,
                    lambda r: {'id': r['id'], 'name': r['name']}),
    'rename_const': (lambda r: r['city'] != 'Rome',
                     lambda r: {'ident': r['id'], 'town': r['city'], 'src': 'web'}),
    'strings': (lambda r: True,
                lambda r: {'id': r['id'], 'name': r['name'].strip(), 'city': r['city'].lower(),
                           'CITY': r['city'].upper()}),
    'linear': (lambda r: r['score'] >= 50,
               lambda r: {'id': r['id'], 'age_months': r['age'] * 12, 'age2': r['age'] * 2 + 1}),
    'split_affix': (lambda r: r['age'] < 40 or r['city'] == 'Paris',
                    lambda r: {'first': r['name'].strip().split(' ')[0],
                               'last': r['name'].strip().split(' ')[-1],
                               'user': r['email'].split('@')[0],
                               'tag': 'ID-' + str(r['id']),
                               'loc': r['city'] + ', ' + str(r['age'])}),
    'float_lin': (lambda r: not r['active'],
                  lambda r: {'id': r['id'], 'f': r['score'] * 1.8 + 32, 'half': r['score'] * 0.5,
                             'neg': 100 - r['age']}),
    'rounded': (lambda r: r['city'] in ('Paris', 'Rome') and r['age'] > 25,
                lambda r: {'id': r['id'], 'usd': round(r['score'] * 1.1, 2), 'name': r['name'].strip().upper()}),
    'copy': (lambda r: r['age'] >= 30 and r['age'] < 60,
             lambda r: {'id': r['id'], 'age': r['age'], 'age_copy': r['age']}),
}


def run_python(gen, mod, data, cache=None, limit=None):
    code = (
        'import sys, json, itertools\n'
        'sys.path.insert(0, %r)\n'
        'from %s import DynamicPreprocessor\n'
        'p = DynamicPreprocessor(%d, cache_dir=%r)\n'
        'it = p(%r)\n'
        'rows = list(itertools.islice(it, %r)) if %r is not None else list(it)\n'
        'print(json.dumps(rows))\n' % (gen, mod, 3, cache, data, limit, limit))
    out = subprocess.run([PY, '-c', code], capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(out.stderr)
    return json.loads(out.stdout)


def run_js(gen, mod, data, cache=None, limit=None):
    code = (
        'const { DynamicPreprocessor } = require(%s);\n'
        'const p = DynamicPreprocessor({ buffer: 3, cache_dir: %s });\n'
        'const rows = []; const lim = %s;\n'
        'for (const r of p(%s)) { rows.push(r); if (lim !== null && rows.length >= lim) break; }\n'
        'console.log(JSON.stringify(rows));\n' % (
            json.dumps(os.path.join(gen, mod)), json.dumps(cache), json.dumps(limit),
            json.dumps(data)))
    out = subprocess.run(['node', '-e', code], capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(out.stderr)
    return json.loads(out.stdout)


def main():
    tmp = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
    fails = 0
    total = 0
    for name, (flt, mp) in CASES.items():
        for fmt in ('csv', 'tsv', 'jsonl', 'json'):
            sample_in = gen_people(25, 1)
            test_in = gen_people(300, 2)
            cols = list(sample_in[0].keys())
            sdir = os.path.join(tmp, name + '_' + fmt)
            os.makedirs(sdir)
            sout = [mp(r) for r in sample_in if flt(r)]
            write(os.path.join(sdir, 'input.' + fmt), fmt, sample_in, cols)
            write(os.path.join(sdir, 'output.' + fmt), fmt, sout, list(sout[0].keys()))
            data = os.path.join(sdir, 'data.' + fmt)
            write(data, fmt, test_in, cols)
            expected = as_fmt([mp(r) for r in test_in if flt(r)], fmt)
            for lang in ('python', 'javascript'):
                total += 1
                gen = os.path.join(sdir, 'gen_' + lang)
                r = subprocess.run([PY, os.path.join(ROOT, 'dynamic_buffer.py'), 'mod',
                                    '--output', gen, '--sample', sdir, '--' + lang],
                                   capture_output=True, text=True)
                if r.returncode:
                    print('GEN FAIL', name, fmt, lang, r.stderr)
                    fails += 1
                    continue
                runner = run_python if lang == 'python' else run_js
                got = runner(gen, 'mod', data)
                ok = got == expected
                # resume check
                cache = os.path.join(sdir, 'cache_' + lang)
                a = runner(gen, 'mod', data, cache, 7)
                b = runner(gen, 'mod', data, cache)
                c = runner(gen, 'mod', data, cache)
                ok_resume = (a + b == got) and c == got
                if not (ok and ok_resume):
                    fails += 1
                    print('FAIL', name, fmt, lang, 'match=%s resume=%s' % (ok, ok_resume))
                    if not ok:
                        bad = [(g, e) for g, e in zip(got, expected) if g != e][:2]
                        print('   len got %d exp %d' % (len(got), len(expected)), bad)
                        spec = open(os.path.join(gen, 'mod', 'core.py' if lang == 'python'
                                                 else 'index.js')).read()
                        for line in spec.splitlines():
                            if 'SPEC =' in line:
                                print('  ', line[:600])
    print('%d/%d passed' % (total - fails, total))
    shutil.rmtree(tmp)


if __name__ == '__main__':
    main()
