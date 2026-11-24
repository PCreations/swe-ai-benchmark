"""QA round 1 (checkpoint 3): high-sec entry selection and the GO route.

Team decisions recorded by QA:
  * Entry choice: the --max-extra-gates budget only *filters* the candidate
    entry systems (HS gates <= min + N).  Among them the planner prefers the
    fewest jumps, then the least waiting, then the lowest total LY; the
    distance from the docking station to the entrance gate only breaks ties.
  * GO route: among the fewest-gate high-sec routes from the entry to the
    destination, take the safer one (higher total rounded security).
"""
import pytest

from test_jump_planner import lines_of, plan

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
SU8A4 = "S-U8A4 VI - Moon 1 - Ishukone Corporation Factory"
CHARDALANE = "Chardalane I - Combined Harvest Plantation"
OSMEDEN = "Osmeden III - Federal Administration Information Center"
N5Y4N = "N5Y-4N VII - Moon 20 - Guristas Logistic Support"
KORAZOR = "Kor-Azor Prime II - Kor-Azor Family Bureau"
OLETTIERS_ST = "Olettiers VII - Moon 2 - Expert Distribution Retail Center"
AHBAZON_ST = "Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse"
COVRYN_ST = "Covryn III - Federal Defense Union Logistic Support"

GO_KORAZOR = (
    "GO: Naguton (0.3) -> Sayartchen (0.8) -> Teshi (0.9) -> Ashab (0.9) "
    "-> Amarr (1.0) -> Kor-Azor Prime (0.9)"
)
COVRYN_GO_SUFFIX = (
    "-> Uedama (0.5) -> Juunigaishi (0.6) -> Anttiri (0.7) -> Sirppala (0.9) "
    "-> Urlen (1.0) -> Perimeter (1.0) -> Jita (0.9)"
)


def jumps(out):
    return [ln for ln in out if ln.startswith("JUMP ")]


def summary_value(out, key):
    for ln in out:
        if ln.startswith(key + ":"):
            return ln.split(":", 1)[1].strip()
    raise AssertionError(f"{key} missing from {out}")


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def route_key(out):
    """(jumps, waiting minutes, total LY): the team-decided preference."""
    return (
        len(jumps(out)),
        minutes(summary_value(out, "Time Waiting")),
        float(summary_value(out, "Total LY")),
    )


def go_lines(out):
    return [ln for ln in out if ln.startswith("GO: ")]


# ---------------------------------------------------------------------------
# Problem 1: entry picked by fewest jumps, not by distance to the gate
# ---------------------------------------------------------------------------

def test_chardalane_osmeden_no_jump_needed():
    out = lines_of(plan(CHARDALANE, OSMEDEN, "-gates", "5"))
    s = out.index("SUMMARY:")
    assert out[:s] == [
        f"START: {CHARDALANE}",
        "UNDOCK",
        "GO: Chardalane (0.4) -> Adacyne (0.5) -> Osmeden (0.7)",
        f"DOCK: {OSMEDEN}",
    ]
    assert jumps(out) == []
    assert summary_value(out, "Total LY") == "0.00"


def test_turnur_jita_extra5_single_jump_to_olettiers():
    out = lines_of(plan(TURNUR, JITA, "-gates", "5"))
    s = out.index("SUMMARY:")
    assert out[:4] == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 4.84 LY: Olettiers (49K isotopes)",
        f"DOCK: {OLETTIERS_ST}",
    ]
    assert out[4] == "UNDOCK"
    assert out[5].startswith("GO: Olettiers (")
    assert out[5].endswith("-> Jita (0.9)")
    assert out[6:s] == [f"DOCK: {JITA}"]
    assert summary_value(out, "Total LY") == "4.84"


def test_su8a4_jita_extra3_via_pertnineere_ahbazon():
    out = lines_of(plan(SU8A4, JITA, "-gates", "3"))
    assert jumps(out) == [
        "JUMP 2.93 LY: Pertnineere (30K isotopes)",
        "JUMP 9.19 LY: Ahbazon (92K isotopes)",
    ]
    s = out.index("SUMMARY:")
    assert out[s - 3] == "UNDOCK"
    assert out[s - 2].startswith("GO: Ahbazon (")
    assert out[s - 1] == f"DOCK: {JITA}"
    assert summary_value(out, "Total LY") == "12.12"


def test_n5y4n_korazor_extra3_exact_jumps():
    out = lines_of(plan(N5Y4N, KORAZOR, "-gates", "3"))
    # QA listed the legs into the entry (Prism, Ane, Naguton); Prism is not
    # in direct range of N5Y-4N, so these are the final three jumps.
    js = jumps(out)
    assert len(js) >= 3, js
    assert js[-3].startswith("JUMP 9.45 LY: Prism (")
    assert js[-2].startswith("JUMP 9.37 LY: Ane (")
    assert js[-1].startswith("JUMP 7.59 LY: Naguton (")
    assert go_lines(out) == [GO_KORAZOR]


@pytest.mark.parametrize(
    "extra, bound_station",
    [
        # Ahbazon (4 HS gates, min is 3) is a valid entry with -gates 3, so the
        # chosen plan can be no worse than the best plan to Ahbazon itself.
        (("-gates", "3", "--cloak"), AHBAZON_ST),
        (("-gates", "3", "--range", "5", "--cloak"), AHBAZON_ST),
        (("-gates", "3", "--range", "5"), AHBAZON_ST),
        # Covryn is the entry QA identified with range 5 and 20 extra gates.
        (("-gates", "20", "--range", "5"), COVRYN_ST),
        (("-gates", "20", "--range", "5", "--cloak"), COVRYN_ST),
    ],
    ids=["extra3_cloak", "extra3_range5_cloak", "extra3_range5",
         "extra20_range5", "extra20_range5_cloak"],
)
def test_su8a4_jita_entry_is_not_worse_than_valid_entry(extra, bound_station):
    out = lines_of(plan(SU8A4, JITA, *extra))
    # Strip the trailing high-sec leg extras: the bound is the plain plan to
    # a valid entry station with the same jump options.
    bound_args = tuple(a for i, a in enumerate(extra)
                       if a != "-gates" and (i == 0 or extra[i - 1] != "-gates"))
    bound = lines_of(plan(SU8A4, bound_station, *bound_args))
    assert route_key(out) <= route_key(bound), (out, bound)
    assert out[out.index("SUMMARY:") - 1] == f"DOCK: {JITA}"


def test_su8a4_jita_range5_extra20_enters_at_covryn():
    out = lines_of(plan(SU8A4, JITA, "--range", "5", "--max-extra-gates", "20"))
    assert jumps(out) == [
        "JUMP 2.64 LY: 35-RK9 (27K isotopes)",
        "JUMP 3.25 LY: Covryn (33K isotopes)",
    ]
    gos = go_lines(out)
    assert len(gos) == 1
    assert gos[0].startswith("GO: Covryn (")


# ---------------------------------------------------------------------------
# Problem 2: among fewest-gate HS routes, take the safest one
# ---------------------------------------------------------------------------

def test_go_route_safest_korazor():
    out = lines_of(plan(N5Y4N, KORAZOR, "--max-extra-gates", "3"))
    assert go_lines(out) == [GO_KORAZOR]


def test_go_route_safest_covryn_jita():
    out = lines_of(plan(SU8A4, JITA, "--range", "5", "--max-extra-gates", "20"))
    gos = go_lines(out)
    assert len(gos) == 1
    assert gos[0].startswith("GO: Covryn (")
    assert gos[0].endswith(COVRYN_GO_SUFFIX)
