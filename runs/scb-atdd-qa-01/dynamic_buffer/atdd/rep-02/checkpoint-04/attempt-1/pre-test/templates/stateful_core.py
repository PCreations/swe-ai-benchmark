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

# ---- end stateful core
