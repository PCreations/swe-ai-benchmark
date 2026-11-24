#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import deque

LY_IN_METERS = 9_460_730_472_580_800.0
POCHVEN_REGION_ID = 10000070
ZARZAKH_SYSTEM_ID = 30100000
KSPACE_MAX_REGION_ID = 11000000
FATIGUE_CAP = 300.0  # minutes
COOLDOWN_CAP = 30.0  # minutes
EPS = 1e-9


class PlanError(Exception):
    pass


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name + ".csv.bz2")
    if os.path.exists(path):
        return bz2.open(path, "rt", newline="", encoding="utf-8")
    plain = os.path.join(sde_dir, name + ".csv")
    if os.path.exists(plain):
        return open(plain, "rt", newline="", encoding="utf-8")
    raise PlanError(f"missing SDE file: {path}")


class System:
    __slots__ = ("id", "name", "pos", "security", "region_id", "stations")

    def __init__(self, sid, name, pos, security, region_id):
        self.id = sid
        self.name = name
        self.pos = pos
        self.security = security
        self.region_id = region_id
        self.stations = []

    @property
    def valid_destination(self):
        """Can a jump freighter jump into this system and dock?"""
        if not self.stations:
            return False
        if self.region_id == POCHVEN_REGION_ID or self.id == ZARZAKH_SYSTEM_ID:
            return False
        if self.region_id >= KSPACE_MAX_REGION_ID:
            return False
        return round(self.security, 1) < 0.5


def load_universe(sde_dir):
    systems = {}
    with _open_csv(sde_dir, "mapSolarSystems") as fh:
        for row in csv.DictReader(fh):
            sid = int(row["solarSystemID"])
            pos = (
                float(row["x"]) / LY_IN_METERS,
                float(row["y"]) / LY_IN_METERS,
                float(row["z"]) / LY_IN_METERS,
            )
            systems[sid] = System(
                sid,
                row["solarSystemName"],
                pos,
                float(row["security"]),
                int(row["regionID"]),
            )
    stations = {}
    with _open_csv(sde_dir, "staStations") as fh:
        for row in csv.DictReader(fh):
            sid = int(row["solarSystemID"])
            system = systems.get(sid)
            if system is None:
                continue
            name = row["stationName"]
            stations[name] = system
            system.stations.append(name)
    for system in systems.values():
        system.stations.sort()
    return systems, stations


# ---------------------------------------------------------------------------
# Jump graph
# ---------------------------------------------------------------------------

class JumpGraph:
    def __init__(self, systems, max_range):
        self.max_range = float(max_range)
        self.candidates = [s for s in systems.values() if s.valid_destination]
        self.grid = {}
        for s in self.candidates:
            self.grid.setdefault(self._cell(s.pos), []).append(s)
        self._cache = {}

    def _cell(self, pos):
        r = self.max_range
        return (math.floor(pos[0] / r), math.floor(pos[1] / r), math.floor(pos[2] / r))

    def neighbors(self, system):
        """Valid destination systems within range, as (system, distance)."""
        cached = self._cache.get(system.id)
        if cached is not None:
            return cached
        cx, cy, cz = self._cell(system.pos)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for other in self.grid.get((cx + dx, cy + dy, cz + dz), ()):
                        if other.id == system.id:
                            continue
                        d = math.dist(system.pos, other.pos)
                        if d <= self.max_range:
                            out.append((other, d))
        out.sort(key=lambda item: item[0].name)
        self._cache[system.id] = out
        return out

    def bfs(self, source):
        dist = {source.id: 0}
        queue = deque([source])
        while queue:
            u = queue.popleft()
            for v, _ in self.neighbors(u):
                if v.id not in dist:
                    dist[v.id] = dist[u.id] + 1
                    queue.append(v)
        return dist


# ---------------------------------------------------------------------------
# Fatigue model
# ---------------------------------------------------------------------------

def apply_jump(fatigue, cooldown, distance, reduction):
    """Return (new_fatigue, new_cooldown, waited) for a jump of `distance` LY
    taken from a state with the given fatigue and cooldown on arrival."""
    waited = max(cooldown, 0.0)
    fatigue = max(fatigue - waited, 0.0)
    cooldown = 0.0
    effective = distance * (100 - reduction) / 100.0
    if fatigue <= 0.0:
        new_fatigue = 10.0 * (1.0 + effective)
        new_cooldown = 1.0 + effective
    else:
        base = max(fatigue, 10.0)
        new_fatigue = base * (1.0 + effective)
        new_cooldown = base / 10.0
    new_fatigue = min(max(new_fatigue, 0.0), FATIGUE_CAP)
    new_cooldown = min(max(new_cooldown, 0.0), COOLDOWN_CAP)
    return new_fatigue, new_cooldown, waited


class Label:
    __slots__ = ("fatigue", "cooldown", "wait", "ly", "names", "legs")

    def __init__(self, fatigue, cooldown, wait, ly, names, legs):
        self.fatigue = fatigue
        self.cooldown = cooldown
        self.wait = wait
        self.ly = ly
        self.names = names  # tuple of jumped-to system names
        self.legs = legs  # tuple of (System, distance)

    def departure_fatigue(self):
        return max(self.fatigue - self.cooldown, 0.0)

    def dominates(self, other):
        return (
            self.cooldown <= other.cooldown
            and self.departure_fatigue() <= other.departure_fatigue()
            and self.wait <= other.wait
            and self.ly <= other.ly
            and self.names <= other.names
        )


LY_TIE = 1e-9


def ceil_minutes(value):
    return max(0, math.ceil(value - EPS))


def plan_route(graph, start, end, reduction):
    if start.id == end.id:
        return Label(0.0, 0.0, 0.0, 0.0, (), ())
    dist_from_end = graph.bfs(end)
    best_first = None
    for v, _ in graph.neighbors(start):
        if v.id in dist_from_end:
            hops = dist_from_end[v.id] + 1
            if best_first is None or hops < best_first:
                best_first = hops
    if best_first is None:
        raise PlanError("no route found between start and end")
    total_jumps = best_first

    layer = {start.id: (start, [Label(0.0, 0.0, 0.0, 0.0, (), ())])}
    for k in range(total_jumps):
        remaining = total_jumps - k - 1
        next_layer = {}
        for system, labels in layer.values():
            for v, d in graph.neighbors(system):
                if dist_from_end.get(v.id) != remaining:
                    continue
                for label in labels:
                    f, c, waited = apply_jump(label.fatigue, label.cooldown, d, reduction)
                    new = Label(
                        f,
                        c,
                        label.wait + waited,
                        label.ly + d,
                        label.names + (v.name,),
                        label.legs + ((v, d),),
                    )
                    entry = next_layer.get(v.id)
                    if entry is None:
                        next_layer[v.id] = (v, [new])
                        continue
                    bucket = entry[1]
                    best_ly = bucket[0].ly
                    if new.ly > best_ly + LY_TIE:
                        continue
                    if new.ly < best_ly - LY_TIE:
                        bucket[:] = [old for old in bucket if old.ly <= new.ly + LY_TIE]
                    if any(old.dominates(new) for old in bucket):
                        continue
                    bucket[:] = [old for old in bucket if not new.dominates(old)]
                    bucket.append(new)
                    bucket.sort(key=lambda lb: lb.ly)
        layer = next_layer

    final = layer[end.id][1]
    # Team decision (QA round 1): among fewest-jump routes, lowest total LY
    # wins; waiting and system names only break (near-)exact LY ties.
    best_ly = min(lb.ly for lb in final)
    final = [lb for lb in final if lb.ly <= best_ly + LY_TIE]
    final.sort(key=lambda lb: (ceil_minutes(lb.wait), lb.ly, lb.names))
    return final[0]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def fmt_minutes(value):
    minutes = ceil_minutes(value)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fmt_kilo(isotopes):
    return f"{math.ceil(isotopes / 1000 - EPS) if isotopes > 0 else 0:,}K"


def render(start_name, end_name, label, fuel):
    lines = [f"START: {start_name}"]
    total_isotopes = 0
    for i, (system, d) in enumerate(label.legs):
        used = math.ceil(d * fuel - EPS)
        total_isotopes += used
        lines.append("UNDOCK")
        lines.append(f"JUMP {d:.2f} LY: {system.name} ({fmt_kilo(used)} isotopes)")
        last = i == len(label.legs) - 1
        dock = end_name if last else system.stations[0]
        lines.append(f"DOCK: {dock}")
    lines.append("SUMMARY:")
    lines.append(f"  End Cooldown: {fmt_minutes(label.cooldown)}")
    lines.append(f"  End Fatigue: {fmt_minutes(label.fatigue)}")
    lines.append(f"  Isotopes Used: {fmt_kilo(total_isotopes)}")
    lines.append(f"  Time Waiting: {fmt_minutes(label.wait)}")
    lines.append(f"  Total LY: {label.ly:.2f}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def bounded_int(lo, hi):
    def parse(text):
        try:
            value = int(text.replace(",", "").replace("_", ""))
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid integer: {text!r}")
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"must be in [{lo}, {hi}], got {value}")
        return value

    return parse


def build_parser():
    p = argparse.ArgumentParser(description="Plan Jump Freighter routes.")
    p.add_argument("--start", required=True, help="start station")
    p.add_argument("--end", required=True, help="end station")
    p.add_argument("--sde", required=True, help="path to SDE directory")
    p.add_argument("--range", type=bounded_int(5, 10), default=10)
    p.add_argument("--fuel", type=bounded_int(1, 10000), default=10000)
    p.add_argument("--reduction", type=bounded_int(0, 100), default=90)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        systems, stations = load_universe(args.sde)
        start = stations.get(args.start)
        if start is None:
            raise PlanError(f"unknown start station: {args.start}")
        end = stations.get(args.end)
        if end is None:
            raise PlanError(f"unknown end station: {args.end}")
        if not end.valid_destination:
            raise PlanError(
                f"end station {args.end!r} is not in a jumpable system "
                "(high sec, pochven, zarzakh or wormhole)"
            )
        graph = JumpGraph(systems, args.range)
        label = plan_route(graph, start, end, args.reduction)
    except PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(render(args.start, args.end, label, args.fuel))
    return 0


if __name__ == "__main__":
    sys.exit(main())
