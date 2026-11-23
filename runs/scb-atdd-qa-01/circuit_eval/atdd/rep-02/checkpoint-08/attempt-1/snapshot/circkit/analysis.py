"""Structural analysis: stats, lint warnings and DOT export."""
import itertools

from .circ import Call, Concat, Const, Ident, Index
from .errors import UndefinedNameError
from .evaluate import eval_expr

# Histogram categories (ITE is an alias of MUX).
HIST_CATEGORIES = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT", "OR",
                   "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def deps(expr, out=None):
    """All referenced signal names in expr, with duplicates, in source order."""
    if out is None:
        out = []
    if isinstance(expr, (Ident, Index)):
        out.append(expr.name)
    elif isinstance(expr, Call):
        for a in expr.args:
            deps(a, out)
    elif isinstance(expr, Concat):
        for a in expr.items:
            deps(a, out)
    return out


def category(expr):
    if isinstance(expr, (Ident, Index, Const)):
        return "BUF"
    if isinstance(expr, Concat):
        return "CONCAT"
    op = expr.op.upper()
    return "MUX" if op == "ITE" else op


def topo_order(circ):
    """Assigned signals in dependency order (circuit is validated acyclic)."""
    order, done = [], set(circ.inputs)
    for root in circ.assigns:
        if root in done:
            continue
        stack = [(root, False)]
        while stack:
            node, expanded = stack.pop()
            if node in done:
                continue
            if expanded:
                done.add(node)
                order.append(node)
                continue
            stack.append((node, True))
            for d in deps(circ.assigns[node].expr):
                if d not in done:
                    stack.append((d, False))
    return order


def backward_cone(circ, roots):
    seen, stack = set(), list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in circ.assigns:
            stack.extend(deps(circ.assigns[n].expr))
    return seen


def stats(circ):
    hist = {k: 0 for k in HIST_CATEGORIES}
    edges = 0
    level = {n: 0 for n in circ.inputs}
    for name in topo_order(circ):
        expr = circ.assigns[name].expr
        ds = deps(expr)
        edges += len(ds)
        level[name] = 1 + max((level[d] for d in ds), default=0)
        cat = category(expr)
        hist[cat] = hist.get(cat, 0) + 1
    depth = max((level.get(o, 0) for o in circ.outputs), default=0)
    return {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len(circ.wires),
        "assignments_count": len(circ.assigns),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }


def _format_const(value, width):
    if width == 1:
        return str(value)
    return "0b" + format(value, "b").zfill(width)


def lint(circ, max_bits=16):
    warnings = []
    used = backward_cone(circ, circ.outputs)
    for n in circ.inputs:
        if n not in used:
            warnings.append({"type": "UnusedInputWarning", "name": n,
                             "message": f"input '{n}' is not used by any output"})
    total = sum(circ.width(n) for n in circ.inputs)
    if total > max_bits:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": f"constant output check skipped: {total} input bits "
                       f"exceeds limit {max_bits}"})
    else:
        warnings.extend(_constant_outputs(circ))
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    return warnings


def _constant_outputs(circ):
    outputs = sorted(circ.outputs)
    order = [n for n in topo_order(circ) if n in backward_cone(circ, outputs)]
    exprs = [(n, circ.assigns[n].expr) for n in order]
    inputs = list(circ.inputs)
    widths = [circ.width(n) for n in inputs]
    first = None
    candidates = set(outputs)
    for combo in itertools.product(*[range(1 << w) for w in widths]):
        env = dict(zip(inputs, combo))
        for n, e in exprs:
            env[n] = eval_expr(circ, env, e)
        if first is None:
            first = {o: env[o] for o in outputs}
        else:
            for o in list(candidates):
                if env[o] != first[o]:
                    candidates.discard(o)
            if not candidates:
                break
    return [{"type": "ConstantOutputWarning", "name": o,
             "message": f"output '{o}' is constant",
             "value": _format_const(first[o], circ.width(o))}
            for o in sorted(candidates)]


def _label(circ, name):
    msb, lsb = circ.ranges[name]
    if circ.width(name) == 1 and msb == lsb == 0 and not _is_vector(circ, name):
        return name
    return f"{name}[{msb}:{lsb}]"


def _is_vector(circ, name):
    vec = getattr(circ, "vectors", None)
    if vec is not None:
        return name in vec
    return circ.ranges[name] != (0, 0)


def _q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def to_dot(circ, cone=None):
    if cone is not None:
        outs = set(circ.outputs)
        for c in cone:
            if c not in outs:
                raise UndefinedNameError(f"unknown output: {c}")
        keep = backward_cone(circ, cone)
    else:
        keep = None
    inputs = set(circ.inputs)

    def nid(n):
        return ("in:" if n in inputs else "sig:") + n

    lines = set()
    for n in list(circ.inputs) + list(circ.outputs) + list(circ.wires):
        if keep is not None and n not in keep:
            continue
        lines.add(f"  {_q(nid(n))} [label={_q(_label(circ, n))}];")
    for lhs, asg in circ.assigns.items():
        if keep is not None and lhs not in keep:
            continue
        op = "op:" + lhs
        lines.add(f"  {_q(op)} [label={_q(category(asg.expr))}];")
        for d in deps(asg.expr):
            lines.add(f"  {_q(nid(d))} -> {_q(op)};")
        lines.add(f"  {_q(op)} -> {_q(nid(lhs))};")
    return "digraph circopt {\n" + "\n".join(sorted(lines)) + "\n}\n"
