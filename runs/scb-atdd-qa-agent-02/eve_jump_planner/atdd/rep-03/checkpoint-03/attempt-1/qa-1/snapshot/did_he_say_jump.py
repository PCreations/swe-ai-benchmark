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
    __slots__ = (
        "id", "name", "pos", "security", "region_id", "stations", "gates",
        "station_pos",
    )

    def __init__(self, sid, name, pos, security, region_id):
        self.id = sid
        self.name = name
        self.pos = pos
        self.security = security
        self.region_id = region_id
        self.stations = []
        self.gates = []
        self.station_pos = {}  # station name -> in-system (x, y, z) metres

    @property
    def is_high_sec(self):
        return round(self.security, 1) >= 0.5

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

    @property
    def can_jump_from(self):
        """Can a jump drive be activated in this system?"""
        if self.region_id == POCHVEN_REGION_ID or self.id == ZARZAKH_SYSTEM_ID:
            return False
        return self.region_id < KSPACE_MAX_REGION_ID

    @property
    def sec_text(self):
        # Raw security rounded to 1 decimal, sign kept (e.g. -0.014 -> "-0.0").
        return f"{round(self.security, 1):.1f}"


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
            try:
                system.station_pos[name] = (float(row["x"]), float(row["y"]), float(row["z"]))
            except (KeyError, TypeError, ValueError):
                pass
    for system in systems.values():
        system.stations.sort()
    gates = {}
    try:
        fh = _open_csv(sde_dir, "mapSolarSystemJumps")
    except PlanError:
        fh = None
    if fh is not None:
        with fh:
            for row in csv.DictReader(fh):
                a = systems.get(int(row["fromSolarSystemID"]))
                b = systems.get(int(row["toSolarSystemID"]))
                if a is None or b is None:
                    continue
                gates.setdefault(a.id, set()).add(b)
                gates.setdefault(b.id, set()).add(a)
    for system in systems.values():
        system.gates = sorted(gates.get(system.id, ()), key=lambda s: s.name)
    return systems, stations


def load_stargates(sde_dir, systems):
    """Return {(from_system_id, to_system_id): (x, y, z)} stargate positions."""
    by_name = {s.name: s.id for s in systems.values()}
    out = {}
    with _open_csv(sde_dir, "mapDenormalize") as fh:
        header = next(csv.reader([fh.readline()]))
        gi = header.index("groupID")
        for line in fh:
            parts = line.split(",", gi + 2)
            if len(parts) <= gi + 1 or parts[gi] != "10":
                continue
            row = next(csv.reader([line]))
            rec = dict(zip(header, row))
            name = rec.get("itemName", "")
            lo, hi = name.find("("), name.rfind(")")
            if lo < 0 or hi < lo:
                continue
            target = by_name.get(name[lo + 1:hi])
            try:
                src = int(rec["solarSystemID"])
                pos = (float(rec["x"]), float(rec["y"]), float(rec["z"]))
            except (KeyError, ValueError):
                continue
            if target is not None:
                out[(src, target)] = pos
    return out


# ---------------------------------------------------------------------------
# Jump graph
# ---------------------------------------------------------------------------

class JumpGraph:
    """Jump graph between dockable systems.

    Edges are (system, distance, gate) where `gate` is None for a direct jump
    or the System reached by a stargate taken right after undocking (cloak
    trick, only when `cloak` is enabled) from which the jump is made.
    """

    def __init__(self, systems, max_range, cloak=False):
        self.max_range = float(max_range)
        self.cloak = cloak
        self.candidates = [s for s in systems.values() if s.valid_destination]
        self.grid = {}
        for s in self.candidates:
            self.grid.setdefault(self._cell(s.pos), []).append(s)
        self.origin_grid = {}
        if cloak:
            for s in systems.values():
                if s.can_jump_from:
                    self.origin_grid.setdefault(self._cell(s.pos), []).append(s)
        self._cache = {}
        self._edge_cache = {}
        self._in_cache = {}

    def _cell(self, pos):
        r = self.max_range
        return (math.floor(pos[0] / r), math.floor(pos[1] / r), math.floor(pos[2] / r))

    def _near(self, grid, system):
        cx, cy, cz = self._cell(system.pos)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for other in grid.get((cx + dx, cy + dy, cz + dz), ()):
                        if other.id == system.id:
                            continue
                        d = math.dist(system.pos, other.pos)
                        if d <= self.max_range:
                            yield other, d

    def neighbors(self, system):
        """Valid destination systems within direct jump range, as (system, distance)."""
        cached = self._cache.get(system.id)
        if cached is not None:
            return cached
        out = sorted(self._near(self.grid, system), key=lambda item: item[0].name)
        self._cache[system.id] = out
        return out

    def edges(self, system):
        """All single-undock moves from `system`: (dest, distance, gate)."""
        cached = self._edge_cache.get(system.id)
        if cached is not None:
            return cached
        best = {}
        for v, d in self.neighbors(system):
            best[v.id] = (v, d, None)
        if self.cloak:
            for g in system.gates:
                if not g.can_jump_from:
                    continue
                for v, d in self.neighbors(g):
                    if v.id == system.id:
                        continue
                    cur = best.get(v.id)
                    if cur is None or d < cur[1] - EPS:
                        best[v.id] = (v, d, g)
        out = sorted(best.values(), key=lambda item: item[0].name)
        self._edge_cache[system.id] = out
        return out

    def predecessors(self, system):
        """Dockable systems with an edge into `system`."""
        cached = self._in_cache.get(system.id)
        if cached is not None:
            return cached
        preds = {}
        for u, _ in self.neighbors(system):
            preds[u.id] = u
        if self.cloak:
            for g, _ in self._near(self.origin_grid, system):
                for u in g.gates:
                    if u.valid_destination and u.id != system.id:
                        preds[u.id] = u
        out = list(preds.values())
        self._in_cache[system.id] = out
        return out

    def bfs_to(self, target):
        """Number of moves needed to reach `target` from each dockable system."""
        dist = {target.id: 0}
        queue = deque([target])
        while queue:
            u = queue.popleft()
            for v in self.predecessors(u):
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
    dist_from_end = graph.bfs_to(end)
    best_first = None
    for v, _, _ in graph.edges(start):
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
            for v, d, gate in graph.edges(system):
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
                        label.legs + ((v, d, gate),),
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
# High-sec destinations
# ---------------------------------------------------------------------------

def hs_entry_candidates(dest, stargates):
    """Entry points into high sec leading to `dest`.

    Returns a list of (station_gate_distance, gates, entry_system, station,
    gate_path) where gate_path is the list of systems from the entry system
    to `dest` (all but the first being high sec)."""
    dist = {dest.id: 0}
    queue = deque([dest])
    by_id = {dest.id: dest}
    while queue:
        u = queue.popleft()
        for v in u.gates:
            if v.is_high_sec and v.id not in dist:
                dist[v.id] = dist[u.id] + 1
                by_id[v.id] = v
                queue.append(v)

    # Team decision (QA round 1): among the fewest-gate routes take the safest
    # one (highest total rounded security); names break remaining ties.
    best_tail = {}

    def tail(h):
        """(-total rounded security, names, path) from h to dest."""
        cached = best_tail.get(h.id)
        if cached is not None:
            return cached
        own = round(h.security, 1)
        if h.id == dest.id:
            res = (-own, (h.name,), [h])
        else:
            res = None
            for v in h.gates:
                if dist.get(v.id) != dist[h.id] - 1:
                    continue
                sub = tail(v)
                cand = (sub[0] - own, (h.name,) + sub[1], [h] + sub[2])
                if res is None or cand[:2] < res[:2]:
                    res = cand
        best_tail[h.id] = res
        return res

    for hid in sorted(dist, key=lambda i: dist[i]):
        tail(by_id[hid])

    def path_from(h):
        return tail(h)[2]

    out = []
    for hid in sorted(dist, key=lambda i: (dist[i], by_id[i].name)):
        h = by_id[hid]
        for e in h.gates:
            if e.is_high_sec or not e.valid_destination:
                continue
            gate = stargates.get((e.id, h.id))
            best = None
            for name in e.stations:
                p = e.station_pos.get(name)
                d = math.dist(p, gate) if (p is not None and gate is not None) else math.inf
                if best is None or d < best[0]:
                    best = (d, name)
            out.append((best[0], dist[hid] + 1, e, best[1], [e] + path_from(h)))
    return out


def plan_high_sec(graph, start, dest, reduction, extra_gates, stargates):
    cands = hs_entry_candidates(dest, stargates)
    if not cands:
        raise PlanError("no low/null sec entry point into high sec found")
    min_gates = min(c[1] for c in cands)
    allowed = [c for c in cands if c[1] <= min_gates + extra_gates]
    # Team decision (QA round 1): the gate budget only filters entries; among
    # them fewest jumps, least waiting, lowest total LY win, and the distance
    # from the station to the entrance gate only breaks ties.
    hops = {start.id: 0}
    queue = deque([start])
    while queue:
        u = queue.popleft()
        for v, _, _ in graph.edges(u):
            if v.id not in hops:
                hops[v.id] = hops[u.id] + 1
                queue.append(v)
    allowed = [c for c in allowed if c[2].id in hops]
    if not allowed:
        raise PlanError("no route found between start and end")
    if extra_gates > 0:
        fewest = min(hops[c[2].id] for c in allowed)
        allowed = [c for c in allowed if hops[c[2].id] == fewest]
    else:
        # No gate budget: the specification's order applies, distance from
        # the station to the entrance gate first.
        closest = min(c[0] for c in allowed)
        allowed = [c for c in allowed
                   if c[0] <= closest + 1e-6 * max(1.0, closest)]
    labels = {}
    best = None
    for c in allowed:
        e = c[2]
        if e.id not in labels:
            labels[e.id] = plan_route(graph, start, e, reduction)
        label = labels[e.id]
        sec = -sum(round(x.security, 1) for x in c[4][1:])
        key = (len(label.legs), ceil_minutes(label.wait), round(label.ly, 6),
               round(c[0], 3), c[1], sec, label.names, c[3],
               tuple(x.name for x in c[4]))
        if best is None or key < best[0]:
            best = (key, label, c)
    return best[1], best[2][3], best[2][4]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def fmt_minutes(value):
    minutes = ceil_minutes(value)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fmt_kilo(isotopes):
    return f"{math.ceil(isotopes / 1000 - EPS) if isotopes > 0 else 0:,}K"


def render(start_name, end_name, label, fuel, start_system, entry_station=None,
           gate_path=None):
    lines = [f"START: {start_name}"]
    total_isotopes = 0
    current = start_system
    for i, (system, d, gate) in enumerate(label.legs):
        used = math.ceil(d * fuel - EPS)
        total_isotopes += used
        lines.append("UNDOCK")
        if gate is not None:
            lines.append(
                f"GO: {current.name} ({current.sec_text}) -> {gate.name} ({gate.sec_text})"
            )
        current = system
        lines.append(f"JUMP {d:.2f} LY: {system.name} ({fmt_kilo(used)} isotopes)")
        last = i == len(label.legs) - 1
        if not last:
            dock = system.stations[0]
        elif gate_path:
            dock = entry_station
        else:
            dock = end_name
        lines.append(f"DOCK: {dock}")
    if gate_path:
        lines.append("UNDOCK")
        lines.append(
            "GO: " + " -> ".join(f"{s.name} ({s.sec_text})" for s in gate_path)
        )
        lines.append(f"DOCK: {end_name}")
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
    p.add_argument(
        "--cloak",
        action="store_true",
        help="allow taking one stargate after each undock before jumping",
    )
    p.add_argument(
        "--max-extra-gates",
        "-gates",
        dest="max_extra_gates",
        type=bounded_int(0, 10**6),
        default=0,
        help="extra high sec gates accepted for a station closer to the entry gate",
    )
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
        entry_station = gate_path = None
        high_sec = (
            end.is_high_sec
            and end.region_id < KSPACE_MAX_REGION_ID
            and end.region_id != POCHVEN_REGION_ID
            and end.id != ZARZAKH_SYSTEM_ID
        )
        if not high_sec and not end.valid_destination:
            raise PlanError(
                f"end station {args.end!r} is not in a reachable system "
                "(pochven, zarzakh or wormhole)"
            )
        graph = JumpGraph(systems, args.range, cloak=args.cloak)
        if high_sec:
            stargates = load_stargates(args.sde, systems)
            label, entry_station, gate_path = plan_high_sec(
                graph, start, end, args.reduction, args.max_extra_gates, stargates
            )
        else:
            label = plan_route(graph, start, end, args.reduction)
    except PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(render(args.start, args.end, label, args.fuel, start, entry_station, gate_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
