"""Shared helpers for hauling.py acceptance tests.

Synthetic SDE directories are generated with the same CSV columns as the real
EVE SDE dumps, so routes and timings can be controlled precisely.
"""
import bz2
import csv
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HAULING = ROOT / "hauling.py"
REAL_SDE = ROOT / "sde"
AU = 149_597_870_700

SYSTEM_COLS = [
    "regionID", "constellationID", "solarSystemID", "solarSystemName", "x", "y", "z",
    "xMin", "xMax", "yMin", "yMax", "zMin", "zMax", "luminosity", "border", "fringe",
    "corridor", "hub", "international", "regional", "constellation", "security",
    "factionID", "radius", "sunTypeID", "securityClass",
]
JUMP_COLS = [
    "fromRegionID", "fromConstellationID", "fromSolarSystemID", "toSolarSystemID",
    "toConstellationID", "toRegionID",
]
STATION_COLS = [
    "stationID", "security", "dockingCostPerVolume", "maxShipVolumeDockable",
    "officeRentalCost", "operationID", "stationTypeID", "corporationID", "solarSystemID",
    "constellationID", "regionID", "stationName", "x", "y", "z",
    "reprocessingEfficiency", "reprocessingStationsTake", "reprocessingHangarFlag",
]
DENORM_COLS = [
    "itemID", "typeID", "groupID", "solarSystemID", "constellationID", "regionID",
    "orbitID", "x", "y", "z", "radius", "itemName", "security", "celestialIndex",
    "orbitIndex",
]

REGION = 10000001
CONST = 20000001


def _f(v):
    return f"{float(v):.10f}"


def _write(path, cols, rows):
    with bz2.open(path, "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow(r)


def build_sde(directory, systems, gates, stations):
    """Create a synthetic SDE.

    systems: list of (system_id, name, security)
    gates: dict {(from_name, to_name): (x_au, y_au, z_au)} -- position of the gate
           located in `from_name` leading to `to_name`. Every connection must be
           given in both directions (each system has its own gate).
    stations: list of (station_id, system_name, station_name, (x_au, y_au, z_au))
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    by_name = {name: (sid, sec) for sid, name, sec in systems}

    sys_rows = []
    for i, (sid, name, sec) in enumerate(systems):
        p = i * 1e16
        sys_rows.append([
            REGION, CONST, sid, name, _f(p), _f(0), _f(0), _f(p - 1e12), _f(p + 1e12),
            _f(-1e12), _f(1e12), _f(-1e12), _f(1e12), _f(0.01), 0, 0, 0, 0, 0, 0,
            "None", _f(sec), 500001, _f(1e12), 3796, "B",
        ])

    jump_rows = []
    denorm_rows = []
    item = 50000001
    for sid, name, sec in systems:
        denorm_rows.append([
            item, 3796, 6, sid, CONST, REGION, "None", _f(0), _f(0), _f(0),
            _f(5e8), f"{name} - Star", _f(sec), "None", "None",
        ])
        item += 1
    for (a, b), pos in sorted(gates.items()):
        assert (b, a) in gates, f"missing reverse gate for {a}->{b}"
        sa, seca = by_name[a]
        sb, _ = by_name[b]
        jump_rows.append([REGION, CONST, sa, sb, CONST, REGION])
        denorm_rows.append([
            item, 16, 10, sa, CONST, REGION, "None",
            _f(pos[0] * AU), _f(pos[1] * AU), _f(pos[2] * AU), "None",
            f"Stargate ({b})", _f(seca), "None", "None",
        ])
        item += 1

    sta_rows = []
    for st_id, sys_name, st_name, pos in stations:
        sid, sec = by_name[sys_name]
        xyz = [_f(c * AU) for c in pos]
        sta_rows.append([
            st_id, _f(sec), "0E-10", _f(5e7), 10000, 26, 1531, 1000002, sid, CONST,
            REGION, st_name, *xyz, _f(0.5), _f(0.05), 4,
        ])
        denorm_rows.append([
            st_id, 1531, 15, sid, CONST, REGION, "None", *xyz, _f(1e4), st_name,
            _f(sec), "None", "None",
        ])

    _write(directory / "mapSolarSystems.csv.bz2", SYSTEM_COLS, sys_rows)
    _write(directory / "mapSolarSystemJumps.csv.bz2", JUMP_COLS, jump_rows)
    _write(directory / "staStations.csv.bz2", STATION_COLS, sta_rows)
    _write(directory / "mapDenormalize.csv.bz2", DENORM_COLS, denorm_rows)
    return directory


def link(gates, a, b, pos_in_a, pos_in_b):
    gates[(a, b)] = pos_in_a
    gates[(b, a)] = pos_in_b


def run_hauling(start, end, sde, align=3, top_speed=200, warp_speed=3.0,
                dock_time=10, gate_time=5, timeout=55):
    cmd = [
        sys.executable, str(HAULING), "plan", start, end,
        "--align", str(align), "--top-speed", str(top_speed),
        "--warp-speed", str(warp_speed), "--dock-time", str(dock_time),
        "--gate-time", str(gate_time), "--sde", str(sde),
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)


def output_lines(result):
    assert result.returncode == 0, (
        f"exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return [ln.rstrip() for ln in result.stdout.strip().splitlines() if ln.strip()]


@pytest.fixture
def real_sde():
    if not (REAL_SDE / "mapSolarSystems.csv.bz2").exists():
        pytest.skip("real SDE not present")
    return REAL_SDE


# ---------------------------------------------------------------------------
# Manifest / config mode helpers
# ---------------------------------------------------------------------------

def write_config(path, ships, dock=10, gate=5, move_cargo=15):
    """ships: dict name -> dict(type, align, top_speed, warp_speed, cargo_size)."""
    lines = ["ships:"]
    for name, s in ships.items():
        lines.append(f'  "{name}":')
        lines.append(f'    type: {s["type"]}')
        lines.append(f'    align: {s["align"]}')
        lines.append(f'    top_speed: {s["top_speed"]}')
        lines.append(f'    warp_speed: {s["warp_speed"]}')
        lines.append(f'    cargo_size: {s["cargo_size"]}')
    lines += ["times:", f"  dock: {dock}", f"  gate: {gate}", f"  move_cargo: {move_cargo}"]
    Path(path).write_text("\n".join(lines) + "\n")
    return Path(path)


def write_manifest(path, start_cargo, waypoints):
    """waypoints: list of (name, cargo) where cargo may be None."""
    def val(v):
        return "null" if v is None else str(v)
    lines = [f"start_cargo: {val(start_cargo)}"]
    if not waypoints:
        lines.append("waypoints: []")
    else:
        lines.append("waypoints:")
        for name, cargo in waypoints:
            lines.append(f'  - name: "{name}"')
            lines.append(f"    cargo: {val(cargo)}")
    Path(path).write_text("\n".join(lines) + "\n")
    return Path(path)


def run_manifest(start, end, sde, config, ship, manifest=None, timeout=55):
    cmd = [sys.executable, str(HAULING), "plan", start, end]
    if manifest is not None:
        cmd += ["--manifest", str(manifest)]
    cmd += ["--config", str(config), "--ship", ship, "--sde", str(sde)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)
