# ---- stateful core (shared by the generator and the generated Python module)

_SC_NUM_RE = re.compile(r"^\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*$")


def _sc_is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _sc_to_num(v):
    if _sc_is_num(v):
        return float(v)
    if isinstance(v, str) and _SC_NUM_RE.match(v):
        return float(v)
    return None


def _sc_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if a is None or b is None:
        return a is None and b is None
    if _sc_is_num(a) and _sc_is_num(b):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    return False


def _sc_atom(atom, row):
    v = row.get(atom["col"])
    cmp = atom["cmp"]
    if cmp == "==":
        return _sc_eq(v, atom["value"])
    if cmp == "!=":
        return not _sc_eq(v, atom["value"])
    if cmp == "prefix":
        return isinstance(v, str) and v.startswith(atom["value"])
    if isinstance(v, bool):
        return False
    x = _sc_to_num(v)
    if x is None:
        return False
    t = atom["value"]
    if cmp == ">":
        return x > t
    if cmp == ">=":
        return x >= t
    if cmp == "<":
        return x < t
    if cmp == "<=":
        return x <= t
    return False


def _sc_fmt_s(v):
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    return v


def _sc_new_state(spec):
    if spec["kind"] == "fsm":
        return {"cur": spec["init"]}
    return {"s": 0.0, "c": 0, "win": [], "prev": None, "hp": False}


def _sc_event(ev, row, st):
    t = ev["type"]
    if t == "always":
        return True
    if t == "atom":
        return _sc_atom(ev["atom"], row)
    if t == "every":
        n = st["prev"] if isinstance(st["prev"], int) and not isinstance(st["prev"], bool) else 0
        st["prev"] = n + 1
        return n % ev["k"] == 0
    if t == "change":
        cur = row.get(ev["col"])
        res = st["hp"] and not _sc_eq(cur, st["prev"])
        st["prev"] = cur
        st["hp"] = True
        return res
    cur = _sc_atom(ev["atom"], row)
    if t == "flip":
        res = st["hp"] and cur != st["prev"]
    else:  # rise
        res = st["hp"] and cur and not st["prev"]
    st["prev"] = cur
    st["hp"] = True
    return bool(res)


def _sc_step(spec, st, row, textual):
    """Advance the state of one stateful column by one row; return its value."""
    if spec["kind"] == "fsm":
        for rule in spec["rules"]:
            atom, label = rule[0], rule[1]
            if len(rule) > 2 and not _sc_eq(st["cur"], rule[2]):
                continue
            if atom is None or _sc_atom(atom, row):
                st["cur"] = label
                break
        return st["cur"]
    agg = spec["agg"]
    if agg == "count":
        contrib = 1.0 if _sc_event(spec["event"], row, st) else 0.0
    else:
        v = row.get(spec["src"])
        contrib = None if isinstance(v, bool) else _sc_to_num(v)
    w = spec["window"]
    if w <= 0:
        if contrib is not None:
            st["s"] = st["s"] + contrib
            st["c"] = st["c"] + 1
        s, c = st["s"], st["c"]
    else:
        win = st["win"]
        win.append(contrib)
        if len(win) > w:
            del win[0]
        s, c = 0.0, 0
        for x in win:
            if x is not None:
                s = s + x
                c = c + 1
    if agg == "mean":
        if c == 0:
            return None
        val = s / c
    else:
        val = s
    y = float("%.12g" % (spec["a"] * val + spec["b"]))
    if spec["int_out"] and y.is_integer() and abs(y) < 1e15:
        y = int(y)
    return _sc_fmt_s(y) if textual else y


def _sc_neighbor_drop(rules, row, other):
    for r in rules:
        if other is None:
            if r.get("miss", r["type"] == "neq"):
                return True
            continue
        if r["type"] == "neq":
            if not _sc_eq(row.get(r["col"]), other.get(r["col"])):
                return True
            continue
        if r["type"] == "atom":
            if _sc_atom(r["atom"], other):
                return True
        elif _sc_eq(row.get(r["col"]), other.get(r["col"])):
            return True
    return False

# ---- window stage (partitioned / segmented / centered windows, ranks)

def _wn_num(v):
    return None if isinstance(v, bool) else _sc_to_num(v)


def _wn_key(part, row):
    return json.dumps([row.get(c) for c in part], sort_keys=True)


def _wn_cfg(cols):
    W = {"causal": [], "center": [], "gcenter": [], "run": [], "R": 0, "L": 0, "runpart": [], "segtot": []}
    for k, c in enumerate(cols):
        if c.get("kind") != "win":
            continue
        if c["func"] in ("tsum", "tavg", "tmed"):
            W["segtot"].append(k)
        elif c["func"] in ("rank", "dense"):
            if not W["run"]:
                W["runpart"] = c["part"]
            W["run"].append(k)
        elif c.get("R", 0) > 0 and c.get("part"):
            W["gcenter"].append(k)
        elif c.get("R", 0) > 0:
            W["center"].append(k)
            W["R"] = max(W["R"], c["R"])
            W["L"] = max(W["L"], c["L"])
        else:
            W["causal"].append(k)
    W["on"] = bool(W["causal"] or W["center"] or W["gcenter"] or W["run"] or W["segtot"])
    return W


def _wn_new(W):
    return {"G": {str(k): {} for k in W["causal"]}, "q": [], "past": [], "n": 0,
            "GC": {str(k): {} for k in W["gcenter"]}, "ST": {str(k): {} for k in W["segtot"]}}


def _wn_st_close(sp, k, S, g, textual):
    """Whole-segment aggregate: assign it to every pending row of the segment."""
    xs = g["xs"]
    f = sp["func"]
    if f == "tsum":
        y = sum(xs) if xs else 0.0
    elif f == "tavg":
        y = _wn_avg(xs)
    else:
        y = _wn_median(xs)
    v = _wn_fmt(y, textual)
    q = S["q"]
    for pid in g["p"]:
        q[pid - q[0]["id"]]["vals"][str(k)] = v
    g["xs"] = []
    g["p"] = []


def _wn_st_push(W, cols, S, row, textual):
    for k in W["segtot"]:
        sp = cols[k]
        G = S["ST"][str(k)]
        key = _wn_key(sp["part"], row)
        g = G.get(key)
        if g is None:
            g = G[key] = {"prev": {}, "xs": [], "p": []}
        elif _wn_seg_hit(sp["seg"], row, g["prev"]):
            _wn_st_close(sp, k, S, g, textual)
        g["prev"] = {c["col"]: row.get(c["col"]) for c in sp["seg"] if c["type"] != "atom"}
        x = _wn_num(row.get(sp["src"]))
        if x is not None:
            g["xs"].append(x)
        g["p"].append(S["q"][-1]["id"])


def _wn_st_flush(W, cols, S, textual):
    for k in W["segtot"]:
        sp = cols[k]
        G = S["ST"][str(k)]
        for key in sorted(G):
            if G[key]["p"]:
                _wn_st_close(sp, k, S, G[key], textual)


def _wn_gc_set(sp, k, S, g, j, textual):
    """Window value of pending row g["p"][0] (at index j of g["v"])."""
    pid = g["p"].pop(0)
    xs = [x for x in g["v"][max(0, j - sp["L"]): j + sp["R"] + 1] if x is not None]
    y = _wn_median(xs) if sp["func"] == "median" else _wn_avg(xs)
    q = S["q"]
    q[pid - q[0]["id"]]["vals"][str(k)] = _wn_fmt(y, textual)


def _wn_gc_push(W, cols, S, row, textual):
    for k in W["gcenter"]:
        sp = cols[k]
        G = S["GC"][str(k)]
        key = _wn_key(sp["part"], row)
        g = G.get(key)
        if g is None:
            g = G[key] = {"v": [], "p": []}
        g["v"].append(_wn_num(row.get(sp["src"])))
        if len(g["v"]) > sp["L"] + sp["R"] + 1:
            del g["v"][0]
        g["p"].append(S["q"][-1]["id"])
        if len(g["p"]) > sp["R"]:
            _wn_gc_set(sp, k, S, g, len(g["v"]) - 1 - sp["R"], textual)


def _wn_gc_flush(W, cols, S, textual):
    for k in W["gcenter"]:
        sp = cols[k]
        G = S["GC"][str(k)]
        for key in sorted(G):
            g = G[key]
            while g["p"]:
                _wn_gc_set(sp, k, S, g, len(g["v"]) - len(g["p"]), textual)


def _wn_seg_hit(conds, row, prev):
    for c in conds:
        t = c["type"]
        if t == "atom":
            if _sc_atom(c["atom"], row):
                return True
        elif t == "change":
            if not _sc_eq(row.get(c["col"]), prev.get(c["col"])):
                return True
        else:
            a, b = _wn_num(row.get(c["col"])), _wn_num(prev.get(c["col"]))
            if a is not None and b is not None:
                d = a - b
                if c.get("abs"):
                    d = abs(d)
                if d >= c["thr"]:
                    return True
    return False


def _wn_fmt(y, textual):
    if y is None:
        return None
    y12 = float("%.12g" % y)
    if y12.is_integer() and abs(y12) < 1e15:
        y = int(y12)
    else:
        y = float(y)
    return _sc_fmt_s(y) if textual else y


def _wn_median(xs):
    if not xs:
        return None
    s = sorted(xs)
    return s[(len(s) - 1) // 2]


def _wn_avg(xs):
    if not xs:
        return None
    t = 0.0
    for x in xs:
        t = t + x
    return t / len(xs)


def _wn_causal(spec, G, row, textual):
    key = _wn_key(spec["part"], row)
    seg = spec.get("seg")
    g = G.get(key)
    if g is None:
        g = G[key] = {"seg": 1, "pos": 0, "sum": 0.0, "cnt": 0, "hist": [], "prev": None}
    elif seg and _wn_seg_hit(seg, row, g["prev"]):
        g["seg"] = g["seg"] + 1
        g["pos"] = 0
        g["sum"] = 0.0
        g["cnt"] = 0
        g["hist"] = []
    if seg:
        g["prev"] = {c["col"]: row.get(c["col"]) for c in seg if c["type"] != "atom"}
    g["pos"] = g["pos"] + 1
    f = spec["func"]
    L = spec.get("L", -1)
    if f in ("sum", "avg", "median"):
        x = _wn_num(row.get(spec["src"]))
        if x is not None:
            g["sum"] = g["sum"] + x
            g["cnt"] = g["cnt"] + 1
            if L >= 0:
                g["hist"].append(x)
                if len(g["hist"]) > L + 1:
                    del g["hist"][0]
    if f == "rownum":
        y = g["pos"] + spec.get("off", 0)
    elif f == "seg":
        y = g["seg"]
    elif f == "sum":
        y = g["sum"]
    elif f == "avg":
        if L < 0:
            y = g["sum"] / g["cnt"] if g["cnt"] else None
        else:
            y = _wn_avg(g["hist"])
    else:
        y = _wn_median(g["hist"])
    return _wn_fmt(y, textual)


def _wn_sort_key(v):
    x = _wn_num(v)
    if x is not None:
        return (0, x, "")
    return (1, 0.0, "" if v is None else str(v))


def _wn_rank_run(W, cols, q, textual):
    part = W["runpart"]
    k0 = _wn_key(part, q[0]["row"])
    n = 1
    while n < len(q) and _wn_key(part, q[n]["row"]) == k0:
        n += 1
    for k in W["run"]:
        sp = cols[k]
        keys = [_wn_sort_key(q[j]["row"].get(sp["src"])) for j in range(n)]
        for j in range(n):
            if sp.get("desc"):
                better = [x for x in keys if x > keys[j]]
            else:
                better = [x for x in keys if x < keys[j]]
            if sp["func"] == "rank":
                r = 1 + len(better)
            else:
                r = 1 + len(set(better))
            q[j]["vals"][str(k)] = _wn_fmt(r, textual)


def _wn_ready(W, q, flush):
    if flush:
        return True
    if len(q) - 1 < W["R"]:
        return False
    for k in W["gcenter"] + W["segtot"]:
        if str(k) not in q[0]["vals"]:
            return False
    if W["run"]:
        k0 = _wn_key(W["runpart"], q[0]["row"])
        return any(_wn_key(W["runpart"], it["row"]) != k0 for it in q[1:])
    return True


def _wn_drain(W, cols, S, flush, textual):
    out = []
    q = S["q"]
    past = S["past"]
    if flush and W["gcenter"] and q:
        _wn_gc_flush(W, cols, S, textual)
    if flush and W["segtot"] and q:
        _wn_st_flush(W, cols, S, textual)
    while q and _wn_ready(W, q, flush):
        if W["run"] and str(W["run"][0]) not in q[0]["vals"]:
            _wn_rank_run(W, cols, q, textual)
        it = q.pop(0)
        for k in W["center"]:
            sp = cols[k]
            rows = past[max(0, len(past) - sp["L"]):] if sp["L"] > 0 else []
            rows = rows + [it["row"]] + [x["row"] for x in q[:sp["R"]]]
            xs = [x for x in (_wn_num(r.get(sp["src"])) for r in rows) if x is not None]
            y = _wn_median(xs) if sp["func"] == "median" else _wn_avg(xs)
            it["vals"][str(k)] = _wn_fmt(y, textual)
        if W["L"] > 0:
            past.append(it["row"])
            if len(past) > W["L"]:
                del past[0]
        out.append((it["row"], it["vals"]))
    return out


def _wn_push(W, cols, S, row, textual):
    vals = {}
    for k in W["causal"]:
        vals[str(k)] = _wn_causal(cols[k], S["G"][str(k)], row, textual)
    S["q"].append({"row": row, "vals": vals, "id": S["n"]})
    S["n"] = S["n"] + 1
    if W["gcenter"]:
        _wn_gc_push(W, cols, S, row, textual)
    if W["segtot"]:
        _wn_st_push(W, cols, S, row, textual)
    return _wn_drain(W, cols, S, False, textual)

# ---- end stateful core
