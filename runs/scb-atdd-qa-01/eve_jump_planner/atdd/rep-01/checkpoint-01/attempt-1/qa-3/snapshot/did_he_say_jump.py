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
POCHVEN_REGION_ID = "10000070"
ZARZAKH = "Zarzakh"
MAX_FATIGUE = 300.0  # minutes
MAX_COOLDOWN = 30.0  # minutes
EPS = 1e-9
MAX_LABELS_PER_NODE = 100000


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
    with _open_csv(sde_dir, "staStations") as fh:
        for row in csv.DictReader(fh):
            sys_ = systems.get(row["solarSystemID"])
            if sys_ is None:
                continue
            name = row["stationName"]
            stations[name] = sys_
            sys_.stations.append(name)
    for s in systems.values():
        s.stations.sort(key=station_sort_key)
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
        # Cooldown is 1 + effective distance: the only rule consistent with
        # the spec example (Turnur -> Ahbazon ends with cooldown 00:02).
        new_c = 1 + eff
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


def plan_route(start_sys, end_sys, systems, rng, reduction):
    if start_sys is end_sys:
        return []
    nodes = [s for s in systems.values() if s.stations and not s.is_blocked_midpoint]
    if start_sys not in nodes:
        nodes.append(start_sys)
    grid = Grid(nodes, float(rng))
    nb_cache = {}

    def neighbors(s):
        r = nb_cache.get(s.id)
        if r is None:
            r = grid.neighbors(s, rng)
            nb_cache[s.id] = r
        return r

    # BFS from end to get hop counts (distance symmetric). Start system is
    # never a valid intermediate target unless it's a valid destination.
    hops = {end_sys.id: 0}
    q = deque([end_sys])
    while q:
        u = q.popleft()
        if u is start_sys:
            break
        for v, _d in neighbors(u):
            if v.id not in hops:
                if v is start_sys or not v.is_blocked_midpoint:
                    hops[v.id] = hops[u.id] + 1
                    q.append(v)
    if start_sys.id not in hops:
        raise PlanError("No route found within jump range")

    factor = (100 - reduction) / 100.0
    # label: (wait, ly, fatigue, cooldown, names_tuple, legs_tuple)
    layer = {start_sys.id: [(0.0, 0.0, 0.0, 0.0, (), ())]}
    sys_by_id = {s.id: s for s in nodes}
    remaining = hops[start_sys.id]
    while remaining > 0:
        nxt = {}
        for uid, labels in layer.items():
            u = sys_by_id[uid]
            for v, d in neighbors(u):
                if hops.get(v.id) != remaining - 1 or v.is_blocked_midpoint:
                    continue
                for wait, ly, f, c, names, legs in labels:
                    f2, c2, w = wait_out(f, c)
                    f3, c3 = apply_jump(f2, c2, d * factor)
                    nxt.setdefault(v.id, []).append(
                        (wait + w, ly + d, f3, c3, names + (v.name,), legs + ((v, d),))
                    )
        for vid, labels in nxt.items():
            nxt[vid] = _prune(labels)
        layer = nxt
        remaining -= 1
    final = layer[end_sys.id]
    # Waiting time is compared as reported (ceiled to whole minutes).
    best = min(final, key=lambda l: (ceil_eps(l[0]), round(l[1], 9), l[4]))
    return list(best[5])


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
    if end_sys.is_restricted:
        raise PlanError(f"End station is in a restricted system: {end_sys.name}")

    legs = plan_route(start_sys, end_sys, systems, args.range, args.reduction)
    factor = (100 - args.reduction) / 100.0

    out = [f"START: {args.start}"]
    fatigue = cooldown = waited = total_ly = total_iso = 0.0
    for i, (sys_, d) in enumerate(legs):
        fatigue, cooldown, w = wait_out(fatigue, cooldown)
        waited += w
        fatigue, cooldown = apply_jump(fatigue, cooldown, d * factor)
        iso = d * args.fuel
        total_iso += iso
        total_ly += d
        dock = args.end if i == len(legs) - 1 else sys_.stations[0]
        out.append("UNDOCK")
        out.append(f"JUMP {d:.2f} LY: {sys_.name} ({fmt_k(iso)} isotopes)")
        out.append(f"DOCK: {dock}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_minutes(cooldown)}")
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
    args = p.parse_args(argv)
    try:
        run(args)
    except PlanError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
