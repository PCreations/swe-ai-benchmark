"""Acceptance tests for manifest/config based cargo hauling.

    python hauling.py <start> <end> --manifest <yaml> --config <yaml> --ship <name> --sde <dir>
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SDE = ROOT / "sde"
TIMEOUT = 55

JITA_CNAP = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
NIYA_CNAP = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
AMARR_EFA = "Amarr VIII (Oris) - Emperor Family Academy"

JITA_TAMA = "GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)"
TAMA_JITA = "GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> Niyabainen (1.0) -> Jita (0.9)"

# Ship stats chosen so that the spec example timings (00:03 / 00:11) hold.
CONFIG_YAML = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
  "Big Hauler":
    type: Freighter
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 2000000
  "Deep Box":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 2000000
times:
  dock: 5
  gate: 1
  move_cargo: 5
"""


def run(tmp_path, start, end, ship="Prowler", manifest=None):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(CONFIG_YAML)
    cmd = [sys.executable, "hauling.py", start, end,
           "--config", str(cfg), "--ship", ship, "--sde", str(SDE) + "/"]
    if manifest is not None:
        mf = tmp_path / "manifest.yaml"
        mf.write_text(manifest)
        cmd[4:4] = ["--manifest", str(mf)]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          timeout=TIMEOUT, stdin=subprocess.DEVNULL)


def lines(proc):
    assert proc.returncode == 0, (
        f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def amount(line, prefix):
    m = re.fullmatch(prefix + r": ([\d,]+\.\d{2}) m3", line)
    assert m, line
    return float(m.group(1).replace(",", ""))


def go_systems(out):
    systems = []
    for l in out:
        if l.startswith("GO: "):
            for part in l[4:].split(" -> "):
                m = re.fullmatch(r"(.+) \((-?\d\.\d)\)", part)
                assert m, part
                systems.append((m.group(1), float(m.group(2))))
    return systems


# --- Spec examples -----------------------------------------------------------

def test_spec_example_single_trip(tmp_path):
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS,
                    manifest="start_cargo: 5000\nwaypoints: []\n"))
    assert out == [
        f"START: {JITA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "DONE: 00:03",
        "MOVED: 5,000.00 m3",
    ]


def test_spec_example_multiple_trips_with_waypoint(tmp_path):
    manifest = (
        "start_cargo: 12500\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 2500\n"
    )
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, manifest=manifest))
    trip_back = [
        "UNDOCK",
        TAMA_JITA,
        f"DOCK: {JITA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
    ]
    assert out == [
        f"START: {JITA_CNAP}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "--- TRIP 2 ---",
        *trip_back,
        "--- TRIP 3 ---",
        *trip_back,
        "DONE: 00:11",
        "MOVED: 15,000.00 m3",
    ]


# --- Additional behaviours ---------------------------------------------------

def test_no_manifest_means_no_cargo(tmp_path):
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS))
    assert out[:4] == [f"START: {JITA_CNAP}", "UNDOCK", JITA_TAMA, f"DOCK: {TAMA_RSS}"]
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[-1])
    assert not any(l.startswith(("MOVED", "LOAD", "--- TRIP")) for l in out)


def test_waypoint_pickup_without_start_cargo(tmp_path):
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 1000\n"
    )
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, manifest=manifest))
    assert out[0] == f"START: {JITA_CNAP}"
    assert not out[1].startswith("LOAD")
    assert out[1:7] == [
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
    ]
    assert out[7:9] == [f"DOCK: {TAMA_RSS}", "UNLOAD: 1,000.00 m3"]
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[9])
    assert out[10:] == ["MOVED: 1,000.00 m3"]


def test_thousands_separator_and_large_hold_single_trip(tmp_path):
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, ship="Deep Box",
                    manifest="start_cargo: 1234567.5\nwaypoints: []\n"))
    assert out[1] == "LOAD: 1,234,567.50 m3"
    assert "UNLOAD: 1,234,567.50 m3" in out
    assert not any(l.startswith("--- TRIP") for l in out)
    assert out[-1] == "MOVED: 1,234,567.50 m3"


def test_start_cargo_split_into_multiple_trips(tmp_path):
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS,
                    manifest="start_cargo: 12000\nwaypoints: []\n"))
    assert [l for l in out if l.startswith("--- TRIP")] == ["--- TRIP 2 ---", "--- TRIP 3 ---"]
    loads = [amount(l, "LOAD") for l in out if l.startswith("LOAD")]
    unloads = [amount(l, "UNLOAD") for l in out if l.startswith("UNLOAD")]
    assert len(loads) == 3 and len(unloads) == 3
    assert all(0 < x <= 5000 for x in loads)
    assert sum(loads) == sum(unloads) == 12000
    assert out[-1] == "MOVED: 12,000.00 m3"
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[-2])
    # Return legs go back to the start station.
    assert out.count(TAMA_JITA) == 2
    assert out.count(f"DOCK: {JITA_CNAP}") == 2


def test_more_trips_take_longer(tmp_path):
    def mins(out):
        m = re.fullmatch(r"DONE: (\d{2,}):(\d{2})", out[-2])
        assert m, out
        return int(m.group(1)) * 60 + int(m.group(2))
    one = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, manifest="start_cargo: 5000\nwaypoints: []\n"))
    three = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, manifest="start_cargo: 15000\nwaypoints: []\n"))
    assert mins(three) > mins(one)


def test_non_freighter_takes_lowsec_shortcut(tmp_path):
    out = lines(run(tmp_path, JITA_CNAP, AMARR_EFA, ship="Deep Box",
                    manifest="start_cargo: 100\nwaypoints: []\n"))
    assert ("Ahbazon", 0.4) in go_systems(out)


def test_freighter_avoids_lowsec_when_highsec_route_exists(tmp_path):
    out = lines(run(tmp_path, JITA_CNAP, AMARR_EFA, ship="Big Hauler",
                    manifest="start_cargo: 100\nwaypoints: []\n"))
    systems = go_systems(out)
    assert systems[0][0] == "Jita" and systems[-1][0] == "Amarr"
    low = [s for s in systems if s[1] < 0.5]
    assert low == [], low
    assert f"DOCK: {AMARR_EFA}" in out
    assert out[-1] == "MOVED: 100.00 m3"


def test_freighter_may_enter_lowsec_when_it_is_the_only_route(tmp_path):
    # Tama is low-sec; the only way to reach it is through low-sec.
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, ship="Big Hauler",
                    manifest="start_cargo: 100\nwaypoints: []\n"))
    systems = go_systems(out)
    assert systems[0] == ("Jita", 0.9)
    assert systems[-1] == ("Tama", 0.3)
    assert f"DOCK: {TAMA_RSS}" in out
    assert out[-1] == "MOVED: 100.00 m3"


def test_unknown_ship_is_an_error(tmp_path):
    proc = run(tmp_path, JITA_CNAP, TAMA_RSS, ship="No Such Ship",
               manifest="start_cargo: 100\nwaypoints: []\n")
    assert proc.returncode != 0
    assert "DONE" not in proc.stdout


def test_unknown_waypoint_is_an_error(tmp_path):
    manifest = "start_cargo: 100\nwaypoints:\n  - name: Nowhere Station XYZ\n    cargo: 10\n"
    proc = run(tmp_path, JITA_CNAP, TAMA_RSS, manifest=manifest)
    assert proc.returncode != 0
    assert "DONE" not in proc.stdout
