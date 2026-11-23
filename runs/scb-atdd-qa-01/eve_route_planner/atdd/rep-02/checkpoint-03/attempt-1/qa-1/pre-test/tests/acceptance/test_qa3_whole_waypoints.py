"""QA round 3: many_stops / multi_hop still fail.

The planner fills the hold greedily, so a waypoint's cargo is split over two
trips (an extra DOCK/LOAD/UNDOCK) even when the same number of trips can carry
every waypoint's cargo whole. That is strictly slower and finishes fewer
waypoints per trip (spec tie-break: "Waypoints Finished" first).

Round 2 only covered a 3,000 m3 hold (where greedy filling happens to line up);
QA's scenarios use the spec's example ship class (Prowler, 5,000 m3) and a
30,000 m3 hauler, where greedy filling splits Tunttaras / Ikuchi.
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
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
  "Hauler 30k":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 30000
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


def loads_by_station(out):
    """[(station docked at, LOAD amount)] in output order."""
    res = []
    for i, l in enumerate(out):
        if l.startswith("LOAD: "):
            m = re.fullmatch(r"LOAD: ([\d,]+\.\d{2}) m3", l)
            assert m, l
            assert out[i - 1].startswith("DOCK: "), "\n".join(out)
            res.append((out[i - 1][len("DOCK: "):],
                        float(m.group(1).replace(",", ""))))
    return res


def test_many_stops_prowler_keeps_waypoints_whole(tmp_path):
    out = run(tmp_path, JITA_CNAP, TAMA_RSS, MANY_STOPS, "Prowler")
    text = "\n".join(out)
    # Each waypoint's cargo is picked up in one go (no split over trips).
    assert sorted(loads_by_station(out)) == sorted([
        (NIYA_CNAP, 1000.0), (NIYA_WAREHOUSE, 2000.0), (TUNT_CNLS, 3000.0),
    ]), text
    # Fastest such plan: both Niyabainen stations on trip 1, the nearer
    # Tunttaras pickup on the (shorter) trip 2.
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[-2]), text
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
    ], text
    assert out[-1] == "MOVED: 6,000.00 m3"


def test_multi_hop_30k_keeps_waypoints_whole(tmp_path):
    out = run(tmp_path, JITA_CNAP, AMARR_EFA, MULTI_HOP, "Hauler 30k")
    text = "\n".join(out)
    # 45,000 m3 with a 30,000 m3 hold: two trips, and the waypoints can be
    # split 20k+10k / 15k (or 20k / 15k+10k), so no waypoint is visited twice.
    assert [l for l in out if "TRIP" in l] == ["[--- TRIP 2 ---]"], text
    assert sorted(loads_by_station(out)) == sorted([
        (JITA_YTIRI, 20000.0), (IKUCHI_YTIRI, 15000.0), (ANSILA_CFU, 10000.0),
    ]), text
    docks = [l for l in out if l.startswith("DOCK: ")]
    assert len(docks) == 5, text  # 3 pickups + 2 deliveries
    assert out[:5] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 20,000.00 m3",
        "UNDOCK",
    ], text
    unloads = [l for l in out if l.startswith("UNLOAD")]
    assert len(unloads) == 2 and all(
        float(re.search(r"([\d,]+\.\d{2})", u).group(1).replace(",", "")) <= 30000
        for u in unloads), text
    assert out[-1] == "MOVED: 45,000.00 m3"
