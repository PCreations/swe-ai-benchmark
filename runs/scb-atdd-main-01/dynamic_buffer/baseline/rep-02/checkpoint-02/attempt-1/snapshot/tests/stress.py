import sys, json, random, os, subprocess, shutil, importlib, itertools
sys.path.insert(0, 'tests/gen')
random.seed(7)
B = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'stress'); os.makedirs(B, exist_ok=True)
def gen(t):
    n = 300
    if t == 't1': return 'csv', 't,value\n' + ''.join('%d,%d\n' % (i, random.randint(-5, 50)) for i in range(n))
    if t == 't2': return 'jsonl', ''.join(json.dumps({"id": i, "score": random.choice([random.randint(0,100), 2.5*i])}) + '\n' for i in range(n))
    if t == 't3': return 'tsv', 't\tlevel\n' + ''.join('%d\t%.1f\n' % (i, random.random()*2) for i in range(n))
    if t == 't4': return 'json', json.dumps([{"i": i, "status": random.choice(["ok","ok","duplicate","start"])} for i in range(n)])
    if t == 't5': return 'csv', 'ts,user,v\n' + ''.join('%d,%s,%d\n' % (i, random.choice('abc'), random.randint(1,3)) for i in range(n))
    if t == 't6': return 'jsonl', ''.join(json.dumps({"t": i, "temp": random.randint(5, 40), "ev": random.choice("xxy")}) + '\n' for i in range(n))
    if t == 't7': return 'tsv', 'g\tx\n' + ''.join('%s\t%d\n' % (random.choice('ABC'), i) for i in range(n))
    if t == 't8': return 'csv', 'id,price,kind\n' + ''.join('%d,%.1f,%s\n' % (i, random.random()*9, random.choice('ab')) for i in range(n))
for t in sys.argv[1:]:
    ext, data = gen(t)
    path = os.path.join(B, '%s.%s' % (t, ext)); open(path, 'w').write(data)
    mod = importlib.import_module('dyna_' + t)
    ref = list(mod.DynamicPreprocessor(1000)(path))
    ok = all(list(mod.DynamicPreprocessor(b)(path)) == ref for b in (1, 3, 7))
    js = subprocess.run(['node', '-e', 'const {DynamicPreprocessor}=require("./tests/genjs/dyna_%s");for(const b of [1,5,999]){const r=[...DynamicPreprocessor({buffer:b})(process.argv[1])];console.log(JSON.stringify(r));}' % t, path], capture_output=True, text=True)
    jsok = js.returncode == 0 and all(json.loads(l) == json.loads(json.dumps(ref)) for l in js.stdout.split('\n') if l)
    # multi-process resume (python & js)
    cd = os.path.join(B, 'cache_' + t); shutil.rmtree(cd, ignore_errors=True)
    got = []
    while True:
        k = random.randint(0, 40)
        out = subprocess.run([sys.executable, '-c', 'import sys,json,itertools;sys.path.insert(0,"tests/gen");import dyna_%s as m;it=m.DynamicPreprocessor(%d,cache_dir=sys.argv[1])(sys.argv[2]);print(json.dumps(list(itertools.islice(it,%d))))' % (t, random.randint(1, 9), k), cd, path], capture_output=True, text=True)
        part = json.loads(out.stdout)
        got += part
        if len(got) >= len(ref) or (k and not part): break
    resok = got[:len(ref)] == ref
    cd2 = cd + 'js'; shutil.rmtree(cd2, ignore_errors=True); jgot = []
    for _ in range(200):
        k = random.randint(1, 40)
        out = subprocess.run(['node', '-e', 'const {DynamicPreprocessor}=require("./tests/genjs/dyna_%s");const a=[];for(const r of DynamicPreprocessor({buffer:%d,cache_dir:process.argv[1]})(process.argv[2])){a.push(r);if(a.length>=%d)break;}console.log(JSON.stringify(a));' % (t, random.randint(1, 9), k), cd2, path], capture_output=True, text=True)
        jgot += json.loads(out.stdout)
        if len(jgot) >= len(ref): break
    jresok = json.loads(json.dumps(jgot[:len(ref)])) == json.loads(json.dumps(ref))
    print(t, len(ref), 'buffers', ok, 'js', jsok, 'resume', resok, 'jsresume', jresok, js.stderr[:300])
