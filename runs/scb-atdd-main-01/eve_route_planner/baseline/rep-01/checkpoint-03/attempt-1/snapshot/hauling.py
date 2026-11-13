#!/usr/bin/env python3
"""EVE Online hauling route planner using the Static Data Export."""
import argparse
import bz2
import csv
import heapq
import itertools
import json
import math
import os
import sys
from decimal import Decimal, ROUND_HALF_EVEN

import yaml

AU_IN_M = 149_597_870_700.0
ZARZAKH = "Zarzakh"
ZARZAKH_LOCK = 6 * 3600.0


def open_csv(sde, name):
    path = os.path.join(sde, name)
    if not os.path.exists(path) and name.endswith(".bz2"):
        alt = path[:-4]
        if os.path.exists(alt):
            return csv.reader(open(alt, newline="", encoding="utf-8"))
    f = bz2.open(path, "rt", newline="", encoding="utf-8")
    return csv.reader(f)


class Universe:
    def __init__(self, sde):
        self.sys_name = {}
        self.sys_sec = {}
        self.sys_by_name = {}
        rd = open_csv(sde, "mapSolarSystems.csv.bz2")
        hdr = next(rd)
        i_id, i_nm, i_sec = (hdr.index(c) for c in ("solarSystemID", "solarSystemName", "security"))
        for r in rd:
            sid = int(r[i_id])
            self.sys_name[sid] = r[i_nm]
            self.sys_sec[sid] = float(r[i_sec])
            self.sys_by_name[r[i_nm]] = sid

        self.adj = {}
        rd = open_csv(sde, "mapSolarSystemJumps.csv.bz2")
        hdr = next(rd)
        i_f, i_t = hdr.index("fromSolarSystemID"), hdr.index("toSolarSystemID")
        for r in rd:
            a, b = int(r[i_f]), int(r[i_t])
            self.adj.setdefault(a, set()).add(b)
            self.adj.setdefault(b, set()).add(a)

        self.stations = {}  # name -> (system, pos)
        rd = open_csv(sde, "staStations.csv.bz2")
        hdr = next(rd)
        i_s, i_n = hdr.index("solarSystemID"), hdr.index("stationName")
        ix, iy, iz = hdr.index("x"), hdr.index("y"), hdr.index("z")
        for r in rd:
            self.stations[r[i_n]] = (int(r[i_s]), (float(r[ix]), float(r[iy]), float(r[iz])))

        # gates[(system, dest_system)] = position
        self.gates = {}
        rd = open_csv(sde, "mapDenormalize.csv.bz2")
        hdr = next(rd)
        i_g, i_s = hdr.index("groupID"), hdr.index("solarSystemID")
        i_n = hdr.index("itemName")
        ix, iy, iz = hdr.index("x"), hdr.index("y"), hdr.index("z")
        for r in rd:
            if r[i_g] != "10":
                continue
            name = r[i_n]
            lp, rp = name.find("("), name.rfind(")")
            if lp < 0 or rp < lp:
                continue
            dest = self.sys_by_name.get(name[lp + 1:rp])
            if dest is None:
                continue
            sid = int(r[i_s])
            self.gates[(sid, dest)] = (float(r[ix]), float(r[iy]), float(r[iz]))

    def neighbors(self, sid):
        return [d for d in self.adj.get(sid, ()) if (sid, d) in self.gates]


def warp_time(D, warp_speed, top_speed):
    if D <= 0:
        return 0.0
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1.0
    k_a = warp_speed
    k_d = min(warp_speed / 3.0, 2.0)
    v_warp = warp_speed * AU_IN_M
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    cruise = 0.0
    if D < d_min:
        v_warp = D * k_a * k_d / (k_a + k_d)
    else:
        cruise = (D - d_min) / v_warp
    t_acc = max(0.0, math.log(v_warp / k_a) / k_a) if v_warp > 0 else 0.0
    t_dec = max(0.0, math.log(v_warp / v_drop) / k_d) if v_warp > 0 else 0.0
    return t_acc + cruise + t_dec


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def fmt_sec(s):
    if 0 < s < 0.05:
        r = 0.1
    else:
        r = math.floor(s * 10 + 0.5) / 10.0
    if r == 0:
        r = 0.0
    return "%.1f" % r


def fail(msg):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(1)


class NoRoute(Exception):
    pass


def plan(u, start, end, a, allowed=None):
    align = float(math.ceil(a.align - 1e-9))

    def move(p, q):
        return align + warp_time(dist(p, q), a.warp_speed, a.top_speed)

    # resolve start
    if start in u.stations:
        s_sys, s_pos = u.stations[start]
        s_docked = True
    elif start in u.sys_by_name:
        s_sys = u.sys_by_name[start]
        s_docked = False
        nb = sorted(u.neighbors(s_sys), key=lambda d: u.sys_name[d])
        s_pos = u.gates[(s_sys, nb[0])] if nb else None
    else:
        fail("unknown start: %s" % start)
    if end in u.stations:
        e_sys, e_pos = u.stations[end]
        e_station = True
    elif end in u.sys_by_name:
        e_sys, e_pos, e_station = u.sys_by_name[end], None, False
    else:
        fail("unknown end: %s" % end)

    zz = u.sys_by_name.get(ZARZAKH)
    undock = a.dock_time if s_docked else 0.0

    # trivial same-system cases
    if s_sys == e_sys:
        if not e_station:
            return [s_sys], 0.0, False
        if s_docked and start == end:
            return [s_sys], 0.0, False
        if s_pos is None:
            t = a.dock_time
        else:
            t = undock + move(s_pos, e_pos) + a.dock_time
        return [s_sys], t, s_docked

    # Dijkstra. state: (system, arrived_from_system or None, lock_from, lock_time)
    # Node identity: (system, gate_at (dest-of-gate) or "start", lock)
    INF = float("inf")
    best = {}
    prev = {}
    pq = []
    cnt = 0
    start_key = (s_sys, None, None)
    best[start_key] = 0.0
    heapq.heappush(pq, (0.0, cnt, start_key, None))
    final = None
    final_t = INF
    while pq:
        t, _, key, lock_t = heapq.heappop(pq)
        if t > best.get(key, INF):
            continue
        if t >= final_t:
            break
        sysid, at_gate, lock = key
        if at_gate is None:
            pos, base = s_pos, undock
        else:
            pos, base = u.gates[(sysid, at_gate)], 0.0
        if sysid == e_sys:
            # arrived (only reachable via gate here)
            if not e_station:
                tt = t
            else:
                tt = t + move(pos, e_pos) + a.dock_time
            if tt < final_t:
                final_t, final = tt, key
            continue
        if pos is None:
            continue
        for d in u.neighbors(sysid):
            if d == at_gate:
                continue  # never useful to go straight back
            if allowed is not None and not allowed(d):
                continue
            gpos = u.gates[(sysid, d)]
            dep = t + base + move(pos, gpos)
            if sysid == zz and lock is not None and d != lock:
                dep = max(dep, lock_t + ZARZAKH_LOCK)
            arr = dep + a.gate_time
            if d == zz:
                nlock, nlock_t = sysid, arr
            elif sysid == zz:
                nlock, nlock_t = None, None
            else:
                nlock, nlock_t = None, None
            nkey = (d, sysid, nlock)
            if arr < best.get(nkey, INF):
                best[nkey] = arr
                prev[nkey] = key
                cnt += 1
                heapq.heappush(pq, (arr, cnt, nkey, nlock_t))
    if final is None:
        raise NoRoute()
    path = []
    k = final
    while k is not None:
        path.append(k[0])
        k = prev.get(k)
    path.reverse()
    return path, final_t, s_docked


def load_yaml(path):
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except OSError as e:
        fail("cannot read %s: %s" % (path, e))
    except yaml.YAMLError as e:
        fail("invalid YAML in %s: %s" % (path, e))


def fmt_m3(cents):
    return "{:,.2f} m3".format(cents / 100.0)


def fmt_done(total):
    mins = int(math.ceil(total / 60.0 - 1e-9))
    return "DONE: %02d:%02d" % (mins // 60, mins % 60)


def to_cents(v, what):
    if v is None:
        return 0
    try:
        f = float(v)
    except (TypeError, ValueError):
        fail("invalid cargo amount for %s: %r" % (what, v))
    if f < 0 or math.isnan(f) or math.isinf(f):
        fail("invalid cargo amount for %s: %r" % (what, v))
    return int(round(f * 100))


def fill(order, avail, target, rem_first=None):
    """Fill up to target taking from locations in priority order."""
    load = {}
    left = target
    if rem_first is not None:
        for i in order:
            if left <= 0:
                break
            take = min(rem_first[i], avail[i], left)
            if take > 0:
                load[i] = load.get(i, 0) + take
                left -= take
    for i in order:
        if left <= 0:
            break
        take = min(avail[i] - load.get(i, 0), left)
        if take > 0:
            load[i] = load.get(i, 0) + take
            left -= take
    return load


def priority_orders(idx):
    idx = list(idx)
    if len(idx) <= 6:
        return list(itertools.permutations(idx))
    return [tuple(idx), tuple(reversed(idx))]


class Hauler:
    def __init__(self, u, params, move_cargo, cap, freighter, start, end):
        self.u = u
        self.p = params
        self.move_cargo = move_cargo
        self.cap = cap
        self.freighter = freighter
        self.start = start
        self.end = end
        self.cache = {}

    def sec(self, sid):
        return float(fmt_sec(self.u.sys_sec[sid]))

    def leg(self, x, y):
        key = (x, y)
        if key in self.cache:
            return self.cache[key]
        u = self.u
        if x == y:
            sid = u.stations[x][0] if x in u.stations else u.sys_by_name[x]
            res = ([sid], 0.0, 0)
        else:
            if self.freighter:
                res = None
                for pred in (lambda d: self.sec(d) >= 0.5, lambda d: self.sec(d) > 0.0):
                    try:
                        res = plan(u, x, y, self.p, pred)
                        break
                    except NoRoute:
                        continue
                if res is None:
                    fail("no route found from %s to %s" % (x, y))
            else:
                try:
                    res = plan(u, x, y, self.p)
                except NoRoute:
                    fail("no route found from %s to %s" % (x, y))
            path, t, _ = res
            warps = (len(path) - 1) + (1 if y in u.stations else 0)
            res = (path, t, warps)
        self.cache[key] = res
        return res

    def trip_cost(self, origin, stops, initial_load):
        """stops: list of (name, load). Ends at self.end with unload.
        Returns (time, cargo_warps)."""
        t = 0.0
        warps = 0
        hold = initial_load
        ops = 1 if initial_load > 0 else 0
        cur = origin
        for name, ld in stops + [(self.end, 0)]:
            _, lt, lw = self.leg(cur, name)
            t += lt
            if hold > 0:
                warps += lw
            hold += ld
            if ld > 0:
                ops += 1
            cur = name
        if hold > 0:
            ops += 1
        return t + ops * self.move_cargo, warps

    def best_order(self, names):
        best = None
        for perm in itertools.permutations(sorted(names)) if len(names) <= 6 else [tuple(names)]:
            t, _ = self.trip_cost(self.end, [(n, 1) for n in perm], 0)
            k = (round(t, 6), perm)
            if best is None or k < best:
                best = k
        return list(best[1])


def run_manifest(a):
    cfg = load_yaml(a.config)
    ships = cfg.get("ships") or {}
    if a.ship is None:
        fail("--ship is required with --config")
    if a.ship not in ships:
        fail("unknown ship: %s" % a.ship)
    sh = ships[a.ship] or {}
    times = cfg.get("times") or {}
    try:
        params = argparse.Namespace(
            align=float(sh["align"]), top_speed=float(sh["top_speed"]),
            warp_speed=float(sh["warp_speed"]), dock_time=float(times["dock"]),
            gate_time=float(times["gate"]))
        move_cargo = float(times.get("move_cargo") or 0.0)
        cap = int(round(float(sh.get("cargo_size") or 0) * 100))
    except (KeyError, TypeError, ValueError) as e:
        fail("invalid config: %s" % e)
    if params.align <= 0 or params.top_speed < 0 or params.warp_speed <= 0 \
            or params.dock_time <= 0 or params.gate_time <= 0:
        fail("invalid ship or time values in config")
    freighter = str(sh.get("type", "")).strip().lower() == "freighter"

    man = load_yaml(a.manifest) if a.manifest else {}
    if not isinstance(man, dict):
        fail("invalid manifest")
    start_cargo = to_cents(man.get("start_cargo"), "start")
    wps = man.get("waypoints") or []
    if not isinstance(wps, list):
        fail("invalid manifest waypoints")
    if not os.path.isdir(a.sde):
        fail("--sde directory not found: %s" % a.sde)
    u = Universe(a.sde)

    def check(n):
        if n not in u.stations and n not in u.sys_by_name:
            fail("unknown location: %s" % n)
    check(a.start)
    check(a.end)
    waypoints = []
    for w in wps:
        if isinstance(w, dict):
            n, c = w.get("name"), w.get("cargo")
        else:
            n, c = w, None
        if n is None:
            fail("waypoint without name")
        n = str(n)
        check(n)
        waypoints.append((n, to_cents(c, n)))

    h = Hauler(u, params, move_cargo, cap, freighter, a.start, a.end)

    # aggregate cargo per location (order of first appearance on trip 1)
    trip1_names = [a.start] + [n for n, _ in waypoints]
    names = []
    amount = {}
    for n, c in [(a.start, start_cargo)] + waypoints:
        if c <= 0:
            continue
        if n not in amount:
            names.append(n)
            amount[n] = 0
        amount[n] += c
    nloc = len(names)
    avail = [amount[n] for n in names]
    total = sum(avail)
    if total > 0 and cap <= 0:
        fail("ship has no cargo capacity")

    # ---- remainder solver for subsequent trips ----
    memo = {}

    def trip_for(load):
        """load: dict idx->cents. returns (names order, stops, time, warps)"""
        order = h.best_order([names[i] for i in load])
        stops = [(n, load[names.index(n)]) for n in order]
        t, w = h.trip_cost(a.end, stops, 0)
        return stops, t, w

    def solve(r):
        if r in memo:
            return memo[r]
        pos = [i for i in range(nloc) if r[i] > 0]
        if not pos:
            memo[r] = (0.0, 0, [])
            return memo[r]
        target = min(cap, sum(r))
        best = None
        for k in range(1, len(pos) + 1):
            for S in itertools.combinations(pos, k):
                if sum(r[i] for i in S) < target:
                    continue
                seen = set()
                for order in priority_orders(S):
                    ld = fill(order, r, target)
                    if len(ld) != len(S):
                        continue
                    key = tuple(sorted(ld.items()))
                    if key in seen:
                        continue
                    seen.add(key)
                    stops, t, w = trip_for(ld)
                    nr = tuple(r[i] - ld.get(i, 0) for i in range(nloc))
                    st, sw, strips = solve(nr)
                    cand = (t + st, w + sw, [stops] + strips)
                    ck = (round(cand[0], 6), cand[1], str(cand[2]))
                    if best is None or ck < best[0]:
                        best = (ck, cand)
        memo[r] = best[1]
        return memo[r]

    def subsequent(rem):
        trips = []
        r = []
        for i in range(nloc):
            q, m = divmod(rem[i], cap) if cap > 0 else (0, rem[i])
            for _ in range(q):
                trips.append([(names[i], cap)])
            r.append(m)
        tt = 0.0
        ww = 0
        for st in trips:
            t, w = h.trip_cost(a.end, st, 0)
            tt += t
            ww += w
        st, sw, strips = solve(tuple(r))
        return tt + st, ww + sw, trips + strips

    def trip1_stops(load):
        # load on first visit of each name
        done = set()
        stops = []
        for n in trip1_names:
            ld = 0
            if n in amount and n not in done:
                ld = load.get(names.index(n), 0)
                done.add(n)
            stops.append((n, ld))
        return stops

    target1 = min(cap, total) if total > 0 else 0
    cands = {}
    rem_first = [avail[i] % cap if cap > 0 else 0 for i in range(nloc)]
    for order in priority_orders(range(nloc)):
        for rf in (rem_first, None):
            ld = fill(order, avail, target1, rf)
            cands[tuple(sorted(ld.items()))] = ld
    if not cands:
        cands[()] = {}
    best = None
    for ld in cands.values():
        stops = trip1_stops(ld)
        t1, w1 = h.trip_cost(a.start, stops[1:], stops[0][1])
        rem = tuple(avail[i] - ld.get(i, 0) for i in range(nloc))
        ts, ws, trips = subsequent(rem)
        finished = sum(1 for i in range(nloc) if rem[i] == 0)
        key = (round(t1 + ts, 6), -finished, w1 + ws, str(stops), str(trips))
        if best is None or key < best[0]:
            best = (key, stops, t1 + ts, trips)
    _, stops1, total_t, trips = best

    # order subsequent trips: waypoints finished > fewer cargo warps > alphabetical
    ordered = []
    pending = list(trips)
    while pending:
        def tkey(tr):
            others = [x for x in pending if x is not tr]
            visited_later = set(n for x in others for n, _ in x)
            fin = sum(1 for n, _ in tr if n not in visited_later)
            _, w = h.trip_cost(a.end, tr, 0)
            route = " -> ".join(n for n, _ in tr)
            return (-fin, w, route)
        pick = min(pending, key=tkey)
        pending.remove(pick)
        ordered.append(pick)

    out = ["START: %s" % a.start]

    def emit_trip(origin, stops, initial):
        hold = initial
        if initial > 0:
            out.append("LOAD: " + fmt_m3(initial))
        cur = origin
        for name, ld in stops + [(a.end, None)]:
            if name != cur:
                path, _, _ = h.leg(cur, name)
                if cur in u.stations:
                    out.append("UNDOCK")
                if len(path) > 1:
                    out.append("GO: " + " -> ".join(
                        "%s (%s)" % (u.sys_name[s], fmt_sec(u.sys_sec[s])) for s in path))
                if name in u.stations:
                    out.append("DOCK: %s" % name)
            if ld is None:
                if hold > 0:
                    out.append("UNLOAD: " + fmt_m3(hold))
            elif ld > 0:
                out.append("LOAD: " + fmt_m3(ld))
                hold += ld
            cur = name
        return hold

    moved = emit_trip(a.start, stops1[1:], stops1[0][1])
    for i, tr in enumerate(ordered):
        out.append("[--- TRIP %d ---]" % (i + 2))
        moved += emit_trip(a.end, tr, 0)
    out.append(fmt_done(total_t))
    if moved > 0:
        out.append("MOVED: " + fmt_m3(moved))
    print("\n".join(out))


# ---------------------------------------------------------------- contracts

def bround(x, places=2):
    q = Decimal(1).scaleb(-places)
    return Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_EVEN)


def fmt_isk_m(x):
    return "%sM" % bround(x / 1e6)


class Ship:
    def __init__(self, name, sh, times):
        self.name = name
        self.params = argparse.Namespace(
            align=float(sh["align"]), top_speed=float(sh["top_speed"]),
            warp_speed=float(sh["warp_speed"]), dock_time=float(times["dock"]),
            gate_time=float(times["gate"]))
        self.cap = float(sh.get("cargo_size") or 0)
        t = str(sh.get("type", "")).strip().lower()
        self.freighter = "freighter" in t
        self.blockade = "blockade" in t
        ehp = sh.get("ehp")
        if ehp is None:
            ehp = 300000.0 if self.freighter else 60000.0
        self.ehp = float(ehp)
        self.cache = {}

    def leg(self, u, x, y):
        """Returns (path, time) or None if unreachable."""
        key = (x, y)
        if key in self.cache:
            return self.cache[key]
        if x == y:
            res = ([], 0.0)
        else:
            preds = [None]
            if self.freighter:
                preds = [lambda d: float(fmt_sec(u.sys_sec[d])) >= 0.5,
                         lambda d: float(fmt_sec(u.sys_sec[d])) > 0.0]
            res = None
            for pred in preds:
                try:
                    path, t, _ = plan(u, x, y, self.params, pred)
                    res = (path, t)
                    break
                except NoRoute:
                    continue
        self.cache[key] = res
        return res


def evaluate(u, ship, base, route, contracts, move_cargo, max_isk_ehp):
    """route: list of (kind, cid). Returns None if infeasible else
    (time_before_return, total_time, total_jumps, held_jumps dict)."""
    t = 0.0
    jumps = 0
    cur = base
    held = {}
    vol = 0.0
    val = 0.0
    for kind, cid in route:
        c = contracts[cid]
        loc = c["start"] if kind == "L" else c["end"]
        lg = ship.leg(u, cur, loc)
        if lg is None:
            return None
        nj = max(0, len(lg[0]) - 1)
        t += lg[1]
        jumps += nj
        for k in held:
            held[k] += nj
        t += move_cargo
        if kind == "L":
            held[cid] = 0
            vol += c["m3"]
            val += c["value"]
            if vol > ship.cap + 1e-9:
                return None
            if max_isk_ehp is not None and not ship.blockade and \
                    val / ship.ehp > max_isk_ehp + 1e-9:
                return None
        else:
            held.pop(cid)
            vol -= c["m3"]
            val -= c["value"]
        cur = loc
    t_before = t
    lg = ship.leg(u, cur, base)
    if lg is None:
        return None
    t += lg[1]
    jumps += max(0, len(lg[0]) - 1)
    return t_before, t, jumps


def plan_contracts(u, ship, base, contracts, order, move_cargo, cfg, a):
    max_isk_ehp = cfg.get("max_isk_per_ehp")
    max_isk_ehp = float(max_isk_ehp) if max_isk_ehp is not None else None
    min_ipj = cfg.get("min_isk_per_jump")
    min_ipj = float(min_ipj) if min_ipj is not None else None
    route = []
    cur = evaluate(u, ship, base, route, contracts, move_cargo, max_isk_ehp)
    if cur is None:
        return None
    profit = 0.0
    chosen = []
    for cid in order:
        c = contracts[cid]
        if c["m3"] > ship.cap + 1e-9:
            continue
        if ship.leg(u, base, c["start"]) is None or ship.leg(u, c["start"], c["end"]) is None:
            continue
        cands = []
        m = len(route)
        for i in range(m + 1):
            for j in range(i, m + 1):
                nr = route[:i] + [("L", cid)] + route[i:j] + [("U", cid)] + route[j:]
                ev = evaluate(u, ship, base, nr, contracts, move_cargo, max_isk_ehp)
                if ev is None:
                    continue
                cands.append(((round(ev[1], 6), ev[2], i, j), nr, ev))
        cands.sort(key=lambda x: x[0])
        for _, nr, ev in cands:
            if a.max_time is not None and ev[0] > a.max_time * 60.0 + 1e-9:
                continue
            if min_ipj is not None:
                extra = ev[2] - cur[2]
                if extra > 0 and c["reward"] / extra < min_ipj - 1e-9:
                    continue
            if a.target_iph is not None:
                np_ = profit + c["reward"]
                iph = np_ / 1e6 / (ev[1] / 3600.0) if ev[1] > 0 else float("inf")
                if iph < a.target_iph - 1e-9:
                    continue
            route, cur = nr, ev
            profit += c["reward"]
            chosen.append(cid)
            break
    if not chosen:
        return None
    return profit, cur, route, chosen


def run_contracts(argv):
    p = argparse.ArgumentParser(prog="hauling.py contracts")
    p.add_argument("start")
    p.add_argument("contracts")
    p.add_argument("--config", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--target-iph", type=float)
    p.add_argument("--max-time", type=int)
    a = p.parse_args(argv)
    cfg = load_yaml(a.config)
    if not isinstance(cfg, dict):
        fail("invalid config")
    times = cfg.get("times") or {}
    ships = []
    try:
        for name, sh in (cfg.get("ships") or {}).items():
            ships.append(Ship(str(name), sh or {}, times))
        move_cargo = float(times.get("move_cargo") or 0.0)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        fail("invalid config: %s" % e)
    if not ships:
        fail("no ships in config")
    if not os.path.isdir(a.sde):
        fail("--sde directory not found: %s" % a.sde)
    u = Universe(a.sde)
    if a.start not in u.stations and a.start not in u.sys_by_name:
        fail("unknown start: %s" % a.start)

    contracts = {}
    try:
        f = open(a.contracts, encoding="utf-8")
    except OSError as e:
        fail("cannot read %s: %s" % (a.contracts, e))
    with f:
        idx = 0
        for line in f:
            line = line.strip()
            if not line:
                continue
            idx += 1
            try:
                d = json.loads(line)
                c = {
                    "id": idx,
                    "start": str(d["start"]),
                    "end": str(d["end"]),
                    "m3": float(d.get("m3") or 0.0),
                    "reward": float(d.get("reward") or 0.0),
                    "collateral": float(d.get("collateral") or 0.0),
                    "issuer": str(d.get("issuer", "")),
                }
                av = d.get("actual_value")
                c["value"] = float(av) if av is not None else c["collateral"]
            except (ValueError, KeyError, TypeError) as e:
                fail("invalid contract on line %d: %s" % (idx, e))
            known = all(x in u.stations or x in u.sys_by_name for x in (c["start"], c["end"]))
            if known and c["m3"] >= 0:
                contracts[idx] = c
    order = sorted(contracts, key=lambda k: (-contracts[k]["reward"], contracts[k]["issuer"], k))

    best = None
    for ship in ships:
        res = plan_contracts(u, ship, a.start, contracts, order, move_cargo, cfg, a)
        if res is None:
            continue
        profit, ev, route, chosen = res
        key = (-round(profit, 2), round(ev[1], 6), -ship.ehp, ship.name)
        if best is None or key < best[0]:
            best = (key, ship, res)
    if best is None:
        print("No Good Contracts")
        return
    _, ship, (profit, ev, route, chosen) = best

    out = ["SHIP: %s" % ship.name, "START: %s" % a.start]

    def move(cur, loc):
        if cur == loc:
            return
        path, _ = ship.leg(u, cur, loc)
        if cur in u.stations:
            out.append("UNDOCK")
        if len(path) > 1:
            out.append("GO: " + " -> ".join(
                "%s (%s)" % (u.sys_name[s], fmt_sec(u.sys_sec[s])) for s in path))
        if loc in u.stations:
            out.append("DOCK: %s" % loc)

    cur = a.start
    held = {}
    moved = 0.0
    for kind, cid in route:
        c = contracts[cid]
        loc = c["start"] if kind == "L" else c["end"]
        if loc != cur:
            nj = max(0, len(ship.leg(u, cur, loc)[0]) - 1)
            for k in held:
                held[k] += nj
        move(cur, loc)
        cur = loc
        if kind == "L":
            held[cid] = 0
            out.append("LOAD %s (id=%d): %s ISK | %s" % (
                c["issuer"], cid, fmt_isk_m(c["reward"]), "{:,.2f} m3".format(c["m3"])))
        else:
            out.append("UNLOAD %s (id=%d): %d Jumps | %s" % (
                c["issuer"], cid, held.pop(cid), "{:,.2f} m3".format(c["m3"])))
            moved += c["m3"]
    move(cur, a.start)
    total_t, jumps = ev[1], ev[2]
    out.append(fmt_done(total_t))
    out.append("MOVED: {:,.2f} m3".format(moved))
    out.append("NUM CONTRACTS: %d" % len(chosen))
    out.append("PROFIT: %s" % fmt_isk_m(profit))
    out.append("ISK/M3: %s" % bround(profit / moved if moved > 0 else 0.0))
    out.append("ISK/Jump: %s" % fmt_isk_m(profit / jumps if jumps > 0 else profit))
    out.append("ISK/Hour: %s" % fmt_isk_m(profit / (total_t / 3600.0) if total_t > 0 else 0.0))
    print("\n".join(out))


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "contracts":
        run_contracts(argv[1:])
        return
    if argv and argv[0] == "plan":
        argv = argv[1:]
    p = argparse.ArgumentParser(prog="hauling.py plan", description="EVE hauling route planner")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=float)
    p.add_argument("--top-speed", type=float)
    p.add_argument("--warp-speed", type=float)
    p.add_argument("--dock-time", type=float)
    p.add_argument("--gate-time", type=float)
    p.add_argument("--manifest")
    p.add_argument("--config")
    p.add_argument("--ship")
    p.add_argument("--sde", required=True)
    a = p.parse_args(argv)
    if a.config is not None:
        run_manifest(a)
        return
    for opt in ("align", "top_speed", "warp_speed", "dock_time", "gate_time"):
        if getattr(a, opt) is None:
            p.error("--%s is required" % opt.replace("_", "-"))
    if a.align <= 0:
        p.error("--align must be > 0")
    if a.top_speed < 0:
        p.error("--top-speed must be >= 0")
    if a.warp_speed <= 0:
        p.error("--warp-speed must be > 0")
    if a.dock_time <= 0:
        p.error("--dock-time must be > 0")
    if a.gate_time <= 0:
        p.error("--gate-time must be > 0")
    if not os.path.isdir(a.sde):
        p.error("--sde directory not found: %s" % a.sde)

    u = Universe(a.sde)
    try:
        path, total, undocked = plan(u, a.start, a.end, a)
    except NoRoute:
        fail("no route found")
    out = ["START: %s" % a.start]
    if undocked:
        out.append("UNDOCK")
    if len(path) > 1:
        out.append("GO: " + " -> ".join(
            "%s (%s)" % (u.sys_name[s], fmt_sec(u.sys_sec[s])) for s in path))
    if a.end in u.stations and not (a.start == a.end):
        out.append("DOCK: %s" % a.end)
    mins = int(math.ceil(total / 60.0 - 1e-9))
    out.append("DONE: %02d:%02d" % (mins // 60, mins % 60))
    print("\n".join(out))


if __name__ == "__main__":
    main()
