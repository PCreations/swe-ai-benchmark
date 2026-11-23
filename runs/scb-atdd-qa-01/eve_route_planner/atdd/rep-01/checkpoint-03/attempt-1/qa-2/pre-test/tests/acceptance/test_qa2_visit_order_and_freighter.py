"""QA round 2: `many_stops`, `multi_hop` and `hs_to_island_charon` still fail.

Two defects are reproduced here:

* Waypoint visit order inside a trip. The planner always visits the stops of
  a trip in manifest order, even when that makes the ship fly back and forth
  (e.g. Jita -> Ikuchi -> back to Jita -> Tama). The manifest only lists what
  to pick up where; the stops of a trip must be visited in the fastest order.

* Freighter low-sec exception. A freighter "CANNOT enter non-high sec systems"
  and may only cross low-sec when that is the ONLY way to reach the
  destination. The current fallback drops all restrictions and takes the
  fastest route, so leaving the high-sec island Droselory it flies through
  three low-sec systems (Atlulle, Parts, Obalyu), although the route through
  only Vitrauze and Onne (the one it used on the way in) exists.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "hauling.py"
SDE = HERE / "sde" if (HERE / "sde").is_dir() else ROOT / "sde"
TIMEOUT = 55

JITA_CNAP = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
JITA_YTIRI = "Jita IV - Moon 6 - Ytiri Storage"
IKUCHI_YTIRI = "Ikuchi VI - Moon 6 - Ytiri Storage"
NIYA_CNAP = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
NOUR_YTIRI = "Nourvukaiken VII - Moon 18 - Ytiri Storage"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
DROSELORY = "Droselory IX - Moon 4 - Material Acquisition Mineral Reserve"
ARANT_QUAFE = "Arant V - Moon 14 - Quafe Company Factory"

CONFIG = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
  "Bustard":
    type: Deep Space Transport
    align: 10
    top_speed: 150
    warp_speed: 4.5
    cargo_size: 60000
  "Charon":
    type: Freighter
    align: 40
    top_speed: 100
    warp_speed: 1.36
    cargo_size: 435000
times:
  dock: 5
  gate: 1
  move_cargo: 8
"""


def run(tmp_path, start, end, ship, manifest_text):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    man = tmp_path / "manifest.yaml"
    man.write_text(manifest_text, encoding="utf-8")
    cmd = [sys.executable, str(SCRIPT), "plan", start, end, "--manifest", str(man),
           "--config", str(cfg), "--ship", ship, "--sde", str(SDE) + "/"]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                         cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    out = res.stdout.strip().splitlines()
    assert out and out[-1].startswith("MOVED: "), out
    assert out[-2].startswith("DONE: "), out
    return out


def test_multi_hop_visits_same_system_stop_before_neighbour(tmp_path):
    # Manifest lists Ikuchi first, but Jita Ytiri is in the start system.
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {IKUCHI_YTIRI}\n"
        "    cargo: 30000\n"
        f"  - name: {JITA_YTIRI}\n"
        "    cargo: 20000\n"
    )
    out = run(tmp_path, JITA_CNAP, TAMA_RSS, "Bustard", manifest)
    assert out[:-2] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 20,000.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Ikuchi (1.0)",
        f"DOCK: {IKUCHI_YTIRI}",
        "LOAD: 30,000.00 m3",
        "UNDOCK",
        "GO: Ikuchi (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 50,000.00 m3",
    ], "\n".join(out)
    assert out[-1] == "MOVED: 50,000.00 m3"


def test_many_stops_visited_along_the_route_not_in_manifest_order(tmp_path):
    # Stops listed in reverse geographic order; all fit in one trip.
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {NOUR_YTIRI}\n"
        "    cargo: 1000\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 1000\n"
        f"  - name: {JITA_YTIRI}\n"
        "    cargo: 1000\n"
    )
    out = run(tmp_path, JITA_CNAP, TAMA_RSS, "Prowler", manifest)
    assert out[:-2] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8)",
        f"DOCK: {NOUR_YTIRI}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 3,000.00 m3",
    ], "\n".join(out)
    assert out[-1] == "MOVED: 3,000.00 m3"
    assert "TRIP 2" not in "\n".join(out)


LOWSEC_OUT = ("GO: Arant (0.6) -> Kemerk (0.8) -> Deninard (0.7) -> Onne (0.4) "
              "-> Vitrauze (0.3) -> Droselory (0.5)")
LOWSEC_BACK = ("GO: Droselory (0.5) -> Vitrauze (0.3) -> Onne (0.4) "
               "-> Deninard (0.7) -> Kemerk (0.8) -> Arant (0.6)")


def test_hs_to_island_charon_crosses_minimum_lowsec_both_ways(tmp_path):
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {DROSELORY}\n"
        "    cargo: 500000\n"
    )
    out = run(tmp_path, "Arant", ARANT_QUAFE, "Charon", manifest)
    text = "\n".join(out)
    for system in ("Atlulle", "Parts", "Obalyu", "Allebin"):
        assert system not in text, text
    assert out[:-2] == [
        "START: Arant",
        LOWSEC_OUT,
        f"DOCK: {DROSELORY}",
        "LOAD: 435,000.00 m3",
        "UNDOCK",
        LOWSEC_BACK,
        f"DOCK: {ARANT_QUAFE}",
        "UNLOAD: 435,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        LOWSEC_OUT,
        f"DOCK: {DROSELORY}",
        "LOAD: 65,000.00 m3",
        "UNDOCK",
        LOWSEC_BACK,
        f"DOCK: {ARANT_QUAFE}",
        "UNLOAD: 65,000.00 m3",
    ], text
    assert out[-1] == "MOVED: 500,000.00 m3"
