"""Hauling route planner for New Eden using the EVE Static Data Export."""
import argparse
import bz2
import csv
import heapq
import math
import os
import sys

AU_IN_M = 149_597_870_700
ZARZAKH = "Zarzakh"
ZARZAKH_LOCK_SECONDS = 6 * 3600
STARGATE_GROUP_ID = "10"


# --------------------------------------------------------------------------- data

def _read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


class Universe:
    def __init__(self, sde_dir):
        self.system_name = {}
        self.system_sec = {}
        self.system_id = {}
        for r in _read_csv(sde_dir, "mapSolarSystems.csv.bz2"):
            sid = int(r["solarSystemID"])
            self.system_name[sid] = r["solarSystemName"]
            self.system_sec[sid] = float(r["security"])
            self.system_id[r["solarSystemName"]] = sid

        self.adj = {}
        for r in _read_csv(sde_dir, "mapSolarSystemJumps.csv.bz2"):
            a, b = int(r["fromSolarSystemID"]), int(r["toSolarSystemID"])
            self.adj.setdefault(a, set()).add(b)
            self.adj.setdefault(b, set()).add(a)

        self.stations = {}  # name -> (system id, position)
        for r in _read_csv(sde_dir, "staStations.csv.bz2"):
            self.stations[r["stationName"]] = (
                int(r["solarSystemID"]),
                (float(r["x"]), float(r["y"]), float(r["z"])),
            )

        # (system id, destination system id) -> gate position
        self.gates = {}
        for r in _read_csv(sde_dir, "mapDenormalize.csv.bz2"):
            if r["groupID"] != STARGATE_GROUP_ID:
                continue
            name = r["itemName"]
            if "(" not in name:
                continue
            dest_name = name[name.index("(") + 1:name.rindex(")")]
            dest = self.system_id.get(dest_name)
            if dest is None:
                continue
            self.gates[(int(r["solarSystemID"]), dest)] = (
                float(r["x"]), float(r["y"]), float(r["z"]))

        # Only keep connections that have gates on both sides.
        for a in list(self.adj):
            self.adj[a] = {b for b in self.adj[a]
                           if (a, b) in self.gates and (b, a) in self.gates}

    def resolve(self, name):
        """Return ('station'|'system', system id, position or None)."""
        if name in self.stations:
            sid, pos = self.stations[name]
            return "station", sid, pos
        if name in self.system_id:
            return "system", self.system_id[name], None
        low = name.lower()
        for st, (sid, pos) in self.stations.items():
            if st.lower() == low:
                return "station", sid, pos
        for sn, sid in self.system_id.items():
            if sn.lower() == low:
                return "system", sid, None
        return None

    def canonical_station(self, name):
        if name in self.stations:
            return name
        low = name.lower()
        for st in self.stations:
            if st.lower() == low:
                return st
        return name


# --------------------------------------------------------------------------- physics

def warp_time(distance, warp_speed_au, top_speed):
    """Time in seconds to warp `distance` meters."""
    if distance <= 0:
        return 0.0
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1.0  # guard against a zero dropout speed (ln undefined)
    k_a = warp_speed_au
    k_d = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    if distance < d_min:
        v_warp = distance * k_a * k_d / (k_a + k_d)
        t_cruise = 0.0
    else:
        t_cruise = (distance - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a
    t_decel = math.log(v_warp / v_drop) / k_d
    return t_accel + t_cruise + t_decel


# --------------------------------------------------------------------------- planner

def plan(uni, start, end, align, top_speed, warp_speed, dock_time, gate_time):
    align_t = math.ceil(align)
    zar = uni.system_id.get(ZARZAKH)

    def travel(p, q):
        d = math.dist(p, q)
        if d <= 0:
            return 0.0
        return align_t + warp_time(d, warp_speed, top_speed)

    s_kind, s_sys, s_pos = start
    e_kind, e_sys, e_pos = end

    if s_kind == "station":
        pos, docked = s_pos, True
    else:
        neigh = uni.adj.get(s_sys, set())
        if neigh:
            first = min(neigh, key=lambda x: uni.system_name[x])
            pos = uni.gates[(s_sys, first)]
        else:
            pos = (0.0, 0.0, 0.0)
        docked = False

    # Trivial: already at the destination.
    if e_kind == "system" and s_sys == e_sys:
        return 0.0, [s_sys]
    if e_kind == "station" and s_kind == "station" and s_pos == e_pos and s_sys == e_sys:
        return 0.0, [s_sys]

    # state: (time, counter, system, position, docked, lock_gate_dest, lock_time, path)
    counter = 0
    pq = [(0.0, counter, s_sys, pos, docked, None, 0.0, (s_sys,))]
    seen = set()
    while pq:
        t, _, sy, p, dk, lock, lock_t, path = heapq.heappop(pq)
        key = (sy, p, dk, lock if sy == zar else None)
        if key in seen:
            continue
        seen.add(key)

        if sy == e_sys:
            if e_kind == "system" and len(path) > 1:
                return t, list(path)
            if e_kind == "station" and dk and p == e_pos:
                return t, list(path)

        ready = t + (dock_time if dk else 0.0)

        if e_kind == "station" and sy == e_sys and not (dk and p == e_pos):
            tt = ready + travel(p, e_pos) + dock_time
            counter += 1
            heapq.heappush(pq, (tt, counter, sy, e_pos, True, lock, lock_t, path))

        for n in uni.adj.get(sy, ()):
            g = uni.gates[(sy, n)]
            if not dk and g == p:
                tt = t
            else:
                tt = ready + travel(p, g)
            if sy == zar and lock is not None and n != lock:
                tt = max(tt, lock_t + ZARZAKH_LOCK_SECONDS)
            tt += gate_time
            if n == zar:
                n_lock, n_lock_t = sy, tt
            else:
                n_lock, n_lock_t = lock, lock_t
            counter += 1
            heapq.heappush(pq, (tt, counter, n, uni.gates[(n, sy)], False,
                                n_lock, n_lock_t, path + (n,)))
    return None


def fmt_time(seconds):
    minutes = math.ceil(round(seconds, 6) / 60.0)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# --------------------------------------------------------------------------- CLI

def _positive(name, allow_zero=False):
    def conv(s):
        try:
            v = float(s)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number")
        if not math.isfinite(v) or (v < 0 if allow_zero else v <= 0):
            raise argparse.ArgumentTypeError(
                f"{name} must be {'>= 0' if allow_zero else '> 0'}")
        return v
    return conv


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plan a hauling route in New Eden.")
    ap.add_argument("start")
    ap.add_argument("end")
    ap.add_argument("--align", type=_positive("--align"), required=True)
    ap.add_argument("--top-speed", type=_positive("--top-speed", allow_zero=True), required=True)
    ap.add_argument("--warp-speed", type=_positive("--warp-speed"), required=True)
    ap.add_argument("--dock-time", type=_positive("--dock-time"), required=True)
    ap.add_argument("--gate-time", type=_positive("--gate-time"), required=True)
    ap.add_argument("--sde", required=True)
    args = ap.parse_args(argv)

    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 1
    uni = Universe(args.sde)

    start = uni.resolve(args.start)
    if start is None:
        print(f"error: unknown start location: {args.start}", file=sys.stderr)
        return 1
    end = uni.resolve(args.end)
    if end is None:
        print(f"error: unknown end location: {args.end}", file=sys.stderr)
        return 1

    result = plan(uni, start, end, args.align, args.top_speed, args.warp_speed,
                  args.dock_time, args.gate_time)
    if result is None:
        print("error: no route found", file=sys.stderr)
        return 1
    total, path = result

    start_label = uni.canonical_station(args.start) if start[0] == "station" \
        else uni.system_name[start[1]]
    out = [f"START: {start_label}"]
    if start[0] == "station":
        out.append("UNDOCK")
    if len(path) > 1:
        out.append("GO: " + " -> ".join(
            f"{uni.system_name[s]} ({uni.system_sec[s]:.1f})" for s in path))
    if end[0] == "station":
        out.append(f"DOCK: {uni.canonical_station(args.end)}")
    out.append(f"DONE: {fmt_time(total)}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
