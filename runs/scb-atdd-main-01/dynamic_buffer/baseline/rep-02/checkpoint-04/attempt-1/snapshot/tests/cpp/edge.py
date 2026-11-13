import sys, os, json, subprocess, shutil
sys.path.insert(0, '.'); sys.path.insert(0, 'tests/cpp')
import dynamic_buffer as db
from check import norm, load, TMP
lang = sys.argv[1] if len(sys.argv) > 1 else 'cpp'
def pyrun(cfg, path):
    code = db.read_template('runtime.py.tmpl').replace('__CONFIG_JSON__', db.config_literal(cfg))
    ns = {'__name__': 'edge'}; exec(compile(code, 'edge', 'exec'), ns)
    return norm(list(ns['DynamicPreprocessor'](3)(path)))
FMTS = ['auto', 'cint', 'cfloat', 'int', 'float', 'fixed:2', 'fixed:0', 'raw']
def cols(numcol, strcol):
    c = []
    for i, f in enumerate(FMTS):
        c.append(['lin_' + f.replace(':', ''), {'kind': 'col', 'src': numcol, 'ops': [['linear', 0.5 if i % 2 else 3, 0.1 if i % 3 else 2, f]]}])
    c += [['up', {'kind': 'col', 'src': strcol, 'ops': [['strip'], ['upper']]}],
          ['lo', {'kind': 'col', 'src': strcol, 'ops': [['lower']]}],
          ['sp0', {'kind': 'col', 'src': strcol, 'ops': [['split', None, 1, False]]}],
          ['sp1', {'kind': 'col', 'src': strcol, 'ops': [['split', ',', -1, True]]}],
          ['af', {'kind': 'col', 'src': numcol, 'ops': [['affix', '<', '>']]}],
          ['cc', {'kind': 'concat', 'sep': '|', 'parts': [{'src': strcol, 'ops': [['strip']]}, {'src': numcol, 'ops': []}]}],
          ['k', {'kind': 'const', 'value': 7}]]
    for t in ('sum', 'mean'):
        for w in (0, 3):
            for f in ('auto', 'float', 'fixed:1', 'cint'):
                c.append(['%s%d%s' % (t, w, f.replace(':', '')), {'kind': 'state', 'stage': 'pre', 'agg': {'type': t, 'src': numcol, 'w': w}, 'a': 1, 'b': 0, 'fmt': f}])
    c.append(['cnt', {'kind': 'state', 'stage': 'post', 'agg': {'type': 'count', 'event': {'ev': 'rise', 'p': {'op': 'cmp', 'col': numcol, 'cmp': '>', 'value': 1, 'num': True}}, 'w': 2}, 'a': 2, 'b': 1, 'fmt': 'cint', 'affix': ['#', '']}])
    c.append(['chg', {'kind': 'state', 'stage': 'pre', 'agg': {'type': 'count', 'event': {'ev': 'change', 'col': strcol}, 'w': 0}, 'a': 1, 'b': 0, 'fmt': 'auto'}])
    c.append(['tog', {'kind': 'state', 'stage': 'pre', 'agg': {'type': 'toggle', 'event': {'ev': 'flip', 'p': {'op': 'cmp', 'col': strcol, 'cmp': '>=', 'value': 'b', 'num': False}}, 'w': 0, 'labels': ['on', 'off']}}])
    c.append(['md', {'kind': 'state', 'stage': 'post', 'agg': {'type': 'mode', 'init': 'idle', 'rules': [[{'op': 'cmp', 'col': numcol, 'cmp': '<', 'value': 0.5, 'num': True}, 'low'], [{'op': 'cmp', 'col': numcol, 'cmp': '>=', 'value': 3, 'num': True}, 'high']]}}])
    return c
csv_data = 'x,name\n1,"  Ünïcødé straße, ok "\n2.675,"a ""q"" b"\n.5,"multi\nline"\n5.,ǅ Σίσυφος ΣΑΣ\n1e5,  b c  \n-0.125,b\n\n9999999999999999,b\nabc,\n0.1,z\n3.5\n'
recs = [{'x': 1, 'name': 'Ünïcødé straße, ok'}, {'x': 2.675, 'name': 'a "q" b'}, {'x': 0.5, 'name': None}, {'x': 1e22, 'name': 'ΣΑΣ'}, {'x': -0.125, 'name': 'b'}, {'x': True, 'name': 5}, {'name': 'c'}, {'x': 1.5e-7, 'name': 'zz', 'extra': [1, 2]}, {'x': 12345678901234567, 'name': 'b'}]
jsonl = ''.join(json.dumps(r, ensure_ascii=bool(i % 2)) + ('\r\n' if i % 3 == 0 else '\n') for i, r in enumerate(recs))
cases = [('csv', csv_data, {'op': 'or', 'args': [{'op': 'cmp', 'col': 'x', 'cmp': '!=', 'value': 'abc', 'num': False}, {'op': 'false'}]},
          [{'nb': 'same_next', 'col': 'name', 'neg': True, 'edge': True}]),
         ('tsv', csv_data.replace(',', '\t').replace('"', ''), {'op': 'true'}, [{'nb': 'prev', 'p': {'op': 'cmp', 'col': 'x', 'cmp': '<=', 'value': 2, 'num': True}, 'neg': False, 'edge': True}]),
         ('jsonl', jsonl, {'op': 'true'}, []),
         ('json', '﻿[\n' + ',\n'.join(json.dumps(r) for r in recs) + '\n]\n', {'op': 'cmp', 'col': 'name', 'cmp': '!=', 'value': 'c', 'num': False}, [{'nb': 'same_prev', 'col': None, 'neg': True, 'edge': True}])]
ok = True
for fmt, data, filt, nb in cases:
    path = os.path.join(TMP, 'edge.' + fmt); open(path, 'w', encoding='utf-8', newline='').write(data)
    cfg = {'format': fmt, 'filter': filt, 'columns': cols('x', 'name')}
    if nb: cfg['neighbor'] = nb
    exp = pyrun(cfg, path)
    if lang == 'cpp':
        gen = os.path.join(TMP, 'edgegen'); db.write_cpp(gen, 'edgemod', cfg)
        src = open('tests/cpp/harness.cpp').read().replace('MODNAME', 'edgemod')
        hp = os.path.join(TMP, 'edge_h.cpp'); open(hp, 'w').write(src); exe = os.path.join(TMP, 'edge_h')
        r = subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-I', gen + '/edgemod', hp, gen + '/edgemod/dynamic_preprocessor.cpp', '-o', exe], capture_output=True, text=True)
        if r.returncode or r.stderr: print(r.stderr[:2000])
        got = load(subprocess.run([exe, path, '2', '-', '-1'], capture_output=True, text=True, check=True).stdout)
    good = got == exp
    print(fmt, len(exp), 'ok' if good else 'MISMATCH')
    if not good:
        ok = False
        for a, b in zip(got, exp):
            if a != b:
                for k in sorted(set(a) | set(b)):
                    if a.get(k) != b.get(k): print('  ', k, 'got', repr(a.get(k)), 'exp', repr(b.get(k)))
                break
        if len(got) != len(exp): print('  lens', len(got), len(exp))
print('EDGE OK' if ok else 'EDGE FAIL')
