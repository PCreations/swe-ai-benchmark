import sys, os, json, re, subprocess, time
G = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'reg'); os.makedirs(G, exist_ok=True)
def cfg(path):
    src = open(path).read()
    m = re.search(r'CONFIG = json.loads\((.*)\)\n', src); return json.loads(json.loads(m.group(1)))
for s in sys.argv[1:]:
    old = 'tests/gen/dyna_%s/__init__.py' % s
    if not os.path.exists(old): print(s, 'no baseline'); continue
    t = time.time()
    r = subprocess.run([sys.executable, 'dynamic_buffer.py', 'r_' + s, '--output', G, '--sample', 'tests/' + s, '--python'], capture_output=True, text=True)
    dt = time.time() - t
    if r.returncode: print(s, 'FAIL', r.stderr[-300:]); continue
    a, b = cfg(old), cfg(os.path.join(G, 'r_' + s, '__init__.py'))
    print(s, '%.1fs' % dt, 'SAME' if a == b else 'DIFF')
    if a != b:
        for (n1, x), (n2, y) in zip(a['columns'], b['columns']):
            if x != y: print('   ', n1, json.dumps(x), '\n  ->', json.dumps(y))
        if a['filter'] != b['filter']: print('   filter', a['filter'], b['filter'])
