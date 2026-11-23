"""Structural fuzz of band/state samples: python vs cpp (full + resumed)."""
import json, os, random, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_stateful as RS
HERE = RS.HERE
T = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
seed0 = int(sys.argv[1]) if len(sys.argv) > 1 else 0
for s in range(seed0, seed0 + int(sys.argv[2] if len(sys.argv) > 2 else 15)):
    rnd = random.Random(s)
    fmt = rnd.choice(['csv', 'json', 'jsonl', 'tsv'])
    labs = rnd.choice([['low', 'high'], ['0', '1'], ['very low', 'normal', 'very high'], ['', 'ALERT'], ['cold', 'warm', 'hot']])
    vcol = rnd.choice(['value', 'temp', 'reading'])
    neg = rnd.random() < 0.3
    flt = rnd.random() < 0.3
    holes = rnd.random() < 0.2
    extra = rnd.random() < 0.4
    kind = rnd.choice(['bands', 'hyst', 'hyst', 'gate'])
    lo_v, hi_v = (-50, 50) if neg else (0, 100)
    ups = sorted(rnd.sample(range(lo_v + 20, hi_v), len(labs) - 1))
    dn = rnd.randint(lo_v + 5, ups[0] - 5)
    def val():
        if holes and rnd.random() < 0.08:
            return None
        return round(rnd.uniform(lo_v, hi_v), 1) if flt else rnd.randint(lo_v, hi_v)
    def mk(n):
        rows = []
        for i in range(n):
            r = {'id': 100 + i + 1, vcol: val()}
            if extra:
                r['state'] = rnd.choice(['on', 'off'])
            rows.append(r)
        return rows
    def ref(rows):
        out = []; st = labs[0]
        for r in rows:
            v = r[vcol]
            if v is None:
                b = st if kind != 'bands' else labs[0]
            elif kind == 'bands':
                b = labs[sum(1 for t in ups if v >= t)]
            else:
                for k in range(len(ups) - 1, -1, -1):
                    if v >= ups[k] and (kind != 'gate' or r.get('state', 'on') == 'on'):
                        st = labs[k + 1]; break
                else:
                    if v < dn:
                        st = labs[0]
                b = st
            out.append(dict(r, band=b))
        return out
    sin = mk(rnd.choice([8, 12, 20, 30])); data = mk(250)
    d = os.path.join(T, str(s)); sd = os.path.join(d, 'sample'); os.makedirs(sd)
    t = fmt in ('csv', 'tsv')
    conv = (lambda rs: [{k: ('' if v is None else RS.S(v, True)) for k, v in r.items()} for r in rs]) if t else (lambda rs: rs)
    cols = list(sin[0].keys())
    RS.write(os.path.join(sd, 'input.' + fmt), fmt, conv(sin), cols)
    RS.write(os.path.join(sd, 'output.' + fmt), fmt, conv(ref(sin)), cols + ['band'])
    RS.write(os.path.join(d, 'data.' + fmt), fmt, conv(data), cols)
    outs = {}
    PLAN = ';'.join('%d,%d' % (rnd.randint(1, 4), rnd.randint(0, 80)) for _ in range(6)) + ';2,-1'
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
    print(s, fmt, kind, labs, vcol, neg, flt, holes, extra, 'OK' if ok else 'DIFF',
          'exp' if outs['python'] == exp else 'noexp',
          '' if ok else str([(i, a, b) for i, (a, b) in enumerate(zip(outs['python'], outs.get('cpp') or [])) if a != b][:2])[:400],
          '' if outs.get('cpp') == outs.get('res') else 'RESUMEDIFF')
