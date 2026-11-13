import sys, os, json, subprocess, shutil, itertools, importlib, time
sys.path.insert(0, '.')
from dynamic_buffer import load_runtime
G = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'p4gen'); os.makedirs(G, exist_ok=True)
sys.path.insert(0, G)
for d in sys.argv[1:]:
    name = 'p4_' + os.path.basename(d)
    t = time.time()
    r = subprocess.run([sys.executable, 'dynamic_buffer.py', name, '--output', G, '--sample', d, '--python'], capture_output=True, text=True)
    dt = time.time() - t
    if r.returncode: print(d, 'GEN FAIL', r.stderr[-800:]); continue
    mod = importlib.import_module(name)
    print(d, '%.1fs' % dt)
    for n, sp in mod.CONFIG['columns']:
        if sp['kind'] not in ('col',): print('   ', n, json.dumps(sp))
    if mod.CONFIG['filter'] != {'op': 'true'}: print('   filter', mod.CONFIG['filter'])
    ext = [f for f in os.listdir(d) if f.startswith('input')][0].split('.')[1]
    path = os.path.join(d, 'input.' + ext)
    full = list(mod.DynamicPreprocessor(1000)(path))
    exp = list(load_runtime(ext)['_read_rows'](os.path.join(d, 'output.' + ext)))
    print('   matches sample:', full == exp)
    if full != exp: print('   got', full, '\n   exp', exp)
    hp = os.path.join(d, 'hidden.' + ext)
    if os.path.exists(hp):
        hf = list(mod.DynamicPreprocessor(7)(hp))
        he = list(load_runtime(ext)['_read_rows'](os.path.join(d, 'hidden_out.' + ext)))
        bad = [i for i, (a, b) in enumerate(zip(hf, he)) if a != b]
        print('   hidden ok:', len(hf) == len(he) and not bad, ('first bad %d: %s vs %s' % (bad[0], hf[bad[0]], he[bad[0]])) if bad else '')
    for b in (1, 2, 3):
        assert list(mod.DynamicPreprocessor(b)(path)) == full
    cd = os.path.join(G, 'cache_' + name)
    for k in range(len(full) + 1):
        shutil.rmtree(cd, ignore_errors=True)
        first = list(itertools.islice(mod.DynamicPreprocessor(1, cache_dir=cd)(path), k))
        rest = list(mod.DynamicPreprocessor(2, cache_dir=cd)(path))
        assert first + rest == full
    # javascript
    r = subprocess.run([sys.executable, 'dynamic_buffer.py', name, '--output', G + '/js', '--sample', d, '--javascript'], capture_output=True, text=True)
    files = [path] + ([hp] if os.path.exists(hp) else [])
    js = subprocess.run(['node', '-e', '''
const {DynamicPreprocessor}=require(process.argv[1]); const fs=require("fs");
const res=[];
for (const f of process.argv.slice(3)) {
  const rows=[...DynamicPreprocessor({buffer:2})(f)];
  for (const b of [1,5]) if (JSON.stringify([...DynamicPreprocessor({buffer:b})(f)])!==JSON.stringify(rows)) {console.error("buffer mismatch");process.exit(1);}
  const cd=process.argv[2];
  for (const k of [0,1,3,7,20]) { if (k>=rows.length) continue; fs.rmSync(cd,{recursive:true,force:true});
    const a=[]; if (k>0) for(const r of DynamicPreprocessor({buffer:2,cache_dir:cd})(f)){ a.push(r); if(a.length>=k) break;}
    const b=[...DynamicPreprocessor({buffer:1,cache_dir:cd})(f)];
    if(JSON.stringify(a.concat(b))!==JSON.stringify(rows)) {console.error("resume fail",k);process.exit(1);} }
  res.push(rows);
}
console.log(JSON.stringify(res));''', os.path.abspath(G + '/js/' + name), G + '/jscache_' + name] + files, capture_output=True, text=True)
    if js.returncode: print('   JS FAIL', js.stderr[-500:]); continue
    jr = json.loads(js.stdout)
    pyr = [full] + ([list(mod.DynamicPreprocessor(7)(hp))] if os.path.exists(hp) else [])
    print('   js ok:', jr == json.loads(json.dumps(pyr)))
