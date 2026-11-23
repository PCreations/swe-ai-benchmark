"""Fuzz band-like samples; compare python vs cpp generated module outputs."""
import json, os, random, subprocess, sys, tempfile, csv
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_stateful as RS
HERE = RS.HERE
T = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
seed0 = int(sys.argv[1]) if len(sys.argv) > 1 else 0
for s in range(seed0, seed0 + int(sys.argv[2] if len(sys.argv) > 2 else 15)):
    rnd = random.Random(s)
    fmt = rnd.choice(['csv', 'json', 'jsonl', 'tsv'])
    nb = rnd.choice([2, 3, 4])
    th = sorted(rnd.sample(range(10, 100), nb - 1))
    if rnd.random() < 0.3:
        th = [t + 0.5 for t in th]
    labs = ['low', 'mid', 'high', 'extreme'][:nb] if nb < 4 else ['low', 'mid', 'high', 'extreme']
    hyst = rnd.random() < 0.4
    flt = rnd.random() < 0.3
    def mk(n):
        return [{'id': 100 + i + 1, 'value': (round(rnd.uniform(0, 110), 1) if flt else rnd.randint(0, 110))} for i in range(n)]
    def ref(rows):
        out = []
        st = labs[0]
        for r in rows:
            v = r['value']
            b = labs[sum(1 for t in th if v >= t)]
            if hyst and nb == 2:
                if v >= th[0] + 20:
                    st = labs[1]
                elif v < th[0]:
                    st = labs[0]
                b = st
            out.append(dict(r, band=b))
        return out
    sin = mk(rnd.choice([8, 12, 20])); data = mk(200)
    d = os.path.join(T, str(s)); sd = os.path.join(d, 'sample'); os.makedirs(sd)
    t = fmt in ('csv', 'tsv')
    conv = (lambda rs: [{k: RS.S(v, True) for k, v in r.items()} for r in rs]) if t else (lambda rs: rs)
    RS.write(os.path.join(sd, 'input.' + fmt), fmt, conv(sin), ['id', 'value'])
    RS.write(os.path.join(sd, 'output.' + fmt), fmt, conv(ref(sin)), ['id', 'value', 'band'])
    RS.write(os.path.join(d, 'data.' + fmt), fmt, conv(data), ['id', 'value'])
    outs = {}
    PLAN = ';'.join('%d,%d' % (rnd.randint(1, 4), rnd.randint(0, 30)) for _ in range(12)) + ';2,-1'
    for lang in ('python', 'cpp'):
        g = os.path.join(d, lang)
        p = subprocess.run([sys.executable, RS.GEN, 'mb', '--output', g, '--sample', sd, '--' + lang], capture_output=True, text=True)
        if lang == 'python':
            r = subprocess.run([sys.executable, '-c', 'import sys,json;sys.path.insert(0,sys.argv[1]);from mb import DynamicPreprocessor as P;print(json.dumps(list(P(buffer=3)(sys.argv[2]))))', g, os.path.join(d, 'data.' + fmt)], capture_output=True, text=True)
            outs[lang] = [sorted(x.items()) for x in json.loads(r.stdout)]
        else:
            exe = os.path.join(g, 'drv')
            subprocess.run(['clang++', '-std=c++17', '-O1', '-DMODNS=mb', '-I', os.path.join(g, 'mb'), os.path.join(HERE, 'cpp_driver.cpp'), os.path.join(g, 'mb', 'dynamic_preprocessor.cpp'), '-o', exe], check=True)
            out = subprocess.run([exe, os.path.join(d, 'data.' + fmt), os.path.join(d, 'c'), PLAN], capture_output=True, text=True).stdout
            jj = json.loads(out, object_hook=lambda o: float(o['f']) if list(o) == ['f'] else o)
            outs[lang] = [sorted(x.items()) for x in jj['full']]
            outs['res'] = [sorted(x.items()) for x in jj['resumed']]
    ok = outs['python'] == outs['cpp'] == outs['res']
    print(s, fmt, nb, th, hyst, flt, 'OK' if ok else 'DIFF', '' if ok else [(a, b) for a, b in zip(outs['python'], outs['cpp']) if a != b][:2])
