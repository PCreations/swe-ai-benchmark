"""Profit finding: market history, reprocess / haul / station trading."""
import math
from collections import deque
from datetime import date, timedelta

VOLUME_SCHEMA = {
    "date": "date",
    "region_id": "int",
    "type_id": "int",
    "average": "float",
    "highest": "float",
    "lowest": "float",
    "count": "int",
    "volume": "int",
}

HISTORY_DAYS = 30
DEFAULT_SALES_TAX = 0.04
EPS = 1e-9


class ProfitError(Exception):
    def __init__(self, details):
        super().__init__(details)
        self.details = details


def parse_date(v):
    return date.fromisoformat(v.strip()[:10])


# ------------------------------------------------------------ price ticks

def _step(value):
    """Tick size for 4 significant digits at the magnitude of ``value``."""
    return 10.0 ** (math.floor(math.log10(value)) - 3)


def _clean(v):
    return float(f"{v:.10g}")


def undercut(price):
    """Largest price with at most 4 significant digits strictly below ``price``."""
    if price is None or price <= 0:
        return None
    x = price * (1 - 1e-12)
    step = _step(x)
    new = _clean(math.floor(x / step + EPS) * step)
    if new >= price:
        new = _clean(new - step)
    return new if new > 0 else None


def outbid(price):
    """Smallest price with at most 4 significant digits strictly above ``price``."""
    if price is None or price <= 0:
        return None
    x = price * (1 + 1e-12)
    step = _step(x)
    new = _clean(math.floor(x / step + EPS) * step + step)
    if new <= price:
        new = _clean(new + step)
    return new


def price_out(v):
    """Integral prices are reported as integers (e.g. 11990, not 11990.0)."""
    if v is None:
        return None
    f = float(v)
    return int(f) if f.is_integer() else f


# ----------------------------------------------------------- history store

class History:
    def __init__(self):
        self.rows = {}  # (region, type, date) -> (average, volume)

    def ingest(self, rows):
        for r in rows:
            self.rows[(r["region_id"], r["type_id"], r["date"])] = (r["average"], r["volume"])
        return len(rows)

    def stats(self, region_id):
        """{type_id: (avg_daily_volume, avg_daily_value)} for the hub's region.

        Items with no history in that region fall back to their history in
        another uploaded region (QA cp4 round 3: history is looked up by item;
        the busiest region by traded volume wins, ties by region id)."""
        regions = sorted({reg for (reg, _, _) in self.rows})
        out = {}
        fallback = {}
        for reg in regions:
            if reg == region_id:
                continue
            for tid, (v, val) in self._region_stats(reg).items():
                if tid not in fallback or v > fallback[tid][0]:
                    fallback[tid] = (v, val)
        out.update(fallback)
        out.update(self._region_stats(region_id))
        return out

    def _region_stats(self, region_id):
        """{type_id: (avg_daily_volume, avg_daily_value)} over the 30-day window
        ending at the latest date known for the region; missing days count 0."""
        dates = [d for (reg, _, d) in self.rows if reg == region_id]
        if not dates:
            return {}
        end = max(dates)
        start = end - timedelta(days=HISTORY_DAYS - 1)
        acc = {}
        for (reg, tid, d), (avg, vol) in self.rows.items():
            if reg != region_id or d < start or d > end:
                continue
            v, val = acc.get(tid, (0.0, 0.0))
            acc[tid] = (v + vol, val + avg * vol)
        return {t: (v / HISTORY_DAYS, val / HISTORY_DAYS) for t, (v, val) in acc.items()}


# ---------------------------------------------------------------- helpers

def competition(orders, effective, minutes):
    if effective is None:
        return 0
    n = 0
    for o in orders:
        age = (effective - o["issued"]).total_seconds() / 60.0
        if age <= minutes + EPS:
            n += 1
    return n


def _num(value, name, default, minimum=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ProfitError(f"'{name}' must be a number")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ProfitError(f"'{name}' must be a number")
    if math.isnan(v) or (minimum is not None and v < minimum):
        raise ProfitError(f"'{name}' must be >= {minimum}")
    return v


def _int(value, name, default, minimum=None):
    v = _num(value, name, default, minimum)
    if v is None:
        return None
    if float(v) != int(v):
        raise ProfitError(f"'{name}' must be an integer")
    return int(v)


def _bool(value, default):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("true", "1", "yes", "y", "t"):
        return True
    if s in ("false", "0", "no", "n", "f"):
        return False
    raise ProfitError(f"Invalid boolean {value!r}")


def _tax(value, config):
    if config is not None and config.get("sales_tax") is not None:
        return float(config["sales_tax"])
    t = _num(value, "sales_tax", DEFAULT_SALES_TAX, 0)
    if t > 1:  # given as a percentage
        t /= 100.0
    if t >= 1:
        raise ProfitError("'sales_tax' must be below 100%")
    return t


def _ratio_tax(value, config):
    return _tax(value, config)


class Hubs:
    def __init__(self, market, hubs):
        self.market = market
        self.hubs = hubs

    def resolve(self, name, default="jita"):
        if name is None or name == "":
            name = default
        if not isinstance(name, str) or name.strip().lower() not in self.hubs:
            raise ProfitError(f"'hub' must be one of {list(self.hubs)}")
        key = name.strip().lower()
        loc = self.market.sde.station_by_name.get(self.hubs[key])
        if loc is None:
            raise ProfitError(f"Hub station for {key!r} is unknown")
        return key, loc


def _sorted_items(entries, key):
    return sorted(entries, key=lambda e: (-key(e), e["item"]))


# -------------------------------------------------------------- reprocess

def _sell_into(qty, book):
    """Value of selling ``qty`` units into buy orders ``book`` (desc price)."""
    total = 0.0
    left = qty
    for price, vol, min_vol in book:
        if left <= 0:
            break
        take = min(left, vol)
        if take <= 0 or take < min_vol:
            continue
        total += take * price
        left -= take
    return total


def _consume(qty, book):
    left = qty
    for lvl in book:
        if left <= 0:
            break
        take = min(left, lvl[1])
        if take <= 0 or take < lvl[2]:
            continue
        lvl[1] -= take
        left -= take


def _reprocess_best(name, mats, portion, asks, books, eff, tax):
    """Most profitable quantity of one scrap item against ``books``."""
    if not any(m in books and any(lvl[1] > 0 for lvl in books[m]) for m, _ in mats):
        return None

    def value(q):
        portions = q // portion
        return sum(_sell_into(int(math.floor(mq * portions * eff + 1e-6)), books[m])
                   for m, mq in mats if m in books)

    prefix = []
    cq = 0
    for o in asks:
        prefix.append(cq)
        cq += o["volume_remain"]

    def cost(q):
        total, left = 0.0, q
        for o in asks:
            if left <= 0:
                break
            take = min(left, o["volume_remain"])
            total += take * o["price"]
            left -= take
        return total

    def profit(q):
        return value(q) * (1 - tax) - cost(q) * (1 + tax)

    best_q, best_p = 0, 0.0
    for idx, o in enumerate(asks):
        lo = prefix[idx]
        hi = lo + o["volume_remain"]
        p_hi = profit(hi)
        if p_hi > best_p + EPS:
            best_q, best_p = hi, p_hi
            continue
        a, b = lo, hi
        while b - a > 2:
            m1 = a + (b - a) // 3
            m2 = b - (b - a) // 3
            if profit(m1) < profit(m2):
                a = m1
            else:
                b = m2
        for q in range(max(lo, a - portion), min(hi, b + portion) + 1):
            p = profit(q)
            if p > best_p + EPS:
                best_q, best_p = q, p
        break
    if best_q <= 0 or best_p <= EPS:
        return None
    c = cost(best_q)
    v = value(best_q)
    taken, max_price = 0, None
    for o in asks:
        if taken >= best_q:
            break
        taken += o["volume_remain"]
        max_price = o["price"]
    return {
        "item": name,
        "quantity": best_q,
        "cost": round(c, 2),
        "value": round(v, 2),
        "profit": round(best_p, 2),
        "roi": round(best_p / c, 6) if c > 0 else 0.0,
        "max_price": max_price,
    }


def profit_reprocess(market, hubs, body, config, scrap_from_config):
    if not isinstance(body, dict):
        raise ProfitError("Request body must be a JSON object")
    k = _int(body.get("k"), "k", 5, 0)
    hub, loc = Hubs(market, hubs).resolve(body.get("hub"))
    sort_by = body.get("sort_by") or "profit"
    if sort_by not in ("roi", "profit"):
        raise ProfitError("'sort_by' must be 'roi' or 'profit'")
    tax = _tax(body.get("sales_tax"), config)
    if config is not None:
        eff = scrap_from_config(config)
    else:
        eff = _num(body.get("scrap_efficiency"), "scrap_efficiency", 0.55, 0)
        if eff > 1:
            eff /= 100.0
    sde = market.sde

    sells, buys = {}, {}
    for o in market.all_orders():
        if o["location_id"] != loc or o["volume_remain"] <= 0:
            continue
        (buys if o["is_buy_order"] else sells).setdefault(o["type_id"], []).append(o)
    books = {t: [[o["price"], o["volume_remain"], o.get("min_volume") or 1]
                 for o in sorted(os_, key=lambda o: (-o["price"], o["order_id"]))]
             for t, os_ in buys.items()}

    candidates = []
    for tid, orders in sells.items():
        name = sde.types.get(tid)
        mats = sde.materials.get(tid)
        if not name or not mats or sde.reprocess_class(tid) != "scrap":
            continue
        if not any(m in books for m, _ in mats):
            continue
        asks = sorted(orders, key=lambda o: (o["price"], o["order_id"]))
        candidates.append((tid, name, mats, sde.portion_of(tid), asks))

    def evaluate(cand):
        tid, name, mats, portion, asks = cand
        return _reprocess_best(name, mats, portion, asks, books, eff, tax)

    # Rank on the full book, then allocate the material buy orders item by
    # item in that order: an order filled by one item is gone for the next.
    ranked = []
    for cand in candidates:
        e = evaluate(cand)
        if e is not None:
            ranked.append((e, cand))
    ranked.sort(key=lambda ec: (-ec[0][sort_by], ec[0]["item"]))
    entries = []
    for _, cand in ranked:
        if len(entries) >= k:
            break
        e = evaluate(cand)
        if e is None:
            continue
        tid, name, mats, portion, asks = cand
        portions = e["quantity"] // portion
        for m, mq in mats:
            if m in books:
                _consume(int(math.floor(mq * portions * eff + 1e-6)), books[m])
        entries.append(e)
    entries = _sorted_items(entries, lambda e: e[sort_by])
    return {
        "cost": round(sum(e["cost"] for e in entries), 2),
        "revenue": round(sum(e["value"] for e in entries), 2),
        "profit": round(sum(e["profit"] for e in entries), 2),
        "items": entries,
    }


# ------------------------------------------------------------------ haul

def systems_within(jumps, start, max_jumps):
    seen = {start: 0}
    q = deque([start])
    while q:
        s = q.popleft()
        if seen[s] >= max_jumps:
            continue
        for n in jumps.get(s, ()):
            if n not in seen:
                seen[n] = seen[s] + 1
                q.append(n)
    return seen


def profit_haul(market, hubs, params, config):
    sde = market.sde
    resolver = Hubs(market, hubs)
    hub, loc = resolver.resolve(params.get("hub"))
    capacity = _num(params.get("capacity"), "capacity", None, 0)
    if capacity is None:
        raise ProfitError("'capacity' is required")
    shipping = _num(params.get("shipping"), "shipping", 350.0, 0)
    max_jumps = _int(params.get("max_jumps"), "max_jumps", 5, 0)
    margin = _num(params.get("margin"), "margin", 20.0)
    include_hubs = _bool(params.get("include_hubs"), False)
    daily_value = _num(params.get("daily_value"), "daily_value", 1e9, 0)
    optimize = (params.get("optimize") or "profit").strip().lower()
    if optimize not in ("m3", "roi", "profit"):
        raise ProfitError("'optimize' must be one of m3, roi, profit")
    tax = _tax(params.get("sales_tax"), config)

    hub_system = sde.stations[loc][1]
    reach = systems_within(sde.jumps, hub_system, max_jumps)
    other_hubs = {sde.station_by_name.get(n) for h, n in hubs.items() if h != hub}
    stats = market.history.stats(sde.region_of_system(hub_system))
    effective = market.effective_ts

    hub_sells, hub_buys, sources = {}, {}, []
    for o in market.all_orders():
        if o["volume_remain"] <= 0:
            continue
        if o["location_id"] == loc:
            (hub_buys if o["is_buy_order"] else hub_sells).setdefault(
                o["type_id"], []).append(o)
            continue
        if o["is_buy_order"]:
            continue
        if not include_hubs and o["location_id"] in other_hubs:
            continue
        system = o["system_id"]
        if system not in sde.systems:
            st = sde.stations.get(o["location_id"])
            system = st[1] if st else market.structures.get(
                o["location_id"], {}).get("system_id")
        if system in reach:
            sources.append(o)

    sell_price = {}
    candidates = []
    for o in sources:
        tid = o["type_id"]
        name = sde.types.get(tid)
        if not name:
            continue
        if stats.get(tid, (0.0, 0.0))[1] + EPS < daily_value:
            continue
        if tid not in sell_price:
            sp = undercut(min((x["price"] for x in hub_sells.get(tid, [])), default=None))
            if sp is None:
                sp = max((x["price"] for x in hub_buys.get(tid, [])), default=None)
            # Haul sell prices are whole ISK (QA cp4 round 2: 36.xx -> int).
            if sp is not None:
                sp = int(math.floor(sp + 1e-9))
                if sp <= 0:
                    sp = None
            sell_price[tid] = sp
        sp = sell_price[tid]
        if sp is None:
            continue
        unit_cost = o["price"] * (1 + tax)
        unit_vol = sde.volume_of(tid)
        unit_profit = sp * (1 - tax) - unit_cost - unit_vol * shipping
        if unit_cost <= 0 or unit_profit <= EPS:
            continue
        m = (sp * (1 - tax) - unit_cost) / unit_cost * 100.0
        if m + EPS < margin:
            continue
        if optimize == "m3":
            score = unit_profit / unit_vol if unit_vol > 0 else float("inf")
        elif optimize == "roi":
            score = unit_profit / (unit_cost + unit_vol * shipping)
        else:
            score = unit_profit / unit_vol if unit_vol > 0 else float("inf")
            score = (score, unit_profit)
        candidates.append((score, o, unit_vol, name))
    candidates.sort(key=lambda c: (c[0], -c[1]["price"], -c[1]["order_id"]), reverse=True)

    left = capacity
    bought = {}  # (location, type) -> [qty, total]
    for _, o, unit_vol, name in candidates:
        if unit_vol > 0:
            qty = min(o["volume_remain"], int(math.floor(left / unit_vol + 1e-9)))
        else:
            qty = o["volume_remain"]
        if qty <= 0:
            continue
        left -= qty * unit_vol
        b = bought.setdefault((o["location_id"], o["type_id"]), [0, 0.0])
        b[0] += qty
        b[1] += qty * o["price"]

    purchases, sales = {}, {}
    total_cost = total_rev = total_vol = 0.0
    for (location, tid), (qty, total) in bought.items():
        name = sde.types[tid]
        purchases.setdefault(market.station_name(location), []).append(
            {"item": name, "quantity": qty, "total": round(total, 2)})
        total_cost += total
        unit_vol = sde.volume_of(tid)
        s = sales.setdefault(name, {"tid": tid, "total": 0})
        s["total"] += qty
    for name, s in sales.items():
        tid = s.pop("tid")
        sp = sell_price[tid]
        vol = s["total"] * sde.volume_of(tid)
        rev = s["total"] * sp
        total_rev += rev
        total_vol += vol
        comp_orders = hub_sells.get(tid, [])
        s.update({
            "sell_price": int(sp),
            "volume": round(vol, 4),
            "revenue": float(round(rev, 2)),
            "competition": {
                "5_minutes": competition(comp_orders, effective, 5),
                "1_hour": competition(comp_orders, effective, 60),
                "1_day": competition(comp_orders, effective, 1440),
            },
        })
    for station in purchases:
        purchases[station].sort(key=lambda p: (-p["total"], p["item"]))
    purchases = dict(sorted(purchases.items()))
    sales = {n: {"sell_price": s["sell_price"], "total": s["total"], "volume": s["volume"],
                 "revenue": s["revenue"], "competition": s["competition"]}
             for n, s in sorted(sales.items())}
    profit = total_rev * (1 - tax) - total_cost * (1 + tax) - total_vol * shipping
    return {
        "cost": round(total_cost, 2),
        "revenue": round(total_rev, 2),
        "profit": round(profit, 2),
        "purchases": purchases,
        "sales": sales,
    }


# ----------------------------------------------------------------- trade

def profit_trade(market, hubs, body, config):
    if not isinstance(body, dict):
        raise ProfitError("Request body must be a JSON object")
    sde = market.sde
    hub, loc = Hubs(market, hubs).resolve(body.get("hub"))
    margin_min = _num(body.get("margin"), "margin", 20.0)
    sorting = body.get("sorting_by", body.get("sort_by")) or "ppu"
    if sorting not in ("ppu", "margin", "daily"):
        raise ProfitError("'sorting_by' must be one of ppu, margin, daily")
    k = _int(body.get("k"), "k", 5, 0)
    daily_traded = _num(body.get("daily_traded"), "daily_traded", 100e6, 0)
    daily_volume = _num(body.get("daily_volume"), "daily_volume", 5, 0)
    window = _num(body.get("competition_window"), "competition_window", 1440, 0)
    max_buy = _int(body.get("buy_competition"), "buy_competition", 3, 0)
    max_sell = _int(body.get("sell_competition"), "sell_competition", 3, 0)
    tax = _tax(body.get("sales_tax"), config)

    buys, sells = {}, {}
    for o in market.all_orders():
        if o["location_id"] != loc or o["volume_remain"] <= 0:
            continue
        (buys if o["is_buy_order"] else sells).setdefault(o["type_id"], []).append(o)
    stats = market.history.stats(sde.region_of_system(sde.stations[loc][1]))
    effective = market.effective_ts

    entries = []
    for tid in set(buys) & set(sells):
        name = sde.types.get(tid)
        if not name:
            continue
        volume, value = stats.get(tid, (0.0, 0.0))
        if volume + EPS < daily_volume or value + EPS < daily_traded:
            continue
        bp = outbid(max(o["price"] for o in buys[tid]))
        sp = undercut(min(o["price"] for o in sells[tid]))
        if bp is None or sp is None:
            continue
        # QA cp4 round 2: ppu is net of sales tax on both legs; margin is the
        # untaxed spread relative to the buy price.
        ppu = sp * (1 - tax) - bp * (1 + tax)
        if ppu <= 0:
            continue
        margin = (sp - bp) / bp * 100.0
        if margin + EPS < margin_min:
            continue
        bc = competition(buys[tid], effective, window)
        sc = competition(sells[tid], effective, window)
        if bc > max_buy or sc > max_sell:
            continue
        entries.append({
            "item": name,
            "margin": round(margin, 2),
            "value": round(value, 2),
            "volume": round(volume, 4),
            "ppu": round(ppu, 2),
            "buy_competition": float(bc),
            "sell_competition": float(sc),
            "buy_price": float(bp),
            "sell_price": float(sp),
            "daily_profit": round(volume * 0.10 * ppu * (1 - tax), 2),
        })
    key = {"ppu": "ppu", "margin": "margin", "daily": "daily_profit"}[sorting]
    entries = _sorted_items(entries, lambda e: e[key])[:k]
    return {e.pop("item"): e for e in entries}
