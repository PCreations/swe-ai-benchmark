"""Type checking and conversions."""
import re

from .errors import InvalidPipe


def type_str(t):
    if isinstance(t, tuple):
        return f"list[{type_str(t[1])}]"
    return t


def check_value(value, typ, what="value"):
    """Strict type check (with int->float widening). Returns the converted value."""
    if isinstance(typ, tuple):
        if not isinstance(value, list):
            raise InvalidPipe(f"{what}: expected {type_str(typ)}, got {fmt(value, safe=True)}")
        return [check_value(v, typ[1], what) for v in value]
    if typ == "int":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif typ == "float":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    elif typ == "bool":
        if isinstance(value, bool):
            return value
    elif typ == "string":
        if isinstance(value, str):
            return value
    raise InvalidPipe(f"{what}: expected {type_str(typ)}, got {fmt(value, safe=True)!r}")


def cast_dynamic(raw, typ, what="value"):
    """Cast an environment string into the given type."""
    if isinstance(typ, tuple):
        raise InvalidPipe(f"{what}: environment variables cannot be used for list types")
    s = str(raw).strip()
    try:
        if typ == "string":
            return str(raw)
        if typ == "int":
            try:
                return int(s)
            except ValueError:
                f = float(s)
                if f.is_integer():
                    return int(f)
                raise
        if typ == "float":
            return float(s)
        if typ == "bool":
            up = s.upper()
            if up in ("TRUE", "YES", "ON"):
                return True
            if up in ("FALSE", "NO", "OFF", ""):
                return False
            return float(s) != 0
    except ValueError:
        pass
    raise InvalidPipe(f"{what}: cannot convert {raw!r} to {type_str(typ)}")


def auto_cast(raw):
    s = raw.strip()
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?", s):
        return float(s)
    if s in ("TRUE", "FALSE"):
        return s == "TRUE"
    return raw


def fmt(value, safe=False):
    """Format a value as string (for concatenation / substitution)."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, list):
        if safe:
            return "[" + ", ".join(fmt(v, True) for v in value) + "]"
        raise InvalidPipe("lists cannot be converted to a string")
    if value is None:
        return ""
    return str(value)


def fmt_shell(value):
    if isinstance(value, list):
        return " ".join(fmt_shell(v) for v in value)
    return fmt(value)
