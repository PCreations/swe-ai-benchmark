import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datagate as dg
files = {
 "http://x/a.csv": b'name;age;time;price\nAlice;30;08:30;3,5\n"Bob; Jr";007;9:15;2.25\n',
 "http://x/b.csv": b'Nom,Ville\nRen\xe9,Montr\xe9al\n',
 "http://x/u.csv": 'Nom,Ville\nRené,Montréal\n'.encode("utf-8-sig"),
 "http://x/c.txt": b'hello world\n',
 "http://x/h.csv": b'<html><body>hi</body></html>',
 "http://x/d.tsv": b'a\tb\n1\t-2.5\n',
 "http://x/one.csv": b'a,b\n',
 "http://x/big.csv": b'n,v\n' + b''.join(b'%d,x\n' % i for i in range(250)),
}
def fake(src):
    if src not in files: raise dg.ApiError(404, "nope")
    return files[src]
dg.fetch = fake
def conv(**p):
    try: r = dg.convert({k: [v] for k, v in p.items()}); return 200, r, dg.get_dataset(r["endpoint"].split("/")[-1])
    except dg.ApiError as e: return e.status, e.message
for p in [dict(source="http://x/a.csv"), dict(source="http://x/b.csv"), dict(source="http://x/b.csv", charset="latin-1"),
          dict(source="http://x/b.csv", charset="utf-8"), dict(source="http://x/u.csv"), dict(source="http://x/c.txt"),
          dict(source="http://x/h.csv"), dict(source="http://x/d.tsv"), dict(source="http://x/one.csv"),
          dict(source="http://x/zz"), dict(), dict(source="notaurl"), dict(source="http://x/a.csv", charset="bogus"),
          dict(source="http://x/a.csv", charset="base64"), dict(source="http://x/a.csv", charset="ut f8")]:
    print(p, "->", conv(**p))
r = conv(source="http://x/big.csv"); print(len(r[2]["rows"]), r[2]["rows"][-1])
