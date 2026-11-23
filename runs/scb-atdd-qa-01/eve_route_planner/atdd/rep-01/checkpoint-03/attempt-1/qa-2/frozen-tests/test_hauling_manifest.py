"""Acceptance tests for manifest/config based cargo hauling.

CLI under test:
    python hauling.py <start> <end> --manifest <yaml> --config <yaml>
                      --ship <name> --sde <dir>
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "hauling.py"
SDE = HERE / "sde" if (HERE / "sde").is_dir() else ROOT / "sde"

TIMEOUT = 55

JITA_CNAP = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
NIYA_CNAP = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"

GO_JITA_TAMA = ("GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> "
                "Nourvukaiken (0.8) -> Tama (0.3)")
GO_TAMA_JITA = ("GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> "
                "Niyabainen (1.0) -> Jita (0.9)")
GO_JITA_NIYA = "GO: Jita (0.9) -> Niyabainen (1.0)"
GO_NIYA_TAMA = ("GO: Niyabainen (1.0) -> Tunttaras (0.9) -> "
                "Nourvukaiken (0.8) -> Tama (0.3)")
GO_TAMA_NIYA = ("GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> "
                "Niyabainen (1.0)")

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
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 60000
  "Charon":
    type: Freighter
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 1000000
times:
  dock: 5
  gate: 1
  move_cargo: 8
"""


@pytest.fixture
def config(tmp_path):
    p = tmp_path / "ships.yaml"
    p.write_text(CONFIG, encoding="utf-8")
    return p


def write_manifest(tmp_path, text, name="manifest.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def run(start, end, config, ship, manifest=None):
    cmd = [sys.executable, str(SCRIPT), "plan", start, end]
    if manifest is not None:
        cmd += ["--manifest", str(manifest)]
    cmd += ["--config", str(config), "--ship", ship, "--sde", str(SDE) + "/"]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)


def lines(proc):
    assert proc.returncode == 0, proc.stderr
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def minutes(done_line):
    m = re.fullmatch(r"DONE: (\d{2,}):(\d{2})", done_line)
    assert m, done_line
    return int(m.group(1)) * 60 + int(m.group(2))


def go_systems(go_line):
    assert go_line.startswith("GO: ")
    parts = go_line[4:].split(" -> ")
    out = []
    for p in parts:
        m = re.fullmatch(r"(.+) \((-?\d\.\d)\)", p)
        assert m, p
        out.append((m.group(1), float(m.group(2))))
    return out


# ---------------------------------------------------------------- spec examples

def test_spec_example_single_trip_start_cargo(tmp_path, config):
    manifest = write_manifest(tmp_path, "start_cargo: 5000\nwaypoints: []\n")
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", manifest))
    assert out == [
        f"START: {JITA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        GO_JITA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "DONE: 00:03",
        "MOVED: 5,000.00 m3",
    ]


def test_spec_example_multi_trip_with_waypoint(tmp_path, config):
    manifest = write_manifest(tmp_path, (
        "start_cargo: 12500\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 2500\n"
    ))
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", manifest))
    trip_back = [
        "UNDOCK",
        GO_TAMA_JITA,
        f"DOCK: {JITA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        GO_JITA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
    ]
    assert out == [
        f"START: {JITA_CNAP}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        GO_JITA_NIYA,
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        GO_NIYA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "[--- TRIP 2 ---]",
        *trip_back,
        "[--- TRIP 3 ---]",
        *trip_back,
        "DONE: 00:11",
        "MOVED: 15,000.00 m3",
    ]


# ---------------------------------------------------------------- cargo logic

def test_large_hold_single_trip_with_waypoint_thousands_format(tmp_path, config):
    manifest = write_manifest(tmp_path, (
        "start_cargo: 12500\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 2500\n"
    ))
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Bustard", manifest))
    assert out[:-2] == [
        f"START: {JITA_CNAP}",
        "LOAD: 12,500.00 m3",
        "UNDOCK",
        GO_JITA_NIYA,
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        GO_NIYA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 15,000.00 m3",
    ]
    assert re.fullmatch(r"DONE: \d{2}:\d{2}", out[-2])
    assert out[-1] == "MOVED: 15,000.00 m3"
    assert not any("TRIP" in l for l in out)


def test_waypoint_cargo_exceeding_hold_needs_second_trip(tmp_path, config):
    manifest = write_manifest(tmp_path, (
        "start_cargo: null\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: 7000\n"
    ))
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", manifest))
    assert out[:-2] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        GO_JITA_NIYA,
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        GO_NIYA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        GO_TAMA_NIYA,
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 2,000.00 m3",
        "UNDOCK",
        GO_NIYA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 2,000.00 m3",
    ]
    assert re.fullmatch(r"DONE: \d{2}:\d{2}", out[-2])
    assert out[-1] == "MOVED: 7,000.00 m3"


def test_fractional_cargo_amounts(tmp_path, config):
    manifest = write_manifest(tmp_path, "start_cargo: 1234.5\nwaypoints: []\n")
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", manifest))
    assert out[1] == "LOAD: 1,234.50 m3"
    assert "UNLOAD: 1,234.50 m3" in out
    assert out[-1] == "MOVED: 1,234.50 m3"


def test_no_cargo_manifest_has_no_moved_line(tmp_path, config):
    manifest = write_manifest(tmp_path, "start_cargo: null\nwaypoints: []\n")
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", manifest))
    assert out[0] == f"START: {JITA_CNAP}"
    assert out[1] == "UNDOCK"
    assert GO_JITA_TAMA in out
    assert f"DOCK: {TAMA_RSS}" in out
    assert re.fullmatch(r"DONE: \d{2}:\d{2}", out[-1])
    assert not any(l.startswith("MOVED") for l in out)
    assert not any(l.startswith("LOAD") for l in out)
    assert not any("TRIP" in l for l in out)


def test_without_manifest_means_no_cargo(config):
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler"))
    assert out[0] == f"START: {JITA_CNAP}"
    assert out[1] == "UNDOCK"
    assert GO_JITA_TAMA in out
    assert f"DOCK: {TAMA_RSS}" in out
    assert re.fullmatch(r"DONE: \d{2}:\d{2}", out[-1])
    assert not any(l.startswith("MOVED") for l in out)
    assert not any(l.startswith("LOAD") for l in out)


def test_waypoint_without_cargo_is_visited_without_load(tmp_path, config):
    manifest = write_manifest(tmp_path, (
        "start_cargo: 1000\n"
        "waypoints:\n"
        f"  - name: {NIYA_CNAP}\n"
        "    cargo: null\n"
    ))
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", manifest))
    assert out[0] == f"START: {JITA_CNAP}"
    assert out[1] == "LOAD: 1,000.00 m3"
    assert [l for l in out if l.startswith("LOAD")] == ["LOAD: 1,000.00 m3"]
    go = [l for l in out if l.startswith("GO:")]
    assert go[0] == GO_JITA_NIYA
    assert go[-1] == GO_NIYA_TAMA
    assert "UNLOAD: 1,000.00 m3" in out
    assert out[-1] == "MOVED: 1,000.00 m3"
    assert not any("TRIP" in l for l in out)


def test_more_trips_take_longer(tmp_path, config):
    one = write_manifest(tmp_path, "start_cargo: 5000\nwaypoints: []\n", "a.yaml")
    three = write_manifest(tmp_path, "start_cargo: 15000\nwaypoints: []\n", "b.yaml")
    t1 = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", one))
    t3 = lines(run(JITA_CNAP, TAMA_RSS, config, "Prowler", three))
    assert "[--- TRIP 3 ---]" in t3
    assert "[--- TRIP 4 ---]" not in t3
    assert t3[-1] == "MOVED: 15,000.00 m3"
    assert minutes(t3[-2]) > minutes(t1[-2])


# ---------------------------------------------------------------- freighters

def test_freighter_avoids_lowsec_when_highsec_route_exists(tmp_path, config):
    # Shortest Hek -> Dodenvale goes through Otou (0.3) etc.; a longer
    # high-sec-only route exists.
    manifest = write_manifest(tmp_path, "start_cargo: null\nwaypoints: []\n")
    out = lines(run("Hek", "Dodenvale", config, "Charon", manifest))
    go = [l for l in out if l.startswith("GO:")]
    assert len(go) == 1
    systems = go_systems(go[0])
    assert systems[0] == ("Hek", 0.8)
    assert systems[-1] == ("Dodenvale", 0.7)
    assert all(sec >= 0.5 for _, sec in systems), go[0]
    assert len(systems) > 7


def test_non_freighter_takes_shorter_lowsec_route(tmp_path, config):
    manifest = write_manifest(tmp_path, "start_cargo: null\nwaypoints: []\n")
    out = lines(run("Hek", "Dodenvale", config, "Prowler", manifest))
    go = [l for l in out if l.startswith("GO:")]
    assert len(go) == 1
    systems = go_systems(go[0])
    assert systems[0] == ("Hek", 0.8)
    assert systems[-1] == ("Dodenvale", 0.7)
    assert any(sec < 0.5 for _, sec in systems)


def test_freighter_may_enter_lowsec_when_only_route(tmp_path, config):
    manifest = write_manifest(tmp_path, "start_cargo: 5000\nwaypoints: []\n")
    out = lines(run(JITA_CNAP, TAMA_RSS, config, "Charon", manifest))
    assert out[:6] == [
        f"START: {JITA_CNAP}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        GO_JITA_TAMA,
        f"DOCK: {TAMA_RSS}",
        "UNLOAD: 5,000.00 m3",
    ]
    assert out[-1] == "MOVED: 5,000.00 m3"


# ---------------------------------------------------------------- errors

def test_unknown_ship_is_an_error(tmp_path, config):
    manifest = write_manifest(tmp_path, "start_cargo: 100\nwaypoints: []\n")
    proc = run(JITA_CNAP, TAMA_RSS, config, "No Such Ship", manifest)
    assert proc.returncode != 0
    assert not proc.stdout.strip().startswith("START")
