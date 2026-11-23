"""2-valued evaluation of a validated circuit (values are ints, bit 0 = lsb)."""
from .circ import Call, Concat, Const, Ident, Index
from .errors import (
    InputValueParseError, InputWidthMismatchError, MissingInputError, UnknownInputError,
)
from .literals import parse_literal


def _mask(width):
    return (1 << width) - 1


def parse_bit(text, what):
    if text in ("0", "1"):
        return int(text)
    raise InputValueParseError(f"invalid value '{text}' for {what} (expected 0 or 1)")


def parse_input_value(text, what, width):
    try:
        lw, value = parse_literal(text)
    except ValueError as e:
        raise InputValueParseError(f"invalid value '{text}' for {what}: {e}")
    if lw != width:
        raise InputWidthMismatchError(
            f"value '{text}' for {what} has width {lw}, but the input has width {width}")
    return value


def resolve_inputs(circ, assignments, default=None, allow_extra=False):
    """assignments: list of (name, raw_value). Returns dict name -> int value."""
    inputs = set(circ.inputs)
    values = {}
    for name, raw in assignments:
        if name not in inputs:
            try:
                parse_literal(raw)
            except ValueError as e:
                raise InputValueParseError(f"invalid value '{raw}' for input '{name}': {e}")
            if allow_extra:
                continue
            raise UnknownInputError(f"unknown input '{name}'")
        values[name] = parse_input_value(raw, f"input '{name}'", circ.width(name))
    missing = [n for n in sorted(inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): " + ", ".join(missing))
        for n in missing:
            values[n] = _mask(circ.width(n)) if default else 0
    return values


def _deps(expr, out):
    if isinstance(expr, (Ident, Index)):
        out.append(expr.name)
    elif isinstance(expr, Call):
        for a in expr.args:
            _deps(a, out)
    elif isinstance(expr, Concat):
        for a in expr.items:
            _deps(a, out)
    return out


def eval_expr(circ, env, expr):
    """Evaluate one expression given values of the signals it references."""
    def ev(expr):
        if isinstance(expr, Const):
            return expr.value
        if isinstance(expr, Ident):
            return env[expr.name]
        if isinstance(expr, Index):
            lsb = circ.ranges[expr.name][1]
            return (env[expr.name] >> (expr.lo - lsb)) & _mask(expr.hi - expr.lo + 1)
        if isinstance(expr, Concat):
            r = 0
            for item in expr.items:
                r = (r << item.width) | ev(item)
            return r
        op = expr.op
        m = _mask(expr.width)
        if op in ("MUX", "ITE"):
            return ev(expr.args[1]) if ev(expr.args[0]) else ev(expr.args[2])
        vals = [ev(a) for a in expr.args]
        if op == "BUF":
            return vals[0]
        if op == "NOT":
            return ~vals[0] & m
        if op in ("AND", "NAND"):
            r = m
            for v in vals:
                r &= v
            return r if op == "AND" else ~r & m
        if op in ("OR", "NOR"):
            r = 0
            for v in vals:
                r |= v
            return r if op == "OR" else ~r & m
        if op in ("XOR", "XNOR"):
            r = 0
            for v in vals:
                r ^= v
            return r if op == "XOR" else ~r & m
        if op == "EQ":
            return int(vals[0] == vals[1])
        aw = expr.args[0].width
        if op == "REDUCE_AND":
            return int(vals[0] == _mask(aw))
        if op == "REDUCE_OR":
            return int(vals[0] != 0)
        if op == "REDUCE_XOR":
            return bin(vals[0]).count("1") & 1
        raise AssertionError(f"unknown operator {op}")

    return ev(expr)


def evaluate(circ, input_values):
    """Return dict signal -> int value for every signal in the circuit."""
    env = dict(input_values)

    def ev(expr):
        return eval_expr(circ, env, expr)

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
