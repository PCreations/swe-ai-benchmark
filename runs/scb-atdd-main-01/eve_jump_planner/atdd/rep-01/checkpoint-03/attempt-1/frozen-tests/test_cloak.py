"""Acceptance tests for the --cloak option (gate once after undock, then jump)."""
import re

from test_jump_planner import (AHBAZON, FAR_A, FAR_B, JITA, TURNUR, assert_ok,
                               lines_of, run)

TESKANEN = "Teskanen IV - Caldari Navy Assembly Plant"

GO_RE = re.compile(r"^GO: (.+) \((-?\d\.\d)\) -> (.+) \((-?\d\.\d)\)$")
JUMP_RE = re.compile(r"^JUMP (\d+\.\d{2}) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")


def legs_of(proc):
    """Return list of legs: (go_match_or_None, jump_match, dock_name)."""
    ls = lines_of(proc)
    assert ls[0].startswith("START: "), ls
    idx = ls.index("SUMMARY:")
    body = ls[1:idx]
    legs = []
    i = 0
    while i < len(body):
        assert body[i] == "UNDOCK", ls
        i += 1
        go = GO_RE.match(body[i])
        if go:
            i += 1
        jm = JUMP_RE.match(body[i])
        assert jm, (body[i], ls)
        i += 1
        assert body[i].startswith("DOCK: "), ls
        legs.append((go, jm, body[i][len("DOCK: "):]))
        i += 1
    assert len(ls) - idx - 1 == 5, ls
    return legs


def summary_of(proc):
    raw = [r.rstrip() for r in proc.stdout.strip().splitlines()]
    return raw[raw.index("SUMMARY:") + 1:]


def test_cloak_gate_reduces_two_jumps_to_one_exact_output():
    proc = run(TURNUR, AHBAZON, "--cloak")
    assert_ok(proc)
    expected = (
        f"START: {TURNUR}\n"
        "UNDOCK\n"
        "GO: Turnur (0.4) -> Isbrabata (0.4)\n"
        "JUMP 9.30 LY: Ahbazon (94K isotopes)\n"
        f"DOCK: {AHBAZON}\n"
        "SUMMARY:\n"
        "  End Cooldown: 00:02\n"
        "  End Fatigue: 00:20\n"
        "  Isotopes Used: 94K\n"
        "  Time Waiting: 00:00\n"
        "  Total LY: 9.30\n"
    )
    assert proc.stdout.strip() == expected.strip()


def test_without_cloak_no_gate_is_used():
    proc = run(TURNUR, AHBAZON)
    assert_ok(proc)
    assert "GO:" not in proc.stdout
    assert proc.stdout.count("JUMP ") == 2


def test_cloak_from_high_sec_with_short_range():
    proc = run(JITA, TESKANEN, "--cloak", "--range", "5")
    assert_ok(proc)
    expected = (
        f"START: {JITA}\n"
        "UNDOCK\n"
        "GO: Jita (0.9) -> Sobaseki (0.8)\n"
        "JUMP 4.12 LY: Teskanen (42K isotopes)\n"
        f"DOCK: {TESKANEN}\n"
        "SUMMARY:\n"
        "  End Cooldown: 00:02\n"
        "  End Fatigue: 00:15\n"
        "  Isotopes Used: 42K\n"
        "  Time Waiting: 00:00\n"
        "  Total LY: 4.12\n"
    )
    assert proc.stdout.strip() == expected.strip()


def test_short_range_without_cloak_needs_more_jumps():
    # Without the gate, Jita -> Teskanen is 6.75 LY (> 5). Every system within
    # 5 LY of both is high sec or Pochven (not jumpable), and the only
    # jumpable station systems within 5 LY of Jita (Eruka, Ohkunen) never
    # reach Teskanen at range 5, so no jump-only route exists at all.
    proc = run(JITA, TESKANEN, "--range", "5")
    assert proc.returncode != 0
    assert "GO:" not in proc.stdout
    from test_jump_planner import assert_rejected
    assert_rejected(proc)


def test_cloak_with_other_options():
    proc = run(TURNUR, AHBAZON, "--cloak", "--fuel", "5000", "--reduction", "0")
    assert_ok(proc)
    legs = legs_of(proc)
    assert len(legs) == 1
    go, jm, dock = legs[0]
    assert go and go.groups() == ("Turnur", "0.4", "Isbrabata", "0.4")
    assert jm.groups() == ("9.30", "Ahbazon", "47")
    assert dock == AHBAZON
    assert summary_of(proc) == [
        "  End Cooldown: 00:11",
        "  End Fatigue: 01:44",
        "  Isotopes Used: 47K",
        "  Time Waiting: 00:00",
        "  Total LY: 9.30",
    ]


def test_cloak_long_route_fewer_jumps_and_one_gate_per_leg():
    proc = run(FAR_A, FAR_B, "--cloak")
    assert_ok(proc)
    legs = legs_of(proc)
    # Without cloak this needs 11 jumps; one gate per leg brings it to 9.
    assert len(legs) == 9
    assert sum(1 for g, _, _ in legs if g) >= 1
    prev_system = "3-CE1R"
    for go, jm, dock in legs:
        if go:
            assert go.group(1) == prev_system, (go.group(0), prev_system)
            assert go.group(3) != prev_system
        assert float(jm.group(1)) <= 10.0
        assert dock.startswith(jm.group(2) + " ")
        prev_system = jm.group(2)
    assert legs[-1][1].group(2) == "B-G1LG"
    assert legs[-1][2] == FAR_B
    total = float(summary_of(proc)[4].split(": ")[1])
    assert abs(total - sum(float(j.group(1)) for _, j, _ in legs)) < 0.1


def test_cloak_output_is_deterministic():
    a = run(FAR_A, FAR_B, "--cloak")
    b = run(FAR_A, FAR_B, "--cloak")
    assert_ok(a)
    assert a.stdout == b.stdout
