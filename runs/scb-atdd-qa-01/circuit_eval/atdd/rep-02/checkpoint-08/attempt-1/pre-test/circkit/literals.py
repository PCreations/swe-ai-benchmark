"""Literal parsing and value formatting shared by .circ files and runtime inputs."""
import re

_SIZED = re.compile(r"^([0-9]+)'([bBhHdD])(.*)$")
_DIGITS = {"b": "01", "h": "0123456789abcdefABCDEF", "d": "0123456789"}
_BASE = {"b": 2, "h": 16, "d": 10}


def parse_literal(text):
    """Return (width, value) for a literal, or raise ValueError with a message."""
    if text in ("0", "1"):
        return 1, int(text)
    m = _SIZED.match(text)
    if m:
        width = int(m.group(1))
        base = m.group(2).lower()
        digits = m.group(3).replace("_", "")
        if width < 1:
            raise ValueError(f"literal '{text}' must have a width of at least 1")
        if not digits or any(c not in _DIGITS[base] for c in digits):
            raise ValueError(f"invalid digits in literal '{text}'")
        value = int(digits, _BASE[base])
        if value >= (1 << width):
            raise ValueError(f"value of literal '{text}' does not fit in {width} bit(s)")
        return width, value
    low = text[:2].lower()
    if low in ("0b", "0x"):
        base = "b" if low == "0b" else "h"
        digits = text[2:].replace("_", "")
        if not digits or any(c not in _DIGITS[base] for c in digits):
            raise ValueError(f"invalid literal '{text}'")
        width = len(digits) * (1 if base == "b" else 4)
        return width, int(digits, _BASE[base])
    raise ValueError(f"invalid literal '{text}'")


def format_value(value, width, radix):
    if width == 1:
        return str(value)
    if radix == "hex":
        return "0x" + format(value, f"0{(width + 3) // 4}x")
    if radix == "dec":
        return str(value)
    return "0b" + format(value, f"0{width}b")
