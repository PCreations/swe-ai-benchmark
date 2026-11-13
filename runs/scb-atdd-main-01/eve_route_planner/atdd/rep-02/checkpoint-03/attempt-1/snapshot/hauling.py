#!/usr/bin/env python3
"""Route planning in New Eden using the EVE Static Data Export (SDE)."""
from __future__ import annotations

import argparse
import bz2
import csv
import heapq
import math
import os
import sys

AU_IN_M = 149_597_870_700.0
ZARZAKH_NAME = "Zarzakh"
ZARZAKH_LOCK_SECONDS = 6 * 3600.0
STARGATE_GROUP_ID = "10"


# ---------------------------------------------------------------------------
# SDE loading
# ---------------------------------------------------------------------------

def _open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", newline="", encoding="utf-8")
    elif os.path.exists(path[:-4]):
        fh = open(path[:-4], "r", newline="", encoding="utf-8")
    else:
        raise FileNotFoundError(f"missing SDE file: {path}")
    return fh


class Universe:
    def __init__(self, sde_dir):
        self.system_name = {}      # id -> name
        self.system_by_name = {}   # name -> id
        self.security = {}         # id -> float
        self.neighbors = {}        # id -> set of ids
        self.gates = {}            # (from_id, to_id) -> (x, y, z)
        self.stations = {}         # name -> (system_id, (x, y, z))
        self._load(sde_dir)

    def _load(self, sde_dir):
        with _open_csv(sde_dir, "mapSolarSystems.csv.bz2") as fh:
            for row in csv.DictReader(fh):
                sid = int(row["solarSystemID"])
                name = row["solarSystemName"]
                self.system_name[sid] = name
                self.system_by_name[name] = sid
                try:
                    self.security[sid] = float(row["security"])
                except (TypeError, ValueError):
                    self.security[sid] = 0.0
                self.neighbors[sid] = set()

        with _open_csv(sde_dir, "mapSolarSystemJumps.csv.bz2") as fh:
            for row in csv.DictReader(fh):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                if a in self.neighbors and b in self.neighbors and a != b:
                    self.neighbors[a].add(b)
                    self.neighbors[b].add(a)

        with _open_csv(sde_dir, "staStations.csv.bz2") as fh:
            for row in csv.DictReader(fh):
                self.stations[row["stationName"]] = (
                    int(row["solarSystemID"]),
                    (float(row["x"]), float(row["y"]), float(row["z"])),
                )

        with _open_csv(sde_dir, "mapDenormalize.csv.bz2") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            idx = {c: i for i, c in enumerate(header)}
            g_i, s_i, n_i = idx["groupID"], idx["solarSystemID"], idx["itemName"]
            x_i, y_i, z_i = idx["x"], idx["y"], idx["z"]
            for row in reader:
                if row[g_i] != STARGATE_GROUP_ID:
                    continue
                name = row[n_i]
                if not (name.startswith("Stargate (") and name.endswith(")")):
                    continue
                dest = self.system_by_name.get(name[len("Stargate ("):-1])
                if dest is None:
                    continue
                src = int(row[s_i])
                self.gates[(src, dest)] = (float(row[x_i]), float(row[y_i]), float(row[z_i]))

        # Only keep connections that have a known gate on the source side;
        # fall back to the system origin otherwise.
        for a, ns in self.neighbors.items():
            for b in ns:
                self.gates.setdefault((a, b), (0.0, 0.0, 0.0))


def format_security(sec):
    if 0.0 < sec < 0.05:
        sec = 0.1
    value = round(sec, 1)
    if value == 0:
        value = 0.0
    return f"{value:.1f}"


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------

def warp_time(distance_m, warp_speed_au, top_speed_ms):
    if distance_m <= 0:
        return 0.0
    v_drop = min(top_speed_ms / 2.0, 100.0)
    k_a = warp_speed_au
    k_d = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    cruise = 0.0
    if distance_m < d_min:
        v_warp = distance_m * k_a * k_d / (k_a + k_d)
    else:
        cruise = (distance_m - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a if v_warp > k_a else 0.0
    if v_drop > 0:
        t_decel = math.log(v_warp / v_drop) / k_d if v_warp > v_drop else 0.0
    else:
        t_decel = math.inf
    return max(t_accel, 0.0) + cruise + max(t_decel, 0.0)


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

class Planner:
    def __init__(self, uni, args):
        self.u = uni
        self.align = float(math.ceil(args.align))
        self.top_speed = args.top_speed
        self.warp_speed = args.warp_speed
        self.dock = args.dock_time
        self.gate = args.gate_time
        self.zarzakh = uni.system_by_name.get(ZARZAKH_NAME)

    def move(self, a, b):
        """Time to travel between two points in the same system (no dock/gate)."""
        if a == b:
            return 0.0
        return self.align + warp_time(dist(a, b), self.warp_speed, self.top_speed)

    def plan(self, start, end, allowed=None):
        u = self.u
        # Resolve start.
        if start in u.system_by_name:
            start_sys = u.system_by_name[start]
            start_station = False
            ns = sorted(u.neighbors[start_sys], key=lambda s: u.system_name[s])
            start_pos = u.gates[(start_sys, ns[0])] if ns else (0.0, 0.0, 0.0)
        elif start in u.stations:
            start_sys, start_pos = u.stations[start]
            start_station = True
        else:
            raise ValueError(f"unknown start location: {start}")

        # Resolve end.
        if end in u.system_by_name:
            end_sys = u.system_by_name[end]
            end_pos = None
        elif end in u.stations:
            end_sys, end_pos = u.stations[end]
        else:
            raise ValueError(f"unknown end location: {end}")

        # Trivial cases.
        if end_pos is None and start_sys == end_sys:
            return start_station, [start_sys], 0.0, False
        if start_station and end_pos is not None and start == end:
            return start_station, [start_sys], 0.0, False

        base = self.dock if start_station else 0.0
        DONE = ("done",)
        START = ("start",)
        best = {START: base}
        prev = {}
        heap = [(base, 0, START)]
        counter = 1

        def relax(node, t, frm):
            nonlocal counter
            if t < best.get(node, math.inf):
                best[node] = t
                prev[node] = frm
                heapq.heappush(heap, (t, counter, node))
                counter += 1

        while heap:
            t, _, node = heapq.heappop(heap)
            if t > best.get(node, math.inf):
                continue
            if node == DONE:
                break
            if node == START:
                sys_id, pos, lock_origin = start_sys, start_pos, None
            else:
                _, sys_id, origin = node
                pos = u.gates[(sys_id, origin)]
                lock_origin = origin if sys_id == self.zarzakh else None

            if sys_id == end_sys and end_pos is not None:
                relax(DONE, t + self.move(pos, end_pos) + self.dock, (node, None))

            for nb in u.neighbors[sys_id]:
                if allowed is not None and nb not in allowed:
                    continue
                travel = self.move(pos, u.gates[(sys_id, nb)])
                if lock_origin is not None and nb != lock_origin:
                    travel = max(travel, ZARZAKH_LOCK_SECONDS)
                arrive = t + travel + self.gate
                nxt = ("arr", nb, sys_id)
                if nb == end_sys and end_pos is None:
                    relax(DONE, arrive, (node, nb))
                else:
                    relax(nxt, arrive, node)

        if DONE not in best:
            raise ValueError("no route found")

        # Reconstruct systems.
        systems = []
        cur, final_sys = prev[DONE]
        if final_sys is not None:
            systems.append(final_sys)
        while cur != START:
            systems.append(cur[1])
            cur = prev[cur]
        systems.append(start_sys)
        systems.reverse()
        return start_station, systems, best[DONE], end_pos is not None


def positive(name, allow_zero=False):
    def conv(text):
        try:
            v = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number")
        if math.isnan(v) or math.isinf(v):
            raise argparse.ArgumentTypeError(f"{name} must be finite")
        if allow_zero and v < 0:
            raise argparse.ArgumentTypeError(f"{name} must be >= 0")
        if not allow_zero and v <= 0:
            raise argparse.ArgumentTypeError(f"{name} must be > 0")
        return v
    return conv


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    if argv and argv[0] == "contracts":
        import contracts_mode
        return contracts_mode.main(argv[1:])
    if argv and argv[0] == "plan":
        argv = argv[1:]
    if any(a == "--config" or a.startswith("--config=") for a in argv):
        import manifest_mode
        return manifest_mode.main(argv)
    p = argparse.ArgumentParser(description="Plan a hauling route in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=positive("--align"), required=True)
    p.add_argument("--top-speed", type=positive("--top-speed", allow_zero=True), required=True)
    p.add_argument("--warp-speed", type=positive("--warp-speed"), required=True)
    p.add_argument("--dock-time", type=positive("--dock-time"), required=True)
    p.add_argument("--gate-time", type=positive("--gate-time"), required=True)
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)

    try:
        uni = Universe(args.sde)
    except (OSError, KeyError, ValueError) as exc:
        print(f"error: failed to load SDE: {exc}", file=sys.stderr)
        return 1

    try:
        start_station, systems, total, docks = Planner(uni, args).plan(args.start, args.end)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = [f"START: {args.start}"]
    if start_station and total > 0:
        out.append("UNDOCK")
    if len(systems) > 1:
        out.append("GO: " + " -> ".join(
            f"{uni.system_name[s]} ({format_security(uni.security[s])})" for s in systems))
    if docks and total > 0:
        out.append(f"DOCK: {args.end}")
    if math.isinf(total):
        print("error: destination unreachable", file=sys.stderr)
        return 1
    minutes = math.ceil(total / 60.0)
    out.append(f"DONE: {minutes // 60:02d}:{minutes % 60:02d}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
