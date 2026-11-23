import json, os, random, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(ROOT)
GEN = os.path.join(WS, "dynamic_buffer.py")
PY = sys.executable
def write(path, rows, fmt, cols):
    with open(path, "w", encoding="utf-8", newline="") as f:
        if fmt == "jsonl":
            for r in rows:
                f.write(json.dumps(r) + "\n")
        elif fmt == "json":
            json.dump(rows, f, indent=1)
        else:
            d = "," if fmt == "csv" else "\t"
            f.write(d.join(cols) + "\n")
            for r in rows:
                f.write(d.join("true" if r[c] is True else "false" if r[c] is False else str(r[c]) for c in cols) + "\n")




def med(xs):
    xs = sorted(xs)
    return xs[(len(xs) - 1) // 2]


def med_avg(xs):
    xs = sorted(xs); k = len(xs)
    return xs[k // 2] if k % 2 else (xs[k // 2 - 1] + xs[k // 2]) / 2


def groups_of(rows, key):
    g = {}
    for i, r in enumerate(rows):
        g.setdefault(key(r), []).append(i)
    return g


def s_cmed(rows):
    out = []
    for i, r in enumerate(rows):
        w = [x["value"] for x in rows[max(0, i - 1):i + 2]]
        out.append(dict(r, med3=med(w)))
    return out


def s_gmed(rows):
    out = []
    hist = {}
    for r in rows:
        h = hist.setdefault(r["user_id"], [])
        h.append(int(r["score"]))
        out.append(dict(r, median3=str(med_avg(h[-3:])).replace(".0", "")))
    return out


def s_rank(rows):
    g = groups_of(rows, lambda r: (r["user_id"], r["day"]))
    out = [None] * len(rows)
    for idx in g.values():
        for p, i in enumerate(idx):
            sc = int(rows[i]["score"])
            rk = 1 + sum(1 for j in idx if int(rows[j]["score"]) > sc)
            out[i] = dict(rows[i], row_number=str(p + 1), day_rank=str(rk))
    return out


def s_sess(rows):
    out = []
    segs = {}
    for r in rows:
        s = segs.get(r["session"])
        if s is None or r["t"] - s["last"] >= 5:
            sid = 1 if s is None else s["sid"] + 1
            s = {"sid": sid, "rows": []}
            segs[r["session"]] = s
        s["last"] = r["t"]
        s["rows"].append(len(out))
        out.append(dict(r, segment_id=s["sid"]))
    allseg = {}
    for r_i, r in enumerate(out):
        allseg.setdefault((r["session"], r["segment_id"], id(segs)), [])
    # recompute segment avg (segments are contiguous within a session)
    bucket = {}
    order = []
    cur = {}
    for i, r in enumerate(out):
        k = (r["session"], r["segment_id"])
        bucket.setdefault(k, []).append(i)
    for k, idx in bucket.items():
        a = sum(out[i]["value"] for i in idx) / len(idx)
        for i in idx:
            out[i]["seg_avg"] = round(a, 1)
    return out


def s_cavg(rows):
    out = []
    for i, r in enumerate(rows):
        w = [float(x["x"]) for x in rows[max(0, i - 2):i + 3]]
        out.append({"id": r["id"], "x": r["x"], "cavg": "%.2f" % round(sum(w) / len(w), 2)})
    return out


def s_rnend(rows):
    g = groups_of(rows, lambda r: r["user"])
    out = [None] * len(rows)
    for idx in g.values():
        for p, i in enumerate(idx):
            out[i] = dict(rows[i], rn=p + 1, rows_left=len(idx) - p - 1)
    return out


def s_reset(rows):
    out = []
    c = 0
    for i, r in enumerate(rows):
        if i == 0 or r["flag"] == "reset" or r["amount"] > 100:
            c = 0
        else:
            c += 1
        out.append(dict(r, since_reset=c))
    return out


def s_gcum(rows):
    out = []
    st = {}
    for r in rows:
        k = (r["user"], r["cat"])
        st[k] = st.get(k, 0) + r["v"]
        out.append(dict(r, cum_v=st[k]))
    return out


def s_gcmed(rows):
    g = groups_of(rows, lambda r: r["g"])
    out = [None] * len(rows)
    for idx in g.values():
        for p, i in enumerate(idx):
            w = [rows[idx[q]]["v"] for q in range(max(0, p - 2), min(len(idx), p + 2))]
            out[i] = dict(rows[i], med_c=med(w))
    return out


def s_dense(rows):
    g = groups_of(rows, lambda r: r["team"])
    out = [None] * len(rows)
    for idx in g.values():
        for i in idx:
            v = rows[i]["pts"]
            better = {rows[j]["pts"] for j in idx if rows[j]["pts"] > v}
            out[i] = dict(rows[i], dense_rank=1 + len(better))
    return out


def gen_cmed(rnd, n):
    return [{"i": k + 1, "value": rnd.randint(0, 200)} for k in range(n)]


def gen_gmed(rnd, n):
    return [{"user_id": rnd.choice(["u1", "u2", "u3", "u4"]), "score": str(rnd.randint(0, 99))} for _ in range(n)]


def gen_rank(rnd, n):
    rows = []
    while len(rows) < n:
        u = "u%d" % rnd.randint(1, 50)
        d = "2024-01-%02d" % rnd.randint(1, 28)
        for _ in range(rnd.randint(1, 5)):
            rows.append({"user_id": u, "day": d, "score": str(rnd.randint(0, 60))})
    return rows[:n]


def gen_sess(rnd, n):
    rows = []
    s = 0
    while len(rows) < n:
        s += 1
        t = rnd.randint(0, 3)
        for _ in range(rnd.randint(2, 9)):
            rows.append({"session": "s%d" % s, "t": t, "value": rnd.randint(0, 40)})
            t += rnd.choice([1, 1, 2, 3, 4, 5, 9])
    return rows[:n]


def gen_cavg(rnd, n):
    return [{"id": str(k), "x": "%.1f" % rnd.uniform(0, 50)} for k in range(n)]


def gen_rnend(rnd, n):
    return [{"user": rnd.choice("abcdefg"), "amt": rnd.randint(1, 9)} for _ in range(n)]


def gen_reset(rnd, n):
    return [{"amount": rnd.choice([rnd.randint(1, 140), 100, 101]), "flag": rnd.choice(["ok", "ok", "ok", "ok", "reset"])} for _ in range(n)]


def gen_gcum(rnd, n):
    return [{"user": rnd.choice(["a", "b", "c"]), "cat": rnd.choice(["x", "y"]), "v": rnd.randint(1, 20)} for _ in range(n)]


def gen_gcmed(rnd, n):
    return [{"g": rnd.choice(["p", "q", "r"]), "v": rnd.randint(0, 100)} for _ in range(n)]


def gen_dense(rnd, n):
    rows = []
    t = 0
    while len(rows) < n:
        t += 1
        for _ in range(rnd.randint(2, 6)):
            rows.append({"team": "T%d" % t, "pts": rnd.randint(0, 6)})
    return rows[:n]


def s_fwin(rows):
    kept = [r for r in rows if r["status"] != "bad"]
    g = groups_of(kept, lambda r: r["user"])
    out = [None] * len(kept)
    for idx in g.values():
        for p, i in enumerate(idx):
            w = [kept[idx[q]]["amt"] for q in range(max(0, p - 1), min(len(idx), p + 2))]
            out[i] = {"user": kept[i]["user"], "amt": kept[i]["amt"], "rn": p + 1, "cavg": round(sum(w) / len(w), 2)}
    return out


def gen_fwin(rnd, n):
    return [{"user": rnd.choice(["ann", "bob", "cy"]), "amt": rnd.randint(1, 50),
             "status": rnd.choice(["ok", "ok", "bad"])} for _ in range(n)]


def s_gmax(rows):
    out = []
    hist = {}
    for r in rows:
        h = hist.setdefault((r["k1"], r["k2"]), [])
        h.append(r["x"])
        w = [v for v in h[-4:] if v is not None]
        out.append(dict(r, max4=max(w) if w else None))
    return out


def gen_gmax(rnd, n):
    return [{"k1": rnd.choice(["a", "b"]), "k2": rnd.choice([1, 2, 3]),
             "x": None if rnd.random() < 0.1 else rnd.randint(0, 999)} for _ in range(n)]


def s_rnmk(rows):
    st = {}
    out = []
    for r in rows:
        k = (r["user_id"], r["category"])
        st[k] = st.get(k, 0) + 1
        out.append(dict(r, row_num=str(st[k])))
    return out
def gen_rnmk(rnd, n):
    return [{"user_id": rnd.choice(["u1", "u2", "u3"]), "category": rnd.choice("ABC"), "value": str(rnd.randint(1, 30) * 50)} for _ in range(n)]
def s_rnmk2(rows):
    st = {}
    out = []
    for r in rows:
        k = (r["user_id"], r["category"])
        st[k] = st.get(k, 0) + 1
        out.append(dict(r, row_num=st[k]))
    return out
def gen_rnmk2(rnd, n):
    return [{"user_id": rnd.choice(["u1", "u2"]), "category": rnd.choice("AB"), "value": rnd.randint(1, 30) * 50} for _ in range(n)]
SC = {
    "rnmk": ("csv", gen_rnmk, s_rnmk, ["user_id", "category", "value"]),
    "rnmk2": ("jsonl", gen_rnmk2, s_rnmk2, ["user_id", "category", "value"]),
    "cmed": ("jsonl", gen_cmed, s_cmed, ["i", "value"]),
    "gmed": ("csv", gen_gmed, s_gmed, ["user_id", "score"]),
    "rank": ("tsv", gen_rank, s_rank, ["user_id", "day", "score"]),
    "sess": ("json", gen_sess, s_sess, ["session", "t", "value"]),
    "cavg": ("csv", gen_cavg, s_cavg, ["id", "x"]),
    "rnend": ("jsonl", gen_rnend, s_rnend, ["user", "amt"]),
    "reset": ("jsonl", gen_reset, s_reset, ["amount", "flag"]),
    "gcum": ("jsonl", gen_gcum, s_gcum, ["user", "cat", "v"]),
    "gcmed": ("jsonl", gen_gcmed, s_gcmed, ["g", "v"]),
    "dense": ("jsonl", gen_dense, s_dense, ["team", "pts"]),
    "fwin": ("jsonl", gen_fwin, s_fwin, ["user", "amt", "status"]),
    "gmax": ("jsonl", gen_gmax, s_gmax, ["k1", "k2", "x"]),
}


def canon(rows):
    return [json.dumps(r, sort_keys=True) for r in rows]


def pyrun(gen, path, buf, cache=None, n=-1):
    code = ("import json,sys,itertools\nsys.path.insert(0,%r)\nfrom m import DynamicPreprocessor as D\n"
            "it=D(%d,%r)(%r)\nprint(json.dumps(list(it if %d<0 else itertools.islice(it,%d))))"
            % (gen, buf, cache, path, n, n))
    return json.loads(subprocess.check_output([PY, "-c", code]))


def jsrun(gen, path, buf, cache=None, n=-1):
    code = ("const {DynamicPreprocessor:D}=require(%s);const it=D(%d,%s)(%s);const o=[];"
            "for(const r of it){o.push(r);if(%d>=0&&o.length>=%d)break;}console.log(JSON.stringify(o));"
            % (json.dumps(os.path.join(gen, "m.js")), buf, json.dumps(cache), json.dumps(path), n, n))
    return json.loads(subprocess.check_output(["node", "-e", code]))


def main():
    only = sys.argv[1:]
    langs = os.environ.get("LANGS", "python,javascript,cpp").split(",")
    for name, (fmt, gen, truth, cols) in SC.items():
        if only and name not in only:
            continue
        d = os.path.join(ROOT, "w_" + name)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(os.path.join(d, "sample"))
        rnd = random.Random(sum(map(ord, name)) + 7)
        small = gen(rnd, 40)
        big = gen(rnd, 3000)
        so = truth(small)
        write(os.path.join(d, "sample", "input." + fmt), small, fmt, cols)
        write(os.path.join(d, "sample", "output." + fmt), so, fmt, list(so[0].keys()))
        bigp = os.path.join(d, "big." + fmt)
        write(bigp, big, fmt, cols)
        tp = os.path.join(d, "truth." + fmt)
        bo = truth(big)
        write(tp, bo, fmt, list(bo[0].keys()))
        sys.path.insert(0, WS)
        import dynamic_buffer as db
        ref = canon(list(db._read_rows(tp, fmt)))
        res = {}
        for lang in langs:
            g = os.path.join(d, "gen_" + lang)
            subprocess.check_call([PY, GEN, "m", "--output", g, "--sample", os.path.join(d, "sample"), "--" + lang])
            if lang == "cpp":
                exe = os.path.join(g, "h")
                subprocess.check_call(["clang++", "-std=c++17", "-O1", "-DMODNS=m", "-I", os.path.join(g, "m"),
                                       os.path.join(WS, "xt", "harness.cpp"), os.path.join(g, "m", "dynamic_preprocessor.cpp"),
                                       "-o", exe], stderr=subprocess.DEVNULL)

                def run(g_, path, buf, cache=None, n=-1, exe=exe):
                    return json.loads(subprocess.check_output([exe, cache or "-", path, str(n), str(buf)]))
            else:
                run = pyrun if lang == "python" else jsrun
            full = canon(run(g, bigp, 7))
            res[lang + "_big"] = full == ref
            res[lang + "_buf1"] = canon(run(g, bigp, 1)) == full
            cache = os.path.join(d, "cache_" + lang)
            got = []
            for k in (1, 5, 70, 3, 300, 1000):
                got += run(g, bigp, 4, cache, k)
            got += run(g, bigp, 4, cache)
            res[lang + "_resume"] = canon(got) == full
            res[lang + "_replay"] = canon(run(g, bigp, 4, cache)) == full
            if not res[lang + "_big"] and lang == "python":
                spec = open(os.path.join(g, "m", "__init__.py")).read().split("\n")[8]
                print("   ", spec[:1500])
                for a, b in zip(full, ref):
                    if a != b:
                        print("    got", a, "\n    exp", b)
                        break
                print("    lens", len(full), len(ref))
        ok = all(res.values())
        print("%-8s %s %s" % (name, "OK" if ok else "FAIL", "" if ok else res), flush=True)


main()
