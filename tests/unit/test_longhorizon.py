"""Long-horizon outcomes: matched tickets, fixed-effects slope, late ratio, decision rule. No model call."""

import math

import pytest

from scb_atdd import longhorizon as L
from scb_atdd import report


def rows(problem, n, ratio_at, *, base=1.0, test_share=0.5, types=None, reps=1, skip=()):
    """Records of both arms: arm A costs ``base``, arm B costs ``base * ratio_at(k)``."""
    out = []
    for k in range(1, n + 1):
        for rep in range(1, reps + 1):
            for arm in ("baseline", "atdd"):
                cost = base if arm == "baseline" else base * ratio_at(k)
                if (k, arm) in skip:
                    cost = None
                r = {"problem_id": problem, "arm": arm, "repetition_id": rep, "checkpoint_index": k,
                     "ticket_id": f"R{k}", "ticket_type": (types or {}).get(k, "F"),
                     "estimated_api_equivalent_usd": cost, "qa_rounds": 0}
                if arm == "atdd" and cost is not None:
                    r["test_phase_estimated_api_equivalent_usd"] = cost * test_share
                out.append(r)
    return out


def test_matched_tickets_average_repetitions_and_flag_the_last_third():
    data = rows("p", 6, lambda k: 3.0, reps=2)
    data[0]["estimated_api_equivalent_usd"] = 3.0  # arm A, ticket 1, rep 1: mean of 3 and 1 = 2
    tickets = L.matched_tickets(data, {"p": 24}, {("p", 1): 100})
    assert tickets[0]["cost_a"] == 2.0 and tickets[0]["ratio"] == 1.5 and tickets[0]["reference_churn"] == 100
    assert tickets[0]["repetitions_a"] == 2 and not any(t["late"] for t in tickets)  # 24 planned: late from 17
    assert [t["late"] for t in L.matched_tickets(data)] == [False] * 4 + [True] * 2  # 6 seen: late from 5


def test_a_ticket_without_cost_in_one_arm_is_left_out_and_counted():
    tickets = L.matched_tickets(rows("p", 4, lambda k: 2.0, skip={(2, "atdd")}))
    assert [t["matched"] for t in tickets] == [True, False, True, True]
    res = L.analyze(tickets, n_boot=200)
    assert res["tickets_matched"] == 3 and res["tickets_without_cost_in_an_arm"] == 1


def test_fixed_effects_slope_ignores_problem_levels():
    falling = lambda level: lambda k: level * math.exp(-0.05 * k)  # noqa: E731
    data = rows("p", 12, falling(3.0)) + rows("q", 12, falling(9.0)) + rows("r", 12, falling(1.5))
    res = L.analyze(L.matched_tickets(data), n_boot=400)
    h1 = res["h1_ratio_change_per_ticket"]
    assert h1["estimate"] == pytest.approx(math.exp(-0.05) - 1) and h1["problems"] == 3 and h1["tickets"] == 36
    assert h1["ci95_problem_bootstrap"][1] < 0
    # Pooled without fixed effects, the three levels would bend the slope; here it is exact.
    assert res["h3_outside_test_ratio_change_per_ticket"]["estimate"] == pytest.approx(math.exp(-0.05) - 1)


def test_late_ratio_is_a_geometric_mean_of_the_last_third():
    data = rows("p", 9, lambda k: 4.0 if k <= 6 else (0.5 if k % 2 else 2.0)) + rows("q", 9, lambda k: 1.0)
    res = L.analyze(L.matched_tickets(data), n_boot=400)
    # p: tickets 7..9 = 0.5, 2, 0.5 -> geometric mean 0.794; q: 1 -> mean of logs over the two problems
    assert res["h2_late_ratio"]["estimate"] == pytest.approx(math.exp(math.log(0.5) / 3 / 2))
    assert res["h2_late_ratio"]["tickets"] == 6


def test_ratio_by_ticket_type_and_change_requests_only():
    types = {k: ("CR" if k % 3 == 0 else "F") for k in range(1, 13)}
    data = rows("p", 12, lambda k: 4.0 * math.exp(-0.1 * k) if k % 3 == 0 else 2.0, types=types)
    data += rows("q", 12, lambda k: 4.0 * math.exp(-0.1 * k) if k % 3 == 0 else 2.0, types=types)
    res = L.analyze(L.matched_tickets(data), n_boot=300)
    assert res["ratio_by_ticket_type"]["F"]["estimate"] == pytest.approx(2.0)
    assert res["h3_change_requests_only"]["estimate"] == pytest.approx(math.exp(-0.1) - 1)
    assert res["h3_change_requests_only"]["tickets"] == 8


def test_single_problem_has_no_preregistered_interval_but_a_descriptive_one():
    noise = [0.1, -0.2, 0.15, 0.0, -0.1, 0.2, -0.15, 0.05, 0.1, -0.05, 0.0, -0.1]
    res = L.analyze(L.matched_tickets(rows("p", 12, lambda k: 3.0 * math.exp(-0.06 * k + noise[k - 1]))), n_boot=500)
    h1 = res["h1_ratio_change_per_ticket"]
    assert h1["ci95_problem_bootstrap"] is None and h1["ci95_ticket_bootstrap"][0] < h1["estimate"] < 0
    assert res["decision"].startswith("not decidable")
    assert res["crossover_ticket_extrapolated"] > 12  # ratio still above 1 at ticket 12


def test_decision_rule():
    def decide(ratio_at, test_share=0.5):
        data = [r for i in range(5) for r in rows(f"p{i}", 24, lambda k, i=i: ratio_at(k) * (1 + 0.02 * i),
                                                  test_share=test_share)]
        return L.analyze(L.matched_tickets(data), n_boot=400)["decision"]

    assert decide(lambda k: 2.0).startswith("no narrowing")
    assert decide(lambda k: 3.0 * math.exp(-0.02 * k)).startswith("quality pays off but has not caught up")
    assert decide(lambda k: 3.0 * math.exp(-0.08 * k)).startswith("quality pays off within")
    # B outside its TEST phase stays level with A while the whole ratio falls: only the overhead is diluted.
    data = []
    for i in range(5):
        for r in rows(f"p{i}", 24, lambda k: 1.0 + 2.0 * math.exp(-0.05 * k)):
            if r["arm"] == "atdd":
                r["test_phase_estimated_api_equivalent_usd"] = r["estimated_api_equivalent_usd"] - 1.0
            data.append(r)
    assert L.analyze(L.matched_tickets(data), n_boot=400)["decision"].startswith("dilution")


def test_normalized_cost_growth_uses_the_reference_size():
    data = rows("p", 10, lambda k: 2.0) + rows("q", 10, lambda k: 2.0)
    for r in data:  # both arms cost 3 % more per ticket; tickets all have the same size
        r["estimated_api_equivalent_usd"] *= math.exp(0.03 * r["checkpoint_index"])
    sizes = {(p, k): 100 for p in "pq" for k in range(1, 11)}
    res = L.analyze(L.matched_tickets(data, sizes=sizes), n_boot=300)
    for arm in ("baseline", "atdd"):
        assert res["normalized_cost_change_per_ticket"][arm]["estimate"] == pytest.approx(math.exp(0.03) - 1)
    assert res["h1_ratio_change_per_ticket"]["estimate"] == pytest.approx(0.0, abs=1e-9)


def test_reference_churn_counts_the_first_ticket_whole(tmp_path):
    for name, text in (("checkpoint_1", "a = 1\nb = 2\n"), ("checkpoint_2", "a = 1\nb = 3\n# note\nc = 4\n")):
        (tmp_path / "solutions" / name).mkdir(parents=True)
        (tmp_path / "solutions" / name / "m.py").write_text(text)
    assert L.reference_churn(tmp_path, ["checkpoint_1", "checkpoint_2"]) == {1: 2, 2: 2}


def test_report_section_renders():
    data = rows("p", 12, lambda k: 3.0 * math.exp(-0.05 * k)) + rows("q", 12, lambda k: 2.5 * math.exp(-0.05 * k))
    text = "\n".join(report._long_horizon_lines(L.analyze(L.matched_tickets(data), n_boot=300)))
    assert "H1 (primary)" in text and "-4.9%" in text and "Decision rule" in text and "tickets of type F" in text
