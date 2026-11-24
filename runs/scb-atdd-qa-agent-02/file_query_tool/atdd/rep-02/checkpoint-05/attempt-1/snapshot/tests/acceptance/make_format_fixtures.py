"""Regenerates the committed multi-format fixtures (needs pyarrow).

Not collected by pytest. Usage: PYTHONPATH=<dir with pyarrow> python make_format_fixtures.py
"""
import bz2
import gzip
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
COLS = ["id", "first_name", "job", "country", "car", "phone"]

CSV_USERS = [
    (1, "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat"),
    (2, "Darin", "Marketing Assistant", "AR", "Ferarri", "BlackBerry"),
    (3, "Sheilah", "VP Accounting", "CH", "Ford", "Samsung"),
    (4, "Teodor", "Compensation Analyst", None, "Ferarri", "TCL"),
    (5, "Mirelle", "Assistant Manager", "AR", "Toyota", "Acer"),
    (19, "Darryl", "Physical Therapy Assistant", "FR", "Dodge", "ZTE"),
    (31, "Othilia", "Chemical Engineer", "AR", "Ferarri", "Sewon"),
    (32, "Gaylene", "Accounting Assistant I", "AR", "Toyota", "Microsoft"),
]
PARQUET_USERS = [
    (33, "Osmond", "Nuclear Power Engineer", "AR", "Ford", "verykool"),
    (43, "Willard", "Speech Pathologist", "DE", "Honda", "Motorola"),
    (44, "Brady", "Editor", "AR", "Mazda", "Sony"),
    (45, "Cristabel", "Web Designer II", "CH", "Ferarri", "Samsung"),
    (46, "Joice", "Senior Quality Engineer", "DE", "Ford", "LG"),
    (47, "Wilden", "Financial Advisor", "AR", "Ford", "Motorola"),
    (48, "Irita", "Senior Developer", "AR", "Mazda", None),
    (49, "Juanita", "Account Coordinator", "AR", "Chevy", "Maxon"),
    (50, "Olivia", "Cost Accountant", "AR", "Ferarri", "Samsung"),
]


def csv_text(cols, rows, sep=","):
    out = [sep.join(cols)]
    for r in rows:
        out.append(sep.join("" if v is None else str(v) for v in r))
    return "\n".join(out) + "\n"


def write_parquet(path, cols, rows, types):
    arrays = [pa.array([r[i] for r in rows], type=t) for i, t in enumerate(types)]
    pq.write_table(pa.Table.from_arrays(arrays, names=cols), str(path))


def jsonl_text(cols, rows):
    return "".join(json.dumps(dict(zip(cols, r))) + "\n" for r in rows)


def main():
    d = HERE / "data_formats"
    (d / "shop").mkdir(parents=True, exist_ok=True)
    (d / "archive").mkdir(parents=True, exist_ok=True)

    # users split across CSV + Parquet (spec example)
    (d / "users.csv").write_text(csv_text(COLS, CSV_USERS))
    write_parquet(d / "users.parquet", COLS, PARQUET_USERS,
                  [pa.int64()] + [pa.string()] * 5)

    # column-oriented JSON (spec example)
    (d / "data.json").write_text(json.dumps(
        {"name": ["A", "B", None], "country": ["AR", None, "AR"]}, indent=4) + "\n")

    # JSON Lines
    ecols = ["id", "kind", "value"]
    events = [(1, "click", 3.5), (2, "view", None), (3, "click", 1.5),
              (4, "buy", 10), (5, "view", 2)]
    (d / "events.jsonl").write_text(jsonl_text(ecols, events))

    # nested TSV with spaces and an empty cell
    ocols = ["order_id", "user_id", "amount", "note"]
    orders = [(100, 1, 9.5, "first order"), (101, 1, 20, ""),
              (102, 33, 7.25, "gift wrap"), (103, 44, 12, "express, fragile")]
    (d / "shop" / "orders.tsv").write_text(csv_text(ocols, orders, sep="\t"))

    # one table split across gzip TSV and bz2 JSONL
    mcols = ["host", "cpu"]
    (d / "metrics.tsv.gz").write_bytes(gzip.compress(
        csv_text(mcols, [("a", 10), ("b", 20)], sep="\t").encode(), mtime=0))
    (d / "metrics.jsonl.bz2").write_bytes(bz2.compress(
        jsonl_text(mcols, [("c", 30), ("a", 40)]).encode()))

    # compressed CSV with dotted file name in subdirectory
    (d / "archive" / "q1.2024.csv.bz2").write_bytes(bz2.compress(
        csv_text(["region", "amount"], [("north", 10), ("south", 25), ("north", 7)]).encode()))
    # gz JSON
    (d / "colors.json.gz").write_bytes(gzip.compress(json.dumps(
        {"color": ["red", "blue"], "hex": ["#f00", "#00f"]}).encode(), mtime=0))

    # mismatched columns: parquet lacks "phone"
    m1 = HERE / "data_mismatch_parquet"
    m1.mkdir(exist_ok=True)
    (m1 / "users.csv").write_text(csv_text(COLS, CSV_USERS))
    write_parquet(m1 / "users.parquet", COLS[:-1], [r[:-1] for r in PARQUET_USERS],
                  [pa.int64()] + [pa.string()] * 4)

    # mismatched columns: gz TSV has an extra column
    m2 = HERE / "data_mismatch_tsv_gz"
    m2.mkdir(exist_ok=True)
    (m2 / "users.csv").write_text(csv_text(COLS, CSV_USERS))
    (m2 / "users.tsv.gz").write_bytes(gzip.compress(csv_text(
        COLS + ["extra"], [r + ("x",) for r in PARQUET_USERS], sep="\t").encode(), mtime=0))

    # mismatched columns: renamed column in JSONL
    m3 = HERE / "data_mismatch_jsonl"
    m3.mkdir(exist_ok=True)
    (m3 / "data.json").write_text(json.dumps({"name": ["A"], "country": ["AR"]}))
    (m3 / "data.jsonl").write_text(jsonl_text(["name", "nation"], [("B", "CH")]))


if __name__ == "__main__":
    main()
