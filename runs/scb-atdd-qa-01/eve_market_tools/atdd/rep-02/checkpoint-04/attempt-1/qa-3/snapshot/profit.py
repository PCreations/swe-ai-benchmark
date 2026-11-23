"""Profit finding: volume history, reprocess / haul / trade opportunities."""
import math
from collections import deque
from datetime import date, timedelta

HISTORY_DAYS = 30
COMPETITION_BUCKETS = (("5_minutes", 5), ("1_hour", 60), ("1_day", 1440))


class ProfitError(Exception):
    def __init__(self, details):
        super().__init__(details)
        self.details = details


# ------------------------------------------------------------- price steps
def _clean(v):
    return round(v, 2)


def _int_digits(price):
    return len(str(int(price))) if price >= 1 else 1


def undercut(price):
    """Move one unit of the 4th digit (from the left) below `price`.

    12,000 -> 11,990; 12,345.6 -> 12,335.6 (no snapping to a grid). Below
    1,000 ISK the 4th digit would be a decimal; there the order undercuts by
    whole ISK (the largest whole price strictly below `price`).
    """
    d = _int_digits(price)
    if d < 4:
        v = int(math.ceil(price - 1e-9)) - 1
        return v if v >= 1 else _clean(max(price - 0.01, 0.01))
    return _clean(price - 10 ** (d - 4))


def outbid(price):
    """Move one unit of the 4th digit (from the left) above `price`."""
    d = _int_digits(price)
    if d < 4:
        return int(math.floor(price + 1e-9)) + 1
    return _clean(price + 10 ** (d - 4))


def tax_rate(v, default=0.04):
    if v is None:
        return default
    v = float(v)
    if v > 1:  # given as a percentage
        v /= 100.0
    if v < 0:
        raise ProfitError("sales_tax must be non-negative")
    return v


# ---------------------------------------------------------------- history
def parse_history_rows(rows):
    out = []
    for i, r in enumerate(rows, start=2):
        try:
            d = date.fromisoformat((r.get("date") or "").strip()[:10])
            region = int(float(r["region_id"]))
            tid = int(float(r["type_id"]))
            avg = float(r.get("average") or 0)
            vol = float(r.get("volume") or 0)
        except (ValueError, TypeError, KeyError) as e:
            raise ProfitError("line %d: invalid history row (%s)" % (i, e))
        out.append((region, tid, d, avg, vol))
    return out


class History:
    def __init__(self):
        self.rows = {}  # (region, type) -> {date: (avg, volume)}
        self.last_date = None

    def add(self, parsed):
        for region, tid, d, avg, vol in parsed:
            self.rows.setdefault((region, tid), {})[d] = (avg, vol)
            if self.last_date is None or d > self.last_date:
                self.last_date = d

    def daily(self, region, tid):
        """(avg daily units, avg daily ISK value) over the last 30 days (0-filled)."""
        days = self.rows.get((region, tid))
        if days is None:
            # Fall back to every region's history for this type.
            merged = {}
            for (r, t), dd in self.rows.items():
                if t == tid:
                    for d, (a, v) in dd.items():
                        pa, pv = merged.get(d, (0.0, 0.0))
                        merged[d] = (a, pv + v) if v else (pa, pv)
            days = merged
        if not days or self.last_date is None:
            return 0.0, 0.0
        start = self.last_date - timedelta(days=HISTORY_DAYS - 1)
        units = value = 0.0
        for d, (avg, vol) in days.items():
            if start <= d <= self.last_date:
                units += vol
                value += vol * avg
        return units / HISTORY_DAYS, value / HISTORY_DAYS


# ------------------------------------------------------------ competition
def age_minutes(eff, o):
    return (eff - o["issued"]).total_seconds() / 60.0


def competition(orders, eff, window):
    if eff is None:
        return len(orders)
    return sum(1 for o in orders if age_minutes(eff, o) <= window)


# ------------------------------------------------------------------- jumps
def jump_distances(adjacency, start, limit):
    dist = {start: 0}
    q = deque([start])
    while q:
        s = q.popleft()
        if dist[s] >= limit:
            continue
        for n in adjacency.get(s, ()):
            if n not in dist:
                dist[n] = dist[s] + 1
                q.append(n)
    return dist


def _sort_key(metric, name):
    return (-metric, name)


# --------------------------------------------------------------- reprocess
def best_reprocess(hub_orders, data, names, scrap_mult, tax, k, sort_by):
    sells, buys = {}, {}
    for o in hub_orders:
        (buys if o["is_buy_order"] else sells).setdefault(o["type_id"], []).append(o)
    results = []
    for tid, sos in sells.items():
        name = names.get(tid)
        mats = data.materials.get(tid)
        if not name or not mats or data.kind.get(tid, "scrap") != "scrap":
            continue
        portion = data.portion.get(tid, 1)
        per = [(mid, mq * scrap_mult) for mid, mq in mats if mq * scrap_mult > 0]
        if not per:
            continue
        # Per material: remaining buy book, best price first.
        book = {mid: [[b["price"], float(b["volume_remain"])]
                      for b in sorted(buys.get(mid, []), key=lambda b: -b["price"])]
                for mid, _ in per}
        qty = 0
        cost = value = 0.0
        max_price = None
        stop = False
        for so in sorted(sos, key=lambda o: (o["price"], o["order_id"])):
            avail = so["volume_remain"] // portion
            while avail > 0 and not stop:
                # Marginal value of one portion at the current book level and
                # how many portions keep that level.
                unit_val = 0.0
                n_level = avail
                for mid, q in per:
                    lv = book[mid]
                    if lv:
                        unit_val += q * lv[0][0]
                        n_level = min(n_level, int(lv[0][1] // q))
                n = max(1, min(avail, n_level))
                if n == 1 and n_level < 1:
                    # Walk the books for a single portion.
                    unit_val = 0.0
                    for mid, q in per:
                        need, lv, i = q, book[mid], 0
                        while need > 1e-12 and i < len(lv):
                            take = min(need, lv[i][1])
                            unit_val += take * lv[i][0]
                            need -= take
                            i += 1
                buy_cost = so["price"] * portion
                if unit_val * (1 - tax) <= buy_cost * (1 + tax):
                    stop = True
                    break
                # consume
                for mid, q in per:
                    need, lv = q * n, book[mid]
                    while need > 1e-12 and lv:
                        take = min(need, lv[0][1])
                        lv[0][1] -= take
                        need -= take
                        if lv[0][1] <= 1e-12:
                            lv.pop(0)
                qty += n * portion
                cost += n * buy_cost
                value += n * unit_val
                max_price = so["price"]
                avail -= n
            if stop:
                break
        if qty <= 0:
            continue
        profit = value * (1 - tax) - cost * (1 + tax)
        results.append({
            "item": name, "quantity": qty, "cost": round(cost, 2),
            "value": round(value, 2), "profit": round(profit, 2),
            "roi": round(profit / cost * 100, 2) if cost else 0.0,
            "max_price": max_price,
        })
    key = "roi" if sort_by == "roi" else "profit"
    results.sort(key=lambda r: _sort_key(r[key], r["item"]))
    results = results[:k]
    cost = sum(r["cost"] for r in results)
    revenue = sum(r["value"] for r in results)
    return {
        "cost": round(cost, 2),
        "revenue": round(revenue, 2),
        "profit": round(revenue * (1 - tax) - cost * (1 + tax), 2),
        "items": results,
    }


# -------------------------------------------------------------------- haul
def best_haul(ctx, p):
    """ctx: dict with orders, hub_station, hub_system, hub_region, dist,
    other_hub_stations, station_name, names, volume, history, eff."""
    tax = p["tax"]
    hub = ctx["hub_station"]
    by_type_hub_sell, by_type_hub_buy, sources = {}, {}, []
    for o in ctx["orders"]:
        lid = o["location_id"]
        if lid == hub:
            (by_type_hub_buy if o["is_buy_order"] else by_type_hub_sell).setdefault(
                o["type_id"], []).append(o)
            continue
        if o["is_buy_order"]:
            continue
        if o["system_id"] not in ctx["dist"]:
            continue
        if not p["include_hubs"] and lid in ctx["other_hub_stations"]:
            continue
        sources.append(o)

    sell_price = {}
    lots = []
    for o in sources:
        tid = o["type_id"]
        name = ctx["names"].get(tid)
        if not name:
            continue
        if tid not in sell_price:
            hs = by_type_hub_sell.get(tid)
            hb = by_type_hub_buy.get(tid)
            sp = None
            if hs:
                sp = undercut(min(x["price"] for x in hs))
            if hb:
                b = max(x["price"] for x in hb)
                sp = b if sp is None else max(sp, b)
            if sp is not None:
                _, val = ctx["history"].daily(ctx["hub_region"], tid)
                if val < p["daily_value"]:
                    sp = None
            sell_price[tid] = sp
        sp = sell_price[tid]
        if sp is None:
            continue
        vol = ctx["volume"].get(tid, 0.0)
        unit_cost = o["price"] * (1 + tax) + p["shipping"] * vol
        net = sp * (1 - tax) - unit_cost
        if unit_cost <= 0 or net <= 0:
            continue
        margin = net / unit_cost * 100
        if margin < p["margin"]:
            continue
        if p["optimize"] == "m3":
            metric = net / vol if vol > 0 else float("inf")
        elif p["optimize"] == "roi":
            metric = margin
        else:
            metric = net
        lots.append((metric, name, o["price"], o["order_id"], o, vol, sp))

    lots.sort(key=lambda x: (-x[0], x[1], x[2], x[3]))
    cap = p["capacity"]
    used = 0.0
    purchases, sales = {}, {}
    cost = revenue = 0.0
    for metric, name, price, _, o, vol, sp in lots:
        n = o["volume_remain"]
        if vol > 0:
            n = min(n, int(math.floor((cap - used) / vol + 1e-9)))
        if n <= 0:
            continue
        used += n * vol
        cost += n * price
        revenue += n * sp
        st = ctx["station_name"](o["location_id"])
        plist = purchases.setdefault(st, {})
        e = plist.setdefault(name, {"item": name, "quantity": 0, "total": 0.0})
        e["quantity"] += n
        e["total"] += n * price
        s = sales.get(name)
        if s is None:
            hs = by_type_hub_sell.get(o["type_id"], [])
            s = sales[name] = {
                "sell_price": sp, "total": 0, "volume": 0.0, "revenue": 0.0,
                "competition": {k: competition(hs, ctx["eff"], w)
                                for k, w in COMPETITION_BUCKETS},
            }
        s["total"] += n
        s["volume"] += n * vol
        s["revenue"] += n * sp
    out_p = {}
    for st in sorted(purchases):
        items = sorted(purchases[st].values(), key=lambda e: (-e["total"], e["item"]))
        for e in items:
            e["total"] = round(e["total"], 2)
        out_p[st] = items
    for s in sales.values():
        sp = s["sell_price"]
        if float(sp).is_integer():
            # Whole-ISK prices (always the case from 1,000 ISK up with the
            # 4-significant-digit rule) are reported as integers.
            s["sell_price"] = int(sp)
        s["volume"] = round(s["volume"], 4)
        s["revenue"] = round(s["revenue"], 2)
    profit = revenue * (1 - tax) - cost * (1 + tax) - p["shipping"] * used
    return {
        "cost": round(cost, 2), "revenue": round(revenue, 2),
        "profit": round(profit, 2), "purchases": out_p,
        "sales": {k: sales[k] for k in sorted(sales)},
    }


# ------------------------------------------------------------------- trade
def best_trade(hub_orders, hub_region, names, history, eff, p):
    tax = p["tax"]
    buys, sells = {}, {}
    for o in hub_orders:
        (buys if o["is_buy_order"] else sells).setdefault(o["type_id"], []).append(o)
    rows = []
    for tid in set(buys) & set(sells):
        name = names.get(tid)
        if not name:
            continue
        best_buy = max(o["price"] for o in buys[tid])
        best_sell = min(o["price"] for o in sells[tid])
        # Prices to place orders at (one 4th-digit step inside the spread).
        bp = float(outbid(best_buy))
        sp = float(undercut(best_sell))
        # Margin (no tax) and profit per unit (tax on both sides) are taken
        # from the existing best orders.
        if best_buy <= 0 or best_sell <= best_buy:
            continue
        margin = (best_sell - best_buy) / best_buy * 100
        ppu = round(best_sell * (1 - tax) - best_buy * (1 + tax), 2)
        if margin < p["margin"]:
            continue
        vol, val = history.daily(hub_region, tid)
        if val < p["daily_traded"] or vol < p["daily_volume"]:
            continue
        bc = competition(buys[tid], eff, p["window"])
        sc = competition(sells[tid], eff, p["window"])
        if bc > p["buy_competition"] or sc > p["sell_competition"]:
            continue
        daily_profit = vol * 0.10 * ppu * (1 - tax)
        rows.append((name, {
            "margin": round(margin, 2), "value": round(val, 2),
            "volume": round(vol, 4), "ppu": ppu,
            "buy_competition": float(bc), "sell_competition": float(sc),
            "buy_price": bp, "sell_price": sp,
            "daily_profit": round(daily_profit, 2),
        }))
    key = {"ppu": "ppu", "margin": "margin", "daily": "daily_profit"}[p["sorting_by"]]
    rows.sort(key=lambda r: _sort_key(r[1][key], r[0]))
    return dict(rows[:p["k"]])
