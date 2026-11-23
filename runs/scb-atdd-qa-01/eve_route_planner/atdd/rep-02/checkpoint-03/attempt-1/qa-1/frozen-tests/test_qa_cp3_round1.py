"""QA round 1 for the `contracts` checkpoint (plus checkpoint 2 regressions).

Each test reproduces one failing QA scenario through `python hauling.py`.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SDE = ROOT / "sde"
TIMEOUT = 55

JITA_CNAP = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
NIYA_CNAP = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
AMARR_EFA = "Amarr VIII (Oris) - Emperor Family Academy"
IKUCHI_M6 = "Ikuchi VI - Moon 6 - Ytiri Storage"
IKUCHI_M15 = "Ikuchi VI - Moon 15 - Ytiri Storage"
TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
NIYA_WAREHOUSE = "Niyabainen IX - Moon 9 - Caldari Constructions Warehouse"
TUNT_CNLS = "Tunttaras X - Moon 3 - Caldari Navy Logistic Support"
JITA_YTIRI = "Jita IV - Moon 6 - Ytiri Storage"
ANSILA_CFU = "Ansila V - Caldari Funds Unlimited Depository"


def times(move_cargo=5):
    return f"times:\n  dock: 5\n  gate: 1\n  move_cargo: {move_cargo}\n"


PROWLER = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
"""

DST_ONLY = """\
ships:
  "Boxy":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
"""


def contract(start, end, m3, reward, issuer, value=None):
    value = reward if value is None else value
    return {"start": start, "end": end, "collateral": value, "m3": m3,
            "actual_value": value, "reward": reward, "issuer": issuer}


def run_contracts(tmp_path, contracts, config, start=JITA_CNAP, extra=()):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(config)
    cf = tmp_path / "contracts.jsonl"
    cf.write_text("".join(json.dumps(c) + "\n" for c in contracts))
    cmd = [sys.executable, "hauling.py", "contracts", start, str(cf),
           "--config", str(cfg), "--sde", str(SDE) + "/", *extra]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          timeout=TIMEOUT, stdin=subprocess.DEVNULL)


def lines(proc):
    assert proc.returncode == 0, (
        f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
    return [l.rstrip() for l in proc.stdout.strip().splitlines() if l.strip()]


def metric(out, key):
    for l in out:
        if l.startswith(key + ": "):
            return l[len(key) + 2:]
    raise AssertionError(f"no {key} in\n" + "\n".join(out))


def done_minutes(out):
    hh, mm = metric(out, "DONE").split(":")
    return int(hh) * 60 + int(mm)


# ------------------------------------------------------------ negative_reward

def test_negative_reward_contract_is_not_an_error(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice"),
          contract(JITA_CNAP, NIYA_CNAP, 100, -500_000, "Neg", value=1)]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    text = "\n".join(out)
    assert "LOAD Alice (id=1): 1.00M ISK | 100.00 m3" in out, text
    # A contract that loses money never improves profit.
    assert not any("Neg" in l for l in out), text
    assert metric(out, "PROFIT") == "1.00M"


# ----------------------------------------------------- same_location_contract

def test_same_location_contract_is_taken(tmp_path):
    cs = [contract(JITA_CNAP, JITA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    text = "\n".join(out)
    assert out[0] == "SHIP: Prowler", text
    assert "LOAD Alice (id=1): 1.00M ISK | 100.00 m3" in out, text
    assert "UNLOAD Alice (id=1): 0 Jumps | 100.00 m3" in out, text
    assert metric(out, "NUM CONTRACTS") == "1"


# ------------------- min_isk_per_jump / target_iph / contract_m3_zero scenarios
# A contract's isk/jump counts the jumps it adds to the hauling route; the
# trip back to base is not part of it (only the reported ISK/Jump includes it).

MIN_IPJ = "min_isk_per_jump: 750000\n"


def test_min_isk_per_jump_ignores_return_trip(tmp_path):
    # Jita -> Niyabainen is 1 jump: 1M ISK / 1 jump >= 0.75M.
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))
    assert metric(out, "NUM CONTRACTS") == "1", "\n".join(out)
    assert metric(out, "ISK/Jump") == "0.50M"  # reported value includes return


def test_min_isk_per_jump_with_target_iph(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ,
                              extra=["--target-iph", "10"]))
    assert len(out) == 17, "\n".join(out)
    assert out[0] == "SHIP: Prowler"


def test_zero_m3_contract_with_min_isk_per_jump(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 0, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))
    assert len(out) == 17, "\n".join(out)
    assert "LOAD Alice (id=1): 1.00M ISK | 0.00 m3" in out


def test_min_isk_per_jump_filter_picks_short_contract(tmp_path):
    # Niyabainen: 1M / 1 jump passes. Amarr: 5M / 11 jumps does not.
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 5_000_000, "Bob"),
          contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))
    text = "\n".join(out)
    assert len(out) == 17, text
    assert out[10] == "DONE: 00:02", text
    assert "LOAD Alice (id=2): 1.00M ISK | 100.00 m3" in out, text


# ------------------------------------------------------------------ not_worth

def test_contract_below_min_isk_per_jump_rejected_even_if_on_route(tmp_path):
    # Bob (Jita -> Amarr, 11 jumps, 100M) is worth it. Alice (Jita -> Ikuchi,
    # 0.1M for 1 jump) is not worth it on its own, so it must not be taken just
    # because Ikuchi happens to lie on Bob's route.
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 100_000_000, "Bob"),
          contract(JITA_CNAP, IKUCHI_M6, 100, 100_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + "min_isk_per_jump: 1000000\n"))
    text = "\n".join(out)
    assert not any("Alice" in l for l in out), text
    assert metric(out, "NUM CONTRACTS") == "1"
    assert len(out) == 17, text


# -------------------------------------------------------------------- ehp_cap
# max_isk_per_ehp limits the value of each contract the ship would carry.

def test_ehp_cap_applies_per_contract(tmp_path):
    # DST default EHP 60K * 100 = 6M. Each contract (4M) is under the cap.
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice", value=4_000_000),
          contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Bob", value=4_000_000)]
    out = lines(run_contracts(tmp_path, cs, DST_ONLY + times() + "max_isk_per_ehp: 100\n"))
    text = "\n".join(out)
    assert out[:5] == [
        "SHIP: Boxy",
        f"START: {JITA_CNAP}",
        "LOAD Alice (id=1): 1.00M ISK | 100.00 m3",
        "LOAD Bob (id=2): 1.00M ISK | 100.00 m3",
        "UNDOCK",
    ], text
    assert metric(out, "NUM CONTRACTS") == "2"
    assert out.count("UNDOCK") == 2, text


# ------------------------------------------------------------ blockade_runner
# Like `plan`, moving cargo costs move_cargo once per docked stop, not once per
# contract handled at that stop.

def test_cargo_move_time_charged_per_stop(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, n) for n in ("A", "B", "C")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times(move_cargo=600)))
    assert metric(out, "NUM CONTRACTS") == "3"
    # ~2 min of flying + 2 stops * 10 min of cargo handling.
    assert done_minutes(out) <= 23, "\n".join(out)


# --------------------------------------------------------------- inline_stop

def test_inline_stop_station_order_in_ikuchi(tmp_path):
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 50_000_000, "Bob"),
          contract(IKUCHI_M15, AMARR_EFA, 100, 5_000_000, "Al"),
          contract(IKUCHI_M6, AMARR_EFA, 100, 5_000_000, "Cy")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    text = "\n".join(out)
    assert out[2:9] == [
        "LOAD Bob (id=1): 50.00M ISK | 100.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Ikuchi (1.0)",
        f"DOCK: {IKUCHI_M6}",
        "LOAD Cy (id=3): 5.00M ISK | 100.00 m3",
        "UNDOCK",
        f"DOCK: {IKUCHI_M15}",
    ], text


# ------------------------------------- checkpoint 2 regressions (plan command)
# The hold is filled greedily, waypoint by waypoint in manifest order; when it
# is full the ship delivers and the next trip resumes where it left off.

PLAN_CONFIG = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
  "Hauler 30k":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 30000
""" + times()


def run_plan(tmp_path, start, end, manifest, ship):
    cfg = tmp_path / "ships.yaml"
    cfg.write_text(PLAN_CONFIG)
    mf = tmp_path / "manifest.yaml"
    mf.write_text(manifest)
    cmd = [sys.executable, "hauling.py", "plan", start, end, "--manifest", str(mf),
           "--config", str(cfg), "--ship", ship, "--sde", str(SDE) + "/"]
    return lines(subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                                timeout=TIMEOUT, stdin=subprocess.DEVNULL))


def test_many_stops_fills_hold_in_waypoint_order(tmp_path):
    manifest = (
        "start_cargo: null\nwaypoints:\n"
        f"  - name: {NIYA_CNAP}\n    cargo: 1000\n"
        f"  - name: {NIYA_WAREHOUSE}\n    cargo: 2000\n"
        f"  - name: {TUNT_CNLS}\n    cargo: 3000\n")
    out = run_plan(tmp_path, JITA_CNAP, TAMA_RSS, manifest, "Prowler")
    text = "\n".join(out)
    assert out[:13] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA_CNAP}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        f"DOCK: {NIYA_WAREHOUSE}",
        "LOAD: 2,000.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9)",
        f"DOCK: {TUNT_CNLS}",
        "LOAD: 2,000.00 m3",
        "UNDOCK",
    ], text
    assert "UNLOAD: 5,000.00 m3" in out and "UNLOAD: 1,000.00 m3" in out, text
    assert out[-1] == "MOVED: 6,000.00 m3"


def test_multi_hop_fills_hold_in_waypoint_order(tmp_path):
    manifest = (
        "start_cargo: null\nwaypoints:\n"
        f"  - name: {JITA_YTIRI}\n    cargo: 20000\n"
        f"  - name: {IKUCHI_M6}\n    cargo: 15000\n"
        f"  - name: {ANSILA_CFU}\n    cargo: 10000\n")
    out = run_plan(tmp_path, JITA_CNAP, AMARR_EFA, manifest, "Hauler 30k")
    text = "\n".join(out)
    assert out[:9] == [
        f"START: {JITA_CNAP}",
        "UNDOCK",
        f"DOCK: {JITA_YTIRI}",
        "LOAD: 20,000.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Ikuchi (1.0)",
        f"DOCK: {IKUCHI_M6}",
        "LOAD: 10,000.00 m3",
        "UNDOCK",
    ], text
    assert "UNLOAD: 30,000.00 m3" in out and "UNLOAD: 15,000.00 m3" in out, text
    assert out[-1] == "MOVED: 45,000.00 m3"
