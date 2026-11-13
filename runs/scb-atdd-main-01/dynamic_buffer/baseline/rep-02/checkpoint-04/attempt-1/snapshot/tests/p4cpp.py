import sys, os, json, subprocess, importlib, shutil
sys.path.insert(0, '.'); sys.path.insert(0, 'tests/cpp')
from check import norm, load
TMP = os.environ.get('TMPDIR', '/tmp'); G = os.path.join(TMP, 'p4cpp'); os.makedirs(G, exist_ok=True)
sys.path.insert(0, os.path.join(TMP, 'p4gen'))
for d in sys.argv[1:]:
    mod = 'p4_' + os.path.basename(d)
    subprocess.run([sys.executable, 'dynamic_buffer.py', mod, '--output', G, '--sample', d, '--cpp'], check=True)
    exe = os.path.join(G, 'h_' + mod)
    hp = os.path.join(G, 'h_%s.cpp' % mod); open(hp, 'w').write(open('tests/cpp/harness.cpp').read().replace('MODNAME', mod))
    r = subprocess.run(['clang++', '-std=c++17', '-O1', '-Wall', '-I', os.path.join(G, mod), hp, os.path.join(G, mod, 'dynamic_preprocessor.cpp'), '-o', exe], capture_output=True, text=True)
    if r.returncode: print(r.stderr[:3000]); sys.exit(1)
    m = importlib.import_module(mod)
    ext = [f for f in os.listdir(d) if f.startswith('input')][0].split('.')[1]
    ok = True
    for f in ('input', 'hidden'):
        path = os.path.join(d, f + '.' + ext)
        if not os.path.exists(path): continue
        exp = norm(list(m.DynamicPreprocessor(4)(path)))
        run = lambda b, c, l: load(subprocess.run([exe, path, str(b), c, str(l)], capture_output=True, text=True, check=True).stdout)
        for b in (1, 3, 100):
            got = run(b, '-', -1)
            if got != exp:
                ok = False
                bad = [i for i, (x, y) in enumerate(zip(got, exp)) if x != y]
                print('  mismatch', f, b, len(got), len(exp), bad[:1] and (got[bad[0]], exp[bad[0]]))
                break
        cd = os.path.join(G, 'cache_' + mod)
        for k in (1, 2, 5, 17):
            if k >= len(exp): continue
            shutil.rmtree(cd, ignore_errors=True)
            if run(2, cd, k) + run(1, cd, -1) != exp: ok = False; print('  resume fail', k)
    print(d, 'cpp ok' if ok else 'cpp FAIL')
