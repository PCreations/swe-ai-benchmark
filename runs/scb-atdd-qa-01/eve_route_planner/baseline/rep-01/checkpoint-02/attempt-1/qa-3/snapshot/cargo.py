"""Cargo hauling (manifest / ship config) support for hauling.py."""
import itertools
import math
import os
from types import SimpleNamespace

import yaml

import hauling as H

EPS = 1e-6
SHIP_TYPES = ("Deep Space Transport", "Blockade Runner", "Freighter")
MAX_COMBOS = 200000
MAX_DP_STOPS = 11


# ---------------------------------------------------------------- loading

def _load_yaml(path, what):
    if not os.path.isfile(path):
        H.fail(f"{what} file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        H.fail(f"invalid {what} YAML: {e}")
    return data


def _num(value, name, positive=False, nonneg=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                H.fail(f"{name} must be a number")
        else:
            H.fail(f"{name} must be a number")
    value = float(value)
    if math.isnan(value) or math.isinf(value):
        H.fail(f"{name} must be finite")
    if positive and value <= 0:
        H.fail(f"{name} must be > 0")
    if nonneg and value < 0:
        H.fail(f"{name} must be >= 0")
    return value


def load_config(path, ship_name):
    data = _load_yaml(path, "config")
    if not isinstance(data, dict):
        H.fail("config must be a mapping")
    ships = data.get("ships")
    if not isinstance(ships, dict):
        H.fail("config is missing 'ships'")
    ship = ships.get(ship_name)
    if ship is None:
        for k, v in ships.items():
            if str(k).lower() == ship_name.lower():
                ship = v
                break
    if not isinstance(ship, dict):
        H.fail(f"unknown ship: {ship_name}")
    times = data.get("times")
    if not isinstance(times, dict):
        H.fail("config is missing 'times'")
    stype = ship.get("type")
    if stype not in SHIP_TYPES:
        H.fail(f"invalid ship type: {stype}")
    for key in ("align", "top_speed", "warp_speed", "cargo_size"):
        if key not in ship:
            H.fail(f"ship {ship_name} is missing '{key}'")
    for key in ("dock", "gate", "move_cargo"):
        if key not in times:
            H.fail(f"config times is missing '{key}'")
    params = SimpleNamespace(
        align=_num(ship["align"], "align", positive=True),
        top_speed=_num(ship["top_speed"], "top_speed", nonneg=True),
        warp_speed=_num(ship["warp_speed"], "warp_speed", positive=True),
        dock_time=_num(times["dock"], "dock", positive=True),
        gate_time=_num(times["gate"], "gate", positive=True),
    )
    cargo_size = _num(ship["cargo_size"], "cargo_size", nonneg=True)
    move = _num(times["move_cargo"], "move_cargo", positive=True)
    return params, stype, cargo_size, move


def load_manifest(path):
    if path is None:
        return 0.0, []
    data = _load_yaml(path, "manifest")
    if data is None:
        return 0.0, []
    if not isinstance(data, dict):
        H.fail("manifest must be a mapping")
    sc = data.get("start_cargo")
    start_cargo = 0.0 if sc is None else _num(sc, "start_cargo", nonneg=True)
    wps = data.get("waypoints") or []
    if not isinstance(wps, list):
        H.fail("manifest waypoints must be a list")
    out = []
    for i, wp in enumerate(wps):
        if isinstance(wp, str):
            out.append((wp, None))
            continue
        if not isinstance(wp, dict) or not wp.get("name"):
            H.fail(f"waypoint {i + 1} must have a name")
        c = wp.get("cargo")
        c = None if c is None else _num(c, f"waypoint {i + 1} cargo", nonneg=True)
        out.append((str(wp["name"]), c))
    return start_cargo, out


# ---------------------------------------------------------------- helpers

def fmt_m3(v):
    return f"{v:,.2f} m3"


def rounded_sec(sec):
    return float(H.fmt_security(sec))


class Hauler:
    def __init__(self, uni, locs, params, freighter, capacity, move):
        self.uni = uni
        self.locs = locs  # list of (kind, id); 0 = start, last = end
        self.params = params
        self.freighter = freighter
        self.capacity = capacity
        self.move = move
        self.end = len(locs) - 1
        self._seg = {}
        self._trip = {}

    def name(self, i):
        kind, lid = self.locs[i]
        if kind == "station":
            return self.uni.stations[lid]["name"]
        return self.uni.systems[lid]["name"]

    def seg(self, a, b, lk=None):
        """(time, path, docks, end_lock) from loc a to loc b with lock state lk."""
        la, lb = self.locs[a], self.locs[b]
        if la == lb:
            return 0.0, None, False, lk
        lock0, rem0, entry = lk if lk is not None else (None, 0.0, None)
        if la[0] != "system":
            entry = None
        key = (la, lb, lock0, round(rem0, 6) if lock0 is not None else None, entry)
        if key not in self._seg:
            res = None
            if self.freighter:
                uni = self.uni
                hs = lambda s: rounded_sec(uni.systems[s]["security"]) >= 0.5
                ls = lambda s: rounded_sec(uni.systems[s]["security"]) > 0.0
                res = H.plan(uni, la, lb, self.params, hs, lock0, rem0, entry)
                if res is None:
                    res = H.plan(uni, la, lb, self.params, ls, lock0, rem0, entry)
                if res is None:
                    # destination itself is outside high/low-sec
                    tgt = lb[1] if lb[0] == "system" else uni.stations[lb[1]]["system"]
                    lt = lambda s: s == tgt or ls(s)
                    res = H.plan(uni, la, lb, self.params, lt, lock0, rem0, entry)
                if res is None:
                    res = H.plan(uni, la, lb, self.params, None, lock0, rem0, entry)
            else:
                res = H.plan(self.uni, la, lb, self.params, None, lock0, rem0, entry)
            if res is None:
                H.fail(f"no route found from {self.name(a)} to {self.name(b)}")
            t, path, docks, end_lock = res
            nentry = path[-2] if lb[0] == "system" and len(path) > 1 else None
            if end_lock is not None:
                st = (end_lock[0], end_lock[1], nentry)
            elif nentry is not None:
                st = (None, 0.0, nentry)
            else:
                st = None
            self._seg[key] = (t, path, docks, st)
        return self._seg[key]

    def age(self, lk, secs):
        if lk is None or lk[0] is None:
            return lk
        rem = lk[1] - secs
        if rem > EPS:
            return (lk[0], rem, lk[2])
        return (None, 0.0, lk[2]) if lk[2] is not None else None

    def step(self, cur, s, lk, cargo_stops):
        """Travel cur->s then load at s if a cargo stop. Returns (dt, lk)."""
        t, _, _, lk = self.seg(cur, s, lk)
        if s in cargo_stops:
            t += self.move
            lk = self.age(lk, self.move)
        return t, lk

    def finish(self, cur, lk, loaded):
        t, _, _, lk = self.seg(cur, self.end, lk)
        if loaded:
            t += self.move
            lk = self.age(lk, self.move)
        return t, lk

    def trip(self, origin, stops, cargo_stops, lk=None):
        """Best (time, order, end_lock) visiting `stops` from origin, ending at end."""
        stops = frozenset(stops)
        cs = frozenset(cargo_stops) & stops
        lkey = None if lk is None else (lk[0], round(lk[1], 6), lk[2])
        key = (origin, stops, cs, lkey)
        if key in self._trip:
            return self._trip[key]
        t0, lk0, fixed = 0.0, lk, ()
        rest = sorted(stops)
        if origin in stops:
            fixed = (origin,)
            rest = [s for s in rest if s != origin]
            t0, lk0 = self.step(origin, origin, lk, cs)
        loaded = bool(cs)
        n = len(rest)
        names = [self.name(s) for s in rest]
        if n == 0:
            tf, lkf = self.finish(origin, lk0, loaded)
            res = (t0 + tf, fixed, lkf)
        elif n <= MAX_DP_STOPS:
            # Held-Karp: dp[(mask, last)] = (rounded t, names, t, lk, prev)
            dp = {}
            for j, sj in enumerate(rest):
                dt, l2 = self.step(origin, sj, lk0, cs)
                t = t0 + dt
                dp[(1 << j, j)] = ((round(t, 6), (names[j],)), t, l2, None)
            full = (1 << n) - 1
            for mask in range(1, full + 1):
                for j in range(n):
                    st = dp.get((mask, j))
                    if st is None:
                        continue
                    (_, nm), t, l1, _ = st
                    for k in range(n):
                        if mask & (1 << k):
                            continue
                        dt, l2 = self.step(rest[j], rest[k], l1, cs)
                        t2 = t + dt
                        cand = ((round(t2, 6), nm + (names[k],)), t2, l2, j)
                        nk = (mask | (1 << k), k)
                        if nk not in dp or cand[0] < dp[nk][0]:
                            dp[nk] = cand
            best = None
            for j in range(n):
                (_, nm), t, l1, _ = dp[(full, j)]
                tf, lkf = self.finish(rest[j], l1, loaded)
                k = (round(t + tf, 6), nm)
                if best is None or k < best[0]:
                    best = (k, t + tf, j, lkf)
            _, total, j, lkf = best
            order, mask = [], full
            while j is not None:
                order.append(rest[j])
                pj = dp[(mask, j)][3]
                mask &= ~(1 << j)
                j = pj
            res = (total, fixed + tuple(reversed(order)), lkf)
        else:
            # nearest-neighbour construction followed by 2-opt improvement
            def cost(order):
                t, cur, l = t0, origin, lk0
                for s in order:
                    dt, l = self.step(cur, s, l, cs)
                    t += dt
                    cur = s
                tf, l = self.finish(cur, l, loaded)
                return t + tf, l

            order, cur, left = [], origin, set(rest)
            while left:
                nxt = min(left, key=lambda s: (round(self.seg(cur, s)[0], 6), self.name(s)))
                order.append(nxt)
                left.discard(nxt)
                cur = nxt
            bt, _ = cost(order)
            improved = True
            while improved:
                improved = False
                for i in range(n - 1):
                    for k in range(i + 1, n):
                        cand = order[:i] + order[i:k + 1][::-1] + order[k + 1:]
                        ct, _ = cost(cand)
                        if ct < bt - EPS:
                            order, bt, improved = cand, ct, True
            bt, lkf = cost(order)
            res = (bt, fixed + tuple(order), lkf)
        self._trip[key] = res
        return res

    def route_cost(self, origin, order, cargo_stops, lk=None):
        t, cur, l = 0.0, origin, lk
        for s in order:
            dt, l = self.step(cur, s, l, cargo_stops)
            t += dt
            cur = s
        tf, l = self.finish(cur, l, any(s in cargo_stops for s in order))
        return t + tf


def hall_ok(supply, trips, caps):
    """trips: list of frozensets of pickup ids. True if all supply can be carried."""
    ids = [i for i in supply if supply[i] > EPS]
    for r in range(1, len(ids) + 1):
        for L in itertools.combinations(ids, r):
            Ls = set(L)
            need = sum(supply[i] for i in L)
            have = sum(caps[t] for t, tr in enumerate(trips) if tr & Ls)
            if need > have + EPS:
                return False
    return True


def assign(supply, trips_ordered, cap):
    """trips_ordered: list of order tuples (cargo stops only matter).
    Returns per-trip list of loads {stop: amount}."""
    rem = dict(supply)
    caps = [cap] * len(trips_ordered)
    # remaining (trip, position) edges
    loads = [dict() for _ in trips_ordered]
    pickups = [i for i in supply]
    for t, order in enumerate(trips_ordered):
        cstops = [s for s in order if s in supply]
        for pos, i in enumerate(cstops):
            bound = min(rem[i], caps[t])
            ids = [j for j in pickups if rem[j] > EPS and j != i]
            for r in range(1, len(ids) + 1):
                for L in itertools.combinations(ids, r):
                    Ls = set(L)
                    later = set(cstops[pos + 1:])
                    if not (later & Ls):
                        continue
                    have = caps[t]
                    for u in range(t + 1, len(trips_ordered)):
                        if set(trips_ordered[u]) & Ls:
                            have += caps[u]
                    need = sum(rem[j] for j in L)
                    bound = min(bound, have - need)
            bound = max(bound, 0.0)
            if bound > EPS:
                loads[t][i] = loads[t].get(i, 0.0) + bound
                rem[i] -= bound
                caps[t] -= bound
        caps[t] = 0.0
    return loads


def multisets(subsets, k):
    return itertools.combinations_with_replacement(subsets, k)


def plan_trips(h, supply, mandatory):
    """Returns list of (origin, order) trips."""
    start, end = 0, h.end
    cargo_ids = set(supply)
    if not supply:
        return [h.trip(start, mandatory, cargo_ids)[1]]
    C = h.capacity
    if C <= EPS:
        H.fail("ship has no cargo capacity")
    shuttles = []
    rem = {}
    for i, a in supply.items():
        n = int(math.floor(a / C + EPS))
        r = a - n * C
        if r < EPS:
            r = 0.0
        shuttles += [frozenset([i])] * n
        if r > 0:
            rem[i] = r
    R = sorted(rem)
    candidates = []
    if R:
        K = int(math.ceil(sum(rem.values()) / C - EPS))
        subsets = []
        for r in range(1, len(R) + 1):
            subsets += [frozenset(c) for c in itertools.combinations(R, r)]
        n_combos = math.comb(len(subsets) + K - 1, K)
        if n_combos <= MAX_COMBOS:
            for ms in multisets(subsets, K):
                candidates.append(list(ms))
            # extra (non-minimal) trips may be faster, e.g. around Zarzakh
            budget = MAX_COMBOS - n_combos
            for KK in range(K + 1, min(K + 2, len(R) * 2) + 1):
                nc = math.comb(len(subsets) + KK - 1, KK)
                if nc > budget:
                    break
                budget -= nc
                for ms in multisets(subsets, KK):
                    candidates.append(list(ms))
        else:
            # too many overlapping combinations: capacity-feasible set
            # partitions (no split pickups) ...
            kmax = K + 1
            parts = []

            def rec(pos, blocks, sums):
                if len(parts) >= MAX_COMBOS:
                    return
                if pos == len(R):
                    parts.append([frozenset(b) for b in blocks])
                    return
                i = R[pos]
                for b in range(len(blocks)):
                    if sums[b] + rem[i] <= C + EPS:
                        blocks[b].append(i)
                        sums[b] += rem[i]
                        rec(pos + 1, blocks, sums)
                        sums[b] -= rem[i]
                        blocks[b].pop()
                if len(blocks) < kmax and rem[i] <= C + EPS:
                    blocks.append([i])
                    sums.append(rem[i])
                    rec(pos + 1, blocks, sums)
                    sums.pop()
                    blocks.pop()

            rec(0, [], [])
            candidates.extend(parts)
            # ... plus greedy chain packings (split pickups) in several orders
            orders = [list(R)]
            try:
                route = [s for s in h.trip(start, frozenset(R), cargo_ids)[1] if s in rem]
                orders += [route, route[::-1]]
            except SystemExit:
                pass
            orders.append(sorted(R, key=lambda s: (h.seg(end, s)[0], h.name(s))))
            orders.append(sorted(R, key=lambda s: (-h.seg(end, s)[0], h.name(s))))
            for ordr in orders:
                groups, cur, room = [], set(), C
                for i in ordr:
                    left = rem[i]
                    while left > EPS:
                        cur.add(i)
                        take = min(left, room)
                        left -= take
                        room -= take
                        if room <= EPS:
                            groups.append(frozenset(cur))
                            cur, room = set(), C
                if cur:
                    groups.append(frozenset(cur))
                candidates.append(groups)
    else:
        candidates.append([])

    def okey(tr):
        has_wp = any(s != start for s in tr)
        order = h.trip(end, tr, cargo_ids)[1]
        return (0 if has_wp else 1, -len(tr), tuple(h.name(s) for s in order))

    def order_trips(trs):
        """Greedy: trips finishing the most waypoints first."""
        left = list(trs)
        cnt = {}
        for tr in left:
            for s in tr:
                cnt[s] = cnt.get(s, 0) + 1
        out = []
        while left:
            def gkey(tr):
                fin = sum(1 for s in tr if s != start and cnt[s] == 1)
                close = sum(cnt[s] for s in tr if s != start)
                k = okey(tr)
                return (-fin, k[0], close) + k[1:]
            nxt = min(left, key=gkey)
            left.remove(nxt)
            for s in nxt:
                cnt[s] -= 1
            out.append(nxt)
        return out

    def exact(trips, idx):
        """Real total time, carrying Zarzakh lock / arrival gate across trips."""
        first = trips[idx] | frozenset(mandatory)
        others = order_trips(trips[:idx] + trips[idx + 1:])
        t, _, lk = h.trip(start, first, cargo_ids)
        for tr in others:
            dt, _, lk = h.trip(end, tr, cargo_ids, lk)
            t += dt
        return t

    entries = []
    cand_trips = []
    for extra in candidates:
        if extra and frozenset().union(*extra) != frozenset(R):
            continue  # some pickup would never be visited
        trips = shuttles + extra
        ci = len(cand_trips)
        cand_trips.append(trips)
        base = sum(h.trip(end, tr, cargo_ids)[0] for tr in trips)
        for idx, tr in enumerate(trips):
            first_stops = tr | frozenset(mandatory)
            t1 = h.trip(start, first_stops, cargo_ids)[0]
            total = base - h.trip(end, tr, cargo_ids)[0] + t1
            n_wp = len([s for s in tr if s != start])
            key = (round(total, 6), -n_wp, sorted(h.name(s) for s in tr))
            entries.append((key, ci, idx))
    entries.sort(key=lambda e: e[0])
    best = None
    hall_cache = {}
    checked = 0
    for key, ci, idx in entries:
        if best is not None and (key[0] > best[0][0] + EPS or checked >= 64):
            break
        trips = cand_trips[ci]
        if ci not in hall_cache:
            hall_cache[ci] = (len(trips) == len(shuttles)
                              or hall_ok(supply, trips, [C] * len(trips)))
        if not hall_cache[ci]:
            continue
        checked += 1
        ekey = (round(exact(trips, idx), 6),) + key[1:]
        if best is None or ekey < best[0]:
            best = (ekey, trips, idx)
    if best is None:
        H.fail("unable to plan cargo trips")
    _, trips, idx = best
    first = trips[idx] | frozenset(mandatory)
    others = order_trips(trips[:idx] + trips[idx + 1:])
    _, order, lk = h.trip(start, first, cargo_ids)
    result = [order]
    for tr in others:
        _, order, lk = h.trip(end, tr, cargo_ids, lk)
        result.append(order)
    return result


def fmt_path(uni, path):
    return " -> ".join(
        f"{uni.systems[s]['name']} ({H.fmt_security(uni.systems[s]['security'])})"
        for s in path)


def run_manifest(args):
    if args.config is not None:
        params, stype, capacity, move = load_config(args.config, args.ship)
    else:
        params = SimpleNamespace(align=args.align, top_speed=args.top_speed,
                                 warp_speed=args.warp_speed, dock_time=args.dock_time,
                                 gate_time=args.gate_time)
        stype, capacity, move = None, math.inf, 0.0
    start_cargo, waypoints = load_manifest(args.manifest)

    uni = H.Universe(args.sde)
    start = H.resolve(uni, args.start)
    if start is None:
        H.fail(f"unknown start location: {args.start}")
    end = H.resolve(uni, args.end)
    if end is None:
        H.fail(f"unknown end location: {args.end}")
    locs = [start]
    supply = {}
    mandatory = []
    if start_cargo > EPS:
        supply[0] = start_cargo
    for name, cargo in waypoints:
        loc = H.resolve(uni, name)
        if loc is None:
            H.fail(f"unknown waypoint location: {name}")
        locs.append(loc)
        idx = len(locs) - 1
        if cargo is not None and cargo > EPS:
            supply[idx] = cargo
        else:
            mandatory.append(idx)
    locs.append(end)

    h = Hauler(uni, locs, params, stype == "Freighter", capacity, move)
    trips = plan_trips(h, supply, mandatory)
    if supply:
        loads = assign(supply, trips, capacity)
    else:
        loads = [dict() for _ in trips]

    lines = []
    total = 0.0
    moved = 0.0
    lk = None
    for k, (order, load) in enumerate(zip(trips, loads)):
        if k == 0:
            cur = 0
            lines.append(f"START: {h.name(0)}")
        else:
            cur = h.end
            lines.append(f"[--- TRIP {k + 1} ---]")
        docked = locs[cur][0] == "station"
        held = 0.0
        stops = list(order)
        if k == 0 and stops and stops[0] == 0:
            stops = stops[1:]
            amt = load.get(0, 0.0)
            if amt > EPS:
                lines.append(f"LOAD: {fmt_m3(amt)}")
                total += move
                lk = h.age(lk, move)
                held += amt
        for s in stops + [h.end]:
            t, path, docks, lk = h.seg(cur, s, lk)
            if path is not None:
                total += t
                if docked:
                    lines.append("UNDOCK")
                if len(path) > 1:
                    lines.append("GO: " + fmt_path(uni, path))
                docked = locs[s][0] == "station"
                if docked:
                    lines.append(f"DOCK: {h.name(s)}")
            cur = s
            if s == h.end:
                break
            amt = load.get(s, 0.0)
            if amt > EPS:
                lines.append(f"LOAD: {fmt_m3(amt)}")
                total += move
                lk = h.age(lk, move)
                held += amt
        if held > EPS:
            lines.append(f"UNLOAD: {fmt_m3(held)}")
            total += move
            lk = h.age(lk, move)
            moved += held
    lines.append(f"DONE: {H.fmt_time(total)}")
    if moved > EPS:
        lines.append(f"MOVED: {fmt_m3(moved)}")
    print("\n".join(lines))
