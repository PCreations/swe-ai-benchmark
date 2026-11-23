"""Acceptance tests for `python hauling.py <start> <end> ...` route planning."""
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
JITA_LAW = "Jita VII - Moon 2 - Caldari Business Tribunal Law School"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"


def run(start, end, align=2.1, top_speed=250, warp_speed=10.0, dock_time=5,
        gate_time=1, sde=None):
    cmd = [
        sys.executable, str(SCRIPT), "plan", start, end,
        "--align", str(align),
        "--top-speed", str(top_speed),
        "--warp-speed", str(warp_speed),
        "--dock-time", str(dock_time),
        "--gate-time", str(gate_time),
        "--sde", str(sde if sde is not None else SDE) + "/",
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)


def lines(proc):
    assert proc.returncode == 0, proc.stderr
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def minutes(done_line):
    m = re.fullmatch(r"DONE: (\d{2,}):(\d{2})", done_line)
    assert m, done_line
    return int(m.group(1)) * 60 + int(m.group(2))


# ---------------------------------------------------------------- spec examples

def test_example_1_station_to_station_multi_jump():
    out = lines(run(JITA_CNAP, TAMA_RSS))
    assert out == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> "
        "Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "DONE: 00:02",
    ]


def test_example_2_system_to_station_same_system():
    out = lines(run("Jita", JITA_CNAP))
    assert out == [
        "START: Jita",
        f"DOCK: {JITA_CNAP}",
        "DONE: 00:01",
    ]


# ---------------------------------------------------------------- structure

def test_system_to_adjacent_system_no_dock_lines():
    out = lines(run("Jita", "Perimeter"))
    assert out == [
        "START: Jita",
        "GO: Jita (0.9) -> Perimeter (1.0)",
        "DONE: 00:01",
    ]


def test_station_to_system_undock_but_no_dock():
    out = lines(run(JITA_CNAP, "Perimeter"))
    assert out[0] == f"START: {JITA_CNAP}"
    assert out[1] == "UNDOCK"
    assert out[2] == "GO: Jita (0.9) -> Perimeter (1.0)"
    assert len(out) == 4
    assert re.fullmatch(r"DONE: \d{2}:\d{2}", out[3])


def test_station_to_station_same_system_omits_go():
    out = lines(run(JITA_CNAP, JITA_LAW))
    assert out[0] == f"START: {JITA_CNAP}"
    assert out[1] == "UNDOCK"
    assert out[2] == f"DOCK: {JITA_LAW}"
    assert len(out) == 4
    assert not any(l.startswith("GO:") for l in out)


# ---------------------------------------------------------------- timing

def test_warp_time_system_start_at_first_lexicographic_gate():
    # Start in Jita at the Ikuchi gate (first neighbour alphabetically),
    # align (ceil 2.1 -> 3s), warp to Perimeter gate at 0.1 AU/s, jump (1s).
    # Expected ~1013.4 s -> rounded up to 17 minutes.
    out = lines(run("Jita", "Perimeter", warp_speed=0.1))
    assert out == [
        "START: Jita",
        "GO: Jita (0.9) -> Perimeter (1.0)",
        "DONE: 00:17",
    ]


def test_warp_time_undock_warp_dock_same_system():
    # undock 5 + align 3 + warp (~1019.7 s @ 0.1 AU/s) + dock 5 ~= 1032.7 s
    out = lines(run(JITA_CNAP, JITA_LAW, warp_speed=0.1))
    assert out == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_LAW}",
        "DONE: 00:18",
    ]


def test_warp_time_faster_warp_speed():
    # ~111.9 s -> 2 minutes; ~121.9 s -> 3 minutes
    out = lines(run("Jita", "Perimeter", warp_speed=1.0))
    assert out[-1] == "DONE: 00:02"
    out = lines(run(JITA_CNAP, JITA_LAW, warp_speed=1.0))
    assert out[-1] == "DONE: 00:03"


def test_slower_ship_takes_longer():
    fast = lines(run(JITA_CNAP, TAMA_RSS, warp_speed=10.0))
    slow = lines(run(JITA_CNAP, TAMA_RSS, warp_speed=0.5, align=10))
    assert minutes(slow[-1]) > minutes(fast[-1])


def test_done_format_hours_two_digits():
    out = lines(run(JITA_CNAP, TAMA_RSS, warp_speed=0.05, align=30,
                    dock_time=60, gate_time=60))
    assert re.fullmatch(r"DONE: \d{2}:[0-5]\d", out[-1])
    assert minutes(out[-1]) >= 60


# ---------------------------------------------------------------- Zarzakh

def test_route_ending_in_zarzakh():
    out = lines(run("Turnur", "Zarzakh"))
    assert out == [
        "START: Turnur",
        "GO: Turnur (0.4) -> Zarzakh (-1.0)",
        "DONE: 00:01",
    ]


def test_zarzakh_lock_avoided_by_fast_ship():
    # Turnur -> Zarzakh -> Alsavoinon is 2 jumps, but the gate lock forbids
    # leaving via a different gate for 6h; going around (~18 jumps) is faster.
    out = lines(run("Turnur", "Alsavoinon"))
    go = [l for l in out if l.startswith("GO:")]
    assert len(go) == 1
    assert go[0].startswith("GO: Turnur (0.4) -> ")
    assert go[0].endswith(" -> Alsavoinon (0.3)")
    assert "Zarzakh" not in go[0]
    assert minutes(out[-1]) < 6 * 60


def test_zarzakh_wait_out_lock_when_faster():
    # With an extremely slow warp, going around takes far longer than
    # waiting out the 6h lock in Zarzakh.
    out = lines(run("Turnur", "Alsavoinon", warp_speed=0.01))
    assert out[0] == "START: Turnur"
    assert out[1] == "GO: Turnur (0.4) -> Zarzakh (-1.0) -> Alsavoinon (0.3)"
    assert len(out) == 3
    assert minutes(out[-1]) >= 6 * 60
