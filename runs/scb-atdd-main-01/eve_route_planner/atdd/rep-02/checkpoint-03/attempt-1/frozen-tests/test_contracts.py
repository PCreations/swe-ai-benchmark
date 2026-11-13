"""Acceptance tests for the contracts command:

    python hauling.py contracts <start> <contracts.jsonl> --config C --sde DIR
        [--target-iph F] [--max-time MIN]

All scenarios use the synthetic chain world Origa - Pell - Quen - Rist (all
high-sec, one station each). With align=3, top_speed=200, warp_speed=3,
dock=10, gate=5 the relevant segment times are:

    Origa (system) -> Pell station   49.1 s  (1 jump)
    Pell station   -> Quen station   96.9 s  (1 jump)
    Quen station   -> Origa (system) 91.6 s  (2 jumps)
    Pell station   -> Rist station  139.1 s  (2 jumps)
    Rist station   -> Origa (system)133.8 s  (3 jumps)
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import HAULING, ROOT, output_lines
from worlds import chain_world

P = "Pell II - Trade Post"
Q = "Quen III - Storage"
R = "Rist IV - Depot"

STD = dict(align=3, top_speed=200, warp_speed=3.0)
BR = dict(STD, type="Blockade Runner", cargo_size=20000)

ISK_HOUR_RE = re.compile(r"^ISK/Hour: \d[\d,]*\.\d\dM$")


@pytest.fixture
def sde(tmp_path):
    return chain_world(tmp_path / "sde")


def write_config(path, ships, dock=10, gate=5, move_cargo=15,
                 min_isk_per_jump=None, max_isk_per_ehp=None):
    lines = ["ships:"]
    for name, s in ships.items():
        lines.append(f'  "{name}":')
        for key in ("type", "align", "top_speed", "warp_speed", "cargo_size", "ehp"):
            if key in s:
                lines.append(f"    {key}: {s[key]}")
    lines += ["times:", f"  dock: {dock}", f"  gate: {gate}", f"  move_cargo: {move_cargo}"]
    if min_isk_per_jump is not None:
        lines.append(f"min_isk_per_jump: {min_isk_per_jump}")
    if max_isk_per_ehp is not None:
        lines.append(f"max_isk_per_ehp: {max_isk_per_ehp}")
    Path(path).write_text("\n".join(lines) + "\n")
    return Path(path)


def contract(start, end, m3, reward, issuer, collateral=None, actual_value=None):
    return {
        "start": start, "end": end,
        "collateral": reward if collateral is None else collateral,
        "m3": m3,
        "actual_value": reward if actual_value is None else actual_value,
        "reward": reward, "issuer": issuer,
    }


def write_contracts(path, contracts):
    Path(path).write_text("".join(json.dumps(c) + "\n" for c in contracts))
    return Path(path)


def run_contracts(start, contracts, config, sde, max_time=None, target_iph=None,
                  timeout=55):
    cmd = [sys.executable, str(HAULING), "contracts", start, str(contracts),
           "--config", str(config), "--sde", str(sde)]
    if target_iph is not None:
        cmd += ["--target-iph", str(target_iph)]
    if max_time is not None:
        cmd += ["--max-time", str(max_time)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)


def load_lines(lines):
    return [ln for ln in lines if ln.startswith("LOAD ")]


# ---------------------------------------------------------------------------
# Full output format
# ---------------------------------------------------------------------------

def test_single_contract_full_output(sde, tmp_path):
    # 49.1 + 96.9 + 91.6 + 2 * 15 = ~267.6 s -> 00:05; 4 jumps incl. return.
    # Reward 2.625M rounds (bankers) to 2.62M; ISK/M3 = 2,625,000 / 10,000.
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, Q, 10000, 2625000, "Zed Corp")])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert lines[:-1] == [
        "SHIP: Hauler",
        "START: Origa",
        "GO: Origa (0.9) -> Pell (0.8)",
        f"DOCK: {P}",
        "LOAD Zed Corp (id=1): 2.62M ISK | 10,000.00 m3",
        "UNDOCK",
        "GO: Pell (0.8) -> Quen (0.7)",
        f"DOCK: {Q}",
        "UNLOAD Zed Corp (id=1): 1 Jumps | 10,000.00 m3",
        "UNDOCK",
        "GO: Quen (0.7) -> Pell (0.8) -> Origa (0.9)",
        "DONE: 00:05",
        "MOVED: 10,000.00 m3",
        "NUM CONTRACTS: 1",
        "PROFIT: 2.62M",
        "ISK/M3: 262.50",
        "ISK/Jump: 0.66M",
    ]
    assert ISK_HOUR_RE.match(lines[-1]), lines[-1]


def test_unload_reports_jumps_while_holding(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, R, 500, 4000000, "Acme")])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert lines[0] == "SHIP: Hauler"
    assert "LOAD Acme (id=1): 4.00M ISK | 500.00 m3" in lines
    assert "UNLOAD Acme (id=1): 2 Jumps | 500.00 m3" in lines
    assert "GO: Pell (0.8) -> Quen (0.7) -> Rist (0.6)" in lines
    assert "NUM CONTRACTS: 1" in lines
    assert "PROFIT: 4.00M" in lines
    # 1 + 2 + 3 jumps including the return to Origa.
    assert "ISK/Jump: 0.67M" in lines


def test_multiple_contracts_are_all_taken_without_max_time(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 1000, 3000000, "Alpha"),
        contract(P, R, 2000, 5000000, "Beta"),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert "LOAD Alpha (id=1): 3.00M ISK | 1,000.00 m3" in lines
    assert "LOAD Beta (id=2): 5.00M ISK | 2,000.00 m3" in lines
    assert "UNLOAD Alpha (id=1): 1 Jumps | 1,000.00 m3" in lines
    assert "UNLOAD Beta (id=2): 2 Jumps | 2,000.00 m3" in lines
    assert "MOVED: 3,000.00 m3" in lines
    assert "NUM CONTRACTS: 2" in lines
    assert "PROFIT: 8.00M" in lines
    assert "ISK/M3: 2666.67" in lines or "ISK/M3: 2,666.67" in lines


def test_equal_contracts_tiebreak_by_issuer_name(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 1000, 3000000, "Bob"),
        contract(P, Q, 1000, 3000000, "Alice"),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert load_lines(lines) == [
        "LOAD Alice (id=2): 3.00M ISK | 1,000.00 m3",
        "LOAD Bob (id=1): 3.00M ISK | 1,000.00 m3",
    ]
    assert "NUM CONTRACTS: 2" in lines


def test_contract_ending_at_base_is_allowed(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, "Origa I - Home Station", 100, 1000000, "Homer")])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert "LOAD Homer (id=1): 1.00M ISK | 100.00 m3" in lines
    assert "UNLOAD Homer (id=1): 1 Jumps | 100.00 m3" in lines
    assert "NUM CONTRACTS: 1" in lines


# ---------------------------------------------------------------------------
# Constraints / filtering
# ---------------------------------------------------------------------------

def test_no_good_contracts_when_too_big_for_cargo(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": dict(BR, cargo_size=500)})
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, Q, 1000, 3000000, "Big")])
    res = run_contracts("Origa", cons, cfg, sde)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "No Good Contracts"


def test_contract_ids_follow_file_index(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": dict(BR, cargo_size=5000)})
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 9000, 3000000, "Huge"),
        contract(P, Q, 1000, 3000000, "Small"),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert load_lines(lines) == ["LOAD Small (id=2): 3.00M ISK | 1,000.00 m3"]
    assert "NUM CONTRACTS: 1" in lines


def test_contracts_cannot_be_split(sde, tmp_path):
    # 3,000 + 3,000 m3 with 5,000 m3 hold: both may be taken but never partially.
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": dict(BR, cargo_size=5000)})
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 3000, 3000000, "One"),
        contract(P, Q, 3000, 3000000, "Two"),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    for ln in lines:
        if ln.startswith(("LOAD ", "UNLOAD ")):
            assert ln.endswith("| 3,000.00 m3"), ln


def test_min_isk_per_jump_filters_contracts(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR}, min_isk_per_jump=100000000)
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, Q, 1000, 1000000, "Cheap")])
    res = run_contracts("Origa", cons, cfg, sde)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "No Good Contracts"


def test_min_isk_per_jump_keeps_good_contracts(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR}, min_isk_per_jump=100000)
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 1000, 50000000, "Rich"),
        contract(P, Q, 1000, 10, "Cheap"),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert load_lines(lines) == ["LOAD Rich (id=1): 50.00M ISK | 1,000.00 m3"]
    assert "NUM CONTRACTS: 1" in lines


def test_max_isk_per_ehp_rejects_valuable_cargo(sde, tmp_path):
    # DST default EHP 60,000 * 1,000 ISK/EHP = 60M max value; cargo is worth 1B.
    dst = dict(STD, type="Deep Space Transport", cargo_size=20000)
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": dst}, max_isk_per_ehp=1000)
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 1000, 5000000, "Gold", collateral=1000000000,
                 actual_value=1000000000),
    ])
    res = run_contracts("Origa", cons, cfg, sde)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "No Good Contracts"


def test_max_isk_per_ehp_uses_configured_ehp(sde, tmp_path):
    dst = dict(STD, type="Deep Space Transport", cargo_size=20000, ehp=2000000)
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": dst}, max_isk_per_ehp=1000)
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 1000, 5000000, "Gold", collateral=1000000000,
                 actual_value=1000000000),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert "LOAD Gold (id=1): 5.00M ISK | 1,000.00 m3" in lines


def test_max_isk_per_ehp_does_not_apply_to_blockade_runner(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": dict(BR, ehp=1)},
                       max_isk_per_ehp=1)
    cons = write_contracts(tmp_path / "c.jsonl", [
        contract(P, Q, 1000, 5000000, "Gold", collateral=1000000000,
                 actual_value=1000000000),
    ])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde))
    assert "LOAD Gold (id=1): 5.00M ISK | 1,000.00 m3" in lines
    assert "NUM CONTRACTS: 1" in lines


def test_max_time_too_short_gives_no_contracts(sde, tmp_path):
    # Delivering at Rist takes ~3.4 min before the return trip.
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, R, 500, 4000000, "Acme")])
    res = run_contracts("Origa", cons, cfg, sde, max_time=2)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "No Good Contracts"


def test_max_time_ignores_return_trip(sde, tmp_path):
    # Delivery done after ~3.6 min (< 4); return home pushes total to ~5.9 min.
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = write_contracts(tmp_path / "c.jsonl",
                           [contract(P, R, 500, 4000000, "Acme")])
    lines = output_lines(run_contracts("Origa", cons, cfg, sde, max_time=4))
    assert "UNLOAD Acme (id=1): 2 Jumps | 500.00 m3" in lines
    assert "NUM CONTRACTS: 1" in lines


def test_empty_contract_file(sde, tmp_path):
    cfg = write_config(tmp_path / "cfg.yaml", {"Hauler": BR})
    cons = tmp_path / "c.jsonl"
    cons.write_text("")
    res = run_contracts("Origa", cons, cfg, sde)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "No Good Contracts"


# ---------------------------------------------------------------------------
# Ship selection
# ---------------------------------------------------------------------------

def _one_contract(tmp_path):
    return write_contracts(tmp_path / "c.jsonl",
                           [contract(P, Q, 1000, 3000000, "Acme")])


def test_fastest_ship_is_selected(sde, tmp_path):
    ships = {
        "Slowpoke": dict(BR, warp_speed=3.0),
        "Zoomer": dict(BR, warp_speed=6.0),
    }
    cfg = write_config(tmp_path / "cfg.yaml", ships)
    lines = output_lines(run_contracts("Origa", _one_contract(tmp_path), cfg, sde))
    assert lines[0] == "SHIP: Zoomer"


def test_ship_too_small_is_not_selected(sde, tmp_path):
    ships = {
        "Tiny Fast": dict(BR, warp_speed=6.0, cargo_size=100),
        "Big Slow": dict(BR, warp_speed=3.0, cargo_size=5000),
    }
    cfg = write_config(tmp_path / "cfg.yaml", ships)
    lines = output_lines(run_contracts("Origa", _one_contract(tmp_path), cfg, sde))
    assert lines[0] == "SHIP: Big Slow"
    assert "NUM CONTRACTS: 1" in lines


def test_equal_ships_tiebreak_on_ehp(sde, tmp_path):
    ships = {
        "Alpha": dict(STD, type="Deep Space Transport", cargo_size=5000, ehp=50000),
        "Beta": dict(STD, type="Deep Space Transport", cargo_size=5000, ehp=90000),
    }
    cfg = write_config(tmp_path / "cfg.yaml", ships)
    lines = output_lines(run_contracts("Origa", _one_contract(tmp_path), cfg, sde))
    assert lines[0] == "SHIP: Beta"


def test_equal_ships_default_ehp_favours_freighter(sde, tmp_path):
    # Defaults: Deep Space Transport 60K, Freighter 300K; route is all high-sec.
    ships = {
        "Alpha": dict(STD, type="Deep Space Transport", cargo_size=5000),
        "Beta": dict(STD, type="Freighter", cargo_size=5000),
    }
    cfg = write_config(tmp_path / "cfg.yaml", ships)
    lines = output_lines(run_contracts("Origa", _one_contract(tmp_path), cfg, sde))
    assert lines[0] == "SHIP: Beta"


def test_equal_ships_tiebreak_on_name(sde, tmp_path):
    ships = {
        "Zulu": dict(STD, type="Deep Space Transport", cargo_size=5000, ehp=70000),
        "Echo": dict(STD, type="Deep Space Transport", cargo_size=5000, ehp=70000),
    }
    cfg = write_config(tmp_path / "cfg.yaml", ships)
    lines = output_lines(run_contracts("Origa", _one_contract(tmp_path), cfg, sde))
    assert lines[0] == "SHIP: Echo"
