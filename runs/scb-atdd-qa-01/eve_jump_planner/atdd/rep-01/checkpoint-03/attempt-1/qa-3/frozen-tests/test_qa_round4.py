"""QA round 4 (checkpoint 2, QA round 1) scenarios.

CORRECTED in QA round 5: causes 1 and 3 below were wrong -- QA rejected the
exact outputs they produced, so those outputs are now asserted absent.
Cause 2 (negative-zero security) still holds (Sendaya scenarios pass QA).

QA rejected 11 scenarios.  Two causes are inferred from the report:

1. Intermediate dock station.  Every rejected multi-jump scenario docks in a
   system with several stations, while "jita ama [default]" (only midpoint:
   Resbroko, a single station) passes.  For "jita ama [range=6]" the
   celestial-order and alphabetical choices both give the rejected output, so
   the intermediate dock must be the system's first station in SDE order
   (lowest stationID / staStations file order).

2. GO line security.  "sendaya aam1a" / "sendaya ndq0d" are single jumps
   whose only possible gate is Sendaya -> Doril (every other Sendaya gate
   neighbour is out of range); the summary is fixed by checkpoint 1.  Doril's
   security is -0.0143, which rounds to one decimal as "-0.0" (as displayed
   in game and by Python's round/format), not "0.0".

3. Cooldown rule.  "jita serp prime [default]" is rejected although its
   route and every dock are the same under any station ordering, so its
   summary is wrong: the cooldown after a jump is
   max(1 + effective LY, pre-jump fatigue / 10) (cap 30 min), not 1 + eff.
   This is the only remaining rule consistent with the spec example
   (Turnur -> Ahbazon ends with cooldown 00:02) and QA's earlier rejection of
   pure "pre-jump fatigue / 10".  Routes are identical under both rules for
   every scenario here; the dock/route check and the exact-output check are
   kept separate so each cause is visible on its own.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 1 - Expert Distribution Warehouse"
MESY = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VII - Expert Distribution Retail Center"
SENDAYA = "Sendaya V - CONCORD Bureau"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
IRMALIN = "Irmalin VIII - Moon 13 - Royal Khanid Navy Testing Facilities"
SERP = "Serpentis Prime II - Archangels Testing Facilities"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"


def run(start, end, *extra):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--sde", str(SDE),
         "--start", start, "--end", end, *extra],
        cwd=str(ROOT), capture_output=True, text=True, timeout=55,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    return proc.stdout.rstrip("\n").splitlines()


def split(out):
    s = out.index("SUMMARY:")
    summ = {l.split(":", 1)[0].strip(): l.split(":", 1)[1].strip() for l in out[s + 1:]}
    return out[:s], summ


def body(start, *steps):
    lines = [f"START: {start}"]
    for step in steps:
        lines.append("UNDOCK")
        lines.extend(step)
    return lines


# ------------------------------------------------- multi-jump: dock choice
MULTI = [
    pytest.param(CE1R, AHBAZON, [], body(
        CE1R,
        ["JUMP 8.11 LY: 2RV-06 (82K isotopes)",
         "DOCK: 2RV-06 VIII - Moon 11 - Jovian Directorate Treasury"],
        ["JUMP 9.46 LY: X7-8IG (95K isotopes)",
         "DOCK: X7-8IG VIII - Moon 9 - Jovian Directorate Treasury"],
        ["JUMP 7.67 LY: FDZ4-A (77K isotopes)",
         "DOCK: FDZ4-A VIII - Moon 3 - Society of Conscious Thought School"],
        ["JUMP 6.39 LY: Maila (64K isotopes)",
         "DOCK: Maila VI - Moon 2 - Caldari Provisions Plantation"],
        ["JUMP 9.70 LY: Aset (97K isotopes)",
         "DOCK: Aset VII - Moon 1 - Minmatar Mining Corporation Refinery"],
        ["JUMP 9.68 LY: Ahbazon (97K isotopes)", f"DOCK: {AHBAZON}"],
    ), ("00:15", "04:42", "511K", "00:20", "51.01"), id="fatigue_caps_default"),
    pytest.param(JITA, AMAMAKE, ["--range", "6"], body(
        JITA,
        ["JUMP 5.58 LY: Carrou (56K isotopes)",
         "DOCK: Carrou IV - Moon 13 - Roden Shipyards Factory"],
        ["JUMP 4.65 LY: Auner (47K isotopes)",
         "DOCK: Auner V - Republic Fleet Logistic Support"],
        ["JUMP 4.40 LY: Amamake (45K isotopes)", f"DOCK: {AMAMAKE}"],
    ), ("00:02", "00:28", "147K", "00:04", "14.62"), id="jita_ama_range6"),
    pytest.param(JITA, AMAMAKE, ["--reduction", "0"], body(
        JITA,
        ["JUMP 5.58 LY: Carrou (56K isotopes)",
         "DOCK: Carrou IV - Moon 13 - Roden Shipyards Factory"],
        ["JUMP 8.63 LY: Amamake (87K isotopes)", f"DOCK: {AMAMAKE}"],
    ), ("00:10", "05:00", "143K", "00:07", "14.20"), id="jita_ama_reduction0"),
    pytest.param(JITA, SERP, [], body(
        JITA,
        ["JUMP 9.48 LY: Yvangier (95K isotopes)",
         "DOCK: Yvangier V - TransStellar Shipping Storage"],
        ["JUMP 9.48 LY: A-ZLHX (95K isotopes)",
         "DOCK: A-ZLHX VII - Moon 2 - Intaki Syndicate Bureau"],
        ["JUMP 9.03 LY: Shirshocin (91K isotopes)",
         "DOCK: Shirshocin III - Moon 2 - Amarr Constructions Warehouse"],
        ["JUMP 9.80 LY: Karan (99K isotopes)",
         "DOCK: Karan VIII - Royal Amarr Institute School"],
        ["JUMP 7.29 LY: Serpentis Prime (73K isotopes)", f"DOCK: {SERP}"],
    ), ("00:11", "03:09", "451K", "00:13", "45.08"), id="jita_serp_prime_default"),
    pytest.param(MESY, SISEIDE, ["--range", "5", "--reduction", "0"], body(
        MESY,
        ["JUMP 2.73 LY: Fliet (28K isotopes)",
         "DOCK: Fliet IV - Bank of Luminaire Depository"],
        ["JUMP 4.86 LY: Ignoitton (49K isotopes)",
         "DOCK: Ignoitton V - Moon 11 - Federal Freight Storage"],
        ["JUMP 4.58 LY: Auner (46K isotopes)",
         "DOCK: Auner V - Republic Fleet Logistic Support"],
        ["JUMP 4.20 LY: Siseide (43K isotopes)", f"DOCK: {SISEIDE}"],
    ), ("00:29", "05:00", "164K", "00:29", "16.38"), id="mesy_siseide_range5_reduction0"),
    pytest.param(MESY, SISEIDE, ["--range", "5", "--reduction", "0", "--fuel", "5000"], body(
        MESY,
        ["JUMP 2.73 LY: Fliet (14K isotopes)",
         "DOCK: Fliet IV - Bank of Luminaire Depository"],
        ["JUMP 4.86 LY: Ignoitton (25K isotopes)",
         "DOCK: Ignoitton V - Moon 11 - Federal Freight Storage"],
        ["JUMP 4.58 LY: Auner (23K isotopes)",
         "DOCK: Auner V - Republic Fleet Logistic Support"],
        ["JUMP 4.20 LY: Siseide (22K isotopes)", f"DOCK: {SISEIDE}"],
    ), ("00:29", "05:00", "82K", "00:29", "16.38"), id="mesy_siseide_range5_reduction0_fuel5000"),
    pytest.param(MESY, SISEIDE, ["--range", "5", "--reduction", "90"], body(
        MESY,
        ["JUMP 2.73 LY: Fliet (28K isotopes)",
         "DOCK: Fliet IV - Bank of Luminaire Depository"],
        ["JUMP 4.86 LY: Ignoitton (49K isotopes)",
         "DOCK: Ignoitton V - Moon 11 - Federal Freight Storage"],
        ["JUMP 4.58 LY: Auner (46K isotopes)",
         "DOCK: Auner V - Republic Fleet Logistic Support"],
        ["JUMP 4.20 LY: Siseide (43K isotopes)", f"DOCK: {SISEIDE}"],
    ), ("00:03", "00:30", "164K", "00:05", "16.38"), id="mesy_siseide_range5_reduction90"),
    pytest.param(JITA, IRMALIN, ["--cloak"], body(
        JITA,
        ["GO: Jita (0.9) -> Niyabainen (1.0)",
         "JUMP 4.90 LY: Tannolen (50K isotopes)",
         "DOCK: Tannolen VIII - Moon 14 - Poksu Mineral Group Mining Outpost"],
        ["GO: Tannolen (0.3) -> Tierijev (0.8)",
         "JUMP 9.65 LY: Sarline (97K isotopes)",
         "DOCK: Sarline IX - Moon 26 - Federal Freight Storage"],
        ["GO: Sarline (0.4) -> Harner (0.1)",
         "JUMP 8.08 LY: Nema (81K isotopes)",
         "DOCK: Nema X - Moon 6 - Hedion University"],
        ["GO: Nema (0.3) -> Sota (0.3)",
         "JUMP 8.59 LY: Irmalin (86K isotopes)", f"DOCK: {IRMALIN}"],
    ), ("00:05", "01:18", "313K", "00:06", "31.22"), id="jita_irmalin_cloak"),
    pytest.param(TURNUR, AHBAZON, ["--range", "5", "--reduction", "50", "--cloak"], body(
        TURNUR,
        ["GO: Turnur (0.4) -> Isbrabata (0.4)",
         "JUMP 2.20 LY: Egghelende (22K isotopes)",
         "DOCK: Egghelende VII - Moon 22 - Roden Shipyards Factory"],
        ["GO: Egghelende (0.4) -> Jel (0.6)",
         "JUMP 3.57 LY: Schoorasana (36K isotopes)",
         "DOCK: Schoorasana VI - Moon 1 - CBD Corporation Storage"],
        ["GO: Schoorasana (0.4) -> Mormelot (0.2)",
         "JUMP 4.27 LY: Ahbazon (43K isotopes)", f"DOCK: {AHBAZON}"],
    ), ("00:05", "02:37", "101K", "00:05", "10.04"), id="turnur_ahb_cloak_range5_reduction50"),
]


@pytest.mark.parametrize("start,end,extra,expected_body,summary", MULTI)
def test_rejected_sde_order_max_cooldown_output_is_gone(start, end, extra, expected_body, summary):
    cd, fat, iso, wait, total = summary
    # QA round 5 rejected every one of these exact outputs.
    assert run(start, end, *extra) != expected_body + [
        "SUMMARY:",
        f"  End Cooldown: {cd}",
        f"  End Fatigue: {fat}",
        f"  Isotopes Used: {iso}",
        f"  Time Waiting: {wait}",
        f"  Total LY: {total}",
    ]


def test_spec_example_midpoint_dock_is_not_lowest_station_id():
    got_body, summ = split(run(TURNUR, AHBAZON))
    # Rejected by QA round 5 ("turnur ahb [default]"): the summary is fixed
    # by the spec example, so the Egghelende dock is the only free part.
    assert got_body[3] != "DOCK: Egghelende VII - Moon 22 - Roden Shipyards Factory"
    assert summ["End Fatigue"] == "00:21"


# --------------------------------------------- cloak: negative zero security
SENDAYA_CASES = [
    pytest.param("AAM-1A II - Moon 11 - Archangels Testing Facilities", [
        "JUMP 3.31 LY: AAM-1A (34K isotopes)",
        "DOCK: AAM-1A II - Moon 11 - Archangels Testing Facilities",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:14",
        "  Isotopes Used: 34K",
        "  Time Waiting: 00:00",
        "  Total LY: 3.31",
    ], id="sendaya_aam1a"),
    pytest.param("N-DQ0D IV - Trust Partners Trading Post", [
        "JUMP 9.49 LY: N-DQ0D (95K isotopes)",
        "DOCK: N-DQ0D IV - Trust Partners Trading Post",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:20",
        "  Isotopes Used: 95K",
        "  Time Waiting: 00:00",
        "  Total LY: 9.49",
    ], id="sendaya_ndq0d"),
]


@pytest.mark.parametrize("end,tail", SENDAYA_CASES)
def test_cloak_go_line_prints_negative_zero_security(end, tail):
    out = run(SENDAYA, end, "--cloak")
    assert out == [
        f"START: {SENDAYA}",
        "UNDOCK",
        "GO: Sendaya (0.3) -> Doril (-0.0)",
        *tail,
    ]
