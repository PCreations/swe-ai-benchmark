"""Profit-finding endpoints: volumes ingest, reprocess, haul, trade."""
import math
from collections import deque
from datetime import date

import numpy as np

import market_tools as mt
from market_tools import (ApiError, O_BUY, O_ISSUED, O_LOC, O_PRICE, O_SYS,
                          O_TYPE, O_VOL, MARKETS, read_gz_csv, parse_int)

VOLUME_COLUMNS = ["date", "region_id", "type_id", "average", "highest",
                  "lowest", "count", "volume"]
DEFAULT_TAX = 0.04


# --------------------------------------------------------------------------
# Price tick helpers (4 significant digits)
# --------------------------------------------------------------------------
def tick(p):
    if p >= 1:
        e = len(str(int(p))) - 4
    else:
        e = -4
    return max(10.0 ** e, 0.01)


def _q(v, t):
    return round(round(v / t) * t, 2)


def undercut(p):
    """Undercut p by one step in its 4th significant digit (12,000 -> 11,990)."""
    return max(round(p - tick(p), 2), 0.01)


def overbid(p):
    """Outbid p by one step in its 4th significant digit (12,000 -> 12,010)."""
    return round(p + tick(p), 2)


# --------------------------------------------------------------------------
# Volumes / history
# --------------------------------------------------------------------------
def ingest_volumes(state, body):
    rows = read_gz_csv(body, VOLUME_COLUMNS)
    hist = {}
    dates = set()
    for lineno, r in rows:
        try:
            d = date.fromisoformat(r["date"].strip()[:10])
            rid = parse_int(r["region_id"])
            tid = parse_int(r["type_id"])
            avg = float(r["average"])
            float(r["highest"]); float(r["lowest"])
            parse_int(r["count"])
            vol = float(r["volume"])
        except (ValueError, TypeError) as e:
            raise ApiError(400, "INVALID_FORMAT",
                           "Invalid value on row %d: %s" % (lineno, e))
        hist.setdefault((rid, tid), {})[d] = (avg, vol)
        dates.add(d)
    with state.lock:
        state.history = hist
        state.hist_dates = dates
    return len(rows)


def history_days(state):
    if not state.hist_dates:
        return 0
    return (max(state.hist_dates) - min(state.hist_dates)).days + 1


def daily_stats(state, rid, tid):
    """(avg daily units, avg daily isk value) with missing days zero-filled."""
    n = history_days(state)
    if n <= 0:
        return 0.0, 0.0
    h = state.history.get((rid, tid))
    if h:
        rows = list(h.values())
    else:
        # No history for the hub's region: fall back to any region's history
        # for this type.
        rows = []
        for (r, t), hh in state.history.items():
            if t == tid:
                rows.extend(hh.values())
    if not rows:
        return 0.0, 0.0
    vol = sum(v for _, v in rows)
    val = sum(a * v for a, v in rows)
    return vol / n, val / n


# --------------------------------------------------------------------------
# Common helpers
# --------------------------------------------------------------------------
def _num(v, name, default, lo=None, hi=None, integer=False):
    if v is None:
        return default
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            raise ApiError(400, "INVALID_FORMAT", "%s must be a number" % name)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v):
        raise ApiError(400, "INVALID_FORMAT", "%s must be a number" % name)
    if integer:
        if float(v) != int(v):
            raise ApiError(400, "INVALID_FORMAT", "%s must be an integer" % name)
        v = int(v)
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ApiError(400, "INVALID_FORMAT", "%s out of range" % name)
    return v


def _hub(v):
    if v is None:
        return "jita"
    if not isinstance(v, str):
        raise ApiError(400, "INVALID_FORMAT", "Invalid hub: %r" % (v,))
    k = v.strip().lower()
    if k in MARKETS:
        return k
    for key, name in MARKETS.items():
        if name.lower() == k:
            return key
    raise ApiError(400, "INVALID_FORMAT", "Invalid hub: %r" % (v,))


def _cfg(api_key):
    if api_key is None:
        return None
    cfg = mt.get_key(api_key.strip())
    if cfg is None:
        raise ApiError(401, "BAD_API_KEY", "Invalid API key")
    return cfg


def _tax(raw, cfg):
    if cfg is not None and cfg.get("sales_tax") is not None:
        raw = cfg["sales_tax"]
    t = _num(raw, "sales_tax", DEFAULT_TAX, lo=0)
    if t > 1:
        t = t / 100.0
    return float(t)


def hub_info(state, key):
    loc = state.hub_location(MARKETS[key], key)
    st = state.sde.stations.get(loc)
    if st is not None:
        return loc, st[1], st[2]
    for o in state.all_orders():
        if o[O_LOC] == loc:
            sysinfo = state.sde.systems.get(o[O_SYS])
            return loc, o[O_SYS], sysinfo[1] if sysinfo else None
    return loc, None, None


def covering_buy_orders(state, loc, sysid, rid):
    """Buy orders that can be filled by selling at station `loc`: those placed
    in the station itself plus remote orders whose range reaches it."""
    sde = state.sde
    dist = None
    out = []
    for o in state.all_orders():
        if not o[O_BUY] or o[O_VOL] <= 0:
            continue
        if o[O_LOC] == loc:
            out.append(o)
            continue
        if sysid is None:
            continue
        rng = o[mt.O_RANGE] if len(o) > mt.O_RANGE else "station"
        if rng == "station":
            continue
        if rng == "solarsystem":
            if o[O_SYS] == sysid:
                out.append(o)
            continue
        if state.region_of_order(o) != rid:
            continue
        if rng == "region":
            out.append(o)
            continue
        try:
            n = int(float(rng))
        except ValueError:
            continue
        if dist is None:
            dist = systems_within(sde, sysid, 40)
        d = dist.get(o[O_SYS])
        if d is not None and d <= n:
            out.append(o)
    return out


def age_minutes(state, o):
    if state.effective_ts is None:
        return None
    return (state.effective_ts - o[O_ISSUED]).total_seconds() / 60.0


def competition(state, orders, window):
    n = 0
    for o in orders:
        a = age_minutes(state, o)
        if a is not None and 0 <= a <= window:
            n += 1
    return n


def _name(state, tid):
    nm = state.sde.types.get(tid)
    return nm if nm and nm.strip() else None


def _bool(v, name, default):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    try:
        return mt.parse_bool(v)
    except ValueError:
        raise ApiError(400, "INVALID_FORMAT", "%s must be a boolean" % name)


# --------------------------------------------------------------------------
# POST /v1/profit/reprocess
# --------------------------------------------------------------------------
def profit_reprocess(state, body, api_key):
    sde = state.sde
    cfg = _cfg(api_key)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
    k = _num(body.get("k"), "k", 5, lo=0, integer=True)
    hub = _hub(body.get("hub"))
    sort_by = body.get("sort_by", "profit") or "profit"
    if not isinstance(sort_by, str) or sort_by.lower() not in ("roi", "profit"):
        raise ApiError(400, "INVALID_FORMAT", "sort_by must be 'roi' or 'profit'")
    sort_by = sort_by.lower()
    tax = _tax(body.get("sales_tax"), cfg)
    eff = float(_num(body.get("scrap_efficiency"), "scrap_efficiency",
                     mt.DEFAULT_EFF["scrap"], lo=0))
    if eff > 1:
        eff /= 100.0
    if cfg is not None:
        eff = mt.scrap_yield(cfg)

    loc, sysid, rid = hub_info(state, hub)
    sells_by, buys_by = {}, {}
    for o in state.all_orders():
        if o[O_LOC] != loc or o[O_VOL] <= 0 or o[O_BUY]:
            continue
        sells_by.setdefault(o[O_TYPE], []).append(o)
    for o in covering_buy_orders(state, loc, sysid, rid):
        buys_by.setdefault(o[O_TYPE], []).append(o)

    # Material buy books: mid -> list of [price, remaining volume], best first.
    # Remaining volumes are shared (and consumed) across all selected items.
    mbooks = {}

    def book(mid):
        if mid not in mbooks:
            lst = sorted(buys_by.get(mid, []), key=lambda o: (-o[O_PRICE], o[0]))
            mbooks[mid] = [[o[O_PRICE], float(o[O_VOL])] for o in lst]
        return mbooks[mid]

    def book_arrays(mid):
        lst = [x for x in book(mid) if x[1] > 0]
        if not lst:
            return None
        v = np.cumsum([0.0] + [x[1] for x in lst])
        c = np.cumsum([0.0] + [x[1] * x[0] for x in lst])
        return v, c, lst[0][0]

    def consume(mid, qty):
        for x in book(mid):
            if qty <= 0:
                break
            t = min(x[1], qty)
            x[1] -= t
            qty -= t

    rp = mt.Reprocessor(sde)
    cands = []
    for tid, sells in sells_by.items():
        name = _name(state, tid)
        mats = sde.materials.get(tid)
        if name is None or not mats or rp.category(tid) != "scrap":
            continue
        portion = sde.type_info.get(tid, (None, 0, 1))[2] or 1
        sells = sorted(sells, key=lambda o: (o[O_PRICE], o[0]))
        mq = {}
        for m, q in mats:
            mq[m] = mq.get(m, 0) + q
        cands.append((tid, name, portion, sells, mq))

    def evaluate(cand):
        tid, name, portion, sells, mq = cand
        total_units = sum(o[O_VOL] for o in sells)
        nmax = total_units // portion
        if nmax <= 0:
            return None
        mats_b = [(m, q, book_arrays(m)) for m, q in mq.items()]
        best_rev = sum(q * eff * b[2] for m, q, b in mats_b if b is not None)
        if best_rev * (1 - tax) <= portion * sells[0][O_PRICE] * (1 + tax):
            return None
        lim = 0
        for m, q, b in mats_b:
            if b is not None and q * eff > 0:
                lim = max(lim, int(math.ceil(b[0][-1] / (q * eff))) + 1)
        nmax = min(nmax, lim, 2_000_000)
        if nmax <= 0:
            return None
        N = np.arange(0, nmax + 1, dtype=np.float64)
        sv = np.cumsum([0.0] + [float(o[O_VOL]) for o in sells])
        sc = np.cumsum([0.0] + [o[O_VOL] * o[O_PRICE] for o in sells])
        cost = np.interp(N * portion, sv, sc)
        val = np.zeros_like(N)
        for m, q, b in mats_b:
            if b is None:
                continue
            Q = np.floor(N * q * eff + 1e-9)
            val += np.interp(np.minimum(Q, b[0][-1]), b[0], b[1])
        prof = val * (1 - tax) - cost * (1 + tax)
        i = int(np.argmax(prof))
        if i <= 0 or prof[i] <= 1e-9:
            return None
        units = i * portion
        idx = int(np.searchsorted(sv, units, side="left"))
        max_price = sells[max(idx - 1, 0)][O_PRICE]
        c, v, p = float(cost[i]), float(val[i]), float(prof[i])
        sold = {}
        for m, q, b in mats_b:
            if b is not None:
                sold[m] = min(math.floor(i * q * eff + 1e-9), b[0][-1])
        return {
            "item": name, "quantity": int(units), "cost": round(c, 2),
            "value": round(v, 2), "profit": round(p, 2),
            "roi": round(p / c * 100.0, 2) if c > 0 else 0.0,
            "max_price": round(max_price, 2),
            "_c": c, "_v": v, "_p": p, "_sold": sold,
        }

    def skey(r):
        if sort_by == "roi":
            return (-(r["_p"] / r["_c"] if r["_c"] > 0 else 0), r["item"])
        return (-r["_p"], r["item"])

    # Rank items on the untouched books, then allocate the shared material
    # buy-order volume greedily in rank order (re-evaluating each item on the
    # remaining volume) until k profitable items are selected.
    ranked = []
    for cand in cands:
        r = evaluate(cand)
        if r is not None:
            ranked.append((skey(r), cand))
    ranked.sort(key=lambda x: x[0])
    results = []
    for _, cand in ranked:
        if len(results) >= k:
            break
        r = evaluate(cand)
        if r is None:
            continue
        for m, qty in r["_sold"].items():
            consume(m, qty)
        results.append(r)
    results.sort(key=skey)
    out = {
        "cost": float(round(sum(r["_c"] for r in results), 2)),
        "revenue": float(round(sum(r["_v"] for r in results), 2)),
        "profit": float(round(sum(r["_p"] for r in results), 2)),
        "items": [],
    }
    for r in results:
        for x in ("_c", "_v", "_p", "_sold"):
            r.pop(x)
        out["items"].append(r)
    return out


# --------------------------------------------------------------------------
# GET /v1/profit/haul
# --------------------------------------------------------------------------
def _price_out(v):
    return float(round(v, 2))


def _p(params, name):
    v = params.get(name)
    return v[-1] if v else None


def systems_within(sde, start, max_jumps):
    dist = {start: 0}
    dq = deque([start])
    while dq:
        s = dq.popleft()
        if dist[s] >= max_jumps:
            continue
        for n in sde.jumps.get(s, ()):
            if n not in dist:
                dist[n] = dist[s] + 1
                dq.append(n)
    return dist


def profit_haul(state, params, api_key):
    sde = state.sde
    cfg = _cfg(api_key)
    hub = _hub(_p(params, "hub"))
    capacity = _num(_p(params, "capacity"), "capacity", math.inf, lo=0)
    shipping = _num(_p(params, "shipping"), "shipping", 350.0, lo=0)
    max_jumps = _num(_p(params, "max_jumps"), "max_jumps", 5, lo=0, integer=True)
    margin = _num(_p(params, "margin"), "margin", 20.0)
    include_hubs = _bool(_p(params, "include_hubs"), "include_hubs", False)
    daily_value = _num(_p(params, "daily_value"), "daily_value", 1e9, lo=0)
    optimize = (_p(params, "optimize") or "profit").strip().lower()
    if optimize not in ("m3", "roi", "profit"):
        raise ApiError(400, "INVALID_FORMAT", "optimize must be m3, roi or profit")
    tax = _tax(_p(params, "sales_tax"), cfg)

    loc, sysid, rid = hub_info(state, hub)
    reach = systems_within(sde, sysid, max_jumps) if sysid is not None else {}
    other_hubs = {state.hub_location(MARKETS[k], k) for k in MARKETS if k != hub}

    hub_sells, hub_buys, src = {}, {}, {}
    for o in state.all_orders():
        if o[O_LOC] == loc:
            if not o[O_BUY]:
                hub_sells.setdefault(o[O_TYPE], []).append(o)
            continue
        if o[O_BUY] or o[O_VOL] <= 0 or o[O_SYS] not in reach:
            continue
        if not include_hubs and o[O_LOC] in other_hubs:
            continue
        src.setdefault(o[O_TYPE], []).append(o)
    for o in covering_buy_orders(state, loc, sysid, rid):
        hub_buys.setdefault(o[O_TYPE], []).append(o)

    lots = []
    sale_price = {}
    for tid, lst in src.items():
        name = _name(state, tid)
        if name is None:
            continue
        hs = [o[O_PRICE] for o in hub_sells.get(tid, []) if o[O_VOL] > 0]
        hb = [o[O_PRICE] for o in hub_buys.get(tid, []) if o[O_VOL] > 0]
        cands = []
        if hs:
            cands.append(undercut(min(hs)))
        if hb:
            cands.append(max(hb))
        if not cands:
            continue
        sp = max(cands)
        _, dval = daily_stats(state, rid, tid)
        if dval < daily_value:
            continue
        uv = mt.item_volume(sde, tid)
        for o in lst:
            p = o[O_PRICE]
            if p <= 0:
                continue
            net = sp * (1 - tax) - p * (1 + tax)
            if net / p * 100.0 < margin:
                continue
            up = net - uv * shipping
            if up <= 0:
                continue
            if optimize == "profit":
                metric = up
            elif optimize == "roi":
                metric = up / (p * (1 + tax) + uv * shipping)
            else:
                metric = up / uv if uv > 0 else math.inf
            lots.append((-metric, name, p, o, tid, uv, up))
            sale_price[tid] = sp
    lots.sort(key=lambda x: (x[0], x[1], x[2], x[3][0]))

    remaining = capacity
    purchases = {}
    sales = {}
    cost = revenue = vol_total = 0.0
    for _, name, p, o, tid, uv, up in lots:
        q = o[O_VOL]
        if uv > 0:
            if remaining == math.inf:
                pass
            else:
                q = min(q, int(math.floor(remaining / uv + 1e-9)))
        if q <= 0:
            continue
        remaining -= q * uv
        st = state.station_name(o[O_LOC])
        pl = purchases.setdefault(st, {})
        e = pl.setdefault(name, [0, 0.0])
        e[0] += q
        e[1] += q * p
        s = sales.setdefault(name, {"tid": tid, "q": 0})
        s["q"] += q
        cost += q * p
        vol_total += q * uv

    out_p = {}
    for st in sorted(purchases):
        out_p[st] = [{"item": n, "quantity": int(q), "total": round(t, 2)}
                     for n, (q, t) in sorted(purchases[st].items())]
    out_s = {}
    for name in sorted(sales):
        tid, q = sales[name]["tid"], sales[name]["q"]
        sp = sale_price[tid]
        rev = sp * q
        revenue += rev
        comp_orders = hub_sells.get(tid, [])
        out_s[name] = {
            "sell_price": _price_out(sp),
            "total": int(q),
            "volume": round(q * mt.item_volume(sde, tid), 2),
            "revenue": round(rev, 2),
            "competition": {
                "5_minutes": competition(state, comp_orders, 5),
                "1_hour": competition(state, comp_orders, 60),
                "1_day": competition(state, comp_orders, 1440),
            },
        }
    profit = revenue * (1 - tax) - cost * (1 + tax) - vol_total * shipping
    return {
        "cost": round(cost, 2),
        "revenue": round(revenue, 2),
        "profit": round(profit, 2),
        "purchases": out_p,
        "sales": out_s,
    }


# --------------------------------------------------------------------------
# POST /v1/profit/trade
# --------------------------------------------------------------------------
def profit_trade(state, body, api_key):
    cfg = _cfg(api_key)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
    hub = _hub(body.get("hub"))
    margin = _num(body.get("margin"), "margin", 20.0)
    sorting = body.get("sorting_by", body.get("sort_by")) or "ppu"
    if not isinstance(sorting, str) or sorting.lower() not in ("ppu", "margin", "daily"):
        raise ApiError(400, "INVALID_FORMAT", "sorting_by must be ppu, margin or daily")
    sorting = sorting.lower()
    k = _num(body.get("k"), "k", 5, lo=0, integer=True)
    daily_traded = _num(body.get("daily_traded"), "daily_traded", 100e6, lo=0)
    daily_volume = _num(body.get("daily_volume"), "daily_volume", 5, lo=0)
    window = _num(body.get("competition_window"), "competition_window", 1440, lo=0)
    max_bc = _num(body.get("buy_competition"), "buy_competition", 3, lo=0)
    max_sc = _num(body.get("sell_competition"), "sell_competition", 3, lo=0)
    tax = _tax(body.get("sales_tax"), cfg)

    loc, sysid, rid = hub_info(state, hub)
    buys, sells, cover = {}, {}, {}
    for o in state.all_orders():
        if o[O_LOC] != loc:
            continue
        (buys if o[O_BUY] else sells).setdefault(o[O_TYPE], []).append(o)
    for o in covering_buy_orders(state, loc, sysid, rid):
        cover.setdefault(o[O_TYPE], []).append(o)

    rows = []
    for tid in set(cover) & set(sells):
        name = _name(state, tid)
        if name is None:
            continue
        bl = cover[tid]
        sl = [o for o in sells[tid] if o[O_VOL] > 0]
        if not bl or not sl:
            continue
        bp = overbid(max(o[O_PRICE] for o in bl))
        sp = undercut(min(o[O_PRICE] for o in sl))
        if bp <= 0:
            continue
        ppu = sp - bp
        m = ppu / bp * 100.0
        if ppu <= 0 or m < margin:
            continue
        vol, val = daily_stats(state, rid, tid)
        if val < daily_traded or vol < daily_volume:
            continue
        bc = competition(state, buys.get(tid, []), window)
        sc = competition(state, sells[tid], window)
        if bc > max_bc or sc > max_sc:
            continue
        dp = vol * 0.10 * ppu * (1 - tax)
        rows.append((name, {
            "margin": round(m, 2), "value": round(val, 2), "volume": round(vol, 2),
            "ppu": round(ppu, 2), "buy_competition": float(bc),
            "sell_competition": float(sc),
            "buy_price": round(bp, 2), "sell_price": round(sp, 2),
            "daily_profit": round(dp, 2),
        }, {"ppu": ppu, "margin": m, "daily": dp}[sorting]))
    rows.sort(key=lambda r: (-r[2], r[0]))
    return {name: d for name, d, _ in rows[:k]}
