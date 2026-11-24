#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import io
import math
import os
import sys
from collections import deque

LY_M = 9460730472580800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
FATIGUE_CAP = 300.0
COOLDOWN_CAP = 30.0
EPS = 1e-9


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def read_csv(sde, name):
    candidates = [name + ".csv.bz2", name + ".csv"]
    for c in candidates:
        p = os.path.join(sde, c)
        if os.path.isfile(p):
            if p.endswith(".bz2"):
                with bz2.open(p, "rt", encoding="utf-8", newline="") as fh:
                    return list(csv.DictReader(fh))
            with open(p, "r", encoding="utf-8", newline="") as fh:
                return list(csv.DictReader(fh))
    fail(f"missing SDE file {name} in {sde}")


def to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def round_sec(sec):
    # Round half up to one decimal place (EVE style display security).
    return math.floor(sec * 10 + 0.5 + 1e-12) / 10


class System:
    __slots__ = ("id", "name", "region", "sec", "x", "y", "z", "stations")

    def __init__(self, sid, name, region, sec, x, y, z):
        self.id = sid
        self.name = name
        self.region = region
        self.sec = sec
        self.x, self.y, self.z = x, y, z
        self.stations = []

    def is_valid_destination(self):
        if self.region is None or self.region >= 11000000:
            return False
        if self.region == POCHVEN_REGION or self.id == ZARZAKH_SYSTEM:
            return False
        if self.sec is None or round_sec(self.sec) >= 0.5:
            return False
        return True


def load(sde):
    systems = {}
    for r in read_csv(sde, "mapSolarSystems"):
        sid = to_int(r.get("solarSystemID"))
        if sid is None:
            continue
        systems[sid] = System(
            sid,
            r.get("solarSystemName", ""),
            to_int(r.get("regionID")),
            to_float(r.get("security")),
            float(r["x"]) / LY_M,
            float(r["y"]) / LY_M,
            float(r["z"]) / LY_M,
        )
    stations = {}
    for r in read_csv(sde, "staStations"):
        sid = to_int(r.get("solarSystemID"))
        name = r.get("stationName")
        if sid is None or not name or sid not in systems:
            continue
        stations[name] = sid
        systems[sid].stations.append(name)
        STATION_POS[name] = (to_float(r.get("x")), to_float(r.get("y")), to_float(r.get("z")))
    for s in systems.values():
        s.stations.sort()
    return systems, stations


STATION_POS = {}


def is_high_sec(s):
    return (s.sec is not None and round_sec(s.sec) >= 0.5
            and s.region is not None and s.region < 11000000)


def load_stargates(sde, systems):
    """Return dict: system id -> {destination system id: (x, y, z) in metres}."""
    by_name = {}
    for s in systems.values():
        by_name.setdefault(s.name, s.id)
    out = {}
    for r in read_csv(sde, "mapDenormalize"):
        if to_int(r.get("groupID")) != 10:
            continue
        sid = to_int(r.get("solarSystemID"))
        name = r.get("itemName") or ""
        if sid not in systems or "(" not in name:
            continue
        dest = by_name.get(name[name.index("(") + 1:name.rindex(")")].strip())
        if dest is None:
            continue
        out.setdefault(sid, {})[dest] = (to_float(r["x"]), to_float(r["y"]), to_float(r["z"]))
    return out


def hs_entrances(systems, gates, stargates, end_sys):
    """Candidate entrances for a high-sec destination.

    Returns list of (station-gate distance m, hs gates, entrance id, station,
    gate path ids from entrance to destination)."""
    # BFS within high-sec from the destination.
    prev = {end_sys.id: None}
    depth = {end_sys.id: 0}
    q = deque([end_sys.id])
    while q:
        u = q.popleft()
        for v in gates.get(u, ()):
            if v not in depth and is_high_sec(systems[v]):
                depth[v] = depth[u] + 1
                prev[v] = u
                q.append(v)
    # Deterministic choice among equally short gate paths: sort each path's
    # system names alphabetically and keep the path whose sorted list comes
    # first (ties broken by travel-order names).
    # Comparing sorted name lists of equal length is unaffected by adding a
    # common system, so keeping only the best path per node is exact.
    def path_key(p):
        names = [systems[i].name for i in p]
        return (len(p), sorted(names), names)

    path_cache = {end_sys.id: ((end_sys.id,), path_key((end_sys.id,)))}

    def best_from(h):
        if h in path_cache:
            return path_cache[h][0]
        best = None
        for v in gates.get(h, ()):
            if depth.get(v) == depth[h] - 1:
                p = (h,) + best_from(v)
                k = path_key(p)
                if best is None or k < best[1]:
                    best = (p, k)
        path_cache[h] = best
        return best[0]

    def all_paths(h):
        return [best_from(h)]

    # One candidate per non-high-sec system bordering the reachable high-sec
    # area: the station closest to any of its high-sec stargates, and the
    # fewest-gates path (lexicographically smallest) to the destination.
    entrances = {}
    for h in depth:
        for s_id in gates.get(h, ()):
            s = systems[s_id]
            if is_high_sec(s) or not s.stations or not s.is_valid_destination():
                continue
            entrances.setdefault(s_id, []).append(h)
    cands = []
    for s_id, hs in entrances.items():
        s = systems[s_id]
        best_st = None
        # Station closest to any of the system's stargates into high-sec.
        gate_dests = [g for g in stargates.get(s_id, {}) if is_high_sec(systems[g])]
        for h in gate_dests:
            gpos = stargates.get(s_id, {}).get(h)
            for st in s.stations:
                p = STATION_POS.get(st)
                if gpos is None or p is None or None in p or None in gpos:
                    d = float("inf")
                else:
                    d = math.sqrt(sum((a - b) ** 2 for a, b in zip(p, gpos)))
                if best_st is None or (d, st) < best_st:
                    best_st = (d, st)
        best_path = None
        best_key = None
        for h in hs:
            for sub in all_paths(h):
                p = (s_id,) + sub
                k = path_key(p)
                if best_key is None or k < best_key:
                    best_key, best_path = k, p
        cands.append((best_st[0], len(best_path) - 1, s_id, best_st[1], best_path))
    return cands


def load_gates(sde, systems):
    """Return dict: system id -> sorted list of gate-connected system ids."""
    gates = {}
    for r in read_csv(sde, "mapSolarSystemJumps"):
        a = to_int(r.get("fromSolarSystemID"))
        b = to_int(r.get("toSolarSystemID"))
        if a is None or b is None or a == b or a not in systems or b not in systems:
            continue
        gates.setdefault(a, set()).add(b)
        gates.setdefault(b, set()).add(a)
    return {k: sorted(v) for k, v in gates.items()}


def fmt_sec(sec):
    raw = sec if sec is not None else 0.0
    v = round_sec(raw)
    if abs(v) < 1e-9:
        # Keep the sign for negative security that rounds to zero, so a
        # null-sec system is not mistaken for a 0.0 system.
        return "-0.0" if raw < 0 else "0.0"
    return f"{v:.1f}"


def dist(a, b):
    dx = a.x - b.x
    dy = a.y - b.y
    dz = a.z - b.z
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def build_neighbors(nodes, max_range, origins=None):
    """Return adjacency dict: origin system id -> list of (node id, distance).

    When ``origins`` is None the origins are the nodes themselves."""
    if origins is not None:
        import numpy as np
        adj = {o.id: [] for o in origins}
        if not nodes:
            return adj
        pos = np.array([[n.x, n.y, n.z] for n in nodes], dtype=np.float64)
        for o in origins:
            d = np.sqrt(((pos - np.array([o.x, o.y, o.z])) ** 2).sum(axis=1))
            for j in np.nonzero(d <= max_range)[0]:
                m = nodes[j]
                if m.id != o.id:
                    adj[o.id].append((m.id, dist(o, m)))
        return adj
    try:
        import numpy as np
    except ImportError:  # pragma: no cover
        np = None
    adj = {n.id: [] for n in nodes}
    if np is not None and len(nodes) > 1:
        pos = np.array([[n.x, n.y, n.z] for n in nodes], dtype=np.float64)
        for i, n in enumerate(nodes):
            d = np.sqrt(((pos - pos[i]) ** 2).sum(axis=1))
            idx = np.nonzero(d <= max_range)[0]
            for j in idx:
                if j != i:
                    m = nodes[j]
                    adj[n.id].append((m.id, dist(n, m)))
    else:
        for i, n in enumerate(nodes):
            for m in nodes[i + 1:]:
                d = dist(n, m)
                if d <= max_range:
                    adj[n.id].append((m.id, d))
                    adj[m.id].append((n.id, d))
    return adj


def jump_state(tf, tc, d, reduction):
    """Apply waiting and a jump. Returns (wait, new_tf, new_tc)."""
    wait = 0.0
    if tc > 0:
        wait = tc
        tf = max(0.0, tf - tc)
        tc = 0.0
    eff = d * (1.0 - reduction / 100.0)
    if tf <= 0 and tc <= 0:
        new_tf = 10.0 * (1.0 + eff)
        new_tc = 1.0 + eff
    else:
        new_tf = max(tf, 10.0) * (1.0 + eff)
        new_tc = tf / 10.0
    new_tf = max(0.0, min(new_tf, FATIGUE_CAP))
    new_tc = max(0.0, min(new_tc, COOLDOWN_CAP))
    return wait, new_tf, new_tc


def cloak_adjacency(systems, nodes, max_range, gates):
    """Adjacency where each leg may begin with one gate. Entries are
    (target id, distance, gate system id or None); for every target only the
    best option is kept (shortest jump, direct preferred, then gate name)."""
    direct = build_neighbors(nodes, max_range)
    gate_ids = set()
    for n in nodes:
        gate_ids.update(gates.get(n.id, ()))
    origins = [systems[g] for g in sorted(gate_ids)]
    via = build_neighbors(nodes, max_range, origins)
    adj = {}
    for n in nodes:
        best = {}
        for v, d in direct[n.id]:
            best[v] = (round(d, 9), 0, "", d, None)
        for g in gates.get(n.id, ()):
            gname = systems[g].name
            for v, d in via[g]:
                if v == n.id:
                    continue
                key = (round(d, 9), 1, gname, d, g)
                cur = best.get(v)
                if cur is None or key[:3] < cur[:3]:
                    best[v] = key
        adj[n.id] = [(v, k[3], k[4]) for v, k in best.items()]
    return adj


def build_graph(systems, start_sys, max_range, gates=None):
    nodes = [s for s in systems.values() if s.stations and s.is_valid_destination()]
    if start_sys not in nodes:
        nodes.append(start_sys)
    if gates is None:
        adj = {k: [(v, d, None) for v, d in lst]
               for k, lst in build_neighbors(nodes, max_range).items()}
    else:
        adj = cloak_adjacency(systems, nodes, max_range, gates)
    return adj


def forward_hops(adj, start_id):
    hops = {start_id: 0}
    q = deque([start_id])
    while q:
        u = q.popleft()
        for v, _, _ in adj.get(u, ()):
            if v not in hops:
                hops[v] = hops[u] + 1
                q.append(v)
    return hops


def plan_multi(systems, start_sys, targets, adj, reduction):
    """Minimum-jump routes from start to any of ``targets`` (all at the same,
    minimal hop count). Keeps every non-dominated label (waiting, LY, fatigue,
    cooldown) per system so the final choice is exact.

    Returns list of labels at targets:
    (wait, ly, tf, tc, path_names, path_ids, dists, gates_used)."""
    radj = {k: [] for k in adj}
    for u, lst in adj.items():
        for v, _, _ in lst:
            radj.setdefault(v, []).append(u)
    hops = {t: 0 for t in targets}
    q = deque(targets)
    while q:
        u = q.popleft()
        for v in radj.get(u, ()):
            if v not in hops:
                hops[v] = hops[u] + 1
                q.append(v)
    if start_sys.id not in hops:
        return []
    total = hops[start_sys.id]
    labels = {start_sys.id: [(0.0, 0.0, 0.0, 0.0, (), (start_sys.id,), (), ())]}
    for step in range(total):
        nxt = {}
        for u, labs in labels.items():
            for w, ly, tf, tc, names, ids, ds, gs in labs:
                for v, d, g in adj[u]:
                    if v == start_sys.id or hops.get(v) != total - step - 1:
                        continue
                    dw, ntf, ntc = jump_state(tf, tc, d, reduction)
                    nxt.setdefault(v, []).append(
                        (w + dw, ly + d, ntf, ntc, names + (systems[v].name,), ids + (v,),
                         ds + (d,), gs + (g,)))
        labels = {v: pareto(labs) for v, labs in nxt.items()}
    out = []
    for t in targets:
        out.extend(labels.get(t, ()))
    return out


def pareto(labs):
    def k(lab):
        ngates = sum(1 for g in lab[7] if g is not None)
        return (round(lab[0], 9), round(lab[1], 9), round(lab[2], 9), round(lab[3], 9),
                ngates, lab[4])
    labs = sorted(labs, key=k)
    kept = []
    for lab in labs:
        a = k(lab)
        dominated = False
        for o in kept:
            b = k(o)
            if b[0] <= a[0] and b[1] <= a[1] and b[2] <= a[2] and b[3] <= a[3] and b[4] <= a[4]:
                dominated = True
                break
        if not dominated:
            kept.append(lab)
    return kept


def plan(systems, start_sys, end_sys, max_range, reduction, gates=None, adj=None):
    if adj is None:
        adj = build_graph(systems, start_sys, max_range, gates)
    radj = {k: [] for k in adj}
    for u, lst in adj.items():
        for v, _, _ in lst:
            radj[v].append(u)

    # BFS backwards from end to get hop counts to end.
    hops = {end_sys.id: 0}
    q = deque([end_sys.id])
    while q:
        u = q.popleft()
        for v in radj[u]:
            if v not in hops:
                hops[v] = hops[u] + 1
                q.append(v)
    if start_sys.id not in hops:
        return None
    total = hops[start_sys.id]

    # Layered search along shortest-hop edges. Among the minimum-jump routes
    # the shortest total distance wins, then the least actual (unrounded)
    # waiting time, then the lexicographic order of the systems visited.
    # label: (wait, ly, tf, tc, path_names, path_ids, dists, gates_used)
    labels = {start_sys.id: (0.0, 0.0, 0.0, 0.0, (), (start_sys.id,), (), ())}
    for step in range(total):
        nxt = {}
        for u, (w, ly, tf, tc, names, ids, ds, gs) in labels.items():
            for v, d, g in adj[u]:
                if v == start_sys.id or hops.get(v) != total - step - 1:
                    continue
                dw, ntf, ntc = jump_state(tf, tc, d, reduction)
                lab = (w + dw, ly + d, ntf, ntc, names + (systems[v].name,), ids + (v,),
                       ds + (d,), gs + (g,))
                cur = nxt.get(v)
                if cur is None or label_key(lab) < label_key(cur):
                    nxt[v] = lab
        labels = nxt
    return labels.get(end_sys.id)


def label_key(lab):
    ngates = sum(1 for g in lab[7] if g is not None)
    return (round(lab[1], 9), round(lab[0], 9), ngates, lab[4])


def ceil_eps(x):
    return int(math.ceil(round(x, 6)))


def fmt_time(minutes):
    m = max(0, ceil_eps(minutes))
    return f"{m // 60:02d}:{m % 60:02d}"


def main():
    ap = argparse.ArgumentParser(description="Jump Freighter route planner")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--sde", required=True)
    ap.add_argument("--range", type=int, default=10)
    ap.add_argument("--fuel", type=int, default=10000)
    ap.add_argument("--reduction", type=int, default=90)
    ap.add_argument("--cloak", action="store_true",
                    help="allow taking one gate after each undock before jumping")
    ap.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates", type=int,
                    default=0,
                    help="extra high-sec gates allowed for a closer entrance station")
    args = ap.parse_args()
    if args.max_extra_gates < 0:
        fail("--max-extra-gates must be a non-negative integer")

    if not 5 <= args.range <= 10:
        fail("--range must be an integer in [5, 10]")
    if not 1 <= args.fuel <= 10000:
        fail("--fuel must be an integer in [1, 10000]")
    if not 0 <= args.reduction <= 100:
        fail("--reduction must be an integer in [0, 100]")
    if not os.path.isdir(args.sde):
        fail(f"SDE directory not found: {args.sde}")

    systems, stations = load(args.sde)
    if args.start not in stations:
        fail(f"unknown start station: {args.start}")
    if args.end not in stations:
        fail(f"unknown end station: {args.end}")
    start_sys = systems[stations[args.start]]
    end_sys = systems[stations[args.end]]
    hs_dest = is_high_sec(end_sys)
    if not hs_dest and not end_sys.is_valid_destination():
        fail(f"end station is not in a valid jump destination system: {args.end}")

    out = [f"START: {args.start}"]
    go_path = None
    jump_end_station = args.end
    if hs_dest and start_sys.id != end_sys.id:
        all_gates = load_gates(args.sde, systems)
        stargates = load_stargates(args.sde, systems)
        cands = hs_entrances(systems, all_gates, stargates, end_sys)
        if not cands:
            fail("no route found")
        jf_gates = all_gates if args.cloak else None
        adj = build_graph(systems, start_sys, args.range, jf_gates)
        fhops = forward_hops(adj, start_sys.id)
        cands = [c for c in cands if c[2] in fhops]
        if not cands:
            fail("no route found")
        # Baseline: the reachable entrance with the fewest high-sec gates whose
        # station is closest to its gate. Entrances needing up to
        # --max-extra-gates more high-sec gates are eligible only when their
        # station is closer to the gate than the baseline's.
        min_g = min(c[1] for c in cands)
        base = min((c for c in cands if c[1] == min_g),
                   key=lambda c: (round(c[0], 0), systems[c[2]].name))
        eligible = [base] + [c for c in cands if c is not base
                             and c[1] <= min_g + args.max_extra_gates
                             and round(c[0], 0) < round(base[0], 0)]
        # Fewest jumps, then least LY, then least waiting, then fewest
        # high-sec gates, station-gate distance and system names.
        min_hops = min(fhops[c[2]] for c in eligible)
        eligible = [c for c in eligible if fhops[c[2]] == min_hops]
        by_ent = {c[2]: c for c in eligible}
        if min_hops == 0:
            labs = [(0.0, 0.0, 0.0, 0.0, (), (start_sys.id,), (), ())]
        else:
            labs = plan_multi(systems, start_sys, list(by_ent), adj, 90)
        chosen = None
        chosen_key = None
        for lab in labs:
            c = by_ent[lab[5][-1]]
            ngates = sum(1 for g in lab[7] if g is not None)
            names = tuple(systems[i].name for i in lab[5]) + \
                tuple(systems[i].name for i in c[4][1:])
            key = (round(lab[1], 9), round(lab[0], 9), c[1], round(c[0], 0), ngates, names)
            if chosen_key is None or key < chosen_key:
                chosen, chosen_key = (c, lab), key
        if chosen is None:
            fail("no route found")
        c, best = chosen
        go_path = c[4]
        jump_end_station = c[3]
    elif start_sys.id == end_sys.id:
        best = (0.0, 0.0, 0.0, 0.0, (), (start_sys.id,), (), ())
    else:
        # Route choice always uses the default 90% reduction; --reduction only
        # changes the reported fatigue, cooldown and waiting figures.
        gates = load_gates(args.sde, systems) if args.cloak else None
        best = plan(systems, start_sys, end_sys, args.range, 90, gates)
        if best is None:
            fail("no route found")

    ids = best[5]
    ds = best[6]
    gs = best[7]
    tf = tc = 0.0
    total_wait = 0.0
    total_ly = 0.0
    for i, d in enumerate(ds):
        sysobj = systems[ids[i + 1]]
        w, tf, tc = jump_state(tf, tc, d, args.reduction)
        total_wait += w
        total_ly += d
        iso_k = ceil_eps(args.fuel * d / 1000.0)
        out.append("UNDOCK")
        if gs[i] is not None:
            a = systems[ids[i]]
            b = systems[gs[i]]
            out.append(f"GO: {a.name} ({fmt_sec(a.sec)}) -> {b.name} ({fmt_sec(b.sec)})")
        out.append(f"JUMP {d:.2f} LY: {sysobj.name} ({iso_k:,}K isotopes)")
        station = jump_end_station if i == len(ds) - 1 else sysobj.stations[0]
        out.append(f"DOCK: {station}")
    if go_path is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{systems[g].name} ({fmt_sec(systems[g].sec)})" for g in go_path))
        out.append(f"DOCK: {args.end}")
    elif not ds:
        out.append(f"DOCK: {args.end}")
    total_iso_k = ceil_eps(args.fuel * total_ly / 1000.0)
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_time(tc)}")
    out.append(f"  End Fatigue: {fmt_time(tf)}")
    out.append(f"  Isotopes Used: {total_iso_k:,}K")
    out.append(f"  Time Waiting: {fmt_time(total_wait)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
