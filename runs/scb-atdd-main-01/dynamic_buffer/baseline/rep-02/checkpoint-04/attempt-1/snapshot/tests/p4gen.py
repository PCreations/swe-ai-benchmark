"""Synthetic Part-4 cases: writes tests/p4/<case>/{input,output}.<ext> (sample)
and tests/p4/<case>/hidden.<ext> + hidden_expected.jsonl (larger check)."""
import json, os, random, csv, io

random.seed(11)


def med(xs):
    s = sorted(xs)
    return s[(len(s) - 1) // 2]


def groups_idx(rows, key):
    pos = {}
    out = []
    for i, r in enumerate(rows):
        k = key(r)
        pos.setdefault(k, []).append(i)
        out.append((k, len(pos[k]) - 1))
    return pos, out


def write(path, ext, rows, cols):
    if ext == 'jsonl':
        open(path, 'w').write(''.join(json.dumps({c: r[c] for c in cols}) + '\n' for r in rows))
    elif ext == 'json':
        open(path, 'w').write(json.dumps([{c: r[c] for c in cols} for r in rows], indent=1))
    else:
        d = ',' if ext == 'csv' else '\t'
        lines = [d.join(cols)] + [d.join(str(r[c]) for c in cols) for r in rows]
        open(path, 'w').write('\n'.join(lines) + '\n')


def caseA(n):  # interleaved users: row_number, trailing median 5, centered avg +-1
    rows = [{"user": random.choice(["u1", "u2", "u3", "u4"]), "v": random.randint(0, 99)} for _ in range(n)]
    pos, gi = groups_idx(rows, lambda r: r["user"])
    for i, r in enumerate(rows):
        k, j = gi[i]
        idx = pos[k]
        r["rn"] = j + 1
        r["med5"] = med([rows[t]["v"] for t in idx[max(0, j - 4):j + 1]])
        w = [rows[t]["v"] for t in range(max(0, i - 1), min(n, i + 2))]
        r["cavg3"] = sum(w) / len(w)
    return 'jsonl', ["user", "v"], ["user", "v", "rn", "med5", "cavg3"], rows


def caseB(n):  # (user, cat) partitions: dense rank desc over whole partition, rows to end
    rows = []
    for _ in range(n):
        rows.append({"user": random.choice("xyz"), "cat": random.choice(["a", "b"]),
                     "score": random.randint(1, 12)})
    pos, gi = groups_idx(rows, lambda r: (r["user"], r["cat"]))
    for i, r in enumerate(rows):
        k, j = gi[i]
        vals = [rows[t]["score"] for t in pos[k]]
        r["dense_rank"] = 1 + len(set(v for v in vals if v > r["score"]))
        r["rows_to_end"] = len(pos[k]) - 1 - j
    return 'csv', ["user", "cat", "score"], ["user", "cat", "score", "dense_rank", "rows_to_end"], rows


def caseC(n):  # per-session segments: gap t >= 10 or value < 0
    rows = []
    t = {}
    for _ in range(n):
        s = random.choice(["s1", "s2", "s3"])
        t[s] = t.get(s, 0) + random.choice([1, 2, 3, 15])
        v = random.randint(-3, 20)
        rows.append({"session": s, "t": t[s], "value": v})
    st = {}
    for r in rows:
        s = r["session"]
        g = st.get(s)
        if g is None or r["t"] - g["t"] >= 10 or r["value"] < 0:
            g = {"seg": (g["seg"] + 1) if g else 1, "pos": 0, "sum": 0}
        g["pos"] += 1
        g["sum"] += r["value"]
        g["t"] = r["t"]
        st[s] = g
        r["seg_id"] = g["seg"]
        r["pos_in_seg"] = g["pos"]
        r["seg_sum"] = g["sum"]
    return 'tsv', ["session", "t", "value"], ["session", "t", "value", "seg_id", "pos_in_seg", "seg_sum"], rows


def caseD(n):  # per-sensor centered median +-2 and rank in trailing window of 3
    rows = [{"sensor": random.choice(["A", "B"]), "ts": i, "temp": random.randint(10, 30)} for i in range(n)]
    pos, gi = groups_idx(rows, lambda r: r["sensor"])
    for i, r in enumerate(rows):
        k, j = gi[i]
        idx = pos[k]
        r["cmed5"] = med([rows[t]["temp"] for t in idx[max(0, j - 2):j + 3]])
        w = [rows[t]["temp"] for t in idx[max(0, j - 2):j + 1]]
        r["rank3"] = 1 + sum(1 for v in w if v > r["temp"])
    return 'json', ["sensor", "ts", "temp"], ["sensor", "ts", "temp", "cmed5", "rank3"], rows


def caseE(n):  # global centered avg over +-2 rows, lookahead-only max over next 3
    rows = [{"i": i, "x": round(random.uniform(0, 10), 1)} for i in range(n)]
    for i, r in enumerate(rows):
        w = [rows[t]["x"] for t in range(max(0, i - 2), min(n, i + 3))]
        r["avg_c5"] = round(sum(w) / len(w), 4)
        r["nxt_max3"] = max(rows[t]["x"] for t in range(i, min(n, i + 3)))
    return 'csv', ["i", "x"], ["i", "x", "avg_c5", "nxt_max3"], rows



def caseF(n):  # filter (status == ok) then per-user row_number and trailing avg over 3 kept rows
    rows = [{"user": random.choice(["a", "b", "c"]), "status": random.choice(["ok", "ok", "bad"]),
             "amt": random.randint(1, 50)} for _ in range(n)]
    kept = [r for r in rows if r["status"] == "ok"]
    pos, gi = groups_idx(kept, lambda r: r["user"])
    for i, r in enumerate(kept):
        k, j = gi[i]
        idx = pos[k]
        r["n"] = j + 1
        w = [kept[t]["amt"] for t in idx[max(0, j - 2):j + 1]]
        r["avg3"] = sum(w) / len(w)
    return 'jsonl', ["user", "status", "amt"], ["user", "status", "amt", "n", "avg3"], rows, kept


def caseG(n):  # contiguous runs of key (key reappears -> reset), 2-col partition median
    rows = []
    while len(rows) < n:
        k = random.choice(["p", "q", "r"])
        for _ in range(random.randint(1, 5)):
            rows.append({"key": k, "dev": random.choice(["d1", "d2"]), "val": round(random.uniform(0, 5), 2)})
    rows = rows[:n]
    run = 0
    for i, r in enumerate(rows):
        if i == 0 or rows[i - 1]["key"] != r["key"]:
            run = 0
        run += 1
        r["run_pos"] = run
    pos, gi = groups_idx(rows, lambda r: (r["key"], r["dev"]))
    for i, r in enumerate(rows):
        k, j = gi[i]
        r["med_kd5"] = med([rows[t]["val"] for t in pos[k][max(0, j - 4):j + 1]])
    return 'json', ["key", "dev", "val"], ["key", "dev", "val", "run_pos", "med_kd5"], rows, rows


def caseH(n):  # string rank asc within team over whole partition + composite min/max over centered +-1
    names = ["ann", "bob", "cat", "dan", "eve", "fay", "gus", "hal", "ivy", "jon"]
    rows = [{"team": random.choice(["red", "blue"]), "name": random.choice(names), "pts": random.randint(0, 9),
             "day": random.randint(1, 3)} for _ in range(n)]
    pos, gi = groups_idx(rows, lambda r: r["team"])
    for i, r in enumerate(rows):
        k, j = gi[i]
        vals = [rows[t]["name"] for t in pos[k]]
        r["name_rank"] = 1 + sum(1 for v in vals if v < r["name"])
        w = [rows[t]["pts"] for t in pos[k][max(0, j - 1):j + 2]]
        r["lo3"] = min(w)
        r["hi3"] = max(w)
    return 'tsv', ["team", "name", "pts", "day"], ["team", "name", "pts", "day", "name_rank", "lo3", "hi3"], rows, rows


CASES2 = {"F": caseF, "G": caseG, "H": caseH}
if __name__ == '__main__' and os.environ.get('P4SET') == '2':
    for name, fn in CASES2.items():
        d = os.path.join('tests', 'p4', 'c' + name)
        os.makedirs(d, exist_ok=True)
        for f, n in (('input', 60), ('hidden', 500)):
            ext, icols, ocols, rows, out = fn(n)
            write(os.path.join(d, f + '.' + ext), ext, rows, icols)
            write(os.path.join(d, ('output' if f == 'input' else 'hidden_out') + '.' + ext), ext, out, ocols)

CASES = {"A": caseA, "B": caseB, "C": caseC, "D": caseD, "E": caseE}

if __name__ == '__main__':
    for name, fn in CASES.items():
        d = os.path.join('tests', 'p4', 'c' + name)
        os.makedirs(d, exist_ok=True)
        ext, icols, ocols, rows = fn(40)
        write(os.path.join(d, 'input.' + ext), ext, rows, icols)
        write(os.path.join(d, 'output.' + ext), ext, rows, ocols)
        ext, icols, ocols, rows = fn(500)
        write(os.path.join(d, 'hidden.' + ext), ext, rows, icols)
        write(os.path.join(d, 'hidden_out.' + ext), ext, rows, ocols)
