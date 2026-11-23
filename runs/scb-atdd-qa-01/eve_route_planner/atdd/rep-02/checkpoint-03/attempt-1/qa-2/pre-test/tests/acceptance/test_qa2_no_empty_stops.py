"""QA round 2: many_stops / multi_hop.

When the hold cannot take any cargo from a waypoint on a trip, the ship must
not dock there (docking/undocking without a LOAD only wastes time). It should
fly through that system and pick the cargo up on a later trip.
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
NIYA_WAREHOUSE = "Niyabainen IX - Moon 9 - Caldari Constructions Warehouse"
TUNT_CNLS = "Tunttaras X - Moon 3 - Caldari Navy Logistic Support"
AMARR_EFA = "Amarr VIII (Oris) - Emperor Family Academy"
JITA_YTIRI = "Jita IV - Moon 6 - Ytiri Storage"
IKUCHI_YTIRI = "Ikuchi VI - Moon 6 - Ytiri Storage"
ANSILA_CFU = "Ansila V - Caldari Funds Unlimited Depository"

CONFIG_YAML = """\
ships:
  "Small Runner":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 3000
  "Hauler 30k":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 30000
  "Hauler 35k":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 35000
times:
  dock: 5
  gate: 1
  move_cargo: 5
"""

MANY_STOPS = (
    "start_cargo: null\n"
    "waypoints:\n"
    f"  - name: {NIYA_CNAP}\n"
    "    cargo: 1000\n"
    f"  - name: {NIYA_WAREHOUSE}\n"
    "    cargo: 2000\n"
    f"  - name: {TUNT_CNLS}\n"
    "    cargo: 3000\n"
)

MULTI_HOP = (
    "start_cargo: null\n"
    "waypoints:\n"
    f"  - name: {JITA_YTIRI}\n"
    "    cargo: 20000\n"
    f"  - name: {IKUCHI_YTIRI}\n"
    "    cargo: 15000\n"
    f"  - name: {ANSILA_CFU}\n"
    "    cargo: 10000\n"
)


def run(tmp_path, start, end, manifest, ship):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(CONFIG_YAML)
    mf = tmp_path / "manifest.yaml"
    mf.write_text(manifest)
    cmd = [sys.executable, "hauling.py", "plan", start, end, "--manifest", str(mf),
           "--config", str(cfg), "--ship", ship, "--sde", str(SDE) + "/"]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, (
        f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def empty_docks(out, end_station):
    """Intermediate DOCK lines that are not followed by a LOAD."""
    bad = []
    for i, l in enumerate(out):
        if l.startswith("DOCK: ") and l != f"DOCK: {end_station}":
            nxt = out[i + 1] if i + 1 < len(out) else ""
            if not nxt.startswith("LOAD: "):
                bad.append(l)
    return bad


def test_many_stops_skips_waypoint_when_hold_full(tmp_path):
    out = run(tmp_path, JITA_CNAP, TAMA_RSS, MANY_STOPS, "Small Runner")
    assert empty_docks(out, TAMA_RSS) == [], "\n".join(out)
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[-2])
    assert out[:-2] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        f"DOCK: {NIYA_WAREHOUSE}",
        "LOAD: 2,000.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 3,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        "GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9)",
        f"DOCK: {TUNT_CNLS}",
        "LOAD: 3,000.00 m3",
        "UNDOCK",
        "GO: Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 3,000.00 m3",
    ], "\n".join(out)
    assert out[-1] == "MOVED: 6,000.00 m3"


def test_multi_hop_skips_waypoint_when_hold_full(tmp_path):
    out = run(tmp_path, JITA_CNAP, AMARR_EFA, MULTI_HOP, "Hauler 35k")
    assert empty_docks(out, AMARR_EFA) == [], "\n".join(out)
    assert out[:9] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 20,000.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Ikuchi (1.0)",
        f"DOCK: {IKUCHI_YTIRI}",
        "LOAD: 15,000.00 m3",
        "UNDOCK",
    ], "\n".join(out)
    # Trip 1 flies straight through Ansila to Amarr.
    assert out[9].startswith("GO: Ikuchi (1.0) -> Ansila (0.9) -> ")
    assert out[9].endswith(" -> Amarr (1.0)")
    assert out[10:13] == [f"DOCK: {AMARR_EFA}", "UNLOAD: 35,000.00 m3",
                          "[--- TRIP 2 ---]"]
    # Trip 2 only picks up Ansila.
    trip2 = out[13:-2]
    assert [l for l in trip2 if l.startswith(("DOCK", "LOAD", "UNLOAD"))] == [
        f"DOCK: {ANSILA_CFU}",
        "LOAD: 10,000.00 m3",
        f"DOCK: {AMARR_EFA}",
        "UNLOAD: 10,000.00 m3",
    ], "\n".join(out)
    assert out[-1] == "MOVED: 45,000.00 m3"


def test_multi_hop_never_docks_without_loading(tmp_path):
    out = run(tmp_path, JITA_CNAP, AMARR_EFA, MULTI_HOP, "Hauler 30k")
    assert empty_docks(out, AMARR_EFA) == [], "\n".join(out)
    assert out[-1] == "MOVED: 45,000.00 m3"
