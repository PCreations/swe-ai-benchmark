"""Problem-paired statistics (plan §9). Pure functions over frozen records; no model, no I/O.

Statistical unit: the trajectory ``(problem, arm, repetition)``; checkpoints are
never treated as independent observations.

Primary outcome: the per-trajectory strict-pass rate, intention to treat.
``strict passes / PLANNED checkpoints``: a checkpoint that was censored or never
reached counts as not passed, so failures cannot vanish from the denominator.
Sensitivity analysis: ``strict passes / EVALUATED checkpoints``.

    Delta_p      = mean_reps(rate_B[p]) - mean_reps(rate_A[p])   (= mean of paired diffs with equal reps)
    Delta_global = mean over problems with both arms of Delta_p
    CI           = percentile bootstrap resampling PROBLEMS with replacement (seeded)
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from statistics import fmean

BASELINE, ATDD = "baseline", "atdd"


def _sum(values: Iterable) -> float | None:
    vals = list(values)
    return None if not vals or any(v is None for v in vals) else float(sum(vals))


def _mean(values: Iterable) -> float | None:
    vals = [v for v in values if v is not None]
    return fmean(vals) if vals else None


def ols_slope(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    pts = [(x, y) for x, y in zip(xs, ys) if y is not None]
    if len(pts) < 2:
        return None
    mx, my = fmean(p[0] for p in pts), fmean(p[1] for p in pts)
    den = sum((x - mx) ** 2 for x, _ in pts)
    return None if den == 0 else sum((x - mx) * (y - my) for x, y in pts) / den


def trajectory_outcomes(rows: Sequence[Mapping], planned: Mapping[tuple, int],
                        status: Mapping[tuple, str] | None = None) -> list[dict]:
    """One summary per trajectory. ``planned``: (problem, arm, rep) -> planned checkpoint count."""
    status = status or {}
    groups: dict[tuple, list[Mapping]] = defaultdict(list)
    for r in rows:
        groups[(r["problem_id"], r["arm"], r["repetition_id"])].append(r)
    out = []
    for key in sorted(set(planned) | set(groups)):
        rs = sorted(groups.get(key, []), key=lambda r: r["checkpoint_index"])
        n_planned = planned.get(key, len(rs))
        strict = sum(1 for r in rs if r.get("official_strict_pass"))
        idx = [r["checkpoint_index"] for r in rs]
        cost = [r.get("estimated_api_equivalent_usd") for r in rs]
        out.append({
            "problem_id": key[0], "arm": key[1], "repetition_id": key[2],
            "planned_checkpoints": n_planned, "evaluated_checkpoints": len(rs),
            "censored_or_unreached": n_planned - len(rs),
            "status": status.get(key, "complete" if len(rs) == n_planned else "incomplete"),
            "strict_passes": strict,
            "strict_rate_itt": strict / n_planned if n_planned else None,
            "strict_rate_evaluated": strict / len(rs) if rs else None,
            "all_strict": len(rs) == n_planned and strict == n_planned and n_planned > 0,
            "strict_vs_reference_itt": (sum(1 for r in rs if r.get("strict_vs_reference")) / n_planned
                                        if n_planned and rs and all(r.get("strict_vs_reference") is not None
                                                                    for r in rs) else None),
            "isolated_rate_itt": (sum(1 for r in rs if r.get("official_isolated_pass")) / n_planned
                                  if n_planned else None),
            "core_rate_itt": sum(1 for r in rs if r.get("official_core_pass")) / n_planned if n_planned else None,
            "regression_failures": _sum(r.get("regression_failures") for r in rs),
            "regression_breakages": _sum(r.get("regression_breakages") for r in rs),
            "estimated_api_equivalent_usd": _sum(cost),
            "input_tokens": _sum(r.get("input_tokens") for r in rs),
            "output_tokens": _sum(r.get("output_tokens") for r in rs),
            "total_turns": _sum(r.get("total_turns") for r in rs),
            "wall_seconds": _sum(r.get("wall_seconds") for r in rs),
            "cost_slope_per_checkpoint": ols_slope(idx, cost),
            "turns_slope_per_checkpoint": ols_slope(idx, [r.get("total_turns") for r in rs]),
            "mean_cost_per_checkpoint": _mean(cost),
            # Protocol 0.4.0 (QA loop). None when QA was not enabled.
            "qa_acceptance_rate_itt": (sum(1 for r in rs if r.get("qa_accepted")) / n_planned
                                       if n_planned and rs and any(r.get("qa_enabled") for r in rs) else None),
            "mean_qa_rounds": (_mean(r.get("qa_rounds") for r in rs)
                               if rs and any(r.get("qa_enabled") for r in rs) else None),
            # Protocol 0.7.0: the QA engineer's cost, never part of the developer cost above.
            "qa_agent_cost_usd": (_sum(r.get("qa_agent_cost_usd") or 0 for r in rs)
                                  if rs and any(r.get("qa_agent_calls") for r in rs) else None),
            "first_pass_strict_rate_itt": (sum(1 for r in rs if r.get("first_pass_strict")) / n_planned
                                           if n_planned and rs and any(r.get("qa_enabled") for r in rs) else None),
            "mean_erosion": _mean(r.get("erosion") for r in rs),
            "mean_verbosity": _mean(r.get("verbosity") for r in rs),
            "final_erosion": rs[-1].get("erosion") if rs else None,
            "final_verbosity": rs[-1].get("verbosity") if rs else None,
            "red_valid_fraction": (_mean(1.0 if r.get("red_valid") else 0.0 for r in rs) if key[1] == ATDD and rs
                                   else None),
            "green_fraction": (_mean(1.0 if r.get("green_status") == "green" else 0.0 for r in rs)
                               if key[1] == ATDD and rs else None),
            "protocol_violations": (sum(1 for r in rs if r.get("atdd_protocol_violation")) if key[1] == ATDD
                                    else None),
            "weakened_checkpoints": sum(1 for r in rs if r.get("tests_weakened")) if key[1] == ATDD else None,
            "test_phase_turn_fraction": _mean(r.get("test_phase_turn_fraction") for r in rs) if key[1] == ATDD
            else None,
        })
    return out


def problem_deltas(trajs: Sequence[Mapping], metric: str, arm_a: str = BASELINE, arm_b: str = ATDD) -> dict:
    """Per problem: mean over repetitions of arm B minus arm A (None if either side is missing)."""
    by: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for t in trajs:
        if t.get(metric) is not None:
            by[t["problem_id"]][t["arm"]].append(float(t[metric]))
    out = {}
    for problem in sorted({t["problem_id"] for t in trajs}):
        a, b = by[problem].get(arm_a), by[problem].get(arm_b)
        out[problem] = (fmean(b) - fmean(a)) if a and b else None
    return out


def bootstrap_mean_ci(values: Sequence[float], *, n_boot: int = 10000, seed: int = 20261102,
                      alpha: float = 0.05) -> tuple[float, float] | None:
    vals = list(values)
    if len(vals) < 2:
        return None  # one cluster: no uncertainty estimate, never a fake interval
    rng = random.Random(seed)
    means = sorted(fmean(rng.choices(vals, k=len(vals))) for _ in range(n_boot))
    lo = means[int((alpha / 2) * n_boot)]
    hi = means[min(n_boot - 1, int((1 - alpha / 2) * n_boot))]
    return lo, hi


def paired_comparison(trajs: Sequence[Mapping], metric: str, **kw) -> dict:
    deltas = problem_deltas(trajs, metric)
    usable = [d for d in deltas.values() if d is not None]
    return {
        "metric": metric,
        "per_problem_delta": deltas,
        "problems_with_both_arms": len(usable),
        "problems_missing_an_arm": sum(1 for d in deltas.values() if d is None),
        "delta_global": fmean(usable) if usable else None,
        "ci95_problem_bootstrap": bootstrap_mean_ci(usable, **kw),
    }


PRIMARY = "strict_rate_itt"
QA_METRICS = ("qa_acceptance_rate_itt", "mean_qa_rounds", "first_pass_strict_rate_itt", "mean_cost_per_checkpoint",
              "turns_slope_per_checkpoint", "qa_agent_cost_usd")
SECONDARY = ("strict_vs_reference_itt", "strict_rate_evaluated", "isolated_rate_itt", "core_rate_itt", "regression_failures",
             "regression_breakages",
             "estimated_api_equivalent_usd", "output_tokens", "total_turns", "wall_seconds",
             "cost_slope_per_checkpoint", "mean_erosion", "mean_verbosity", "final_erosion", "final_verbosity")


PRIMARY_CHOICES = frozenset({PRIMARY, *SECONDARY, *QA_METRICS})


def analyze(trajs: Sequence[Mapping], *, primary: str = PRIMARY, **kw) -> dict:
    """``primary`` is the preregistered outcome (``design.primary_outcome``); every other metric is
    secondary. QA metrics are reported only when some trajectory has them."""
    qa = [m for m in QA_METRICS if any(t.get(m) is not None for t in trajs)]
    secondary = [m for m in (PRIMARY, *SECONDARY, *qa) if m != primary]
    return {"primary": paired_comparison(trajs, primary, **kw),
            "secondary": {m: paired_comparison(trajs, m, **kw) for m in secondary},
            "trajectories": len(trajs),
            "censored_or_unreached_checkpoints": {arm: sum(t["censored_or_unreached"] for t in trajs if t["arm"] == arm)
                                                  for arm in sorted({t["arm"] for t in trajs})}}
