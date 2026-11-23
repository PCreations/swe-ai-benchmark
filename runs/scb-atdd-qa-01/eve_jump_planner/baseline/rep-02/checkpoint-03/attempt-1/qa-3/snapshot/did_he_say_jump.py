#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import deque
from decimal import Decimal, ROUND_HALF_UP

LY_M = 9460730472580800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
WSPACE_REGION_MIN = 11000000
EPS = 1e-9


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def open_csv(sde, name):
    path = os.path.join(sde, name + ".csv.bz2")
    if os.path.exists(path):
        return bz2.open(path, "rt", newline="", encoding="utf-8")
    alt = os.path.join(sde, name + ".csv")
    if os.path.exists(alt):
        return open(alt, newline="", encoding="utf-8")
    fail(f"missing SDE file {path}")


def to_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def round_sec(sec_str):
    try:
        d = Decimal(sec_str)
    except Exception:
        return None
    return d.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def is_highsec(sec_str):
    r = round_sec(sec_str)
    return r is not None and r >= Decimal("0.5")


def fmt_sec(sec_str):
    r = round_sec(sec_str)
    if r is None:
        return "0.0"
    out = f"{r:.1f}"
    return "0.0" if out == "-0.0" else out


STATION_POS = {}


class System:
    __slots__ = ("id", "name", "region", "x", "y", "z", "highsec", "stations",
                 "sec", "gates")

    def __init__(self, sid, name, region, x, y, z, sec):
        self.id = sid
        self.name = name
        self.region = region
        self.x = x / LY_M
        self.y = y / LY_M
        self.z = z / LY_M
        self.highsec = is_highsec(sec)
        self.sec = fmt_sec(sec)
        self.stations = []
        self.gates = []

    def restricted(self):
        return (
            self.highsec
            or self.region == POCHVEN_REGION
            or self.id == ZARZAKH_SYSTEM
            or (self.region is not None and self.region >= WSPACE_REGION_MIN)
        )


def load(sde):
    systems = {}
    with open_csv(sde, "mapSolarSystems") as f:
        for row in csv.DictReader(f):
            sid = to_int(row["solarSystemID"])
            if sid is None:
                continue
            systems[sid] = System(sid, row["solarSystemName"], to_int(row["regionID"]),
                                  float(row["x"]), float(row["y"]), float(row["z"]),
                                  row["security"])
    stations = {}
    with open_csv(sde, "staStations") as f:
        for row in csv.DictReader(f):
            sid = to_int(row["solarSystemID"])
            name = row["stationName"]
            if sid in systems and name not in stations:
                stations[name] = sid
                systems[sid].stations.append(name)
                try:
                    STATION_POS[name] = (float(row["x"]), float(row["y"]),
                                         float(row["z"]))
                except (TypeError, ValueError, KeyError):
                    pass
    for s in systems.values():
        s.stations.sort()
    return systems, stations


def load_gates(sde, systems):
    seen = set()
    with open_csv(sde, "mapSolarSystemJumps") as f:
        for row in csv.DictReader(f):
            a = to_int(row["fromSolarSystemID"])
            b = to_int(row["toSolarSystemID"])
            if a in systems and b in systems and a != b:
                for x, y in ((a, b), (b, a)):
                    if (x, y) not in seen:
                        seen.add((x, y))
                        systems[x].gates.append(systems[y])
    for s in systems.values():
        s.gates.sort(key=lambda g: g.name)


def dist(a, b):
    dx = a.x - b.x
    dy = a.y - b.y
    dz = a.z - b.z
    return math.sqrt(dx * dx + dy * dy + dz * dz)


class Grid:
    def __init__(self, systems, cell):
        self.cell = cell
        self.cells = {}
        for s in systems:
            self.cells.setdefault(self.key(s), []).append(s)

    def key(self, s):
        c = self.cell
        return (math.floor(s.x / c), math.floor(s.y / c), math.floor(s.z / c))

    def neighbors(self, s, rng):
        kx, ky, kz = self.key(s)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for o in self.cells.get((kx + dx, ky + dy, kz + dz), ()):
                        if o is s:
                            continue
                        d = dist(s, o)
                        if d <= rng:
                            out.append((o, d))
        return out


def jump_state(tf, tc, eff):
    """Return (fatigue, cooldown) after a jump, computed from pre-jump values."""
    nf = max(tf, 10.0) * (1.0 + eff)
    nf = min(max(nf, 0.0), 300.0)
    # Cooldown: max(1 + effective LY, resulting fatigue / 10).
    nc = max(1.0 + eff, nf / 10.0)
    nc = min(max(nc, 0.0), 30.0)
    return nf, nc


def apply_wait(tf, tc):
    """Wait out cooldown; fatigue decays meanwhile. Returns (tf, waited)."""
    if tc > 0:
        return max(tf - tc, 0.0), tc
    return tf, 0.0


def no_jump_origin(s):
    return (s.region == POCHVEN_REGION or s.id == ZARZAKH_SYSTEM
            or (s.region is not None and s.region >= WSPACE_REGION_MIN))


def plan(systems, start_sys, end_sys, rng, factor, cloak=False):
    candidates = [s for s in systems.values() if s.stations and not s.restricted()]
    cand_ids = {s.id for s in candidates}
    grid = Grid(candidates, rng)
    cache = {}
    gate_of = {}

    def fwd(s):
        """Edges from station system s: (target, distance), recording the
        best gate (if any) used before jumping in gate_of[(s.id, target.id)]."""
        r = cache.get(s.id)
        if r is not None:
            return r
        if not cloak:
            r = grid.neighbors(s, rng)
        else:
            best = {}
            origins = [(s, None)] + [(g, g) for g in s.gates
                                     if not no_jump_origin(g)]
            for origin, gate in origins:
                for o, d in grid.neighbors(origin, rng):
                    if o is s:
                        continue
                    key = (d, 0 if gate is None else 1,
                           "" if gate is None else gate.name)
                    cur = best.get(o.id)
                    if cur is None or key < cur[0]:
                        best[o.id] = (key, o, d, gate)
            r = []
            for key, o, d, gate in best.values():
                r.append((o, d))
                gate_of[(s.id, o.id)] = gate
        cache[s.id] = r
        return r

    if cloak:
        all_grid = Grid([s for s in systems.values()
                         if s.id in cand_ids or s.gates], rng)
        rcache = {}

        def neigh_rev(t):
            r = rcache.get(t.id)
            if r is None:
                seen = {}
                for x, _ in all_grid.neighbors(t, rng):
                    if x.id in cand_ids:
                        seen[x.id] = x
                    if no_jump_origin(x):
                        continue
                    for g in x.gates:
                        if g.id in cand_ids and g is not t:
                            seen[g.id] = g
                r = [(x, None) for x in seen.values()]
                rcache[t.id] = r
            return r
    else:
        neigh_rev = fwd
    neigh = fwd

    start_ids = {o.id for o, _ in neigh(start_sys)}
    if end_sys.id in start_ids:
        start_hops = 1
        hops = {end_sys.id: 0}
    else:
        # BFS from end until we touch a system reachable from start.
        hops = {end_sys.id: 0}
        q = deque([end_sys])
        start_hops = None
        while q:
            s = q.popleft()
            h = hops[s.id]
            if start_hops is not None and h + 1 > start_hops - 1:
                continue
            for o, _ in neigh_rev(s):
                if o.id not in hops:
                    hops[o.id] = h + 1
                    q.append(o)
                    if start_hops is None and o.id in start_ids:
                        start_hops = h + 2
        if start_hops is None:
            return None

    # Pareto label-setting along the min-hop DAG.
    # At intermediate nodes the pending cooldown must be waited out before the
    # next jump, so labels store the post-wait state:
    #   label = (wait incl. pending cooldown, ly, names, fatigue after wait,
    #            pending cooldown, path)
    # Future waits/fatigue are monotone in post-wait fatigue, so a label that
    # is no worse in (wait, ly, fatigue) dominates.
    def dominates(a, b):
        if a[0] > b[0] + EPS or a[1] > b[1] + EPS or a[3] > b[3] + EPS:
            return False
        if a[0] < b[0] - EPS or a[1] < b[1] - EPS or a[3] < b[3] - EPS:
            return True
        return a[2] <= b[2]

    labels = {start_sys.id: [(0.0, 0.0, (), 0.0, 0.0, ())]}
    nodes = {start_sys.id: start_sys}
    for step in range(start_hops):
        remaining = start_hops - step - 1
        new_labels = {}
        for sid, labs in labels.items():
            for o, d in neigh(nodes[sid]):
                if hops.get(o.id) != remaining:
                    continue
                nodes[o.id] = o
                for (wait, ly, names, f, _, path) in labs:
                    nf, nc = jump_state(f, 0.0, d * factor)
                    nf2, w = apply_wait(nf, nc)
                    lab = (wait + w, ly + d, names + (o.name,), nf2, nc,
                           path + ((o, d, gate_of.get((sid, o.id))),))
                    lst = new_labels.setdefault(o.id, [])
                    if remaining == 0:
                        lst.append(lab)
                        continue
                    if any(dominates(x, lab) for x in lst):
                        continue
                    lst[:] = [x for x in lst if not dominates(lab, x)]
                    lst.append(lab)
        labels = new_labels
    final = labels.get(end_sys.id)
    if not final:
        return None
    best = min(final, key=lambda l: (ceil_min(l[0] - l[4]), round(l[1], 9), l[2]))
    return list(best[5])


def load_stargates(sde, systems):
    """Return {(system_id, dest_system_id): (x, y, z)} of stargate positions."""
    by_name = {}
    for s in systems.values():
        by_name.setdefault(s.name, []).append(s)
    out = {}
    with open_csv(sde, "mapDenormalize") as f:
        for row in csv.DictReader(f):
            if row.get("groupID") != "10":
                continue
            sid = to_int(row["solarSystemID"])
            src = systems.get(sid)
            if src is None:
                continue
            name = row["itemName"] or ""
            if not (name.startswith("Stargate (") and name.endswith(")")):
                continue
            dname = name[len("Stargate ("):-1]
            gate_ids = {g.id for g in src.gates}
            for d in by_name.get(dname, ()):
                if d.id in gate_ids:
                    try:
                        out[(sid, d.id)] = (float(row["x"]), float(row["y"]),
                                            float(row["z"]))
                    except (TypeError, ValueError):
                        pass
                    break
    return out


def hs_options(systems, end_sys, gate_pos):
    """Entry options into high-sec for a high-sec destination.

    Returns list of (gate_dist_m, hs_gates, entry_sys, station, route) where
    route is the gate route [entry, hs1, ..., end_sys]."""
    dist_hs = {end_sys.id: 0}
    q = deque([end_sys])
    while q:
        s = q.popleft()
        for g in s.gates:
            if g.highsec and g.id not in dist_hs:
                dist_hs[g.id] = dist_hs[s.id] + 1
                q.append(g)

    def route_from(h):
        r = [h]
        while r[-1].id != end_sys.id:
            cur = r[-1]
            nxt = min((g for g in cur.gates if g.highsec
                       and dist_hs.get(g.id) == dist_hs[cur.id] - 1),
                      key=lambda g: g.name)
            r.append(nxt)
        return r

    opts = []
    for e in systems.values():
        if e.restricted() or not e.stations:
            continue
        for h in e.gates:
            if not h.highsec or h.id not in dist_hs:
                continue
            gp = gate_pos.get((e.id, h.id))
            best = None
            for st in e.stations:
                sp = STATION_POS.get(st)
                if gp is None or sp is None:
                    d = float("inf")
                else:
                    d = math.sqrt(sum((a - b) ** 2 for a, b in zip(sp, gp)))
                if best is None or (d, st) < best:
                    best = (d, st)
            opts.append((best[0], dist_hs[h.id] + 1, e, best[1],
                         [e] + route_from(h)))
    return opts


def path_metrics(path, factor):
    tf = tc = 0.0
    waiting = ly = 0.0
    for o, d, _ in path:
        tf, w = apply_wait(tf, tc)
        waiting += w
        tf, tc = jump_state(tf, 0.0, d * factor)
        ly += d
    return len(path), ceil_min(waiting), round(ly, 9), tuple(o.name for o, _, _ in path)


def plan_highsec(systems, start_sys, end_sys, rng, factor, cloak, gate_pos,
                 max_extra):
    opts = hs_options(systems, end_sys, gate_pos)
    if not opts:
        return None
    min_gates = min(o[1] for o in opts)
    opts = [o for o in opts if o[1] <= min_gates + max_extra]
    # Distance compared at metre resolution.
    opts.sort(key=lambda o: (round(o[0]), o[1], o[2].name, o[3]))
    best = None
    best_key = None
    plan_cache = {}
    for gd, ng, e, st, route in opts:
        head = (round(gd), ng)
        if best is not None and head > best_key[:2]:
            break
        if e.id == start_sys.id:
            path = []
        elif e.id in plan_cache:
            path = plan_cache[e.id]
        else:
            path = plan(systems, start_sys, e, rng, factor, cloak=cloak)
            plan_cache[e.id] = path
        if path is None:
            continue
        m = path_metrics(path, factor)
        key = head + m[:3] + (m[3] + tuple(s.name for s in route), st)
        if best is None or key < best_key:
            best, best_key = (path, st, route), key
    return best


def ceil_min(minutes):
    """Round a duration in minutes up to the next whole minute."""
    return int(math.ceil(minutes - 1e-9)) if minutes > 0 else 0


def fmt_time(minutes):
    m = ceil_min(minutes)
    return f"{m // 60:02d}:{m % 60:02d}"


def ceil_k(n):
    return int(math.ceil(n / 1000.0 - 1e-9))


def main():
    argv = sys.argv[1:]
    # The planner is exposed as the `plan` command; accept it (optional for
    # backwards compatibility with flag-only invocations).
    if argv and argv[0] == "plan":
        argv = argv[1:]
    default_sde = None
    for cand in (os.path.join(os.getcwd(), "sde"),
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "sde")):
        if os.path.isdir(cand):
            default_sde = cand
            break
    p = argparse.ArgumentParser(prog="did_he_say_jump.py plan",
                                description="Jump Freighter route planner")
    p.add_argument("start_pos", nargs="?", default=None)
    p.add_argument("end_pos", nargs="?", default=None)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--sde", default=default_sde)
    p.add_argument("--range", type=int, default=10)
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    p.add_argument("--cloak", action="store_true")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                   type=int, default=0)
    a = p.parse_args(argv)
    if a.start is None:
        a.start = a.start_pos
    elif a.start_pos is not None and a.end is None and a.end_pos is None:
        a.end_pos = a.start_pos
    if a.end is None:
        a.end = a.end_pos
    if a.start is None or a.end is None:
        p.error("--start and --end are required")
    if a.sde is None:
        p.error("--sde is required")
    if a.max_extra_gates < 0:
        fail("--max-extra-gates must be a non-negative int")

    if not 5 <= a.range <= 10:
        fail("--range must be an int in [5,10]")
    if not 1 <= a.fuel <= 10000:
        fail("--fuel must be an int in [1,10000]")
    if not 0 <= a.reduction <= 100:
        fail("--reduction must be an int in [0,100]")
    if not os.path.isdir(a.sde):
        fail(f"SDE directory not found: {a.sde}")

    systems, stations = load(a.sde)
    if a.start not in stations:
        fail(f"unknown start station: {a.start}")
    if a.end not in stations:
        fail(f"unknown end station: {a.end}")
    start_sys = systems[stations[a.start]]
    end_sys = systems[stations[a.end]]
    if end_sys.restricted() and not end_sys.highsec:
        fail(f"end station is not in a valid jump destination: {a.end}")

    factor = 1.0 - a.reduction / 100.0
    hs_route = None
    hs_station = None
    if start_sys.id == end_sys.id:
        path = []
    elif end_sys.highsec:
        load_gates(a.sde, systems)
        gate_pos = load_stargates(a.sde, systems)
        res = plan_highsec(systems, start_sys, end_sys, float(a.range), factor,
                           a.cloak, gate_pos, a.max_extra_gates)
        if res is None:
            fail("no route found")
        path, hs_station, hs_route = res
    else:
        if a.cloak:
            load_gates(a.sde, systems)
        path = plan(systems, start_sys, end_sys, float(a.range), factor,
                    cloak=a.cloak)
        if path is None:
            fail("no route found")

    lines = [f"START: {a.start}"]
    tf = tc = 0.0
    waiting = total_ly = 0.0
    total_iso_raw = 0.0
    cur = start_sys
    for i, (o, d, gate) in enumerate(path):
        tf, w = apply_wait(tf, tc)
        waiting += w
        tf, tc = jump_state(tf, 0.0, d * factor)
        iso = ceil_k(d * a.fuel)
        total_iso_raw += d * a.fuel
        total_ly += d
        if i < len(path) - 1:
            dock = o.stations[0]
        elif hs_route is not None:
            dock = hs_station
        else:
            dock = a.end
        lines.append("UNDOCK")
        if gate is not None:
            lines.append(f"GO: {cur.name} ({cur.sec}) -> {gate.name} ({gate.sec})")
        cur = o
        lines.append(f"JUMP {d:.2f} LY: {o.name} ({iso:,}K isotopes)")
        lines.append(f"DOCK: {dock}")
    if hs_route is not None:
        lines.append("UNDOCK")
        lines.append("GO: " + " -> ".join(f"{s.name} ({s.sec})" for s in hs_route))
        lines.append(f"DOCK: {a.end}")
    lines.append("SUMMARY:")
    lines.append(f"  End Cooldown: {fmt_time(tc)}")
    lines.append(f"  End Fatigue: {fmt_time(tf)}")
    lines.append(f"  Isotopes Used: {ceil_k(total_iso_raw):,}K")
    lines.append(f"  Time Waiting: {fmt_time(waiting)}")
    lines.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
