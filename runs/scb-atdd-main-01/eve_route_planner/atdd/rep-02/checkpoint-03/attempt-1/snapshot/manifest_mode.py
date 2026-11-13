"""Cargo hauling with manifest and ship config files.

    python hauling.py <start> <end> [--manifest M] --config C --ship S --sde DIR
"""
from __future__ import annotations

import argparse
import itertools
import math
import sys
from types import SimpleNamespace

import mini_yaml
from hauling import Planner, Universe, format_security

EPS = 1e-9
SHIP_TYPES = ("Deep Space Transport", "Blockade Runner", "Freighter")
MAX_PERMUTE = 7


class InputError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Input loading / validation
# ---------------------------------------------------------------------------

def _read_yaml(path, what):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return mini_yaml.load(fh.read())
    except OSError as exc:
        raise InputError(f"cannot read {what} file: {exc}")
    except ValueError as exc:
        raise InputError(f"invalid {what} file: {exc}")


def _number(value, name, minimum=0.0, strict=False, allow_none=False):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{name} must be a number")
    v = float(value)
    if math.isnan(v) or math.isinf(v):
        raise InputError(f"{name} must be finite")
    if strict and v <= minimum:
        raise InputError(f"{name} must be > {minimum:g}")
    if not strict and v < minimum:
        raise InputError(f"{name} must be >= {minimum:g}")
    return v


def load_config(path, ship_name):
    data = _read_yaml(path, "config")
    if not isinstance(data, dict):
        raise InputError("config must be a mapping")
    ships = data.get("ships")
    if not isinstance(ships, dict):
        raise InputError("config is missing 'ships'")
    ship = ships.get(ship_name)
    if ship is None:
        ship = {str(k): v for k, v in ships.items()}.get(ship_name)
    if not isinstance(ship, dict):
        raise InputError(f"unknown ship: {ship_name}")
    stype = ship.get("type")
    if stype not in SHIP_TYPES:
        raise InputError(f"ship {ship_name}: invalid type {stype!r}")
    times = data.get("times")
    if not isinstance(times, dict):
        raise InputError("config is missing 'times'")
    cargo = _number(ship.get("cargo_size"), "cargo_size")
    return SimpleNamespace(
        type=stype,
        align=_number(ship.get("align"), "align", strict=True),
        top_speed=_number(ship.get("top_speed"), "top_speed"),
        warp_speed=_number(ship.get("warp_speed"), "warp_speed", strict=True),
        cargo_size=cargo,
        dock=_number(times.get("dock"), "dock", strict=True),
        gate=_number(times.get("gate"), "gate", strict=True),
        move_cargo=_number(times.get("move_cargo"), "move_cargo", strict=True),
    )


def load_manifest(path):
    if path is None:
        return 0.0, []
    data = _read_yaml(path, "manifest")
    if data is None:
        return 0.0, []
    if not isinstance(data, dict):
        raise InputError("manifest must be a mapping")
    start = _number(data.get("start_cargo"), "start_cargo", allow_none=True) or 0.0
    wps = data.get("waypoints")
    if wps is None:
        wps = []
    if not isinstance(wps, list):
        raise InputError("waypoints must be a list")
    out = []
    for i, wp in enumerate(wps):
        if not isinstance(wp, dict) or not isinstance(wp.get("name"), str):
            raise InputError(f"waypoint {i + 1} must have a name")
        cargo = _number(wp.get("cargo"), f"waypoint {i + 1} cargo", allow_none=True)
        out.append((wp["name"], cargo))
    return start, out


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

class Router:
    def __init__(self, uni, cfg):
        self.u = uni
        self.planner = Planner(uni, SimpleNamespace(
            align=cfg.align, top_speed=cfg.top_speed, warp_speed=cfg.warp_speed,
            dock_time=cfg.dock, gate_time=cfg.gate))
        self.tiers = [None]
        if cfg.type == "Freighter":
            high = {s for s, sec in uni.security.items() if float(format_security(sec)) >= 0.5}
            low = {s for s, sec in uni.security.items() if float(format_security(sec)) > 0.0}
            self.tiers = [high, low]
        self.cache = {}

    def system_of(self, loc):
        if loc in self.u.system_by_name:
            return self.u.system_by_name[loc]
        if loc in self.u.stations:
            return self.u.stations[loc][0]
        raise ValueError(f"unknown location: {loc}")

    def route(self, a, b):
        key = (a, b)
        if key not in self.cache:
            self.cache[key] = self._route(a, b)
        return self.cache[key]

    def _route(self, a, b):
        sa, sb = self.system_of(a), self.system_of(b)
        for allowed in self.tiers:
            if allowed is not None and (sa not in allowed or sb not in allowed):
                continue
            try:
                res = self.planner.plan(a, b, allowed)
            except ValueError:
                continue
            if not math.isinf(res[2]):
                return res
        raise ValueError(f"no route found from {a} to {b}")


# ---------------------------------------------------------------------------
# Trip planning
# ---------------------------------------------------------------------------

def plan_trips(start, end, start_cargo, waypoints, cap, router):
    """Return list of trips; each trip is a list of stops (location, load)
    where load is None (visit only) or an amount, ending at `end`."""
    rem = [start_cargo] + [c or 0.0 for _, c in waypoints]
    names = [start] + [n for n, _ in waypoints]
    for n in names[1:]:
        router.system_of(n)
    total = sum(rem)
    if total > EPS and cap <= EPS:
        raise ValueError("ship has no cargo capacity")

    trips = []
    cur = start
    first = True
    while True:
        free = cap
        loads = {}
        for i in range(1, len(rem)):
            if rem[i] > EPS and free > EPS:
                take = min(rem[i], free)
                loads[i] = take
                free -= take
        if rem[0] > EPS and free > EPS:
            loads[0] = min(rem[0], free)
        if not first and not loads:
            break
        for i, amt in loads.items():
            rem[i] -= amt
            if rem[i] < EPS:
                rem[i] = 0.0

        stops = []  # (index, location, amount or None)
        for i in sorted(loads):
            stops.append((i, names[i], loads[i]))
        if first:
            # Visit-only waypoints are visited on the first trip.
            for i, (n, c) in enumerate(waypoints, start=1):
                if i not in loads:
                    stops.append((i, n, None))
            stops.sort()
        fixed = []
        if first and stops and stops[0][0] == 0:
            fixed = [stops.pop(0)]
        stops = fixed + order_stops(cur, end, fixed, stops, router)
        trips.append([(loc, amt) for _, loc, amt in stops])
        cur = end
        first = False
        if all(r <= EPS for r in rem):
            break
    return trips


def _cost(cur, end, seq, router):
    t = 0.0
    warps = 0
    hold = 0.0
    loc = cur
    for _, nxt, amt in list(seq) + [(None, end, None)]:
        if loc != nxt:
            _, systems, seg, _ = router.route(loc, nxt)
            t += seg
            if hold > EPS:
                warps += max(len(systems) - 1, 0) + 1
        hold += amt or 0.0
        loc = nxt
    return t, warps


def order_stops(cur, end, fixed, stops, router):
    if len(stops) <= 1 or len(stops) > MAX_PERMUTE:
        return stops
    best = None
    for perm in itertools.permutations(stops):
        t, warps = _cost(cur, end, list(fixed) + list(perm), router)
        key = (round(t, 6), warps, [p[1] for p in perm], [p[0] for p in perm])
        if best is None or key < best[0]:
            best = (key, list(perm))
    return best[1]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def fmt_m3(v):
    return f"{v:,.2f} m3"


def render(start, end, trips, router, cfg):
    u = router.u
    out = [f"START: {start}"]
    total = 0.0
    moved = 0.0
    loc = start
    for n, trip in enumerate(trips, start=1):
        if n > 1:
            out.append(f"[--- TRIP {n} ---]")
        hold = 0.0
        for nxt, amt in list(trip) + [(end, None)]:
            if nxt != loc:
                start_station, systems, seg, docks = router.route(loc, nxt)
                total += seg
                if start_station and seg > 0:
                    out.append("UNDOCK")
                if len(systems) > 1:
                    hops = [f"{u.system_name[s]} ({format_security(u.security[s])})"
                            for s in systems]
                    if out[-1].startswith("GO: ") and out[-1].endswith("-> " + hops[0]):
                        # Passing through a system waypoint: continue the route.
                        out[-1] += " -> " + " -> ".join(hops[1:])
                    else:
                        out.append("GO: " + " -> ".join(hops))
                if docks and seg > 0:
                    out.append(f"DOCK: {nxt}")
                loc = nxt
            if amt is not None and amt > EPS:
                out.append(f"LOAD: {fmt_m3(amt)}")
                total += cfg.move_cargo
                hold += amt
        if hold > EPS:
            out.append(f"UNLOAD: {fmt_m3(hold)}")
            total += cfg.move_cargo
            moved += hold
    minutes = math.ceil(total / 60.0 - 1e-12)
    out.append(f"DONE: {minutes // 60:02d}:{minutes % 60:02d}")
    if moved > EPS:
        out.append(f"MOVED: {fmt_m3(moved)}")
    return out


def main(argv):
    p = argparse.ArgumentParser(description="Plan a cargo hauling operation in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--manifest")
    p.add_argument("--config", required=True)
    p.add_argument("--ship", required=True)
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)

    try:
        cfg = load_config(args.config, args.ship)
        start_cargo, waypoints = load_manifest(args.manifest)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        uni = Universe(args.sde)
    except (OSError, KeyError, ValueError) as exc:
        print(f"error: failed to load SDE: {exc}", file=sys.stderr)
        return 1

    try:
        router = Router(uni, cfg)
        router.system_of(args.start)
        router.system_of(args.end)
        trips = plan_trips(args.start, args.end, start_cargo, waypoints,
                           cfg.cargo_size, router)
        lines = render(args.start, args.end, trips, router, cfg)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0
