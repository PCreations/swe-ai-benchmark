#!/usr/bin/env python3
"""Plan Jump Freighter logistics runs between two stations."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import deque

LY_IN_METERS = 9460730472580800.0
AU_IN_METERS = 149597870700.0
POCHVEN_REGION_ID = "10000070"
ZARZAKH = "Zarzakh"
JOVIAN_DIRECTORATE_CORP_ID = "1000150"
MAX_FATIGUE = 300.0  # minutes
MAX_COOLDOWN = 30.0  # minutes
EPS = 1e-9
MAX_LABELS_PER_NODE = 100000


STATION_POS = {}


class PlanError(Exception):
    pass


# --------------------------------------------------------------------- data
def _open_csv(sde_dir, base):
    for name in (base + ".csv.bz2", base + ".csv"):
        path = os.path.join(sde_dir, name)
        if os.path.exists(path):
            if name.endswith(".bz2"):
                return bz2.open(path, "rt", newline="", encoding="utf-8")
            return open(path, "r", newline="", encoding="utf-8")
    raise PlanError(f"Missing SDE file {base}.csv.bz2 in {sde_dir}")


class System:
    __slots__ = ("id", "name", "region", "security", "x", "y", "z", "stations")

    def __init__(self, row):
        self.id = row["solarSystemID"]
        self.name = row["solarSystemName"]
        self.region = row["regionID"]
        try:
            self.security = float(row["security"])
        except (TypeError, ValueError):
            self.security = -1.0
        self.x = float(row["x"]) / LY_IN_METERS
        self.y = float(row["y"]) / LY_IN_METERS
        self.z = float(row["z"]) / LY_IN_METERS
        self.stations = []

    @property
    def rounded_security(self):
        return math.floor(self.security * 10 + 0.5 + EPS) / 10

    @property
    def security_text(self):
        r = self.rounded_security
        if r == 0 and self.security < 0:
            return "-0.0"
        return f"{r:.1f}"

    @property
    def is_high_sec(self):
        return self.rounded_security >= 0.5

    @property
    def is_restricted(self):
        """Systems that are not a valid --end destination."""
        return self.is_high_sec or self.region == POCHVEN_REGION_ID or self.name == ZARZAKH

    @property
    def is_blocked_midpoint(self):
        """Systems a jump freighter may not jump into on the way.

        High sec, Zarzakh and Pochven cannot be jumped into; the start may be
        in Pochven/high sec only because we jump *out* of it."""
        return self.is_high_sec or self.name == ZARZAKH or self.region == POCHVEN_REGION_ID


_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def _roman(tok):
    if not tok or any(ch not in _ROMAN for ch in tok):
        return None
    total = 0
    for i, ch in enumerate(tok):
        v = _ROMAN[ch]
        total += -v if i + 1 < len(tok) and _ROMAN[tok[i + 1]] > v else v
    return total


def station_sort_key(name):
    """Celestial order: planet number, then moon number, then name."""
    parts = name.split(" - ")
    planet = moon = 0
    words = parts[0].split()
    if words:
        n = _roman(words[-1])
        if n is not None:
            planet = n
    if len(parts) > 1 and parts[1].startswith("Moon "):
        try:
            moon = int(parts[1][5:])
        except ValueError:
            pass
    return (planet, moon, name)


def load_sde(sde_dir):
    systems = {}
    with _open_csv(sde_dir, "mapSolarSystems") as fh:
        for row in csv.DictReader(fh):
            s = System(row)
            systems[s.id] = s
    stations = {}
    station_ids = {}
    with _open_csv(sde_dir, "staStations") as fh:
        for row in csv.DictReader(fh):
            sys_ = systems.get(row["solarSystemID"])
            if sys_ is None:
                continue
            name = row["stationName"]
            stations[name] = sys_
            station_ids[name] = row["stationID"]
            try:
                STATION_POS[name] = (float(row["x"]), float(row["y"]), float(row["z"]))
            except (TypeError, ValueError, KeyError):
                pass
            # Jovian Directorate stations cannot be docked at by players, so
            # they are never used as intermediate docks.
            if row.get("corporationID") != JOVIAN_DIRECTORATE_CORP_ID:
                sys_.stations.append(name)
    # Intermediate docks use the alphabetically first station of the system.
    for s in systems.values():
        s.stations.sort()
    return systems, stations


def distance(a, b):
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


# ------------------------------------------------------------------ fatigue
def apply_jump(fatigue, cooldown, eff):
    if fatigue <= 0 and cooldown <= 0:
        new_f = 10.0 * (1 + eff)
        new_c = 1 + eff
    else:
        new_f = max(fatigue, 10.0) * (1 + eff)
        # The cooldown to wait out before the next jump is the pre-jump
        # fatigue / 10.
        new_c = fatigue / 10.0
    new_f = max(0.0, min(new_f, MAX_FATIGUE))
    new_c = max(0.0, min(new_c, MAX_COOLDOWN))
    return new_f, new_c


def wait_out(fatigue, cooldown):
    """Wait out the cooldown; fatigue decays meanwhile. Returns (f, c, waited)."""
    waited = max(0.0, cooldown)
    return max(0.0, fatigue - waited), 0.0, waited


# ------------------------------------------------------------------ routing
class Grid:
    def __init__(self, systems, cell):
        self.cell = cell
        self.cells = {}
        for s in systems:
            self.cells.setdefault(self._key(s), []).append(s)

    def _key(self, s):
        c = self.cell
        return (math.floor(s.x / c), math.floor(s.y / c), math.floor(s.z / c))

    def neighbors(self, s, rng):
        kx, ky, kz = self._key(s)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for o in self.cells.get((kx + dx, ky + dy, kz + dz), ()):
                        if o is s:
                            continue
                        d = distance(s, o)
                        if d <= rng:
                            out.append((o, d))
        return out


def load_gates(sde_dir, systems):
    gates = {}
    with _open_csv(sde_dir, "mapSolarSystemJumps") as fh:
        for row in csv.DictReader(fh):
            a = systems.get(row["fromSolarSystemID"])
            b = systems.get(row["toSolarSystemID"])
            if a is None or b is None or a is b:
                continue
            gates.setdefault(a.id, set()).add(b)
            gates.setdefault(b.id, set()).add(a)
    return {k: sorted(v, key=lambda s: s.name) for k, v in gates.items()}


def load_stargates(sde_dir, systems):
    """(system id, destination system name) -> stargate position (metres)."""
    out = {}
    with _open_csv(sde_dir, "mapDenormalize") as fh:
        header = next(csv.reader([fh.readline()]))
        idx = {k: i for i, k in enumerate(header)}
        gi = idx["groupID"]
        for line in fh:
            parts = line.split(",", gi + 1)
            if len(parts) <= gi or parts[gi] != "10":
                continue
            row = next(csv.reader([line]))
            name = row[idx["itemName"]]
            if not (name.startswith("Stargate (") and name.endswith(")")):
                continue
            try:
                pos = tuple(float(row[idx[k]]) for k in ("x", "y", "z"))
            except ValueError:
                continue
            out[(row[idx["solarSystemID"]], name[10:-1])] = pos
    return out


def hs_entry_candidates(end_sys, gates, stargates, max_extra):
    """Candidate entries for a high-sec destination.

    Returns sorted list of (gate_distance, hs_gates, entry_system, station,
    hs_path) where hs_path is the list of systems from entry to end_sys."""
    dist = {end_sys.id: 0}
    nxt_hop = {end_sys.id: None}
    order = deque([end_sys])
    found = {}
    while order:
        u = order.popleft()
        for v in gates.get(u.id, ()):
            if v.is_high_sec:
                if v.id not in dist:
                    dist[v.id] = dist[u.id] + 1
                    nxt_hop[v.id] = u
                    order.append(v)
                continue
            if not v.stations or v.name == ZARZAKH or v.region == POCHVEN_REGION_ID:
                continue
            g = dist[u.id] + 1
            key = (v.id, u.id)
            if key not in found or found[key][0] > g:
                found[key] = (g, v, u)
    if not found:
        return []
    # Among equally short high-sec paths, take the lexicographically
    # smallest sequence of systems (smallest next system at each hop;
    # gate lists are sorted by name).
    for vid, dv in dist.items():
        if dv == 0:
            continue
        for w in gates.get(vid, ()):
            if dist.get(w.id) == dv - 1:
                nxt_hop[vid] = w
                break
    min_g = min(f[0] for f in found.values())
    out = []
    for g, v, u in found.values():
        if g > min_g + max_extra:
            continue
        gpos = stargates.get((v.id, u.name))
        best = None
        for st in v.stations:
            spos = STATION_POS.get(st)
            d = math.dist(gpos, spos) if gpos and spos else float("inf")
            if best is None or d < best[0]:
                best = (d, st)
        path = [v]
        w = u
        while w is not None:
            path.append(w)
            w = nxt_hop[w.id]
        # Warp distances are compared in AU at one decimal (as displayed in
        # game); stations that close to the gate count as equally close.
        out.append((round(best[0] / AU_IN_METERS, 1), g, v, best[1], path))
    out.sort(key=lambda c: (c[0], c[1], [s.name for s in c[4]], c[3]))
    return out


def make_successors(systems, rng, gates, extra_nodes=()):
    """Successor function of the jump graph: u -> [(v, ly, gate_or_None)]."""
    extra = {s.id for s in extra_nodes}
    nodes = [s for s in systems.values()
             if (s.stations and not s.is_blocked_midpoint) or s.id in extra]
    grid = Grid(nodes, float(rng))
    succ_cache = {}

    def successors(u):
        r = succ_cache.get(u.id)
        if r is not None:
            return r
        best = {}
        for v, d in grid.neighbors(u, rng):
            best[v.id] = (v, d, None)
        if gates is not None:
            for g in gates.get(u.id, ()):
                # We cannot gate around high sec: once out of it, a gate
                # never takes us back in (and never into Zarzakh).
                if g.name == ZARZAKH or (g.is_high_sec and not u.is_high_sec):
                    continue
                for v, d in grid.neighbors(g, rng):
                    if v is u:
                        continue
                    cur = best.get(v.id)
                    # Take the gate whenever it shortens the jump.
                    if cur is None or d < cur[1] - EPS:
                        best[v.id] = (v, d, g)
        r = sorted(best.values(), key=lambda t: t[0].name)
        succ_cache[u.id] = r
        return r

    return successors


def jump_counts(start_sys, targets, systems, rng, gates=None):
    """Fewest jumps from start_sys to each reachable target system."""
    successors = make_successors(systems, rng, gates)
    want = {t.id for t in targets}
    level = {start_sys.id: 0}
    out = {start_sys.id: 0} if start_sys.id in want else {}
    frontier = [start_sys]
    while frontier and len(out) < len(want):
        nxt = []
        for u in frontier:
            for v, _d, _g in successors(u):
                if v.id not in level:
                    level[v.id] = level[u.id] + 1
                    nxt.append(v)
                    if v.id in want:
                        out[v.id] = level[v.id]
        frontier = nxt
    return out


def plan_route(start_sys, end_sys, systems, rng, reduction, gates=None):
    """Return list of legs (dest_system, distance, gate_system_or_None)."""
    if start_sys is end_sys:
        return []
    successors = make_successors(systems, rng, gates, (end_sys,))

    # Forward BFS from start recording shortest-path predecessors.
    level = {start_sys.id: 0}
    preds = {}
    frontier = [start_sys]
    found = False
    while frontier and not found:
        nxt = []
        for u in frontier:
            for v, _d, _g in successors(u):
                lv = level.get(v.id)
                if lv is None:
                    level[v.id] = level[u.id] + 1
                    preds[v.id] = [u]
                    nxt.append(v)
                    if v is end_sys:
                        found = True
                elif lv == level[u.id] + 1:
                    preds[v.id].append(u)
        frontier = nxt
    if not found:
        raise PlanError("No route found within jump range")

    # Nodes that lie on some shortest path to the end.
    useful = {end_sys.id}
    stack = [end_sys]
    while stack:
        v = stack.pop()
        for u in preds.get(v.id, ()):
            if u.id not in useful:
                useful.add(u.id)
                stack.append(u)

    factor = (100 - reduction) / 100.0
    # label: (wait, ly, fatigue, cooldown, names_tuple, legs_tuple)
    layer = {start_sys.id: (start_sys, [(0.0, 0.0, 0.0, 0.0, (), ())])}
    total = level[end_sys.id]
    for step in range(1, total + 1):
        nxt = {}
        for uid, (u, labels) in layer.items():
            for v, d, g in successors(u):
                if v.id not in useful or level.get(v.id) != step:
                    continue
                gname = g.name if g is not None else ""
                for wait, ly, f, c, names, legs in labels:
                    f2, c2, w = wait_out(f, c)
                    f3, c3 = apply_jump(f2, c2, d * factor)
                    nxt.setdefault(v.id, (v, []))[1].append(
                        (wait + w, ly + d, f3, c3, names + (v.name, gname),
                         legs + ((v, d, g),))
                    )
        layer = {vid: (v, _prune(labels)) for vid, (v, labels) in nxt.items()}
    final = layer[end_sys.id][1]
    # Fewest jumps (by construction), then least distance travelled (fuel),
    # then least waiting.
    best = min(final, key=lambda l: (round(l[1], 9), round(l[0], 9), l[4]))
    return list(best[5])


def route_key(legs, reduction):
    factor = (100 - reduction) / 100.0
    f = c = waited = ly = 0.0
    for _s, d, _g in legs:
        f, c, w = wait_out(f, c)
        waited += w
        f, c = apply_jump(f, c, d * factor)
        ly += d
    return (len(legs), round(ly, 9), round(waited, 9),
            tuple(s.name for s, _d, _g in legs))


def _prune(labels):
    labels.sort(key=lambda l: (round(l[0], 9), round(l[1], 9), l[2], l[3], l[4]))
    kept = []
    for lab in labels:
        dominated = False
        for k in kept:
            if (k[0] <= lab[0] + EPS and k[1] <= lab[1] + EPS
                    and k[2] <= lab[2] + EPS and k[3] <= lab[3] + EPS):
                dominated = True
                break
        if not dominated:
            kept.append(lab)
            if len(kept) >= MAX_LABELS_PER_NODE:
                break
    return kept


# ------------------------------------------------------------------- output
def ceil_eps(x):
    return int(math.ceil(x - 1e-7))


def fmt_minutes(minutes):
    m = max(0, ceil_eps(minutes))
    return f"{m // 60:02d}:{m % 60:02d}"


def fmt_k(isotopes):
    return f"{max(0, ceil_eps(isotopes / 1000.0)):,}K"


def run(args):
    if not (5 <= args.range <= 10):
        raise PlanError("--range must be in [5, 10]")
    if not (1 <= args.fuel <= 10000):
        raise PlanError("--fuel must be in [1, 10000]")
    if not (0 <= args.reduction <= 100):
        raise PlanError("--reduction must be in [0, 100]")
    systems, stations = load_sde(args.sde)
    if args.start not in stations:
        raise PlanError(f"Unknown start station: {args.start}")
    if args.end not in stations:
        raise PlanError(f"Unknown end station: {args.end}")
    start_sys = stations[args.start]
    end_sys = stations[args.end]
    if args.max_extra_gates < 0:
        raise PlanError("--max-extra-gates must be >= 0")
    if end_sys.region == POCHVEN_REGION_ID or end_sys.name == ZARZAKH:
        raise PlanError(f"End station is in a restricted system: {end_sys.name}")

    all_gates = None
    if args.cloak or end_sys.is_high_sec:
        all_gates = load_gates(args.sde, systems)
    gates = all_gates if args.cloak else None
    hs_path = None
    entry_station = None
    if end_sys.is_high_sec:
        stargates = load_stargates(args.sde, systems)
        cands = hs_entry_candidates(end_sys, all_gates, stargates,
                                    args.max_extra_gates)
        # Preference: fewest jumps to the entry system, then the warp
        # distance from the station to the entrance gate, then the fewest
        # high sec gates, then the route (least LY, least waiting, names).
        jumps = jump_counts(start_sys, [c[2] for c in cands], systems,
                            args.range, gates)
        reach = [c for c in cands if c[2].id in jumps]
        chosen = None
        if reach:
            best = min((jumps[c[2].id], c[0], c[1]) for c in reach)
            for cand in reach:
                if (jumps[cand[2].id], cand[0], cand[1]) != best:
                    continue
                try:
                    lg = plan_route(start_sys, cand[2], systems, args.range,
                                    args.reduction, gates)
                except PlanError:
                    continue
                k = route_key(lg, args.reduction)
                if chosen is None or k < chosen[0]:
                    chosen = (k, lg, cand)
        if chosen is None:
            raise PlanError("No route found to a high sec entry system")
        legs = chosen[1]
        entry_station = chosen[2][3]
        hs_path = chosen[2][4]
    else:
        legs = plan_route(start_sys, end_sys, systems, args.range, args.reduction, gates)
    factor = (100 - args.reduction) / 100.0

    out = [f"START: {args.start}"]
    fatigue = cooldown = waited = total_ly = total_iso = 0.0
    end_cooldown = 0.0
    here = start_sys
    for i, (sys_, d, gate) in enumerate(legs):
        fatigue, cooldown, w = wait_out(fatigue, cooldown)
        waited += w
        fatigue, cooldown = apply_jump(fatigue, cooldown, d * factor)
        # Reported jump activation cooldown: never below 1 + effective LY.
        end_cooldown = min(MAX_COOLDOWN, max(cooldown, 1 + d * factor))
        iso = d * args.fuel
        total_iso += iso
        total_ly += d
        if i == len(legs) - 1:
            dock = entry_station if hs_path else args.end
        else:
            dock = sys_.stations[0]
        out.append("UNDOCK")
        if gate is not None:
            out.append(f"GO: {here.name} ({here.security_text}) -> "
                       f"{gate.name} ({gate.security_text})")
        here = sys_
        out.append(f"JUMP {d:.2f} LY: {sys_.name} ({fmt_k(iso)} isotopes)")
        out.append(f"DOCK: {dock}")
    if hs_path:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{s.name} ({s.security_text})" for s in hs_path))
        out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_minutes(end_cooldown)}")
    out.append(f"  End Fatigue: {fmt_minutes(fatigue)}")
    out.append(f"  Isotopes Used: {fmt_k(total_iso)}")
    out.append(f"  Time Waiting: {fmt_minutes(waited)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


def main(argv=None):
    p = argparse.ArgumentParser(description="Jump Freighter route planner")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10)
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    p.add_argument("--cloak", action="store_true",
                   help="allow taking one gate after each undock before jumping")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                   type=int, default=0,
                   help="extra high sec gates accepted for a closer station")
    args = p.parse_args(argv)
    try:
        run(args)
    except PlanError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
