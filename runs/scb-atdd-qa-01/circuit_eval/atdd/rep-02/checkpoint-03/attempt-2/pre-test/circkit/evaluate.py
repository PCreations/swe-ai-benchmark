"""Scalar 2-valued evaluation of a validated circuit."""
from .circ import Call, Const, Ident
from .errors import InputValueParseError, MissingInputError, UnknownInputError


def _reduce_xor(vals):
    r = 0
    for v in vals:
        r ^= v
    return r


OPS = {
    "NOT": lambda v: 1 - v[0],
    "BUF": lambda v: v[0],
    "AND": lambda v: int(all(v)),
    "OR": lambda v: int(any(v)),
    "XOR": _reduce_xor,
    "NAND": lambda v: 1 - int(all(v)),
    "NOR": lambda v: 1 - int(any(v)),
    "XNOR": lambda v: 1 - _reduce_xor(v),
}


def parse_bit(text, what):
    if text in ("0", "1"):
        return int(text)
    raise InputValueParseError(f"invalid value '{text}' for {what} (expected 0 or 1)")


def resolve_inputs(circ, assignments, default=None, allow_extra=False):
    """assignments: list of (name, raw_value). Returns dict name -> bit."""
    inputs = set(circ.inputs)
    values = {}
    for name, raw in assignments:
        bit = parse_bit(raw, f"input '{name}'")
        if name not in inputs:
            if allow_extra:
                continue
            raise UnknownInputError(f"unknown input '{name}'")
        values[name] = bit
    missing = [n for n in sorted(inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): " + ", ".join(missing))
        for n in missing:
            values[n] = default
    return values


def _deps(expr, out):
    if isinstance(expr, Ident):
        out.append(expr.name)
    elif isinstance(expr, Call):
        for a in expr.args:
            _deps(a, out)
    return out


def evaluate(circ, input_values):
    """Return dict signal -> bit for every signal in the circuit."""
    env = dict(input_values)

    def ev(expr):
        if isinstance(expr, Const):
            return expr.value
        if isinstance(expr, Ident):
            return env[expr.name]
        return OPS[expr.op]([ev(a) for a in expr.args])

    for root in circ.assigns:
        if root in env:
            continue
        stack = [root]
        while stack:
            node = stack[-1]
            if node in env:
                stack.pop()
                continue
            pending = [d for d in _deps(circ.assigns[node].expr, []) if d not in env]
            if pending:
                stack.extend(pending)
                continue
            env[node] = ev(circ.assigns[node].expr)
            stack.pop()
    return env
