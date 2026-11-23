"""Standard-library solver for the ore compression problem.

Problem: choose an integer number of portions n_c for each candidate c to

    minimise   sum_c f_c(n_c)
    subject to sum_c n_c * y_c[m] >= T[m]   for every target material m
               0 <= n_c <= cap_c

where f_c is convex piecewise linear (order book sorted by price plus a
linear shipping/tax term).  The LP relaxation is solved with a bounded
variable primal simplex; integrality is obtained by branch and bound on n_c.
"""
import math
import time

EPS = 1e-9


# ------------------------------------------------------------------ LP

def solve_lp(costs, rows, rhs, ub):
    """min c.x  s.t. rows[i].x >= rhs[i], 0 <= x <= ub.

    ``rows`` is a list of dense lists (m x n).  Returns (status, x, obj) where
    status is 'optimal' or 'infeasible'."""
    m = len(rows)
    n = len(costs)
    if m == 0:
        return "optimal", [0.0] * n, 0.0
    # Columns: x (n), surplus (m, coefficient -1), artificial (m, +1).
    ncol = n + 2 * m
    cols = []
    for j in range(n):
        cols.append([rows[i][j] for i in range(m)])
    for i in range(m):
        c = [0.0] * m
        c[i] = -1.0
        cols.append(c)
    for i in range(m):
        c = [0.0] * m
        c[i] = 1.0
        cols.append(c)
    sparse = [[(k, v) for k, v in enumerate(col) if v] for col in cols]
    upper = list(ub) + [math.inf] * m + [math.inf] * m
    x = [0.0] * ncol
    at_upper = [False] * ncol
    basis = [n + m + i for i in range(m)]
    binv = [[1.0 if r == c else 0.0 for c in range(m)] for r in range(m)]
    for i in range(m):
        x[n + m + i] = rhs[i]
    scale = max([abs(v) for v in rhs] + [1.0])

    def run(cost, max_iter=20000):
        in_basis = set(basis)
        it = 0
        while True:
            it += 1
            if it > max_iter:
                return
            y = [0.0] * m
            for r in range(m):
                cb = cost[basis[r]]
                if cb:
                    row = binv[r]
                    for k in range(m):
                        y[k] += cb * row[k]
            bland = it > 2000
            enter = -1
            best = 0.0
            cmax = max(1.0, max(abs(v) for v in cost))
            tol = 1e-11 * cmax
            for j in range(ncol):
                if j in in_basis or upper[j] <= 0:
                    continue
                d = cost[j]
                for k, v in sparse[j]:
                    d -= y[k] * v
                if not at_upper[j] and d < -tol:
                    score = -d
                elif at_upper[j] and d > tol:
                    score = d
                else:
                    continue
                if bland:
                    enter = j
                    break
                if score > best:
                    best, enter = score, j
            if enter < 0:
                return
            col = cols[enter]
            sp = sparse[enter]
            alpha = [sum(binv[r][k] * v for k, v in sp) for r in range(m)]
            sign = -1.0 if at_upper[enter] else 1.0
            # x_B(t) = x_B - sign * alpha * t
            t_max = upper[enter]
            leave = -1
            leave_to_upper = False
            for r in range(m):
                a = sign * alpha[r]
                b = basis[r]
                if a > 1e-12:
                    t = max(x[b], 0.0) / a
                    if t < t_max:
                        t_max, leave, leave_to_upper = t, r, False
                elif a < -1e-12 and not math.isinf(upper[b]):
                    t = max(upper[b] - x[b], 0.0) / -a
                    if t < t_max:
                        t_max, leave, leave_to_upper = t, r, True
            if math.isinf(t_max):
                return  # unbounded; cannot happen with non-negative costs
            for r in range(m):
                x[basis[r]] -= sign * alpha[r] * t_max
            x[enter] += sign * t_max
            if leave < 0:
                at_upper[enter] = not at_upper[enter]
                continue
            out = basis[leave]
            x[out] = upper[out] if leave_to_upper else 0.0
            at_upper[out] = leave_to_upper
            at_upper[enter] = False
            # pivot
            piv = alpha[leave]
            prow = [v / piv for v in binv[leave]]
            for r in range(m):
                if r == leave:
                    continue
                f = alpha[r]
                if f:
                    row = binv[r]
                    for k in range(m):
                        row[k] -= f * prow[k]
            binv[leave] = prow
            in_basis.discard(out)
            in_basis.add(enter)
            basis[leave] = enter

    phase1 = [0.0] * (n + m) + [1.0] * m
    run(phase1)
    infeas = sum(max(x[n + m + i], 0.0) for i in range(m))
    if infeas > 1e-7 * scale:
        return "infeasible", None, None
    for i in range(m):
        upper[n + m + i] = 0.0
        if n + m + i not in basis:
            x[n + m + i] = 0.0
    phase2 = list(costs) + [0.0] * (2 * m)
    run(phase2)
    sol = [min(max(v, 0.0), u) for v, u in zip(x[:n], ub)]
    return "optimal", sol, sum(c * v for c, v in zip(costs, sol))


# ------------------------------------------------------------ candidates

class Candidate:
    """Convex cost curve over portions.

    ``segments``: list of (price_per_portion, portions_available) sorted by
    price (portions may be fractional; only integer totals are used)."""

    def __init__(self, key, yields, segments, cap):
        self.key = key
        self.yields = yields      # {material: yield per portion (float)}
        self.segments = segments
        self.cap = cap            # integer max portions

    def cost(self, n):
        total = 0.0
        left = n
        for price, avail in self.segments:
            if left <= 0:
                break
            take = min(avail, left)
            total += take * price
            left -= take
        return total

    def window(self, lo, hi):
        """Segments covering portions lo..hi."""
        out = []
        pos = 0.0
        for price, avail in self.segments:
            start, end = pos, pos + avail
            pos = end
            a, b = max(start, lo), min(end, hi)
            if b > a + 1e-12:
                out.append((price, b - a))
        return out


def _node_lp(cands, targets, lo, hi):
    mats = list(targets)
    need = {}
    for mname in mats:
        need[mname] = targets[mname] - sum(c.yields.get(mname, 0.0) * lo[i]
                                           for i, c in enumerate(cands))
    active = [mname for mname in mats if need[mname] > 1e-9]
    var_owner, costs, ub = [], [], []
    for i, c in enumerate(cands):
        for price, avail in c.window(lo[i], hi[i]):
            var_owner.append(i)
            costs.append(price)
            ub.append(avail)
    rows = [[cands[i].yields.get(mname, 0.0) for i in var_owner] for mname in active]
    status, xs, obj = solve_lp(costs, rows, [need[mn] for mn in active], ub)
    if status != "optimal":
        return None, None
    n = [float(v) for v in lo]
    for v, i in zip(xs, var_owner):
        n[i] += v
    base = sum(c.cost(lo[i]) for i, c in enumerate(cands))
    return n, base + obj


def item_yield(c, mname, n):
    """Yield of one bought item: floor applied once per item."""
    y = c.yields.get(mname, 0.0)
    if not y or n <= 0:
        return 0
    return int(math.floor(n * y + 1e-6))


def _deficits(cands, targets, n):
    out = {}
    for mname, t in targets.items():
        s = sum(item_yield(c, mname, n[i]) for i, c in enumerate(cands))
        if s < t:
            out[mname] = t - s
    return out


def _feasible(cands, targets, n):
    return not _deficits(cands, targets, n)


def _repair(cands, targets, n, hi):
    """Add portions until per-item floored yields meet every target."""
    n = list(n)
    for _ in range(100000):
        deficit = _deficits(cands, targets, n)
        if not deficit:
            return n
        best, best_i = None, -1
        for i, c in enumerate(cands):
            if n[i] >= hi[i]:
                continue
            gain = sum(min(c.yields.get(m, 0.0), d) for m, d in deficit.items())
            if gain <= 0:
                continue
            marginal = c.cost(n[i] + 1) - c.cost(n[i])
            score = marginal / gain
            if best is None or score < best:
                best, best_i = score, i
        if best_i < 0:
            return None
        n[best_i] += 1
    return None


def _total(cands, n):
    return sum(c.cost(n[i]) for i, c in enumerate(cands))


def _improve(cands, targets, n):
    """Greedy local improvement: drop portions while staying feasible."""
    n = list(n)
    changed = True
    while changed:
        changed = False
        order = sorted(range(len(cands)),
                       key=lambda i: -(cands[i].cost(n[i]) - cands[i].cost(n[i] - 1))
                       if n[i] > 0 else 0)
        for i in order:
            if n[i] <= 0:
                continue
            # binary search largest reduction keeping feasibility
            lo_k, hi_k = 0, n[i]
            while lo_k < hi_k:
                mid = (lo_k + hi_k + 1) // 2
                n[i] -= mid
                ok = _feasible(cands, targets, n)
                n[i] += mid
                if ok:
                    lo_k = mid
                else:
                    hi_k = mid - 1
            if lo_k > 0:
                n[i] -= lo_k
                changed = True
    return n


def solve(cands, targets, time_limit=12.0, node_limit=20000):
    """Returns integer portions per candidate, or None if infeasible.

    Best-bound branch and bound on the number of portions per candidate."""
    import heapq
    lo0 = [0] * len(cands)
    hi0 = [c.cap for c in cands]
    if not _feasible(cands, targets, hi0):
        return None
    start = time.monotonic()
    best = {"n": None, "cost": math.inf}
    heap = []
    counter = [0]

    def gap_ok(bound):
        return bound >= best["cost"] - max(1e-9 * abs(best["cost"]), 1e-6)

    def evaluate(lo, hi):
        n, bound = _node_lp(cands, targets, lo, hi)
        if n is None or gap_ok(bound):
            return
        rounded = [min(int(math.ceil(v - 1e-7)), hi[i]) for i, v in enumerate(n)]
        rounded = _repair(cands, targets, rounded, hi)
        if rounded is not None:
            rounded = _improve(cands, targets, rounded)
            cst = _total(cands, rounded)
            if cst < best["cost"] - 1e-9:
                best["n"], best["cost"] = rounded, cst
        frac = [(abs(v - round(v)) * (cands[i].cost(math.ceil(v)) - cands[i].cost(math.floor(v))), i)
                for i, v in enumerate(n) if abs(v - round(v)) > 1e-7]
        if not frac or gap_ok(bound):
            return
        _, k = max(frac)
        counter[0] += 1
        heapq.heappush(heap, (bound, counter[0], lo, hi, math.floor(n[k]), k))

    evaluate(lo0, hi0)
    nodes = 0
    while heap:
        bound, _, lo, hi, f, k = heapq.heappop(heap)
        if gap_ok(bound):
            break
        nodes += 1
        if nodes > node_limit or time.monotonic() - start > time_limit:
            break
        up_lo = list(lo)
        up_lo[k] = f + 1
        evaluate(up_lo, hi)
        down_hi = list(hi)
        down_hi[k] = f
        evaluate(lo, down_hi)
    if best["n"] is None:
        return _improve(cands, targets, hi0)
    if not _feasible(cands, targets, best["n"]):
        return None
    return best["n"]
