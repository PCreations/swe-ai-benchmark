"""Compression optimiser: cheapest ore/gas purchases that reprocess into targets."""
import math

INF = float("inf")
VARIANT_MULTS = [("base", 1.0), ("plus5", 1.05), ("plus10", 1.10), ("plus15", 1.15)]


class Infeasible(Exception):
    pass


# ------------------------------------------------------------------ LP solver
def solve_lp(A, t, c, u):
    """min c.x  s.t.  A x >= t,  0 <= x <= u   (bounded-variable simplex).

    A: m rows of n coefficients (>= 0), t: m targets (> 0), c: n costs,
    u: n finite upper bounds. Returns x or raises Infeasible.
    """
    m, n = len(A), len(c)
    N = n + 2 * m
    T = []
    for i in range(m):
        row = list(A[i]) + [0.0] * (2 * m)
        row[n + i] = -1.0          # surplus
        row[n + m + i] = 1.0       # artificial
        T.append(row)
    ub = list(u) + [INF] * (2 * m)
    at_upper = [False] * N
    basis = [n + m + i for i in range(m)]
    in_basis = [False] * N
    for b in basis:
        in_basis[b] = True
    xb = [float(v) for v in t]

    def run(cost, allowed):
        bland = False
        for _ in range(200000):
            cb = [cost[b] for b in basis]
            best_j, best_score, best_dir = -1, 0.0, 0
            for j in range(N):
                if in_basis[j] or not allowed[j]:
                    continue
                d = cost[j]
                for i in range(m):
                    tij = T[i][j]
                    if tij:
                        d -= cb[i] * tij
                tol = 1e-9 * max(1.0, abs(cost[j]))
                if not at_upper[j] and d < -tol:
                    direction = 1
                elif at_upper[j] and d > tol:
                    direction = -1
                else:
                    continue
                if bland:
                    best_j, best_dir = j, direction
                    break
                if abs(d) > best_score:
                    best_j, best_score, best_dir = j, abs(d), direction
            if best_j < 0:
                return
            j, direction = best_j, best_dir
            theta = ub[j]
            leave, leave_upper = -1, False
            for i in range(m):
                alpha = T[i][j] * direction
                if alpha > 1e-12:
                    lim = max(xb[i], 0.0) / alpha
                    up = False
                elif alpha < -1e-12 and ub[basis[i]] < INF:
                    lim = max(ub[basis[i]] - xb[i], 0.0) / -alpha
                    up = True
                else:
                    continue
                if lim < theta or (leave >= 0 and lim == theta and basis[i] < basis[leave]):
                    theta, leave, leave_upper = lim, i, up
            if theta == INF:
                raise RuntimeError("unbounded LP")
            bland = theta <= 1e-12
            for i in range(m):
                xb[i] -= T[i][j] * direction * theta
            if leave < 0:
                at_upper[j] = not at_upper[j]
                continue
            start = ub[j] if at_upper[j] else 0.0
            newval = start + direction * theta
            out = basis[leave]
            in_basis[out] = False
            at_upper[out] = leave_upper
            piv = T[leave][j]
            prow = [v / piv for v in T[leave]]
            T[leave] = prow
            for i in range(m):
                if i != leave:
                    f = T[i][j]
                    if f:
                        row = T[i]
                        T[i] = [a - f * b for a, b in zip(row, prow)]
            basis[leave] = j
            in_basis[j] = True
            xb[leave] = newval
        raise RuntimeError("simplex iteration limit")

    phase1 = [0.0] * (n + m) + [1.0] * m
    run(phase1, [True] * N)
    infeas = sum(xb[i] for i in range(m) if basis[i] >= n + m)
    if infeas > 1e-7 * max(1.0, max(t)):
        raise Infeasible()
    for k in range(n + m, N):
        ub[k] = 0.0
    run(list(c) + [0.0] * (2 * m), [True] * (n + m) + [False] * m)
    x = [ub[j] if at_upper[j] else 0.0 for j in range(n)]
    for i, b in enumerate(basis):
        if b < n:
            x[b] = min(max(xb[i], 0.0), ub[b])
    return x


# ----------------------------------------------------------------- variants
def variant_of(data):
    """type_id -> variant key for every ore type with reprocessing materials."""
    buckets = {}
    for tid, mats in data.materials.items():
        if data.kind.get(tid) != "ore":
            continue
        key = (data.group.get(tid), frozenset(m for m, _ in mats))
        buckets.setdefault(key, []).append(tid)
    out = {}
    for tids in buckets.values():
        totals = {t: sum(q for _, q in data.materials[t]) for t in tids}
        base = min(totals.values())
        for t in tids:
            ratio = totals[t] / base if base else 1.0
            out[t] = min(VARIANT_MULTS, key=lambda kv: abs(kv[1] - ratio))[0]
    return out


# ---------------------------------------------------------------- optimiser
class Candidate:
    def __init__(self, tid, portion, unit_volume, kind, eff, mats, orders):
        self.tid = tid
        self.portion = portion
        self.unit_volume = unit_volume
        self.kind = kind
        self.eff = eff
        self.mats = mats                    # [(material, qty per portion)]
        self.orders = orders                # sorted [(price, units, order)]
        self.max_portions = sum(u for _, u, _ in orders) // portion

    def yields(self, portions):
        return {m: math.floor(portions * q * self.eff + 1e-9) for m, q in self.mats}

    def item_cost(self, portions):
        left = portions * self.portion
        total = 0.0
        for price, units, _ in self.orders:
            if left <= 0:
                break
            take = min(units, left)
            total += take * price
            left -= take
        return total


def optimise(cands, targets, cost_per_m3, tax):
    """Return {tid: portions} minimising items + shipping + tax."""
    mats = sorted(targets)
    cols = []  # (cand index, upper bound in portions, cost per portion)
    for ci, c in enumerate(cands):
        cap = c.max_portions
        used = 0.0
        ship = c.portion * c.unit_volume * cost_per_m3
        for price, units, _ in c.orders:
            if used >= cap:
                break
            amt = min(units / c.portion, cap - used)
            if amt <= 0:
                continue
            cols.append((ci, amt, price * c.portion * (1 + tax) + ship))
            used += amt
    rate = [{m: q * c.eff for m, q in c.mats} for c in cands]
    A = [[rate[ci].get(m, 0.0) for ci, _, _ in cols] for m in mats]
    t = [float(targets[m]) for m in mats]
    for i, m in enumerate(mats):
        if not any(A[i]):
            raise Infeasible()
    x = solve_lp(A, t, [k for _, _, k in cols], [u for _, u, _ in cols])

    frac = [0.0] * len(cands)
    for (ci, _, _), v in zip(cols, x):
        frac[ci] += v
    P = [min(c.max_portions, max(0, math.ceil(f - 1e-7))) for c, f in zip(cands, frac)]

    def total_cost(ci, p):
        c = cands[ci]
        return (c.item_cost(p) * (1 + tax)
                + p * c.portion * c.unit_volume * cost_per_m3)

    def produced():
        out = {}
        for ci, c in enumerate(cands):
            if P[ci]:
                for m, q in c.yields(P[ci]).items():
                    out[m] = out.get(m, 0) + q
        return out

    def deficits():
        got = produced()
        return {m: targets[m] - got.get(m, 0) for m in mats if got.get(m, 0) < targets[m]}

    # repair: integer rounding / flooring can leave small shortfalls
    for _ in range(10000):
        d = deficits()
        if not d:
            break
        best = None
        for ci, c in enumerate(cands):
            if P[ci] >= c.max_portions:
                continue
            cover = sum(min(rate[ci].get(m, 0.0), d[m]) for m in d)
            if cover <= 0:
                continue
            score = (total_cost(ci, P[ci] + 1) - total_cost(ci, P[ci])) / cover
            if best is None or score < best[0]:
                best = (score, ci)
        if best is None:
            raise Infeasible()
        P[best[1]] += 1
    else:
        raise Infeasible()

    # prune: drop portions that are not needed, most expensive marginal first
    changed = True
    while changed:
        changed = False
        order = sorted((ci for ci in range(len(cands)) if P[ci] > 0),
                       key=lambda ci: -(total_cost(ci, P[ci]) - total_cost(ci, P[ci] - 1)))
        for ci in order:
            orig = P[ci]
            lo, hi = 0, orig   # find the largest removable count
            while lo < hi:
                mid = (lo + hi + 1) // 2
                P[ci] = orig - mid
                if deficits():
                    hi = mid - 1
                else:
                    lo = mid
            P[ci] = orig - lo
            if lo:
                changed = True
    return {cands[ci].tid: P[ci] for ci in range(len(cands)) if P[ci] > 0}
