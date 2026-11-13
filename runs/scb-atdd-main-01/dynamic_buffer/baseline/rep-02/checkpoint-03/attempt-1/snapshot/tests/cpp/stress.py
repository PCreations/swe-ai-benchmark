import sys, os, json, subprocess, shutil, importlib, random
sys.path.insert(0, 'tests/gen'); sys.path.insert(0, '.'); sys.path.insert(0, 'tests/cpp')
src = open('tests/stress.py').read()
ns = {}; exec(src.split('for t in sys.argv')[0].replace("sys.path.insert(0, 'tests/gen')", ''), ns)
from check import norm, load, TMP
random.seed(11)
lang = sys.argv[1]
for t in sys.argv[2:]:
    ext, data = ns['gen'](t)
    path = os.path.join(ns['B'], '%s.%s' % (t, ext)); open(path, 'w').write(data)
    mod = importlib.import_module('dyna_' + t)
    ref = norm(list(mod.DynamicPreprocessor(1000)(path)))
    if lang == 'cpp':
        exe = os.path.join(TMP, 'h_' + t)
        run = lambda b, c, l: load(subprocess.run([exe, path, str(b), c, str(l)], capture_output=True, text=True, check=True).stdout)
    else:
        exe = os.path.join(TMP, 'rsh', 'target', 'debug', 'h_' + t)
        run = lambda b, c, l: load(subprocess.run([exe, path, str(b), c, str(l)], capture_output=True, text=True, check=True).stdout)
    full = [run(b, '-', -1) for b in (1, 4, 1000)]
    bok = all(f == ref for f in full)
    if not bok:
        for a, b in zip(full[0], ref):
            if a != b: print(' got', a, '\n exp', b); break
    cd = os.path.join(TMP, 'cs_' + t); shutil.rmtree(cd, ignore_errors=True)
    got = []
    for _ in range(100):
        part = run(random.randint(1, 9), cd, random.randint(0, 60))
        got += part
        if len(got) >= len(ref): break
    rok = got == ref and run(3, cd, -1) == ref
    print(t, len(ref), 'full', bok, 'resume', rok)
