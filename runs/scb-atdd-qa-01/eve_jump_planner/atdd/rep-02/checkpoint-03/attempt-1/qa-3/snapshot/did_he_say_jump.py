#!/usr/bin/env python3
"""Plan Jump Freighter logistics runs between two stations."""
import argparse
import bz2
import csv
import math
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

LY_METERS = 9460730472580800.0
POCHVEN_REGION = "10000070"
ZARZAKH_SYSTEM = "30100000"
MAX_FATIGUE = 300.0
MAX_COOLDOWN = 30.0
EPS = 1e-9


class PlanError(Exception):
    pass


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def _open_csv(sde_dir, base):
    for name in (base + ".csv.bz2", base + ".csv"):
        p = Path(sde_dir) / name
        if p.exists():
            if name.endswith(".bz2"):
                return bz2.open(p, "rt", encoding="utf-8", newline="")
            return open(p, "r", encoding="utf-8", newline="")
    raise PlanError(f"missing SDE file {base}.csv.bz2 in {sde_dir}")


class System:
    __slots__ = ("id", "name", "pos", "security", "region")

    def __init__(self, sid, name, pos, security, region):
        self.id = sid
        self.name = name
        self.pos = pos
        self.security = security
        self.region = region


def load_sde(sde_dir):
    systems = {}
    with _open_csv(sde_dir, "mapSolarSystems") as fh:
        for r in csv.DictReader(fh):
            systems[r["solarSystemID"]] = System(
                r["solarSystemID"], r["solarSystemName"],
                (float(r["x"]), float(r["y"]), float(r["z"])),
                r["security"], r["regionID"])
    stations = {}  # name -> (stationID, systemID)
    by_system = {}  # systemID -> list of (stationID, name)
    station_pos = {}  # stationID -> (x, y, z) inside its system
    with _open_csv(sde_dir, "staStations") as fh:
        for r in csv.DictReader(fh):
            sid = int(r["stationID"])
            sysid = r["solarSystemID"]
            if sysid not in systems:
                continue
            name = r["stationName"]
            try:
                station_pos[sid] = (float(r["x"]), float(r["y"]),
                                    float(r["z"]))
            except (KeyError, TypeError, ValueError):
                pass
            if name not in stations or sid < stations[name][0]:
                stations[name] = (sid, sysid)
            by_system.setdefault(sysid, []).append((sid, name))
    for lst in by_system.values():
        lst.sort()
    return systems, stations, by_system, station_pos


def load_gates(sde_dir, systems):
    gates = {}
    with _open_csv(sde_dir, "mapSolarSystemJumps") as fh:
        for r in csv.DictReader(fh):
            a, b = r["fromSolarSystemID"], r["toSolarSystemID"]
            if a in systems and b in systems:
                gates.setdefault(a, set()).add(b)
    return {k: sorted(v, key=lambda x: systems[x].name)
            for k, v in gates.items()}


def load_stargates(sde_dir, systems):
    """Return {(systemID, destination system name): (x, y, z)}."""
    res = {}
    with _open_csv(sde_dir, "mapDenormalize") as fh:
        header = next(csv.reader([fh.readline()]))
        idx = {k: i for i, k in enumerate(header)}
        gi = idx["groupID"]
        for line in fh:
            parts = line.split(",", gi + 1)
            if len(parts) <= gi or parts[gi] != "10":
                continue
            row = next(csv.reader([line]))
            sysid = row[idx["solarSystemID"]]
            if sysid not in systems:
                continue
            name = row[idx["itemName"]]
            if name.startswith("Stargate (") and name.endswith(")"):
                name = name[len("Stargate ("):-1]
            try:
                pos = (float(row[idx["x"]]), float(row[idx["y"]]),
                       float(row[idx["z"]]))
            except ValueError:
                continue
            res[(sysid, name)] = pos
    return res


def can_jump_from(system):
    """Jump drives cannot be activated in Pochven, Zarzakh or wormholes."""
    if system.region == POCHVEN_REGION or system.id == ZARZAKH_SYSTEM:
        return False
    if system.name == "Zarzakh":
        return False
    try:
        if int(system.region) >= 11000000:
            return False
    except ValueError:
        pass
    return True


def fmt_security(security):
    try:
        return str(Decimal(security).quantize(Decimal("0.1"),
                                              rounding=ROUND_HALF_UP))
    except Exception:
        return str(security)


def is_high_sec(security):
    try:
        sec = Decimal(security).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    except Exception:
        return False
    return sec >= Decimal("0.5")


def is_restricted(system):
    """Pochven, Zarzakh and wormhole space."""
    if system.region == POCHVEN_REGION or system.id == ZARZAKH_SYSTEM:
        return True
    if system.name == "Zarzakh":
        return True
    try:
        if int(system.region) >= 11000000:
            return True
    except ValueError:
        pass
    return False


def is_valid_destination(system):
    if system.region == POCHVEN_REGION or system.id == ZARZAKH_SYSTEM:
        return False
    if system.name == "Zarzakh":
        return False
    # Wormhole space (jump drives cannot be used there).
    try:
        if int(system.region) >= 11000000:
            return False
    except ValueError:
        pass
    return not is_high_sec(system.security)


def distance_ly(a, b):
    ax, ay, az = a.pos
    bx, by, bz = b.pos
    return math.sqrt((ax - bx) ** 2 + (ay - by) ** 2 + (az - bz) ** 2) / LY_METERS


# --------------------------------------------------------------------------
# Fatigue model
# --------------------------------------------------------------------------

def apply_jump(fatigue, cooldown, d_ly, reduction):
    """Return (wait, new_fatigue, new_cooldown) for a jump of d_ly.

    The first jump sets t_f = 10 * (1 + eff) and t_c = 1 + eff. Every later
    jump first waits out the remaining cooldown (fatigue decays by the time
    waited), then t_f <- max(t_f, 10) * (1 + eff) and
    t_c <- max(t_f_before_jump / 10, 1 + eff), with t_f <= 5 h and
    t_c <= 30 min. This reproduces the spec example (00:02 / 00:21).
    """
    wait = cooldown
    eff = d_ly * (100 - reduction) / 100.0
    if fatigue <= 0.0:
        new_f = 10.0 * (1.0 + eff)
        new_c = 1.0 + eff
    else:
        pre = max(fatigue - cooldown, 0.0)
        new_f = min(max(pre, 10.0) * (1.0 + eff), MAX_FATIGUE)
        new_c = max(pre / 10.0, 1.0 + eff)
    new_f = min(max(new_f, 0.0), MAX_FATIGUE)
    new_c = min(max(new_c, 0.0), MAX_COOLDOWN)
    return wait, new_f, new_c


def ceil_eps(x):
    return int(math.ceil(x - EPS)) if x > EPS else 0


def fmt_minutes(x):
    m = ceil_eps(x)
    return f"{m // 60:02d}:{m % 60:02d}"


def isotopes_k(d_ly, fuel):
    return ceil_eps(d_ly * fuel / 1000.0)


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

def plan(systems, start_sys, end_sys, candidates, max_range, fuel, reduction,
         gates=None):
    """Fewest jumps, then least waiting, then fewest LY.

    With ``gates`` (cloak mode) each undock may first take one gate and jump
    from the neighbouring system. For each (from, to) pair the origin giving
    the shortest jump is used (it is never worse for fatigue, LY or fuel).
    """
    cand_list = sorted(candidates)
    pos = {v: systems[v].pos for v in cand_list}
    r2 = (max_range * LY_METERS) ** 2
    neigh_cache = {}

    def neighbors(u):
        """List of (v, distance_ly, gate_system_or_None)."""
        if u in neigh_cache:
            return neigh_cache[u]
        origins = [(None, systems[u])]
        if gates is not None:
            for g in gates.get(u, ()):
                if can_jump_from(systems[g]):
                    origins.append((g, systems[g]))
        best = {}
        for gate, so in origins:
            ox, oy, oz = so.pos
            for v in cand_list:
                if v == u or v == so.id:
                    continue
                x, y, z = pos[v]
                d2 = (x - ox) ** 2 + (y - oy) ** 2 + (z - oz) ** 2
                if d2 <= r2 * (1 + 1e-12):
                    d = math.sqrt(d2) / LY_METERS
                    if d > max_range:
                        continue
                    cur = best.get(v)
                    if cur is None or d < cur[0] - 1e-12:
                        best[v] = (d, gate)
        res = [(v, d, g) for v, (d, g) in sorted(best.items())]
        neigh_cache[u] = res
        return res

    def neighbor_ids(u):
        return [v for v, _, _ in neighbors(u)]

    # Layers from the start.
    from_start = {}
    frontier = [start_sys]
    depth = 0
    seen = {start_sys}
    while frontier and end_sys not in from_start:
        depth += 1
        nxt = []
        for u in frontier:
            for v in neighbor_ids(u):
                if v not in seen:
                    seen.add(v)
                    from_start[v] = depth
                    nxt.append(v)
        frontier = nxt
    if end_sys not in from_start:
        raise PlanError("no route found within jump range")
    k = from_start[end_sys]
    # Distance (in jumps) to the end: reverse adjacency restricted to the
    # nodes reachable from the start within k - 1 jumps (the cloak graph is
    # not symmetric).
    rev = {}
    layer_nodes = [start_sys] + [v for v, l in from_start.items() if l < k]
    for u in layer_nodes:
        for v in neighbor_ids(u):
            rev.setdefault(v, []).append(u)
    to_end = {end_sys: 0}
    frontier = [end_sys]
    depth = 0
    while frontier and depth < k:
        depth += 1
        nxt = []
        for v in frontier:
            for u in rev.get(v, ()):
                if u not in to_end:
                    to_end[u] = depth
                    nxt.append(u)
        frontier = nxt

    # Labels: (wait, ly, fatigue, cooldown, names_path, ids_path, dists, gates)
    labels = {start_sys: [(0.0, 0.0, 0.0, 0.0, (), (), (), ())]}
    for layer in range(1, k + 1):
        new_labels = {}
        for node, labs in labels.items():
            for v, d, g in neighbors(node):
                if from_start.get(v) != layer or to_end.get(v) != k - layer:
                    continue
                for (w, ly, f, c, names, ids, ds, gs) in labs:
                    dw, nf, nc = apply_jump(f, c, d, reduction)
                    lab = (w + dw, ly + d, nf, nc,
                           names + (systems[v].name,), ids + (v,), ds + (d,),
                           gs + (g,))
                    new_labels.setdefault(v, []).append(lab)
        labels = {}
        for v, labs in new_labels.items():
            labels[v] = pareto(labs)

    final = labels.get(end_sys)
    if not final:
        raise PlanError("no route found within jump range")
    best = min(final, key=lambda l: (ceil_eps(l[0]), l[1], l[4]))
    return best


def pareto(labs):
    labs.sort(key=lambda l: (l[0], l[1], l[2], l[3], l[4]))
    kept = []
    for lab in labs:
        dominated = False
        for o in kept:
            if (o[0] <= lab[0] + 1e-12 and o[1] <= lab[1] + 1e-12
                    and o[2] <= lab[2] + 1e-12 and o[3] <= lab[3] + 1e-12
                    and o[4] <= lab[4]):
                dominated = True
                break
        if not dominated:
            kept.append(lab)
    return kept


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def bounded_int(lo, hi, name):
    def conv(text):
        try:
            v = int(str(text).replace(",", "").replace("_", ""))
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be an integer")
        if not lo <= v <= hi:
            raise argparse.ArgumentTypeError(f"{name} must be in [{lo},{hi}]")
        return v
    return conv


def parse_args(argv):
    p = argparse.ArgumentParser(description="Jump Freighter route planner")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=bounded_int(5, 10, "range"), default=10)
    p.add_argument("--fuel", type=bounded_int(1, 10000, "fuel"), default=10000)
    p.add_argument("--reduction", type=bounded_int(0, 100, "reduction"),
                   default=90)
    p.add_argument("--cloak", action="store_true",
                   help="allow taking one gate after each undock and "
                        "jumping from cloak on the other side")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                   type=bounded_int(0, 1000, "max-extra-gates"), default=0,
                   help="extra high-sec gates accepted for an entry station "
                        "closer to its stargate (high-sec destinations)")
    return p.parse_args(argv)


def hs_entries(systems, by_system, station_pos, gates, stargates, dest):
    """Candidate entry points for a high-sec destination.

    Returns a list of dicts with keys entry, station, gate_dist, path
    (system IDs from the entry to ``dest``) and n_gates. Paths only cross
    high-sec systems; among equal-length paths the lexicographically
    smallest (by system names) is used.
    """
    # BFS from the destination through high-sec systems only.
    dist = {dest: 0}
    order = [dest]
    i = 0
    while i < len(order):
        u = order[i]
        i += 1
        for v in gates.get(u, ()):
            if v not in dist and is_high_sec(systems[v].security):
                dist[v] = dist[u] + 1
                order.append(v)

    def path_from(u):
        path = [u]
        while path[-1] != dest:
            cur = path[-1]
            nxt = [v for v in gates.get(cur, ()) if dist.get(v) == dist[cur] - 1]
            path.append(min(nxt, key=lambda x: systems[x].name))
        return path

    res = []
    for u in order:
        for e in gates.get(u, ()):
            se = systems[e]
            if is_high_sec(se.security) or is_restricted(se):
                continue
            if e not in by_system:
                continue
            gpos = stargates.get((e, systems[u].name))
            best = None
            for sid, sname in by_system[e]:
                spos = station_pos.get(sid)
                if gpos is None or spos is None:
                    d = math.inf
                else:
                    d = math.dist(gpos, spos)
                if best is None or (d, sid) < (best[0], best[1]):
                    best = (d, sid, sname)
            res.append({
                "entry": e, "station": best[2], "gate_dist": best[0],
                "path": [e] + path_from(u), "n_gates": dist[u] + 1,
            })
    return res


def plan_legs(args, systems, by_system, start_sys, target_sys, gates):
    """Jump plan from start_sys to target_sys (a valid jump destination)."""
    if start_sys == target_sys:
        return 0.0, 0.0, 0.0, 0.0, (), (), (), ()
    candidates = {sid for sid in by_system
                  if is_valid_destination(systems[sid])}
    candidates.add(target_sys)
    candidates.discard(start_sys)
    return plan(systems, start_sys, target_sys, candidates, args.range,
                args.fuel, args.reduction, gates if args.cloak else None)


def run(args):
    systems, stations, by_system, station_pos = load_sde(args.sde)
    if args.start not in stations:
        raise PlanError(f"start '{args.start}' is not a station")
    if args.end not in stations:
        raise PlanError(f"end '{args.end}' is not a station")
    start_sys = stations[args.start][1]
    end_sys = stations[args.end][1]
    end_system = systems[end_sys]
    high_sec_end = (is_high_sec(end_system.security)
                    and not is_restricted(end_system))
    if not high_sec_end and not is_valid_destination(end_system):
        raise PlanError(f"end '{args.end}' is not a valid jump destination")

    gates = None
    if args.cloak or (high_sec_end and start_sys != end_sys):
        gates = load_gates(args.sde, systems)

    hs_path = None
    if start_sys == end_sys:
        jump_target = end_sys
        target_station = args.end
        result = None
    elif not high_sec_end:
        jump_target = end_sys
        target_station = args.end
        result = plan_legs(args, systems, by_system, start_sys, end_sys,
                           gates)
    else:
        stargates = load_stargates(args.sde, systems)
        options = hs_entries(systems, by_system, station_pos, gates,
                             stargates, end_sys)
        if not options:
            raise PlanError(f"no entry system found for '{args.end}'")
        min_gates = min(o["n_gates"] for o in options)
        allowed = [o for o in options
                   if o["n_gates"] <= min_gates + args.max_extra_gates]
        allowed.sort(key=lambda o: (o["gate_dist"], o["n_gates"]))
        best = None
        for o in allowed:
            if best is not None and (o["gate_dist"], o["n_gates"]) > \
                    (best[0]["gate_dist"], best[0]["n_gates"]):
                break
            try:
                r = plan_legs(args, systems, by_system, start_sys,
                              o["entry"], gates)
            except PlanError:
                continue
            key = (o["gate_dist"], o["n_gates"], len(r[5]), ceil_eps(r[0]),
                   round(r[1], 9), r[4],
                   tuple(systems[x].name for x in o["path"]))
            if best is None or key < best[1]:
                best = (o, key, r)
        if best is None:
            raise PlanError("no route found within jump range")
        o, _, result = best
        jump_target = o["entry"]
        target_station = o["station"]
        hs_path = o["path"]

    out = [f"START: {args.start}"]
    if result is None:
        if args.start != args.end:
            out += ["UNDOCK", f"DOCK: {args.end}"]
        wait = ly = fat = cd = 0.0
        iso = 0
    else:
        wait, ly, fat, cd, names, ids, dists, gate_path = result
        # Total isotopes: raw total of all jumps, rounded up to 1K.
        iso_raw = 0.0
        here = start_sys
        for i, (name, sid, d, gate) in enumerate(
                zip(names, ids, dists, gate_path)):
            k = isotopes_k(d, args.fuel)
            iso_raw += d * args.fuel / 1000.0
            # Midpoints: dock at the system's station with the highest ID.
            if i == len(ids) - 1:
                dock = target_station
            else:
                dock = by_system[sid][-1][1]
            out.append("UNDOCK")
            if gate is not None:
                a, b = systems[here], systems[gate]
                out.append(f"GO: {a.name} ({fmt_security(a.security)}) -> "
                           f"{b.name} ({fmt_security(b.security)})")
            here = sid
            out.append(f"JUMP {d:.2f} LY: {name} ({k}K isotopes)")
            out.append(f"DOCK: {dock}")
        iso = ceil_eps(iso_raw)
        # Total LY is the sum of the per-jump distances as printed.
        ly = float(sum((Decimal(f"{d:.2f}") for d in dists), Decimal(0)))
        if hs_path is not None:
            # Starting in the entry system: undock and gate in directly.
            out.append("UNDOCK")
            out.append("GO: " + " -> ".join(
                f"{systems[x].name} ({fmt_security(systems[x].security)})"
                for x in hs_path))
            out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_minutes(cd)}")
    out.append(f"  End Fatigue: {fmt_minutes(fat)}")
    out.append(f"  Isotopes Used: {iso:,}K")
    out.append(f"  Time Waiting: {fmt_minutes(wait)}")
    out.append(f"  Total LY: {ly:.2f}")
    return "\n".join(out)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        text = run(args)
    except PlanError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
