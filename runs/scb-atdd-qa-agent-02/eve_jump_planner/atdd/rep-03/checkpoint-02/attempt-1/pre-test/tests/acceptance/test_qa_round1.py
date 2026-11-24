"""QA round 1 regressions: route selection by total LY, and long-route speed."""
import subprocess
import sys

from test_jump_planner import PROGRAM, ROOT, SDE, assert_dock_in_system, lines_of

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 2 - Nurtura Food Packaging"
RESBROKO = "Resbroko I - Moon 7 - Republic Fleet Assembly Plant"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"
BG1LG = "B-G1LG VI - Moon 3 - True Power Mining Outpost"

# QA's acceptance runs stop the program after 30 seconds.
QA_LIMIT = 30


def plan(start, end, *extra):
    return subprocess.run(
        [sys.executable, str(PROGRAM), "--start", start, "--end", end,
         "--sde", str(SDE), *extra],
        cwd=str(ROOT), capture_output=True, text=True,
        timeout=QA_LIMIT, stdin=subprocess.DEVNULL,
    )


def test_jita_to_amamake_prefers_lowest_total_ly_over_waiting():
    out = lines_of(plan(JITA, AMAMAKE, "--reduction", "0"))
    assert out == [
        f"START: {JITA}",
        "UNDOCK",
        "JUMP 8.43 LY: Resbroko (85K isotopes)",
        f"DOCK: {RESBROKO}",
        "UNDOCK",
        "JUMP 4.32 LY: Amamake (44K isotopes)",
        f"DOCK: {AMAMAKE}",
        "SUMMARY:",
        "End Cooldown: 00:09",
        "End Fatigue: 05:00",
        "Isotopes Used: 128K",
        "Time Waiting: 00:10",
        "Total LY: 12.75",
    ]


def test_long_route_finishes_within_limit_and_picks_lowest_total_ly():
    # Default range 10 / reduction 90; 11+ jumps.  Must finish within the
    # 30 s QA limit (subprocess timeout) and pick the minimum-LY route.
    out = lines_of(plan(CE1R, BG1LG))
    assert out[0] == f"START: {CE1R}"
    assert out[-6:] == [
        "SUMMARY:",
        "End Cooldown: 00:28",
        "End Fatigue: 05:00",
        "Isotopes Used: 877K",
        "Time Waiting: 02:20",
        "Total LY: 87.67",
    ]
    assert out[-7] == f"DOCK: {BG1LG}"
    jumps = [ln for ln in out if ln.startswith("JUMP ")]
    assert len(jumps) >= 11
    names = [ln.split(": ", 1)[1].rsplit(" (", 1)[0] for ln in jumps]
    i = names.index("Turnur")
    assert jumps[i + 1].startswith("JUMP 7.71 LY: Arayar ")
    assert jumps[i + 2].startswith("JUMP 9.70 LY: Teshkat ")
    assert jumps[i + 3].startswith("JUMP 5.92 LY: Saminer ")
    assert "Kourmonen" not in names and "Avair" not in names
    # Every intermediate stop docks in a station of the system jumped to.
    body = out[1:-6]
    for k, ln in enumerate(body):
        if ln.startswith("JUMP ") and k + 1 < len(body) - 1:
            sysname = ln.split(": ", 1)[1].rsplit(" (", 1)[0]
            assert_dock_in_system(body[k + 1], sysname)
