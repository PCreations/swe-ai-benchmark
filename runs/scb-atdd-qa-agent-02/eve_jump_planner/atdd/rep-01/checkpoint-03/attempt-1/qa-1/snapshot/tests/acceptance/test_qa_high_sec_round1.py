"""QA round 1 feedback for high-sec destinations (checkpoint 3).

Team decision recorded by QA (refines the specification's ranking):
  Among entrances needing at most (min HS gates + --max-extra-gates) high-sec
  gates, rank routes by Min Jumps > Min Time Waiting > Total LY (> names).
  The station->gate distance only selects *which station* to dock at in the
  chosen entrance system.  The start system itself can be the entrance (no
  jump at all).  Every JUMP is followed by a DOCK, so every jump target must
  have a station.
"""
import re

import pytest

from test_high_sec import (JITA, TURNUR, check_hs_route, lines,  # noqa: F401
                           parse_hs_output, plan, sde_map)

S_U8A4 = "S-U8A4 VI - Moon 1 - Ishukone Corporation Factory"
CHARDALANE = "Chardalane I - Combined Harvest Plantation"
OSMEDEN = "Osmeden III - Federal Administration Information Center"
N5Y = "N5Y-4N VII - Moon 20 - Guristas Logistic Support"
KOR_AZOR = "Kor-Azor Prime II - Kor-Azor Family Bureau"

OLETTIERS_ENTRY = "Olettiers VII - Moon 2 - Expert Distribution Retail Center"
COVRYN_ENTRY = "Covryn VII - Moon 2 - Poteque Pharmaceuticals Biotech Production"
RK9_STATION = "35-RK9 IX - Moon 4 - Intaki Syndicate Bureau"
Y9G_STATION = "Y9G-KS VI - Moon 14 - Intaki Syndicate Bureau"


def go_names(go):
    return [re.sub(r" ?\(-?\d+\.\d\)$", "", p.strip())
            for p in go[len("GO: "):].split(" -> ")]


def jump_parts(jump):
    m = re.match(r"JUMP (\d+\.\d\d) LY: (.+) \((\S+)K isotopes\)$", jump)
    assert m, jump
    return m.group(1), m.group(2), m.group(3)


def summary(out):
    return [l.split(": ", 1)[1] for l in out[-5:]]


# ---------------------------------------------------------------------------
# Issue 1: jumps rank before station->gate distance
# ---------------------------------------------------------------------------

def test_turnur_jita_extra5_single_jump_to_olettiers(sde_map):
    proc = plan(TURNUR, JITA, "--max-extra-gates", "5")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, TURNUR, JITA, out,
                                 entry_station=OLETTIERS_ENTRY, gates=5)
    assert len(legs) == 1
    assert legs[0][0] is None
    assert jump_parts(legs[0][1]) == ("4.84", "Olettiers", "49")
    assert names == ["Olettiers", "Ambeke", "Faurent", "Iyen-Oursta",
                     "Perimeter", "Jita"]
    assert out[-3] == "  Isotopes Used: 49K"


def test_chardalane_osmeden_extra5_no_jump_needed(sde_map):
    proc = plan(CHARDALANE, OSMEDEN, "--max-extra-gates", "5")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    assert not any(l.startswith("JUMP ") for l in out), out
    assert out[:3] == [f"START: {CHARDALANE}", "UNDOCK",
                       "GO: Chardalane (0.4) -> Adacyne (0.5) -> Osmeden (0.7)"]
    assert out[3] == f"DOCK: {OSMEDEN}"
    assert out[4] == "SUMMARY:"
    assert out[-3] == "  Isotopes Used: 0K"
    assert out[-1] == "  Total LY: 0.00"
    assert len(out) == 10, out


@pytest.mark.parametrize("cloak", [False, True], ids=["plain", "cloak"])
def test_s_u8a4_jita_extra3_enters_via_ahbazon(sde_map, cloak):
    extra = ["--max-extra-gates", "3"] + (["--cloak"] if cloak else [])
    proc = plan(S_U8A4, JITA, *extra)
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, S_U8A4, JITA, out)
    assert names[0] == "Ahbazon", names


def test_n5y_kor_azor_extra3_enters_via_naguton(sde_map):
    proc = plan(N5Y, KOR_AZOR, "--max-extra-gates", "3")
    assert proc.returncode == 0, proc.stderr
    legs, names = check_hs_route(sde_map, N5Y, KOR_AZOR, lines(proc))
    assert names[0] == "Naguton", names


# ---------------------------------------------------------------------------
# Issue 2: cloak + extra gates must minimise jumps
# ---------------------------------------------------------------------------

def test_cloak_range5_extra20_two_jumps_via_covryn(sde_map):
    proc = plan(S_U8A4, JITA, "--range", "5", "--cloak",
                "--max-extra-gates", "20")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, S_U8A4, JITA, out, rng=5,
                                 entry_station=COVRYN_ENTRY, gates=18)
    # QA: "19 HS systems via Stacmon" = 19 systems on the GO line
    # (Covryn + 18 high-sec systems), i.e. 18 gates.
    assert len(names) == 19
    assert len(legs) == 2, legs
    assert go_names(legs[0][0]) == ["S-U8A4", "6-U2M8"]
    assert jump_parts(legs[0][1]) == ("2.85", "Y9G-KS", "29")
    assert legs[0][2] == Y9G_STATION
    assert go_names(legs[1][0]) == ["Y9G-KS", "97X-CH"]
    assert jump_parts(legs[1][1]) == ("1.60", "Covryn", "17")
    assert names[0] == "Covryn" and "Stacmon" in names
    assert summary(out) == ["00:02", "00:14", "45K", "00:02", "4.45"]


# ---------------------------------------------------------------------------
# Issue 3: never jump to a station-less system (used to crash)
# ---------------------------------------------------------------------------

def test_range5_extra20_no_crash_route_via_35rk9_covryn(sde_map):
    proc = plan(S_U8A4, JITA, "--range", "5", "--max-extra-gates", "20")
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, S_U8A4, JITA, out, rng=5)
    assert [(g, jump_parts(j)) for g, j, _ in legs] == [
        (None, ("2.64", "35-RK9", "27")),
        (None, ("3.25", "Covryn", "33")),
    ]
    assert legs[0][2] == RK9_STATION
    assert names[0] == "Covryn" and "Stacmon" in names
    assert out[-3] == "  Isotopes Used: 59K"
    assert out[-1] == "  Total LY: 5.89"


def test_range5_cloak_extra3_no_crash_route_via_ahbazon(sde_map):
    proc = plan(S_U8A4, JITA, "--range", "5", "--cloak",
                "--max-extra-gates", "3")
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, S_U8A4, JITA, out, rng=5)
    assert [(go_names(g), jump_parts(j)[:2]) for g, j, _ in legs] == [
        (["S-U8A4", "6-U2M8"], ("2.12", "35-RK9")),
        (["35-RK9", "IIRH-G"], ("4.81", "Leran")),
        (["Leran", "Pashanai"], ("4.91", "Ahbazon")),
    ]
    assert "GO: Leran (0.4) -> Pashanai (0.5)" in out
    assert names == ["Ahbazon", "Hykkota", "Ansila", "Ikuchi", "Jita"]
    assert out[-3] == "  Isotopes Used: 119K"
    assert out[-1] == "  Total LY: 11.84"
