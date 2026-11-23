"""Cone extraction, canonical writing, truth tables and equivalence checking."""
import heapq
import json
import random

from .analysis import backward_cone, deps
from .circ import Call, Concat, Const, Ident, Index
from .errors import (
    InputLimitExceeded, PortMismatchError, UndefinedNameError,
)
from .evaluate import evaluate
from .literals import format_value

ASSOCIATIVE = ("AND", "OR", "XOR")


# ---------------------------------------------------------------- formatting

def format_expr(expr):
    if isinstance(expr, Ident):
        return expr.name
    if isinstance(expr, Const):
        if expr.width == 1:
            return str(expr.value)
        return "0b" + format(expr.value, f"0{expr.width}b")
    if isinstance(expr, Index):
        if expr.is_bit:
            return f"{expr.name}[{expr.hi}]"
        return f"{expr.name}[{expr.hi}:{expr.lo}]"
    if isinstance(expr, Concat):
        return "{" + ", ".join(format_expr(e) for e in expr.items) + "}"
    if isinstance(expr, Call):
        op = expr.op.upper()
        if op in ASSOCIATIVE:
            flat = []
            _flatten(expr, op, flat)
            args = sorted(format_expr(a) for a in flat)
        else:
            args = [format_expr(a) for a in expr.args]
        return f"{op}(" + ", ".join(args) + ")"
    raise AssertionError(f"unknown expression {expr!r}")


def _flatten(expr, op, out):
    for a in expr.args:
        if isinstance(a, Call) and a.op.upper() == op:
            _flatten(a, op, out)
        else:
            out.append(a)


def _decl(circ, name):
    msb, lsb = circ.ranges[name]
    if (msb, lsb) == (0, 0):
        return name
    return f"{name}[{msb}:{lsb}]"


# ---------------------------------------------------------------- cone

def extract_cone(circ, outputs):
    """Return dict with sorted inputs/outputs/wires and ordered assignments."""
    for o in outputs:
        if o not in circ.outputs:
            raise UndefinedNameError(f"unknown output '{o}'")
    outs = sorted(set(outputs))
    needed = backward_cone(circ, outs)
    inputs = sorted(n for n in needed if n in circ.inputs)
    assigned = [n for n in needed if n in circ.assigns]
    wires = sorted(n for n in assigned if n not in outs)
    # dependency order, ties broken by LHS name (Kahn with a min-heap)
    aset = set(assigned)
    dep_map = {n: set(d for d in deps(circ.assigns[n].expr) if d in aset)
               for n in assigned}
    users = {n: [] for n in assigned}
    for n, ds in dep_map.items():
        for d in ds:
            users[d].append(n)
    pending = {n: len(ds) for n, ds in dep_map.items()}
    heap = [n for n, c in pending.items() if c == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            pending[u] -= 1
            if pending[u] == 0:
                heapq.heappush(heap, u)
    return {
        "inputs": inputs,
        "outputs": outs,
        "wires": wires,
        "assignments": [(n, format_expr(circ.assigns[n].expr)) for n in order],
    }


def write_circ_text(circ, cone):
    lines = ["input " + " ".join(_decl(circ, n) for n in cone["inputs"]),
             "output " + " ".join(_decl(circ, n) for n in cone["outputs"])]
    if cone["wires"]:
        lines.append("wire " + " ".join(_decl(circ, n) for n in cone["wires"]))
    lines.append("")
    lines.extend(f"{lhs} = {rhs}" for lhs, rhs in cone["assignments"])
    return "\n".join(lines) + "\n"


def write_json_text(circ, cone):
    def sig(n):
        msb, lsb = circ.ranges[n]
        return {"name": n, "msb": msb, "lsb": lsb}
    doc = {
        "format_version": 1,
        "inputs": [sig(n) for n in cone["inputs"]],
        "outputs": [sig(n) for n in cone["outputs"]],
        "wires": [sig(n) for n in cone["wires"]],
        "assignments": [{"lhs": l, "rhs": r} for l, r in cone["assignments"]],
    }
    return json.dumps(doc, indent=2) + "\n"


# ---------------------------------------------------------------- enumeration

def total_input_bits(circ):
    return sum(circ.width(n) for n in circ.inputs)


def assignment_from_counter(circ, names, counter):
    """Split counter into input values; first name holds the most significant bits."""
    values = {}
    for n in reversed(names):
        w = circ.width(n)
        values[n] = counter & ((1 << w) - 1)
        counter >>= w
    return values


def truth_table(circ, max_bits, radix):
    m = total_input_bits(circ)
    if m > max_bits:
        raise InputLimitExceeded(
            f"circuit has {m} input bits, exceeding --max-input-bits {max_bits}")
    ins = sorted(circ.inputs)
    outs = sorted(circ.outputs)
    rows = []
    for counter in range(1 << m):
        values = assignment_from_counter(circ, ins, counter)
        env = evaluate(circ, values)
        rows.append({
            "inputs": {n: format_value(values[n], circ.width(n), radix) for n in ins},
            "outputs": {n: format_value(env[n], circ.width(n), radix) for n in outs},
        })
    return ins, outs, rows


def truth_table_csv(ins, outs, rows):
    lines = [",".join(ins + outs)]
    for r in rows:
        lines.append(",".join([r["inputs"][n] for n in ins] +
                              [r["outputs"][n] for n in outs]))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- equivalence

def check_equiv(ca, cb, max_bits, trials, outputs, seed):
    if sorted((n, ca.ranges[n]) for n in ca.inputs) != \
            sorted((n, cb.ranges[n]) for n in cb.inputs):
        raise PortMismatchError("circuit inputs do not match (names and ranges)")
    if outputs is None:
        if sorted((n, ca.ranges[n]) for n in ca.outputs) != \
                sorted((n, cb.ranges[n]) for n in cb.outputs):
            raise PortMismatchError("circuit outputs do not match (names and ranges)")
        compared = sorted(ca.outputs)
    else:
        compared = sorted(set(outputs))
        for o in compared:
            if o not in ca.outputs or o not in cb.outputs:
                raise PortMismatchError(f"output '{o}' is not present in both circuits")
            if ca.ranges[o] != cb.ranges[o]:
                raise PortMismatchError(f"output '{o}' has different ranges")
    ins = sorted(ca.inputs)
    m = total_input_bits(ca)
    if m <= max_bits:
        method = "exhaustive"
        gen = (assignment_from_counter(ca, ins, c) for c in range(1 << m))
    else:
        method = "randomized"
        rng = random.Random(seed)

        def _rand():
            for _ in range(trials):
                yield {n: rng.getrandbits(ca.width(n)) for n in ins}
        gen = _rand()
    count = 0
    for values in gen:
        count += 1
        ea = evaluate(ca, values)
        eb = evaluate(cb, values)
        if any(ea[o] != eb[o] for o in compared):
            def sig(c, n, v):
                msb, lsb = c.ranges[n]
                return {"name": n, "msb": msb, "lsb": lsb,
                        "value": format_value(v, c.width(n), "bin")}
            return {
                "equivalent": False, "method": method, "comparisons": count,
                "counterexample": {
                    "inputs": [sig(ca, n, values[n]) for n in ins],
                    "outputs_compared": compared,
                    "a_outputs": [sig(ca, o, ea[o]) for o in compared],
                    "b_outputs": [sig(cb, o, eb[o]) for o in compared],
                },
            }
    return {"equivalent": True, "method": method, "comparisons": count}
