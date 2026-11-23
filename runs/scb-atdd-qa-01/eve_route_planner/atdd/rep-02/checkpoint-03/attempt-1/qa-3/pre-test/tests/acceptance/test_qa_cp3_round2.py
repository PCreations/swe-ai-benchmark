"""QA round 2 for the `contracts` checkpoint.

QA's line-count messages read "<actual> vs <expected>" (the regression
assertions show our current output on the left).  Several round-1 tests in
test_qa_cp3_round1.py pinned the opposite of what QA expects; they are
corrected there (see comments) and the intended behaviour is pinned here.
"""
from test_qa_cp3_round1 import (
    JITA_CNAP, NIYA_CNAP, AMARR_EFA, IKUCHI_M6, PROWLER, DST_ONLY, times,
    contract, run_contracts, lines, metric, done_minutes)

TAMA_RSS = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
MIN_IPJ = "min_isk_per_jump: 750000\n"

FREIGHTER = """\
ships:
  "Fatso":
    type: Freighter
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 50000
"""


def no_good(proc):
    out = lines(proc)
    assert out == ["No Good Contracts"], "\n".join(out)


# ---- contract isk/jump counts the extra jumps INCLUDING the return to base.
# Jita -> Niyabainen -> Jita is 2 jumps: 1M / 2 = 0.5M < 0.75M.

def test_min_isk_per_jump_counts_return_trip(tmp_path):              # contract_m3_zero/target_iph
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    no_good(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))


def test_target_iph_run_with_unworthy_contract(tmp_path):            # target_iph
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    no_good(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ,
                          extra=["--target-iph", "10"]))


def test_zero_m3_contract_is_not_good(tmp_path):                     # contract_m3_zero
    cs = [contract(JITA_CNAP, NIYA_CNAP, 0, 1_000_000, "Alice")]
    no_good(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))


def test_min_isk_per_jump_filter_prefers_short_round_trip(tmp_path):  # min_isk_per_jump_filter
    # Niyabainen: 2M / 2 jumps = 1M passes.  Tama: 5M / 8 jumps fails
    # (it would pass if the return trip were ignored: 5M / 4).
    cs = [contract(JITA_CNAP, TAMA_RSS, 100, 5_000_000, "Bob"),
          contract(JITA_CNAP, NIYA_CNAP, 100, 2_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))
    text = "\n".join(out)
    assert not any("Bob" in l for l in out), text
    assert len(out) == 17 and out[10] == "DONE: 00:02", text


def test_detour_contract_not_worth_it(tmp_path):                     # not_worth / max_time
    # Niyabainen is a 2-jump detour from the Jita -> Amarr route: 1M / 2 < 0.75M.
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 100_000_000, "Bob"),
          contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ))
    text = "\n".join(out)
    assert not any("Alice" in l for l in out), text
    assert len(out) == 17, text


def test_max_time_with_unworthy_detour(tmp_path):                    # max_time
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 100_000_000, "Bob"),
          contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times() + MIN_IPJ,
                              extra=["--max-time", "60"]))
    assert len(out) == 17, "\n".join(out)


# ---- move_cargo is charged per contract LOAD/UNLOAD (expected time is longer).

def test_move_cargo_charged_per_contract_action(tmp_path):          # inline_stop
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, n) for n in ("A", "B", "C")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times(move_cargo=60)))
    # ~2 min of flying + 6 contract actions * 1 min.
    assert 7 <= done_minutes(out) <= 9, "\n".join(out)


# ---- a contract that starts and ends at the base still undocks/docks.

def test_same_location_contract_undocks_and_docks(tmp_path):        # same_location_contract
    cs = [contract(JITA_CNAP, JITA_CNAP, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    assert len(out) == 13, "\n".join(out)
    assert out[2:6] == ["LOAD Alice (id=1): 1.00M ISK | 100.00 m3", "UNDOCK",
                        f"DOCK: {JITA_CNAP}",
                        "UNLOAD Alice (id=1): 0 Jumps | 100.00 m3"], "\n".join(out)


# ---- EHP cap: freighter default EHP is 300K.


# ---- return trip: contracts back to the base are chained.


# ---- same issuer tie-break: all equal contracts that fit are taken.


# ---- blockade runner ISK/Hour is profit / DONE time.
# Implementation phase correction: the test-phase version required the base
# pickup to be free of cargo-handling time (DONE <= 10), which contradicts the
# per-contract-action charging pinned by test_move_cargo_charged_per_contract_action
# (and the `plan` command, where every LOAD/UNLOAD costs move_cargo).

def test_blockade_runner_isk_per_hour(tmp_path):                     # blockade_runner
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 50_000_000, "Bob")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times(move_cargo=60)))
    # ~8.3 min of flying + LOAD and UNLOAD of 1 min each.
    assert done_minutes(out) == 11, "\n".join(out)
    isk_h = float(metric(out, "ISK/Hour")[:-1])
    assert 270 <= isk_h <= 300, "\n".join(out)  # 50M / ~10.3 min
