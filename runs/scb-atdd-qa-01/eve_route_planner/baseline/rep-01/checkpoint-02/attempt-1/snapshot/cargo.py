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
MAX_PERM_STOPS = 7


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

    def seg(self, a, b):
        la, lb = self.locs[a], self.locs[b]
        if la == lb:
            return 0.0, None, False
        key = (la, lb)
        if key not in self._seg:
            res = None
            if self.freighter:
                uni = self.uni
                hs = lambda s: rounded_sec(uni.systems[s]["security"]) >= 0.5
                ls = lambda s: rounded_sec(uni.systems[s]["security"]) > 0.0
                res = H.plan(uni, la, lb, self.params, hs)
                if res is None:
                    res = H.plan(uni, la, lb, self.params, ls)
            else:
                res = H.plan(self.uni, la, lb, self.params)
            if res is None:
                H.fail(f"no route found from {self.name(a)} to {self.name(b)}")
            self._seg[key] = res
        return self._seg[key]

    def route_cost(self, origin, order, cargo_stops):
        t = 0.0
        cur = origin
        for s in order:
            t += self.seg(cur, s)[0]
            cur = s
        t += self.seg(cur, self.end)[0]
        n_loads = sum(1 for s in order if s in cargo_stops)
        if n_loads:
            t += self.move * (n_loads + 1)
        return t

    def trip(self, origin, stops, cargo_stops):
        """Best (time, order) for visiting `stops` from origin, ending at end."""
        stops = frozenset(stops)
        key = (origin, stops, frozenset(cargo_stops) & stops)
        if key in self._trip:
            return self._trip[key]
        fixed = []
        rest = sorted(stops)
        if origin in stops:
            fixed = [origin]
            rest = [s for s in rest if s != origin]
        if len(rest) > MAX_PERM_STOPS:
            perms = [tuple(rest)]
        else:
            perms = itertools.permutations(rest)
        best = None
        for p in perms:
            order = tuple(fixed) + tuple(p)
            t = self.route_cost(origin, order, cargo_stops)
            k = (round(t, 6), tuple(self.name(s) for s in order), order)
            if best is None or k < best[0]:
                best = (k, t, order)
        self._trip[key] = (best[1], best[2])
        return self._trip[key]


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
        t, order = h.trip(start, mandatory, cargo_ids)
        return [order]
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
        else:
            # greedy chain packing in list order
            groups, cur, room = [], set(), C
            for i in R:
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

    best = None
    for extra in candidates:
        trips = shuttles + extra
        if extra and not hall_ok(supply, trips, [C] * len(trips)):
            continue
        base = sum(h.trip(end, tr, cargo_ids)[0] for tr in trips)
        for idx, tr in enumerate(trips):
            first_stops = tr | frozenset(mandatory)
            t1, _ = h.trip(start, first_stops, cargo_ids)
            total = base - h.trip(end, tr, cargo_ids)[0] + t1
            n_wp = len([s for s in tr if s != start])
            key = (round(total, 6), -n_wp, sorted(h.name(s) for s in tr))
            if best is None or key < best[0]:
                best = (key, trips, idx)
    if best is None:
        H.fail("unable to plan cargo trips")
    _, trips, idx = best
    first = trips[idx] | frozenset(mandatory)
    others = trips[:idx] + trips[idx + 1:]

    def okey(tr):
        has_wp = any(s != start for s in tr)
        order = h.trip(end, tr, cargo_ids)[1]
        return (0 if has_wp else 1, -len(tr), tuple(h.name(s) for s in order))

    others.sort(key=okey)
    result = [h.trip(start, first, cargo_ids)[1]]
    result += [h.trip(end, tr, cargo_ids)[1] for tr in others]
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
                held += amt
        for s in stops + [h.end]:
            t, path, docks = h.seg(cur, s)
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
                held += amt
        if held > EPS:
            lines.append(f"UNLOAD: {fmt_m3(held)}")
            total += move
            moved += held
    lines.append(f"DONE: {H.fmt_time(total)}")
    if moved > EPS:
        lines.append(f"MOVED: {fmt_m3(moved)}")
    print("\n".join(lines))
