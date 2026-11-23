import random, gzip, os, pyarrow as pa, pyarrow.parquet as pq
from datetime import datetime, timezone, timedelta
random.seed(1)
os.makedirs("d/sub/deep", exist_ok=True)
locs = ["Paris", "Lyon", "Nice"]; cats = ["a", "b"]
for i in range(120):
    rows = []
    for j in range(30):
        ts = datetime(2025, 9, 14, tzinfo=timezone.utc) + timedelta(minutes=random.randint(0, 600))
        rows.append((ts, random.choice(locs), "it%d" % j, round(random.uniform(0.1, 10), 2), random.choice([1, 2, 3.5]), "u", random.choice(cats)))
    sub = ["d", "d/sub", "d/sub/deep"][i % 3]
    k = i % 5
    hdr = "timestamp,location,item,price,quantity,unit,category"
    if k == 4:
        t = pa.table({"timestamp": [r[0] for r in rows], "location": [r[1] for r in rows], "item": [r[2] for r in rows], "price": [r[3] for r in rows], "quantity": [float(r[4]) for r in rows], "unit": [r[5] for r in rows], "category": [r[6] for r in rows]})
        pq.write_table(t, f"{sub}/f{i:03d}.parquet"); continue
    sep = "\t" if k in (2, 3) else ","
    body = "\n".join(sep.join([r[0].strftime("%Y-%m-%dT%H:%M:%SZ"), r[1], r[2], str(r[3]), str(r[4]), r[5], r[6]]) for r in rows)
    text = hdr.replace(",", sep) + "\n" + body + "\n"
    ext = {0: ".csv", 1: ".csv.gz", 2: ".tsv", 3: ".tsv.gz"}[k]
    if ext.endswith(".gz"):
        with gzip.open(f"{sub}/f{i:03d}{ext}", "wt") as f: f.write(text)
    else:
        open(f"{sub}/f{i:03d}{ext}", "w").write(text)
