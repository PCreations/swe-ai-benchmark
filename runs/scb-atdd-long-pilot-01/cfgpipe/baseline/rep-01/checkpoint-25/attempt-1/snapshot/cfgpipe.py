#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import decimal
import json
import math
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean", "duration", "pattern", "map", "list",
         "redacted")
CUSTOM_TYPES = ("port", "size", "url", "hostport")
ALL_TYPES = TYPES + CUSTOM_TYPES
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Every present source is parsed in this order; the first parse failure halts.
# Precedence: later sources override earlier ones
# (arg > secondary-store > primary-store > env > file > default) by default;
# configurable via --priority / --legacy-priority / declaration "priority".
CONSTRAINT_FIELDS = ("choices", "min", "max", "schemes")
BOUNDED_TYPES = ("integer", "float", "duration", "port", "size")
RESOLUTION_ORDER = ("default", "file", "env", "primary-store", "secondary-store", "arg")
LEGACY_ORDER = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Order used for runtime (monitoring) updates in watch mode.
RUNTIME_ORDER = RESOLUTION_ORDER


def order_problem(names):
    """Return a description of why names is not a valid order, or None."""
    seen = set()
    for n in names:
        if not isinstance(n, str) or n not in SOURCE_FIELDS:
            return "unknown source name %s" % json.dumps(n)
        if n in seen:
            return "source name %s listed more than once" % json.dumps(n)
        seen.add(n)
    for n in SOURCE_FIELDS:
        if n not in seen:
            return "missing source name %s" % json.dumps(n)
    return None
STORE_TIMEOUT = 5.0
STORE_RETRIES = 0
BATCH_CHUNK = 100
DEFAULT_POLL_INTERVAL = 1.0

_INT_RE = re.compile(r"[+-]?[0-9]+(?:_[0-9]+)*")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_PORT_RE = re.compile(r"[0-9]+")
_TRUE = {"true", "yes", "1", "on"}
_FALSE = {"false", "no", "0", "off"}
BOOL_LITERALS = _TRUE | _FALSE
# Global --float-precision (None: shortest representation).
FLOAT_PRECISION = None


EXIT_CODES = {"USAGE": 2, "SCHEMA": 3, "UNRESOLVED": 4, "PARSE": 4, "CONSTRAINT": 4,
              "STORE": 5}
ERROR_FORMAT = "text"


class CfgError(Exception):
    def __init__(self, message, code=None, **extra):
        Exception.__init__(self, message)
        self.code = code
        self.extra = extra

    def classify(self):
        """Return (code, extra members) for this error."""
        if self.code is not None:
            return self.code, dict(self.extra)
        msg = str(self)
        extra = dict(self.extra)
        if msg.startswith("schema error"):
            return "SCHEMA", extra
        if msg.startswith("primary-store error"):
            extra.setdefault("source", "primary-store")
            return "STORE", extra
        if msg.startswith("secondary-store error"):
            extra.setdefault("source", "secondary-store")
            return "STORE", extra
        return "USAGE", extra


_MEMBER_ORDER = ("path", "paths", "field", "flag", "source", "key", "constraint", "type",
                 "value", "element", "line", "status")


def _member_strings(extra):
    out = []
    for name in _MEMBER_ORDER:
        if name not in extra:
            continue
        v = extra[name]
        if isinstance(v, (list, tuple)):
            out.extend((name, str(x)) for x in v)
        else:
            out.append((name, str(v)))
    return out


def error_text(exc, extra):
    """Text form of an error: the message plus any member string it lacks."""
    msg = str(exc)
    missing = []
    for name, text in _member_strings(extra):
        if text not in msg and text not in "".join(m[1] for m in missing):
            missing.append((name, text))
    if missing:
        msg += " (" + ", ".join("%s: %s" % (n, json.dumps(t, ensure_ascii=False))
                                for n, t in missing) + ")"
    return msg


def report_error(exc, usage_text=False):
    """Write the error to stderr and return its exit status."""
    code, extra = exc.classify()
    if ERROR_FORMAT == "json":
        obj = {"code": code, "message": str(exc) or code.lower()}
        for name in _MEMBER_ORDER:
            if name in extra:
                v = extra[name]
                obj[name] = list(v) if isinstance(v, (list, tuple)) else v
        sys.stderr.write(json.dumps(obj, separators=(",", ":")) + "\n")
    else:
        sys.stderr.write("cfgpipe: %s\n" % error_text(exc, extra))
        if usage_text:
            sys.stderr.write(USAGE)
    sys.stderr.flush()
    return EXIT_CODES[code]


def warn(text):
    if ERROR_FORMAT == "json":
        sys.stderr.write(json.dumps({"warning": text}, separators=(",", ":")) + "\n")
    else:
        sys.stderr.write("cfgpipe: warning: %s\n" % text)


class ParseError(Exception):
    pass


class ConstraintError(Exception):
    def __init__(self, constraint, value, element=None):
        Exception.__init__(self, constraint)
        self.constraint = constraint
        self.value = value
        self.element = element


class TransportError(CfgError):
    """The store could not be reached (connection/timeout failure)."""


class StatusError(CfgError):
    """The store answered with an unexpected HTTP status."""


# --------------------------------------------------------------------------
# Type parsing
# --------------------------------------------------------------------------

class Value(object):
    """A parsed, typed parameter value.

    native: value for resolved JSON output (RawJSON for floats)
    text:   string representation used in change events
    key:    identity used for change detection
    """
    __slots__ = ("ptype", "native", "text", "key")

    def __init__(self, ptype, native, text, key=None):
        self.ptype = ptype
        self.native = native
        self.text = text
        self.key = text if key is None else key

    def __eq__(self, other):
        return isinstance(other, Value) and self.key == other.key

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(self.key)

    def __repr__(self):
        return "Value(%s, %r)" % (self.ptype, self.text)


class RawJSON(object):
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


REDACTED_MASK = "<masked>"
_DURATION_RE = re.compile(r"^(?:[0-9]+[hms])+$")
_DURATION_PART = re.compile(r"([0-9]+)([hms])")
_DURATION_SECS = {"h": 3600, "m": 60, "s": 1}


def format_duration(total):
    if total == 0:
        return "0s"
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    out = ""
    if h:
        out += "%dh" % h
    if m:
        out += "%dm" % m
    if sec:
        out += "%ds" % sec
    return out


_SIZE_RE = re.compile(r"([0-9]+)(?:\.([0-9]+))?(B|KB|KiB|MB|MiB|GB|GiB)?")
_SIZE_UNITS = {None: 1, "B": 1, "KB": 1000, "KiB": 1024, "MB": 1000 ** 2,
               "MiB": 1024 ** 2, "GB": 1000 ** 3, "GiB": 1024 ** 3}
_URL_RE = re.compile(r"([A-Za-z]+)://([A-Za-z0-9.-]+)(?::([0-9]+))?([/?#].*)?", re.S)
_HOSTPORT_RE = re.compile(r"([A-Za-z0-9.-]+):([0-9]+)")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _valid_port(text):
    return (text is not None and text.isdigit() and not text.startswith("0")
            and 1 <= int(text) <= 65535)


def parse_size(raw):
    m = _SIZE_RE.fullmatch(raw)
    if not m:
        raise ParseError("invalid size %s: expected <digits>[.<digits>][unit] with unit "
                         "B, KB, KiB, MB, MiB, GB or GiB" % json.dumps(raw))
    whole, frac, unit = m.groups()
    mult = _SIZE_UNITS[unit]
    total = int(whole) * mult
    if frac is not None:
        num = int(frac) * mult
        den = 10 ** len(frac)
        if num % den:
            raise ParseError("invalid size %s: not a whole number of bytes" % json.dumps(raw))
        total += num // den
    return total


_DEC_CTX = decimal.Context(prec=400, rounding=decimal.ROUND_HALF_EVEN)


def format_float(value):
    """Shortest round-trip representation in positional notation."""
    if value == 0:
        return "0.0"
    text = format(decimal.Decimal(repr(value)), "f")
    if "." not in text:
        text += ".0"
    return text


def round_float(value, precision):
    """Round the exact double to precision decimals (half-even).
    Returns (Decimal key, text with exactly precision decimals)."""
    q = decimal.Decimal(value).quantize(decimal.Decimal(1).scaleb(-precision),
                                        context=_DEC_CTX)
    if q == 0:
        q = abs(q)
    return q, format(q, "f")


def decl_precision(decl):
    if decl.get("type") != "float":
        return None
    prec = decl.get("precision")
    if prec is not None:
        return prec
    return FLOAT_PRECISION


def parse_value(type_name, raw, precision=None):
    # Values are parsed exactly as given; only file contents are trimmed
    # (done when the file is read).
    text = raw
    if type_name == "string":
        return Value(type_name, raw, raw)
    if type_name == "redacted":
        return Value(type_name, REDACTED_MASK, REDACTED_MASK, key=("redacted", raw))
    if type_name == "integer":
        if not _INT_RE.fullmatch(text):
            raise ParseError("invalid integer %s" % json.dumps(raw))
        n = int(text.replace("_", ""))
        return Value(type_name, n, str(n))
    if type_name == "float":
        if not _FLOAT_RE.fullmatch(text):
            raise ParseError("invalid float %s" % json.dumps(raw))
        value = float(text)
        if math.isinf(value) or math.isnan(value):
            raise ParseError("float out of range %s" % json.dumps(raw))
        if value == 0:
            value = 0.0  # normalize -0.0
        if precision is None:
            rendered = format_float(value)
            key = value
        else:
            key, rendered = round_float(value, precision)
        return Value(type_name, RawJSON(rendered), rendered, key=key)
    if type_name == "boolean":
        low = text.lower()
        if low in _TRUE:
            return Value(type_name, True, "true")
        if low in _FALSE:
            return Value(type_name, False, "false")
        raise ParseError("invalid boolean %s" % json.dumps(raw))
    if type_name == "port":
        if not _PORT_RE.fullmatch(text):
            raise ParseError("invalid port %s: must be a base-10 integer" % json.dumps(raw))
        value = int(text)
        if value < 0 or value > 65535:
            raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
        return Value(type_name, str(value), str(value))
    if type_name == "size":
        n = parse_size(text)
        return Value(type_name, n, str(n))
    if type_name == "url":
        m = _URL_RE.fullmatch(text)
        scheme = m.group(1).lower() if m else None
        if (not m or scheme not in _DEFAULT_PORTS
                or (m.group(3) is not None and not _valid_port(m.group(3)))):
            raise ParseError("invalid url %s: expected http(s)://<host>[:<port>][/...]"
                             % json.dumps(raw))
        host, port, rest = m.group(2).lower(), m.group(3), m.group(4) or ""
        out = scheme + "://" + host
        if port is not None and int(port) != _DEFAULT_PORTS[scheme]:
            out += ":" + port
        out += rest
        return Value(type_name, out, out)
    if type_name == "hostport":
        m = _HOSTPORT_RE.fullmatch(text)
        if not m or not _valid_port(m.group(2)):
            raise ParseError("invalid hostport %s: expected <host>:<port>" % json.dumps(raw))
        out = m.group(1).lower() + ":" + m.group(2)
        return Value(type_name, out, out)
    if type_name == "duration":
        if not _DURATION_RE.fullmatch(text):
            raise ParseError("invalid duration %s: expected one or more <integer><unit> "
                             "pairs with units h, m, s" % json.dumps(raw))
        total = 0
        for num, unit in _DURATION_PART.findall(text):
            total += int(num) * _DURATION_SECS[unit]
        rendered = format_duration(total)
        return Value(type_name, rendered, rendered)
    if type_name == "pattern":
        try:
            re.compile(text)
        except (re.error, RecursionError, OverflowError, ValueError) as exc:
            raise ParseError("invalid pattern %s: %s" % (json.dumps(raw), exc))
        return Value(type_name, raw, raw)
    if type_name in ("list", "map") and not LEGACY_LISTS:
        return parse_collection(type_name, raw)
    if type_name == "map":
        pairs = {}
        if text != "":
            for seg in text.split(","):
                if ":" not in seg:
                    raise ParseError("invalid map %s: entry %s has no ':' separator"
                                     % (json.dumps(raw), json.dumps(seg)))
                k, v = seg.split(":", 1)
                pairs[k] = v
        rendered = ",".join("%s:%s" % (k, pairs[k]) for k in sorted(pairs))
        return Value(type_name, dict(pairs), rendered, key=tuple(sorted(pairs.items())))
    if type_name == "list":
        items = [] if text == "" else text.split(",")
        return Value(type_name, list(items), ",".join(items), key=tuple(items))
    raise ParseError("unknown type %s" % json.dumps(type_name))


LEGACY_LISTS = False
_WS = " \t\r\n"


class ArgOccurrences(str):
    """The occurrences of a repeated list/map arg, joined with ','; the
    individual occurrences are kept in .parts."""
    def __new__(cls, parts):
        obj = str.__new__(cls, ",".join(parts))
        obj.parts = list(parts)
        return obj


def _collection_value(type_name, data):
    if type_name == "list":
        items = list(data)
        return Value(type_name, items, ",".join(items), key=tuple(items))
    pairs = dict(data)
    rendered = ",".join("%s:%s" % (k, pairs[k]) for k in sorted(pairs))
    return Value(type_name, pairs, rendered, key=tuple(sorted(pairs.items())))


def _parse_collection_one(type_name, raw):
    text = raw.strip(_WS)
    opener = "[" if type_name == "list" else "{"
    if text.startswith(opener):
        try:
            data = json.loads(text, object_pairs_hook=list)
        except (ValueError, RecursionError) as exc:
            raise ParseError("invalid %s %s: invalid JSON: %s" % (type_name, json.dumps(raw), exc))
        if type_name == "list":
            if not isinstance(data, list) or any(not isinstance(x, str) for x in data):
                raise ParseError("invalid list %s: JSON form must be an array of strings"
                                 % json.dumps(raw))
            return list(data)
        if (not isinstance(data, list)
                or any(not isinstance(v, str) for _, v in data)):
            raise ParseError("invalid map %s: JSON form must be an object of strings"
                             % json.dumps(raw))
        if any(k == "" for k, _ in data):
            raise ParseError("invalid map %s: JSON form has an empty key" % json.dumps(raw))
        return list(data)
    if type_name == "list":
        return [x for x in (seg.strip(_WS) for seg in raw.split(",")) if x != ""]
    pairs = []
    for seg in raw.split(","):
        if seg.strip(_WS) == "":
            continue
        if ":" not in seg:
            raise ParseError("invalid map %s: entry %s has no ':' separator"
                             % (json.dumps(raw), json.dumps(seg)))
        k, v = seg.split(":", 1)
        k, v = k.strip(_WS), v.strip(_WS)
        if k == "":
            raise ParseError("invalid map %s: entry %s has an empty key"
                             % (json.dumps(raw), json.dumps(seg)))
        pairs.append((k, v))
    return pairs


def parse_collection(type_name, raw):
    parts = raw.parts if isinstance(raw, ArgOccurrences) else [raw]
    data = []
    for part in parts:
        data.extend(_parse_collection_one(type_name, part))
    return _collection_value(type_name, data)


def to_json(obj):
    """Serialize resolved output using type-native representations."""
    if isinstance(obj, Value):
        return to_json(obj.native)
    if isinstance(obj, RawJSON):
        return obj.text
    if isinstance(obj, dict):
        return "{" + ", ".join("%s: %s" % (json.dumps(k), to_json(v))
                               for k, v in obj.items()) + "}"
    if isinstance(obj, (list, tuple)):
        return "[" + ", ".join(to_json(v) for v in obj) + "]"
    return json.dumps(obj)


# --------------------------------------------------------------------------
# Schema loading
# --------------------------------------------------------------------------

def _pairs_hook(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema error: duplicate key %s" % json.dumps(key), "SCHEMA", path="")
        obj[key] = value
    return obj


def load_schema(path, validate=True):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema error: file not found: %s" % path, "SCHEMA", path="")
    except OSError as exc:
        raise CfgError("schema error: cannot read %s: %s" % (path, exc.strerror or exc),
                       "SCHEMA", path="")
    except UnicodeDecodeError as exc:
        raise CfgError("schema error: invalid encoding in %s: %s" % (path, exc), "SCHEMA", path="")
    try:
        schema = json.loads(text, object_pairs_hook=_pairs_hook)
    except CfgError:
        raise
    except ValueError as exc:
        raise CfgError("schema error: invalid JSON in %s: %s" % (path, exc), "SCHEMA", path="")
    if not validate:
        return schema
    return validate_schema(schema)


def is_param_decl(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def iter_params(schema, prefix=()):
    """Yield (path_tuple, decl) for every parameter in a (validated) schema."""
    for name, node in schema.items():
        path = prefix + (name,)
        if is_param_decl(node):
            yield path, node
        else:
            for item in iter_params(node, path):
                yield item


def dotted(path):
    return ".".join(path)


class UnclosedPlaceholder(Exception):
    pass


def parse_template(text):
    """Split a default into parts: ("lit", text) / ("ref", reference)."""
    parts = []
    lit = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("$${", i):
            lit.append("${")
            i += 3
            continue
        if text.startswith("${", i):
            end = text.find("}", i + 2)
            if end < 0:
                raise UnclosedPlaceholder()
            if lit:
                parts.append(("lit", "".join(lit)))
                lit = []
            parts.append(("ref", text[i + 2:end]))
            i = end + 1
            continue
        lit.append(text[i])
        i += 1
    if lit:
        parts.append(("lit", "".join(lit)))
    return parts


def template_refs(parts):
    return [p[1] for p in parts if p[0] == "ref"]


def unescape_default(text):
    return "".join(p[1] for p in parse_template(text))


def _decl_at(schema, path):
    node = schema
    for name in path:
        node = node[name]
    return node


def _validate_interpolation(schema):
    paths = {}
    order = []
    for path, _ in iter_params(schema):
        paths[dotted(path)] = path
        order.append(dotted(path))
    graph = {}
    for name in order:
        decl = _decl_at(schema, paths[name])
        if "default" not in decl:
            graph[name] = []
            continue
        try:
            parts = parse_template(decl["default"])
        except UnclosedPlaceholder:
            raise CfgError("schema error: parameter %s: default %s has an unclosed "
                           "placeholder" % (json.dumps(name), json.dumps(decl["default"])),
                           "SCHEMA", path=name, field="default")
        refs = template_refs(parts)
        for ref in refs:
            if ref not in paths:
                raise CfgError("schema error: parameter %s: default references %s, which "
                               "is not a parameter" % (json.dumps(name), json.dumps(ref)),
                               "SCHEMA", path=name, field="default", value=ref)
        graph[name] = refs
    # cycle detection (iterative DFS)
    state = {}
    for start in order:
        if state.get(start):
            continue
        stack = [(start, iter(graph[start]))]
        onpath = [start]
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                onpath.pop()
                state[node] = 2
                continue
            st = state.get(nxt)
            if st == 1:
                cycle = onpath[onpath.index(nxt):]
                members = set(cycle)
                raise CfgError("schema error: default interpolation cycle: %s"
                               % " -> ".join(json.dumps(c) for c in cycle + [nxt]),
                               "SCHEMA", paths=[n for n in order if n in members],
                               field="default")
            if st is None:
                state[nxt] = 1
                onpath.append(nxt)
                stack.append((nxt, iter(graph[nxt])))


class _RaiseSink(object):
    """Validation sink of the normal mode: the first fault is fatal."""
    collecting = False

    def add(self, code, exc):
        raise exc

    def run(self, code, fn, *args):
        return fn(*args)


class _CollectSink(object):
    """Validation sink of --check: every fault is recorded."""
    collecting = True

    def __init__(self):
        self.errors = []      # (entry sequence number, path, code, field, message)
        self.seq = 0
        self.parameters = 0
        self.entry_seq = {}   # parameter path -> sequence number

    def next_entry(self):
        self.seq += 1
        return self.seq

    def add(self, code, exc, seq=None):
        path = exc.extra.get("path", "")
        msg = str(exc)
        if msg.startswith("schema error: "):
            msg = msg[len("schema error: "):]
        self.errors.append((self.seq if seq is None else seq, path, code,
                            exc.extra.get("field"), msg or code.lower()))

    def run(self, code, fn, *args):
        try:
            return True, fn(*args)
        except CfgError as exc:
            self.add(code, exc)
            return False, None


_RAISE = _RaiseSink()


def _validate_param(path, decl, sink=_RAISE):
    pname = dotted(path)
    name = json.dumps(pname)
    ptype = decl["type"]

    def err(msg, field, **extra):
        return CfgError("schema error: parameter %s: %s" % (name, msg), "SCHEMA",
                        path=pname, field=field, **extra)

    if ptype not in ALL_TYPES:
        sink.add("UNKNOWN_TYPE", err("unrecognized type %s (expected one of %s)"
                                     % (json.dumps(ptype), ", ".join(ALL_TYPES)), "type",
                                     value=ptype))
        return False
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            sink.add("INVALID_FIELD", err("field %s must be a string" % json.dumps(field),
                                          field))

    def check_priority():
        prio = decl["priority"]
        if not isinstance(prio, list):
            raise err("field \"priority\" must be an array", "priority")
        problem = order_problem(prio)
        if problem:
            extra = {}
            for n in prio:
                if isinstance(n, str) and n not in SOURCE_FIELDS:
                    extra["value"] = n
                    break
            raise err("invalid priority: %s" % problem, "priority", **extra)

    def check_aliases():
        aliases = decl["arg-aliases"]
        if not isinstance(aliases, list) or any(not isinstance(a, str) for a in aliases):
            raise err("field \"arg-aliases\" must be an array of strings", "arg-aliases")
        if "arg" not in decl:
            raise err("field \"arg-aliases\" requires \"arg\"", "arg-aliases")

    def check_required():
        if not isinstance(decl["required"], bool):
            raise err("field \"required\" must be a boolean", "required")

    def check_deprecated():
        if not isinstance(decl["deprecated"], str):
            raise err("field \"deprecated\" must be a string", "deprecated")

    def check_precision():
        prec = decl["precision"]
        if ptype != "float":
            raise err("field \"precision\" is only allowed on type float (not %s)" % ptype,
                      "precision")
        if not _is_int(prec) or not 1 <= prec <= 15:
            raise err("field \"precision\" must be an integer from 1 to 15", "precision")

    if "priority" in decl:
        sink.run("INVALID_PRIORITY", check_priority)
    precision_ok = True
    for field, fn in (("arg-aliases", check_aliases), ("required", check_required),
                      ("deprecated", check_deprecated), ("precision", check_precision)):
        if field in decl:
            res = sink.run("INVALID_FIELD", fn)
            if field == "precision" and sink.collecting and not res[0]:
                precision_ok = False
    _validate_constraints(err, ptype, decl, sink,
                          decl.get("precision") if precision_ok else None)
    return True


def _validate_constraints(err, ptype, decl, sink=_RAISE, precision=None):
    if ptype == "redacted":
        for field in CONSTRAINT_FIELDS:
            if field in decl:
                sink.add("INVALID_CONSTRAINT",
                         err("type redacted must not declare %s" % json.dumps(field), field))
                return
        return

    def check_choices():
        choices = decl["choices"]
        if not isinstance(choices, list) or not choices:
            raise err("field \"choices\" must be a non-empty array of strings", "choices")
        for c in choices:
            if not isinstance(c, str):
                raise err("field \"choices\" must be a non-empty array of strings "
                          "(found %s)" % json.dumps(c), "choices",
                          value=json.dumps(c, ensure_ascii=False))
            if ptype == "list" and not LEGACY_LISTS:
                continue
            try:
                parse_value(ptype, c, precision)
            except ParseError as exc:
                raise err("choice %s is not a valid %s: %s" % (json.dumps(c), ptype, exc),
                          "choices", value=c)

    def check_schemes():
        schemes = decl["schemes"]
        if ptype != "url":
            raise err("field \"schemes\" is only allowed on type url (not %s)" % ptype,
                      "schemes")
        if (not isinstance(schemes, list) or not schemes
                or any(not isinstance(x, str) or x not in ("http", "https") for x in schemes)):
            raise err("field \"schemes\" must be a non-empty array of \"http\" or "
                      "\"https\"", "schemes")

    def check_bound(field):
        if ptype not in BOUNDED_TYPES:
            raise err("field %s is only allowed on types %s (not %s)"
                      % (json.dumps(field), ", ".join(BOUNDED_TYPES), ptype), field)
        raw = decl[field]
        if not isinstance(raw, str):
            raise err("field %s must be a string" % json.dumps(field), field)
        try:
            return numeric_value(parse_value(ptype, raw, precision))
        except ParseError as exc:
            raise err("%s %s is not a valid %s: %s" % (field, json.dumps(raw), ptype, exc),
                      field)

    if "choices" in decl:
        sink.run("INVALID_CONSTRAINT", check_choices)
    if "schemes" in decl:
        sink.run("INVALID_CONSTRAINT", check_schemes)
    bounds = {}
    for field in ("min", "max"):
        if field not in decl:
            continue
        res = sink.run("INVALID_CONSTRAINT", check_bound, field)
        if sink.collecting:
            if res[0]:
                bounds[field] = res[1]
        else:
            bounds[field] = res
    if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
        sink.add("INVALID_CONSTRAINT", err("min %s is greater than max %s"
                                           % (json.dumps(decl["min"]),
                                              json.dumps(decl["max"])), "min"))


def numeric_value(value):
    ptype = value.ptype
    if ptype == "integer":
        return value.native
    if ptype == "float":
        return value.key
    if ptype == "port":
        return int(value.text)
    if ptype == "size":
        return value.native
    if ptype == "duration":
        return sum(int(n) * _DURATION_SECS[u] for n, u in _DURATION_PART.findall(value.text))
    raise ParseError("type %s is not ordered" % ptype)


def violated_constraint(decl, value):
    """Return the name of the first violated constraint, or None."""
    ptype = decl["type"]
    if ptype == "redacted":
        return None
    prec = decl_precision(decl)
    choices = decl.get("choices")
    if choices is not None and ptype == "list" and not LEGACY_LISTS:
        allowed = set(choices)
        for el in value.native:
            if el not in allowed:
                return ("choices", el)
    elif choices is not None:
        if value.text not in set(parse_value(ptype, c, prec).text for c in choices):
            return "choices"
    if "min" in decl and (numeric_value(value)
                          < numeric_value(parse_value(ptype, decl["min"], prec))):
        return "min"
    if "max" in decl and (numeric_value(value)
                          > numeric_value(parse_value(ptype, decl["max"], prec))):
        return "max"
    schemes = decl.get("schemes")
    if schemes is not None and value.text.split(":", 1)[0] not in schemes:
        return "schemes"
    return None


def checked_value(decl, raw):
    """Parse raw and check constraints; raises ParseError or ConstraintError."""
    value = parse_value(decl["type"], raw, decl_precision(decl))
    bad = violated_constraint(decl, value)
    if bad is not None:
        element = None
        if isinstance(bad, tuple):
            bad, element = bad
        raise ConstraintError(bad, value, element)
    return value


V2_SOURCE_FIELDS = SOURCE_FIELDS + ("arg-aliases",)
V2_MEMBERS = {"sources": V2_SOURCE_FIELDS, "constraints": CONSTRAINT_FIELDS}


def _flatten_v2(path, decl, sink=_RAISE):
    """Check the format-2 structure of a declaration; return the format-1 equivalent
    (made of the correctly placed fields)."""
    pname = dotted(path)
    name = json.dumps(pname)

    def err(msg, field, **extra):
        return CfgError("schema error: parameter %s: %s" % (name, msg), "SCHEMA",
                        path=pname, field=field, **extra)

    flat = {}
    for key in decl:
        if key in V2_SOURCE_FIELDS or key in CONSTRAINT_FIELDS:
            where = "sources" if key in V2_SOURCE_FIELDS else "constraints"
            sink.add("INVALID_FIELD", err("field %s must be declared in %s in format 2"
                                          % (json.dumps(key), json.dumps(where)), key))
    sections = {}
    for member in ("sources", "constraints"):
        if member in decl:
            if not isinstance(decl[member], dict):
                sink.add("INVALID_FIELD", err("field %s must be an object"
                                              % json.dumps(member), member))
            else:
                sections[member] = decl[member]
    for member, allowed in V2_MEMBERS.items():
        for key in sections.get(member, {}):
            if key not in allowed:
                sink.add("INVALID_FIELD", err("%s does not accept field %s"
                                              % (json.dumps(member), json.dumps(key)),
                                              member, value=key))
    for key, value in decl.items():
        if key in V2_MEMBERS:
            if key in sections:
                flat.update((k, v) for k, v in value.items() if k in V2_MEMBERS[key])
        elif key in V2_SOURCE_FIELDS or key in CONSTRAINT_FIELDS:
            continue
        else:
            flat[key] = value
    return flat


GROUP_ANNOTATIONS = SOURCE_FIELDS + CONSTRAINT_FIELDS + ("priority", "required", "deprecated",
                                                         "arg-aliases", "precision")


def _validate_group(path, group, fmt=1, sink=_RAISE, skip_params=None):
    """Validate a group; return a copy where format-2 declarations are flattened."""
    gpath = dotted(path)
    gname = json.dumps(gpath) if path else "<root>"
    if "type" in group and isinstance(group["type"], str):
        sink.add("INVALID_GROUP",
                 CfgError("schema error: group %s: groups must not define \"type\"" % gname,
                          "SCHEMA", path=gpath, field="type"))
        return {}
    for field in GROUP_ANNOTATIONS:
        if field in group and not isinstance(group[field], dict):
            if field in SOURCE_FIELDS + CONSTRAINT_FIELDS + ("priority",):
                kind = ("constraint" if field in CONSTRAINT_FIELDS else
                        "priority" if field == "priority" else "source annotation")
                msg = ("schema error: group %s: group must not carry %s %s"
                       % (gname, kind, json.dumps(field)))
            else:
                msg = "schema error: group %s: group must not carry %s" % (gname,
                                                                          json.dumps(field))
            sink.add("INVALID_GROUP", CfgError(msg, "SCHEMA", path=gpath, field=field))
    out = {}
    for name, node in group.items():
        child = path + (name,)
        if sink.collecting:
            if name in GROUP_ANNOTATIONS and not isinstance(node, dict):
                continue  # annotation, already reported
            seq = sink.next_entry()
        if not isinstance(node, dict):
            sink.add("INVALID_ENTRY",
                     CfgError("schema error: entry %s in group %s must be an object"
                              % (json.dumps(dotted(child)), gname),
                              "SCHEMA", path=dotted(child)))
            continue
        if is_param_decl(node) and any(isinstance(v, dict) for k, v in node.items()
                                       if not (fmt == 2 and k in V2_MEMBERS)):
            # Object-valued children make this node a group; a group must not
            # define a string-valued "type" for itself.
            sink.add("INVALID_GROUP",
                     CfgError("schema error: group %s: groups must not define \"type\" "
                              "(found \"type\": %s alongside object-valued entries)"
                              % (json.dumps(dotted(child)), json.dumps(node["type"])),
                              "SCHEMA", path=dotted(child), field="type"))
            continue
        if is_param_decl(node):
            if sink.collecting:
                sink.parameters += 1
                sink.entry_seq[dotted(child)] = seq
            if fmt == 2:
                node = _flatten_v2(child, node, sink)
            if not _validate_param(child, node, sink) and skip_params is not None:
                skip_params.add(dotted(child))
            out[name] = node
        else:
            out[name] = _validate_group(child, node, fmt, sink, skip_params)
    return out


def _schema_root(schema, sink=_RAISE):
    """Check the document level; return (format, root entries) or None."""
    if not isinstance(schema, dict):
        sink.add("INVALID_ROOT", CfgError("schema error: root must be a JSON object",
                                          "SCHEMA", path=""))
        return None
    fmt = 1
    if "$format" in schema:
        fmt = schema["$format"]
        if not _is_int(fmt) or fmt not in (1, 2):
            sink.add("INVALID_FORMAT",
                     CfgError("schema error: invalid $format %s (expected 1 or 2)"
                              % json.dumps(fmt), "SCHEMA", path="", field="$format"))
            return None
    root = dict((k, v) for k, v in schema.items() if not k.startswith("$"))
    if not root:
        sink.add("INVALID_ROOT", CfgError("schema error: root must be a non-empty JSON "
                                          "object", "SCHEMA", path=""))
        return None
    return fmt, root


def validate_schema(schema):
    """Validate a schema document; return its format-1 equivalent without reserved keys."""
    fmt, root = _schema_root(schema)
    flat = _validate_group((), root, fmt)
    _validate_interpolation(flat)
    return flat


def _check_interpolation(flat, sink, skip):
    """Collect the reference faults and the reference cycles of the defaults."""
    order = []
    paths = {}
    for path, _ in iter_params(flat):
        paths[dotted(path)] = path
        order.append(dotted(path))
    graph = {}
    for name in order:
        decl = _decl_at(flat, paths[name])
        graph[name] = []
        if name in skip or not isinstance(decl.get("default"), str):
            continue
        seq = sink.entry_seq.get(name)
        try:
            parts = parse_template(decl["default"])
        except UnclosedPlaceholder:
            sink.add("INVALID_REFERENCE",
                     CfgError("parameter %s: default %s has an unclosed placeholder"
                              % (json.dumps(name), json.dumps(decl["default"])), "SCHEMA",
                              path=name, field="default"), seq)
            continue
        refs = template_refs(parts)
        unknown = [r for r in refs if r not in paths]
        if unknown:
            sink.add("INVALID_REFERENCE",
                     CfgError("parameter %s: default references %s, which %s not a "
                              "parameter" % (json.dumps(name),
                                             ", ".join(json.dumps(r) for r in unknown),
                                             "is" if len(unknown) == 1 else "are"),
                              "SCHEMA", path=name, field="default"), seq)
        graph[name] = [r for r in refs if r in paths]
    for name in order:
        seen = set()
        stack = list(graph[name])
        found = False
        while stack:
            node = stack.pop()
            if node == name:
                found = True
                break
            if node in seen:
                continue
            seen.add(node)
            stack.extend(graph[node])
        if found:
            sink.add("REFERENCE_CYCLE",
                     CfgError("parameter %s: default belongs to a reference cycle"
                              % json.dumps(name), "SCHEMA", path=name, field="default"),
                     sink.entry_seq.get(name))


def check_schema(schema):
    """--check: return (report text, exit status)."""
    sink = _CollectSink()
    head = _schema_root(schema, sink)
    if head is not None:
        fmt, root = head
        skip = set()
        flat = _validate_group((), root, fmt, sink, skip)
        _check_interpolation(flat, sink, skip)
    errors = sorted(sink.errors, key=lambda e: e[0])
    report = {"valid": not errors,
              "parameters": sink.parameters if head is not None else 0,
              "errors": [{"path": p, "code": c, "field": f, "message": m}
                         for _, p, c, f, m in errors]}
    return json.dumps(report, separators=(",", ":"), ensure_ascii=False) + "\n", \
        (0 if not errors else 3)


MIGRATE_DIRECT = ("required", "priority", "deprecated", "precision")


def migrate_node(node):
    if is_param_decl(node):
        out = {"type": node["type"]}
        sources = dict((k, v) for k, v in node.items() if k in V2_SOURCE_FIELDS)
        constraints = dict((k, v) for k, v in node.items() if k in CONSTRAINT_FIELDS)
        if sources:
            out["sources"] = sources
        if constraints:
            out["constraints"] = constraints
        for k in MIGRATE_DIRECT:
            if k in node:
                out[k] = node[k]
        return out
    return dict((k, migrate_node(v)) for k, v in node.items())


def migrate_schema(schema):
    doc = {"$format": 2}
    doc.update(migrate_node(schema))
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False) + "\n"


def check_store_config(schema, base_url, field="primary-store"):
    if base_url is not None:
        return
    missing = [dotted(p) for p, decl in iter_params(schema) if field in decl]
    if missing:
        raise CfgError("setup error: parameter %s declares %s but "
                       "--%s is not configured"
                       % (", ".join(json.dumps(n) for n in missing), field, field),
                       "USAGE", path=missing[0], source=field)


def check_primary_config(schema, base_url):
    check_store_config(schema, base_url, "primary-store")


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_request(url, timeout, data=None):
    """Return (status, body bytes). Raises the underlying exception on transport failure."""
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, body


def with_retries(fn, *args):
    """Run a seed-time store request, resending it on failure (--store-retries)."""
    attempt = 0
    while True:
        try:
            return fn(*args)
        except CfgError:
            if attempt >= STORE_RETRIES:
                raise
            attempt += 1


def chunks(keys, size=None):
    size = size or BATCH_CHUNK
    return [keys[i:i + size] for i in range(0, len(keys), size)]


def _exc_reason(exc):
    return getattr(exc, "reason", None) or exc


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# --------------------------------------------------------------------------
# Primary store connector
# --------------------------------------------------------------------------

def primary_lookup_full(base_url, key, name):
    """Return (value, version) for key, or None if the key is missing."""
    url = "%s/v1/primary/kv?key=%s" % (base_url.rstrip("/"),
                                       urllib.parse.quote(key, safe=""))

    def fail(reason):
        return CfgError("primary-store error: parameter %s: source primary-store: key %s: %s"
                        % (json.dumps(name), json.dumps(key), reason),
                        "STORE", source="primary-store", key=key)

    try:
        status, body = http_request(url, STORE_TIMEOUT)
    except Exception as exc:
        raise fail("request failed: %s" % _exc_reason(exc))

    if status not in (200, 404):
        exc = fail("unexpected HTTP status %d" % status)
        exc.extra["status"] = status
        raise exc
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise fail("malformed response (HTTP %d)" % status)
    if not isinstance(data, dict):
        raise fail("malformed response (HTTP %d)" % status)
    if status == 404:
        if data.get("found") is not False:
            raise fail("malformed response (HTTP 404)")
        return None
    if data.get("found") is not True:
        raise fail("malformed response: expected found=true")
    value = data.get("value")
    if not isinstance(value, str):
        raise fail("malformed response: value must be a string")
    version = data.get("version")
    if not _is_int(version):
        raise fail("malformed response: version must be an integer")
    return value, version


def primary_lookup(base_url, key, name):
    res = primary_lookup_full(base_url, key, name)
    return None if res is None else res[0]


def primary_watch(base_url, cursor, keys):
    """Return (next_cursor, events). Raises CfgError on any failure."""
    query = [("cursor", str(cursor))] + [("key", k) for k in keys]
    url = "%s/v1/primary/watch?%s" % (base_url.rstrip("/"),
                                      urllib.parse.urlencode(query, quote_via=urllib.parse.quote))

    def fail(reason):
        return CfgError("primary-store error: watch: %s" % reason, "STORE",
                        source="primary-store")

    try:
        status, body = http_request(url, STORE_TIMEOUT)
    except Exception as exc:
        raise fail("request failed: %s" % _exc_reason(exc))
    if status != 200:
        exc = fail("unexpected HTTP status %d" % status)
        exc.extra["status"] = status
        raise exc
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise fail("malformed response: invalid JSON")
    if not isinstance(data, dict):
        raise fail("malformed response: expected an object")
    nxt = data.get("cursor")
    if not _is_int(nxt):
        raise fail("malformed response: cursor must be an integer")
    events = data.get("events")
    if not isinstance(events, list):
        raise fail("malformed response: events must be an array")
    out = []
    for ev in events:
        if not isinstance(ev, dict):
            raise fail("malformed response: event must be an object")
        k = ev.get("key")
        v = ev.get("value")
        ver = ev.get("version")
        if not isinstance(k, str):
            raise fail("malformed response: event key must be a string")
        if v is not None and not isinstance(v, str):
            raise fail("malformed response: event value must be a string")
        if not _is_int(ver):
            raise fail("malformed response: event version must be an integer")
        out.append((k, v, ver))
    return nxt, out


# --------------------------------------------------------------------------
# Secondary store connector
# --------------------------------------------------------------------------

def secondary_lookup(base_url, key, name):
    """Return the string value for key, or None if the key is missing."""
    url = "%s/v1/secondary/kv?key=%s" % (base_url.rstrip("/"),
                                         urllib.parse.quote(key, safe=""))

    def fail(reason):
        return CfgError("secondary-store error: parameter %s: source secondary-store: key %s: %s"
                        % (json.dumps(name), json.dumps(key), reason),
                        "STORE", source="secondary-store", key=key)

    try:
        status, body = http_request(url, STORE_TIMEOUT)
    except Exception as exc:
        raise TransportError(str(fail("request failed: %s" % _exc_reason(exc))), "STORE",
                             source="secondary-store", key=key)
    if status not in (200, 404):
        raise StatusError(str(fail("unexpected HTTP status %d" % status)), "STORE",
                          source="secondary-store", key=key, status=status)
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise fail("malformed response (HTTP %d)" % status)
    if not isinstance(data, dict):
        raise fail("malformed response (HTTP %d)" % status)
    found = data.get("found")
    if found is False:
        return None
    if found is not True or status != 200:
        raise fail("malformed response: expected boolean found")
    value = data.get("value")
    if not isinstance(value, str):
        raise fail("malformed response: value must be a string")
    return value


def secondary_batch_read(base_url, keys):
    """Return list of (key, status, value) matching keys order."""
    url = "%s/v1/secondary/batch-read" % base_url.rstrip("/")

    def fail(reason):
        return CfgError("secondary-store error: batch-read: %s" % reason, "STORE",
                        source="secondary-store")

    payload = json.dumps({"keys": list(keys)}).encode("utf-8")
    try:
        status, body = http_request(url, STORE_TIMEOUT, data=payload)
    except Exception as exc:
        raise TransportError(str(fail("request failed: %s" % _exc_reason(exc))), "STORE",
                             source="secondary-store")
    if status != 200:
        raise StatusError(str(fail("unexpected HTTP status %d" % status)), "STORE",
                          source="secondary-store", status=status)
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise fail("malformed response: invalid JSON")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise fail("malformed response: items must be an array")
    items = data["items"]
    if len(items) != len(keys):
        raise fail("malformed response: expected %d items, got %d" % (len(keys), len(items)))
    out = []
    for key, item in zip(keys, items):
        if not isinstance(item, dict):
            raise fail("malformed response: item must be an object")
        if item.get("key") != key:
            raise fail("malformed response: item key mismatch (expected %s)" % json.dumps(key))
        st = item.get("status")
        if st == "ok":
            v = item.get("value")
            if not isinstance(v, str):
                raise fail("malformed response: item value must be a string")
            out.append((key, "ok", v))
        elif st in ("missing", "error"):
            out.append((key, st, None))
        else:
            raise fail("malformed response: invalid item status %s" % json.dumps(st))
    return out


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def arg_names_of(decl):
    if "arg" not in decl:
        return []
    return [decl["arg"]] + list(decl.get("arg-aliases", []))


def parse_cli_args(argv, schema=None, strict=False):
    """Match the arg candidates against the schema.

    Returns mapping path -> provided raw value (joined for list/map, last
    occurrence otherwise). Raises a USAGE CfgError for a missing value or,
    with strict, for the first ignored candidate."""
    params = list(iter_params(schema)) if schema is not None else []
    names = {}
    for _, decl in params:
        for n in arg_names_of(decl):
            names.setdefault(n, []).append(decl["type"])
    switches = set(n for n, types in names.items() if all(t == "boolean" for t in types))
    if "--" in argv:
        argv = argv[:argv.index("--")]
    occ = {}
    i = 0
    while i < len(argv):
        tok = argv[i]
        i += 1
        matched = False
        if tok.startswith("-"):
            body = tok[2:] if tok.startswith("--") else tok[1:]
            head, eq, val = body.partition("=")
            if eq and head in names:
                occ.setdefault(head, []).append((i, val))
                matched = True
            elif body in switches:
                value = "true"
                if i < len(argv) and argv[i].lower() in BOOL_LITERALS:
                    value = argv[i]
                    i += 1
                occ.setdefault(body, []).append((i, value))
                matched = True
            elif body in names:
                if i >= len(argv):
                    raise CfgError("usage error: arg %s requires a value (%s)"
                                   % (json.dumps(body), tok), "USAGE", flag=tok)
                occ.setdefault(body, []).append((i, argv[i]))
                i += 1
                matched = True
            elif body.startswith("no-") and body[3:] in switches:
                occ.setdefault(body[3:], []).append((i, "false"))
                matched = True
        if not matched and strict:
            raise CfgError("usage error: unmatched arg candidate %s" % json.dumps(tok),
                           "USAGE", flag=tok)
    result = {}
    for path, decl in params:
        found = []
        for n in dict.fromkeys(arg_names_of(decl)):
            found.extend(occ.get(n, ()))
        if not found:
            continue
        found.sort(key=lambda o: o[0])
        if decl["type"] in ("list", "map"):
            result[path] = ArgOccurrences([v for _, v in found])
        else:
            result[path] = found[-1][1]
    return result


def read_file_source(path):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError):
        return None
    content = content.strip()
    if content == "":
        return None
    return content


def compose_primary_key(prefix, key):
    if prefix is None:
        return key
    p = prefix.strip("/")
    k = key.lstrip("/")
    if p == "":
        return k
    return "%s/%s" % (p, k)


def compose_secondary_key(prefix, separator, key):
    if not prefix:
        return key
    return "%s%s%s" % (prefix, separator or "", key)


class Context(object):
    def __init__(self, cli, primary=None, secondary=None, primary_prefix=None,
                 secondary_prefix=None, secondary_separator=None, order=None):
        self.cli = cli
        self.order = tuple(order) if order else RESOLUTION_ORDER
        self.primary = primary
        self.secondary = secondary
        self.primary_prefix = primary_prefix
        self.secondary_prefix = secondary_prefix
        self.secondary_separator = secondary_separator
        # path -> version of primary-store value seen at seed time (None if missing)
        self.primary_versions = {}
        # store -> composed key -> seed lookup result (one request per key)
        self.lookup_cache = {}
        self.secondary_prefetched = False
        self.allow_unresolved = False
        self.optional_paths = []
        self.require_paths = []
        # parameters whose winning source at seed time is an interpolated default
        self.derived = set()
        # ordered (path, decl) list of the schema being resolved
        self.params = None
        # env source providers
        self.env_prefix = ""
        self.env_fallback = False
        self.ignore_environment = False
        self.env_assignments = {}
        self.env_files = []

    def env_lookup(self, ref):
        names = [self.env_prefix + ref]
        if self.env_fallback and self.env_prefix:
            names.append(ref)
        for name in names:
            for provider in self.env_providers():
                if name in provider:
                    return provider[name]
        return None

    def env_providers(self):
        out = [self.env_assignments]
        if not self.ignore_environment:
            out.append(os.environ)
        out.extend(reversed(self.env_files))
        return out

    def is_required(self, path, decl):
        name = dotted(path)
        if any(path_selects(p, name) for p in self.require_paths):
            return True
        if self.allow_unresolved or any(path_selects(p, name) for p in self.optional_paths):
            return False
        return decl.get("required", True)

    def order_for(self, decl):
        if "priority" in decl:
            return tuple(decl["priority"])
        return self.order

    def primary_key(self, key):
        return compose_primary_key(self.primary_prefix, key)

    def secondary_key(self, key):
        return compose_secondary_key(self.secondary_prefix, self.secondary_separator, key)


def seed_store_error(exc, ctx, source, key):
    """Complete a seed lookup failure with its source, key and declaring paths."""
    code, extra = exc.classify()
    extra["source"] = source
    extra["key"] = key
    compose = ctx.primary_key if source == "primary-store" else ctx.secondary_key
    extra["paths"] = [dotted(p) for p, d in (ctx.params or ())
                      if source in d and isinstance(d[source], str)
                      and compose(d[source]) == key]
    return CfgError(str(exc), "STORE", **extra)


class _ItemError(object):
    def __init__(self, exc):
        self.exc = exc


def secondary_keys_of(ctx):
    """Distinct composed secondary keys, ordered by first declaring parameter."""
    keys = []
    seen = set()
    for _p, d in (ctx.params or ()):
        ref = d.get("secondary-store")
        if isinstance(ref, str):
            k = ctx.secondary_key(ref)
            if k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def prefetch_secondary(ctx, keys, cache):
    """Seed-time batch reads of all secondary keys, chunk by chunk."""
    if ctx.secondary_prefetched:
        return
    ctx.secondary_prefetched = True
    for chunk in chunks(keys):
        items = with_retries(secondary_batch_read, ctx.secondary, chunk)
        for key, status, value in items:
            if status == "ok":
                cache[key] = value
            elif status == "missing":
                cache[key] = None
            else:
                cache[key] = _ItemError(CfgError(
                    "secondary-store error: key %s: store reported an error"
                    % json.dumps(key), "STORE", source="secondary-store", key=key))


def lookup_source(source, ref, ctx, path):
    name = dotted(path)
    if source == "default":
        return unescape_default(ref)
    if source == "env":
        return ctx.env_lookup(ref)
    if source == "file":
        return read_file_source(ref)
    if source == "primary-store":
        key = ctx.primary_key(ref)
        cache = ctx.lookup_cache.setdefault("primary-store", {})
        if key not in cache:
            try:
                cache[key] = with_retries(primary_lookup_full, ctx.primary, key, name)
            except CfgError as exc:
                raise seed_store_error(exc, ctx, source, key)
        res = cache[key]
        if res is None:
            ctx.primary_versions[path] = None
            return None
        ctx.primary_versions[path] = res[1]
        return res[0]
    if source == "secondary-store":
        key = ctx.secondary_key(ref)
        cache = ctx.lookup_cache.setdefault("secondary-store", {})
        if key not in cache:
            keys = secondary_keys_of(ctx)
            if len(keys) >= 2 and key in keys:
                prefetch_secondary(ctx, keys, cache)
            else:
                try:
                    cache[key] = with_retries(secondary_lookup, ctx.secondary, key, name)
                except CfgError as exc:
                    raise seed_store_error(exc, ctx, source, key)
        res = cache[key]
        if isinstance(res, _ItemError):
            raise seed_store_error(res.exc, ctx, source, key)
        return res
    if source == "arg":
        return ctx.cli.get(path)
    return None


def _build_tree(schema, values, prefix=(), prune=False):
    out = {}
    for name, node in schema.items():
        path = prefix + (name,)
        if is_param_decl(node):
            if values.get(path) is not None:
                out[name] = values[path]
        else:
            sub = _build_tree(node, values, path, prune)
            if prune and not sub:
                continue
            out[name] = sub
    return out


class PendingDefault(Value):
    """An interpolated default, not yet expanded."""
    __slots__ = ("parts", "declared")

    def __init__(self, decl, parts):
        declared = decl["default"]
        text = REDACTED_MASK if decl["type"] == "redacted" else declared
        Value.__init__(self, decl["type"], None, text, key=("pending", declared))
        self.parts = parts
        self.declared = declared


def interpolation_parts(decl):
    """Return template parts if decl has an interpolated default, else None."""
    if "default" not in decl:
        return None
    parts = parse_template(decl["default"])
    return parts if template_refs(parts) else None


def value_error(name, ptype, decl, source, exc, raw):
    if isinstance(exc, ParseError):
        return CfgError("parse error: parameter %s: source %s: type %s: %s"
                        % (json.dumps(name), source, ptype, exc),
                        "PARSE", path=name, source=source, type=ptype, value=str(raw))
    detail = ""
    more = {}
    if exc.constraint in ("min", "max"):
        detail = " (%s %s)" % (exc.constraint, decl[exc.constraint])
    if exc.element is not None:
        detail = " (element %s is not a choice)" % json.dumps(exc.element, ensure_ascii=False)
        more["element"] = exc.element
    return CfgError("constraint error: parameter %s: source %s: value %s "
                    "violates constraint %s%s"
                    % (json.dumps(name), source, json.dumps(exc.value.text),
                       exc.constraint, detail),
                    "CONSTRAINT", path=name, source=source,
                    constraint=exc.constraint, type=ptype, value=str(raw), **more)


def expand_pending(path, decls, by_name, current_of):
    """Expand the interpolated default of path; current_of(path) gives the
    (fully expanded) value of a referenced parameter. Returns a Value."""
    decl = decls[path]
    name = dotted(path)
    parts = parse_template(decl["default"])
    pieces = []
    for kind, text in parts:
        if kind == "lit":
            pieces.append(text)
            continue
        v = current_of(by_name[text])
        if v is None:
            raise CfgError("unresolved parameter %s: default references %s, which is "
                           "unresolved" % (json.dumps(name), json.dumps(text)),
                           "UNRESOLVED", paths=[name, text])
        pieces.append(v.text)
    raw = "".join(pieces)
    try:
        return checked_value(decl, raw)
    except (ParseError, ConstraintError) as exc:
        raise value_error(name, decl["type"], decl, "default", exc, raw)


def expand_defaults(params, layers, ctx):
    """Expand winning interpolated defaults in place (layers[path]["default"])."""
    decls = dict(params)
    by_name = dict((dotted(p), p) for p, _ in params)

    def value_of(path):
        decl = decls[path]
        v = effective(layers[path], ctx.order_for(decl))
        if isinstance(v, PendingDefault):
            ctx.derived.add(path)
            try:
                v = expand_pending(path, decls, by_name, value_of)
            except CfgError as exc:
                paths = exc.extra.get("paths") or []
                if (exc.code != "UNRESOLVED" or not paths or paths[0] != dotted(path)
                        or ctx.is_required(path, decl)):
                    raise
                # optional parameter referencing a left-out one: left out too
                v = None
            layers[path]["default"] = v
        return v

    for path, _ in params:
        value_of(path)


def resolve_layers(schema, ctx):
    """Return (params, layers): params is ordered list of (path, decl);
    layers maps path -> {source: parsed value or None}."""
    params = list(iter_params(schema))
    ctx.params = params
    layers = {}
    unresolved = []
    for path, decl in params:
        name = dotted(path)
        ptype = decl["type"]
        lay = {}
        for source in ctx.order_for(decl):
            if source not in decl:
                continue
            if source == "default":
                parts = interpolation_parts(decl)
                if parts is not None:
                    lay[source] = PendingDefault(decl, parts)
                    continue
            raw = lookup_source(source, decl[source], ctx, path)
            if raw is None:
                lay[source] = None
                continue
            try:
                lay[source] = checked_value(decl, raw)
            except (ParseError, ConstraintError) as exc:
                raise value_error(name, ptype, decl, source, exc, raw)
        layers[path] = lay
        if effective(lay, ctx.order_for(decl)) is None and ctx.is_required(path, decl):
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved),
                       "UNRESOLVED", paths=list(unresolved))
    expand_defaults(params, layers, ctx)
    return params, layers


def path_selects(sel, name):
    return name == sel or name.startswith(sel + ".")


def check_selection_paths(schema, opts):
    names = [dotted(p) for p, _ in iter_params(schema)]
    for flag in ("require", "optional", "explain-path"):
        for sel in opts[flag]:
            if not any(path_selects(sel, n) for n in names):
                raise CfgError("setup error: --%s path %s selects no parameter"
                               % (flag, json.dumps(sel)), "USAGE", flag="--" + flag, value=sel)


def effective_source(lay, order=RESOLUTION_ORDER):
    src = None
    for source in order:
        if lay.get(source) is not None:
            src = source
    return src


def deprecation_warnings(params, layers, ctx):
    for path, decl in params:
        if "deprecated" not in decl:
            continue
        src = effective_source(layers[path], ctx.order_for(decl))
        if src is None or src == "default":
            continue
        warn("parameter %s is deprecated (resolved from %s): %s"
             % (json.dumps(dotted(path)), src, decl["deprecated"]))
    sys.stderr.flush()


def effective(lay, order=RESOLUTION_ORDER):
    value = None
    for source in order:
        v = lay.get(source)
        if v is not None:
            value = v
    return value


def resolve(schema, cli, base_url=None, secondary_url=None, ctx=None):
    if ctx is None:
        ctx = Context(cli, base_url, secondary_url)
    params, layers = resolve_layers(schema, ctx)
    values = dict((p, effective(layers[p], ctx.order_for(d))) for p, d in params)
    return _build_tree(schema, values)


# --------------------------------------------------------------------------
# Watch mode
# --------------------------------------------------------------------------

def event_repr(ptype, value):
    if value is None:
        return ""
    return value.text


class Watcher(object):
    def __init__(self, schema, params, layers, ctx, poll_interval, prune=False):
        self.prune = prune
        self.schema = schema
        self.params = params
        self.decls = dict(params)
        self.layers = layers
        self.ctx = ctx
        self.poll_interval = poll_interval
        self.lock = threading.Lock()
        self.fatal = threading.Event()
        self.error = None
        # Currently reported value per path.
        self.current = {}
        # Seed-time layers (before any runtime update).
        self.seed_layers = dict((p, dict(lay)) for p, lay in layers.items())
        # path -> value of the last primary-store runtime update applied
        # (None for an applied deletion).
        self.primary_applied = {}
        # Paths whose secondary value is current.
        self.sec_current = set(p for p, lay in layers.items()
                               if p in self.decls
                               and self.seed_winner(p) == "secondary-store")
        # A losing seed-time secondary value does not take part in runtime
        # resolution: it only becomes current through a runtime observation.
        for p, lay in layers.items():
            if p not in self.sec_current and lay.get("secondary-store") is not None:
                lay["secondary-store"] = None

    def seed_winner(self, path):
        """Winning seed-time source of path under its effective priority."""
        lay = self.seed_layers[path]
        for source in reversed(self.ctx.order_for(self.decls[path])):
            if lay.get(source) is not None:
                return source
        return None

    def seed_base_source(self, path):
        """Highest seed-time source (secondary-store aside) providing a value."""
        decl = self.decls[path]
        lay = self.seed_layers[path]
        for source in reversed(self.ctx.order_for(decl)):
            if source == "secondary-store" or source not in decl:
                continue
            if source == "default" and interpolation_parts(decl) is not None:
                return source
            if lay.get(source) is not None:
                return source
        return None

    def expand_now(self, path):
        """Expand path's interpolated default from the present values; None
        if a referenced parameter is left out or the result is invalid."""
        decl = self.decls[path]
        by_name = dict((dotted(p), p) for p, _ in self.params)
        pieces = []
        for kind, text in parse_template(decl["default"]):
            if kind == "lit":
                pieces.append(text)
                continue
            v = self.current.get(by_name[text])
            if v is None:
                return None
            pieces.append(v.text)
        try:
            return checked_value(decl, "".join(pieces))
        except (ParseError, ConstraintError):
            return None

    def base_value(self, path):
        """Return (value or None, interpolated?) the parameter would hold
        without the secondary store."""
        decl = self.decls[path]
        if self.primary_applied.get(path) is not None:
            return self.primary_applied[path], False
        for source in reversed(self.ctx.order_for(decl)):
            if source == "secondary-store" or source not in decl:
                continue
            if source == "default" and interpolation_parts(decl) is not None:
                return self.expand_now(path), True
            if source == "primary-store" and path in self.primary_applied:
                continue  # deleted at runtime
            v = self.seed_layers[path].get(source)
            if v is not None:
                return v, False
        return None, False

    def emit(self, obj):
        sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def emit_event(self, path, previous, current):
        ptype = self.decls[path]["type"]
        self.emit({"path": dotted(path), "type": ptype,
                   "previous": event_repr(ptype, previous),
                   "current": event_repr(ptype, current)})

    def seed_output(self):
        values = {}
        for path, decl in self.params:
            v = effective(self.layers[path], self.ctx.order_for(decl))
            values[path] = v
            self.current[path] = v
            if v is not None:
                self.emit_event(path, None, v)
        sys.stdout.write(to_json(_build_tree(self.schema, values, prune=self.prune)) + "\n")
        sys.stdout.flush()

    def runtime_effective(self, path):
        """Effective runtime value; a pending interpolated default is expanded
        from the currently reported values (None if that fails)."""
        lay = self.layers[path]
        v = effective(lay, RUNTIME_ORDER)
        if isinstance(v, PendingDefault):
            by_name = dict((dotted(p), p) for p, _ in self.params)
            try:
                v = expand_pending(path, self.decls, by_name, self.current.get)
            except CfgError:
                return None
            lay["default"] = v
        return v

    def store_event(self, path, previous, current):
        """Write a runtime change event caused by path's own store key, then
        recompute the derived parameters depending on it (lock held)."""
        self.ctx.derived.discard(path)
        self.emit_event(path, previous, current)
        self.recompute_dependents(path)

    def recompute_dependents(self, tpath):
        derived = self.ctx.derived
        if not derived:
            return
        by_name = dict((dotted(p), p) for p, _ in self.params)
        refs = {}
        for path in derived:
            refs[path] = [by_name[r] for r in template_refs(parse_template(
                self.decls[path]["default"]))]
        deps = set()
        grown = True
        while grown:
            grown = False
            for path in derived:
                if path in deps:
                    continue
                if any(r == tpath or r in deps for r in refs[path]):
                    deps.add(path)
                    grown = True
        if not deps:
            return
        # topological order: a dependent after the dependents it references
        order = []
        seen = set()

        def visit(p):
            if p in seen:
                return
            seen.add(p)
            for r in refs[p]:
                if r in deps:
                    visit(r)
            order.append(p)

        for path, _ in self.params:
            if path in deps:
                visit(path)
        changed = {}
        for path in order:
            decl = self.decls[path]
            pieces = []
            missing = False
            for kind, text in parse_template(decl["default"]):
                if kind == "lit":
                    pieces.append(text)
                    continue
                v = self.current.get(by_name[text])
                if v is None:
                    missing = True
                    break
                pieces.append(v.text)
            if missing:
                old = self.current.get(path)
                if old is not None and not self.ctx.is_required(path, decl):
                    self.current[path] = None
                    self.layers[path]["default"] = None
                    changed[path] = old
                continue
            raw = "".join(pieces)
            try:
                new = checked_value(decl, raw)
            except (ParseError, ConstraintError) as exc:
                err = value_error(dotted(path), decl["type"], decl, "default", exc, raw)
                warn("parameter %s: derived value not recomputed: %s"
                     % (json.dumps(dotted(path)), err))
                sys.stderr.flush()
                continue
            old = self.current.get(path)
            self.current[path] = new
            self.layers[path]["default"] = new
            if event_repr(decl["type"], old) != event_repr(decl["type"], new):
                changed[path] = old
        for path, _ in self.params:
            if path in changed:
                self.emit_event(path, changed[path], self.current[path])

    def fail(self, exc):
        with self.lock:
            if self.error is None:
                self.error = exc
        self.fatal.set()

    # -- primary ---------------------------------------------------------
    def primary_loop(self, key_map):
        try:
            keys = list(key_map.keys())
            versions = {}
            for paths in key_map.values():
                for p in paths:
                    versions[p] = self.ctx.primary_versions.get(p)
                    if ("secondary-store" in self.decls[p]
                            and self.seed_base_source(p) != "primary-store"):
                        versions[p] = None
            cursor = 0
            while not self.fatal.is_set():
                cursor, events = primary_watch(self.ctx.primary, cursor, keys)
                for key, value, version in events:
                    for path in key_map.get(key, ()):
                        self.apply_primary(path, value, version, versions)
        except CfgError as exc:
            self.fail(exc)
        except Exception as exc:  # pragma: no cover - defensive
            self.fail(CfgError("primary-store error: watch: %s" % exc, "STORE",
                               source="primary-store"))

    def apply_primary(self, path, value, version, versions):
        last = versions.get(path)
        if last is not None and version <= last:
            return
        has_secondary = "secondary-store" in self.decls[path]
        if not has_secondary:
            versions[path] = version
        if value is None:
            parsed = None
        else:
            try:
                parsed = checked_value(self.decls[path], value)
            except (ParseError, ConstraintError):
                return
        if has_secondary:
            versions[path] = version
        with self.lock:
            lay = self.layers[path]
            before = self.current.get(path)
            self.primary_applied[path] = parsed
            lay["primary-store"] = parsed
            if path in self.sec_current:
                # applied to the base value only: no event
                return
            after = self.runtime_effective(path)
            if after is None:
                # nothing left to fall back to; keep previous value
                lay["primary-store"] = None
                return
            self.current[path] = after
            if before != after:
                self.store_event(path, before, after)

    # -- secondary -------------------------------------------------------
    def secondary_loop(self, key_map):
        try:
            keys = list(key_map.keys())
            # Last successfully observed value per parameter, from seed time.
            last = {}
            for key, paths in key_map.items():
                for path in paths:
                    seeded = self.layers[path].get("secondary-store")
                    if seeded is not None and path in self.sec_current:
                        last[path] = seeded
            while not self.fatal.is_set():
                items = self.secondary_read_cycle(keys, key_map)
                for key, status, value in items:
                    if status == "missing":
                        for path in key_map[key]:
                            self.apply_missing(path, last)
                        continue
                    if status != "ok":
                        continue
                    for path in key_map[key]:
                        self.apply_secondary(path, value, last)
                if self.fatal.wait(self.poll_interval):
                    break
        except CfgError as exc:
            self.fail(exc)
        except Exception as exc:  # pragma: no cover - defensive
            self.fail(CfgError("secondary-store error: poll: %s" % exc, "STORE",
                               source="secondary-store"))

    def apply_secondary(self, path, value, last):
        try:
            parsed = checked_value(self.decls[path], value)
        except (ParseError, ConstraintError):
            return
        with self.lock:
            self.layers[path]["secondary-store"] = parsed
            ptype = self.decls[path]["type"]
            if path in self.sec_current:
                cur = self.runtime_effective(path)
                if cur is not None:
                    self.current[path] = cur
                prev = last.get(path)
                last[path] = parsed
                if prev is None or prev != parsed:
                    self.store_event(path, prev, parsed)
                return
            # secondary value (re)becomes current
            present = self.current.get(path)
            self.sec_current.add(path)
            last[path] = parsed
            self.ctx.derived.discard(path)
            cur = self.runtime_effective(path)
            self.current[path] = cur if cur is not None else parsed
            if event_repr(ptype, present) != event_repr(ptype, parsed):
                self.store_event(path, present, parsed)

    def apply_missing(self, path, last):
        """The secondary key of path was reported missing."""
        with self.lock:
            if path not in self.sec_current:
                return
            self.sec_current.discard(path)
            last.pop(path, None)
            self.layers[path]["secondary-store"] = None
            decl = self.decls[path]
            ptype = decl["type"]
            present = self.current.get(path)
            base, interpolated = self.base_value(path)
            if interpolated:
                self.ctx.derived.add(path)
            if base is None:
                if self.ctx.is_required(path, decl):
                    warn("parameter %s: secondary-store key deleted and no other "
                         "value available; keeping its present value"
                         % json.dumps(dotted(path)))
                    sys.stderr.flush()
                    return
                if interpolated:
                    self.layers[path]["default"] = None
                self.current[path] = None
                if present is not None:
                    self.emit_event(path, present, None)
                    self.recompute_dependents(path)
                return
            if interpolated:
                self.layers[path]["default"] = base
            self.current[path] = base
            if event_repr(ptype, present) != event_repr(ptype, base):
                self.emit_event(path, present, base)
                self.recompute_dependents(path)

    def secondary_read_cycle(self, keys, key_map):
        """Read all monitored keys; per-key operational failures yield status 'error'."""
        out = []
        for chunk in chunks(keys):
            out.extend(self.secondary_read_chunk(chunk, key_map))
        return out

    def secondary_read_chunk(self, keys, key_map):
        try:
            return secondary_batch_read(self.ctx.secondary, keys)
        except (TransportError, StatusError) as exc:
            batch_exc = exc
        # Batch read failed operationally: fall back to individual reads so a
        # failure for one key does not block the others.
        items = []
        all_unreachable = isinstance(batch_exc, TransportError)
        for key in keys:
            try:
                value = secondary_lookup(self.ctx.secondary, key, dotted(key_map[key][0]))
            except TransportError:
                items.append((key, "error", None))
                continue
            except CfgError:
                all_unreachable = False
                items.append((key, "error", None))
                continue
            all_unreachable = False
            items.append((key, "missing", None) if value is None else (key, "ok", value))
        if all_unreachable:
            raise batch_exc
        return items

    def run(self):
        primary_keys = {}
        secondary_keys = {}
        for path, decl in self.params:
            if "primary-store" in decl and self.ctx.primary is not None:
                primary_keys.setdefault(
                    self.ctx.primary_key(decl["primary-store"]), []).append(path)
            if "secondary-store" in decl and self.ctx.secondary is not None:
                secondary_keys.setdefault(
                    self.ctx.secondary_key(decl["secondary-store"]), []).append(path)
        self.seed_output()
        threads = []
        if primary_keys:
            threads.append(threading.Thread(target=self.primary_loop, args=(primary_keys,)))
        if secondary_keys:
            threads.append(threading.Thread(target=self.secondary_loop, args=(secondary_keys,)))
        if not threads:
            return 0
        for t in threads:
            t.daemon = True
            t.start()
        try:
            while not self.fatal.wait(0.5):
                if not any(t.is_alive() for t in threads):
                    return 0
        except KeyboardInterrupt:
            return 130
        err = self.error
        if not isinstance(err, CfgError):  # pragma: no cover - defensive
            err = CfgError(str(err))
        return report_error(err)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

USAGE = ("usage: python cfgpipe.py [--primary-store <base-url>] [--secondary-store <base-url>]\n"
         "                         [--secondary-store-poll-interval <duration>] [--watch]\n"
         "                         [--primary-store-prefix <path>]\n"
         "                         [--secondary-store-key-prefix <prefix>]\n"
         "                         [--secondary-store-key-separator <separator>]\n"
         "                         [--format json|env|flat] [--output <path>] [--env-export]\n"
         "                         [--priority <order> | --legacy-priority] [--print-priority]\n"
         "                         [--allow-unresolved] [--strict-args] [--optional <path>]... [--require <path>]...\n"
         "                         [--env-prefix <prefix>] [--env-file <path>]... [--env <NAME=value>]...\n"
         "                         [--ignore-environment] [--env-fallback]\n"
         "                         [--float-precision <n>] [--error-format text|json] [--prune-empty-groups] [--legacy-lists] [--check] [--explain [--explain-path <path>]...]\n"
         "                         <schema-file> [arg-candidates...]\n")

_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
              "s": 1.0, "m": 60.0, "h": 3600.0}
_DUR_PART = re.compile(r"([0-9]*\.?[0-9]+|[0-9]+\.)(ns|us|µs|μs|ms|s|m|h)")


def parse_duration(text):
    """Parse a duration like '2s', '500ms', '1m30s', '1.5s' or a bare number of seconds.
    Returns seconds as float."""
    s = text.strip()
    if not s:
        raise CfgError("usage error: invalid duration %s" % json.dumps(text))
    sign = 1.0
    if s[0] in "+-":
        if s[0] == "-":
            sign = -1.0
        s = s[1:]
    if re.match(r"^[0-9]*\.?[0-9]+$", s):
        return sign * float(s)
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_PART.match(s, pos)
        if not m:
            raise CfgError("usage error: invalid duration %s" % json.dumps(text))
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos == 0:
        raise CfgError("usage error: invalid duration %s" % json.dumps(text))
    return sign * total


_VALUE_FLAGS = ("env-prefix", "primary-store", "secondary-store", "secondary-store-poll-interval",
                "primary-store-prefix", "secondary-store-key-prefix",
                "secondary-store-key-separator", "format", "output", "priority",
                "error-format", "float-precision")
FORMATS = ("json", "env", "flat")


def parse_global_flags(argv):
    """Consume leading global flags. Returns (options, remaining argv, error).

    error is the first command-line error found (or None); scanning goes on so
    that --error-format applies wherever it stands."""
    error = None
    opts = {"primary-store": None, "secondary-store": None,
            "secondary-store-poll-interval": None, "watch": False,
            "primary-store-prefix": None, "secondary-store-key-prefix": None,
            "secondary-store-key-separator": None, "format": None, "output": None,
            "env-export": False, "priority": None, "legacy-priority": False,
            "print-priority": False, "allow-unresolved": False,
            "prune-empty-groups": False, "strict-args": False, "optional": [], "require": [],
            "explain": False, "explain-path": [], "error-format": None,
            "error-format-missing": False, "float-precision": None,
            "migrate-schema": False, "env-prefix": None, "env-file": [], "env": [],
            "ignore-environment": False, "env-fallback": False,
            "legacy-lists": False, "check": False,
            "store-timeout": None, "store-retries": None}
    i = 0
    while i < len(argv) and argv[i].startswith("--"):
        tok = argv[i]
        if tok == "--watch":
            opts["watch"] = True
            i += 1
            continue
        if tok in ("--optional", "--require", "--explain-path"):
            if i + 1 >= len(argv) or i + 2 >= len(argv) or argv[i + 1].startswith("--"):
                # no value, or the only remaining token is the schema file
                opts["missing-value"] = tok
                i += 1
                continue
            opts[tok[2:]].append(argv[i + 1])
            i += 2
            continue
        if tok in ("--store-timeout", "--store-retries"):
            if i + 2 >= len(argv) or argv[i + 1].startswith("--"):
                # no value, or the only remaining token is the schema file
                if error is None:
                    error = CfgError("usage error: %s requires a value" % tok, "USAGE",
                                     flag=tok)
                i += 1
                continue
            opts[tok[2:]] = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--store-timeout=") or tok.startswith("--store-retries="):
            flag, val = tok[2:].split("=", 1)
            opts[flag] = val
            i += 1
            continue
        if tok in ("--env-file", "--env", "--env-prefix"):
            if i + 2 >= len(argv):
                # no value, or the only remaining token is the schema file
                if error is None:
                    error = CfgError("usage error: %s requires a value" % tok, "USAGE",
                                     flag=tok)
                i += 1
                continue
            if tok == "--env-prefix":
                opts["env-prefix"] = argv[i + 1]
            else:
                opts[tok[2:]].append(argv[i + 1])
            i += 2
            continue
        if tok.startswith("--env-file=") or tok.startswith("--env="):
            flag, val = tok[2:].split("=", 1)
            opts[flag].append(val)
            i += 1
            continue
        if (tok.startswith("--optional=") or tok.startswith("--require=")
                or tok.startswith("--explain-path=")):
            flag, val = tok[2:].split("=", 1)
            opts[flag].append(val)
            i += 1
            continue
        if tok in ("--env-export", "--legacy-priority", "--print-priority",
                   "--allow-unresolved", "--prune-empty-groups", "--explain",
                   "--strict-args", "--migrate-schema", "--ignore-environment",
                   "--env-fallback", "--legacy-lists", "--check"):
            opts[tok[2:]] = True
            i += 1
            continue
        matched = False
        for flag in _VALUE_FLAGS:
            if tok == "--" + flag:
                if i + 1 >= len(argv):
                    if flag == "error-format":
                        opts["error-format-missing"] = True
                    elif error is None:
                        error = CfgError("usage error: --%s requires a value" % flag,
                                         "USAGE", flag="--" + flag)
                    i += 1
                    matched = True
                    break
                if flag == "error-format":
                    opts["error-format-missing"] = False
                opts[flag] = argv[i + 1]
                i += 2
                matched = True
                break
            if tok.startswith("--" + flag + "="):
                opts[flag] = tok[len(flag) + 3:]
                if flag == "error-format":
                    opts["error-format-missing"] = False
                i += 1
                matched = True
                break
        if not matched:
            if error is None:
                error = CfgError("usage error: unknown global flag %s" % tok, "USAGE",
                                 flag=tok)
            i += 1
    return opts, argv[i:], error


_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EXPORT_RE = re.compile(r"export[ \t]+")


def parse_env_assignments(tokens):
    out = {}
    for tok in tokens:
        name, eq, value = tok.partition("=")
        if not eq or not _ENV_NAME_RE.fullmatch(name):
            raise CfgError("usage error: invalid --env assignment %s (expected NAME=value)"
                           % json.dumps(tok, ensure_ascii=False), "USAGE",
                           flag="--env", value=tok)
        out[name] = value
    return out


def read_env_file(path):
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        raise CfgError("setup error: cannot read --env-file %s: %s" % (path, reason),
                       "USAGE", flag="--env-file", value=path)
    out = {}
    for num, line in enumerate(text.split("\n"), 1):
        line = line.strip(" \t\r")
        if not line or line.startswith("#"):
            continue
        m = _EXPORT_RE.match(line)
        if m:
            line = line[m.end():]
        name, eq, value = line.partition("=")
        if not eq or not _ENV_NAME_RE.fullmatch(name):
            raise CfgError("setup error: invalid line in --env-file %s at line %d "
                           "(expected NAME=value)" % (path, num), "USAGE",
                           flag="--env-file", value=path, line=num)
        value = value.strip(" \t")
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        out[name] = value
    return out


def check_watch_setup(schema, opts):
    if not (opts["watch"] and opts["secondary-store"] is not None):
        return None
    raw = opts["secondary-store-poll-interval"]
    flag = "--secondary-store-poll-interval"
    try:
        interval = DEFAULT_POLL_INTERVAL if raw is None else parse_duration(raw)
    except CfgError as exc:
        raise CfgError("usage error: invalid %s %s" % (flag, json.dumps(raw)), "USAGE",
                       flag=flag, value=raw)
    if not interval > 0:
        raise CfgError("setup error: --secondary-store-poll-interval must be strictly positive "
                       "(got %s)" % json.dumps(raw), "USAGE", flag=flag, value=raw)
    if not any("secondary-store" in decl for _, decl in iter_params(schema)):
        raise CfgError("setup error: --watch with --secondary-store requires at least one "
                       "declared secondary-store key")
    return interval


def check_prefix_setup(schema, opts):
    prefix = opts["secondary-store-key-prefix"]
    sep = opts["secondary-store-key-separator"]
    if prefix is not None and sep is None:
        raise CfgError("setup error: --secondary-store-key-prefix requires "
                       "--secondary-store-key-separator", "USAGE",
                       flag="--secondary-store-key-prefix")


_ENV_KEY_RE = re.compile(r"[^A-Za-z0-9_]")


def env_key(path):
    name = dotted(path)
    return "".join(c.upper() if "a" <= c <= "z" else c for c in _ENV_KEY_RE.sub("_", name))


def check_output_setup(opts):
    fmt = opts["format"]
    if fmt is None:
        fmt = "json"
    if fmt not in FORMATS:
        raise CfgError("setup error: unsupported --format %s (expected one of %s)"
                       % (json.dumps(fmt), ", ".join(FORMATS)), "USAGE",
                       flag="--format", value=fmt)
    if opts["env-export"] and fmt != "env":
        raise CfgError("setup error: --env-export requires --format env (got %s)"
                       % json.dumps(fmt), "USAGE", flag="--env-export")
    out = opts["output"]
    if opts["watch"]:
        if fmt != "json":
            raise CfgError("setup error: --watch does not support --format %s" % fmt)
        if out is not None:
            raise CfgError("setup error: --watch does not support --output")
    if out is not None:
        if out == "":
            raise CfgError("setup error: --output requires a non-empty path", "USAGE",
                           flag="--output", value=out)
        parent = os.path.dirname(os.path.abspath(out))
        if not os.path.isdir(parent):
            raise CfgError("setup error: --output directory does not exist: %s" % parent,
                           "USAGE", flag="--output", value=out)
        if os.path.isdir(out):
            raise CfgError("setup error: --output path is a directory: %s" % out, "USAGE",
                           flag="--output", value=out)
    return fmt


def check_env_keys(schema):
    seen = {}
    for path, _ in iter_params(schema):
        seen.setdefault(env_key(path), []).append(dotted(path))
    for key, names in seen.items():
        if len(names) > 1:
            raise CfgError("schema error: env key %s produced by parameters %s"
                           % (key, ", ".join(json.dumps(n) for n in names)),
                           "SCHEMA", paths=names[:2])


def _compact(obj):
    if isinstance(obj, Value):
        return _compact(obj.native)
    if isinstance(obj, RawJSON):
        return obj.text
    if isinstance(obj, dict):
        return "{" + ",".join("%s:%s" % (json.dumps(k), _compact(v))
                              for k, v in obj.items()) + "}"
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(_compact(v) for v in obj) + "]"
    return json.dumps(obj)


def render(fmt, schema, values, export=False, prune=False):
    if fmt == "json":
        return to_json(_build_tree(schema, values, prune=prune)) + "\n"
    params = [(p, d) for p, d in iter_params(schema) if values.get(p) is not None]
    if fmt == "flat":
        return "{" + ",".join("%s:%s" % (json.dumps(dotted(p)), _compact(values[p]))
                              for p, _ in params) + "}\n"
    lines = sorted((env_key(p), values[p].text) for p, _ in params)
    prefix = "export " if export else ""
    return "".join("%s%s=%s\n" % (prefix, k, v) for k, v in lines)


def check_explain_setup(opts):
    if opts["explain-path"] and not opts["explain"]:
        raise CfgError("setup error: --explain-path requires --explain", "USAGE",
                       flag="--explain-path")
    if not opts["explain"]:
        return
    if opts["watch"]:
        raise CfgError("setup error: --explain does not support --watch")
    if opts["print-priority"]:
        raise CfgError("setup error: --explain does not support --print-priority")
    if opts["format"] is not None and opts["format"] != "json":
        raise CfgError("setup error: --explain does not support --format %s"
                       % json.dumps(opts["format"]))


def explain_report(params, layers, ctx, selectors):
    out = {}
    for path, decl in params:
        name = dotted(path)
        if selectors and not any(path_selects(s, name) for s in selectors):
            continue
        lay = layers[path]
        consulted = [s for s in ctx.order_for(decl) if s in decl]
        provided = [s for s in consulted if lay.get(s) is not None]
        winner = provided[-1] if provided else None
        keys = {}
        if "primary-store" in decl:
            keys["primary-store"] = ctx.primary_key(decl["primary-store"])
        if "secondary-store" in decl:
            keys["secondary-store"] = ctx.secondary_key(decl["secondary-store"])
        out[name] = {
            "type": decl["type"],
            "source": winner,
            "value": lay[winner].text if winner else None,
            "consulted": consulted,
            "provided": provided,
            "values": dict((s, lay[s].text) for s in provided),
            "keys": keys,
        }
    return json.dumps(out, separators=(",", ":")) + "\n"


def check_priority_setup(opts):
    """Return the global order selected by the flags."""
    raw = opts["priority"]
    if opts["print-priority"]:
        if opts["watch"]:
            raise CfgError("setup error: --print-priority does not support --watch")
        if opts["output"] is not None:
            raise CfgError("setup error: --print-priority does not support --output")
        if opts["format"] is not None and opts["format"] != "json":
            raise CfgError("setup error: --print-priority does not support --format %s"
                           % json.dumps(opts["format"]))
    if raw is not None and opts["legacy-priority"]:
        raise CfgError("setup error: --priority and --legacy-priority are mutually exclusive")
    if opts["legacy-priority"]:
        return LEGACY_ORDER
    if raw is None:
        return RESOLUTION_ORDER
    names = raw.split(",")
    problem = order_problem(names)
    if problem:
        raise CfgError("setup error: invalid --priority %s: %s" % (json.dumps(raw), problem),
                       "USAGE", flag="--priority", value=raw)
    return tuple(names)


_STORE_TIMEOUT_RE = re.compile(r"(?:([0-9]+)h)?(?:([0-9]+)m)?(?:([0-9]+)s)?")


def parse_store_timeout(text):
    """Seconds for a --store-timeout value, or None when invalid."""
    m = _STORE_TIMEOUT_RE.fullmatch(text)
    if not text or not m:
        return None
    h, mi, se = (int(g) if g else 0 for g in m.groups())
    total = h * 3600 + mi * 60 + se
    return float(total) if total > 0 else None


def main(argv):
    global ERROR_FORMAT
    ERROR_FORMAT = "text"
    opts, rest, cl_error = parse_global_flags(argv)
    if opts["error-format-missing"]:
        return report_error(CfgError("usage error: --error-format requires a value "
                                     "(text or json)", "USAGE", flag="--error-format"),
                            usage_text=True)
    ef = opts["error-format"]
    if ef is not None and ef not in ("text", "json"):
        return report_error(CfgError("usage error: invalid --error-format value %s "
                                     "(expected text or json)" % ef, "USAGE",
                                     flag="--error-format", value=ef), usage_text=True)
    ERROR_FORMAT = ef or "text"
    if cl_error is not None:
        return report_error(cl_error, usage_text=True)
    try:
        env_assignments = parse_env_assignments(opts["env"])
    except CfgError as exc:
        return report_error(exc)
    if opts.get("missing-value"):
        return report_error(CfgError("usage error: %s requires a value"
                                     % opts["missing-value"], "USAGE",
                                     flag=opts["missing-value"]))
    global FLOAT_PRECISION, LEGACY_LISTS
    FLOAT_PRECISION = None
    LEGACY_LISTS = bool(opts["legacy-lists"])
    fp = opts["float-precision"]
    if fp is not None:
        if not re.fullmatch(r"[0-9]+", fp) or not 1 <= int(fp) <= 15:
            return report_error(CfgError("usage error: invalid --float-precision value %s "
                                         "(expected an integer from 1 to 15)"
                                         % json.dumps(fp), "USAGE",
                                         flag="--float-precision", value=fp))
        FLOAT_PRECISION = int(fp)
    global STORE_TIMEOUT, STORE_RETRIES
    STORE_TIMEOUT, STORE_RETRIES = 5.0, 0
    st = opts["store-timeout"]
    if st is not None:
        secs = parse_store_timeout(st)
        if secs is None:
            return report_error(CfgError("usage error: invalid --store-timeout value %s "
                                         "(expected a strictly positive duration such as 5s)"
                                         % json.dumps(st), "USAGE",
                                         flag="--store-timeout", value=st))
        STORE_TIMEOUT = secs
    sr = opts["store-retries"]
    if sr is not None:
        if not re.fullmatch(r"[0-9]+", sr):
            return report_error(CfgError("usage error: invalid --store-retries value %s "
                                         "(expected a non-negative integer)"
                                         % json.dumps(sr), "USAGE",
                                         flag="--store-retries", value=sr))
        STORE_RETRIES = int(sr)
    if len(rest) < 1:
        return report_error(CfgError("usage error: missing schema argument"),
                            usage_text=True)
    base_url = opts["primary-store"]
    secondary_url = opts["secondary-store"]
    try:
        if opts.get("missing-value"):
            raise CfgError("setup error: %s requires a value" % opts["missing-value"])
        if opts["check"]:
            if (opts["watch"] or opts["output"] is not None or opts["print-priority"]
                    or opts["explain"] or opts["migrate-schema"]
                    or opts["format"] not in (None, "json")):
                raise CfgError("setup error: --check does not support --watch, --output, "
                               "--print-priority, --explain, --migrate-schema or a --format "
                               "other than json", "USAGE")
            check_explain_setup(opts)
            check_priority_setup(opts)
            check_output_setup(opts)
            text, status = check_schema(load_schema(rest[0], validate=False))
            sys.stdout.write(text)
            return status
        if opts["migrate-schema"]:
            if (opts["watch"] or opts["output"] is not None or opts["print-priority"]
                    or opts["explain"] or opts["format"] not in (None, "json")):
                raise CfgError("setup error: --migrate-schema does not support --watch, "
                               "--output, --print-priority, --explain or a --format other "
                               "than json")
        check_explain_setup(opts)
        order = check_priority_setup(opts)
        fmt = check_output_setup(opts)
        schema = load_schema(rest[0])
        check_selection_paths(schema, opts)
        if opts["migrate-schema"]:
            sys.stdout.write(migrate_schema(schema))
            return 0
        if opts["print-priority"]:
            ctx = Context({}, order=order)
            out = dict((dotted(p), list(ctx.order_for(d))) for p, d in iter_params(schema))
            text = json.dumps(out, separators=(",", ":")) + "\n"
            sys.stdout.write(text)
            return 0
        env_files = [read_env_file(p) for p in opts["env-file"]]
        if fmt == "env":
            check_env_keys(schema)
        check_store_config(schema, base_url, "primary-store")
        check_store_config(schema, secondary_url, "secondary-store")
        check_prefix_setup(schema, opts)
        interval = check_watch_setup(schema, opts)
        cli = parse_cli_args(rest[1:], schema, opts["strict-args"])
        ctx = Context(cli, base_url, secondary_url, opts["primary-store-prefix"],
                      opts["secondary-store-key-prefix"], opts["secondary-store-key-separator"],
                      order=order)
        ctx.env_prefix = opts["env-prefix"] or ""
        ctx.env_fallback = opts["env-fallback"]
        ctx.ignore_environment = opts["ignore-environment"]
        ctx.env_assignments = env_assignments
        ctx.env_files = env_files
        ctx.allow_unresolved = opts["allow-unresolved"]
        ctx.optional_paths = opts["optional"]
        ctx.require_paths = opts["require"]
        if not opts["watch"]:
            params, layers = resolve_layers(schema, ctx)
            values = dict((p, effective(layers[p], ctx.order_for(d))) for p, d in params)
            if opts["explain"]:
                text = explain_report(params, layers, ctx, opts["explain-path"])
            else:
                text = render(fmt, schema, values, opts["env-export"],
                              opts["prune-empty-groups"])
        else:
            params, layers = resolve_layers(schema, ctx)
        deprecation_warnings(params, layers, ctx)
    except CfgError as exc:
        return report_error(exc)
    if not opts["watch"]:
        if opts["output"] is None:
            sys.stdout.write(text)
            return 0
        try:
            with open(opts["output"], "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        except OSError as exc:
            return report_error(CfgError("output error: cannot write %s: %s"
                                         % (opts["output"], exc.strerror or exc), "USAGE",
                                         flag="--output", value=opts["output"]))
        return 0
    watcher = Watcher(schema, params, layers, ctx, interval or DEFAULT_POLL_INTERVAL,
                      prune=opts["prune-empty-groups"])
    return watcher.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
