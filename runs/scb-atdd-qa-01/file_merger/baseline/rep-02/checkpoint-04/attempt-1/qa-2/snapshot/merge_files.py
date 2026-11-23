#!/usr/bin/env python3
"""Multi-format merger: merges CSV/TSV/JSONL/Parquet inputs, reconciles schemas,
sorts externally and writes a single CSV."""
import argparse
import csv
import datetime as _dt
import decimal as _decimal
import gzip
import heapq
import io
import json
import os
import pickle
import re
import shutil
import signal
import sys
import tempfile

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Highest priority first
PRIORITY = ("timestamp", "date", "bool", "int", "float", "string")
ALL_TYPES = frozenset(VALID_TYPES)

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


class MergeError(Exception):
    code = 1

    def __init__(self, msg, code=None):
        Exception.__init__(self, msg)
        if code is not None:
            self.code = code


# ---------------------------------------------------------------- parsing

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?"
    r"\s*(Z|z|UTC|[+-]\d{2}(?::?\d{2})?)?$"
)
_BOOL_TRUE = {"true", "1"}
_BOOL_FALSE = {"false", "0"}
_BOOL_INFER = {"true", "false", "1", "0"}
UTC = _dt.timezone.utc


def parse_int(s):
    s = s.strip()
    if not _INT_RE.match(s):
        raise ValueError
    return int(s)


def parse_float(s):
    s = s.strip()
    if not _FLOAT_RE.match(s):
        raise ValueError
    return float(s)


def parse_bool(s):
    v = s.strip().lower()
    if v in _BOOL_TRUE:
        return True
    if v in _BOOL_FALSE:
        return False
    raise ValueError


def parse_date(s):
    m = _DATE_RE.match(s.strip())
    if not m:
        raise ValueError
    return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _parse_ts_strict(s):
    m = _TS_RE.match(s.strip())
    if not m:
        raise ValueError
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = _dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0), micro)
    if tz is None or tz in ("Z", "z", "UTC"):
        tzinfo = UTC
    else:
        sign = 1 if tz[0] == "+" else -1
        body = tz[1:].replace(":", "")
        hh = int(body[:2])
        mm = int(body[2:4]) if len(body) > 2 else 0
        if hh > 23 or mm > 59:
            raise ValueError
        tzinfo = _dt.timezone(sign * _dt.timedelta(hours=hh, minutes=mm))
    return dt.replace(tzinfo=tzinfo).astimezone(UTC)


def parse_timestamp(s):
    try:
        return _parse_ts_strict(s)
    except ValueError:
        d = parse_date(s)  # date-only treated as midnight UTC
        return _dt.datetime(d.year, d.month, d.day, tzinfo=UTC)


def fmt_timestamp(dt):
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.microsecond:
        base += ".%06d" % dt.microsecond
    return base + "Z"


PARSERS = {
    "string": lambda s: s,
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}

FORMATTERS = {
    "string": lambda v: v,
    "int": str,
    "float": repr,
    "bool": lambda v: "true" if v else "false",
    "date": lambda v: v.isoformat(),
    "timestamp": fmt_timestamp,
}


def candidate_types(s):
    """Set of types a single non-null value is compatible with (for inference)."""
    t = s.strip()
    cands = {"string"}
    if t.lower() in _BOOL_INFER:
        cands.add("bool")
    if _INT_RE.match(t):
        cands.add("int")
        cands.add("float")
        return cands
    if _FLOAT_RE.match(t):
        try:
            float(t)
            cands.add("float")
        except ValueError:
            pass
        return cands
    if _DATE_RE.match(t):
        try:
            parse_date(t)
            cands.add("date")
        except ValueError:
            pass
        return cands
    if _TS_RE.match(t):
        try:
            _parse_ts_strict(t)
            cands.add("timestamp")
        except ValueError:
            pass
    return cands


def pick_type(cands):
    if cands is None:
        return None
    for t in PRIORITY:
        if t in cands:
            return t
    return "string"


# ---------------------------------------------------------------- errors

EXIT_GENERIC = 1
EXIT_USAGE = 2      # bad arguments, undetectable format, invalid schema file
EXIT_KEY = 3        # key column missing from resolved schema
EXIT_CAST = 4       # cast failure with --on-type-error=fail
EXIT_INPUT = 5      # malformed input / compression mismatch / IO errors
EXIT_NESTED = 6     # nested structures in JSONL / Parquet


class InputError(MergeError):
    code = EXIT_INPUT


# ---------------------------------------------------------------- typed values

INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1


def natural_str(v):
    """String rendering of a typed (JSONL/Parquet) value."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, _dt.datetime):
        return fmt_timestamp(_to_utc(v))
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, _dt.time):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, _decimal.Decimal):
        return str(v)
    return str(v)


def _to_utc(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def cast_typed(v, t):
    """Cast a typed value to target type t; raises ValueError on failure."""
    if isinstance(v, str):
        return PARSERS[t](v)
    if t == "string":
        return natural_str(v)
    if t == "int":
        if isinstance(v, bool):
            raise ValueError
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            if v == v and v not in (float("inf"), float("-inf")) and v.is_integer():
                return int(v)
            raise ValueError
        raise ValueError
    if t == "float":
        if _is_num(v):
            return float(v)
        raise ValueError
    if t == "bool":
        if isinstance(v, bool):
            return v
        if _is_num(v) and v in (0, 1):
            return bool(v)
        raise ValueError
    if t == "date":
        if isinstance(v, _dt.datetime):
            u = _to_utc(v)
            if (u.hour, u.minute, u.second, u.microsecond) == (0, 0, 0, 0):
                return u.date()
            raise ValueError
        if isinstance(v, _dt.date):
            return v
        raise ValueError
    if t == "timestamp":
        if isinstance(v, _dt.datetime):
            return _to_utc(v)
        if isinstance(v, _dt.date):
            return _dt.datetime(v.year, v.month, v.day, tzinfo=UTC)
        raise ValueError
    raise ValueError


def typed_candidates(v):
    """Inference candidates for a typed (non-null) value."""
    if isinstance(v, bool):
        return {"bool", "string"}
    if isinstance(v, int):
        return {"int", "float", "string"}
    if isinstance(v, float):
        return {"float", "string"}
    if isinstance(v, str):
        c = candidate_types(v)
        return {"string"} | (c & {"date", "timestamp"})
    if isinstance(v, _dt.datetime):
        return {"timestamp", "string"}
    if isinstance(v, _dt.date):
        return {"date", "timestamp", "string"}
    return {"string"}


DECLARED_CANDS = {
    "int": {"int", "float", "string"},
    "float": {"float", "string"},
    "bool": {"bool", "string"},
    "string": {"string"},
    "date": {"date", "timestamp", "string"},
    "timestamp": {"timestamp", "string"},
}


def norm_json_value(v):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, int):
        if INT64_MIN <= v <= INT64_MAX:
            return v
        return float(v)
    if isinstance(v, float):
        if v == v and v not in (float("inf"), float("-inf")) and v.is_integer() \
                and INT64_MIN <= v <= INT64_MAX:
            return int(v)
        return v
    raise TypeError


# ---------------------------------------------------------------- nested types
# Type representation: primitive -> str in VALID_TYPES; nested ->
#   ("struct", [(name, T), ...]) | ("array", T) | ("map", T) | ("json",)

JSON_T = ("json",)

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string", "list": "array", "json": "json",
    "struct": "json",
}


def is_primitive(t):
    return isinstance(t, str)


def type_name(t):
    if isinstance(t, str):
        return t
    if t[0] == "json":
        return "json"
    if t[0] == "struct":
        return "struct"
    if t[0] == "array":
        return "array<%s>" % type_name(t[1])
    return "map<string,%s>" % type_name(t[1])


def load_aliases(path):
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise MergeError("cannot read type alias file %s: %s" % (path, e), EXIT_USAGE)
    al = data.get("aliases") if isinstance(data, dict) else None
    if al is None and isinstance(data, dict) and data and \
            all(isinstance(v, (str, dict)) for v in data.values()):
        al = data
    if not isinstance(al, dict):
        raise MergeError("type alias file must contain an 'aliases' object", EXIT_USAGE)
    out = {}
    for k, v in al.items():
        if not isinstance(v, (str, dict)):
            raise MergeError("invalid alias target for %r" % k, EXIT_USAGE)
        out[k.strip().lower()] = v
    return out


def _split_type_args(s):
    parts, depth, cur = [], 0, []
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def fields_free_primitive(k):
    return isinstance(k, str) and k in VALID_TYPES


class TypeResolver(object):
    def __init__(self, aliases):
        self.aliases = aliases
        for name in sorted(aliases):
            spec = aliases[name]
            if isinstance(spec, str) and "<" not in spec:
                self._resolve_name(spec, (name,))
            else:
                self.resolve(spec, (name,))

    def err(self, msg):
        return MergeError(msg, EXIT_USAGE)

    def resolve(self, spec, stack=()):
        if isinstance(spec, str):
            return self._resolve_str(spec, stack)
        if isinstance(spec, dict):
            return self._resolve_dict(spec, stack)
        raise self.err("invalid type specification %r" % (spec,))

    def _resolve_name(self, name, stack):
        if not isinstance(name, str):
            raise self.err("invalid type %r" % (name,))
        name = name.strip().lower()
        if name in VALID_TYPES:
            return name
        builtin = name in BUILTIN_ALIASES or name in ("array", "map")
        if name in stack:
            # an alias pointing at the built-in of the same name (e.g. "json": "json")
            # is not a cycle; anything else is
            if not (builtin and stack[-1] == name):
                raise self.err("type alias cycle detected involving %r" % name)
        elif name in self.aliases:
            target = self.aliases[name]
            if isinstance(target, str) and "<" not in target:
                return self._resolve_name(target, stack + (name,))
            return self.resolve(target, stack + (name,))
        if name in BUILTIN_ALIASES:
            target = BUILTIN_ALIASES[name]
            if target == "json":
                return JSON_T
            if target == "array":
                return "array"
            return target
        if name in ("array", "map"):
            return name
        m = re.match(r"^([a-z_][a-z0-9_ ]*?)\s*\(\s*[0-9 ,]*\)$", name)
        if m:  # parametrized SQL-style names such as varchar(255), decimal(10,2)
            return self._resolve_name(m.group(1), stack)
        raise self.err("unknown type %r" % name)

    def _resolve_str(self, s, stack):
        s = s.strip()
        if "<" in s:
            if not s.endswith(">"):
                raise self.err("invalid type %r" % s)
            head = s[:s.index("<")]
            inner = s[s.index("<") + 1:-1]
            args = _split_type_args(inner)
            if head.strip().lower() == "struct" and "struct" not in self.aliases:
                fields = []
                for a in args:
                    if not a.strip():
                        continue
                    if ":" not in a:
                        raise self.err("invalid struct field %r in %r" % (a, s))
                    fn, ft = a.split(":", 1)
                    fields.append({"name": fn.strip(), "type": ft})
                return self._struct(fields, stack)
            kind = self._resolve_name(head, stack)
            if kind == "array" and len(args) == 1:
                return ("array", self.resolve(args[0], stack))
            if kind == "map" and len(args) == 2:
                if self.resolve(args[0], stack) != "string":
                    raise self.err("map keys must be string in %r" % s)
                return ("map", self.resolve(args[1], stack))
            raise self.err("invalid type %r" % s)
        r = self._resolve_name(s, stack)
        if r in ("array", "map"):
            raise self.err("type %r requires parameters" % s)
        return r

    _ELEM_KEYS = ("element", "items", "item", "elementType", "element_type", "of")
    _VAL_KEYS = ("value", "values", "valueType", "value_type")
    _KEY_KEYS = ("key", "keys", "keyType", "key_type")

    @staticmethod
    def _pick(d, keys):
        for k in keys:
            if k in d:
                return k
        return None

    def _build(self, kind, raw_kind, body, stack, d):
        """kind: resolved kind name; body: dict (or other) describing params."""
        if kind == "array":
            if isinstance(body, dict):
                ek = self._pick(body, self._ELEM_KEYS)
                if ek is None:
                    if "type" in body:
                        return ("array", self.resolve(body, stack))
                    raise self.err("array type requires 'element'")
                return ("array", self.resolve(body[ek], stack))
            return ("array", self.resolve(body, stack))
        if kind == "map":
            if isinstance(body, dict):
                vk = self._pick(body, self._VAL_KEYS)
                if vk is None:
                    raise self.err("map type requires 'value'")
                kk = self._pick(body, self._KEY_KEYS)
                if kk is not None and self.resolve(body[kk], stack) != "string":
                    raise self.err("map keys must be string")
                return ("map", self.resolve(body[vk], stack))
            return ("map", self.resolve(body, stack))
        if kind == JSON_T:
            if isinstance(body, dict) and "fields" in body:
                return self._struct(body["fields"], stack)
            if isinstance(body, list):
                return self._struct(body, stack)
            return JSON_T
        if fields_free_primitive(kind):
            return kind
        raise self.err("invalid type specification %r" % (d,))

    def _resolve_dict(self, d, stack):
        if len(d) == 1:
            (k, v), = d.items()
            if not isinstance(k, str):
                raise self.err("invalid type specification %r" % (d,))
            raw = k.strip().lower()
            if raw == "type":
                return self.resolve(v, stack)
            kind = self._resolve_name(raw, stack)
            if not isinstance(kind, str) or kind in ("array", "map"):
                return self._build(kind, raw, v, stack, d)
            if isinstance(kind, tuple):
                return kind
            if v in (None, {}, True):
                return kind
            raise self.err("invalid type specification %r" % (d,))
        if "type" in d:
            t = d["type"]
            if not isinstance(t, str):
                return self.resolve(t, stack)
            raw = t.strip().lower()
            body = {k: v for k, v in d.items() if k != "type"}
            if raw == "struct" and "fields" not in body:
                return JSON_T if "struct" not in self.aliases else self.resolve(t, stack)
            if "<" in raw:
                return self.resolve(t, stack)
            kind = self._resolve_name(raw, stack)
            if kind in ("array", "map") or kind == JSON_T:
                return self._build(kind, raw, body, stack, d)
            if isinstance(kind, tuple):
                return kind
            return kind
        raise self.err("invalid type specification %r" % (d,))

    def _struct(self, fields, stack):
        if not isinstance(fields, list):
            raise self.err("struct requires a 'fields' list")
        out, seen = [], set()
        for f in fields:
            if not isinstance(f, dict) or not isinstance(f.get("name"), str):
                raise self.err("invalid struct field entry: %r" % (f,))
            if f["name"] in seen:
                raise self.err("duplicate field %r in struct" % f["name"])
            seen.add(f["name"])
            out.append((f["name"], self.resolve(f.get("type", "string"), stack)))
        return ("struct", out)


class Kept(str):
    """String preserved by --on-type-error=keep-string (sorts as a string)."""
    __slots__ = ()


def _num_clean(v):
    if isinstance(v, _decimal.Decimal):
        if v == v.to_integral_value():
            return int(v)
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, _dt.time):
        return v.isoformat()
    return v


def to_jsonable(v):
    if v is None or isinstance(v, (bool, str)):
        return v if not isinstance(v, Kept) else str(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return v
    if isinstance(v, _dt.datetime):
        return fmt_timestamp(_to_utc(v))
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): to_jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_jsonable(x) for x in v]
    v2 = _num_clean(v)
    if v2 is not v:
        return to_jsonable(v2)
    return str(v)


def canon_json(v):
    return json.dumps(to_jsonable(v), separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def show_value(v):
    if isinstance(v, str):
        return str(v)
    if isinstance(v, (dict, list, tuple)):
        return canon_json(v)
    return natural_str(_num_clean(v))


def norm_any(v):
    """Normalize an arbitrary JSON-ish value for the json type (no casting)."""
    if isinstance(v, dict):
        return {k: norm_any(v[k]) for k in sorted(v, key=str)}
    if isinstance(v, (list, tuple)):
        return [norm_any(x) for x in v]
    return _num_clean(v)


def _is_pq_map(v):
    return isinstance(v, list) and all(isinstance(e, tuple) and len(e) == 2 for e in v)


class CastCtx(object):
    __slots__ = ("on_err", "path", "line")

    def __init__(self, on_err, path, line):
        self.on_err, self.path, self.line = on_err, path, line

    def fail(self, v, t, fpath):
        if self.on_err == "fail":
            raise MergeError('cannot cast "%s" to %s in field "%s" (file=%s line=%d)'
                             % (show_value(v), type_name(t), fpath, self.path, self.line),
                             EXIT_CAST)
        if self.on_err == "keep-string":
            return Kept(show_value(v))
        return None


def cast_value(v, t, fpath, ctx):
    if v is None:
        return None
    if isinstance(t, str):
        if isinstance(v, (dict, list, tuple)):
            return ctx.fail(v, t, fpath)
        try:
            return cast_typed(_num_clean(v), t)
        except (ValueError, OverflowError, TypeError):
            return ctx.fail(v, t, fpath)
    kind = t[0]
    if kind == "json":
        return norm_any(v)
    if isinstance(v, str) and not isinstance(v, Kept):
        st = v.strip()
        if st[:1] in ("{", "["):
            try:
                parsed = parse_json_cell(st)
            except ValueError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                v = parsed
    if kind == "struct":
        if not isinstance(v, dict):
            return ctx.fail(v, t, fpath)
        return {name: cast_value(v.get(name), ft, "%s.%s" % (fpath, name), ctx)
                for name, ft in t[1]}
    if kind == "array":
        if not isinstance(v, (list, tuple)):
            return ctx.fail(v, t, fpath)
        et = t[1]
        return [cast_value(e, et, "%s.%d" % (fpath, i), ctx) for i, e in enumerate(v)]
    # map
    if _is_pq_map(v):
        v = dict(v)
    if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
        return ctx.fail(v, t, fpath)
    vt = t[1]
    return {k: cast_value(v[k], vt, '%s["%s"]' % (fpath, k), ctx) for k in sorted(v)}


def parse_json_cell(cell):
    """Parse a CSV/TSV cell holding a JSON literal. Cells that were written with
    CSV-style quoting (e.g. in TSV files: "{""a"":1}") are unquoted first."""
    try:
        return json.loads(cell)
    except ValueError:
        t = cell.strip()
        if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
            inner = t[1:-1]
            if re.search(r'(?<!")"(?!")', inner.replace('""', '')) is None:
                try:
                    return json.loads(inner.replace('""', '"'))
                except ValueError:
                    pass
        if "\\" in t:
            u = _unbackslash(t)
            if u != t:
                try:
                    return json.loads(u)
                except ValueError:
                    pass
                if len(u) >= 2 and u[0] == '"' and u[-1] == '"':
                    return json.loads(u[1:-1])
        raise


_BS_MAP = {"t": "\t", "n": "\n", "r": "\r", "\\": "\\", '"': '"', "'": "'"}


def _unbackslash(s):
    out, i, n = [], 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] in _BS_MAP:
            out.append(_BS_MAP[s[i + 1]])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- field paths

_PATH_TOKEN_RE = re.compile(r'\.([^.\[\]]+)|\[\s*(?:"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|(\d+))\s*\]')


def parse_field_path(path):
    m = re.match(r'[^.\[\]]+', path)
    if not m:
        return None
    tokens = [("name", m.group(0))]
    pos = m.end()
    while pos < len(path):
        m = _PATH_TOKEN_RE.match(path, pos)
        if not m:
            return None
        if m.group(1) is not None:
            tokens.append(("name", m.group(1)))
        elif m.group(2) is not None:
            try:
                tokens.append(("key", json.loads('"%s"' % m.group(2))))
            except ValueError:
                return None
        elif m.group(3) is not None:
            tokens.append(("key", m.group(3)))
        else:
            tokens.append(("index", int(m.group(4))))
        pos = m.end()
    return tokens


def resolve_field_path(path, col_pos, types, what):
    """Return (column index, steps, leaf primitive type)."""
    if path in col_pos:
        j = col_pos[path]
        t = types[j]
        if not is_primitive(t):
            raise MergeError('%s column "%s" does not resolve to a primitive'
                             % (what, path), EXIT_KEY)
        return j, (), t
    tokens = parse_field_path(path)
    if not tokens or tokens[0][1] not in col_pos:
        raise MergeError('%s column "%s" not present in resolved schema' % (what, path),
                         EXIT_KEY)
    j = col_pos[tokens[0][1]]
    t = types[j]
    steps = []
    bad = MergeError('%s column "%s" does not resolve to a primitive' % (what, path),
                     EXIT_KEY)
    for kind, val in tokens[1:]:
        if is_primitive(t) or t[0] == "json":
            raise bad
        if t[0] == "struct":
            if kind == "index":
                val = str(val)
            fields = dict(t[1])
            if val not in fields:
                raise MergeError('%s column "%s" not present in resolved schema'
                                 % (what, path), EXIT_KEY)
            steps.append(val)
            t = fields[val]
        elif t[0] == "array":
            if kind == "name":
                if not val.isdigit():
                    raise bad
                val = int(val)
            elif kind == "key":
                raise bad
            steps.append(val)
            t = t[1]
        else:  # map
            steps.append(str(val))
            t = t[1]
    if not is_primitive(t):
        raise bad
    return j, tuple(steps), t


def extract_path(v, steps):
    for s in steps:
        if v is None or isinstance(v, Kept):
            return None
        if isinstance(s, int):
            if not isinstance(v, list) or s >= len(v):
                return None
            v = v[s]
        else:
            if not isinstance(v, dict):
                return None
            v = v.get(s)
    return v


# ---------------------------------------------------------------- format detection

GZIP_MAGIC = b"\x1f\x8b"
PARQUET_MAGIC = b"PAR1"
EXT_FORMATS = {".csv": "csv", ".tsv": "tsv", ".jsonl": "jsonl", ".ndjson": "jsonl",
               ".parquet": "parquet"}


def _read_magic(path, n=4):
    with open(path, "rb") as fh:
        return fh.read(n)


def _read_gz_magic(path, n=4):
    try:
        with gzip.open(path, "rb") as fh:
            return fh.read(n)
    except (OSError, EOFError) as e:
        raise InputError("%s: invalid gzip data: %s" % (path, e))


def detect(path, args):
    """Return (format, gzipped)."""
    lower = path.lower()
    head = _read_magic(path, 4)
    is_gz_magic = head[:2] == GZIP_MAGIC
    if args.compression == "auto":
        gz = lower.endswith(".gz")
    else:
        gz = args.compression == "gzip"
    if gz and not is_gz_magic:
        raise InputError("%s: compression mismatch: expected gzip data" % path)
    if not gz and is_gz_magic:
        raise InputError("%s: compression mismatch: file appears to be gzip-compressed"
                         % path)
    base = lower[:-3] if lower.endswith(".gz") else lower
    if args.input_format != "auto":
        fmt = args.input_format
    else:
        fmt = EXT_FORMATS.get(os.path.splitext(base)[1])
        if fmt is None:
            magic = _read_gz_magic(path) if gz else head
            if magic[:4] == PARQUET_MAGIC:
                fmt = "parquet"
            else:
                raise MergeError("%s: cannot detect input format" % path, EXIT_USAGE)
    if fmt == "parquet":
        magic = _read_gz_magic(path) if gz else head
        if magic[:4] != PARQUET_MAGIC:
            raise InputError("%s: not a valid parquet file" % path)
    return fmt, gz


def open_text(path, gz):
    if gz:
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8-sig", newline="")
    return open(path, "r", encoding="utf-8-sig", newline="")


# ---------------------------------------------------------------- sources

TIER = {"parquet": 3, "jsonl": 2, "csv": 1, "tsv": 1}


def make_reader(fh, args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "strict": False}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return csv.reader(fh, **kw)


def header_index(header):
    idx = {}
    for i, name in enumerate(header):
        if name not in idx:
            idx[name] = i
    return idx


class DelimitedSource(object):
    typed = False

    def __init__(self, path, fmt, gz, args):
        self.path, self.fmt, self.gz, self.args = path, fmt, gz, args

    def _iter(self):
        """Yield (line_no, header_or_row) – first item is the header."""
        with open_text(self.path, self.gz) as fh:
            if self.fmt == "csv":
                reader = make_reader(fh, self.args)
                if self._backslash_quotes():
                    kw = {"delimiter": ",", "quotechar": self.args.csv_quotechar,
                          "doublequote": True, "strict": False, "escapechar": "\\"}
                    reader = csv.reader(fh, **kw)
                try:
                    for row in reader:
                        yield reader.line_num, row
                except csv.Error as e:
                    raise InputError("%s:%d: %s" % (self.path, reader.line_num, e))
            else:
                ncols = None
                for ln, line in enumerate(fh, 1):
                    if line.endswith("\n"):
                        line = line[:-1]
                    if line.endswith("\r"):
                        line = line[:-1]
                    if ncols is None:
                        row = line.split("\t")
                        ncols = len(row)
                        yield ln, row
                        continue
                    if line == "":
                        continue
                    row = line.split("\t")
                    if len(row) > ncols:
                        raise InputError("%s:%d: unexpected tab inside field"
                                         % (self.path, ln))
                    yield ln, row

    def _backslash_quotes(self):
        """JSON literals in CSV cells are sometimes written with backslash-escaped
        quotes ("{\\"a\\":1}"). When the schema declares nested/json columns and no
        explicit escape char was given, honour backslash escapes for such files."""
        if self.args.csv_escapechar or not getattr(self.args, "nested_schema", False):
            return False
        cached = getattr(self, "_bsq", None)
        if cached is not None:
            return cached
        found = False
        opener = gzip.open if self.gz else open
        try:
            with opener(self.path, "rb") as fh:
                tail = b""
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    if b'\\"' in tail + chunk:
                        found = True
                        break
                    tail = chunk[-1:]
        except (OSError, EOFError):
            found = False
        self._bsq = found
        return found

    def infer(self):
        null_lit = self.args.csv_null_literal
        it = self._iter()
        first = next(it, None)
        if first is None:
            return {}
        idx = header_index(first[1])
        names = list(idx.keys())
        positions = [idx[n] for n in names]
        local = [None] * len(names)
        for _, row in it:
            if not row:
                continue
            n = len(row)
            for j, p in enumerate(positions):
                if p >= n:
                    continue
                cell = row[p]
                if cell == "" or cell == null_lit:
                    continue
                cur = local[j]
                if cur is not None and len(cur) == 1:
                    continue
                c = candidate_types(cell)
                local[j] = c if cur is None else (cur & c)
        return dict(zip(names, local))

    def rows(self, names):
        null_lit = self.args.csv_null_literal
        it = self._iter()
        first = next(it, None)
        if first is None:
            return
        idx = header_index(first[1])
        src = [idx.get(n, -1) for n in names]
        for ln, row in it:
            if not row:
                continue
            n = len(row)
            out = []
            for p in src:
                cell = row[p] if 0 <= p < n else None
                if cell is not None and (cell == "" or cell == null_lit):
                    cell = None
                out.append(cell)
            yield ln, out


class JsonlSource(object):
    typed = True

    def __init__(self, path, gz, args):
        self.path, self.gz, self.args = path, gz, args

    def _iter(self):
        with open_text(self.path, self.gz) as fh:
            for ln, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError as e:
                    raise InputError("%s:%d: invalid JSON: %s" % (self.path, ln, e))
                if not isinstance(obj, dict):
                    raise InputError("%s:%d: JSON line is not an object" % (self.path, ln))
                allow = getattr(self.args, "allow_nested", False)
                for k, v in obj.items():
                    if isinstance(v, (dict, list)):
                        if not allow:
                            raise MergeError("nested structure requires provided --schema",
                                             EXIT_NESTED)
                        continue
                    obj[k] = norm_json_value(v)
                yield ln, obj

    def infer(self):
        stats = {}
        for _, obj in self._iter():
            for k, v in obj.items():
                cur = stats.get(k)
                if v is None:
                    if k not in stats:
                        stats[k] = None
                    continue
                if cur is not None and len(cur) == 1:
                    continue
                c = typed_candidates(v)
                stats[k] = c if cur is None else (cur & c)
        return stats

    def rows(self, names):
        for ln, obj in self._iter():
            yield ln, [obj.get(n) for n in names]


def _pa():
    import pyarrow  # noqa
    import pyarrow.parquet  # noqa
    return pyarrow


class ParquetSource(object):
    typed = True

    def __init__(self, path, gz, args, tmpdir):
        self.path, self.args = path, args
        self.real_path = path
        if gz:
            fd, tmp = tempfile.mkstemp(prefix="pq_", suffix=".parquet", dir=tmpdir)
            try:
                with os.fdopen(fd, "wb") as out, gzip.open(path, "rb") as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
            except (OSError, EOFError) as e:
                raise InputError("%s: invalid gzip data: %s" % (path, e))
            self.real_path = tmp
        pa = _pa()
        try:
            self.pf = pa.parquet.ParquetFile(self.real_path)
        except Exception as e:  # pyarrow raises ArrowInvalid etc.
            raise InputError("%s: cannot read parquet: %s" % (path, e))
        self.schema = self.pf.schema_arrow
        self.declared = {}
        self.nested = []
        for field in self.schema:
            t = field.type
            if pa.types.is_nested(t):
                self.nested.append(field.name)
                self.declared.setdefault(field.name, "string")
                continue
            self.declared.setdefault(field.name, self._map_type(t))

    @staticmethod
    def _map_type(t):
        pa = _pa()
        ty = pa.types
        if ty.is_dictionary(t):
            t = t.value_type
        if ty.is_boolean(t):
            return "bool"
        if ty.is_integer(t):
            return "int"
        if ty.is_floating(t):
            return "float"
        if ty.is_decimal(t):
            return "int" if t.scale <= 0 else "float"
        if ty.is_date(t):
            return "date"
        if ty.is_timestamp(t):
            return "timestamp"
        return "string"

    def infer(self):
        return {n: set(DECLARED_CANDS[t]) for n, t in self.declared.items()}

    def _batch_rows(self):
        md = self.pf.metadata
        target = self.args.parquet_row_group_bytes or (8 * 1024 * 1024)
        est = 0
        if md.num_row_groups and md.num_rows:
            total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
            est = total / float(md.num_rows)
        est = max(est, 16.0)
        return int(max(1, min(65536, target // est)))

    def rows(self, names):
        pa = _pa()
        present = [n for n in names if n in self.declared]
        if not present:
            cols = []
        else:
            cols = present
        pos = {n: i for i, n in enumerate(present)}
        src = [pos.get(n, -1) for n in names]
        bs = self._batch_rows()
        ln = 0
        for rg in range(self.pf.num_row_groups):
            try:
                batches = self.pf.iter_batches(batch_size=bs, row_groups=[rg],
                                               columns=cols)
                for batch in batches:
                    lists = []
                    for n in present:
                        arr = batch.column(batch.schema.get_field_index(n))
                        lists.append(self._to_py(arr, pa))
                    nrows = batch.num_rows
                    for r in range(nrows):
                        ln += 1
                        yield ln, [lists[p][r] if p >= 0 else None for p in src]
            except MergeError:
                raise
            except Exception as e:
                raise InputError("%s: cannot read parquet: %s" % (self.path, e))

    @staticmethod
    def _nested_target(t, pa):
        ty = pa.types
        if ty.is_timestamp(t) and t.unit == "ns":
            return pa.timestamp("us", tz=t.tz)
        if ty.is_time(t) and getattr(t, "unit", None) == "ns":
            return pa.time64("us")
        if ty.is_duration(t):
            return pa.int64()
        if ty.is_dictionary(t):
            return ParquetSource._nested_target(t.value_type, pa)
        if ty.is_struct(t):
            return pa.struct([pa.field(t.field(i).name,
                                       ParquetSource._nested_target(t.field(i).type, pa))
                              for i in range(t.num_fields)])
        if ty.is_map(t):
            return pa.map_(ParquetSource._nested_target(t.key_type, pa),
                           ParquetSource._nested_target(t.item_type, pa))
        if ty.is_list(t) or ty.is_large_list(t) or ty.is_fixed_size_list(t):
            return pa.list_(ParquetSource._nested_target(t.value_type, pa))
        return t

    @staticmethod
    def _fix_nested(arr, pa):
        target = ParquetSource._nested_target(arr.type, pa)
        if target != arr.type:
            try:
                arr = arr.cast(target, safe=False)
            except Exception:
                pass
        return arr

    @staticmethod
    def _to_py(arr, pa):
        t = arr.type
        if pa.types.is_dictionary(t):
            arr = arr.dictionary_decode()
            t = arr.type
        if pa.types.is_timestamp(t) and t.unit == "ns":
            arr = arr.cast(pa.timestamp("us", tz=t.tz), safe=False)
        elif pa.types.is_time(t) and getattr(t, "unit", None) == "ns":
            arr = arr.cast(pa.time64("us"), safe=False)
        elif pa.types.is_duration(t):
            arr = arr.cast(pa.int64())
        elif pa.types.is_nested(t):
            arr = ParquetSource._fix_nested(arr, pa)
        vals = arr.to_pylist()
        if pa.types.is_decimal(t):
            vals = [None if v is None else
                    (int(v) if t.scale <= 0 else float(v)) for v in vals]
        elif pa.types.is_binary(t) or pa.types.is_large_binary(t) or \
                pa.types.is_fixed_size_binary(t):
            vals = [None if v is None else v.decode("utf-8", "replace") for v in vals]
        elif pa.types.is_time(t):
            vals = [None if v is None else v.isoformat() for v in vals]
        elif pa.types.is_integer(t):
            vals = [None if v is None else (v if v <= INT64_MAX else float(v))
                    for v in vals]
        return vals


def open_source(path, args, tmpdir):
    fmt, gz = detect(path, args)
    if fmt in ("csv", "tsv"):
        src = DelimitedSource(path, fmt, gz, args)
    elif fmt == "jsonl":
        src = JsonlSource(path, gz, args)
    else:
        src = ParquetSource(path, gz, args, tmpdir)
    src.fmt = fmt
    return src


# ---------------------------------------------------------------- schema

def load_schema(path, resolver):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise MergeError("cannot read schema %s: %s" % (path, e), EXIT_USAGE)
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise MergeError("schema must contain a non-empty 'columns' list", EXIT_USAGE)
    names, types = [], []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            raise MergeError("invalid schema column entry: %r" % (c,), EXIT_USAGE)
        t = resolver.resolve(c.get("type", "string"))
        if c["name"] in seen:
            raise MergeError("duplicate column %r in schema" % c["name"], EXIT_USAGE)
        seen.add(c["name"])
        names.append(c["name"])
        types.append(t)
    return names, types


def _resolve_by_infer(cand_list, mode):
    """cand_list: list of non-None candidate sets (one per file)."""
    if not cand_list:
        return "string"
    if mode == "loose":
        inter = set(cand_list[0])
        for c in cand_list[1:]:
            inter &= c
        return pick_type(inter) or "string"
    ft = set(pick_type(c) for c in cand_list)
    return next(iter(ft)) if len(ft) == 1 else "string"


def _widen(c):
    c = set(c)
    if "date" in c:
        c.add("timestamp")
    if "int" in c:
        c.add("float")
    c.add("string")
    return c


def resolve_column(entries, strategy, mode):
    """entries: list of (tier, cands) for files with typing info on this column."""
    if not entries:
        return "string"
    if strategy == "authoritative":
        top = max(t for t, _ in entries)
        typ = _resolve_by_infer([c for t, c in entries if t == top], mode)
        # Lower-precedence sources may hold values the preferred type cannot
        # represent losslessly; widen along the safe lattice when possible.
        others = [_widen(c) for t, c in entries if t != top]
        widen_chain = {"int": ["float"], "date": ["timestamp"],
                       "bool": [], "float": [], "timestamp": [], "string": []}
        if others and not all(typ in s for s in others):
            for w in widen_chain.get(typ, []):
                if all(w in s for s in others):
                    return w
        return typ
    if strategy == "consensus":
        n = len(entries)
        sets = [_widen(c) for _, c in entries]
        for t in PRIORITY:
            cnt = sum(1 for s in sets if t in s)
            if cnt * 2 > n:
                return t
        return "string"
    # union: simplest common type holding all observed values
    inter = None
    for _, c in entries:
        w = _widen(c)
        inter = w if inter is None else (inter & w)
    return pick_type(inter) or "string"


def infer_schema(sources, args):
    all_names = set()
    per_col = {}
    for src in sources:
        stats = src.infer()
        tier = TIER[src.fmt]
        for name, cands in stats.items():
            all_names.add(name)
            if cands is not None:
                per_col.setdefault(name, []).append((tier, cands))
    names = sorted(all_names)
    types = [resolve_column(per_col.get(n, []), args.schema_strategy, args.infer)
             for n in names]
    return names, types


# ---------------------------------------------------------------- sort keys

class Desc(object):
    __slots__ = ("v",)

    def __init__(self, v):
        self.v = v

    def __lt__(self, other):
        return other.v < self.v

    def __gt__(self, other):
        return other.v > self.v

    def __eq__(self, other):
        return self.v == other.v

    def __le__(self, other):
        return other.v <= self.v

    def __ge__(self, other):
        return other.v >= self.v


def make_key_builder(desc):
    # Each raw key component is None (null) or (rank, value).
    if not desc:
        def build(raw):
            return tuple((0,) if c is None else (1, c) for c in raw)
    else:
        def build(raw):
            return tuple((1,) if c is None else (0, Desc(c)) for c in raw)
    return build


# ---------------------------------------------------------------- main work

def estimate_row_size(row_out):
    size = 120 + 8 * len(row_out)
    for v in row_out:
        size += 50 + len(v)
    return size


class Sorter(object):
    MAX_FANIN = 64

    def __init__(self, tmpdir, budget, desc):
        self.tmpdir = tmpdir
        self.budget = budget
        self.build = make_key_builder(desc)
        self.buf = []
        self.buf_bytes = 0
        self.chunks = []
        self.counter = 0

    def _sort_key(self, rec):
        return (rec[0], self.build(rec[1]), rec[2])

    def add(self, part, raw_key, seq, row_out):
        rec = (part, raw_key, seq, row_out)
        self.buf.append(rec)
        self.buf_bytes += estimate_row_size(row_out) + 60 * len(raw_key) + len(part)
        if self.buf_bytes >= self.budget:
            self._spill()

    def _new_chunk_path(self):
        self.counter += 1
        return os.path.join(self.tmpdir, "chunk_%06d.bin" % self.counter)

    def _write_chunk(self, records):
        path = self._new_chunk_path()
        with open(path, "wb") as fh:
            dump = pickle.dump
            proto = pickle.HIGHEST_PROTOCOL
            for rec in records:
                dump(rec, fh, proto)
        return path

    def _spill(self):
        if not self.buf:
            return
        self.buf.sort(key=self._sort_key)
        self.chunks.append(self._write_chunk(self.buf))
        self.buf = []
        self.buf_bytes = 0

    @staticmethod
    def _read_chunk(path):
        with open(path, "rb") as fh:
            load = pickle.load
            while True:
                try:
                    yield load(fh)
                except EOFError:
                    return

    def _merge_iters(self, paths):
        iters = [self._read_chunk(p) for p in paths]
        return heapq.merge(*iters, key=self._sort_key)

    def results(self):
        if not self.chunks:
            self.buf.sort(key=self._sort_key)
            buf, self.buf = self.buf, []
            return iter(buf)
        self._spill()
        chunks = self.chunks
        while len(chunks) > self.MAX_FANIN:
            new_chunks = []
            for i in range(0, len(chunks), self.MAX_FANIN):
                group = chunks[i:i + self.MAX_FANIN]
                if len(group) == 1:
                    new_chunks.append(group[0])
                    continue
                path = self._write_chunk(self._merge_iters(group))
                for g in group:
                    os.remove(g)
                new_chunks.append(path)
            chunks = new_chunks
        self.chunks = chunks
        return self._merge_iters(chunks)


def run(args):
    inputs = args.inputs
    for p in inputs:
        if not os.path.isfile(p):
            raise InputError("input file not found: %s" % p)

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise MergeError("invalid --key specification", EXIT_USAGE)
    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        raise MergeError("--memory-limit-mb must be positive", EXIT_USAGE)
    if args.parquet_row_group_bytes is not None and args.parquet_row_group_bytes <= 0:
        raise MergeError("--parquet-row-group-bytes must be positive", EXIT_USAGE)
    mem_mb = args.memory_limit_mb if args.memory_limit_mb else 256
    budget = max(256 * 1024, int(mem_mb * 1024 * 1024 * 0.25))
    if args.parquet_row_group_bytes is None:
        args.parquet_row_group_bytes = max(256 * 1024, budget // 4)

    part_cols = []
    if args.partition_by is not None:
        part_cols = [c.strip() for c in args.partition_by.split(",")]
        if not part_cols or any(c == "" for c in part_cols):
            raise MergeError("invalid --partition-by specification", EXIT_USAGE)
    for flag, val in (("--max-rows-per-file", args.max_rows_per_file),
                      ("--max-bytes-per-file", args.max_bytes_per_file)):
        if val is not None and val <= 0:
            raise MergeError("%s must be positive" % flag, EXIT_USAGE)
    args.partitioned = bool(part_cols) or args.max_rows_per_file is not None \
        or args.max_bytes_per_file is not None
    if args.partitioned:
        if args.output == "-" or args.output == "":
            raise MergeError("--output must be a directory path when partitioning",
                             EXIT_USAGE)
        if os.path.exists(args.output) and not os.path.isdir(args.output):
            raise MergeError("--output %s exists and is not a directory" % args.output,
                             EXIT_USAGE)

    resolver = TypeResolver(load_aliases(args.type_alias_file))
    schema = load_schema(args.schema, resolver) if args.schema else None
    args.allow_nested = bool(schema)
    args.nested_schema = bool(schema) and any(not is_primitive(t) for t in schema[1])

    temp_parent = args.temp_dir
    if temp_parent:
        os.makedirs(temp_parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=temp_parent)
    try:
        sources = [open_source(p, args, tmpdir) for p in inputs]
        if not schema:
            for src in sources:
                if getattr(src, "nested", None):
                    raise MergeError("nested structure requires provided --schema",
                                     EXIT_NESTED)
        if schema:
            names, types = schema
        else:
            names, types = infer_schema(sources, args)
        col_pos = {n: i for i, n in enumerate(names)}
        key_pos = [resolve_field_path(k, col_pos, types, "key") for k in keys]
        part_pos = [resolve_field_path(c, col_pos, types, "partition")
                    for c in part_cols]
        _run_with_tmp(args, sources, names, types, key_pos, tmpdir, budget,
                      part_cols, part_pos)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _run_with_tmp(args, sources, names, types, key_specs, tmpdir, budget,
                  part_cols=(), part_specs=()):
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    ncols = len(names)
    nested = [not is_primitive(t) for t in types]
    parsers = [None if nested[j] else PARSERS[t] for j, t in enumerate(types)]
    formatters = [None if nested[j] else FORMATTERS[t] for j, t in enumerate(types)]
    # direct key columns (top-level primitive) vs nested paths
    key_set = set(j for j, steps, _ in key_specs if not steps)
    sorter = Sorter(tmpdir, budget, args.desc)
    seq = 0

    for src in sources:
        typed = src.typed
        path = src.path
        for line_no, cells in src.rows(names):
            out = [None] * ncols
            vals = [None] * ncols
            raw_key_map = {}
            for j in range(ncols):
                cell = cells[j]
                if cell is None:
                    out[j] = null_lit
                    if j in key_set:
                        raw_key_map[j] = None
                    continue
                if nested[j]:
                    ctx = CastCtx(on_err, path, line_no)
                    if not typed:
                        try:
                            cell = parse_json_cell(cell)
                        except ValueError:
                            v = ctx.fail(cell, types[j], names[j])
                            vals[j] = v
                            out[j] = null_lit if v is None else str(v)
                            continue
                    v = cast_value(cell, types[j], names[j], ctx)
                    vals[j] = v
                    if v is None:
                        out[j] = null_lit
                    elif isinstance(v, Kept):
                        out[j] = str(v)
                    else:
                        out[j] = canon_json(v)
                    continue
                try:
                    if typed:
                        if isinstance(cell, (dict, list, tuple)):
                            raise ValueError
                        val = cast_typed(cell, types[j])
                    else:
                        val = parsers[j](cell)
                except (ValueError, OverflowError, TypeError):
                    shown = show_value(cell) if typed else cell
                    if on_err == "fail":
                        raise MergeError(
                            'cannot cast "%s" to %s in field "%s" (file=%s line=%d)'
                            % (shown, types[j], names[j], path, line_no), EXIT_CAST)
                    if on_err == "keep-string":
                        out[j] = shown
                        vals[j] = Kept(shown)
                        if j in key_set:
                            raw_key_map[j] = (1, shown)
                    else:
                        out[j] = null_lit
                        if j in key_set:
                            raw_key_map[j] = None
                    continue
                out[j] = formatters[j](val)
                vals[j] = val
                if j in key_set:
                    raw_key_map[j] = (0, val)
            raw = []
            for j, steps, _ in key_specs:
                if not steps:
                    raw.append(raw_key_map[j])
                    continue
                leaf = extract_path(vals[j], steps)
                if leaf is None:
                    raw.append(None)
                elif isinstance(leaf, Kept):
                    raw.append((1, str(leaf)))
                else:
                    raw.append((0, leaf))
            raw_key = tuple(raw)
            if part_specs:
                segs = []
                for c, (j, steps, lt) in zip(part_cols, part_specs):
                    if not steps:
                        sval = None if (cells[j] is None or out[j] == null_lit) \
                            else out[j]
                    else:
                        leaf = extract_path(vals[j], steps)
                        if leaf is None:
                            sval = None
                        elif isinstance(leaf, Kept):
                            sval = str(leaf)
                        else:
                            sval = FORMATTERS[lt](leaf)
                    label = encode_label(c) if steps else encode_segment(c)
                    segs.append("%s=%s" % (label, "_null" if (
                        sval is None or sval == "") else encode_segment(sval)))
                part = "/".join(segs)
            else:
                part = ""
            sorter.add(part, raw_key, seq, out)
            seq += 1

    results = sorter.results()
    if args.partitioned:
        _write_partitioned(names, results, args)
    elif args.output == "-":
        _write_output(sys.stdout, names, results, args)
        sys.stdout.flush()
    else:
        out_dir = os.path.dirname(os.path.abspath(args.output))
        fd, tmp_out = tempfile.mkstemp(prefix=".merge_out_", dir=out_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                _write_output(fh, names, results, args)
            os.replace(tmp_out, args.output)
        except BaseException:
            try:
                os.remove(tmp_out)
            except OSError:
                pass
            raise


def _write_output(fh, names, results, args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "quoting": csv.QUOTE_MINIMAL, "lineterminator": "\n"}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    w = csv.writer(fh, **kw)
    w.writerow(names)
    for rec in results:
        w.writerow(rec[3])


def _csv_kwargs(args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "quoting": csv.QUOTE_MINIMAL, "lineterminator": "\n"}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return kw


_SAFE_CHARS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                        b"0123456789._-")


def encode_segment(s):
    out = []
    for b in s.encode("utf-8"):
        if b in _SAFE_CHARS:
            out.append(chr(b))
        else:
            out.append("%%%02X" % b)
    return "".join(out)


def encode_label(s):
    """Directory label for a nested field path: kept verbatim except for
    characters that cannot appear in a path segment."""
    out = []
    for ch in s:
        if ch in "/\\%\x00":
            out.append("".join("%%%02X" % b for b in ch.encode("utf-8")))
        else:
            out.append(ch)
    return "".join(out)


class _ShardWriter(object):
    """Writes part-xxxxx.csv files in one directory honoring row/byte limits."""

    def __init__(self, directory, header_bytes, max_rows, max_bytes):
        self.dir = directory
        self.header = header_bytes
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.index = 0
        self.fh = None
        self.rows = 0
        self.bytes = 0

    def _open(self):
        self.close()
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, "part-%05d.csv" % self.index)
        self.index += 1
        self.fh = open(path, "wb")
        self.fh.write(self.header)
        self.rows = 0
        self.bytes = len(self.header)

    def write(self, data):
        if self.fh is None:
            self._open()
        elif self.rows > 0 and (
                (self.max_rows is not None and self.rows + 1 > self.max_rows) or
                (self.max_bytes is not None and self.bytes + len(data) > self.max_bytes)):
            self._open()
        self.fh.write(data)
        self.rows += 1
        self.bytes += len(data)

    def ensure_file(self):
        if self.fh is None and self.index == 0:
            self._open()

    def close(self):
        if self.fh is not None:
            self.fh.close()
            self.fh = None


def _write_partitioned(names, results, args):
    out_path = os.path.normpath(os.path.abspath(args.output))
    parent = os.path.dirname(out_path)
    os.makedirs(parent, exist_ok=True)
    tmp_root = tempfile.mkdtemp(prefix="." + os.path.basename(out_path) + ".tmp-",
                                dir=parent)
    buf = io.StringIO()
    w = csv.writer(buf, **_csv_kwargs(args))

    def render(row):
        buf.seek(0)
        buf.truncate()
        w.writerow(row)
        return buf.getvalue().encode("utf-8")

    header = render(names)
    writer = None
    try:
        cur_part = None
        for rec in results:
            part = rec[0]
            if writer is None or part != cur_part:
                if writer is not None:
                    writer.close()
                cur_part = part
                d = os.path.join(tmp_root, *part.split("/")) if part else tmp_root
                writer = _ShardWriter(d, header, args.max_rows_per_file,
                                      args.max_bytes_per_file)
            writer.write(render(rec[3]))
        if writer is None and not args.partition_by:
            writer = _ShardWriter(tmp_root, header, None, None)
            writer.ensure_file()
        if writer is not None:
            writer.close()
            writer = None
        _swap_dir(tmp_root, out_path)
    except BaseException:
        if writer is not None:
            try:
                writer.close()
            except OSError:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise


def _swap_dir(tmp_root, out_path):
    os.chmod(tmp_root, 0o755)
    if not os.path.lexists(out_path):
        os.rename(tmp_root, out_path)
        return
    if not os.path.isdir(out_path) or os.path.islink(out_path):
        raise MergeError("--output %s exists and is not a directory" % out_path,
                         EXIT_USAGE)
    backup = tempfile.mkdtemp(prefix="." + os.path.basename(out_path) + ".old-",
                              dir=os.path.dirname(out_path))
    os.rmdir(backup)
    os.rename(out_path, backup)
    try:
        os.rename(tmp_root, out_path)
    except BaseException:
        os.rename(backup, out_path)
        raise
    shutil.rmtree(backup, ignore_errors=True)


def single_char(name):
    def conv(v):
        if len(v) != 1:
            raise argparse.ArgumentTypeError("%s must be a single character" % name)
        return v
    return conv


def build_parser():
    p = argparse.ArgumentParser(description="Merge and sort CSV/TSV/JSONL/Parquet files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--partition-by")
    p.add_argument("--max-rows-per-file", type=int)
    p.add_argument("--max-bytes-per-file", type=int)
    p.add_argument("--schema")
    p.add_argument("--type-alias-file")
    p.add_argument("--infer", choices=["strict", "loose"], default="strict")
    p.add_argument("--schema-strategy", choices=["authoritative", "consensus", "union"],
                   default="authoritative")
    p.add_argument("--on-type-error", choices=["coerce-null", "fail", "keep-string"],
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", type=single_char("--csv-quotechar"), default='"')
    p.add_argument("--csv-escapechar", type=single_char("--csv-escapechar"), default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("--input-format", choices=["auto", "csv", "tsv", "jsonl", "parquet"],
                   default="auto")
    p.add_argument("--compression", choices=["auto", "none", "gzip"], default="auto")
    p.add_argument("--parquet-row-group-bytes", type=int)
    p.add_argument("inputs", nargs="+")
    return p


def _on_signal(signum, frame):
    raise SystemExit(128 + signum)


def main(argv=None):
    args = build_parser().parse_args(argv)
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass
    try:
        run(args)
    except MergeError as e:
        sys.stderr.write("ERR %d %s\n" % (e.code, e))
        return e.code
    except (csv.Error, UnicodeDecodeError, EOFError, OSError) as e:
        sys.stderr.write("ERR %d %s\n" % (EXIT_INPUT, e))
        return EXIT_INPUT
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
