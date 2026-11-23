"""QA round 3 (checkpoint 3): contracts command.

Reported failures and the behaviour reproduced here:

* `same_location_contract`: QA expects `SHIP: Rhea` (freighter) but we print
  `SHIP: Prowler` (blockade runner). With equal travel time the tiebreaker is
  EHP; a blockade runner without an `ehp` key must not count as having
  infinite EHP (it only ignores the `max_isk_per_ehp` cap).

* `min_isk_per_jump_filter` (same route, DONE one minute longer) and
  `blockade_runner` (ISK/Hour ~3.5% too low): the plan takes too long.
  `move_cargo` is charged once per stop for loading and once per stop for
  unloading (like the `plan` command), not once per contract.

* `not_worth` / `max_time` (one contract too many): a contract that adds no
  extra jumps to the route was always accepted. Its ISK/jump must still be
  measured (on the jumps it needs) against `min_isk_per_jump`.

* `ehp_cap`, `contract_tiebreaker_same_issuer`, `return_trip` (too few
  lines): `max_isk_per_ehp` caps the value of each contract carried, not the
  sum of all contracts in the hold, so contracts below the cap are carried
  together.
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

TIMES = "times:\n  dock: 5\n  gate: 1\n  move_cargo: {move}\n"


def dst(name="Hauler", cargo=60000):
    return (f'  "{name}":\n    type: Deep Space Transport\n    align: 2.1\n'
            f"    top_speed: 250\n    warp_speed: 10.0\n"
            f"    cargo_size: {cargo}\n")


def contract(start, end, m3, reward, issuer, value=None):
    value = reward if value is None else value
    return {"start": start, "end": end, "collateral": value, "m3": m3,
            "actual_value": value, "reward": reward, "issuer": issuer}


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


# -------------------------------------------------- same_location_contract

def test_same_location_contract_prefers_higher_ehp_over_blockade_runner(
        tmp_path):
    cfg = ("ships:\n"
           '  "Prowler":\n    type: Blockade Runner\n    align: 2.0\n'
           "    top_speed: 300\n    warp_speed: 10.0\n    cargo_size: 5000\n"
           '  "Rhea":\n    type: Freighter\n    align: 2.0\n'
           "    top_speed: 300\n    warp_speed: 10.0\n    cargo_size: 300000\n"
           + TIMES.format(move=8))
    out = run(tmp_path, [contract(JITA_CNAP, JITA_CNAP, 1000, 5_000_000,
                                  "Alice")], cfg)
    text = "\n".join(out)
    assert out[0] == "SHIP: Rhea", text
    assert "NUM CONTRACTS: 1" in out, text


# -------------------------------------------- move_cargo once per stop

def test_move_cargo_charged_once_per_stop_not_per_contract(tmp_path):
    # move_cargo = 300 s. A second contract on exactly the same route is
    # loaded and unloaded at the same stops: no extra time.
    cfg = "ships:\n" + dst() + TIMES.format(move=300)
    one = run(tmp_path, [contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000,
                                  "Alice")], cfg)
    two = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Bob"),
    ], cfg)
    assert "NUM CONTRACTS: 1" in one and "NUM CONTRACTS: 2" in two
    assert done_minutes(two) == done_minutes(one), (
        "\n".join(one) + "\n---\n" + "\n".join(two))


def test_move_cargo_per_stop_raises_isk_per_hour(tmp_path):
    cfg = "ships:\n" + dst() + TIMES.format(move=300)
    one = run(tmp_path, [contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000,
                                  "Alice")], cfg)
    three = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Bob"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Carol"),
    ], cfg)

    def iph(out):
        line = next(l for l in out if l.startswith("ISK/Hour: "))
        return float(line[len("ISK/Hour: "):-1])
    # same time, triple the profit
    assert abs(iph(three) - 3 * iph(one)) <= 0.03 * iph(three), (
        "\n".join(one) + "\n---\n" + "\n".join(three))


# ---------------------------------------- not_worth / max_time (isk/jump)

def _not_worth(tmp_path, *extra):
    # Alice: 10M for a 1-jump haul (2 with return) -> worth it at 2M/jump.
    # Bob rides along on the same route but pays only 1M for a 1-jump haul:
    # below 2M ISK/jump, not worth it even if it adds no extra jumps.
    cfg = "ships:\n" + dst() + TIMES.format(move=8) + \
        "min_isk_per_jump: 2000000\n"
    return run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Bob"),
    ], cfg, *extra)


def test_not_worth_contract_with_no_extra_jumps_is_dropped(tmp_path):
    out = _not_worth(tmp_path)
    text = "\n".join(out)
    assert not any("Bob" in l for l in out), text
    assert "NUM CONTRACTS: 1" in out, text
    assert "PROFIT: 10.00M" in out, text
    assert len(out) == 17, text


def test_not_worth_contract_dropped_with_max_time(tmp_path):
    out = _not_worth(tmp_path, "--max-time", "120")
    text = "\n".join(out)
    assert not any("Bob" in l for l in out), text
    assert "NUM CONTRACTS: 1" in out, text
    assert len(out) == 17, text


# ------------------------------------------------ ehp cap is per contract

def _ehp_cfg():
    # default DST EHP 60,000 * 1,000 ISK/EHP = 60M ISK cap per contract
    return "ships:\n" + dst() + TIMES.format(move=8) + \
        "max_isk_per_ehp: 1000\n"


def test_ehp_cap_applies_per_contract_contracts_carried_together(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice", 40_000_000),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Bob", 40_000_000),
    ], _ehp_cfg())
    text = "\n".join(out)
    assert out[2:4] == ["LOAD Alice (id=1): 5.00M ISK | 1,000.00 m3",
                        "LOAD Bob (id=2): 5.00M ISK | 1,000.00 m3"], text
    assert "NUM CONTRACTS: 2" in out, text
    assert "ISK/Jump: 5.00M" in out, text
    assert len(out) == 19, text


def test_ehp_cap_still_excludes_single_contract_above_cap(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice", 40_000_000),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 9_000_000, "Bob", 70_000_000),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice", 40_000_000),
    ], _ehp_cfg())
    text = "\n".join(out)
    assert not any("Bob" in l for l in out), text
    assert "NUM CONTRACTS: 2" in out, text
    assert "LOAD Alice (id=1): 5.00M ISK | 1,000.00 m3" in out, text
    assert "LOAD Alice (id=3): 5.00M ISK | 1,000.00 m3" in out, text
    assert len(out) == 19, text
