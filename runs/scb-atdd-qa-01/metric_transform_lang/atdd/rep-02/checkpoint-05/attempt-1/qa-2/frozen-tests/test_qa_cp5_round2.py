import gzip, json, subprocess, sys
from pathlib import Path
from conftest import MTL

H = "timestamp,location,item,price,quantity,unit,category"


def test_probe(tmp_path):
    t = tmp_path
    def w(p, s):
        p = t / p; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(s)
    w("d/a.csv", H + "\n2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,fruit\n")
    w("d/sub/b.csv", "timestamp,location,item,price\n2025-09-14T08:05:00Z,SF,b,2.0\n")
    w("d/sub/deeper/c.tsv", (H + "\n2025-09-14T08:10:00Z,LA,c,4.0,1,kg,veg\n").replace(",", "\t"))
    (t / "d/sub/e.csv.gz").write_bytes(gzip.compress((H + "\n2025-09-14T08:20:00Z,LA,c,NaN,1,NULL,veg\n2025-09-14T08:20:00Z,LA,c,bad,1,NULL,veg\n").encode()))
    w("p.mtl", "mtl_version 1.5\nwindow(1h)\ngroup_by(category)\naggregate count(*) as n, sum(price) as s, count(price) as cp\n")
    def run(extra):
        p = subprocess.run([sys.executable, str(MTL), "--dsl", "p.mtl"] + extra, cwd=t, capture_output=True, text=True, timeout=30)
        print("rc", p.returncode, p.stderr)
    base = ["--input", "d", "--recursive"]
    run(base + ["--out", "o0.json"])
    run(base + ["--out", "o1.json", "--meta-out", "m1.json", "--state-dir", "st"])
    run(base + ["--out", "o2.json", "--meta-out", "m2.json", "--state-dir", "st", "--resume"])
    for f in ["o0.json", "o1.json", "o2.json"]:
        print(f, (t / f).read_text())
    print((t / "m1.json").read_text())
    print((t / "m2.json").read_text())
    print(sorted(str(x.relative_to(t)) for x in (t / "st").rglob("*")))
    assert 0
