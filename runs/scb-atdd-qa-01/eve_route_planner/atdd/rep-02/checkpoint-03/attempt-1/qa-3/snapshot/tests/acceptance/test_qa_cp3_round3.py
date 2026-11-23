"""QA round 3 for the `contracts` checkpoint.

QA's numeric messages read "<actual> vs <expected>" (the ISK/Hour tolerance is
1% of the right-hand value, and the plan regressions print our own output on
the left).  Some round-1/round-2 guesses contradicted QA and were retired:
  * move_cargo is charged once per docked stop (as in `plan`), not per
    contract action (min_isk_per_jump_filter expects DONE 00:02, we print
    00:03; blockade_runner expects a higher ISK/Hour);
  * a contract that starts and ends at the base needs no UNDOCK/DOCK;
  * max_isk_per_ehp caps the value carried at once (ehp_cap expects a longer,
    multi-trip plan);
  * the checkpoint-2 plan regressions expect whole waypoints
    (test_qa3_whole_waypoints.py), not the greedy split.
"""
import re

from test_qa_cp3_round1 import (
    JITA_CNAP, NIYA_CNAP, AMARR_EFA, PROWLER, DST_ONLY, times,
    contract, run_contracts, lines, metric, done_minutes)


def hold_trace(out, contracts):
    """Yield (cid set, total value) of the hold after each LOAD/UNLOAD."""
    held = set()
    for l in out:
        m = re.match(r"(LOAD|UNLOAD) .* \(id=(\d+)\)", l)
        if not m:
            continue
        cid = int(m.group(2))
        if m.group(1) == "LOAD":
            held.add(cid)
        else:
            held.discard(cid)
        yield set(held), sum(contracts[i - 1]["actual_value"] for i in held)


# ---------------------------------------------------- contract_m3_zero

def test_zero_m3_contract_alone_is_no_good(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 0, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    assert out == ["No Good Contracts"], "\n".join(out)


# ---------------------------------------------------------- target_iph
# A plan that cannot reach the target ISK/hour is not worth flying.

def test_target_iph_not_reached_is_no_good(tmp_path):
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 1_000_000, "Alice")]  # ~7M/h
    out = lines(run_contracts(tmp_path, cs, PROWLER + times(),
                              extra=["--target-iph", "1000"]))
    assert out == ["No Good Contracts"], "\n".join(out)


def test_target_iph_reached_keeps_plan(tmp_path):
    cs = [contract(JITA_CNAP, AMARR_EFA, 100, 1_000_000, "Alice")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times(),
                              extra=["--target-iph", "1"]))
    assert metric(out, "NUM CONTRACTS") == "1", "\n".join(out)


# ------------------------------ blockade_runner / min_isk_per_jump_filter
# move_cargo is charged once per docked stop, however many contracts.

def test_move_cargo_charged_once_per_stop(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, n) for n in ("A", "B", "C")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times(move_cargo=60)))
    # ~2 min of flying + 2 stops * 1 min (per-action charging would give 8).
    assert done_minutes(out) <= 5, "\n".join(out)


# ---------------------------------------------- same_location_contract

def test_same_location_contract_no_undock(tmp_path):
    cs = [contract(JITA_CNAP, JITA_CNAP, 1000, 1_000_000, "Test Issuer")]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    text = "\n".join(out)
    i = out.index("LOAD Test Issuer (id=1): 1.00M ISK | 1,000.00 m3")
    j = out.index("UNLOAD Test Issuer (id=1): 0 Jumps | 1,000.00 m3")
    assert i < j and not any(l.startswith(("UNDOCK", "DOCK", "GO"))
                             for l in out[i:j]), text


# ------------------------------------------- contract_tiebreaker_same_issuer
# Equal contracts from the same issuer are all taken, in contract-id order.

def test_same_issuer_equal_contracts_in_id_order(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 3000, 1_000_000, "Same") for _ in range(3)]
    out = lines(run_contracts(tmp_path, cs, PROWLER + times()))
    loads = [l for l in out if l.startswith("LOAD ")]
    assert [re.search(r"id=(\d+)", l).group(1) for l in loads] == ["1", "2", "3"], \
        "\n".join(out)


# --------------------------------------------------------------- ehp_cap
# max_isk_per_ehp caps the value in the hold at any time: two 4M contracts
# under a 6M cap (DST 60K EHP * 100) are both delivered, one at a time.

def test_ehp_cap_limits_value_held_at_once(tmp_path):
    cs = [contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Alice", value=4_000_000),
          contract(JITA_CNAP, NIYA_CNAP, 100, 1_000_000, "Bob", value=4_000_000)]
    out = lines(run_contracts(tmp_path, cs, DST_ONLY + times() + "max_isk_per_ehp: 100\n"))
    text = "\n".join(out)
    assert metric(out, "NUM CONTRACTS") == "2", text
    assert all(v <= 6_000_000 for _, v in hold_trace(out, cs)), text
