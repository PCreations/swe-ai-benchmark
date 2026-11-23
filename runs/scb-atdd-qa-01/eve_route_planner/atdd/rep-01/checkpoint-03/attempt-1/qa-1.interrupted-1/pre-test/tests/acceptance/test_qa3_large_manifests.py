"""QA round 3: `many_stops` / `multi_hop` (and related scenarios) still fail.

Root causes reproduced here: the planner abandons its minimal-time search on
larger manifests and falls back to heuristics that produce visibly slower
plans.

* More than 10 stops with cargo: the hold is filled in *manifest order*, so
  trip 1 loads the stop next to the destination and trip 2 has to fly all
  the way back to the far end of the route for the leftover cargo, instead of
  leaving the stop closest to the destination for trip 2.

* More than 7 stops in one trip: the stops are visited nearest-first, which
  makes the ship backtrack through systems it already crossed (Niyabainen ->
  Perimeter -> Niyabainen) instead of taking each system once
  (Jita -> Perimeter -> Niyabainen -> ...).

The spec asks for the fastest plan (ties broken by waypoints finished, warps
with cargo, alphabetical), regardless of how many stops the manifest has.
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
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
NOUR_YTIRI = "Nourvukaiken VII - Moon 18 - Ytiri Storage"
TUNT = ["Tunttaras IX - Moon 11 - Ytiri Storage",
        "Tunttaras X - Moon 3 - Caldari Navy Logistic Support"]
NIYA = ["Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant",
        "Niyabainen IX - Moon 10 - Caldari Business Tribunal Accounting",
        "Niyabainen IX - Moon 19 - Caldari Navy Logistic Support",
        "Niyabainen IX - Moon 21 - Hyasyoda Corporation Mining Outpost",
        "Niyabainen IX - Moon 4 - Expert Housing Production Plant",
        "Niyabainen IX - Moon 8 - Hyasyoda Corporation Mineral Reserve",
        "Niyabainen IX - Moon 9 - Caldari Constructions Warehouse",
        "Niyabainen VII - Moon 11 - Ducia Foundry Mineral Reserve"]
PERIMETER = "Perimeter VI - Ytiri Storage"

CONFIG = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
times:
  dock: 5
  gate: 1
  move_cargo: 8
"""


def manifest(stops, cargo):
    lines = ["start_cargo: null", "waypoints:"]
    for s in stops:
        lines += [f"  - name: {s}", f"    cargo: {cargo}"]
    return "\n".join(lines) + "\n"


def run(tmp_path, manifest_text):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    man = tmp_path / "manifest.yaml"
    man.write_text(manifest_text, encoding="utf-8")
    cmd = [sys.executable, str(SCRIPT), "plan", JITA_CNAP, TAMA_RSS,
           "--manifest", str(man), "--config", str(cfg), "--ship", "Prowler",
           "--sde", str(SDE) + "/"]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                         cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    out = res.stdout.strip().splitlines()
    assert out and out[-2].startswith("DONE: "), out
    return out


def split_trips(out):
    trips, cur = [], []
    for line in out[1:-2]:
        if line.startswith("[--- TRIP "):
            trips.append(cur)
            cur = []
        else:
            cur.append(line)
    trips.append(cur)
    return trips


def systems_flown(lines):
    seq = []
    for line in lines:
        if line.startswith("GO: "):
            for part in line[4:].split(" -> "):
                name = part.rsplit(" (", 1)[0]
                if not seq or seq[-1] != name:
                    seq.append(name)
    return seq


def test_many_stops_over_ten_leaves_stop_nearest_destination_for_trip_2(tmp_path):
    # 11 stops x 500 m3 = 5,500 m3 with a 5,000 m3 hold: two trips are
    # needed. The fastest plan picks up everything along the way except the
    # Nourvukaiken stop (one jump from Tama), which trip 2 fetches. The
    # manifest lists that stop first.
    stops = [NOUR_YTIRI] + TUNT + NIYA
    out = run(tmp_path, manifest(stops, 500))
    text = "\n".join(out)
    trips = split_trips(out)
    assert len(trips) == 2, text
    assert f"DOCK: {NOUR_YTIRI}" not in trips[0], text
    assert trips[1] == [
        "UNDOCK",
        "GO: Tama (0.3) -> Nourvukaiken (0.8)",
        f"DOCK: {NOUR_YTIRI}",
        "LOAD: 500.00 m3",
        "UNDOCK",
        "GO: Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 500.00 m3",
    ], text
    assert out[-1] == "MOVED: 5,500.00 m3"


def test_many_stops_in_one_trip_never_backtracks_through_a_system(tmp_path):
    # 8 stops x 500 m3 fit in one trip. Perimeter is adjacent to both Jita
    # and Niyabainen, so the fastest order is Jita -> Perimeter ->
    # Niyabainen (all 7 stops) -> Tunttaras -> Nourvukaiken -> Tama.
    stops = NIYA[:7] + [PERIMETER]
    out = run(tmp_path, manifest(stops, 500))
    text = "\n".join(out)
    assert "TRIP 2" not in text, text
    seq = systems_flown(out)
    assert seq == ["Jita", "Perimeter", "Niyabainen", "Tunttaras",
                   "Nourvukaiken", "Tama"], text
    docks = [l for l in out if l.startswith("DOCK: ")]
    assert docks[0] == f"DOCK: {PERIMETER}", text
    assert len(docks) == 9, text
    assert out[-1] == "MOVED: 4,000.00 m3"
