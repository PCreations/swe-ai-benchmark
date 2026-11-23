"""QA round 2 (checkpoint 3): contracts command regressions.

* `basic`, `max_time`, `blockade_runner`, `contract_tiebreaker_same_issuer`,
  `ehp_cap`, `min_isk_per_jump_filter`, `not_worth`, `return_trip`: the
  program prints only "No Good Contracts" (1 line) where QA expects a full
  plan. The previous QA round changed `min_isk_per_jump` to be read in
  *millions* of ISK; QA's configs use raw ISK (like the contract file's
  `reward`), so every threshold became a million times too strict.
  `min_isk_per_jump` is a raw ISK amount per jump.

* `inline_stop`: DONE is one minute too short. A stop where contracts are
  both unloaded and loaded costs `move_cargo` twice (once for unloading,
  once for loading).
  CORRECTED (QA round 3): the original test required `move_cargo` for
  every LOAD/UNLOAD line. QA's round-3 `min_isk_per_jump_filter` (same
  route, DONE one minute too long) and `blockade_runner` (ISK/Hour too low)
  show that over-charges: cargo moves are charged once per stop per
  direction, not once per contract.

* `same_location_contract`: a contract that is picked up and delivered at
  the base station prints 11 lines; QA expects 13.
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


def config(move=8, ship_type="Deep Space Transport", cargo=60000):
    return (
        "ships:\n"
        '  "Hauler":\n'
        f"    type: {ship_type}\n"
        "    align: 2.1\n"
        "    top_speed: 250\n"
        "    warp_speed: 10.0\n"
        f"    cargo_size: {cargo}\n"
        "times:\n"
        "  dock: 5\n"
        "  gate: 1\n"
        f"  move_cargo: {move}\n"
    )


def contract(start, end, m3, isk, issuer):
    return {"start": start, "end": end, "collateral": isk, "m3": m3,
            "actual_value": isk, "reward": isk, "issuer": issuer}


def run(tmp_path, contracts, cfg_text, *extra):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(cfg_text, encoding="utf-8")
    cons = tmp_path / "contracts.jsonl"
    cons.write_text("".join(json.dumps(c) + "\n" for c in contracts),
                    encoding="utf-8")
    cmd = [sys.executable, str(SCRIPT), "contracts", JITA_CNAP, str(cons),
           "--config", str(cfg), "--sde", str(SDE) + "/", *extra]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def done_minutes(out):
    line = next(l for l in out if l.startswith("DONE: "))
    m = re.fullmatch(r"DONE: (\d+):(\d{2})", line)
    assert m, line
    return int(m.group(1)) * 60 + int(m.group(2))


# ------------------------------------------------ min_isk_per_jump is raw ISK

def test_min_isk_per_jump_raw_isk_keeps_worthwhile_contract(tmp_path):
    # Alice: 10M ISK over a 2-jump round trip = 5M ISK/jump >= 2M ISK/jump.
    # Bob: 1M ISK for >= 6 extra jumps to Tama, well below 2M ISK/jump.
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
        contract(JITA_CNAP, TAMA_RSS, 1000, 1_000_000, "Bob"),
    ], config() + "min_isk_per_jump: 2000000\n")
    text = "\n".join(out)
    assert out != ["No Good Contracts"], text
    assert out[0] == "SHIP: Hauler", text
    assert "LOAD Alice (id=1): 10.00M ISK | 1,000.00 m3" in out, text
    assert not any("Bob" in l or "Tama" in l for l in out), text
    assert "NUM CONTRACTS: 1" in out, text
    assert "PROFIT: 10.00M" in out, text
    assert "ISK/Jump: 5.00M" in out, text
    assert len(out) == 17, text


def test_min_isk_per_jump_raw_isk_small_threshold_keeps_all(tmp_path):
    # A threshold of 0.5 ISK/jump excludes nothing (return_trip pattern).
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
        contract(JITA_CNAP, TAMA_RSS, 1000, 200_000, "Bob"),
    ], config() + "min_isk_per_jump: 0.5\n")
    text = "\n".join(out)
    assert "NUM CONTRACTS: 2" in out, text
    assert "PROFIT: 10.20M" in out, text
    assert any(l.startswith("LOAD Bob (id=2)") for l in out), text


def test_min_isk_per_jump_raw_isk_with_max_time(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
    ], config() + "min_isk_per_jump: 1000000\n", "--max-time", "60")
    text = "\n".join(out)
    assert "NUM CONTRACTS: 1" in out, text
    assert len(out) == 17, text


def test_min_isk_per_jump_raw_isk_with_blockade_runner(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
    ], config(ship_type="Blockade Runner", cargo=5000)
       + "min_isk_per_jump: 1000000\nmax_isk_per_ehp: 1\n")
    text = "\n".join(out)
    assert out[0] == "SHIP: Hauler", text
    assert "NUM CONTRACTS: 1" in out, text
    assert len(out) == 17, text


# ------------------------------------------------ move_cargo per cargo action

def test_move_cargo_is_charged_for_unload_and_load_at_same_stop(tmp_path):
    # move_cargo = 300 s (5 min). Alice goes Jita -> Niyabainen, Bob goes
    # Niyabainen -> Jita: at Niyabainen we unload Alice and load Bob, which
    # costs two cargo moves there, i.e. 4 moves = 20 min for the whole run,
    # versus 2 moves = 10 min for Alice alone (same route).
    one = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
    ], config(move=300))
    two = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
        contract(NIYA_CNAP, JITA_CNAP, 1000, 5_000_000, "Bob"),
    ], config(move=300))
    assert "NUM CONTRACTS: 1" in one and "NUM CONTRACTS: 2" in two
    assert done_minutes(two) - done_minutes(one) == 10, (
        "\n".join(one) + "\n---\n" + "\n".join(two))


# ------------------------------------------------ same-location contract

def test_contract_picked_up_and_delivered_at_base(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, JITA_CNAP, 1000, 5_000_000, "Alice"),
    ], config())
    text = "\n".join(out)
    assert out[0] == "SHIP: Hauler", text
    assert out[1] == f"START: {JITA_CNAP}", text
    assert "LOAD Alice (id=1): 5.00M ISK | 1,000.00 m3" in out, text
    assert any(l.startswith("UNLOAD Alice (id=1): 0 Jumps") for l in out), text
    assert "NUM CONTRACTS: 1" in out, text
    assert "PROFIT: 5.00M" in out, text
    assert len(out) == 13, text
