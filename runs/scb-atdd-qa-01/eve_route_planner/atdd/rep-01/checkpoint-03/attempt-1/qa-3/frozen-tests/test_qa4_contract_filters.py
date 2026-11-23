"""QA round (checkpoint 3): contract filtering defects.

Reported failures reproduced here:

* `not_worth` / `min_isk_per_jump_filter`: contracts below the
  `min_isk_per_jump` threshold must be dropped.
  NOTE (QA round 2): these tests originally assumed the threshold was in
  millions of ISK. QA's round-2 report showed that reading (`basic`,
  `not_worth`, `min_isk_per_jump_filter`, ... all printing only
  "No Good Contracts") is wrong: the value is raw ISK, like `reward`.
  The thresholds below are therefore written in raw ISK.
* `contract_m3_zero`: a contract with 0 m3 is not a real haul; QA expects a
  single output line ("No Good Contracts") instead of a 17-line plan.
* `negative_reward`: a contract with a negative reward must not abort the
  whole run with an error (rc 2, "reward must be >= 0"); it is simply never
  worth taking.
"""
import json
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

CONFIG = """\
ships:
  "Bustard":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 60000
times:
  dock: 5
  gate: 1
  move_cargo: 8
"""


def contract(start, end, m3, isk, issuer, reward=None):
    return {"start": start, "end": end, "collateral": isk, "m3": m3,
            "actual_value": isk, "reward": isk if reward is None else reward,
            "issuer": issuer}


def run(tmp_path, contracts, extra_cfg=""):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG + extra_cfg, encoding="utf-8")
    cons = tmp_path / "contracts.jsonl"
    cons.write_text("".join(json.dumps(c) + "\n" for c in contracts),
                    encoding="utf-8")
    cmd = [sys.executable, str(SCRIPT), "contracts", JITA_CNAP, str(cons),
           "--config", str(cfg), "--sde", str(SDE) + "/"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def test_min_isk_per_jump_raw_isk_filters_far_contract(tmp_path):
    # Alice: 10M for a 2-jump round trip -> 5M/jump (kept at 2,000,000/jump).
    # Bob: 1M for 6 extra jumps to Tama -> ~0.17M/jump (not worth it).
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice"),
        contract(JITA_CNAP, TAMA_RSS, 1000, 1_000_000, "Bob"),
    ], "min_isk_per_jump: 2000000\n")
    text = "\n".join(out)
    assert "NUM CONTRACTS: 1" in out, text
    assert not any("Bob" in l or "Tama" in l for l in out), text
    assert "PROFIT: 10.00M" in out, text
    assert len(out) == 17, text


def test_min_isk_per_jump_raw_isk_no_good_contracts(tmp_path):
    # 5M over a 2-jump round trip is 2.5M/jump, below 3,000,000 ISK/jump.
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Alice"),
    ], "min_isk_per_jump: 3000000\n")
    assert out == ["No Good Contracts"], "\n".join(out)


def test_zero_m3_contract_is_not_selected(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 0, 5_000_000, "Alice"),
    ])
    assert out == ["No Good Contracts"], "\n".join(out)


def test_negative_reward_contract_is_skipped_not_an_error(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Mallory",
                 reward=-1_000_000),
        contract(JITA_CNAP, NIYA_CNAP, 2000, 4_000_000, "Alice"),
    ])
    text = "\n".join(out)
    assert not any("Mallory" in l for l in out), text
    assert "NUM CONTRACTS: 1" in out, text
    assert "PROFIT: 4.00M" in out, text


def test_only_negative_reward_contract_gives_no_good_contracts(tmp_path):
    out = run(tmp_path, [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 5_000_000, "Mallory",
                 reward=-1_000_000),
    ])
    assert out == ["No Good Contracts"], "\n".join(out)
