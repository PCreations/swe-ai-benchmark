"""Shared helpers for hauling.py acceptance tests.

Provides:
* ``run_hauling`` - runs ``python hauling.py`` as a subprocess with a timeout.
* ``SdeBuilder`` - writes a tiny synthetic SDE (same CSV layout / headers as
  the real EVE SDE, bz2 compressed) so that warp maths and routing rules can be
  checked against hand-computed expectations.
"""
import bz2
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HAULING = ROOT / "hauling.py"
REAL_SDE = ROOT / "sde"
AU = 149_597_870_700
TIMEOUT = 50


def run_hauling(args, cwd=None):
    cmd = [sys.executable, str(HAULING)] + [str(a) for a in args]
    return subprocess.run(
        cmd,
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def ship_args(align=3, top_speed=250, warp_speed=10.0, dock_time=5, gate_time=1):
    return [
        "--align", align,
        "--top-speed", top_speed,
        "--warp-speed", warp_speed,
        "--dock-time", dock_time,
        "--gate-time", gate_time,
    ]


def output_lines(proc):
    assert proc.returncode == 0, (
        f"exit code {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


SYS_HEADER = (
    "regionID,constellationID,solarSystemID,solarSystemName,x,y,z,xMin,xMax,yMin,"
    "yMax,zMin,zMax,luminosity,border,fringe,corridor,hub,international,regional,"
    "constellation,security,factionID,radius,sunTypeID,securityClass"
)
JUMP_HEADER = (
    "fromRegionID,fromConstellationID,fromSolarSystemID,toSolarSystemID,"
    "toConstellationID,toRegionID"
)
STA_HEADER = (
    "stationID,security,dockingCostPerVolume,maxShipVolumeDockable,officeRentalCost,"
    "operationID,stationTypeID,corporationID,solarSystemID,constellationID,regionID,"
    "stationName,x,y,z,reprocessingEfficiency,reprocessingStationsTake,"
    "reprocessingHangarFlag"
)
DEN_HEADER = (
    "itemID,typeID,groupID,solarSystemID,constellationID,regionID,orbitID,x,y,z,"
    "radius,itemName,security,celestialIndex,orbitIndex"
)

REGION = 10000001
CONST = 20000001


def f(v):
    return f"{float(v):.10f}"


class SdeBuilder:
    """Build a synthetic SDE. Positions are given in AU (converted to meters)."""

    def __init__(self, path):
        self.path = Path(path)
        self.systems = {}  # name -> (id, security, index)
        self.gates = []  # (system_name, dest_name, pos_m)
        self.stations = []  # (system_name, station_name, pos_m)
        self.jumps = set()
        self._next_item = 50000001
        self._next_station = 60000001

    def system(self, name, security, system_id=None):
        if system_id is None:
            system_id = 30000001 + len(self.systems)
        self.systems[name] = (system_id, security, len(self.systems))
        return self

    def connect(self, a, b, pos_a_au, pos_b_au):
        """Gate in ``a`` leading to ``b`` at pos_a and gate in ``b`` leading to ``a`` at pos_b."""
        self.gates.append((a, b, tuple(c * AU for c in pos_a_au)))
        self.gates.append((b, a, tuple(c * AU for c in pos_b_au)))
        self.jumps.add((a, b))
        return self

    def station(self, system, name, pos_au):
        self.stations.append((system, name, tuple(c * AU for c in pos_au)))
        return self

    def write(self):
        self.path.mkdir(parents=True, exist_ok=True)
        sys_rows = [SYS_HEADER]
        for name, (sid, sec, idx) in self.systems.items():
            gx = 1e16 * (idx + 1)
            sys_rows.append(",".join([
                str(REGION), str(CONST), str(sid), name, f(gx), f(0), f(0),
                f(gx - 1e12), f(gx + 1e12), f(-1e12), f(1e12), f(-1e12), f(1e12),
                "0.0100000000", "0", "0", "0", "0", "0", "0", "None", f(sec),
                "500001", f(1e12), "3796", "B",
            ]))
        jump_rows = [JUMP_HEADER]
        for a, b in sorted(self.jumps):
            ia, ib = self.systems[a][0], self.systems[b][0]
            for x, y in ((ia, ib), (ib, ia)):
                jump_rows.append(f"{REGION},{CONST},{x},{y},{CONST},{REGION}")
        den_rows = [DEN_HEADER]
        for name, (sid, sec, idx) in self.systems.items():
            den_rows.append(",".join([
                str(40000001 + idx), "3796", "6", str(sid), str(CONST), str(REGION),
                "None", f(0), f(0), f(0), f(5e8), f"{name} - Star", f(sec), "None", "None",
            ]))
        for sysname, dest, pos in self.gates:
            sid, sec, _ = self.systems[sysname]
            den_rows.append(",".join([
                str(self._next_item), "16", "10", str(sid), str(CONST), str(REGION),
                "None", f(pos[0]), f(pos[1]), f(pos[2]), "None",
                f"Stargate ({dest})", f(sec), "None", "None",
            ]))
            self._next_item += 1
        sta_rows = [STA_HEADER]
        for sysname, sname, pos in self.stations:
            sid, sec, _ = self.systems[sysname]
            stid = self._next_station
            self._next_station += 1
            sta_rows.append(",".join([
                str(stid), f(sec), "0E-10", "50000000.0000000000", "10000", "26",
                "1531", "1000002", str(sid), str(CONST), str(REGION), sname,
                f(pos[0]), f(pos[1]), f(pos[2]), "0.5000000000", "0.0500000000", "4",
            ]))
            den_rows.append(",".join([
                str(stid), "1531", "15", str(sid), str(CONST), str(REGION), "None",
                f(pos[0]), f(pos[1]), f(pos[2]), "None", sname, f(sec), "None", "None",
            ]))
        for fname, rows in (
            ("mapSolarSystems.csv.bz2", sys_rows),
            ("mapSolarSystemJumps.csv.bz2", jump_rows),
            ("staStations.csv.bz2", sta_rows),
            ("mapDenormalize.csv.bz2", den_rows),
        ):
            with bz2.open(self.path / fname, "wt", newline="") as fh:
                fh.write("\n".join(rows) + "\n")
        return self.path


@pytest.fixture
def sde_builder(tmp_path):
    return SdeBuilder(tmp_path / "sde")
