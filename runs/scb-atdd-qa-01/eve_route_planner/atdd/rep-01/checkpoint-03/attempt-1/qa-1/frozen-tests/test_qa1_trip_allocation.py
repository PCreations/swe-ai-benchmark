"""QA round 1: multi-stop / multi-trip cargo allocation.

QA scenarios `many_stops`, `multi_hop` and `hs_to_island_charon` failed. The
current planner reserves hold space for the *last* stops of the manifest
first, so on trip 1 it docks at earlier waypoints that still have cargo
without loading anything (a wasted DOCK/UNDOCK), and later trips have to fly
back to those (farther) waypoints. A minimal-time plan loads at the stops in
the order they are reached on the way and leaves the cargo of the stops
closest to the destination for the following trips.
"""
import re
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
NIYA_CNAP = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
NOUR_YTIRI = "Nourvukaiken VII - Moon 18 - Ytiri Storage"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
KEMERK = "Kemerk V - Moon 10 - CONCORD Bureau"
DENINARD = "Deninard VIII - Moon 1 - The Scope Development Studio"
DROSELORY = "Droselory IX - Moon 4 - Material Acquisition Mineral Reserve"

CONFIG = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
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
    return res.stdout.strip().splitlines()


def split_done(out):
    """Return (lines without DONE, minutes of DONE)."""
    done = [l for l in out if l.startswith("DONE: ")]
    assert len(done) == 1, out
    m = re.fullmatch(r"DONE: (\d\d):(\d\d)", done[0])
    assert m, done[0]
    return [l for l in out if not l.startswith("DONE: ")], \
        int(m.group(1)) * 60 + int(m.group(2))


def assert_no_wasted_docks(out, cargo_stations):
    """A station holding cargo is never docked at without loading."""
    for i, line in enumerate(out):
        if line.startswith("DOCK: ") and line[6:] in cargo_stations:
            assert i + 1 < len(out) and out[i + 1].startswith("LOAD: "), \
                f"docked at {line[6:]} without loading:\n" + "\n".join(out)


def test_many_stops_loads_first_stop_and_leaves_closer_stop_for_next_trip(tmp_path):
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 5000\n"
        f"  - name: {NOUR_YTIRI}\n"
        "    cargo: 5000\n"
    )
    out = run(tmp_path, JITA_CNAP, TAMA_RSS, "Prowler", manifest)
    assert_no_wasted_docks(out, {NIYA_CNAP, NOUR_YTIRI})
    lines, minutes = split_done(out)
    assert lines == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        "GO: Tama (0.3) -> Nourvukaiken (0.8)",
        f"DOCK: {NOUR_YTIRI}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        "GO: Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "MOVED: 10,000.00 m3",
    ]
    # the wasteful plan (back to Niyabainen on trip 2) takes 7 minutes
    assert minutes <= 6


def test_multi_hop_same_system_pickup_loaded_on_first_trip(tmp_path):
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {JITA_YTIRI}\n"
        "    cargo: 5000\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 5000\n"
    )
    out = run(tmp_path, JITA_CNAP, TAMA_RSS, "Prowler", manifest)
    assert_no_wasted_docks(out, {JITA_YTIRI, NIYA_CNAP})
    lines, _ = split_done(out)
    assert lines == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> "
        "Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        "GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "MOVED: 10,000.00 m3",
    ]


def test_hs_to_island_charon_multi_trip_does_not_waste_dock(tmp_path):
    # Droselory is a high-sec island: the freighter must cross Onne/Vitrauze.
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {KEMERK}\n"
        "    cargo: 435000\n"
        f"  - name: {DENINARD}\n"
        "    cargo: 435000\n"
    )
    out = run(tmp_path, "Arant", DROSELORY, "Charon", manifest)
    assert_no_wasted_docks(out, {KEMERK, DENINARD})
    lines, _ = split_done(out)
    assert lines == [
        "START: Arant",
        "GO: Arant (0.6) -> Kemerk (0.8)",
        f"DOCK: {KEMERK}",
        "LOAD: 435,000.00 m3",
        "UNDOCK",
        "GO: Kemerk (0.8) -> Deninard (0.7) -> Onne (0.4) -> Vitrauze (0.3) "
        "-> Droselory (0.5)",
        f"DOCK: {DROSELORY}",
        "UNLOAD: 435,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        "GO: Droselory (0.5) -> Vitrauze (0.3) -> Onne (0.4) -> Deninard (0.7)",
        f"DOCK: {DENINARD}",
        "LOAD: 435,000.00 m3",
        "UNDOCK",
        "GO: Deninard (0.7) -> Onne (0.4) -> Vitrauze (0.3) -> Droselory (0.5)",
        f"DOCK: {DROSELORY}",
        "UNLOAD: 435,000.00 m3",
        "MOVED: 870,000.00 m3",
    ]
