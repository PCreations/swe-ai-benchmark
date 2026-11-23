"""Cargo hauling mode: config (ships/times) + manifest (cargo pickups)."""
import itertools
import math
import os
import sys

import mini_yaml
from hauling import Planner, Universe, format_duration, resolve

SHIP_TYPES = {"deep space transport", "blockade runner", "freighter"}
EPS = 1e-9


class InputError(Exception):
    pass


# ------------------------------------------------------------------ inputs

def _num(value, what, strict=True, allow_none=False):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InputError(f"{what} must be a number")
    try:
        v = float(value)
    except ValueError:
        raise InputError(f"{what} must be a number")
    if not math.isfinite(v) or (v <= 0 if strict else v < 0):
        raise InputError(f"{what} must be {'>' if strict else '>='} 0")
    return v


def _load_yaml(path, what):
    if not os.path.isfile(path):
        raise InputError(f"{what} file not found: {path}")
    try:
        return mini_yaml.load_file(path)
    except (mini_yaml.YAMLError, ValueError, UnicodeDecodeError) as e:
        raise InputError(f"invalid {what} file: {e}")


def load_config(path, ship_name):
    data = _load_yaml(path, "config")
    if not isinstance(data, dict):
        raise InputError("config must be a mapping")
    ships = data.get("ships")
    if not isinstance(ships, dict):
        raise InputError("config is missing 'ships'")
    ship = ships.get(ship_name)
    if ship is None:
        for k, v in ships.items():
            if str(k).lower() == ship_name.lower():
                ship = v
                break
    if not isinstance(ship, dict):
        raise InputError(f"unknown ship: {ship_name}")
    times = data.get("times")
    if not isinstance(times, dict):
        raise InputError("config is missing 'times'")
    stype = str(ship.get("type", "")).strip()
    if stype.lower() not in SHIP_TYPES:
        raise InputError(f"invalid ship type: {stype}")
    cargo = _num(ship.get("cargo_size"), "cargo_size", strict=False)
    return {
        "type": stype.lower(),
        "align": _num(ship.get("align"), "align"),
        "top_speed": _num(ship.get("top_speed"), "top_speed", strict=False),
        "warp_speed": _num(ship.get("warp_speed"), "warp_speed"),
        "cargo": cargo,
        "dock": _num(times.get("dock"), "dock"),
        "gate": _num(times.get("gate"), "gate"),
        "move": _num(times.get("move_cargo"), "move_cargo"),
    }


def load_manifest(path, uni):
    if path is None:
        return 0.0, []
    data = _load_yaml(path, "manifest")
    if data is None:
        return 0.0, []
    if not isinstance(data, dict):
        raise InputError("manifest must be a mapping")
    start_cargo = _num(data.get("start_cargo"), "start_cargo", strict=False,
                       allow_none=True) or 0.0
    wps = data.get("waypoints") or []
    if not isinstance(wps, list):
        raise InputError("waypoints must be a list")
    waypoints = []
    for i, wp in enumerate(wps):
        if isinstance(wp, str):
            wp = {"name": wp, "cargo": None}
        if not isinstance(wp, dict) or wp.get("name") is None:
            raise InputError(f"waypoint {i + 1} is missing a name")
        loc = resolve(uni, str(wp["name"]))
        if loc is None:
            raise InputError(f"unknown waypoint location: {wp['name']}")
        cargo = _num(wp.get("cargo"), f"waypoint {i + 1} cargo", strict=False,
                     allow_none=True)
        waypoints.append((loc, cargo))
    return start_cargo, waypoints


# ------------------------------------------------------------------ routing

def _loc_key(loc):
    return (loc["kind"], loc["name"])


class Router:
    def __init__(self, uni, ship):
        self.uni = uni
        self.ship = ship
        self.freighter = ship["type"] == "freighter"
        self.cache = {}

    def _planner(self, allowed=None, penalty=None):
        s = self.ship
        return Planner(self.uni, s["align"], s["top_speed"], s["warp_speed"],
                       s["dock"], s["gate"], allowed=allowed, penalty=penalty)

    def _highsec(self, sid):
        return float(f"{self.uni.security[sid]:.1f}") >= 0.5

    def _lowsec(self, sid):
        return float(f"{self.uni.security[sid]:.1f}") > 0.0

    def route(self, a, b):
        key = (_loc_key(a), _loc_key(b))
        if key not in self.cache:
            path = total = None
            if self.freighter:
                ends = {a["system"], b["system"]}
                path, total = self._planner(
                    lambda s: s in ends or self._highsec(s)).plan(a, b)
                if path is None:
                    # low-sec only when unavoidable: cross as few low-sec
                    # systems as possible, never null-sec
                    path, total = self._planner(
                        lambda s: s in ends or self._lowsec(s),
                        lambda s: s not in ends and not self._highsec(s),
                    ).plan(a, b)
                if path is None:
                    path, total = self._planner(
                        penalty=lambda s: s not in ends
                        and not self._highsec(s)).plan(a, b)
            if path is None:
                path, total = self._planner().plan(a, b)
            self.cache[key] = (path, total)
        return self.cache[key]


# ------------------------------------------------------------------ hauling

def fmt_m3(v):
    return f"{v:,.2f} m3"


MAX_EXACT_STOPS = 10
MAX_PERMUTED_STOPS = 7
MAX_DP_STOPS = 12
EXACT_BUDGET = 300_000


class _TooBig(Exception):
    pass


def _r(v):
    return round(v, 6)


def _trip_options(rem, capacity):
    """All ways to fill one trip: list of per-stop load tuples.

    A trip visits a non-empty subset of stops that still hold cargo and loads
    something at each of them; at most one stop is partially emptied.
    """
    idx = [i for i, r in enumerate(rem) if r > EPS]
    opts = set()
    for mask in range(1, 1 << len(idx)):
        sub = [idx[j] for j in range(len(idx)) if mask >> j & 1]
        total = sum(rem[i] for i in sub)
        if total <= capacity + EPS:
            loads = [0.0] * len(rem)
            for i in sub:
                loads[i] = rem[i]
            opts.add(tuple(loads))
            continue
        for p in sub:  # p is the partially loaded stop
            others = total - rem[p]
            room = capacity - others
            if room <= EPS:
                continue
            loads = [0.0] * len(rem)
            for i in sub:
                loads[i] = rem[i]
            loads[p] = _r(room)
            opts.add(tuple(loads))
    return sorted(opts)


def _greedy_options(rem, capacity):
    """Fallback for very large manifests: fill the hold in manifest order."""
    loads = [0.0] * len(rem)
    room = capacity
    for i, r in enumerate(rem):
        if r > EPS and room > EPS:
            loads[i] = _r(min(r, room))
            room -= loads[i]
    return [tuple(loads)]


def plan_hauling(uni, ship, start, end, start_cargo, waypoints):
    router = Router(uni, ship)
    capacity = ship["cargo"]
    move_t = ship["move"]
    # pickup points: index 0 is the start location
    locs = [start] + [loc for loc, _ in waypoints]
    amounts = [_r(start_cargo or 0.0)] + [_r(c or 0.0) for _, c in waypoints]
    # waypoints without cargo operation are visited on the first trip
    plain = {i for i, (_, c) in enumerate(waypoints, 1) if not c or c <= EPS}

    if sum(amounts) > EPS and capacity <= EPS:
        raise InputError("ship has no cargo capacity")

    def leg(a, b):
        if _loc_key(a) == _loc_key(b):
            return [], 0.0
        path, t = router.route(a, b)
        if path is None:
            raise RouteError(f"no route from {a['name']} to {b['name']}")
        return path, t

    n_cargo = sum(1 for a in amounts if a > EPS)
    def _large_options(rem, cap):
        """Candidate fills for large manifests: fill the hold following a few
        sensible stop orders (farthest from the destination first, so the
        stops close to the destination are left for the later round trips;
        nearest to the start first; manifest order)."""
        idx = [i for i, r in enumerate(rem) if r > EPS]
        far_end = sorted(idx, key=lambda i: (
            -_r(leg_cost(locs[i], end)[0] + leg_cost(end, locs[i])[0]), i))
        near_end = sorted(idx, key=lambda i: (
            _r(leg_cost(locs[i], end)[0] + leg_cost(end, locs[i])[0]), i))
        near_start = sorted(idx, key=lambda i: (
            _r(leg_cost(start, locs[i])[0]), i))
        opts = set()
        for order in (far_end, near_end, near_start, idx):
            loads = [0.0] * len(rem)
            room = cap
            for i in order:
                if room <= EPS:
                    break
                loads[i] = _r(min(rem[i], room))
                room -= loads[i]
            opts.add(tuple(loads))
        return sorted(opts)

    options = _trip_options if n_cargo <= MAX_EXACT_STOPS else _large_options

    trip_cache = {}
    order_cache = {}

    def leg_cost(a, b):
        """(time, warps) between two locations."""
        if _loc_key(a) == _loc_key(b):
            return 0.0, 0
        path, t = leg(a, b)
        return t, max(len(path) - 1, 1)

    def best_order(first, visit, loaded):
        """Fastest order to visit the stops of a trip.

        Ties: fewer warps with cargo in the hold, then alphabetical order of
        the stop names.
        """
        key = (first, visit, loaded)
        if key in order_cache:
            return order_cache[key]
        origin = start if first else end
        if len(visit) <= 1:
            order_cache[key] = list(visit)
            return order_cache[key]
        loaded = set(loaded)
        if len(visit) <= MAX_PERMUTED_STOPS:
            candidates = itertools.permutations(visit)
        elif len(visit) <= MAX_DP_STOPS:
            candidates = [_dp_order(origin, visit, loaded)]
        else:
            candidates = [_improve(origin, _nearest_order(origin, visit),
                                   loaded)]
        best_key, best = None, None
        for perm in candidates:
            t = 0.0
            warps = 0
            holding = False
            cur = origin
            for i in perm:
                lt, w = leg_cost(cur, locs[i])
                t += lt
                if holding:
                    warps += w
                cur = locs[i]
                if i in loaded:
                    holding = True
            lt, w = leg_cost(cur, end)
            t += lt
            if holding:
                warps += w
            k = (_r(t), warps, [locs[i]["name"] for i in perm])
            if best_key is None or k < best_key:
                best_key, best = k, list(perm)
        order_cache[key] = best
        return best

    def _order_key(origin, perm, loaded):
        t = 0.0
        warps = 0
        holding = False
        cur = origin
        for i in perm:
            lt, w = leg_cost(cur, locs[i])
            t += lt
            if holding:
                warps += w
            cur = locs[i]
            if i in loaded:
                holding = True
        lt, w = leg_cost(cur, end)
        t += lt
        if holding:
            warps += w
        return (_r(t), warps, [locs[i]["name"] for i in perm])

    def _dp_order(origin, visit, loaded):
        """Exact fastest visiting order (Held-Karp, solved backwards so the
        warps-with-cargo and alphabetical tie-breaks stay exact)."""
        n = len(visit)
        names = [locs[i]["name"] for i in visit]
        is_loaded = [i in loaded for i in visit]
        load_mask = 0
        for k in range(n):
            if is_loaded[k]:
                load_mask |= 1 << k
        cost = [[leg_cost(locs[a], locs[b]) for b in visit] for a in visit]
        to_end = [leg_cost(locs[a], end) for a in visit]
        full = (1 << n) - 1
        # f[mask][last] = (time, warps, names suffix, order suffix) to finish
        # after having visited `mask`, currently at stop `last`
        f = [None] * (1 << n)
        f[full] = [None] * n
        holding_full = load_mask != 0
        for k in range(n):
            lt, w = to_end[k]
            f[full][k] = (lt, w if holding_full else 0, (), ())
        for mask in range(full - 1, 0, -1):
            row = [None] * n
            holding = bool(mask & load_mask)
            for last in range(n):
                if not mask >> last & 1:
                    continue
                best_k = None
                for j in range(n):
                    if mask >> j & 1:
                        continue
                    sub = f[mask | 1 << j][j]
                    lt, w = cost[last][j]
                    cand = (sub[0] + lt, sub[1] + (w if holding else 0),
                            (names[j],) + sub[2], (j,) + sub[3])
                    if best_k is None or (_r(cand[0]), cand[1], cand[2]) < (
                            _r(best_k[0]), best_k[1], best_k[2]):
                        best_k = cand
                row[last] = best_k
            f[mask] = row
        best_k = None
        for j in range(n):
            sub = f[1 << j][j]
            lt, w = leg_cost(origin, locs[visit[j]])
            cand = (sub[0] + lt, sub[1], (names[j],) + sub[2],
                    (j,) + sub[3])
            if best_k is None or (_r(cand[0]), cand[1], cand[2]) < (
                    _r(best_k[0]), best_k[1], best_k[2]):
                best_k = cand
        return tuple(visit[k] for k in best_k[3])

    def _improve(origin, perm, loaded):
        """Local search (relocate a stop / reverse a segment) on an order."""
        perm = list(perm)
        best_k = _order_key(origin, perm, loaded)
        improved = True
        while improved:
            improved = False
            n = len(perm)
            for a in range(n):
                for b in range(n):
                    if a == b:
                        continue
                    cand = perm[:]
                    x = cand.pop(a)
                    cand.insert(b, x)
                    k = _order_key(origin, cand, loaded)
                    if k < best_k:
                        best_k, perm, improved = k, cand, True
                for b in range(a + 2, n + 1):
                    cand = perm[:a] + perm[a:b][::-1] + perm[b:]
                    k = _order_key(origin, cand, loaded)
                    if k < best_k:
                        best_k, perm, improved = k, cand, True
        return tuple(perm)

    def _nearest_order(origin, visit):
        left = list(visit)
        out = []
        cur = origin
        while left:
            nxt_i = min(left, key=lambda i: (leg_cost(cur, locs[i])[0], i))
            left.remove(nxt_i)
            out.append(nxt_i)
            cur = locs[nxt_i]
        return tuple(out)

    def trip(first, loads):
        """(time, warps with cargo, steps) of one trip."""
        key = (first, loads)
        if key in trip_cache:
            return trip_cache[key]
        visit = best_order(first, tuple(
            i for i in range(len(locs))
            if loads[i] > EPS or (first and i in plain)),
            tuple(i for i in range(len(locs)) if loads[i] > EPS))
        cur = start if first else end
        t = 0.0
        warps = 0
        hold = 0.0
        steps = []
        for i in visit:
            path, lt = leg(cur, locs[i])
            if hold > EPS and _loc_key(cur) != _loc_key(locs[i]):
                warps += max(len(path) - 1, 1)
            t += lt
            steps.append(("move", cur, locs[i], path))
            cur = locs[i]
            if loads[i] > EPS:
                steps.append(("load", loads[i]))
                hold += loads[i]
                t += move_t
        path, lt = leg(cur, end)
        if hold > EPS and _loc_key(cur) != _loc_key(end):
            warps += max(len(path) - 1, 1)
        t += lt
        steps.append(("move", cur, end, path))
        if hold > EPS:
            steps.append(("unload", hold))
            t += move_t
        trip_cache[key] = (t, warps, steps)
        return trip_cache[key]

    def nxt(rem, loads):
        return tuple(_r(r - l) if r - l > EPS else 0.0
                     for r, l in zip(rem, loads))

    best_cache = {}
    budget = [EXACT_BUDGET]

    def best(rem, first):
        """Minimal remaining time from this state."""
        key = (rem, first)
        if key in best_cache:
            return best_cache[key]
        if all(r <= EPS for r in rem):
            res = trip(True, tuple(0.0 for _ in rem))[0] if first else 0.0
        else:
            res = math.inf
            for loads in options(rem, capacity):
                budget[0] -= 1
                if budget[0] < 0:
                    raise _TooBig()
                t = trip(first, loads)[0] + best(nxt(rem, loads), False)
                if t < res:
                    res = t
        best_cache[key] = res
        return res

    def finished(rem, loads):
        return sum(1 for r, l in zip(rem, loads)
                   if r > EPS and l > EPS and r - l <= EPS)

    def local_key(rem, first, loads):
        """Tie-break between equally fast choices for the next trip:
        waypoints finished > warps with cargo > alphabetical output."""
        t = trip(first, loads)
        return (-finished(rem, loads), t[1], render_trip(first, loads))

    def render_trip(first, loads):
        out = []
        for st in trip(first, loads)[2]:
            if st[0] == "move":
                _, a, b, path = st
                if _loc_key(a) == _loc_key(b):
                    continue
                if a["kind"] == "station":
                    out.append("UNDOCK")
                if len(path) > 1:
                    out.append("GO: " + " -> ".join(
                        uni.fmt_system(s) for s in path))
                if b["kind"] == "station":
                    out.append(f"DOCK: {b['name']}")
            elif st[0] == "load":
                out.append(f"LOAD: {fmt_m3(st[1])}")
            else:
                out.append(f"UNLOAD: {fmt_m3(st[1])}")
        return out

    init = tuple(amounts)
    chosen = []
    rem, first = init, True
    try:
        optimum = best(init, True)
        tol = 1e-6 * max(1.0, optimum)
        acc = 0.0
        while any(r > EPS for r in rem):
            cands = []
            for loads in options(rem, capacity):
                t = acc + trip(first, loads)[0]
                after = nxt(rem, loads)
                if t + best(after, False) <= optimum + tol:
                    cands.append(loads)
            loads = min(cands, key=lambda l: local_key(rem, first, l))
            acc += trip(first, loads)[0]
            chosen.append(loads)
            rem, first = nxt(rem, loads), False
    except _TooBig:
        # too many combinations: greedily pick the fastest trip that fills
        # the hold the most, then the regular tie-breaks
        chosen = []
        rem, first = init, True
        while any(r > EPS for r in rem):
            def greedy_key(l):
                return ((-_r(sum(l)), trip(first, l)[0])
                        + local_key(rem, first, l))
            loads = min(options(rem, capacity), key=greedy_key)
            chosen.append(loads)
            rem, first = nxt(rem, loads), False
    if not chosen:
        chosen = [tuple(0.0 for _ in init)]

    def render(seq):
        out = [f"START: {start['name']}"]
        for n, loads in enumerate(seq):
            if n:
                out.append(f"[--- TRIP {n + 1} ---]")
            out.extend(render_trip(n == 0, loads))
        moved = sum(sum(l) for l in seq)
        return out, moved

    total = sum(trip(n == 0, loads)[0] for n, loads in enumerate(chosen))
    out, moved = render(chosen)
    out.append(f"DONE: {format_duration(total)}")
    if moved > EPS:
        out.append(f"MOVED: {fmt_m3(moved)}")
    return out



class RouteError(Exception):
    pass


def run_hauling(args):
    try:
        uni = Universe(args.sde)
        start = resolve(uni, args.start)
        if start is None:
            raise InputError(f"unknown start location: {args.start}")
        end = resolve(uni, args.end)
        if end is None:
            raise InputError(f"unknown end location: {args.end}")
        ship = load_config(args.config, args.ship)
        start_cargo, waypoints = load_manifest(args.manifest, uni)
        out = plan_hauling(uni, ship, start, end, start_cargo, waypoints)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except RouteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("\n".join(out))
    return 0
