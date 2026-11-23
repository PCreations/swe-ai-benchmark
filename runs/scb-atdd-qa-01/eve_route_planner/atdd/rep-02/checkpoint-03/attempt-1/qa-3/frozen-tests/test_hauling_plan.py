"""Acceptance tests for `python hauling.py <start> <end> ...` route planning."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SDE = ROOT / "sde"
TIMEOUT = 55

JITA_CNAP = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
JITA_PARAGON = "Jita VI - Paragon Fulfillment Center"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
AMARR_EFA = "Amarr VIII (Oris) - Emperor Family Academy"


def run(start, end, align="2.1", top="250", warp="10.0", dock="5", gate="1", sde=None):
    cmd = [
        sys.executable, "hauling.py", "plan", start, end,
        "--align", str(align),
        "--top-speed", str(top),
        "--warp-speed", str(warp),
        "--dock-time", str(dock),
        "--gate-time", str(gate),
        "--sde", str(sde if sde is not None else SDE) + "/",
    ]
    return subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def lines(proc):
    assert proc.returncode == 0, f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def done_minutes(out_lines):
    m = re.fullmatch(r"DONE: (\d{2,}):(\d{2})", out_lines[-1])
    assert m, out_lines[-1]
    return int(m.group(1)) * 60 + int(m.group(2))


# --- Spec examples -----------------------------------------------------------

def test_example1_station_to_station_across_systems():
    out = lines(run(JITA_CNAP, TAMA_RSS))
    assert out == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA_RSS}",
        "DONE: 00:02",
    ]


def test_example2_system_to_station_same_system():
    out = lines(run("Jita", JITA_CNAP))
    assert out == [
        "START: Jita",
        f"DOCK: {JITA_CNAP}",
        "DONE: 00:01",
    ]


# --- Additional behaviours ---------------------------------------------------

def test_system_to_system_no_undock_no_dock():
    out = lines(run("Jita", "Perimeter"))
    assert out == [
        "START: Jita",
        "GO: Jita (0.9) -> Perimeter (1.0)",
        "DONE: 00:01",
    ]


def test_station_to_station_same_system_has_no_go_line():
    out = lines(run(JITA_CNAP, JITA_PARAGON))
    assert out == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_PARAGON}",
        "DONE: 00:01",
    ]


def test_long_route_slow_ship():
    out = lines(run(JITA_CNAP, AMARR_EFA, align="7.5", top="150", warp="3", dock="10", gate="10"))
    assert out == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Ikuchi (1.0) -> Ansila (0.9) -> Hykkota (0.8) -> Ahbazon (0.4) -> "
        "Shera (0.6) -> Gensela (0.7) -> Dresi (0.6) -> Aphend (0.6) -> Romi (0.7) -> "
        "Bhizheba (1.0) -> Amarr (1.0)",
        f"DOCK: {AMARR_EFA}",
        "DONE: 00:12",
    ]


def test_hours_formatting_with_long_dock_time():
    # Undock 1800 + align 3 + short warp + dock 1800 ~= 3622s -> 61 min.
    out = lines(run(JITA_CNAP, JITA_PARAGON, align="2.1", dock="1800"))
    assert out[-1] == "DONE: 01:01"


def test_align_is_ceiled_and_total_rounded_up():
    # 5 (undock) + ceil(34.01)=35 + ~15.93 warp + 5 (dock) ~= 60.9s -> rounds up to 2 min.
    # Without the align ceiling it would be just under 60s (00:01).
    out = lines(run(JITA_CNAP, JITA_PARAGON, align="34.01"))
    assert out[-1] == "DONE: 00:02"


def test_start_in_zarzakh_system_is_not_gate_locked():
    out = lines(run("Zarzakh", "Turnur"))
    assert out == [
        "START: Zarzakh",
        "GO: Zarzakh (-1.0) -> Turnur (0.4)",
        "DONE: 00:01",
    ]


def test_end_in_zarzakh():
    out = lines(run("Turnur", "Zarzakh"))
    assert out == [
        "START: Turnur",
        "GO: Turnur (0.4) -> Zarzakh (-1.0)",
        "DONE: 00:01",
    ]


def test_zarzakh_lock_forces_route_around_when_faster():
    out = lines(run("Turnur", "Alsavoinon"))
    assert out[0] == "START: Turnur"
    go = out[1]
    assert go.startswith("GO: Turnur (0.4) -> ")
    assert go.endswith(" -> Alsavoinon (0.3)")
    assert "Zarzakh" not in go
    assert len(out) == 3
    assert out[2] == "DONE: 00:06"


def test_zarzakh_waiting_out_lock_when_faster():
    # Very slow gates make the ~18-jump detour far longer than waiting out the 6h lock.
    out = lines(run("Turnur", "Alsavoinon", gate="2400"))
    assert out[:2] == [
        "START: Turnur",
        "GO: Turnur (0.4) -> Zarzakh (-1.0) -> Alsavoinon (0.3)",
    ]
    assert len(out) == 3
    mins = done_minutes(out)
    assert 6 * 60 <= mins <= 8 * 60, out[-1]


@pytest.mark.parametrize("flag,value", [
    ("align", "0"),
    ("align", "-1"),
    ("top", "-1"),
    ("warp", "0"),
    ("dock", "0"),
    ("gate", "0"),
])
def test_invalid_numeric_arguments_rejected(flag, value):
    assert (ROOT / "hauling.py").is_file(), "hauling.py entry point is missing"
    # Sanity: the same invocation with valid values succeeds.
    assert run("Jita", "Perimeter").returncode == 0
    proc = run("Jita", "Perimeter", **{flag: value})
    assert proc.returncode != 0
    assert "DONE" not in proc.stdout
