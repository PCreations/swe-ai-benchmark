"""Checkpoint 3: high-security destinations.

A JF cannot jump into high sec, so for a high-sec end station the plan:
  1. jumps to the non-HS entry system (with a station) closest (in HS gates)
     to the destination,
  2. docks at the station of that system closest to the HS stargate,
  3. undocks and gates through high sec to the destination:
        GO: <A> (<sec>) -> <B> (<sec>) -> ... -> <Dest> (<sec>)
     then docks at the end station.
`--max-extra-gates` / `-gates` allows up to N extra HS gates.  Per the QA
round 1 team decision the budget only filters entries; among them fewest
jumps, least waiting, lowest total LY win, and gate distance breaks ties.

Expected entry systems / stations were derived from the bundled SDE
(stargate positions from mapDenormalize, station positions from staStations).
"""
import pytest

from test_cloak import check_cloak_route
from test_jump_planner import AHBAZON, ISBRABATA, KRIRALD, TURNUR, ZARZAKH, lines_of, plan

STEGETTE = "Stegette IV - Moon 10 - Modern Finances Depository"  # 0.453 -> 0.5
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
RENS = "Rens VI - Moon 8 - Brutor Tribe Treasury"

# Stegette: 1 gate via Ravarin; closest Ravarin station to the Stegette gate.
RAVARIN_ST = "Ravarin IV - Moon 2 - Federation Navy Testing Facilities"
# Stegette with one extra gate: Egghelende -> Odette -> Stegette, much closer station.
EGGHELENDE_ST = "Egghelende VII - Moon 20 - Federation Navy Assembly Plant"
# Jita: 3 gates via Ignoitton -> Iyen-Oursta -> Perimeter -> Jita.
IGNOITTON_ST = "Ignoitton V - Moon 13 - Federation Customs Logistic Support"
# Jita with one extra gate: Ahbazon -> Hykkota -> Ansila -> Ikuchi -> Jita.
AHBAZON_ST = "Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse"
# Rens: 3 gates via Amamake -> Osoggur -> Abudban -> Rens.
AMAMAKE_ST = "Amamake III - Paragon Fulfillment Center"


def summary_index(out):
    return out.index("SUMMARY:")


def expected_hs(start, entry_station, go_line, end, *extra):
    """Expected output: the plain plan to the entry station, then the gate trip."""
    base = lines_of(plan(start, entry_station, *extra))
    s = summary_index(base)
    assert base[s - 1] == f"DOCK: {entry_station}"
    return base[:s] + ["UNDOCK", go_line, f"DOCK: {end}"] + base[s:]


GO_STEGETTE = "GO: Ravarin (0.4) -> Stegette (0.5)"
GO_STEGETTE_EXTRA = "GO: Egghelende (0.4) -> Odette (0.5) -> Stegette (0.5)"
GO_JITA = "GO: Ignoitton (0.4) -> Iyen-Oursta (0.8) -> Perimeter (1.0) -> Jita (0.9)"
GO_JITA_EXTRA = (
    "GO: Ahbazon (0.4) -> Hykkota (0.8) -> Ansila (0.9) -> Ikuchi (1.0) -> Jita (0.9)"
)
GO_RENS = "GO: Amamake (0.4) -> Osoggur (0.5) -> Abudban (0.7) -> Rens (0.9)"


# ---------------------------------------------------------------------------
# Exact single-jump example
# ---------------------------------------------------------------------------

def test_highsec_end_exact_output_single_gate():
    res = plan(TURNUR, STEGETTE)
    assert res.returncode == 0, res.stderr
    raw = [ln.rstrip() for ln in res.stdout.strip().splitlines()]
    assert raw == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 3.94 LY: Ravarin (40K isotopes)",
        f"DOCK: {RAVARIN_ST}",
        "UNDOCK",
        GO_STEGETTE,
        f"DOCK: {STEGETTE}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:14",
        "  Isotopes Used: 40K",
        "  Time Waiting: 00:00",
        "  Total LY: 3.94",
    ]


# ---------------------------------------------------------------------------
# Default (no extra gates): fewest HS gates, closest station to the gate
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "start, end, entry_station, go_line",
    [
        (TURNUR, STEGETTE, RAVARIN_ST, GO_STEGETTE),
        (ISBRABATA, STEGETTE, RAVARIN_ST, GO_STEGETTE),
        (TURNUR, JITA, IGNOITTON_ST, GO_JITA),
        (TURNUR, RENS, AMAMAKE_ST, GO_RENS),
        (AHBAZON, JITA, IGNOITTON_ST, GO_JITA),
    ],
    ids=["turnur-stegette", "isbrabata-stegette", "turnur-jita", "turnur-rens",
         "ahbazon-jita"],
)
def test_highsec_end_min_gates(start, end, entry_station, go_line):
    out = lines_of(plan(start, end))
    assert out == expected_hs(start, entry_station, go_line, end)


def test_explicit_zero_extra_gates_matches_default():
    a = plan(TURNUR, JITA)
    b = plan(TURNUR, JITA, "--max-extra-gates", "0")
    c = plan(TURNUR, JITA, "-gates", "0")
    assert a.returncode == 0, a.stderr
    assert b.returncode == 0, b.stderr
    assert c.returncode == 0, c.stderr
    assert a.stdout == b.stdout == c.stdout


# ---------------------------------------------------------------------------
# --max-extra-gates / -gates: accept more HS gates for a closer station
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("flag", ["--max-extra-gates", "-gates"])
def test_extra_gate_prefers_closer_station_stegette(flag):
    out = lines_of(plan(TURNUR, STEGETTE, flag, "1"))
    assert out == expected_hs(TURNUR, EGGHELENDE_ST, GO_STEGETTE_EXTRA, STEGETTE)
    assert out[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"


@pytest.mark.parametrize("flag", ["--max-extra-gates", "-gates"])
def test_extra_gate_does_not_add_jumps_jita(flag):
    # QA round 1 team decision: the gate budget only filters entries; fewest
    # jumps, then least waiting, then lowest total LY win over gate distance.
    # (Previously this test expected the 2-jump Ahbazon entry.)  The default
    # Ignoitton entry needs a single 6.47 LY jump, so the result cannot be worse.
    out = lines_of(plan(TURNUR, JITA, flag, "1"))
    assert sum(ln.startswith("JUMP ") for ln in out) == 1
    assert "JUMP 9.06 LY" not in " ".join(out)
    total = next(ln for ln in out if ln.startswith("Total LY:"))
    assert float(total.split(":")[1]) <= 6.47
    s = summary_index(out)
    assert out[s - 2].endswith("-> Jita (0.9)")
    assert out[s - 1] == f"DOCK: {JITA}"


def test_extra_gates_option_combines_with_range():
    out = lines_of(plan(TURNUR, STEGETTE, "--range", "5", "-gates", "1"))
    assert out == expected_hs(
        TURNUR, EGGHELENDE_ST, GO_STEGETTE_EXTRA, STEGETTE, "--range", "5"
    )


# ---------------------------------------------------------------------------
# Other options and invariants
# ---------------------------------------------------------------------------

def test_highsec_end_with_reduction_and_fuel():
    extra = ("--reduction", "0", "--fuel", "1000")
    out = lines_of(plan(TURNUR, JITA, *extra))
    assert out == expected_hs(TURNUR, IGNOITTON_ST, GO_JITA, JITA, *extra)


def test_highsec_end_with_cloak_ends_with_gate_trip():
    out = lines_of(plan(TURNUR, JITA, "--cloak"))
    s = summary_index(out)
    assert out[s - 3:s] == ["UNDOCK", GO_JITA, f"DOCK: {JITA}"]
    # Everything before the final gate trip is a valid cloak route to the entry station.
    check_cloak_route(out[:s - 3] + out[s:], TURNUR, "Turnur", IGNOITTON_ST)


def test_highsec_end_output_is_deterministic():
    a = plan(TURNUR, JITA, "-gates", "1")
    b = plan(TURNUR, JITA, "-gates", "1")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


def test_lowsec_end_unaffected_by_extra_gates():
    a = plan(TURNUR, AHBAZON)
    b = plan(TURNUR, AHBAZON, "--max-extra-gates", "3")
    assert a.returncode == 0, a.stderr
    assert b.returncode == 0, b.stderr
    assert a.stdout == b.stdout
    assert "GO:" not in b.stdout


@pytest.mark.parametrize("end", [KRIRALD, ZARZAKH], ids=["pochven", "zarzakh"])
def test_pochven_and_zarzakh_still_rejected(end):
    res = plan(TURNUR, end)
    assert res.returncode != 0, res.stdout
    assert "SUMMARY" not in res.stdout
