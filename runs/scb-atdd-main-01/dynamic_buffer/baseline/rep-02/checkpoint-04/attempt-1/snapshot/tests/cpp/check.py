import sys, os, json, subprocess, shutil, importlib, itertools
sys.path.insert(0, 'tests/gen'); sys.path.insert(0, '.')
TMP = os.environ.get('TMPDIR', '/tmp')
def norm(rows):
    out=[]
    for r in rows:
        d={}
        for k,v in r.items():
            if isinstance(v,float): d[k]={'f':v}
            else: d[k]=v
        out.append(d)
    return out
def load(txt):
    return [json.loads(l) for l in txt.splitlines() if l.strip()]
if __name__=='__main__':
    ok_all=True
    for s in sys.argv[1:]:
        gen=os.path.join(TMP,'cppgen'); mod='dyna_'+s
        subprocess.run([sys.executable,'dynamic_buffer.py',mod,'--output',gen,'--sample','tests/'+s,'--cpp'],check=True)
        exe=os.path.join(TMP,'h_'+s)
        src=open('tests/cpp/harness.cpp').read().replace('MODNAME',mod)
        hp=os.path.join(TMP,'h_%s.cpp'%s); open(hp,'w').write(src)
        r=subprocess.run(['clang++','-std=c++17','-O1','-Wall','-I',os.path.join(gen,mod),hp,os.path.join(gen,mod,'dynamic_preprocessor.cpp'),'-o',exe],capture_output=True,text=True)
        if r.returncode: print(r.stderr[:3000]); sys.exit(1)
        m=importlib.import_module(mod)
        ext=[f for f in os.listdir('tests/'+s) if f.startswith('input')][0]
        path='tests/%s/%s'%(s,ext)
        exp=norm(list(m.DynamicPreprocessor(2)(path)))
        run=lambda b,c,l: load(subprocess.run([exe,path,str(b),c,str(l)],capture_output=True,text=True,check=True).stdout)
        full=run(3,'-',-1)
        good = full==exp
        if not good:
            print(s,'MISMATCH'); 
            for a,b in zip(full,exp):
                if a!=b: print(' cpp',a,'\n py ',b); break
            print(len(full),len(exp))
        cd=os.path.join(TMP,'cc_'+s)
        for k in range(0,len(full)+1):
            shutil.rmtree(cd,ignore_errors=True)
            a=run(2,cd,k); b=run(1,cd,-1); c=run(5,cd,-1)
            if a+b!=full or c!=full: print(s,'resume fail',k); good=False; break
        print(s,'ok' if good else 'FAIL', len(full))
        ok_all &= good
    print('ALL OK' if ok_all else 'SOME FAIL')
