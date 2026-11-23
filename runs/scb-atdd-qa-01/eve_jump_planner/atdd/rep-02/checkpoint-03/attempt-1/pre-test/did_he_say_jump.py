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
    with _open_csv(sde_dir, "staStations") as fh:
        for r in csv.DictReader(fh):
            sid = int(r["stationID"])
            sysid = r["solarSystemID"]
            if sysid not in systems:
                continue
            name = r["stationName"]
            if name not in stations or sid < stations[name][0]:
                stations[name] = (sid, sysid)
            by_system.setdefault(sysid, []).append((sid, name))
    for lst in by_system.values():
        lst.sort()
    return systems, stations, by_system


def load_gates(sde_dir, systems):
    gates = {}
    with _open_csv(sde_dir, "mapSolarSystemJumps") as fh:
        for r in csv.DictReader(fh):
            a, b = r["fromSolarSystemID"], r["toSolarSystemID"]
            if a in systems and b in systems:
                gates.setdefault(a, set()).add(b)
    return {k: sorted(v, key=lambda x: systems[x].name)
            for k, v in gates.items()}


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

    Spec formula, applied literally: the first jump sets
    t_f = 10 * (1 + eff) and t_c = 1 + eff. Every later jump first waits out
    the remaining cooldown, then t_f <- max(t_f, 10) * (1 + eff) and
    t_c <- t_f / 10, with t_f <= 5 h and t_c <= 30 min.
    """
    wait = cooldown
    eff = d_ly * (100 - reduction) / 100.0
    if fatigue <= 0.0:
        new_f = 10.0 * (1.0 + eff)
        new_c = 1.0 + eff
    else:
        new_f = min(max(fatigue, 10.0) * (1.0 + eff), MAX_FATIGUE)
        new_c = new_f / 10.0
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
    return p.parse_args(argv)


def run(args):
    systems, stations, by_system = load_sde(args.sde)
    if args.start not in stations:
        raise PlanError(f"start '{args.start}' is not a station")
    if args.end not in stations:
        raise PlanError(f"end '{args.end}' is not a station")
    start_sys = stations[args.start][1]
    end_sys = stations[args.end][1]
    if not is_valid_destination(systems[end_sys]):
        raise PlanError(f"end '{args.end}' is not a valid jump destination")

    candidates = {sid for sid in by_system
                  if is_valid_destination(systems[sid])}
    candidates.add(end_sys)
    candidates.discard(start_sys)

    out = [f"START: {args.start}"]
    if start_sys == end_sys:
        if args.start != args.end:
            out += ["UNDOCK", f"DOCK: {args.end}"]
        wait = ly = fat = cd = 0.0
        iso = 0
    else:
        gates = load_gates(args.sde, systems) if args.cloak else None
        wait, ly, fat, cd, names, ids, dists, gate_path = plan(
            systems, start_sys, end_sys, candidates,
            args.range, args.fuel, args.reduction, gates)
        # Total isotopes: sum of the per-jump amounts (each ceiled to 1K).
        iso = 0
        here = start_sys
        for i, (name, sid, d, gate) in enumerate(
                zip(names, ids, dists, gate_path)):
            k = isotopes_k(d, args.fuel)
            iso += k
            # Midpoints: dock at the system's station with the lowest ID.
            dock = args.end if i == len(ids) - 1 else by_system[sid][0][1]
            out.append("UNDOCK")
            if gate is not None:
                a, b = systems[here], systems[gate]
                out.append(f"GO: {a.name} ({fmt_security(a.security)}) -> "
                           f"{b.name} ({fmt_security(b.security)})")
            here = sid
            out.append(f"JUMP {d:.2f} LY: {name} ({k}K isotopes)")
            out.append(f"DOCK: {dock}")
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
