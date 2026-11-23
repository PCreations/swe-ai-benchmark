"""Acceptance tests for the `contracts` command.

    python hauling.py contracts <start> <contracts.jsonl> --config <yaml> --sde <dir>
        [--target-iph <float>] [--max-time <int minutes>]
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

TIMES = """\
times:
  dock: 5
  gate: 1
  move_cargo: 5
"""

PROWLER = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
"""


def contract(start, end, m3, reward, issuer, value=None):
    value = reward if value is None else value
    return {"start": start, "end": end, "collateral": value, "m3": m3,
            "actual_value": value, "reward": reward, "issuer": issuer}


def run(tmp_path, contracts, config, start=JITA_CNAP, extra=()):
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


def metrics(out):
    keys = ["NUM CONTRACTS", "PROFIT", "ISK/M3", "ISK/Jump", "ISK/Hour"]
    assert len(out) >= 5, out
    tail = out[-5:]
    res = {}
    for k, l in zip(keys, tail):
        assert l.startswith(k + ": "), (k, out)
        res[k] = l[len(k) + 2:]
    return res


def index_of(out, prefix):
    for i, l in enumerate(out):
        if l.startswith(prefix):
            return i
    raise AssertionError(f"no line starting with {prefix!r} in {out}")


# --------------------------------------------------------------------------- basics

def test_single_contract_full_output(tmp_path):
    out = lines(run(tmp_path, [contract(JITA_CNAP, NIYA_CNAP, 1000, 500_000, "Alice")],
                    PROWLER + TIMES))
    assert out[0] == "SHIP: Prowler"
    assert out[1] == f"START: {JITA_CNAP}"
    load = out.index("LOAD Alice (id=1): 0.50M ISK | 1,000.00 m3")
    go = out.index("GO: Jita (0.9) -> Niyabainen (1.0)")
    dock = out.index(f"DOCK: {NIYA_CNAP}")
    unload = out.index("UNLOAD Alice (id=1): 1 Jumps | 1,000.00 m3")
    assert load < go < dock < unload
    # Returns to base after delivering.
    assert "GO: Niyabainen (1.0) -> Jita (0.9)" in out[unload:]
    assert re.fullmatch(r"DONE: \d{2,}:\d{2}", out[-7]), out
    assert out[-6] == "MOVED: 1,000.00 m3"
    m = metrics(out)
    assert m["NUM CONTRACTS"] == "1"
    assert m["PROFIT"] == "0.50M"
    assert m["ISK/M3"] == "500.00"
    # 2 jumps including the return trip.
    assert m["ISK/Jump"] == "0.25M"
    assert re.fullmatch(r"\d+\.\d{2}M", m["ISK/Hour"]), m


def test_profit_uses_bankers_rounding(tmp_path):
    out = lines(run(tmp_path, [contract(JITA_CNAP, NIYA_CNAP, 1000, 125_000, "Alice")],
                    PROWLER + TIMES))
    m = metrics(out)
    assert m["PROFIT"] == "0.12M"
    assert m["ISK/M3"] == "125.00"
    assert m["ISK/Jump"] == "0.06M"  # 0.0625 -> 0.06


def test_isk_per_hour_is_consistent_with_done_time(tmp_path):
    out = lines(run(tmp_path, [contract(JITA_CNAP, AMARR_EFA, 1000, 50_000_000, "Alice")],
                    PROWLER + TIMES))
    done = next(l for l in out if l.startswith("DONE: "))
    hh, mm = done[6:].split(":")
    minutes = int(hh) * 60 + int(mm)
    assert minutes > 0
    iph = float(metrics(out)["ISK/Hour"][:-1])
    # DONE is rounded up, so the true hourly rate is at least profit / DONE hours.
    assert iph >= 50.0 * 60 / minutes - 0.01
    assert iph > 0


def test_multiple_contracts_all_taken_without_max_time(tmp_path):
    cs = [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice"),
        contract(JITA_CNAP, AMARR_EFA, 2000, 30_000_000, "Bob"),
    ]
    out = lines(run(tmp_path, cs, PROWLER + TIMES))
    assert out[0] == "SHIP: Prowler"
    assert "LOAD Alice (id=1): 1.00M ISK | 1,000.00 m3" in out
    assert "LOAD Bob (id=2): 30.00M ISK | 2,000.00 m3" in out
    assert any(l.startswith("UNLOAD Alice (id=1): ") for l in out)
    assert any(l.startswith("UNLOAD Bob (id=2): ") for l in out)
    assert index_of(out, "LOAD Bob") < index_of(out, "UNLOAD Bob")
    assert "MOVED: 3,000.00 m3" in out
    m = metrics(out)
    assert m["NUM CONTRACTS"] == "2"
    assert m["PROFIT"] == "31.00M"


def test_unload_reports_jumps_while_holding(tmp_path):
    out = lines(run(tmp_path, [contract(JITA_CNAP, AMARR_EFA, 1000, 50_000_000, "Alice")],
                    PROWLER + TIMES))
    assert "UNLOAD Alice (id=1): 11 Jumps | 1,000.00 m3" in out


def test_contract_ids_follow_file_order(tmp_path):
    cs = [
        contract(JITA_CNAP, NIYA_CNAP, 999_999, 1_000_000, "Huge"),  # does not fit
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Carol"),
    ]
    out = lines(run(tmp_path, cs, PROWLER + TIMES))
    assert "LOAD Carol (id=2): 1.00M ISK | 1,000.00 m3" in out
    assert not any("Huge" in l for l in out)
    assert metrics(out)["NUM CONTRACTS"] == "1"


def test_contract_ending_at_base_is_allowed(tmp_path):
    out = lines(run(tmp_path, [contract(NIYA_CNAP, JITA_CNAP, 1000, 2_000_000, "Dave")],
                    PROWLER + TIMES))
    load = index_of(out, "LOAD Dave (id=1): 2.00M ISK | 1,000.00 m3")
    unload = index_of(out, "UNLOAD Dave (id=1): 1 Jumps | 1,000.00 m3")
    assert out.index(f"DOCK: {NIYA_CNAP}") < load < unload
    assert metrics(out)["NUM CONTRACTS"] == "1"


def test_equal_contracts_loaded_in_issuer_order(tmp_path):
    cs = [
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Zed"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Bob"),
    ]
    out = lines(run(tmp_path, cs, PROWLER + TIMES))
    assert index_of(out, "LOAD Bob (id=2)") < index_of(out, "LOAD Zed (id=1)")
    assert metrics(out)["NUM CONTRACTS"] == "2"


# --------------------------------------------------------------------------- no contracts

def test_empty_contracts_file(tmp_path):
    proc = run(tmp_path, [], PROWLER + TIMES)
    assert proc.stdout.strip() == "No Good Contracts"


def test_contract_too_big_for_any_ship(tmp_path):
    proc = run(tmp_path, [contract(JITA_CNAP, NIYA_CNAP, 10_000, 1_000_000, "Alice")],
               PROWLER + TIMES)
    assert proc.stdout.strip() == "No Good Contracts"


def test_min_isk_per_jump_filters_contracts(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice")]
    proc = run(tmp_path, cs, PROWLER + TIMES + "min_isk_per_jump: 20000000\n")
    assert proc.stdout.strip() == "No Good Contracts"


def test_min_isk_per_jump_keeps_good_contracts(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 10_000_000, "Alice")]
    out = lines(run(tmp_path, cs, PROWLER + TIMES + "min_isk_per_jump: 4000000\n"))
    assert metrics(out)["NUM CONTRACTS"] == "1"


# --------------------------------------------------------------------------- EHP

DST_ONLY = """\
ships:
  "Boxy":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
"""

DST_TANKY = """\
ships:
  "Boxy":
    type: Deep Space Transport
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
    ehp: 1000000
"""

FREIGHTER_ONLY = """\
ships:
  "Freddy":
    type: Freighter
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
"""


def test_max_isk_per_ehp_excludes_with_default_dst_ehp(tmp_path):
    # Default DST EHP 60K * 100 = 6M max carried value.
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice", value=10_000_000)]
    proc = run(tmp_path, cs, DST_ONLY + TIMES + "max_isk_per_ehp: 100\n")
    assert proc.stdout.strip() == "No Good Contracts"


def test_max_isk_per_ehp_uses_configured_ehp(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice", value=10_000_000)]
    out = lines(run(tmp_path, cs, DST_TANKY + TIMES + "max_isk_per_ehp: 100\n"))
    assert out[0] == "SHIP: Boxy"
    assert metrics(out)["NUM CONTRACTS"] == "1"


def test_max_isk_per_ehp_default_freighter_ehp(tmp_path):
    # Default freighter EHP 300K * 100 = 30M max carried value.
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice", value=20_000_000)]
    out = lines(run(tmp_path, cs, FREIGHTER_ONLY + TIMES + "max_isk_per_ehp: 100\n"))
    assert out[0] == "SHIP: Freddy"
    assert metrics(out)["NUM CONTRACTS"] == "1"


def test_max_isk_per_ehp_does_not_apply_to_blockade_runner(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice", value=500_000_000)]
    out = lines(run(tmp_path, cs, PROWLER + TIMES + "max_isk_per_ehp: 1\n"))
    assert out[0] == "SHIP: Prowler"
    assert metrics(out)["NUM CONTRACTS"] == "1"


# --------------------------------------------------------------------------- ship choice

def ship(name, warp, ehp=None, stype="Deep Space Transport"):
    s = (f'  "{name}":\n    type: {stype}\n    align: 2.1\n    top_speed: 250\n'
         f"    warp_speed: {warp}\n    cargo_size: 5000\n")
    if ehp is not None:
        s += f"    ehp: {ehp}\n"
    return s


ONE = [contract(JITA_CNAP, AMARR_EFA, 1000, 5_000_000, "Alice")]


def test_fastest_ship_is_chosen(tmp_path):
    cfg = "ships:\n" + ship("Aardvark", 2.0, ehp=900000) + ship("Zippy", 10.0) + TIMES
    out = lines(run(tmp_path, ONE, cfg))
    assert out[0] == "SHIP: Zippy"


def test_equal_speed_tiebreak_on_ehp(tmp_path):
    cfg = "ships:\n" + ship("Alpha", 10.0, ehp=50000) + ship("Bravo", 10.0, ehp=100000) + TIMES
    out = lines(run(tmp_path, ONE, cfg))
    assert out[0] == "SHIP: Bravo"


def test_equal_speed_and_ehp_tiebreak_on_name(tmp_path):
    cfg = "ships:\n" + ship("Zulu", 10.0, ehp=80000) + ship("Alpha", 10.0, ehp=80000) + TIMES
    out = lines(run(tmp_path, ONE, cfg))
    assert out[0] == "SHIP: Alpha"


# --------------------------------------------------------------------------- max time

def test_max_time_limits_contracts(tmp_path):
    cs = [
        contract(JITA_CNAP, AMARR_EFA, 1000, 100_000_000, "Bob"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice"),
    ]
    # Jita -> Amarr alone takes ~5 minutes with this ship; Niyabainen ~1 minute.
    out = lines(run(tmp_path, cs, PROWLER + TIMES, extra=["--max-time", "3"]))
    assert out[0] == "SHIP: Prowler"
    assert "LOAD Alice (id=2): 1.00M ISK | 1,000.00 m3" in out
    assert not any("Bob" in l for l in out)
    m = metrics(out)
    assert m["NUM CONTRACTS"] == "1"
    assert m["PROFIT"] == "1.00M"


def test_large_max_time_takes_everything(tmp_path):
    cs = [
        contract(JITA_CNAP, AMARR_EFA, 1000, 100_000_000, "Bob"),
        contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice"),
    ]
    out = lines(run(tmp_path, cs, PROWLER + TIMES, extra=["--max-time", "600"]))
    m = metrics(out)
    assert m["NUM CONTRACTS"] == "2"
    assert m["PROFIT"] == "101.00M"


def test_target_iph_flag_is_accepted(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 1000, 1_000_000, "Alice")]
    out = lines(run(tmp_path, cs, PROWLER + TIMES, extra=["--target-iph", "1.5"]))
    assert out[0] == "SHIP: Prowler"
