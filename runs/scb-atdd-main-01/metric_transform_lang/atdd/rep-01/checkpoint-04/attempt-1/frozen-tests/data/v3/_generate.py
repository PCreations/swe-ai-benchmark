"""Regenerates the checkpoint-3 fixtures (needs pyarrow). Not used by tests."""
import gzip
import os
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

D = Path(__file__).resolve().parent
H = ["timestamp", "location", "item", "price", "quantity", "unit", "category"]


def w(path, text, gz=False):
    p = D / path
    p.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    if gz:
        p.write_bytes(gzip.compress(data, mtime=0))
    else:
        p.write_bytes(data)


def ts(h, m):
    return datetime(2025, 9, 14, h, m, tzinfo=timezone.utc)


# --- multi-file tree
w("multi/a.csv", ",".join(H) + "\n"
  "2025-09-14T08:05:00Z,NYC,apple,1,1,kg,fruit\n"
  "2025-09-14T09:10:00Z,SF,milk,2,1,l,dairy\n")
w("multi/b.tsv", "category\tprice\ttimestamp\tlocation\titem\tquantity\tunit\textra\n"
  "fruit\t4\t2025-09-14T08:30:00Z\tSF\tbanana\t1\tkg\tx\n"
  "dairy\t8\t2025-09-14T09:40:00Z\tNYC\tcheese\t1\tkg\ty\n")
w("multi/c.csv.gz", ",".join(H) + "\n2025-09-14T10:00:00Z,NYC,apple,16,1,kg,fruit\n", gz=True)
w("multi/d.tsv.gz", "\t".join(H) + "\n2025-09-14T10:20:00Z\tSF\tmilk\t32\t1\tl\tdairy\n", gz=True)
w("multi/sub/e.csv", ",".join(H) + "\n2025-09-14T08:50:00Z,NYC,pear,64,1,kg,fruit\n")
pq.write_table(pa.table({
    "timestamp": pa.array([ts(9, 5)], pa.timestamp("us", tz="UTC")),
    "location": ["SF"], "item": ["apple"], "price": pa.array([128.0], pa.float64()),
    "quantity": pa.array([1.0], pa.float64()), "unit": ["kg"], "category": ["fruit"],
}), D / "multi/sub/f.parquet")
w("multi/sub/deeper/g.tsv", "\t".join(H) + "\n2025-09-14T10:45:00Z\tNYC\tmilk\t256\t1\tl\tdairy\n")

# --- extension handling
w("noext/sales_csv", ",".join(H) + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n"
  "2025-09-14T08:20:00Z,NYC,banana,0.5,20,kg,fruit\n")
w("noext/sales_tsv", "\t".join(H) + "\n2025-09-14T08:05:00Z\tNYC\tapple\t1.5\t10\tkg\tfruit\n"
  "2025-09-14T08:20:00Z\tNYC\tbanana\t0.5\t20\tkg\tfruit\n")
w("upper/SALES.CSV.GZ", ",".join(H) + "\n2025-09-14T08:05:00Z,NYC,apple,3,1,kg,fruit\n", gz=True)
w("upper/MORE.TSV", "\t".join(H) + "\n2025-09-14T08:05:00Z\tSF\tapple\t5\t1\tkg\tfruit\n")

# --- parquet typing
pq.write_table(pa.table({
    "timestamp": pa.array([ts(8, 5), ts(8, 40), ts(9, 15)], pa.timestamp("ms", tz="UTC")),
    "location": ["NYC", "SF", "NYC"],
    "item": ["apple", "milk", "pear"],
    "price": pa.array([1.5, 3.0, 2.5], pa.float32()),
    "quantity": pa.array([2, 4, 1], pa.int64()),
    "unit": ["kg", "l", "kg"],
    "category": ["fruit", "dairy", "fruit"],
    "n_i32": pa.array([7, None, 5], pa.int32()),
    "flag": pa.array([True, False, None], pa.bool_()),
    "extra_col": ["a", "b", "c"],
}), D / "types.parquet")
pq.write_table(pa.table({
    "timestamp": pa.array([datetime(2025, 9, 14, 8, 30), datetime(2025, 9, 14, 9, 30)],
                          pa.timestamp("ns")),
    "location": ["NYC", "SF"], "item": ["apple", "milk"],
    "price": [1.0, 2.0], "quantity": [1.0, 1.0], "unit": ["kg", "l"],
    "category": ["fruit", "dairy"],
}), D / "naive.parquet")
pq.write_table(pa.table({
    "timestamp": pa.array([ts(8, 0), ts(8, 10)], pa.timestamp("us", tz="UTC")),
    "location": ["NYC", "NYC"], "item": ["apple", "pear"],
    "price": pa.array([True, False], pa.bool_()),  # bool cannot become float
    "quantity": [1.0, 1.0], "unit": ["kg", "kg"], "category": ["fruit", "fruit"],
}), D / "mismatch.parquet")

# --- messy data (non-strict handling)
w("messy/messy.csv", ",".join(H) + "\n"
  "2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n"       # line 2 ok
  "2025-09-14T08:10:00Z,NYC,pear,NaN,2,kg,fruit\n"          # line 3 price null
  "not-a-time,NYC,apple,2.0,1,kg,fruit\n"                   # line 4 ts error
  "2025-09-14T08:30:00Z,SF,milk,abc,1,l,dairy\n"            # line 5 parse error
  "2025-09-14T09:00:00Z,SF,milk,3.0,,l,dairy\n"             # line 6 qty null
  "2025-09-14T09:15:00Z,SF,cheese,NULL,1,kg,dairy\n"        # line 7 price null
  "2025-09-14T09:20:00Z,NYC,apple,4.0,2,kg,null\n")         # line 8 category null
w("messy/clean.csv", ",".join(H) + "\n2025-09-14T08:00:00Z,SF,apple,10,1,kg,fruit\n")
w("messy/bad2.tsv", "\t".join(H) + "\n"
  "2025-09-14T08:00:00Z\tSF\tapple\t1\t1\tkg\tfruit\n"
  "2025-09-14T08:00:00Z\tSF\tapple\txx\t1\tkg\tfruit\n")     # line 3 parse error

w("ints.csv", "timestamp,location,qty,flag\n"
  "2025-09-14T08:00:00Z,NYC,3,TRUE\n"
  "2025-09-14T08:10:00Z,NYC,1.5,false\n"   # line 3: int rejects float repr
  "2025-09-14T08:20:00Z,SF,4,False\n"
  "2025-09-14T08:30:00Z,SF,2,maybe\n")     # line 5: bad bool
w("custom_nulls.csv", "timestamp,location,item,price,quantity,unit,category\n"
  "2025-09-14T08:00:00Z,NYC,NULL,1,1,kg,fruit\n"
  "2025-09-14T08:10:00Z,NA,apple,NA,1,kg,fruit\n"
  "2025-09-14T08:20:00Z,,apple,2,1,kg,fruit\n"
  "2025-09-14T08:30:00Z,SF,apple,NULL,1,kg,fruit\n")   # line 5: NULL not null -> bad float
w("quoted.csv", ",".join(H) + "\n"
  '2025-09-14T08:00:00Z,NYC,"multi\nline",1,1,kg,fruit\n'
  '2025-09-14T08:10:00Z,NYC,"say ""hi""",2,1,kg,fruit\n'
  '2025-09-14T08:20:00Z,NYC,"a,b",3,1,kg,fruit\n')
w("missing_col.csv", "timestamp,location,item,price,unit,category\n"
  "2025-09-14T08:00:00Z,NYC,apple,1,kg,fruit\n"
  "2025-09-14T08:10:00Z,SF,pear,2,kg,fruit\n")
w("zero_qty.csv", ",".join(H) + "\n"
  "2025-09-14T08:00:00Z,NYC,apple,4,2,kg,fruit\n"
  "2025-09-14T08:10:00Z,NYC,pear,3,0,kg,fruit\n"     # line 3 div by zero
  "2025-09-14T08:20:00Z,SF,milk,6,3,l,dairy\n")
w("all_null.csv", ",".join(H) + "\n"
  "2025-09-14T08:00:00Z,NYC,apple,,1,kg,fruit\n"
  "2025-09-14T08:10:00Z,NYC,pear,NaN,1,kg,fruit\n")
