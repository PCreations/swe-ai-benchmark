"""Acceptance tests for did_he_say_jump.py (Jump Freighter route planner).

Tests drive the program only through its CLI:
    python did_he_say_jump.py --start ... --end ... --sde <dir> [--range] [--fuel] [--reduction]

The SDE directory defaults to ``<repo root>/sde`` and can be overridden with
the ``JF_SDE_DIR`` environment variable.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE_DIR = Path(os.environ.get("JF_SDE_DIR", ROOT / "sde"))
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
EGGHELENDE_FEDMART = "Egghelende IV - Moon 1 - FedMart Warehouse"
ALAL = "Alal III - Amarr Civil Service Bureau Offices"
AURCEL_HS = "Aurcel IV - Moon 17 - Aliastra Warehouse"
ANGYMONNE_POCHVEN = "Angymonne V - Moon 6 - Veles Clade Semiosis Theater"
PALMON = "Palmon IV - Moon 13 - Bank of Luminaire Vault"
JITA_HS = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
ADRALLEZOEN_ROUNDS_HS = "Adrallezoen II - Moon 1 - Freedom Extension Storage"  # sec 0.479
ZARZAKH = "Zarzakh - Deathless Custodians - The Fulcrum"


def run(start, end, *extra, sde=None):
    cmd = [
        sys.executable,
        str(PROGRAM),
        "--start",
        start,
        "--end",
        end,
        "--sde",
        str(sde if sde is not None else SDE_DIR),
        *[str(x) for x in extra],
    ]
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def lines_of(proc):
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return [ln.rstrip() for ln in proc.stdout.strip("\n").splitlines()]


def assert_output(proc, expected, wildcard_prefix_lines=()):
    """Compare output line by line. Indices in wildcard_prefix_lines only need
    to start with the expected text (used for midpoint DOCK lines where the
    choice of station inside the system is not pinned by the spec)."""
    got = lines_of(proc)
    exp = [ln.rstrip() for ln in expected.strip("\n").splitlines()]
    assert len(got) == len(exp), "\n".join(got)
    for i, (g, e) in enumerate(zip(got, exp)):
        if i in wildcard_prefix_lines:
            assert g.startswith(e), f"line {i}: {g!r} does not start with {e!r}"
        else:
            assert g == e, f"line {i}: {g!r} != {e!r}\nfull:\n" + "\n".join(got)


# ---------------------------------------------------------------- spec examples


def test_spec_example_single_jump():
    proc = run(TURNUR, ISBRABATA)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 0.95 LY: Isbrabata (10K isotopes)
DOCK: {ISBRABATA}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:11
  Isotopes Used: 10K
  Time Waiting: 00:00
  Total LY: 0.95
""",
    )


def test_spec_example_two_jumps_with_wait():
    proc = run(TURNUR, AHBAZON)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 3.07 LY: Egghelende (31K isotopes)
DOCK: Egghelende
UNDOCK
JUMP 7.16 LY: Ahbazon (72K isotopes)
DOCK: {AHBAZON}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:21
  Isotopes Used: 103K
  Time Waiting: 00:02
  Total LY: 10.22
""",
        wildcard_prefix_lines={3},
    )


def test_explicit_defaults_match_implicit_defaults():
    implicit = run(TURNUR, AHBAZON)
    explicit = run(TURNUR, AHBAZON, "--range", 10, "--fuel", 10000, "--reduction", 90)
    assert lines_of(implicit) == lines_of(explicit)


# ---------------------------------------------------------------- options


def test_fuel_option_scales_isotopes_with_ceiling():
    proc = run(TURNUR, ISBRABATA, "--fuel", 1000)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 0.95 LY: Isbrabata (1K isotopes)
DOCK: {ISBRABATA}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:11
  Isotopes Used: 1K
  Time Waiting: 00:00
  Total LY: 0.95
""",
    )


def test_reduction_zero_uses_full_distance_for_fatigue():
    proc = run(TURNUR, ISBRABATA, "--reduction", 0)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 0.95 LY: Isbrabata (10K isotopes)
DOCK: {ISBRABATA}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:20
  Isotopes Used: 10K
  Time Waiting: 00:00
  Total LY: 0.95
""",
    )


def test_reduction_and_fuel_combined():
    proc = run(TURNUR, ISBRABATA, "--reduction", 50, "--fuel", 5000)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 0.95 LY: Isbrabata (5K isotopes)
DOCK: {ISBRABATA}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:15
  Isotopes Used: 5K
  Time Waiting: 00:00
  Total LY: 0.95
""",
    )


def test_reduction_zero_two_jumps_large_fatigue():
    proc = run(TURNUR, AHBAZON, "--reduction", 0)
    lines = lines_of(proc)
    summary = lines[lines.index("SUMMARY:"):]
    assert summary[2:] == [
        "  End Fatigue: 03:01",
        "  Isotopes Used: 104K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.25",
    ]
    jumps = [ln for ln in lines if ln.startswith("JUMP ")]
    assert jumps == [
        "JUMP 0.95 LY: Isbrabata (10K isotopes)",
        "JUMP 9.30 LY: Ahbazon (94K isotopes)",
    ]


def test_short_range_forces_three_jumps():
    proc = run(TURNUR, AHBAZON, "--range", 5)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 3.91 LY: Basgerin (40K isotopes)
DOCK: Basgerin
UNDOCK
JUMP 4.59 LY: Adeel (46K isotopes)
DOCK: Adeel
UNDOCK
JUMP 4.44 LY: Ahbazon (45K isotopes)
DOCK: {AHBAZON}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:25
  Isotopes Used: 131K
  Time Waiting: 00:03
  Total LY: 12.94
""",
        wildcard_prefix_lines={3, 6},
    )


def test_direct_jump_when_in_range():
    proc = run(ISBRABATA, AHBAZON)
    assert_output(
        proc,
        f"""
START: {ISBRABATA}
UNDOCK
JUMP 9.30 LY: Ahbazon (94K isotopes)
DOCK: {AHBAZON}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:20
  Isotopes Used: 94K
  Time Waiting: 00:00
  Total LY: 9.30
""",
    )


def test_midpoint_tiebreak_waiting_then_total_ly():
    proc = run(TURNUR, ALAL)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 3.07 LY: Egghelende (31K isotopes)
DOCK: Egghelende
UNDOCK
JUMP 9.00 LY: Alal (90K isotopes)
DOCK: {ALAL}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:23
  Isotopes Used: 121K
  Time Waiting: 00:02
  Total LY: 12.06
""",
        wildcard_prefix_lines={3},
    )


# ---------------------------------------------------------------- start/end rules


def test_start_in_high_sec_is_allowed():
    proc = run(AURCEL_HS, ISBRABATA)
    assert_output(
        proc,
        f"""
START: {AURCEL_HS}
UNDOCK
JUMP 2.00 LY: Isbrabata (21K isotopes)
DOCK: {ISBRABATA}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:13
  Isotopes Used: 21K
  Time Waiting: 00:00
  Total LY: 2.00
""",
    )


def test_start_in_pochven_is_allowed():
    proc = run(ANGYMONNE_POCHVEN, PALMON)
    assert_output(
        proc,
        f"""
START: {ANGYMONNE_POCHVEN}
UNDOCK
JUMP 1.16 LY: Palmon (12K isotopes)
DOCK: {PALMON}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:12
  Isotopes Used: 12K
  Time Waiting: 00:00
  Total LY: 1.16
""",
    )


def test_end_security_0_449_rounds_to_low_sec_and_is_allowed():
    proc = run(TURNUR, EGGHELENDE_FEDMART)
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
JUMP 3.07 LY: Egghelende (31K isotopes)
DOCK: {EGGHELENDE_FEDMART}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:14
  Isotopes Used: 31K
  Time Waiting: 00:00
  Total LY: 3.07
""",
    )


def assert_rejected(proc):
    assert proc.returncode != 0, f"expected failure, got:\n{proc.stdout}"
    assert "SUMMARY:" not in proc.stdout


@pytest.mark.parametrize(
    "end",
    [ANGYMONNE_POCHVEN, ZARZAKH],
    ids=["pochven", "zarzakh"],
)
def test_invalid_end_system_rejected(end):
    # High-sec destinations are no longer rejected (see test_high_sec.py).
    assert_rejected(run(TURNUR, end))


def test_end_not_a_station_rejected():
    assert_rejected(run(TURNUR, "Isbrabata"))


def test_start_not_a_station_rejected():
    assert_rejected(run("Not A Real Station 12345", ISBRABATA))


@pytest.mark.parametrize(
    "opt,value",
    [
        ("--range", 4),
        ("--range", 11),
        ("--fuel", 0),
        ("--fuel", 10001),
        ("--reduction", -1),
        ("--reduction", 101),
    ],
)
def test_out_of_range_options_rejected(opt, value):
    assert_rejected(run(TURNUR, ISBRABATA, opt, value))


def test_missing_required_args_rejected():
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--start", TURNUR, "--sde", str(SDE_DIR)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert_rejected(proc)
