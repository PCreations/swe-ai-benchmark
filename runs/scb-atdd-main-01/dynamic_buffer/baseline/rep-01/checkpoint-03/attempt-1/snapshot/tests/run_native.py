"""C++ (and, if cargo exists, Rust) targets vs the Python target:
python tests/run_native.py [case ...]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_tests import write, PY, ROOT  # noqa: E402
from run_stateful import CASES, gen, expected, PY_DRIVER  # noqa: E402
import run_tests  # noqa: E402

ROW_CASES = run_tests.CASES


def build(name):
    if name in CASES:
        sample, data_rows = gen(60, 11), gen(400, 12)
        return sample, expected(name, sample), data_rows
    flt, mp = ROW_CASES[name]
    sample = run_tests.gen_people(25, 1)
    return sample, [mp(r) for r in sample if flt(r)], run_tests.gen_people(300, 2)

HERE = os.path.dirname(os.path.abspath(__file__))
CXX = os.environ.get('CXX', 'c++')


def typed(rows):
    def t(v):
        if v is None:
            return ['n']
        if isinstance(v, bool):
            return ['b', v]
        if isinstance(v, int):
            return ['i', v]
        if isinstance(v, float):
            return ['d', v]
        return ['s', v]
    return [{k: t(v) for k, v in r.items()} for r in rows]


def main():
    names = sys.argv[1:] or (list(CASES) + list(ROW_CASES))
    fmts = os.environ.get('FMTS', 'csv,jsonl,json,tsv').split(',')
    tmp = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
    drv_o = os.path.join(tmp, 'driver.o')
    inc0 = os.path.join(tmp, 'inc0')
    subprocess.run([PY, os.path.join(ROOT, 'dynamic_buffer.py'), 'mod', '--output', inc0,
                    '--sample', os.path.join(HERE, 'ex1'), '--cpp'], check=True)
    subprocess.run([CXX, '-std=c++17', '-O1', '-c', os.path.join(HERE, 'native', 'driver.cpp'),
                    '-I', os.path.join(inc0, 'mod'), '-o', drv_o], check=True)
    fails = total = 0
    for name in names:
        for fmt in fmts:
            total += 1
            sample, sout, data_rows = build(name)
            cols = list(sample[0].keys())
            sdir = os.path.join(tmp, name + '_' + fmt)
            os.makedirs(sdir)
            write(os.path.join(sdir, 'input.' + fmt), fmt, sample, cols)
            write(os.path.join(sdir, 'output.' + fmt), fmt, sout, list(sout[0].keys()))
            data = os.path.join(sdir, 'data.' + fmt)
            write(data, fmt, data_rows, cols)
            gpy = os.path.join(sdir, 'gen_py')
            gcc = os.path.join(sdir, 'gen_cpp')
            for lang, g in (('python', gpy), ('cpp', gcc)):
                subprocess.run([PY, os.path.join(ROOT, 'dynamic_buffer.py'), 'mod', '--output', g,
                                '--sample', sdir, '--' + lang], check=True)
            p = subprocess.run([PY, '-c', PY_DRIVER, gpy, data, os.path.join(sdir, 'cpy')],
                               capture_output=True, text=True, check=True)
            ref = typed(json.loads(p.stdout)['b1'])
            exe = os.path.join(sdir, 'drv')
            r = subprocess.run([CXX, '-std=c++17', '-O1', '-Wall', '-I', os.path.join(gcc, 'mod'),
                                drv_o, os.path.join(gcc, 'mod', 'dynamic_preprocessor.cpp'),
                                '-o', exe], capture_output=True, text=True)
            if r.returncode:
                fails += 1
                print('COMPILE FAIL', name, fmt, r.stderr[-1500:])
                continue
            p = subprocess.run([exe, data, os.path.join(sdir, 'ccpp')], capture_output=True,
                               text=True)
            if p.returncode:
                fails += 1
                print('RUN FAIL', name, fmt, p.stderr[-800:])
                continue
            res = json.loads(p.stdout)
            bad = [k for k, v in res.items() if v != ref]
            if bad:
                fails += 1
                v = res[bad[0]]
                diff = [(i, g, e) for i, (g, e) in enumerate(zip(v, ref)) if g != e][:2]
                print('FAIL', name, fmt, bad, 'len', len(v), len(ref), diff)
    print('%d/%d passed' % (total - fails, total))
    shutil.rmtree(tmp)


if __name__ == '__main__':
    main()
