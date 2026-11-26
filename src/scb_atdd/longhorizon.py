"""Long-horizon outcomes (docs/long-horizon-design.md §4). Pure functions over frozen records; no model.

The question is whether arm B's extra cost shrinks as tickets accumulate. Everything is computed on
**matched tickets**: one (problem, ticket) with a developer cost in both arms, each arm's cost being
the mean over its repetitions. A ticket whose cost is unknown in an arm (a call without reported
cost) is left out and counted.

    ratio(p, k)  = cost_B(p, k) / cost_A(p, k)
    H1 (primary) = slope of log ratio against the ticket index k, problem fixed effects
    H2           = geometric mean of the ratio over the last third of each problem's tickets
    H3           = the H1 slope with B's cost outside its TEST phase, overall and on change requests

Uncertainty: percentile bootstrap resampling PROBLEMS (the preregistered interval; none with fewer
than two problems). ``ci95_ticket_bootstrap`` resamples tickets inside each problem: it treats the
tickets of one problem as independent, so it is descriptive only (pilot, single problem).
"""

from __future__ import annotations

import difflib
import math
import random
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from statistics import fmean

BASELINE, ATDD = "baseline", "atdd"
COST = "estimated_api_equivalent_usd"
TEST_COST = "test_phase_estimated_api_equivalent_usd"
UPSTREAM_TYPE = "upstream"

Point = tuple[str, float, float]  # (problem, ticket index, value)


# --------------------------------------------------------------------------- ticket size

def code_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def _solution_files(sol: Path) -> dict[str, list[str]]:
    out = {}
    for f in sorted(sol.rglob("*")) if sol.is_dir() else []:
        if f.is_file() and "__pycache__" not in f.parts:
            try:
                out[f.relative_to(sol).as_posix()] = code_lines(f.read_text())
            except UnicodeDecodeError:
                pass
    return out


def churn(prev: Path, cur: Path) -> int:
    """Lines changed between two reference solutions (non-blank, non-comment). A missing ``prev``
    counts every line of ``cur`` (first ticket)."""
    a, b = _solution_files(prev), _solution_files(cur)
    total = 0
    for name in set(a) | set(b):
        ops = difflib.SequenceMatcher(None, a.get(name, []), b.get(name, []), autojunk=False).get_opcodes()
        total += sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal")
    return total


def reference_churn(problem_dir: Path, checkpoints: Sequence[str]) -> dict[int, int]:
    """Ticket index (1-based) -> lines changed in the reference solution by that ticket."""
    out = {}
    for i, name in enumerate(checkpoints):
        cur = problem_dir / "solutions" / name
        if cur.is_dir():
            prev = problem_dir / "solutions" / checkpoints[i - 1] if i else problem_dir / "solutions" / "__none__"
            out[i + 1] = churn(prev, cur)
    return out


# --------------------------------------------------------------------------- matched tickets

def matched_tickets(rows: Sequence[Mapping], planned: Mapping[str, int] | None = None,
                    sizes: Mapping[tuple[str, int], int] | None = None) -> list[dict]:
    """One line per (problem, ticket) seen in the records, with each arm's mean cost over repetitions.

    ``planned``: problem -> planned ticket count (defines the last third); defaults to the highest
    index seen. ``sizes``: (problem, index) -> reference churn.
    """
    costs: dict[tuple[str, int], dict[str, list]] = defaultdict(lambda: defaultdict(list))
    meta: dict[tuple[str, int], Mapping] = {}
    for r in rows:
        key = (r["problem_id"], int(r["checkpoint_index"]))
        meta.setdefault(key, r)
        cost = r.get(COST)
        outside = None
        if cost is not None:
            outside = cost - (r.get(TEST_COST) or 0.0) if r["arm"] == ATDD else cost
        costs[key][r["arm"]].append((cost, outside, r.get("qa_rounds")))
    n_by_problem: dict[str, int] = defaultdict(int)
    for problem, index in costs:
        n_by_problem[problem] = max(n_by_problem[problem], index)
    out = []
    for (problem, index), arms in sorted(costs.items()):
        n = (planned or {}).get(problem) or n_by_problem[problem]

        def mean(arm: str, pos: int) -> float | None:
            vals = [v[pos] for v in arms.get(arm, [])]
            return fmean(vals) if vals and all(v is not None for v in vals) else None

        a, b, b_out = mean(BASELINE, 0), mean(ATDD, 0), mean(ATDD, 1)
        ok = a is not None and b is not None and a > 0 and b > 0
        size = (sizes or {}).get((problem, index))
        out.append({
            "problem_id": problem, "ticket_index": index,
            "ticket_id": meta[(problem, index)].get("ticket_id"),
            "ticket_type": meta[(problem, index)].get("ticket_type") or UPSTREAM_TYPE,
            "reference_churn": size, "late": index >= (2 * n) // 3 + 1,
            "cost_a": a, "cost_b": b, "cost_b_outside_test": b_out,
            "repetitions_a": len(arms.get(BASELINE, [])), "repetitions_b": len(arms.get(ATDD, [])),
            "qa_rounds_a": mean(BASELINE, 2), "qa_rounds_b": mean(ATDD, 2),
            "matched": ok,
            "ratio": b / a if ok else None,
            "ratio_outside_test": b_out / a if ok and b_out is not None and b_out > 0 else None,
        })
    return out


# --------------------------------------------------------------------------- estimators

def fe_slope(points: Sequence[Point]) -> float | None:
    """OLS slope of value on index with one intercept per problem (within-problem demeaning)."""
    by: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for problem, x, y in points:
        by[problem].append((x, y))
    num = den = 0.0
    for pts in by.values():
        mx, my = fmean(p[0] for p in pts), fmean(p[1] for p in pts)
        num += sum((x - mx) * (y - my) for x, y in pts)
        den += sum((x - mx) ** 2 for x, _ in pts)
    return num / den if den > 0 else None


def mean_of_problem_means(points: Sequence[Point]) -> float | None:
    by: dict[str, list[float]] = defaultdict(list)
    for problem, _x, y in points:
        by[problem].append(y)
    return fmean(fmean(v) for v in by.values()) if by else None


def _percentile_ci(values: list[float], alpha: float = 0.05) -> tuple[float, float] | None:
    if len(values) < 100:
        return None  # too many degenerate resamples to call it an interval
    values = sorted(values)
    return values[int((alpha / 2) * len(values))], values[min(len(values) - 1, int((1 - alpha / 2) * len(values)))]


def bootstrap(points: Sequence[Point], estimator: Callable[[Sequence[Point]], float | None], *,
              by: str, n_boot: int = 10000, seed: int = 20261102) -> tuple[float, float] | None:
    """``by="problem"``: resample problems (a problem drawn twice is two problems).
    ``by="ticket"``: resample tickets inside each problem (descriptive)."""
    groups: dict[str, list[Point]] = defaultdict(list)
    for p in points:
        groups[p[0]].append(p)
    names = sorted(groups)
    if by == "problem" and len(names) < 2:
        return None  # one cluster: no uncertainty estimate, never a fake interval
    rng = random.Random(seed)
    stats = []
    for _ in range(n_boot):
        if by == "problem":
            sample = [(f"{name}#{i}", x, y) for i, name in enumerate(rng.choices(names, k=len(names)))
                      for _p, x, y in groups[name]]
        else:
            sample = [pt for name in names for pt in rng.choices(groups[name], k=len(groups[name]))]
        value = estimator(sample)
        if value is not None:
            stats.append(value)
    return _percentile_ci(stats)


def _estimate(points: Sequence[Point], estimator, *, transform=lambda v: v, **kw) -> dict:
    value = estimator(points) if points else None

    def ci(by: str):
        raw = bootstrap(points, estimator, by=by, **kw) if value is not None else None
        return [transform(raw[0]), transform(raw[1])] if raw else None

    return {"estimate": transform(value) if value is not None else None, "tickets": len(points),
            "problems": len({p[0] for p in points}),
            "ci95_problem_bootstrap": ci("problem"), "ci95_ticket_bootstrap": ci("ticket")}


def _log_points(tickets: Sequence[Mapping], field: str, keep=lambda t: True) -> list[Point]:
    return [(t["problem_id"], float(t["ticket_index"]), math.log(t[field])) for t in tickets
            if t.get(field) is not None and t[field] > 0 and keep(t)]


def _pct(v: float) -> float:
    return math.exp(v) - 1.0  # a log slope as a relative change per ticket


def _upper(est: Mapping) -> float | None:
    ci = est["ci95_problem_bootstrap"]
    return ci[1] if ci else None


def analyze(tickets: Sequence[Mapping], **kw) -> dict:
    """All preregistered long-horizon outcomes. Slopes are reported as relative change per ticket
    (−0.03 = the quantity falls by 3 % per ticket); ratios are B / A."""
    matched = [t for t in tickets if t["matched"]]
    ratio = _log_points(matched, "ratio")
    outside = _log_points(matched, "ratio_outside_test")
    h1 = _estimate(ratio, fe_slope, transform=_pct, **kw)
    h2 = _estimate([p for p, t in zip(ratio, matched) if t["late"]], mean_of_problem_means, transform=math.exp, **kw)
    h3 = _estimate(outside, fe_slope, transform=_pct, **kw)
    h3_cr = _estimate(_log_points(matched, "ratio_outside_test", lambda t: t["ticket_type"] == "CR"), fe_slope,
                      transform=_pct, **kw)
    types = sorted({t["ticket_type"] for t in matched})
    by_type = {ty: _estimate(_log_points(matched, "ratio", lambda t, ty=ty: t["ticket_type"] == ty),
                             mean_of_problem_means, transform=math.exp, **kw) for ty in types}
    growth = {}
    for arm, field in ((BASELINE, "cost_a"), (ATDD, "cost_b")):
        pts = [(t["problem_id"], float(t["ticket_index"]), math.log(t[field] / t["reference_churn"]))
               for t in tickets if t.get(field) and t.get("reference_churn")]
        growth[arm] = _estimate(pts, fe_slope, transform=_pct, **kw)

    # Where the fitted line reaches ratio 1 (mean of the per-problem intercepts). Extrapolation.
    crossover = None
    slope = fe_slope(ratio)
    if slope is not None and slope < 0:
        by: dict[str, list[Point]] = defaultdict(list)
        for p in ratio:
            by[p[0]].append(p)
        intercept = fmean(fmean(y for _, _, y in pts) - slope * fmean(x for _, x, _ in pts) for pts in by.values())
        crossover = -intercept / slope if intercept > 0 else 0.0

    def below(est: Mapping, bound: float) -> bool | None:
        up = _upper(est)
        return None if up is None else up < bound

    if below(h1, 0.0) is None:
        verdict = "not decidable: the preregistered interval needs at least two problems"
    elif below(h2, 1.0):
        verdict = "quality pays off within the tickets run (H2 upper bound < 1)"
    elif below(h1, 0.0) and below(h3, 0.0):
        verdict = "quality pays off but has not caught up (H1 and H3 intervals below 0); crossover is extrapolated"
    elif below(h1, 0.0):
        verdict = "dilution of the fixed overhead only (H1 interval below 0, H3 not)"
    else:
        verdict = "no narrowing shown (H1 interval contains 0 or is above it)"
    return {
        "tickets_seen": len(tickets), "tickets_matched": len(matched),
        "tickets_without_cost_in_an_arm": len(tickets) - len(matched),
        "h1_ratio_change_per_ticket": h1,
        "h2_late_ratio": h2,
        "h3_outside_test_ratio_change_per_ticket": h3,
        "h3_change_requests_only": h3_cr,
        "ratio_by_ticket_type": by_type,
        "normalized_cost_change_per_ticket": growth,
        "overall_ratio": _estimate(ratio, mean_of_problem_means, transform=math.exp, **kw),
        "crossover_ticket_extrapolated": crossover,
        "decision": verdict,
    }
