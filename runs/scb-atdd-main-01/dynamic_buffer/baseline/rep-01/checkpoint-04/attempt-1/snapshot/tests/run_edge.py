"""Edge cases (CSV quoting, CRLF, BOM, unicode casing, float repr) for the C++
target vs the Python target: python tests/run_edge.py"""
import csv
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_tests import PY, ROOT  # noqa: E402
from run_native import typed, CXX  # noqa: E402

NAMES = ['Élodie', 'straße', ' "quoted, name" ', 'multi\nline', 'ÀÉÎÕÜ', 'Ωμέγα', 'Привет',
         'ΟΔΟΣ', 'plain', '  tab sep ', 'a b ', 'Ǆemal', 'ÿes']
XS = [0.00001, 1e16, 123.456, -0.5, 7, 1e-7, 3.3e20, 0.1, 2.675, 1234567.125, -0.0]


def make(tmp, fmt):
    rnd = random.Random(5)

    def row(i):
        return {'id': i, 'name': rnd.choice(NAMES), 'x': rnd.choice(XS)}
    sdir = os.path.join(tmp, 's_' + fmt)
    os.makedirs(sdir)
    sample = [row(i) for i in range(40)]
    data = [row(i) for i in range(300)]
    outs = [{'id': r['id'], 'up': r['name'].upper(), 'low': r['name'].lower(),
             'st': r['name'].strip(), 'y': r['x'] * 0.5} for r in sample]

    def dump(path, rows, cols, bom, term):
        with open(path, 'w', newline='', encoding='utf-8') as f:
            if bom:
                f.write('﻿')
            if fmt == 'csv':
                w = csv.writer(f, lineterminator=term)
                w.writerow(cols)
                for r in rows:
                    w.writerow([repr(r[c]) if isinstance(r[c], float) else r[c] for c in cols])
            else:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + term)
    ext = fmt
    dump(os.path.join(sdir, 'input.' + ext), sample, ['id', 'name', 'x'], True, '\r\n')
    dump(os.path.join(sdir, 'output.' + ext), outs, ['id', 'up', 'low', 'st', 'y'], False, '\n')
    dpath = os.path.join(tmp, 'data_' + fmt + '.' + ext)
    dump(dpath, data, ['id', 'name', 'x'], True, '\r\n')
    return sdir, dpath


def main():
    tmp = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
    fails = 0
    for fmt in ('csv', 'jsonl'):
        sdir, data = make(tmp, fmt)
        g = os.path.join(tmp, 'g_' + fmt)
        for lang in ('python', 'cpp'):
            subprocess.run([PY, os.path.join(ROOT, 'dynamic_buffer.py'), 'mod', '--output',
                            g + lang, '--sample', sdir, '--' + lang], check=True)
        code = ('import sys, json; sys.path.insert(0, %r)\nfrom mod import DynamicPreprocessor\n'
                'print(json.dumps(list(DynamicPreprocessor(3)(%r))))' % (g + 'python', data))
        ref = typed(json.loads(subprocess.run([PY, '-c', code], capture_output=True, text=True,
                                              check=True).stdout))
        exe = os.path.join(tmp, 'drv_' + fmt)
        subprocess.run([CXX, '-std=c++17', '-O2', '-I', os.path.join(g + 'cpp', 'mod'),
                        os.path.join(HERE, 'native', 'driver.cpp'),
                        os.path.join(g + 'cpp', 'mod', 'dynamic_preprocessor.cpp'), '-o', exe],
                       check=True)
        res = json.loads(subprocess.run([exe, data, os.path.join(tmp, 'c_' + fmt)],
                                        capture_output=True, text=True, check=True).stdout)
        for k, v in res.items():
            bad = [(i, a, b) for i, (a, b) in enumerate(zip(v, ref)) if a != b]
            if bad or len(v) != len(ref):
                fails += 1
                print('FAIL', fmt, k, len(v), len(ref), bad[:3])
        print(fmt, 'rows', len(ref), 'sample spec:',
              open(os.path.join(g + 'python', 'mod', 'core.py')).read().split('SPEC = ')[1][:300])
    print('edge fails:', fails)
    shutil.rmtree(tmp)


if __name__ == '__main__':
    main()
