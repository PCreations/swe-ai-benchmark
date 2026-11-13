"""Acceptance tests for the ``contracts`` command (checkpoint 3)."""
import json
import re

import pytest

from conftest import output_lines, run_hauling

TIMES = "times:\n  dock: 5\n  gate: {gate}\n  move_cargo: 10\n"


def ship_yaml(name, type_="Deep Space Transport", align=3, cargo=100000, ehp=None,
              warp=10.0, top=250):
    s = (f'  "{name}":\n'
         f"    type: {type_}\n"
         f"    align: {align}\n"
         f"    top_speed: {top}\n"
         f"    warp_speed: {warp}\n"
         f"    cargo_size: {cargo}\n")
    if ehp is not None:
        s += f"    ehp: {ehp}\n"
    return s


def write_config(tmp_path, ships, gate=1, extra=""):
    text = "ships:\n" + "".join(ships) + TIMES.format(gate=gate) + extra
    p = tmp_path / "config.yaml"
    p.write_text(text)
    return p


def contract(start, end, m3, reward, issuer, collateral=None, value=None):
    return {
        "start": start,
        "end": end,
        "collateral": reward if collateral is None else collateral,
        "m3": m3,
        "actual_value": reward if value is None else value,
        "reward": reward,
        "issuer": issuer,
    }


def write_contracts(tmp_path, contracts):
    p = tmp_path / "contracts.jsonl"
    p.write_text("".join(json.dumps(c) + "\n" for c in contracts))
    return p


def run_contracts(start, contracts, config, sde, target_iph=None, max_time=None):
    args = ["contracts", start, contracts, "--config", config, "--sde", sde]
    if target_iph is not None:
        args += ["--target-iph", target_iph]
    if max_time is not None:
        args += ["--max-time", max_time]
    return output_lines(run_hauling(args))


HOME = "Home I - Depot"
AWAY = "Away I - Market"
WEST = "West I - Outpost"
EAST = "East I - Outpost"


def _pair_sde(b):
    b.system("Home", 0.9).system("Away", 0.8)
    b.connect("Home", "Away", (1, 0, 0), (0, 0, 0))
    b.station("Home", HOME, (0, 0, 0))
    b.station("Away", AWAY, (1, 0, 0))
    return b.write()


def _line_sde(b):
    """West - Home - East, one jump each side."""
    b.system("West", 0.9).system("Home", 0.9).system("East", 0.9)
    b.connect("West", "Home", (0, 0, 0), (0, 0, 0))
    b.connect("Home", "East", (0, 0, 0), (0, 0, 0))
    b.station("West", WEST, (0, 0, 0))
    b.station("Home", HOME, (0, 0, 0))
    b.station("East", EAST, (0, 0, 0))
    return b.write()


def stats(lines):
    out = {}
    for l in lines:
        for key in ("NUM CONTRACTS", "PROFIT", "ISK/M3", "ISK/Jump", "ISK/Hour", "MOVED"):
            if l.startswith(key + ": "):
                out[key] = l[len(key) + 2:]
    return out


# --------------------------------------------------------------------------
# Full output for a single contract
# --------------------------------------------------------------------------

def test_single_contract_full_output(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 10000, 2_250_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert lines[:-7] == [
        "SHIP: Hauler",
        f"START: {HOME}",
        "LOAD Alice (id=1): 2.25M ISK | 10,000.00 m3",
        "UNDOCK",
        "GO: Home (0.9) -> Away (0.8)",
        f"DOCK: {AWAY}",
        "UNLOAD Alice (id=1): 1 Jumps | 10,000.00 m3",
        "UNDOCK",
        "GO: Away (0.8) -> Home (0.9)",
        f"DOCK: {HOME}",
    ]
    assert re.fullmatch(r"DONE: \d\d:\d\d", lines[-7])
    assert lines[-6:-1] == [
        "MOVED: 10,000.00 m3",
        "NUM CONTRACTS: 1",
        "PROFIT: 2.25M",
        "ISK/M3: 225.00",
        "ISK/Jump: 1.12M",
    ]
    assert re.fullmatch(r"ISK/Hour: \d+\.\d\dM", lines[-1])


def test_single_contract_summary_lines(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 10000, 2_250_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    done = next(l for l in lines if l.startswith("DONE: "))
    i = lines.index(done)
    keys = [l.split(":")[0] for l in lines[i:]]
    assert keys == ["DONE", "MOVED", "NUM CONTRACTS", "PROFIT", "ISK/M3", "ISK/Jump", "ISK/Hour"]
    s = stats(lines)
    assert s["NUM CONTRACTS"] == "1"
    assert s["PROFIT"] == "2.25M"
    assert s["ISK/M3"] == "225.00"
    # 2 jumps including the return home: 2.25M / 2 = 1.125 -> bankers rounding 1.12
    assert s["ISK/Jump"] == "1.12M"
    m = re.fullmatch(r"(\d+\.\d\d)M", s["ISK/Hour"])
    assert m, s["ISK/Hour"]
    hh, mm = map(int, done[len("DONE: "):].split(":"))
    minutes = hh * 60 + mm
    # The exact time is at most the rounded-up DONE time.
    assert float(m.group(1)) >= 2.25 * 60 / minutes - 0.01


def test_bankers_rounding_of_profit(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 1000, 1_125_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert "LOAD Alice (id=1): 1.12M ISK | 1,000.00 m3" in lines
    assert stats(lines)["PROFIT"] == "1.12M"


def test_contract_ending_at_base(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [contract(AWAY, HOME, 500, 4_000_000, "Bob")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert lines[0] == "SHIP: Hauler"
    assert lines[1] == f"START: {HOME}"
    assert "LOAD Bob (id=1): 4.00M ISK | 500.00 m3" in lines
    assert "UNLOAD Bob (id=1): 1 Jumps | 500.00 m3" in lines
    load = lines.index("LOAD Bob (id=1): 4.00M ISK | 500.00 m3")
    unload = lines.index("UNLOAD Bob (id=1): 1 Jumps | 500.00 m3")
    assert lines[load - 1] == f"DOCK: {AWAY}"
    assert lines[unload - 1] == f"DOCK: {HOME}"
    assert load < unload
    s = stats(lines)
    assert s["NUM CONTRACTS"] == "1"
    assert s["PROFIT"] == "4.00M"
    assert s["MOVED"] == "500.00 m3"
    assert s["ISK/Jump"] == "2.00M"


# --------------------------------------------------------------------------
# Multiple contracts, ids and ordering
# --------------------------------------------------------------------------

def test_all_contracts_taken_without_max_time(sde_builder, tmp_path):
    sde = _line_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [
        contract(HOME, WEST, 100, 5_000_000, "Wendy"),
        contract(HOME, EAST, 200, 3_000_000, "Eric"),
    ])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert "LOAD Wendy (id=1): 5.00M ISK | 100.00 m3" in lines
    assert "LOAD Eric (id=2): 3.00M ISK | 200.00 m3" in lines
    assert any(l.startswith("UNLOAD Wendy (id=1): ") and l.endswith(" | 100.00 m3")
               for l in lines)
    assert any(l.startswith("UNLOAD Eric (id=2): ") and l.endswith(" | 200.00 m3")
               for l in lines)
    s = stats(lines)
    assert s["NUM CONTRACTS"] == "2"
    assert s["PROFIT"] == "8.00M"
    assert s["MOVED"] == "300.00 m3"
    # Route ends back at base.
    assert lines[lines.index(next(l for l in lines if l.startswith("DONE"))) - 1] == f"DOCK: {HOME}"


def test_max_time_limits_to_most_profitable_contract(sde_builder, tmp_path):
    sde = _line_sde(sde_builder)
    # Each jump takes 10 minutes; doing both contracts needs > 20 minutes.
    cfg = write_config(tmp_path, [ship_yaml("Hauler")], gate=600)
    cons = write_contracts(tmp_path, [
        contract(HOME, EAST, 200, 3_000_000, "Eric"),
        contract(HOME, WEST, 100, 5_000_000, "Wendy"),
    ])
    lines = run_contracts(HOME, cons, cfg, sde, max_time=15)
    loads = [l for l in lines if l.startswith("LOAD")]
    assert loads == ["LOAD Wendy (id=2): 5.00M ISK | 100.00 m3"]
    s = stats(lines)
    assert s["NUM CONTRACTS"] == "1"
    assert s["PROFIT"] == "5.00M"


def test_contract_ids_follow_file_index(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler", cargo=1000)])
    cons = write_contracts(tmp_path, [
        contract(HOME, AWAY, 5000, 9_000_000, "TooBig"),  # never fits
        contract(HOME, AWAY, 300, 1_000_000, "Carol"),
    ])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert [l for l in lines if l.startswith("LOAD")] == [
        "LOAD Carol (id=2): 1.00M ISK | 300.00 m3"]
    assert "UNLOAD Carol (id=2): 1 Jumps | 300.00 m3" in lines
    assert not any("TooBig" in l for l in lines)


def test_equal_contracts_tiebreak_by_issuer(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [
        contract(HOME, AWAY, 100, 2_000_000, "Zed"),
        contract(HOME, AWAY, 100, 2_000_000, "Amy"),
    ])
    lines = run_contracts(HOME, cons, cfg, sde)
    loads = [l for l in lines if l.startswith("LOAD")]
    assert loads == [
        "LOAD Amy (id=2): 2.00M ISK | 100.00 m3",
        "LOAD Zed (id=1): 2.00M ISK | 100.00 m3",
    ]
    assert stats(lines)["NUM CONTRACTS"] == "2"


def test_contracts_cannot_be_split_capacity(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler", cargo=1000)])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 1500, 9_000_000, "Big")])
    proc = run_hauling(["contracts", HOME, cons, "--config", cfg, "--sde", sde])
    assert output_lines(proc) == ["No Good Contracts"]


# --------------------------------------------------------------------------
# Filters: min_isk_per_jump / max_isk_per_ehp
# --------------------------------------------------------------------------

def test_min_isk_per_jump_rejects_contract(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")], extra="min_isk_per_jump: 2000000\n")
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    assert run_contracts(HOME, cons, cfg, sde) == ["No Good Contracts"]


def test_min_isk_per_jump_accepts_contract(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")], extra="min_isk_per_jump: 400000\n")
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert stats(lines)["NUM CONTRACTS"] == "1"


def test_min_isk_per_jump_filters_only_bad_contract(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")], extra="min_isk_per_jump: 3000000\n")
    cons = write_contracts(tmp_path, [
        contract(HOME, AWAY, 100, 100_000, "Cheap"),
        contract(HOME, AWAY, 100, 10_000_000, "Rich"),
    ])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert [l for l in lines if l.startswith("LOAD")] == [
        "LOAD Rich (id=2): 10.00M ISK | 100.00 m3"]
    assert stats(lines)["NUM CONTRACTS"] == "1"


def test_max_isk_per_ehp_rejects_with_default_dst_ehp(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    # Default DST EHP 60K * 10 isk/ehp = 600K max value.
    cfg = write_config(tmp_path, [ship_yaml("Hauler")], extra="max_isk_per_ehp: 10\n")
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    assert run_contracts(HOME, cons, cfg, sde) == ["No Good Contracts"]


def test_max_isk_per_ehp_accepts_with_explicit_ehp(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler", ehp=200000)],
                       extra="max_isk_per_ehp: 10\n")
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert lines[0] == "SHIP: Hauler"
    assert stats(lines)["NUM CONTRACTS"] == "1"


def test_max_isk_per_ehp_freighter_default_ehp(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    # Default freighter EHP 300K * 10 = 3M max value: 2M ok.
    cfg = write_config(tmp_path, [ship_yaml("Box", type_="Freighter")],
                       extra="max_isk_per_ehp: 10\n")
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 2_000_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert lines[0] == "SHIP: Box"
    assert stats(lines)["NUM CONTRACTS"] == "1"


def test_max_isk_per_ehp_ignored_for_blockade_runner(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Runner", type_="Blockade Runner", cargo=5000)],
                       extra="max_isk_per_ehp: 1\n")
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 50_000_000, "Alice")])
    lines = run_contracts(HOME, cons, cfg, sde)
    assert lines[0] == "SHIP: Runner"
    assert stats(lines)["NUM CONTRACTS"] == "1"


# --------------------------------------------------------------------------
# Ship selection
# --------------------------------------------------------------------------

def test_fastest_ship_selected(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [
        ship_yaml("Aardvark", align=30, ehp=900000),
        ship_yaml("Zippy", align=2),
    ])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    assert run_contracts(HOME, cons, cfg, sde)[0] == "SHIP: Zippy"


def test_equal_ships_tiebreak_by_ehp(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [
        ship_yaml("Alpha", ehp=50000),
        ship_yaml("Bravo", ehp=90000),
    ])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    assert run_contracts(HOME, cons, cfg, sde)[0] == "SHIP: Bravo"


def test_equal_ships_tiebreak_by_name(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [
        ship_yaml("Mule", ehp=80000),
        ship_yaml("Camel", ehp=80000),
    ])
    cons = write_contracts(tmp_path, [contract(HOME, AWAY, 100, 1_000_000, "Alice")])
    assert run_contracts(HOME, cons, cfg, sde)[0] == "SHIP: Camel"


# --------------------------------------------------------------------------
# No good contracts
# --------------------------------------------------------------------------

def test_empty_contracts_file(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    cons = write_contracts(tmp_path, [])
    assert run_contracts(HOME, cons, cfg, sde) == ["No Good Contracts"]


# --------------------------------------------------------------------------
# plan subcommand
# --------------------------------------------------------------------------

def test_plan_subcommand_with_config_and_ship(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, [ship_yaml("Hauler")])
    proc = run_hauling(["plan", HOME, AWAY, "--config", cfg, "--ship", "Hauler", "--sde", sde])
    lines = output_lines(proc)
    assert lines[0] == f"START: {HOME}"
    assert "GO: Home (0.9) -> Away (0.8)" in lines
    assert not any(l.startswith("SHIP") for l in lines)
