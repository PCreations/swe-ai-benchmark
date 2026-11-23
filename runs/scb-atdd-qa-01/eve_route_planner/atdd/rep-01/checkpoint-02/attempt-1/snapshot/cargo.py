"""Cargo hauling mode: config (ships/times) + manifest (cargo pickups)."""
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

    def _planner(self, allowed=None):
        s = self.ship
        return Planner(self.uni, s["align"], s["top_speed"], s["warp_speed"],
                       s["dock"], s["gate"], allowed=allowed)

    def _highsec(self, sid):
        return float(f"{self.uni.security[sid]:.1f}") >= 0.5

    def route(self, a, b):
        key = (_loc_key(a), _loc_key(b))
        if key not in self.cache:
            path = total = None
            if self.freighter:
                ends = {a["system"], b["system"]}
                path, total = self._planner(
                    lambda s: s in ends or self._highsec(s)).plan(a, b)
            if path is None:
                path, total = self._planner().plan(a, b)
            self.cache[key] = (path, total)
        return self.cache[key]


# ------------------------------------------------------------------ hauling

def fmt_m3(v):
    return f"{v:,.2f} m3"


def allocate(stops, capacity):
    """Amounts to load at each stop (later stops have priority)."""
    alloc = [0.0] * len(stops)
    room = capacity
    for i in range(len(stops) - 1, -1, -1):
        rem = stops[i][1]
        if rem and rem > EPS and room > EPS:
            take = min(rem, room)
            alloc[i] = take
            room -= take
    return alloc


def plan_hauling(uni, ship, start, end, start_cargo, waypoints):
    router = Router(uni, ship)
    capacity = ship["cargo"]
    out = [f"START: {start['name']}"]
    total = 0.0
    moved = 0.0
    # pickup points: index 0 is the start location
    points = [[start, start_cargo]] + [[loc, c] for loc, c in waypoints]

    def remaining():
        return sum(p[1] or 0.0 for p in points)

    if remaining() > EPS and capacity <= EPS:
        raise InputError("ship has no cargo capacity")

    def move(cur, nxt):
        nonlocal total
        if _loc_key(cur) == _loc_key(nxt):
            return
        path, t = router.route(cur, nxt)
        if path is None:
            raise RouteError(f"no route from {cur['name']} to {nxt['name']}")
        if cur["kind"] == "station":
            out.append("UNDOCK")
        if len(path) > 1:
            out.append("GO: " + " -> ".join(uni.fmt_system(s) for s in path))
        if nxt["kind"] == "station":
            out.append(f"DOCK: {nxt['name']}")
        total += t

    trip = 1
    while True:
        if trip == 1:
            stops = [(i, p[0], p[1]) for i, p in enumerate(points)]
            cur = None
        else:
            stops = [(i, p[0], p[1]) for i, p in enumerate(points)
                     if p[1] and p[1] > EPS]
            out.append(f"[--- TRIP {trip} ---]")
            cur = end
        alloc = allocate([(s[1], s[2]) for s in stops], capacity)
        load = 0.0
        for (idx, loc, _), amount in zip(stops, alloc):
            if cur is None:
                cur = loc  # trip 1 starts at the start location
            else:
                move(cur, loc)
                cur = loc
            if amount > EPS:
                out.append(f"LOAD: {fmt_m3(amount)}")
                total += ship["move"]
                points[idx][1] -= amount
                load += amount
        move(cur, end)
        if load > EPS:
            out.append(f"UNLOAD: {fmt_m3(load)}")
            total += ship["move"]
            moved += load
        if remaining() <= EPS:
            break
        trip += 1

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
