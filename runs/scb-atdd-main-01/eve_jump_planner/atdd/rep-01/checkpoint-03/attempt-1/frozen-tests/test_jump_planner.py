"""Acceptance tests for did_he_say_jump.py (Jump Freighter route planner).

These tests only use the public CLI: `python did_he_say_jump.py ...`.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde" if (HERE / "sde").is_dir() else ROOT / "sde"

TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
ERUKA = "Eruka II - Propel Dynamics Warehouse"
KINO = "Kino VII - Moon 13 - Perun Clade Porevitium Vault"
ZARZAKH = "Zarzakh - Deathless Custodians - The Fulcrum"
SHOKAL = "Shokal VIII - Nugoeihuvi Corporation Development Studio"  # sec 0.4994 -> 0.5
FAR_A = "3-CE1R VIII - Moon 5 - Prosper Vault"
FAR_B = "B-G1LG VI - Moon 3 - True Power Mining Outpost"


def run(start, end, *extra, sde=SDE):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(sde), *extra]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)


def lines_of(proc):
    return [ln.rstrip() for ln in proc.stdout.strip().splitlines() if ln.strip()]


def assert_ok(proc):
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def assert_rejected(proc):
    assert "SUMMARY" not in proc.stdout, proc.stdout
    assert "JUMP" not in proc.stdout, proc.stdout


JUMP_RE = re.compile(r"^JUMP (\d+\.\d{2}) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")
TIME_RE = r"\d{2,}:\d{2}"


def parse(proc):
    """Validate overall structure and return (jumps, docks, summary)."""
    ls = lines_of(proc)
    assert ls[0].startswith("START: ")
    idx = ls.index("SUMMARY:")
    body = ls[1:idx]
    assert len(body) % 3 == 0 and body, ls
    jumps, docks = [], []
    for i in range(0, len(body), 3):
        assert body[i] == "UNDOCK", ls
        m = JUMP_RE.match(body[i + 1])
        assert m, body[i + 1]
        jumps.append((float(m.group(1)), m.group(2), int(m.group(3).replace(",", ""))))
        assert body[i + 2].startswith("DOCK: "), ls
        docks.append(body[i + 2][len("DOCK: "):])
    summary_lines = ls[idx + 1:]
    assert len(summary_lines) == 5, ls
    raw = proc.stdout.strip().splitlines()
    sidx = [r.rstrip() for r in raw].index("SUMMARY:")
    keys = ["End Cooldown", "End Fatigue", "Isotopes Used", "Time Waiting", "Total LY"]
    summary = {}
    for key, line in zip(keys, raw[sidx + 1:sidx + 6]):
        assert line.startswith(f"  {key}: "), line
        summary[key] = line.split(": ", 1)[1].strip()
    for key in ["End Cooldown", "End Fatigue", "Time Waiting"]:
        assert re.fullmatch(TIME_RE, summary[key]), summary[key]
    assert re.fullmatch(r"\d{1,3}(?:,\d{3})*K", summary["Isotopes Used"]), summary["Isotopes Used"]
    assert re.fullmatch(r"\d+\.\d{2}", summary["Total LY"]), summary["Total LY"]
    return jumps, docks, summary


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_example_single_jump_exact_output():
    proc = run(TURNUR, ISBRABATA)
    assert_ok(proc)
    expected = (
        "START: Turnur III - Moon 18 - Freedom Extension Storage\n"
        "UNDOCK\n"
        "JUMP 0.95 LY: Isbrabata (10K isotopes)\n"
        "DOCK: Isbrabata VII - Boundless Creation Factory\n"
        "SUMMARY:\n"
        "  End Cooldown: 00:02\n"
        "  End Fatigue: 00:11\n"
        "  Isotopes Used: 10K\n"
        "  Time Waiting: 00:00\n"
        "  Total LY: 0.95\n"
    )
    assert proc.stdout.strip() == expected.strip()


def test_example_two_jumps_via_egghelende():
    proc = run(TURNUR, AHBAZON)
    assert_ok(proc)
    ls = lines_of(proc)
    assert ls[0] == f"START: {TURNUR}"
    assert ls[1] == "UNDOCK"
    assert ls[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    # Intermediate dock station must be a station in Egghelende.
    assert ls[3].startswith("DOCK: Egghelende ")
    assert ls[4] == "UNDOCK"
    assert ls[5] == "JUMP 7.16 LY: Ahbazon (72K isotopes)"
    assert ls[6] == f"DOCK: {AHBAZON}"
    assert ls[7] == "SUMMARY:"
    assert len(ls) == 13
    raw = proc.stdout.strip().splitlines()
    assert raw[-5:] == [
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.22",
    ]


def test_reverse_single_jump():
    proc = run(ISBRABATA, TURNUR)
    assert_ok(proc)
    jumps, docks, summary = parse(proc)
    assert jumps == [(0.95, "Turnur", 10)]
    assert docks == [TURNUR]
    assert summary == {
        "End Cooldown": "00:02",
        "End Fatigue": "00:11",
        "Isotopes Used": "10K",
        "Time Waiting": "00:00",
        "Total LY": "0.95",
    }


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------

def test_fuel_option_scales_isotopes():
    proc = run(TURNUR, ISBRABATA, "--fuel", "5000")
    assert_ok(proc)
    jumps, docks, summary = parse(proc)
    assert jumps == [(0.95, "Isbrabata", 5)]
    assert summary["Isotopes Used"] == "5K"
    assert summary["Total LY"] == "0.95"
    assert summary["End Fatigue"] == "00:11"


def test_fuel_minimum_rounds_up_to_one_thousand():
    proc = run(TURNUR, ISBRABATA, "--fuel", "1")
    assert_ok(proc)
    jumps, _, summary = parse(proc)
    assert jumps[0][2] == 1
    assert summary["Isotopes Used"] == "1K"


def test_reduction_zero_uses_full_distance():
    proc = run(TURNUR, ISBRABATA, "--reduction", "0")
    assert_ok(proc)
    jumps, _, summary = parse(proc)
    assert jumps == [(0.95, "Isbrabata", 10)]
    # fatigue = 10 * (1 + 0.9514) = 19.51 -> 20 ; cooldown 1.95 -> 2
    assert summary["End Fatigue"] == "00:20"
    assert summary["End Cooldown"] == "00:02"
    assert summary["Time Waiting"] == "00:00"


def test_reduction_hundred_means_zero_effective_distance():
    proc = run(TURNUR, ISBRABATA, "--reduction", "100")
    assert_ok(proc)
    _, _, summary = parse(proc)
    assert summary["End Fatigue"] == "00:10"
    assert summary["End Cooldown"] == "00:01"
    assert summary["Isotopes Used"] == "10K"


def test_reduction_fifty():
    proc = run(TURNUR, ISBRABATA, "--reduction", "50")
    assert_ok(proc)
    _, _, summary = parse(proc)
    # fatigue = 10 * (1 + 0.4757) = 14.76 -> 15 ; cooldown 1.48 -> 2
    assert summary["End Fatigue"] == "00:15"
    assert summary["End Cooldown"] == "00:02"


def test_smaller_range_requires_more_jumps():
    proc = run(TURNUR, AHBAZON, "--range", "5")
    assert_ok(proc)
    jumps, docks, summary = parse(proc)
    assert len(jumps) == 3
    assert all(d <= 5.0 for d, _, _ in jumps)
    assert jumps[-1][1] == "Ahbazon"
    assert docks[-1] == AHBAZON
    total = float(summary["Total LY"])
    assert total >= 10.20
    assert abs(total - sum(d for d, _, _ in jumps)) < 0.05
    assert minutes(summary["Time Waiting"]) > 0


def test_explicit_defaults_match_implicit():
    a = run(TURNUR, AHBAZON)
    b = run(TURNUR, AHBAZON, "--range", "10", "--fuel", "10000", "--reduction", "90")
    assert_ok(a)
    assert_ok(b)
    assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# Start / end validation
# ---------------------------------------------------------------------------

def test_start_in_high_sec_is_allowed():
    proc = run(JITA, ERUKA)
    assert_ok(proc)
    ls = lines_of(proc)
    assert ls[0] == f"START: {JITA}"
    jumps, docks, summary = parse(proc)
    assert jumps == [(4.53, "Eruka", 46)]
    assert docks == [ERUKA]
    assert summary == {
        "End Cooldown": "00:02",
        "End Fatigue": "00:15",
        "Isotopes Used": "46K",
        "Time Waiting": "00:00",
        "Total LY": "4.53",
    }


# High-sec destinations are valid since the high-sec return feature
# (see test_highsec.py); pochven and zarzakh remain invalid.
@pytest.mark.parametrize("end", [KINO, ZARZAKH],
                         ids=["pochven", "zarzakh"])
def test_invalid_end_is_rejected(end):
    proc = run(TURNUR, end)
    assert_rejected(proc)


def test_unknown_end_station_is_rejected():
    proc = run(TURNUR, "Nowhere IX - Imaginary Station")
    assert_rejected(proc)


def test_unknown_start_station_is_rejected():
    proc = run("Nowhere IX - Imaginary Station", ISBRABATA)
    assert_rejected(proc)


def test_system_name_is_not_a_station():
    proc = run(TURNUR, "Isbrabata")
    assert_rejected(proc)


@pytest.mark.parametrize("extra", [
    ["--range", "4"], ["--range", "11"],
    ["--fuel", "0"], ["--fuel", "10001"],
    ["--reduction", "-1"], ["--reduction", "101"],
])
def test_out_of_range_options_are_rejected(extra):
    proc = run(TURNUR, ISBRABATA, *extra)
    assert proc.returncode != 0
    assert_rejected(proc)


# ---------------------------------------------------------------------------
# Long route: structure, caps and minimum jumps
# ---------------------------------------------------------------------------

def test_long_route_structure_and_caps():
    proc = run(FAR_A, FAR_B)
    assert_ok(proc)
    assert lines_of(proc)[0] == f"START: {FAR_A}"
    jumps, docks, summary = parse(proc)
    # Straight-line distance is ~77.7 LY; minimum number of 10 LY jumps is 11.
    assert len(jumps) == 11
    assert all(d <= 10.0 for d, _, _ in jumps)
    assert jumps[-1][1] == "B-G1LG"
    assert docks[-1] == FAR_B
    # every intermediate dock is a station in the system jumped to
    for (_, system, _), dock in zip(jumps, docks):
        assert dock.startswith(system + " "), (system, dock)
    total = float(summary["Total LY"])
    assert total >= 77.69
    assert abs(total - sum(d for d, _, _ in jumps)) < 0.1
    iso_total = int(summary["Isotopes Used"].replace(",", "")[:-1])
    assert iso_total >= int(total * 10)
    assert iso_total <= sum(i for _, _, i in jumps)
    assert minutes(summary["End Fatigue"]) <= 300
    assert minutes(summary["End Cooldown"]) <= 30
    assert minutes(summary["Time Waiting"]) > 0


def test_output_is_deterministic():
    a = run(TURNUR, AHBAZON, "--range", "5")
    b = run(TURNUR, AHBAZON, "--range", "5")
    assert_ok(a)
    assert a.stdout == b.stdout
