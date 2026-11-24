"""Acceptance tests reproducing QA round 1 findings (checkpoint 1).

Exercised only through the public CLI: `python did_he_say_jump.py ...`.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = ROOT / "sde"
TIMEOUT = 55

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 2 - Nurtura Food Packaging"
SERP_PRIME = "Serpentis Prime II - Archangels Testing Facilities"
MESYBIER = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VIII - Expert Distribution Warehouse"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"
BG1LG = "B-G1LG VI - Moon 3 - True Power Mining Outpost"


def ok(*args):
    r = subprocess.run(
        [sys.executable, str(PROGRAM), *args, "--sde", str(SDE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    return [l.rstrip() for l in r.stdout.strip("\n").splitlines()]


# ---------------------------------------------------------------------------
# 1. Isotopes Used total = ceil(exact total fuel) to thousands, rounded once
# ---------------------------------------------------------------------------

def test_jita_amamake_total_isotopes_rounded_once():
    out = ok("--start", JITA, "--end", AMAMAKE)
    # per-jump values stay individually ceiled
    assert "JUMP 8.43 LY: Resbroko (85K isotopes)" in out
    assert "JUMP 4.32 LY: Amamake (44K isotopes)" in out
    assert "  Total LY: 12.75" in out
    assert "  Isotopes Used: 128K" in out


def test_jita_amamake_range6_total_isotopes_rounded_once():
    out = ok("--start", JITA, "--end", AMAMAKE, "--range", "6")
    assert "  Isotopes Used: 147K" in out


def test_jita_serpentis_prime_total_isotopes_rounded_once():
    out = ok("--start", JITA, "--end", SERP_PRIME)
    assert "  Isotopes Used: 451K" in out


@pytest.mark.parametrize(
    "extra, expected",
    [
        (["--reduction", "90"], "164K"),
        (["--reduction", "0"], "164K"),
        (["--reduction", "0", "--fuel", "5000"], "82K"),
    ],
    ids=["reduction=90", "reduction=0", "reduction=0_fuel=5000"],
)
def test_mesybier_siseide_range5_total_isotopes_rounded_once(extra, expected):
    out = ok("--start", MESYBIER, "--end", SISEIDE, "--range", "5", *extra)
    assert f"  Isotopes Used: {expected}" in out


# ---------------------------------------------------------------------------
# 2. --reduction must not change the chosen route (only fatigue figures)
# ---------------------------------------------------------------------------

def test_reduction_zero_keeps_default_route():
    out = ok("--start", JITA, "--end", AMAMAKE, "--reduction", "0")
    assert out == [
        f"START: {JITA}",
        "UNDOCK",
        "JUMP 8.43 LY: Resbroko (85K isotopes)",
        "DOCK: Resbroko I - Moon 7 - Republic Fleet Assembly Plant",
        "UNDOCK",
        "JUMP 4.32 LY: Amamake (44K isotopes)",
        f"DOCK: {AMAMAKE}",
        "SUMMARY:",
        "  End Cooldown: 00:09",
        "  End Fatigue: 05:00",
        "  Isotopes Used: 128K",
        "  Time Waiting: 00:10",
        "  Total LY: 12.75",
    ]


def test_reduction_does_not_change_route_lines():
    def route(lines):
        return [l for l in lines if l.startswith(("JUMP ", "DOCK: "))]

    default = ok("--start", JITA, "--end", AMAMAKE)
    zero = ok("--start", JITA, "--end", AMAMAKE, "--reduction", "0")
    assert route(zero) == route(default)


# ---------------------------------------------------------------------------
# 3. Long route hitting fatigue caps
# ---------------------------------------------------------------------------

def test_long_route_with_fatigue_caps():
    out = ok("--start", CE1R, "--end", BG1LG)
    jumps = [l for l in out if l.startswith("JUMP ")]
    assert jumps == [
        "JUMP 8.11 LY: 2RV-06 (82K isotopes)",
        "JUMP 9.46 LY: X7-8IG (95K isotopes)",
        "JUMP 7.67 LY: FDZ4-A (77K isotopes)",
        "JUMP 6.39 LY: Maila (64K isotopes)",
        "JUMP 9.41 LY: Turnur (95K isotopes)",
        "JUMP 7.71 LY: Arayar (78K isotopes)",
        "JUMP 9.70 LY: Teshkat (98K isotopes)",
        "JUMP 5.92 LY: Saminer (60K isotopes)",
        "JUMP 9.95 LY: T-NNJZ (100K isotopes)",
        "JUMP 9.54 LY: Y-4U62 (96K isotopes)",
        "JUMP 3.81 LY: B-G1LG (39K isotopes)",
    ]
    assert "DOCK: Arayar VII - Moon 16 - Emperor Family Bureau" in out
    assert "DOCK: Teshkat V - Chemal Tech Factory" in out
    assert out[-1] == "  Total LY: 87.67"
    assert out[-6:] == [
        "SUMMARY:",
        "  End Cooldown: 00:28",
        "  End Fatigue: 05:00",
        "  Isotopes Used: 877K",
        "  Time Waiting: 02:20",
        "  Total LY: 87.67",
    ]
