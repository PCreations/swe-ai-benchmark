"""Fuzz state-machine band samples: python vs cpp generated module (full + resumed)."""
import json, os, random, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_stateful as RS
HERE = RS.HERE
T = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
seed0 = int(sys.argv[1]) if len(sys.argv) > 1 else 0
for s in range(seed0, seed0 + int(sys.argv[2] if len(sys.argv) > 2 else 15)):
    rnd = random.Random(s)
    fmt = rnd.choice(['csv', 'json', 'jsonl', 'tsv'])
    labs = rnd.choice([['low', 'high'], ['low', 'mid', 'high'], ['normal', 'alert']])
    # random hysteresis: enter label k when value >= up[k]; fall back to label 0 when value < dn
    ups = sorted(rnd.sample(range(30, 100), len(labs) - 1))
    dn = rnd.randint(5, ups[0] - 5)
    def ref(rows):
        out = []
        st = labs[0]
        for r in rows:
            v = r['value']
            for k in range(len(ups) - 1, -1, -1):
                if v >= ups[k]:
                    if labs.index(st) < k + 1:
                        st = labs[k + 1]
                    break
            else:
                if v < dn:
                    st = labs[0]
            out.append(dict(r, band=st))
        return out
    def mk(n):
        return [{'id': 100 + i + 1, 'value': rnd.randint(0, 110)} for i in range(n)]
    sin = mk(rnd.choice([10, 12, 20, 30])); data = mk(300)
    d = os.path.join(T, str(s)); sd = os.path.join(d, 'sample'); os.makedirs(sd)
    t = fmt in ('csv', 'tsv')
    conv = (lambda rs: [{k: RS.S(v, True) for k, v in r.items()} for r in rs]) if t else (lambda rs: rs)
    RS.write(os.path.join(sd, 'input.' + fmt), fmt, conv(sin), ['id', 'value'])
    RS.write(os.path.join(sd, 'output.' + fmt), fmt, conv(ref(sin)), ['id', 'value', 'band'])
    RS.write(os.path.join(d, 'data.' + fmt), fmt, conv(data), ['id', 'value'])
    outs = {}
    PLAN = ';'.join('%d,%d' % (rnd.randint(1, 4), rnd.randint(0, 80)) for _ in range(8)) + ';2,-1'
    for lang in ('python', 'cpp'):
        g = os.path.join(d, lang)
        p = subprocess.run([sys.executable, RS.GEN, 'mb', '--output', g, '--sample', sd, '--' + lang], capture_output=True, text=True)
        if p.returncode:
            outs[lang] = p.stderr; continue
        if lang == 'python':
            r = subprocess.run([sys.executable, '-c', 'import sys,json;sys.path.insert(0,sys.argv[1]);from mb import DynamicPreprocessor as P;print(json.dumps(list(P(buffer=3)(sys.argv[2]))))', g, os.path.join(d, 'data.' + fmt)], capture_output=True, text=True)
            outs[lang] = [sorted(x.items()) for x in json.loads(r.stdout)]
        else:
            exe = os.path.join(g, 'drv')
            subprocess.run(['clang++', '-std=c++17', '-O1', '-DMODNS=mb', '-I', os.path.join(g, 'mb'), os.path.join(HERE, 'cpp_driver.cpp'), os.path.join(g, 'mb', 'dynamic_preprocessor.cpp'), '-o', exe], check=True, stderr=subprocess.DEVNULL)
            out = subprocess.run([exe, os.path.join(d, 'data.' + fmt), os.path.join(d, 'c'), PLAN], capture_output=True, text=True).stdout
            jj = json.loads(out, object_hook=lambda o: float(o['f']) if list(o) == ['f'] else o)
            outs[lang] = [sorted(x.items()) for x in jj['full']]
            outs['res'] = [sorted(x.items()) for x in jj['resumed']]
    ok = outs['python'] == outs.get('cpp') == outs.get('res')
    exp = [sorted(x.items()) for x in conv(ref(data))]
    print(s, fmt, labs, ups, dn, 'OK' if ok else 'DIFF', 'exp' if outs['python'] == exp else 'noexp',
          '' if ok else str([(i, a, b) for i, (a, b) in enumerate(zip(outs['python'], outs.get('cpp') or [])) if a != b][:2])[:300],
          '' if outs.get('cpp') == outs.get('res') else 'RESUMEDIFF')
