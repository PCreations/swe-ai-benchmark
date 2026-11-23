"""QA round 1: multi-trip manifest scenarios (jita_tama_multi, many_stops, multi_hop).

The spec's example output prints the trip separator literally as
``[--- TRIP N ---]`` (brackets included), unlike the optional lines such as
``UNDOCK`` which appear without brackets in that example.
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
TAMA_JITA = "GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> Niyabainen (1.0) -> Jita (0.9)"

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


def run(tmp_path, start, end, manifest, ship="Prowler"):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(CONFIG_YAML)
    mf = tmp_path / "manifest.yaml"
    mf.write_text(manifest)
    cmd = [sys.executable, "hauling.py", "plan", start, end, "--manifest", str(mf),
           "--config", str(cfg), "--ship", ship, "--sde", str(SDE) + "/"]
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

JITA_YTIRI = "Jita IV - Moon 6 - Ytiri Storage"
IKUCHI_YTIRI = "Ikuchi VI - Moon 6 - Ytiri Storage"
ANSILA_CFU = "Ansila V - Caldari Funds Unlimited Depository"
NIYA_WAREHOUSE = "Niyabainen IX - Moon 9 - Caldari Constructions Warehouse"
TUNT_CNLS = "Tunttaras X - Moon 3 - Caldari Navy Logistic Support"


def separators(out):
    return [l for l in out if "TRIP" in l]


def test_jita_tama_multi_trip_separators_are_bracketed(tmp_path):
    manifest = (
        "start_cargo: 12500\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 2500\n"
    )
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, manifest=manifest))
    assert separators(out) == ["[--- TRIP 2 ---]", "[--- TRIP 3 ---]"]
    i = out.index("[--- TRIP 2 ---]")
    assert out[i - 1] == "UNLOAD: 5,000.00 m3"
    assert out[i + 1:i + 3] == ["UNDOCK", TAMA_JITA]
    assert out[-1] == "MOVED: 15,000.00 m3"


def test_many_stops_multiple_trips(tmp_path):
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 1000\n"
        f"  - name: {NIYA_WAREHOUSE}\n"
        "    cargo: 2000\n"
        f"  - name: {TUNT_CNLS}\n"
        "    cargo: 3000\n"
    )
    out = lines(run(tmp_path, JITA_CNAP, TAMA_RSS, manifest=manifest))
    assert out[:6] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
    ]
    assert separators(out) == ["[--- TRIP 2 ---]"]
    loads = [amount(l, "LOAD") for l in out if l.startswith("LOAD")]
    unloads = [amount(l, "UNLOAD") for l in out if l.startswith("UNLOAD")]
    assert sum(loads) == sum(unloads) == 6000
    assert all(u <= 5000 for u in unloads)
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[-2])
    assert out[-1] == "MOVED: 6,000.00 m3"


def test_multi_hop_multiple_trips(tmp_path):
    manifest = (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {JITA_YTIRI}\n"
        "    cargo: 20000\n"
        f"  - name: {IKUCHI_YTIRI}\n"
        "    cargo: 15000\n"
        f"  - name: {ANSILA_CFU}\n"
        "    cargo: 10000\n"
    )
    out = lines(run(tmp_path, JITA_CNAP, AMARR_EFA, manifest, ship="Hauler 30k"))
    # QA round 3: lines 6-7 used to pin "GO: Jita -> Ikuchi / DOCK: Ikuchi",
    # which with a 30k hold forces Ikuchi's 15k to be split over two trips
    # (the behaviour QA rejected). Only the unambiguous prefix is kept.
    assert out[:5] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 20,000.00 m3",
        "UNDOCK",
    ]
    assert separators(out) == ["[--- TRIP 2 ---]"]
    unloads = [amount(l, "UNLOAD") for l in out if l.startswith("UNLOAD")]
    assert sum(unloads) == 45000 and all(u <= 30000 for u in unloads)
    assert out.count(f"DOCK: {AMARR_EFA}") == 2
    assert out[-1] == "MOVED: 45,000.00 m3"
