"""Typed values: type checking, casting and string conversion."""
from .errors import InvalidPipe

SCALAR_TYPES = ("string", "int", "float", "bool")


def type_name(t):
    if isinstance(t, tuple):
        return "list[%s]" % (type_name(t[1]) if t[1] is not None else "any")
    return t


def value_type_name(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "list"
    return type(v).__name__


def check_value(v, t, what="value"):
    """Validate ``v`` against type ``t`` returning the (possibly coerced) value."""
    if t is None:
        return v
    if isinstance(t, tuple):  # ('list', inner)
        if not isinstance(v, list):
            raise InvalidPipe("type mismatch for %s: expected %s, got %s"
                              % (what, type_name(t), value_type_name(v)))
        return [check_value(x, t[1], what) for x in v]
    if t == "int":
        if isinstance(v, int) and not isinstance(v, bool):
            return v
    elif t == "float":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    elif t == "bool":
        if isinstance(v, bool):
            return v
    elif t == "string":
        if isinstance(v, str):
            return v
    raise InvalidPipe("type mismatch for %s: expected %s, got %s"
                      % (what, type_name(t), value_type_name(v)))


TRUE_STRS = ("TRUE", "YES", "ON", "Y", "T")
FALSE_STRS = ("FALSE", "NO", "OFF", "N", "F", "")


def cast_env(s, t, what="value"):
    """Dynamically cast an environment string to type ``t``."""
    if isinstance(t, tuple):
        raise InvalidPipe("type mismatch for %s: environment variables cannot be "
                          "used as list values" % what)
    raw = s.strip()
    try:
        if t == "string":
            return s
        if t == "int":
            try:
                return int(raw)
            except ValueError:
                f = float(raw)
                if f.is_integer():
                    return int(f)
                raise
        if t == "float":
            return float(raw)
        if t == "bool":
            up = raw.upper()
            if up in TRUE_STRS:
                return True
            if up in FALSE_STRS:
                return False
            return float(raw) != 0
    except ValueError:
        pass
    raise InvalidPipe("type mismatch for %s: cannot convert %r to %s"
                      % (what, s, type_name(t)))


def to_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float, str)):
        return str(v) if not isinstance(v, float) else repr(v)
    if v is None:
        return ""
    raise InvalidPipe("cannot convert %s to a string" % value_type_name(v))


def to_shell_str(v):
    if isinstance(v, list):
        return " ".join(to_shell_str(x) for x in v)
    return to_str(v)
