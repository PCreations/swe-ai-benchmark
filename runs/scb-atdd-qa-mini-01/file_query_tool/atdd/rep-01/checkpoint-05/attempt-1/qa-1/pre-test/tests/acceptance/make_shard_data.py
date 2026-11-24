"""Generator for the sharded-table fixtures used by test_sharded.py.

Generated files are committed; kept for documentation/regeneration (needs pyarrow).
Run: python make_shard_data.py
"""
import csv
import gzip
import io
import json
import shutil
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent


def read_csv(path):
    with open(path, newline="") as fh:
        rows = list(csv.reader(fh))
    return rows[0], rows[1:]


def csv_text(cols, rows, delim=","):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delim, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return buf.getvalue()


def jsonl_text(cols, rows):
    return "".join(json.dumps(dict(zip(cols, r))) + "\n" for r in rows)


def write_parquet(path, cols, rows):
    pq.write_table(pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)}), path)


def write_gz(path, text):
    with open(path, "wb") as fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as g:
            g.write(text.encode())


def fresh(d):
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    return d


def main():
    ucols, urows = read_csv(HERE / "data" / "users.csv")
    pcols, prows = read_csv(HERE / "data" / "payments" / "pampas.csv")

    # Spec-example layout: --data data_shard, users sharded under data_shard/shards
    d = fresh(HERE / "data_shard")
    shutil.copy(HERE / "data" / "payments" / "pampas.csv", d / "pampas.csv")
    s = d / "shards"
    s.mkdir()
    (s / "not_a_shard.csv").write_text(csv_text(ucols, urows))
    (s / "shard-0001.csv").write_text(csv_text(ucols, urows[:5]))
    (s / "shard-0002.csv").write_text("")
    (s / "shard-0003.csv").write_text(csv_text(ucols, urows[5:8]))
    (s / "shard-0014.csv").write_text(csv_text(ucols, urows[8:]))
    # payments split into mixed-format shards
    ps = d / "pay_shards"
    ps.mkdir()
    (ps / "p-1.csv").write_text(csv_text(pcols, prows[:10]))
    typed = [[int(r[0]), r[1] or None, r[2], float(r[3]), r[4]] for r in prows[10:20]]
    write_parquet(ps / "p-2.parquet", pcols, typed)
    (ps / "p-3.jsonl").write_text(jsonl_text(pcols, [[int(r[0]), r[1] or None, r[2], float(r[3]), r[4]] for r in prows[20:]]))

    # Lexicographic order check: part-1, part-10, part-2, part-9
    d = fresh(HERE / "data_shard_order")
    for n in (1, 2, 9, 10):
        (d / f"part-{n}.csv").write_text(csv_text(["n", "tag"], [[n, f"a{n}"], [n, f"b{n}"]]))

    # Mixed formats incl. compression
    d = fresh(HERE / "data_shard_mixed")
    cols = ["id", "name", "score"]
    (d / "chunk-01.csv").write_text(csv_text(cols, [[1, "ann", 1.5], [2, "bob", 2.5]]))
    write_parquet(d / "chunk-02.parquet", cols, [[3, "cat", 3.0], [4, "dan", 4.0]])
    (d / "chunk-03.jsonl").write_text(jsonl_text(cols, [[5, "eve", 5.5]]))
    write_gz(d / "chunk-04.csv.gz", csv_text(cols, [[6, "fay", 6.0]]))
    (d / "chunk-05.tsv").write_text(csv_text(cols, [[7, "gus", 7.0]], delim="\t"))
    (d / "other.csv").write_text(csv_text(cols, [[99, "zzz", 99.0]]))

    # Shards whose schemas do not align
    d = fresh(HERE / "data_shard_bad")
    (d / "part-1.csv").write_text(csv_text(["a", "b"], [[1, 2]]))
    (d / "part-2.csv").write_text(csv_text(["a", "c"], [[3, 4]]))


if __name__ == "__main__":
    main()
