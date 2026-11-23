"""Acceptance tests for the `contracts` command.

CLI under test:
    python hauling.py contracts <start> <contracts.jsonl> --config <yaml>
                      --sde <dir> [--target-iph <float>] [--max-time <int>]

Contract ISK amounts are raw ISK; output ISK amounts are printed in millions.
To stay independent of whether LOAD shows reward / collateral / value, the
tests use the same number for collateral, actual_value and reward.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "hauling.py"
SDE = HERE / "sde" if (HERE / "sde").is_dir() else ROOT / "sde"

TIMEOUT = 55

JITA_CNAP = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
NIYA_CNAP = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"

GO_JITA_NIYA = "GO: Jita (0.9) -> Niyabainen (1.0)"
GO_NIYA_JITA = "GO: Niyabainen (1.0) -> Jita (0.9)"

TIMES = """\
times:
  dock: 5
  gate: 1
  move_cargo: 8
"""


def ship(name, stype, cargo, warp=10.0, ehp=None, align=2.1):
    s = (f'  "{name}":\n'
         f"    type: {stype}\n"
         f"    align: {align}\n"
         f"    top_speed: 250\n"
         f"    warp_speed: {warp}\n"
         f"    cargo_size: {cargo}\n")
    if ehp is not None:
        s += f"    ehp: {ehp}\n"
    return s


def write_config(tmp_path, ships, extra=""):
    p = tmp_path / "config.yaml"
    p.write_text("ships:\n" + "".join(ships) + TIMES + extra, encoding="utf-8")
    return p


def contract(start, end, m3, isk, issuer):
    return {"start": start, "end": end, "collateral": isk, "m3": m3,
            "actual_value": isk, "reward": isk, "issuer": issuer}


def write_contracts(tmp_path, contracts):
    p = tmp_path / "contracts.jsonl"
    p.write_text("".join(json.dumps(c) + "\n" for c in contracts),
                 encoding="utf-8")
    return p


def run(start, contracts_path, config, *extra):
    cmd = [sys.executable, str(SCRIPT), "contracts", start, str(contracts_path),
           "--config", str(config), "--sde", str(SDE) + "/", *extra]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)


def lines(proc):
    assert proc.returncode == 0, proc.stderr
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


DEFAULT_SHIPS = [ship("Bustard", "Deep Space Transport", 60000)]


# ------------------------------------------------------------ full output

def test_single_contract_full_output(tmp_path):
    cfg = write_config(tmp_path, DEFAULT_SHIPS)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Bustard"
    assert out[1] == f"START: {JITA_CNAP}"
    assert out[2] == "LOAD Alice (id=1): 5.00M ISK | 1,000.00 m3"
    assert out[3:6] == ["UNDOCK", GO_JITA_NIYA, f"DOCK: {NIYA_CNAP}"]
    assert re.fullmatch(r"UNLOAD Alice \(id=1\): 1 Jumps? \| 1,000\.00 m3",
                        out[6]), out[6]
    assert out[7:10] == ["UNDOCK", GO_NIYA_JITA, f"DOCK: {JITA_CNAP}"]
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[10]), out[10]
    assert out[11] == "MOVED: 1,000.00 m3"
    assert out[12] == "NUM CONTRACTS: 1"
    assert out[13] == "PROFIT: 5.00M"
    assert out[14] == "ISK/M3: 5000.00" or out[14] == "ISK/M3: 5,000.00"
    # 1 jump out + 1 jump return
    assert out[15] == "ISK/Jump: 2.50M"
    assert re.fullmatch(r"ISK/Hour: [\d,]+\.\d{2}M", out[16]), out[16]
    assert len(out) == 17


def test_contract_ending_at_base(tmp_path):
    cfg = write_config(tmp_path, DEFAULT_SHIPS)
    cons = write_contracts(tmp_path, [
        contract(NIYA_CNAP, JITA_CNAP, 2000, 4_000_000, "Bob"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[:9] == [
        "SHIP: Bustard",
        f"START: {JITA_CNAP}",
        "UNDOCK",
        GO_JITA_NIYA,
        f"DOCK: {NIYA_CNAP}",
        "LOAD Bob (id=1): 4.00M ISK | 2,000.00 m3",
        "UNDOCK",
        GO_NIYA_JITA,
        f"DOCK: {JITA_CNAP}",
    ]
    assert re.fullmatch(r"UNLOAD Bob \(id=1\): 1 Jumps? \| 2,000\.00 m3",
                        out[9]), out[9]
    assert "MOVED: 2,000.00 m3" in out
    assert "NUM CONTRACTS: 1" in out
    assert "PROFIT: 4.00M" in out
    assert "ISK/M3: 2000.00" in out or "ISK/M3: 2,000.00" in out
    assert "ISK/Jump: 2.00M" in out


def test_bankers_rounding_of_isk(tmp_path):
    cfg = write_config(tmp_path, DEFAULT_SHIPS)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 125_000, "Carol"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert "PROFIT: 0.12M" in out
    assert "ISK/M3: 125.00" in out


def test_two_contracts_same_route(tmp_path):
    cfg = write_config(tmp_path, DEFAULT_SHIPS)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 3_000_000, "Zed"),
        contract(JITA_CNAP, NIYA_CNAP, 3000, 5_000_000, "Amy"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Bustard"
    loads = sorted(l for l in out if l.startswith("LOAD "))
    assert loads == [
        "LOAD Amy (id=2): 5.00M ISK | 3,000.00 m3",
        "LOAD Zed (id=1): 3.00M ISK | 1,000.00 m3",
    ]
    unloads = [l for l in out if l.startswith("UNLOAD ")]
    assert len(unloads) == 2
    assert not any("TRIP" in l for l in out)
    assert "MOVED: 4,000.00 m3" in out
    assert "NUM CONTRACTS: 2" in out
    assert "PROFIT: 8.00M" in out
    assert "ISK/M3: 2000.00" in out or "ISK/M3: 2,000.00" in out
    assert "ISK/Jump: 4.00M" in out


# ------------------------------------------------------------ filters

def test_no_good_contracts_due_to_min_isk_per_jump(tmp_path):
    cfg = write_config(tmp_path, DEFAULT_SHIPS, "min_isk_per_jump: 100000000\n")
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert "No Good Contracts" in out
    assert not any(l.startswith(("LOAD", "UNLOAD", "NUM CONTRACTS")) for l in out)


def test_min_isk_per_jump_filters_low_value_contract(tmp_path):
    # min_isk_per_jump is raw ISK per jump (QA round 2 showed the earlier
    # "millions" reading was wrong). See test_qa5_contract_units_and_actions.
    cfg = write_config(tmp_path, DEFAULT_SHIPS, "min_isk_per_jump: 2000000\n")
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
        contract(JITA_CNAP, TAMA_RSS, 1000, 1_000_000, "Bob"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert "NUM CONTRACTS: 1" in out
    assert [l for l in out if l.startswith("LOAD ")] == [
        "LOAD Alice (id=1): 10.00M ISK | 1,000.00 m3"]
    assert not any("Bob" in l for l in out)
    assert not any("Tama" in l for l in out)
    assert "PROFIT: 10.00M" in out


def test_max_isk_per_ehp_excludes_expensive_contract_for_dst(tmp_path):
    # default DST EHP 60K -> max carried value 6M at 100 isk/ehp
    cfg = write_config(tmp_path, DEFAULT_SHIPS, "max_isk_per_ehp: 100\n")
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 50_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert "No Good Contracts" in out
    assert not any(l.startswith("LOAD") for l in out)


def test_max_isk_per_ehp_uses_explicit_ehp(tmp_path):
    ships = [ship("Bustard", "Deep Space Transport", 60000, ehp=1_000_000)]
    cfg = write_config(tmp_path, ships, "max_isk_per_ehp: 100\n")
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 50_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert "NUM CONTRACTS: 1" in out
    assert "PROFIT: 50.00M" in out


def test_max_isk_per_ehp_ignored_for_blockade_runner(tmp_path):
    ships = [ship("Prowler", "Blockade Runner", 5000)]
    cfg = write_config(tmp_path, ships, "max_isk_per_ehp: 1\n")
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 50_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Prowler"
    assert "NUM CONTRACTS: 1" in out
    assert "LOAD Alice (id=1): 50.00M ISK | 1,000.00 m3" in out


# ------------------------------------------------------------ ship choice

def test_fastest_ship_chosen(tmp_path):
    ships = [ship("Slowboat", "Deep Space Transport", 60000, warp=1.5,
                  align=10),
             ship("Zippy", "Deep Space Transport", 60000, warp=10.0)]
    cfg = write_config(tmp_path, ships)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Zippy"


def test_equal_ships_tiebreak_by_name(tmp_path):
    ships = [ship("Bravo", "Deep Space Transport", 60000, ehp=60000),
             ship("Alpha", "Deep Space Transport", 60000, ehp=60000)]
    cfg = write_config(tmp_path, ships)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Alpha"


def test_equal_ships_tiebreak_by_higher_ehp(tmp_path):
    ships = [ship("Alpha", "Deep Space Transport", 60000, ehp=50000),
             ship("Bravo", "Deep Space Transport", 60000, ehp=90000)]
    cfg = write_config(tmp_path, ships)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Bravo"


def test_ship_too_small_for_contract_not_chosen(tmp_path):
    ships = [ship("Prowler", "Blockade Runner", 5000, warp=10.0),
             ship("Bustard", "Deep Space Transport", 60000, warp=3.0)]
    cfg = write_config(tmp_path, ships)
    cons = write_contracts(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 20000, 5_000_000, "Alice"),
    ])
    out = lines(run(JITA_CNAP, cons, cfg))
    assert out[0] == "SHIP: Bustard"
    assert "LOAD Alice (id=1): 5.00M ISK | 20,000.00 m3" in out
    assert "NUM CONTRACTS: 1" in out
