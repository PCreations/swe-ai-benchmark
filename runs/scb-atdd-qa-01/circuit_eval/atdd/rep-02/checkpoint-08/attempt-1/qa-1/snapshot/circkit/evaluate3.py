"""3-valued evaluation. Signals are (value, xmask) int pairs; X bits have value 0."""
import re

from .evaluate import _deps, _mask
from .circ import Call, Concat, Const, Ident, Index
from .errors import (
    InputValueParseError, InputWidthMismatchError, MissingInputError, UnknownInputError,
)
from .literals import parse_literal

_SIZED_BIN = re.compile(r"^([0-9]+)'[bB]([01xX_]*)$")


def parse_literal3(text):
    """Return (width, value, xmask); X only allowed in scalar and binary forms."""
    if text in ("x", "X"):
        return 1, 0, 1
    m = _SIZED_BIN.match(text)
    if m and any(c in "xX" for c in m.group(2)):
        width = int(m.group(1))
        digits = m.group(2).replace("_", "")
        if width < 1 or not digits:
            raise ValueError(f"invalid literal '{text}'")
        v, x = _bin_digits(digits)
        if (v | x) >= (1 << width):
            raise ValueError(f"value of literal '{text}' does not fit in {width} bit(s)")
        return width, v, x
    if text[:2].lower() == "0b":
        digits = text[2:].replace("_", "")
        if digits and all(c in "01xX" for c in digits) and any(c in "xX" for c in digits):
            v, x = _bin_digits(digits)
            return len(digits), v, x
    width, value = parse_literal(text)
    return width, value, 0


def _bin_digits(digits):
    v = x = 0
    for c in digits:
        v <<= 1
        x <<= 1
        if c in "xX":
            x |= 1
        elif c == "1":
            v |= 1
    return v, x


def parse_bit3(text, what):
    if text in ("0", "1"):
        return int(text), 0
    if text in ("x", "X"):
        return 0, 1
    raise InputValueParseError(f"invalid value '{text}' for {what} (expected 0, 1 or X)")


def _parse_input(text, what, width):
    try:
        lw, v, x = parse_literal3(text)
    except ValueError as e:
        raise InputValueParseError(f"invalid value '{text}' for {what}: {e}")
    if lw != width:
        raise InputWidthMismatchError(
            f"value '{text}' for {what} has width {lw}, but the input has width {width}")
    return v, x


def resolve_inputs3(circ, assignments, default=None, allow_extra=False):
    inputs = set(circ.inputs)
    values = {}
    for name, raw in assignments:
        if name not in inputs:
            try:
                parse_literal3(raw)
            except ValueError as e:
                raise InputValueParseError(f"invalid value '{raw}' for input '{name}': {e}")
            if allow_extra:
                continue
            raise UnknownInputError(f"unknown input '{name}'")
        values[name] = _parse_input(raw, f"input '{name}'", circ.width(name))
    missing = [n for n in sorted(inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): " + ", ".join(missing))
        dv, dx = default
        for n in missing:
            m = _mask(circ.width(n))
            values[n] = (m if dv else 0, m if dx else 0)
    return values


def evaluate3(circ, input_values):
    env = dict(input_values)

    def ev(expr):
        if isinstance(expr, Const):
            return expr.value, 0
        if isinstance(expr, Ident):
            return env[expr.name]
        if isinstance(expr, Index):
            lsb = circ.ranges[expr.name][1]
            sh = expr.lo - lsb
            m = _mask(expr.hi - expr.lo + 1)
            v, x = env[expr.name]
            return (v >> sh) & m, (x >> sh) & m
        if isinstance(expr, Concat):
            rv = rx = 0
            for item in expr.items:
                v, x = ev(item)
                rv = (rv << item.width) | v
                rx = (rx << item.width) | x
            return rv, rx
        op = expr.op
        m = _mask(expr.width)
        if op in ("MUX", "ITE"):
            sv, sx = ev(expr.args[0])
            a = ev(expr.args[1])
            b = ev(expr.args[2])
            if not sx:
                return a if sv else b
            x = a[1] | b[1] | (a[0] ^ b[0])
            return a[0] & ~x, x
        vals = [ev(a) for a in expr.args]
        if op == "BUF":
            return vals[0]
        if op == "NOT":
            v, x = vals[0]
            return ~v & ~x & m, x
        if op in ("AND", "NAND", "OR", "NOR"):
            ones = m if op in ("AND", "NAND") else 0
            zeros = 0 if op in ("AND", "NAND") else m
            for v, x in vals:
                k1 = v & ~x
                k0 = ~v & ~x & m
                if op in ("AND", "NAND"):
                    ones &= k1
                    zeros |= k0
                else:
                    ones |= k1
                    zeros &= k0
            x = m & ~(ones | zeros)
            if op in ("NAND", "NOR"):
                return zeros, x
            return ones, x
        if op in ("XOR", "XNOR"):
            rv = rx = 0
            for v, x in vals:
                rv ^= v
                rx |= x
            rv &= ~rx
            if op == "XNOR":
                rv = ~rv & ~rx & m
            return rv, rx
        if op == "EQ":
            (av, ax), (bv, bx) = vals
            known = ~(ax | bx)
            if (av ^ bv) & known:
                return 0, 0
            if ax | bx:
                return 0, 1
            return 1, 0
        aw = expr.args[0].width
        am = _mask(aw)
        v, x = vals[0]
        if op == "REDUCE_AND":
            if ~v & ~x & am:
                return 0, 0
            return (0, 1) if x else (1, 0)
        if op == "REDUCE_OR":
            if v & ~x:
                return 1, 0
            return (0, 1) if x else (0, 0)
        if op == "REDUCE_XOR":
            if x:
                return 0, 1
            return bin(v).count("1") & 1, 0
        raise AssertionError(f"unknown operator {op}")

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


def format_value3(val, width):
    v, x = val
    digits = "".join(
        "X" if (x >> i) & 1 else str((v >> i) & 1) for i in range(width - 1, -1, -1))
    return digits if width == 1 else "0b" + digits
