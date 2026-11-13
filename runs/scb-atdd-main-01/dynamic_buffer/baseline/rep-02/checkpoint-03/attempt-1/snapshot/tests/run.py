import sys, json, re, subprocess, os, shutil, itertools, importlib
sys.path.insert(0, 'tests/gen'); sys.path.insert(0, '.')
def cfg(s):
    src=open('tests/gen/dyna_%s/__init__.py'%s).read()
    m=re.search(r'CONFIG = json.loads\((.*)\)\n',src); return json.loads(json.loads(m.group(1)))
for s in sys.argv[1:]:
    print(s, json.dumps(cfg(s)['filter']))
    mod = importlib.import_module('dyna_'+s)
    ext=[f for f in os.listdir('tests/'+s) if f.startswith('input')][0]
    path='tests/%s/%s'%(s,ext)
    full=list(mod.DynamicPreprocessor(2)(path))
    rt = {}
    # compare to output sample
    from dynamic_buffer import load_runtime
    exp=list(load_runtime(ext.split('.')[1])['_read_rows']('tests/%s/output.%s'%(s,ext.split('.')[1])))
    print('  matches sample:', full==exp)
    if full!=exp: print(full, exp, sep='\n')
    for k in range(len(full)+1):
        cd='tests/cache_'+s; shutil.rmtree(cd, ignore_errors=True)
        it = mod.DynamicPreprocessor(2, cache_dir=cd)(path)
        first=list(itertools.islice(it,k))
        rest=list(mod.DynamicPreprocessor(3, cache_dir=cd)(path))
        again=list(mod.DynamicPreprocessor(3, cache_dir=cd)(path))
        assert first+rest==full, (k, first, rest)
        assert again==full
    # js
    js = subprocess.run(['node','-e','''
const {DynamicPreprocessor}=require("./tests/genjs/dyna_%s");
const p=DynamicPreprocessor({buffer:2}); const rows=[...p(process.argv[1])];
const fs=require("fs"); const cd="tests/jscache_%s"; fs.rmSync(cd,{recursive:true,force:true});
const out=[]; for(let k=1;k<=rows.length;k++){ fs.rmSync(cd,{recursive:true,force:true});
 const a=[]; for(const r of new DynamicPreprocessor({buffer:2,cache_dir:cd})(process.argv[1])){ a.push(r); if(a.length>=k) break;}
 const b=[...DynamicPreprocessor({buffer:1,cache_dir:cd})(process.argv[1])];
 const c=[...DynamicPreprocessor({buffer:1,cache_dir:cd})(process.argv[1])];
 if(JSON.stringify(a.concat(b))!==JSON.stringify(rows)||JSON.stringify(c)!==JSON.stringify(rows)) {console.error("resume fail",k);process.exit(1);} }
console.log(JSON.stringify(rows));'''%(s,s), path], capture_output=True, text=True)
    print('  js ok:', js.returncode==0 and json.loads(js.stdout)==json.loads(json.dumps(full)), js.stderr[:500])
