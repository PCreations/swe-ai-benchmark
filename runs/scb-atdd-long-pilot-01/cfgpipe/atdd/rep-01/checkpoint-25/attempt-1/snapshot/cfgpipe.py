"""cfgpipe - command-line configuration resolver."""
import decimal
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean", "port", "duration", "pattern",
         "map", "list", "redacted", "size", "url", "hostport")
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Consultation order: lowest priority first. Every source that provides a
# value is parsed; a later valid value overrides an earlier one, and the
# first parse failure halts resolution.
PRIORITY = ("default", "file", "env", "primary-store", "secondary-store", "arg")
LEGACY_PRIORITY = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Store request settings (--store-timeout, --store-retries).
STORE_TIMEOUT = [5.0]
STORE_RETRIES = [0]
BATCH_CHUNK = 100
DEFAULT_POLL_INTERVAL = 1.0
USAGE = (
    "usage: python cfgpipe.py [--primary-store <base-url>] "
    "[--secondary-store <base-url>] [--secondary-store-poll-interval <duration>] "
    "[--primary-store-prefix <path>] [--secondary-store-key-prefix <prefix> "
    "--secondary-store-key-separator <separator>] "
    "[--format json|env|flat] [--env-export] [--output <path>] "
    "[--priority <order> | --legacy-priority] [--print-priority] "
    "[--error-format text|json] [--float-precision <n>] [--allow-unresolved] [--optional <path>]... [--require <path>]... "
    "[--prune-empty-groups] [--strict-args] [--migrate-schema] [--check] [--explain [--explain-path <path>]...] [--env-prefix <prefix>] [--env-file <path>]... [--env <NAME=value>]... [--ignore-environment] [--env-fallback] [--legacy-lists] [--store-timeout <duration>] [--store-retries <n>] [--watch] <schema-file> [arg-candidates...]"
)

_INT_RE = re.compile(r"[+-]?[0-9]+(?:_[0-9]+)*\Z")
_FLOAT_RE = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}
_PRECISION_RE = re.compile(r"[0-9]+\Z")
# Global --float-precision (None: shortest representation).
FLOAT_PRECISION = [None]


EXIT_CODES = {"USAGE": 2, "SCHEMA": 3, "UNRESOLVED": 4, "PARSE": 4,
              "CONSTRAINT": 4, "STORE": 5}


class CfgError(Exception):
    """An error with a class (code) and optional structured members."""

    def __init__(self, message, code="USAGE", **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


def as_code(exc, code, **extra):
    """Return a copy of exc reclassified as code."""
    merged = dict(getattr(exc, "extra", {}))
    merged.update(extra)
    return CfgError(str(exc), code, **merged)


class ParseError(Exception):
    pass


# ------------------------------------------------------------------ types

def parse_string(raw):
    return raw


def parse_integer(raw):
    if not _INT_RE.match(raw):
        raise ParseError(f"invalid integer {raw!r}")
    return int(raw.replace("_", ""))


class FixedFloat(float):
    """A float rounded to a fixed number of decimals; carries its text."""

    def __new__(cls, text):
        obj = super().__new__(cls, float(text))
        obj.text = text
        return obj


def round_float(value, places):
    q = decimal.Decimal(value).quantize(
        decimal.Decimal(1).scaleb(-places), rounding=decimal.ROUND_HALF_EVEN,
        context=decimal.Context(prec=400))
    text = format(q, "f")
    if text.startswith("-") and q == 0:
        text = text[1:]
    return FixedFloat(text)


def float_text(value):
    """Shortest positional text that reads back as the same double."""
    text = getattr(value, "text", None)
    if text is not None:
        return text
    if value == 0:
        return "0.0"
    text = format(decimal.Decimal(repr(float(value))), "f")
    if "." not in text:
        text += ".0"
    return text


def parse_float(raw, places=None):
    if not _FLOAT_RE.match(raw):
        raise ParseError(f"invalid float {raw!r}")
    value = float(raw)
    if math.isinf(value):
        raise ParseError(f"invalid float {raw!r} (out of range)")
    if places is not None:
        return round_float(value, places)
    return value


def float_places(decl):
    if "precision" in decl:
        return decl["precision"]
    return FLOAT_PRECISION[0]


def parser_for(ptype, decl):
    if ptype == "float":
        places = float_places(decl)
        return lambda raw: parse_float(raw, places)
    return PARSERS[ptype]


def parse_boolean(raw):
    low = raw.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    raise ParseError(f"invalid boolean {raw!r}")


_PORT_RE = re.compile(r"[0-9]+\Z")


def parse_port(raw):
    if not _PORT_RE.match(raw):
        raise ParseError(f"invalid port {raw!r}: expected a base-10 integer")
    value = int(raw)
    if value > 65535:
        raise ParseError(f"invalid port {raw!r}: out of range 0-65535")
    return str(value)


_DUR_FULL_RE = re.compile(r"(?:[0-9]+[hms])+\Z")
_DUR_PART_RE = re.compile(r"([0-9]+)([hms])")
_DUR_MULT = {"h": 3600, "m": 60, "s": 1}


def parse_duration_value(raw):
    """Duration type: integer-unit pairs (h, m, s); value in seconds."""
    if not _DUR_FULL_RE.match(raw):
        raise ParseError(f"invalid duration {raw!r}: expected integer-unit "
                         "pairs with units h, m, s (e.g. 1m30s)")
    return sum(int(n) * _DUR_MULT[u] for n, u in _DUR_PART_RE.findall(raw))


def format_duration(seconds):
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    out = ""
    if h:
        out += f"{h}h"
    if m:
        out += f"{m}m"
    if s:
        out += f"{s}s"
    return out or "0s"


def parse_pattern(raw):
    try:
        re.compile(raw)
    except (re.error, OverflowError, RecursionError) as exc:
        raise ParseError(f"invalid pattern '{raw}': {exc}")
    return raw


# Global switch set by --legacy-lists: list/map parsing of checkpoint 5.
LEGACY_LISTS = [False]
_WS = " \t\r\n"


class ArgOccurrences(str):
    """The `arg` occurrences of a list/map parameter, joined with ','
    (the string value), keeping the individual occurrences."""

    def __new__(cls, parts):
        obj = super().__new__(cls, ",".join(parts))
        obj.parts = list(parts)
        return obj


def _json_document(raw, kind):
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ParseError(f"invalid JSON {kind} {raw!r}: {exc}")


def _parse_map_one(raw):
    if raw.lstrip(_WS).startswith("{"):
        try:
            doc = json.loads(raw, object_pairs_hook=lambda pairs: pairs)
        except ValueError as exc:
            raise ParseError(f"invalid JSON map {raw!r}: {exc}")
        if not isinstance(doc, list):
            raise ParseError(f"invalid JSON map {raw!r}: not an object")
        result = {}
        for key, value in doc:
            if not isinstance(value, str):
                raise ParseError(f"invalid JSON map {raw!r}: value of "
                                 f"{key!r} is not a string")
            if key == "":
                raise ParseError(f"invalid JSON map {raw!r}: empty key")
            result[key] = value
        return result
    result = {}
    for segment in raw.split(","):
        if segment.strip(_WS) == "":
            continue
        key, sep, value = segment.partition(":")
        key = key.strip(_WS)
        if not sep or key == "":
            raise ParseError(f"invalid map entry {segment!r} in {raw!r}: "
                             "expected key:value")
        result[key] = value.strip(_WS)
    return result


def _parse_list_one(raw):
    if raw.lstrip(_WS).startswith("["):
        doc = _json_document(raw, "list")
        if not isinstance(doc, list) or not all(isinstance(x, str) for x in doc):
            raise ParseError(f"invalid JSON list {raw!r}: expected an array "
                             "of strings")
        return doc
    return [seg for seg in (s.strip(_WS) for s in raw.split(",")) if seg]


def parse_map(raw):
    if LEGACY_LISTS[0]:
        result = {}
        if raw == "":
            return result
        for segment in raw.split(","):
            key, sep, value = segment.partition(":")
            if not sep:
                raise ParseError(f"invalid map entry {segment!r} in {raw!r}: "
                                 "expected key:value")
            result[key] = value
        return result
    if isinstance(raw, ArgOccurrences):
        result = {}
        for part in raw.parts:
            result.update(_parse_map_one(part))
        return result
    return _parse_map_one(raw)


def parse_list(raw):
    if LEGACY_LISTS[0]:
        return [] if raw == "" else raw.split(",")
    if isinstance(raw, ArgOccurrences):
        result = []
        for part in raw.parts:
            result.extend(_parse_list_one(part))
        return result
    return _parse_list_one(raw)


_SIZE_RE = re.compile(r"([0-9]+)(?:\.([0-9]+))?(B|KB|KiB|MB|MiB|GB|GiB)?\Z")
_SIZE_UNITS = {None: 1, "B": 1, "KB": 1000, "KiB": 1024, "MB": 1000 ** 2,
               "MiB": 1024 ** 2, "GB": 1000 ** 3, "GiB": 1024 ** 3}


def parse_size(raw):
    """Size type: <digits>[.<digits>][<unit>]; value is a whole byte count."""
    m = _SIZE_RE.match(raw)
    if not m:
        raise ParseError(f"invalid size {raw!r}: expected <digits>[.<digits>]"
                         "[B|KB|KiB|MB|MiB|GB|GiB]")
    whole, frac, unit = m.groups()
    frac = frac or ""
    mult = _SIZE_UNITS[unit]
    numerator = int(whole + frac) * mult
    denominator = 10 ** len(frac)
    if numerator % denominator:
        raise ParseError(f"invalid size {raw!r}: not a whole number of bytes")
    return numerator // denominator


_HOST_RE = r"[A-Za-z0-9.\-]+"
_PORT_NUM_RE = r"[1-9][0-9]*"
_URL_RE = re.compile(r"(https?)://(%s)(?::(%s))?([/?#].*)?\Z" % (_HOST_RE, _PORT_NUM_RE),
                     re.IGNORECASE | re.DOTALL)
_HOSTPORT_RE = re.compile(r"(%s):(%s)\Z" % (_HOST_RE, _PORT_NUM_RE))
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _check_port_range(raw, port):
    if port is not None and int(port) > 65535:
        raise ParseError(f"invalid port {port!r} in {raw!r}: out of range 1-65535")


def parse_url(raw):
    m = _URL_RE.match(raw)
    if not m:
        raise ParseError(f"invalid url {raw!r}: expected "
                         "http(s)://<host>[:<port>][/...|?...|#...]")
    scheme, host, port, rest = m.groups()
    _check_port_range(raw, port)
    scheme = scheme.lower()
    out = f"{scheme}://{host.lower()}"
    if port is not None and int(port) != _DEFAULT_PORTS[scheme]:
        out += f":{port}"
    return out + (rest or "")


def parse_hostport(raw):
    m = _HOSTPORT_RE.match(raw)
    if not m:
        raise ParseError(f"invalid hostport {raw!r}: expected <host>:<port>")
    host, port = m.groups()
    _check_port_range(raw, port)
    return f"{host.lower()}:{port}"


def url_scheme(value):
    return value.split(":", 1)[0]


class Secret:
    """Wraps a redacted value so it can never be rendered by accident."""
    __slots__ = ("_value",)

    def __init__(self, value):
        self._value = value

    def __eq__(self, other):
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self):
        return hash(self._value)

    def __repr__(self):
        return "Secret(<masked>)"

    __str__ = __repr__


MASK = "<masked>"


PARSERS = {
    "duration": parse_duration_value,
    "pattern": parse_pattern,
    "map": parse_map,
    "list": parse_list,
    "redacted": Secret,
    "port": parse_port,
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
    "size": parse_size,
    "url": parse_url,
    "hostport": parse_hostport,
}


# ------------------------------------------------------------------ schema

def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError(f"duplicate key {key!r} in schema")
        obj[key] = value
    return obj


def read_schema_document(path):
    """Read and decode the schema file (fatal SCHEMA errors only)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}",
                       path="")
    except UnicodeDecodeError as exc:
        raise CfgError(f"schema file {path!r} is not valid UTF-8: {exc}", path="")
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CfgError(f"invalid JSON in schema file {path!r}: {exc}", path="")
    except CfgError as exc:
        raise as_code(exc, "SCHEMA", path="")
    return doc


def load_schema(path):
    doc = read_schema_document(path)
    if not isinstance(doc, dict):
        raise CfgError("schema root must be a JSON object", path="")
    fmt = doc.get("$format", 1)
    if type(fmt) is not int or fmt not in (1, 2):
        raise CfgError(f"invalid '$format' {json.dumps(fmt)} (expected 1 or 2)",
                       path="", field="$format")
    if not any(not is_reserved(k) for k in doc):
        raise CfgError("schema root must be a non-empty JSON object", path="")
    params = Schema()
    params.format = fmt
    params.doc = doc
    _collect(doc, (), params)
    check_interpolation(params)
    return params


# ------------------------------------------------------------------ interpolation

def lex_default(text):
    """Split a default into tokens: ("lit", text) / ("ref", reference).
    Raises ValueError on a '${' without a closing '}'."""
    tokens = []
    buf = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith("$${", i):
            buf.append("${")
            i += 3
        elif text.startswith("${", i):
            j = text.find("}", i + 2)
            if j < 0:
                raise ValueError("unterminated placeholder")
            if buf:
                tokens.append(("lit", "".join(buf)))
                buf = []
            tokens.append(("ref", text[i + 2:j]))
            i = j + 1
        else:
            buf.append(text[i])
            i += 1
    if buf:
        tokens.append(("lit", "".join(buf)))
    return tokens


def unescape_default(text):
    return "".join(v for _, v in lex_default(text))


class Pending:
    """An interpolated default that has not been expanded."""
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def check_interpolation(params):
    """Validate placeholders in defaults; record interpolated defaults in
    params.interp (name -> tokens)."""
    names = {dotted(path) for path, _ in params}
    interp = {}
    for path, decl in params:
        if "default" not in decl:
            continue
        name = dotted(path)
        try:
            tokens = lex_default(decl["default"])
        except ValueError:
            raise CfgError(
                f"parameter {name!r}: default {decl['default']!r} contains "
                f"'${{' without a closing '}}'", path=name, field="default")
        refs = [v for k, v in tokens if k == "ref"]
        if not refs:
            continue
        for ref in refs:
            if ref not in names:
                raise CfgError(
                    f"parameter {name!r}: default references {ref!r}, which "
                    f"is not a parameter", path=name, field="default", value=ref)
        interp[name] = tokens
    params.interp = interp
    graph = {n: [v for k, v in t if k == "ref"] for n, t in interp.items()}
    state = {}
    for start in graph:
        if state.get(start):
            continue
        stack = [(start, iter(graph[start]))]
        trail = [start]
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                trail.pop()
                state[node] = 2
                continue
            if nxt not in graph:
                continue
            st = state.get(nxt)
            if st == 1:
                cycle = trail[trail.index(nxt):]
                members = set(cycle)
                raise CfgError(
                    "interpolation cycle among defaults: "
                    + " -> ".join(repr(c) for c in cycle + [nxt]),
                    paths=[dotted(p) for p, _ in params if dotted(p) in members],
                    field="default")
            if st is None:
                state[nxt] = 1
                trail.append(nxt)
                stack.append((nxt, iter(graph[nxt])))


def check_order(value):
    """Validate an order (sequence of source names); return it as a tuple.
    Raises ValueError with a message naming every offending source."""
    problems = []
    seen = []
    for item in value:
        if not isinstance(item, str):
            problems.append(f"unknown source name {json.dumps(item)} "
                            "(must be a string)")
        elif item not in PRIORITY:
            problems.append(f"unknown source name {item!r}")
        elif item in seen:
            problems.append(f"source name {item!r} listed more than once")
        else:
            seen.append(item)
    for name in PRIORITY:
        if name not in seen:
            problems.append(f"source name {name!r} is missing")
    if problems:
        raise ValueError("; ".join(problems))
    return tuple(seen)


def dotted(path):
    return ".".join(path)


def is_param(obj):
    return isinstance(obj.get("type"), str)


def has_object_children(obj):
    # a parameter's (invalid) object-valued 'arg-aliases' is reported as a
    # field error, not as nested entries
    return any(isinstance(v, dict) for k, v in obj.items()
               if not (k == "arg-aliases" and "type" in obj))


class Schema(list):
    """List of (path, decl) parameters, plus the paths of all groups."""

    def __init__(self):
        super().__init__()
        self.groups = []
        self.interp = {}
        self.entries = []  # ("group"|"param", path) in declaration order


def _unknown_type(name, ptype):
    return CfgError(
        f"parameter {name!r}: unrecognized type {ptype!r} "
        f"(expected one of {', '.join(TYPES)})",
        path=name, field="type", value=ptype,
    )


def _param_field_checks(name, ptype, decl):
    """Return [(code, check)]: one check per field of a declaration (type
    aside, constraints excluded); each check raises CfgError on a fault."""
    checks = []

    def source(field):
        def check():
            if not isinstance(decl[field], str):
                raise CfgError(
                    f"parameter {name!r}: source field {field!r} must be a "
                    f"string", path=name, field=field)
        return check

    for field in SOURCE_FIELDS:
        if field in decl:
            checks.append(("INVALID_FIELD", source(field)))

    def priority():
        order = decl["priority"]
        if not isinstance(order, list):
            raise CfgError(
                f"parameter {name!r}: field 'priority' must be a JSON array "
                f"of source names", path=name, field="priority",
            )
        try:
            check_order(order)
        except ValueError as exc:
            extra = {}
            unknown = [o for o in order if isinstance(o, str) and o not in PRIORITY]
            if unknown:
                extra["value"] = unknown[0]
            raise CfgError(f"parameter {name!r}: invalid 'priority': {exc}",
                           path=name, field="priority", **extra)

    def required():
        if not isinstance(decl["required"], bool):
            raise CfgError(
                f"parameter {name!r}: field 'required' must be a boolean",
                path=name, field="required")

    def deprecated():
        if not isinstance(decl["deprecated"], str):
            raise CfgError(
                f"parameter {name!r}: field 'deprecated' must be a string",
                path=name, field="deprecated")

    def aliases():
        value = decl["arg-aliases"]
        if (not isinstance(value, list)
                or not all(isinstance(a, str) for a in value)):
            raise CfgError(
                f"parameter {name!r}: field 'arg-aliases' must be a JSON "
                f"array of strings", path=name, field="arg-aliases")
        if "arg" not in decl:
            raise CfgError(
                f"parameter {name!r}: field 'arg-aliases' requires 'arg'",
                path=name, field="arg-aliases")

    def precision():
        n = decl["precision"]
        if ptype != "float":
            raise CfgError(
                f"parameter {name!r}: 'precision' is only allowed on float "
                f"parameters (type is {ptype!r})", path=name, field="precision")
        if not _is_int(n) or not 1 <= n <= 15:
            raise CfgError(
                f"parameter {name!r}: 'precision' must be an integer from 1 "
                f"to 15", path=name, field="precision")

    for field, code, fn in (("priority", "INVALID_PRIORITY", priority),
                            ("required", "INVALID_FIELD", required),
                            ("deprecated", "INVALID_FIELD", deprecated),
                            ("arg-aliases", "INVALID_FIELD", aliases),
                            ("precision", "INVALID_FIELD", precision)):
        if field in decl:
            checks.append((code, fn))
    return checks


def _check_param(path, decl):
    name = dotted(path)
    ptype = decl["type"]
    if ptype not in TYPES:
        raise _unknown_type(name, ptype)
    for _, check in _param_field_checks(name, ptype, decl):
        check()
    compile_constraints(name, ptype, decl)


CONSTRAINT_FIELDS = ("choices", "min", "max", "schemes")
BOUNDED_TYPES = ("integer", "float", "duration", "port", "size")
URL_SCHEMES = ("http", "https")


def _numeric(ptype, value):
    """Numeric key of a parsed bounded-type value."""
    if ptype == "port":
        return int(value)
    return value


class Constraints:
    __slots__ = ("choices", "min", "max", "schemes")

    def __init__(self, choices=None, lo=None, hi=None, schemes=None):
        # set of string representations (list: of elements), or None
        self.choices = choices
        self.min = lo
        self.max = hi
        self.schemes = schemes  # set of allowed url schemes, or None

    def offending_element(self, value):
        for element in value:
            if element not in self.choices:
                return element
        return None

    def violation(self, ptype, value):
        """Return the name of the first failing constraint, or None."""
        if self.choices is not None:
            if ptype == "list" and not LEGACY_LISTS[0]:
                if self.offending_element(value) is not None:
                    return "choices"
            elif render(ptype, value) not in self.choices:
                return "choices"
        if self.schemes is not None and url_scheme(value) not in self.schemes:
            return "schemes"
        if self.min is not None and _numeric(ptype, value) < self.min:
            return "min"
        if self.max is not None and _numeric(ptype, value) > self.max:
            return "max"
        return None


def _redacted_constraints(name, present):
    return CfgError(
        f"parameter {name!r}: a redacted parameter must not declare "
        f"{', '.join(repr(f) for f in present)}",
        path=name, field=present[0],
    )


def _check_schemes(name, ptype, decl):
    if ptype != "url":
        raise CfgError(
            f"parameter {name!r}: 'schemes' is only allowed on url "
            f"parameters (type is {ptype!r})", path=name, field="schemes",
        )
    raw = decl["schemes"]
    if (not isinstance(raw, list) or not raw
            or not all(isinstance(x, str) and x in URL_SCHEMES for x in raw)):
        raise CfgError(
            f"parameter {name!r}: 'schemes' must be a non-empty array of "
            f"\"http\" and/or \"https\"", path=name, field="schemes",
        )
    return set(raw)


def _check_choices(name, ptype, decl):
    parser = parser_for(ptype, decl)
    raw = decl["choices"]
    if not isinstance(raw, list) or not raw:
        raise CfgError(
            f"parameter {name!r}: 'choices' must be a non-empty array of strings",
            path=name, field="choices",
        )
    choices = set()
    for item in raw:
        if not isinstance(item, str):
            raise CfgError(
                f"parameter {name!r}: 'choices' entries must be strings "
                f"(got {json.dumps(item)})",
                path=name, field="choices", value=json.dumps(item),
            )
        if ptype == "list" and not LEGACY_LISTS[0]:
            choices.add(item)
            continue
        try:
            choices.add(render(ptype, parser(item)))
        except ParseError as exc:
            raise CfgError(
                f"parameter {name!r}: choice {item!r} is not a valid "
                f"{ptype}: {exc}", path=name, field="choices", value=item,
            )
    return choices


def _check_bound(name, ptype, decl, field):
    if ptype not in BOUNDED_TYPES:
        raise CfgError(
            f"parameter {name!r}: {field!r} is only allowed on "
            f"{', '.join(BOUNDED_TYPES)} parameters (type is {ptype!r})",
            path=name, field=field,
        )
    raw = decl[field]
    if not isinstance(raw, str):
        raise CfgError(f"parameter {name!r}: {field!r} must be a string",
                       path=name, field=field)
    try:
        return _numeric(ptype, parser_for(ptype, decl)(raw))
    except ParseError as exc:
        raise CfgError(
            f"parameter {name!r}: {field!r} value {raw!r} is not a valid "
            f"{ptype}: {exc}", path=name, field=field,
        )


def _bounds_order(name, decl, lo, hi):
    if lo is not None and hi is not None and lo > hi:
        raise CfgError(
            f"parameter {name!r}: 'min' ({decl['min']}) is greater than "
            f"'max' ({decl['max']})", path=name, field="min",
        )


def compile_constraints(name, ptype, decl):
    """Validate the constraint fields of a declaration; return Constraints."""
    present = [f for f in CONSTRAINT_FIELDS if f in decl]
    if not present:
        return Constraints()
    if ptype == "redacted":
        raise _redacted_constraints(name, present)
    schemes = _check_schemes(name, ptype, decl) if "schemes" in decl else None
    choices = _check_choices(name, ptype, decl) if "choices" in decl else None
    bounds = {}
    for field in ("min", "max"):
        if field in decl:
            bounds[field] = _check_bound(name, ptype, decl, field)
    lo, hi = bounds.get("min"), bounds.get("max")
    _bounds_order(name, decl, lo, hi)
    return Constraints(choices, lo, hi, schemes)


def constraint_errors(name, ptype, decl):
    """All constraint faults of a declaration, as CfgErrors."""
    present = [f for f in CONSTRAINT_FIELDS if f in decl]
    if not present:
        return []
    if ptype == "redacted":
        return [_redacted_constraints(name, present)]
    errors = []
    for field, fn in (("schemes", _check_schemes),
                      ("choices", _check_choices)):
        if field in decl:
            try:
                fn(name, ptype, decl)
            except CfgError as exc:
                errors.append(exc)
    bounds = {}
    ok = True
    for field in ("min", "max"):
        if field in decl:
            try:
                bounds[field] = _check_bound(name, ptype, decl, field)
            except CfgError as exc:
                errors.append(exc)
                ok = False
    if ok:
        try:
            _bounds_order(name, decl, bounds.get("min"), bounds.get("max"))
        except CfgError as exc:
            errors.append(exc)
    return errors


GROUP_ANNOTATIONS = SOURCE_FIELDS + CONSTRAINT_FIELDS + (
    "priority", "required", "deprecated", "arg-aliases", "precision")


V2_SOURCES = SOURCE_FIELDS + ("arg-aliases",)
V2_MEMBERS = {"sources": V2_SOURCES, "constraints": CONSTRAINT_FIELDS}
V2_DIRECT = ("required", "priority", "deprecated", "precision")


def is_reserved(key):
    """Reserved root key (never a parameter or group)."""
    return key.startswith("$")


def flatten_v2(path, decl):
    """Validate the structure of a format-2 declaration; return the
    equivalent format-1 declaration."""
    name = dotted(path)
    for field in V2_SOURCES + CONSTRAINT_FIELDS:
        if field in decl:
            where = "sources" if field in V2_SOURCES else "constraints"
            raise CfgError(
                f"parameter {name!r}: field {field!r} must be written in "
                f"{where!r} in a format-2 schema", path=name, field=field)
    flat = {k: v for k, v in decl.items() if k not in V2_MEMBERS}
    for member, allowed in V2_MEMBERS.items():
        if member not in decl:
            continue
        content = decl[member]
        if not isinstance(content, dict):
            raise CfgError(
                f"parameter {name!r}: field {member!r} must be a JSON object",
                path=name, field=member)
        for key, value in content.items():
            if key not in allowed:
                raise CfgError(
                    f"parameter {name!r}: {key!r} is not a field of "
                    f"{member!r}", path=name, field=member, value=key)
            flat[key] = value
    return flat


def migrate_document(schema):
    """Format-2 rewrite of a validated schema, as an ordered dict."""
    v2 = schema.format == 2

    def decl_v2(decl):
        flat = decl
        if v2:
            flat = {k: v for k, v in decl.items() if k not in V2_MEMBERS}
            for member in V2_MEMBERS:
                flat.update(decl.get(member, {}))
        out = {"type": flat["type"]}
        for member, fields in V2_MEMBERS.items():
            content = {k: v for k, v in flat.items() if k in fields}
            if content:
                out[member] = content
        for k, v in flat.items():
            if k in V2_DIRECT:
                out[k] = v
        return out

    def group(node, root):
        out = {}
        for key, value in node.items():
            if root and is_reserved(key):
                continue
            out[key] = decl_v2(value) if is_param(value) else group(value, False)
        return out

    return {"$format": 2, **group(schema.doc, True)}


def _collect(group, prefix, out):
    """Validate a group and append (path, decl) for every parameter."""
    gname = dotted(prefix)
    if prefix:
        groups = getattr(out, "groups", None)
        if groups is not None:
            groups.append(prefix)
            out.entries.append(("group", prefix))
        if "type" in group:
            raise CfgError(
                f"group {gname!r}: a group must not define a 'type' field",
                path=gname, field="type")
        for field in GROUP_ANNOTATIONS:
            if field in group and not isinstance(group[field], dict):
                raise CfgError(
                    f"group {gname!r}: annotation {field!r} is not allowed "
                    f"on a group", path=gname, field=field)
    v2 = getattr(out, "format", 1) == 2
    for key, value in group.items():
        if not prefix and is_reserved(key):
            continue
        path = prefix + (key,)
        if not isinstance(value, dict):
            raise CfgError(
                f"entry {dotted(path)!r}: declaration must be an object",
                path=dotted(path))
        if v2 and is_param(value):
            if has_object_children(
                    {k: v for k, v in value.items() if k not in V2_MEMBERS}):
                raise CfgError(
                    f"group {dotted(path)!r}: a group must not define its own "
                    f"'type' field (type {value['type']!r} given on an object "
                    f"containing nested entries)", path=dotted(path),
                    field="type")
            value = flatten_v2(path, value)
        elif is_param(value) and has_object_children(value):
            raise CfgError(
                f"group {dotted(path)!r}: a group must not define its own "
                f"'type' field (type {value['type']!r} given on an object "
                f"containing nested entries)", path=dotted(path), field="type")
        if is_param(value):
            _check_param(path, value)
            out.append((path, value))
            if hasattr(out, "entries"):
                out.entries.append(("param", path))
        else:
            _collect(value, path, out)


# ------------------------------------------------------------------ check mode

def check_document(doc):
    """Validate a decoded schema document; return the --check report."""
    errors = []

    def add(path, code, exc=None, field=None, message=None):
        if exc is not None:
            field = exc.extra.get("field", field)
            message = str(exc)
        errors.append({"path": path, "code": code, "field": field,
                       "message": message})

    if not isinstance(doc, dict) or not any(not is_reserved(k) for k in doc):
        if isinstance(doc, dict) and "$format" in doc:
            fmt = doc["$format"]
            if type(fmt) is not int or fmt not in (1, 2):
                add("", "INVALID_FORMAT", field="$format",
                    message=f"invalid '$format' {json.dumps(fmt)} "
                            f"(expected 1 or 2)")
                return {"valid": False, "parameters": 0, "errors": errors}
        add("", "INVALID_ROOT", message="schema root must be a non-empty "
            "JSON object")
        return {"valid": False, "parameters": 0, "errors": errors}
    fmt = doc.get("$format", 1)
    if type(fmt) is not int or fmt not in (1, 2):
        add("", "INVALID_FORMAT", field="$format",
            message=f"invalid '$format' {json.dumps(fmt)} (expected 1 or 2)")
        return {"valid": False, "parameters": 0, "errors": errors}
    v2 = fmt == 2
    # name -> (index of its first error slot, default or None if unexamined)
    params = []  # (name, examined default present?, default value, slot)

    def declaration(path, decl):
        name = dotted(path)
        ptype = decl["type"]
        if ptype not in TYPES:
            add(name, "UNKNOWN_TYPE", _unknown_type(name, ptype))
            params.append((name, False, None, len(errors)))
            return
        if v2:
            flat = {}
            for key, value in decl.items():
                if key in V2_MEMBERS:
                    continue
                if key in V2_SOURCES + CONSTRAINT_FIELDS:
                    where = "sources" if key in V2_SOURCES else "constraints"
                    add(name, "INVALID_FIELD", field=key,
                        message=f"parameter {name!r}: field {key!r} must be "
                                f"written in {where!r} in a format-2 schema")
                    continue
                flat[key] = value
            for member, allowed in V2_MEMBERS.items():
                if member not in decl:
                    continue
                content = decl[member]
                if not isinstance(content, dict):
                    add(name, "INVALID_FIELD", field=member,
                        message=f"parameter {name!r}: field {member!r} must "
                                f"be a JSON object")
                    continue
                for key, value in content.items():
                    if key not in allowed:
                        add(name, "INVALID_FIELD", field=member,
                            message=f"parameter {name!r}: {key!r} is not a "
                                    f"field of {member!r}")
                        continue
                    flat[key] = value
            decl = flat
        precision_ok = True
        for code, check in _param_field_checks(name, ptype, decl):
            try:
                check()
            except CfgError as exc:
                add(name, code, exc)
                if exc.extra.get("field") == "precision":
                    precision_ok = False
        cdecl = decl
        if not precision_ok:
            cdecl = {k: v for k, v in decl.items() if k != "precision"}
        for exc in constraint_errors(name, ptype, cdecl):
            add(name, "INVALID_CONSTRAINT", exc)
        has_default = "default" in decl
        params.append((name, has_default, decl.get("default"), len(errors)))

    def group(node, prefix):
        gname = dotted(prefix)
        skip = set()
        if prefix:
            if "type" in node:
                add(gname, "INVALID_GROUP", field="type",
                    message=f"group {gname!r}: a group must not define a "
                            f"'type' field")
                skip.add("type")
            for field in GROUP_ANNOTATIONS:
                if field in node and not isinstance(node[field], dict):
                    add(gname, "INVALID_GROUP", field=field,
                        message=f"group {gname!r}: annotation {field!r} is "
                                f"not allowed on a group")
                    skip.add(field)
        for key, value in node.items():
            if (not prefix and is_reserved(key)) or key in skip:
                continue
            path = prefix + (key,)
            if not isinstance(value, dict):
                add(dotted(path), "INVALID_ENTRY",
                    message=f"entry {dotted(path)!r}: declaration must be an "
                            f"object")
                continue
            if is_param(value):
                body = value
                if v2:
                    body = {k: v for k, v in value.items()
                            if k not in V2_MEMBERS}
                if has_object_children(body):
                    add(dotted(path), "INVALID_GROUP", field="type",
                        message=f"group {dotted(path)!r}: a group must not "
                                f"define its own 'type' field (type "
                                f"{value['type']!r} given on an object "
                                f"containing nested entries)")
                    continue
                declaration(path, value)
            else:
                group(value, path)

    group(doc, ())
    # references
    names = {n for n, *_ in params}
    graph = {}
    inserts = []  # (slot, error)
    for name, has_default, default, slot in params:
        if not has_default or not isinstance(default, str):
            continue
        try:
            tokens = lex_default(default)
        except ValueError:
            inserts.append((slot, name, "INVALID_REFERENCE",
                            f"parameter {name!r}: default {default!r} "
                            f"contains '${{' without a closing '}}'"))
            continue
        refs = [v for k, v in tokens if k == "ref"]
        unknown = [r for r in refs if r not in names]
        if unknown:
            inserts.append((slot, name, "INVALID_REFERENCE",
                            f"parameter {name!r}: default references "
                            f"{', '.join(repr(u) for u in unknown)}, which "
                            f"{'is' if len(unknown) == 1 else 'are'} not a "
                            f"parameter"))
        graph[name] = {r for r in refs if r in names}
    for name, _, _, slot in params:
        seen, todo = set(), list(graph.get(name, ()))
        while todo:
            node = todo.pop()
            if node == name:
                inserts.append((slot, name, "REFERENCE_CYCLE",
                                f"parameter {name!r}: default belongs to an "
                                f"interpolation cycle"))
                break
            if node not in seen:
                seen.add(node)
                todo.extend(graph.get(node, ()))
    merged = []
    for i in range(len(errors) + 1):
        merged.extend({"path": name, "code": code, "field": "default",
                       "message": message}
                      for slot, name, code, message in inserts if slot == i)
        if i < len(errors):
            merged.append(errors[i])
    errors = merged
    return {"valid": not errors, "parameters": len(params), "errors": errors}


# ------------------------------------------------------------------ sources

def parse_cli_args(argv, schema=(), strict=False):
    """Match arg candidates against the schema.

    Returns {dotted parameter path: provided raw value}."""
    names = {}  # arg name -> list of (path, decl)
    for path, decl in schema:
        if "arg" not in decl:
            continue
        for n in [decl["arg"], *decl.get("arg-aliases", ())]:
            entry = names.setdefault(n, [])
            if (path, decl) not in entry:
                entry.append((path, decl))

    def is_switch(n):
        return n in names and all(d["type"] == "boolean" for _, d in names[n])

    if "--" in argv:
        argv = argv[:argv.index("--")]
    occurrences = []  # (name, value)

    def ignored(item):
        if strict:
            raise CfgError(f"unrecognized arg candidate {item!r}", flag=item)

    i = 0
    while i < len(argv):
        item = argv[i]
        i += 1
        if not item.startswith("-"):
            ignored(item)
            continue
        body = item[2:] if item.startswith("--") else item[1:]
        if "=" in body:
            key, value = body.split("=", 1)
            if key in names:
                occurrences.append((key, value))
            else:
                ignored(item)
            continue
        if is_switch(body):
            value = "true"
            if i < len(argv) and argv[i].lower() in _TRUE | _FALSE:
                value = argv[i]
                i += 1
            occurrences.append((body, value))
        elif body in names:
            if i >= len(argv):
                raise CfgError(f"arg {body!r} requires a value", flag=item)
            occurrences.append((body, argv[i]))
            i += 1
        elif body.startswith("no-") and is_switch(body[3:]):
            occurrences.append((body[3:], "false"))
        else:
            ignored(item)

    values = {}
    for path, decl in schema:
        if "arg" not in decl:
            continue
        own = {decl["arg"], *decl.get("arg-aliases", ())}
        vals = [v for n, v in occurrences if n in own]
        if not vals:
            continue
        if decl["type"] in ("list", "map"):
            values[dotted(path)] = (",".join(vals) if LEGACY_LISTS[0]
                                    else ArgOccurrences(vals))
        else:
            values[dotted(path)] = vals[-1]
    return values


def read_file_source(path):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    content = content.strip()
    return content if content else None


def _opener(base_url):
    host = urllib.parse.urlsplit(base_url).hostname or ""
    handlers = []
    if host in ("localhost", "127.0.0.1", "::1"):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _http(opener, url, what, data=None, timeout=None):
    """Perform a request; return (status, body bytes). Raises CfgError on
    transport failures."""
    req = urllib.request.Request(url, data=data)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        if timeout is None:
            timeout = STORE_TIMEOUT[0]
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, body
    except Exception as exc:
        raise CfgError(f"{what} failed: {exc}")


def _json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("body is not valid JSON")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class PrimaryStore:
    def __init__(self, base_url, prefix=None):
        self.base_url = base_url.rstrip("/")
        self.opener = _opener(self.base_url)
        self.prefix = None if prefix is None else prefix.strip("/")

    def compose(self, key):
        """Apply the optional folder prefix to a declared key."""
        if self.prefix is None:
            return key
        key = key.lstrip("/")
        return f"{self.prefix}/{key}" if self.prefix else key

    def get(self, key, param=None):
        """Return (value, version) for key, or None if the key is missing."""
        who = f"parameter {param!r}: " if param is not None else ""
        malformed = (
            f"{who}primary-store returned a malformed response for key {key!r}"
        )
        url = (
            f"{self.base_url}/v1/primary/kv?key="
            + urllib.parse.quote(key, safe="")
        )
        status, body = _http(
            self.opener, url, f"{who}primary-store request for key {key!r}"
        )
        if status not in (200, 404):
            raise CfgError(
                f"{who}primary-store request for key {key!r} failed: "
                f"HTTP status {status}", status=status,
            )
        try:
            doc = _json(body)
        except ValueError as exc:
            raise CfgError(f"{malformed}: {exc}")
        if not isinstance(doc, dict):
            raise CfgError(malformed + ": body is not a JSON object")
        if status == 404:
            if doc.get("found") is False:
                return None
            raise CfgError(malformed + ": 404 body must be {\"found\": false}")
        if doc.get("found") is not True:
            raise CfgError(malformed + ": 'found' must be true")
        if not isinstance(doc.get("value"), str):
            raise CfgError(malformed + ": 'value' must be a string")
        version = doc.get("version")
        if not _is_int(version):
            raise CfgError(malformed + ": 'version' must be an integer")
        return doc["value"], version

    def watch(self, cursor, keys):
        """Return (next_cursor, events). Raises CfgError on any failure."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = (
            f"{self.base_url}/v1/primary/watch?"
            + urllib.parse.urlencode(query, quote_via=urllib.parse.quote, safe="")
        )
        what = "primary-store watch request"
        status, body = _http(self.opener, url, what)
        if status != 200:
            raise CfgError(f"{what} failed: HTTP status {status}", status=status)
        bad = "primary-store watch returned a malformed response"
        try:
            doc = _json(body)
        except ValueError as exc:
            raise CfgError(f"{bad}: {exc}")
        if not isinstance(doc, dict):
            raise CfgError(bad + ": body is not a JSON object")
        if not _is_int(doc.get("cursor")):
            raise CfgError(bad + ": 'cursor' must be an integer")
        events = doc.get("events")
        if not isinstance(events, list):
            raise CfgError(bad + ": 'events' must be an array")
        for item in events:
            if not isinstance(item, dict):
                raise CfgError(bad + ": event is not an object")
            if not isinstance(item.get("key"), str):
                raise CfgError(bad + ": event 'key' must be a string")
            if not isinstance(item.get("value"), str):
                raise CfgError(bad + ": event 'value' must be a string")
            if not _is_int(item.get("version")):
                raise CfgError(bad + ": event 'version' must be an integer")
        return doc["cursor"], events


class SecondaryStore:
    def __init__(self, base_url, prefix=None, separator=None):
        self.base_url = base_url.rstrip("/")
        self.opener = _opener(self.base_url)
        self.prefix = prefix or ""
        self.separator = separator or ""

    def compose(self, key):
        """Apply the optional dynamic key prefix to a declared key."""
        if not self.prefix:
            return key
        return f"{self.prefix}{self.separator}{key}"

    def get(self, key, param=None):
        """Return the value for key, or None if missing."""
        who = f"parameter {param!r}: " if param is not None else ""
        malformed = (
            f"{who}secondary-store returned a malformed response for key {key!r}"
        )
        url = (
            f"{self.base_url}/v1/secondary/kv?key="
            + urllib.parse.quote(key, safe="")
        )
        status, body = _http(
            self.opener, url, f"{who}secondary-store request for key {key!r}"
        )
        if status not in (200, 404):
            raise CfgError(
                f"{who}secondary-store request for key {key!r} failed: "
                f"HTTP status {status}", status=status,
            )
        try:
            doc = _json(body)
        except ValueError as exc:
            raise CfgError(f"{malformed}: {exc}")
        if not isinstance(doc, dict):
            raise CfgError(malformed + ": body is not a JSON object")
        if doc.get("found") is False:
            return None
        if status != 200 or doc.get("found") is not True:
            raise CfgError(malformed + ": 'found' must be a boolean")
        if not isinstance(doc.get("value"), str):
            raise CfgError(malformed + ": 'value' must be a string")
        return doc["value"]

    def batch_read(self, keys):
        """Return {key: (status, value)}; raises CfgError on failure."""
        url = f"{self.base_url}/v1/secondary/batch-read"
        data = json.dumps({"keys": list(keys)}).encode("utf-8")
        what = "secondary-store batch-read request"
        status, body = _http(self.opener, url, what, data=data)
        if status != 200:
            raise CfgError(f"{what} failed: HTTP status {status}",
                           status=status)
        bad = "secondary-store batch-read returned a malformed response"
        try:
            doc = _json(body)
        except ValueError as exc:
            raise CfgError(f"{bad}: {exc}")
        if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
            raise CfgError(bad + ": 'items' must be an array")
        items = doc["items"]
        if len(items) != len(keys):
            raise CfgError(bad + ": item count does not match request")
        out = {}
        for key, item in zip(keys, items):
            if not isinstance(item, dict):
                raise CfgError(bad + ": item is not an object")
            if item.get("key") != key:
                raise CfgError(bad + f": item for key {key!r} missing or "
                               "out of order")
            st = item.get("status")
            if st == "ok":
                if not isinstance(item.get("value"), str):
                    raise CfgError(bad + ": 'value' must be a string")
                out[key] = ("ok", item["value"])
            elif st in ("missing", "error"):
                out[key] = (st, None)
            else:
                raise CfgError(bad + f": unknown item status {st!r}")
        return out


def with_retries(call):
    """Seed-time request: a failed request (CfgError) is sent again at once,
    up to --store-retries more times; the last failure is reported."""
    attempts = STORE_RETRIES[0] + 1
    for attempt in range(attempts):
        try:
            return call()
        except CfgError:
            if attempt + 1 >= attempts:
                raise


def chunked(keys):
    return [keys[i:i + BATCH_CHUNK] for i in range(0, len(keys), BATCH_CHUNK)]


class _ItemError(Exception):
    pass


def _seed_batches(store, cache):
    """Batched seed reads: one batch-read per chunk of the secondary keys."""
    for chunk in chunked(store.batch_keys):
        try:
            results = with_retries(lambda c=chunk: store.batch_read(c))
        except CfgError as exc:
            extra = {"source": "secondary-store"}
            if "status" in exc.extra:
                extra["status"] = exc.extra["status"]
            raise CfgError(str(exc), "STORE", **extra)
        for key in chunk:
            status, value = results[key]
            if status == "ok":
                cache[key] = value
            elif status == "missing":
                cache[key] = None
            else:
                cache[key] = _ItemError(
                    f"secondary-store batch-read returned an error for "
                    f"key {key!r}")


def _cached_get(store, key, param):
    """Seed lookup: at most one request per distinct composed key."""
    cache = store.__dict__.setdefault("_seed_cache", {})
    if len(getattr(store, "batch_keys", ())) >= 2 and not cache:
        _seed_batches(store, cache)
    if key not in cache:
        cache[key] = with_retries(lambda: store.get(key, param))
    value = cache[key]
    if isinstance(value, _ItemError):
        raise CfgError(str(value))
    return value


def _store_lookup(store, source, ref, param):
    key = store.compose(ref)
    try:
        return _cached_get(store, key, param)
    except CfgError as exc:
        if exc.code == "STORE":
            raise
        paths = getattr(store, "declarers", {}).get(key)
        if not paths:
            paths = [param] if param is not None else []
        extra = {"source": source, "key": key, "paths": list(paths)}
        if "status" in exc.extra:
            extra["status"] = exc.extra["status"]
        raise CfgError(str(exc), "STORE", **extra)


_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EXPORT_RE = re.compile(r"export[ \t]+")


def read_env_file(path):
    """Parse an env file; return dict name -> value."""
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CfgError(f"cannot read env file {path!r}: "
                       f"{getattr(exc, 'strerror', None) or exc}",
                       flag="--env-file", value=path)
    out = {}
    for lineno, line in enumerate(text.split("\n"), 1):
        line = line.strip(" \t\r")
        if not line or line.startswith("#"):
            continue
        m = _EXPORT_RE.match(line)
        if m:
            line = line[m.end():]
        name, sep, value = line.partition("=")
        if not sep or not _ENV_NAME_RE.fullmatch(name):
            raise CfgError(f"env file {path!r}, line {lineno}: expected "
                           f"NAME=value", flag="--env-file", value=path,
                           line=lineno)
        value = value.strip(" \t")
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        out[name] = value
    return out


class EnvLookup:
    def __init__(self, prefix="", assignments=None, use_process=True,
                 files=(), fallback=False):
        self.prefix = prefix
        self.fallback = fallback and prefix != ""
        self.providers = [assignments or {}]
        if use_process:
            self.providers.append(os.environ)
        self.providers.extend(reversed(list(files)))

    def _search(self, name):
        for provider in self.providers:
            if name in provider:
                return provider[name]
        return None

    def get(self, name):
        v = self._search(self.prefix + name)
        if v is None and self.fallback:
            v = self._search(name)
        return v


ENV = [EnvLookup()]


def lookup(source, ref, cli, stores, param=None):
    """Return (raw, version) or None."""
    if source == "default":
        return ref, None
    if source == "env":
        v = ENV[0].get(ref)
    elif source == "file":
        v = read_file_source(ref)
    elif source == "primary-store":
        return _store_lookup(stores[source], source, ref, param)
    elif source == "secondary-store":
        v = _store_lookup(stores[source], source, ref, param)
    elif source == "arg":
        v = cli.get(param)
    else:
        v = None
    return None if v is None else (v, None)


# ------------------------------------------------------------------ resolution

def render(ptype, value):
    """String representation used in change events."""
    if ptype == "float":
        return float_text(value)
    if ptype == "integer":
        return str(value)
    if ptype == "boolean":
        return "true" if value else "false"
    if ptype == "duration":
        return format_duration(value)
    if ptype == "size":
        return str(value)
    if ptype == "map":
        return ",".join(f"{k}:{value[k]}" for k in sorted(value))
    if ptype == "list":
        return ",".join(value)
    if ptype == "redacted":
        return MASK
    return value


class Leaf:
    """A resolved parameter value in the configuration tree."""
    __slots__ = ("type", "value")

    def __init__(self, ptype, value):
        self.type = ptype
        self.value = value


def leaf_json(leaf):
    t, v = leaf.type, leaf.value
    if t == "float":
        return float_text(v)
    if t in ("integer", "size"):
        return str(v)
    if t == "boolean":
        return "true" if v else "false"
    if t == "map":
        return {k: str(x) for k, x in v.items()}
    if t == "list":
        return list(v)
    return render(t, v)


def to_json(node, compact=False):
    """Serialize a config tree; float/integer/boolean leaves are raw text."""
    item_sep, key_sep = (",", ":") if compact else (", ", ": ")

    def ser(obj):
        if isinstance(obj, Leaf):
            out = leaf_json(obj)
            if obj.type in ("float", "integer", "boolean", "size"):
                return out
            return json.dumps(out, separators=(item_sep, key_sep))
        return "{" + item_sep.join(
            json.dumps(k) + key_sep + ser(v) for k, v in obj.items()
        ) + "}"

    return ser(node)


def effective_order(decl, default_order):
    if "priority" in decl:
        return tuple(decl["priority"])
    return default_order


class Param:
    def __init__(self, path, decl, order=PRIORITY):
        self.path = path
        self.name = dotted(path)
        self.decl = decl
        self.type = decl["type"]
        self.order = effective_order(decl, order)
        # Once monitoring applies a runtime update, layers are ranked by the
        # standard rules (the effective order governs seed time only).
        self.runtime = False
        self.layers = {}  # source -> canonical value
        self.version = None  # last applied primary-store version
        self.constraints = compile_constraints(self.name, self.type, decl)
        self.left_out = False  # left out by an unresolved interpolation
        # Watch mode: when set, the source giving the present value ("" for
        # left out), overriding the layer ranking.
        self.forced = None
        self.sec_current = False  # secondary value is current
        self.primary_applied = False  # a primary runtime update was applied

    def accept(self, raw):
        """Parse raw and check constraints; return (value, violation).
        Raises ParseError if raw does not parse."""
        value = parser_for(self.type, self.decl)(raw)
        return value, self.constraints.violation(self.type, value)

    def valid(self, raw):
        """Return the parsed value, or None if it fails to parse or violates
        a constraint (used for runtime updates, which are skipped)."""
        try:
            value, bad = self.accept(raw)
        except ParseError:
            return None
        return None if bad else value

    def effective(self):
        source = self.effective_source()
        return None if source is None else self.layers[source]

    def effective_source(self):
        if self.forced is not None:
            return self.forced if self.forced in self.layers else None
        order = PRIORITY if self.runtime else self.order
        for source in reversed(order):
            if source in self.layers:
                return source
        return None

    @property
    def resolved(self):
        return self.effective_source() is not None


def accept_or_fail(param, raw, source):
    try:
        value, bad = param.accept(raw)
    except ParseError as exc:
        raise CfgError(
            f"parameter {param.name!r}: failed to parse value from source "
            f"'{source}' as {param.type}: {exc}",
            "PARSE", path=param.name, source=source, type=param.type,
            value=raw,
        )
    if bad:
        extra = {}
        detail = ""
        if bad == "choices" and param.type == "list" and not LEGACY_LISTS[0]:
            extra["element"] = param.constraints.offending_element(value)
            detail = f" (element {extra['element']!r} is not a choice)"
        raise CfgError(
            f"parameter {param.name!r}: value "
            f"{render(param.type, value)!r} from source '{source}' "
            f"violates constraint '{bad}'{detail}",
            "CONSTRAINT", path=param.name, source=source,
            constraint=bad, type=param.type, value=str(raw), **extra,
        )
    return value


def expand_defaults(params, interp, is_required=None):
    """Expand every interpolated default that wins its parameter.

    When a winning interpolated default references a left-out parameter,
    the referencing parameter is left out too if it is optional (its layers
    are cleared and it is marked ``left_out``); otherwise UNRESOLVED."""
    by_name = {p.name: p for p in params}

    def expand(param):
        parts = []
        for kind, text in interp[param.name]:
            if kind == "lit":
                parts.append(text)
                continue
            ref = by_name[text]
            if isinstance(ref.effective(), Pending):
                expand(ref)
            if not ref.resolved:
                if is_required is not None and not is_required(
                        param.name, param.decl):
                    param.layers.clear()
                    param.left_out = True
                    return
                raise CfgError(
                    f"parameter {param.name!r}: default references "
                    f"{ref.name!r}, which is unresolved",
                    "UNRESOLVED", paths=[param.name, ref.name])
            parts.append(render(ref.type, ref.effective()))
        param.layers["default"] = accept_or_fail(param, "".join(parts),
                                                 "default")

    for param in params:
        if isinstance(param.effective(), Pending):
            expand(param)


def resolve_params(schema, cli, stores, order=PRIORITY, is_required=None):
    params = []
    unresolved = []
    interp = getattr(schema, "interp", {})
    for path, decl in schema:
        param = Param(path, decl, order)
        for source in param.order:
            if source not in decl:
                continue
            if source == "default" and param.name in interp:
                param.layers[source] = Pending(decl[source])
                continue
            found = lookup(source, decl[source], cli, stores, param.name)
            if found is None:
                continue
            raw, version = found
            if source == "default":
                raw = unescape_default(raw)
            param.layers[source] = accept_or_fail(param, raw, source)
            if source == "primary-store":
                param.version = version
        if not param.resolved and (
                is_required is None or is_required(param.name, decl)):
            unresolved.append(param.name)
        params.append(param)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved),
                       "UNRESOLVED", paths=unresolved)
    expand_defaults(params, interp, is_required)
    return params


def build_config(schema, params, prune=False):
    """Build the configuration tree, keys in declaration order."""
    result = {}
    by_path = {p.path: p for p in params}
    entries = getattr(schema, "entries", None)
    if entries is None:
        entries = [("param", p.path) for p in params]
    for kind, path in entries:
        if kind == "group":
            if prune:
                continue
            node = result
            for part in path:
                node = node.setdefault(part, {})
            continue
        param = by_path.get(path)
        if param is None or not param.resolved:
            continue
        node = result
        for part in param.path[:-1]:
            node = node.setdefault(part, {})
        node[param.path[-1]] = Leaf(param.type, param.effective())
    return result


def resolve(schema, cli, stores=None):
    return build_config(schema, resolve_params(schema, cli, stores or {}))


# ------------------------------------------------------------------ watch

_OUT_LOCK = threading.RLock()


def emit(obj):
    line = json.dumps(obj, separators=(",", ":")) + "\n"
    with _OUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def change_event(param, previous, current):
    emit({
        "path": param.name,
        "type": param.type,
        "previous": "" if previous is None else render(param.type, previous),
        "current": "" if current is None else render(param.type, current),
    })


class Derived:
    """Tracks derived parameters (winning interpolated default at seed time,
    expanded or left out) and recomputes them when a referenced parameter
    changes at runtime."""

    def __init__(self, params, interp, is_required=None):
        self.is_required = is_required
        self.params = params
        self.by_name = {p.name: p for p in params}
        self.index = {p.name: i for i, p in enumerate(params)}
        self.interp = interp
        self.names = {
            p.name for p in params
            if p.name in interp
            and (p.left_out or p.effective_source() == "default")
        }

    def refs(self, name):
        return [v for k, v in self.interp[name] if k == "ref"]

    def changed(self, param):
        """Called (under _OUT_LOCK) right after a runtime change event was
        written for param because of its own store key."""
        self.names.discard(param.name)
        affected = set()
        frontier = {param.name}
        grew = True
        while grew:
            grew = False
            for name in self.names:
                if name in affected:
                    continue
                if any(r in frontier or r in affected for r in self.refs(name)):
                    affected.add(name)
                    grew = True
        if not affected:
            return
        # topological order: a dependent after the dependents it references
        order = []
        done = set()
        pending = sorted(affected, key=self.index.get)
        while pending:
            for name in pending:
                if all(r not in affected or r in done for r in self.refs(name)):
                    order.append(name)
                    done.add(name)
                    pending.remove(name)
                    break
        events = []
        for name in order:
            dep = self.by_name[name]
            parts = []
            missing = False
            for kind, text in self.interp[name]:
                if kind == "lit":
                    parts.append(text)
                    continue
                ref = self.by_name[text]
                if not ref.resolved:
                    missing = True
                    break
                parts.append(render(ref.type, ref.effective()))
            if missing:
                optional = (self.is_required is not None
                            and not self.is_required(dep.name, dep.decl))
                if optional and dep.resolved:
                    before = dep.effective()
                    dep.forced = ""
                    events.append((dep, before, None))
                continue
            raw = "".join(parts)
            try:
                value, bad = dep.accept(raw)
            except ParseError as exc:
                warn(f"parameter {dep.name!r}: recomputed default {raw!r} "
                     f"failed to parse as {dep.type}: {exc}; value kept")
                continue
            if bad:
                warn(f"parameter {dep.name!r}: recomputed default "
                     f"{render(dep.type, value)!r} violates constraint "
                     f"'{bad}'; value kept")
                continue
            before = dep.effective()
            dep.layers["default"] = value
            dep.left_out = False
            if dep.forced is not None:
                dep.forced = "default"
            after = dep.effective()
            if before is None or render(dep.type, before) != render(
                    dep.type, after):
                events.append((dep, before, after))
        events.sort(key=lambda e: self.index[e[0].name])
        for dep, before, after in events:
            change_event(dep, before, after)


def watch_primary(store, params, derived=None):
    by_key = {}
    for p in params:
        if "primary-store" in p.decl:
            by_key.setdefault(store.compose(p.decl["primary-store"]),
                              []).append(p)
    keys = list(by_key)
    cursor = 0
    while True:
        cursor, events = store.watch(cursor, keys)
        for item in events:
            for param in by_key.get(item["key"], ()):
                _apply_primary(param, item, derived)


def _apply_primary(param, item, derived):
    version = item["version"]
    if version <= (param.version or 0):
        return  # stale or duplicate
    value = param.valid(item["value"])
    if value is None:
        return
    with _OUT_LOCK:
        before = param.effective()
        param.version = version
        param.layers["primary-store"] = value
        param.primary_applied = True
        param.runtime = True
        if param.sec_current:
            return  # applied to the base value only
        if param.forced is not None:
            param.forced = "primary-store"
        after = param.effective()
        if after != before:
            change_event(param, before, after)
            if derived is not None:
                derived.changed(param)


def watch_secondary(store, params, interval, derived=None):
    by_key = {}
    for p in params:
        if "secondary-store" in p.decl:
            by_key.setdefault(store.compose(p.decl["secondary-store"]),
                              []).append(p)
    keys = list(by_key)
    with _OUT_LOCK:
        for group in by_key.values():
            for p in group:
                if p.effective_source() == "secondary-store":
                    p.sec_current = True
    while True:
        results = {}
        for chunk in chunked(keys):
            try:
                results.update(store.batch_read(chunk))
            except CfgError:
                pass
        for key in keys:
            status, raw = results.get(key, ("error", None))
            if status == "ok":
                for param in by_key[key]:
                    _apply_secondary(param, raw, derived)
            elif status == "missing":
                for param in by_key[key]:
                    _delete_secondary(param, derived)
        time.sleep(interval)


def _apply_secondary(param, raw, derived):
    value = param.valid(raw)
    if value is None:
        return
    with _OUT_LOCK:
        resolved = param.resolved
        before = param.effective()
        param.layers["secondary-store"] = value
        param.sec_current = True
        param.forced = "secondary-store"
        param.runtime = True
        if not resolved or render(param.type, before) != render(
                param.type, value):
            change_event(param, before if resolved else None, value)
            if derived is not None:
                derived.changed(param)
        elif derived is not None:
            derived.names.discard(param.name)


def _base_value(param, derived):
    """Return (source, value, interpolated) for the base value of param;
    value is None when there is none."""
    if param.primary_applied and "primary-store" in param.layers:
        return "primary-store", param.layers["primary-store"], False
    for source in reversed(param.order):
        if source == "secondary-store" or source not in param.layers:
            continue
        interp = derived.interp if derived is not None else {}
        if source == "default" and param.name in interp:
            parts = []
            for kind, text in interp[param.name]:
                if kind == "lit":
                    parts.append(text)
                    continue
                ref = derived.by_name[text]
                if not ref.resolved:
                    return source, None, True
                parts.append(render(ref.type, ref.effective()))
            raw = "".join(parts)
            return source, param.valid(raw), True
        return source, param.layers[source], False
    return None, None, False


def _delete_secondary(param, derived):
    with _OUT_LOCK:
        if not param.sec_current:
            return
        param.sec_current = False
        before = param.effective()
        source, value, interpolated = _base_value(param, derived)
        if value is not None:
            if source == "default":
                param.layers["default"] = value
            param.layers.pop("secondary-store", None)
            param.forced = source
            if render(param.type, before) != render(param.type, value):
                change_event(param, before, value)
                if derived is not None:
                    derived.changed(param)
        else:
            required = True
            if derived is not None and derived.is_required is not None:
                required = derived.is_required(param.name, param.decl)
            if required:
                # keep the value (the secondary layer stays as the kept one)
                param.forced = "secondary-store"
                warn(f"parameter {param.name!r}: secondary-store key "
                     f"deleted and no other value available; value kept")
            else:
                param.layers.pop("secondary-store", None)
                param.forced = ""
                change_event(param, before, None)
                if derived is not None:
                    derived.changed(param)
        if interpolated and derived is not None:
            derived.names.add(param.name)


# ------------------------------------------------------------------ CLI

_DURATION_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|ms|s|m|h)")
_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0,
          "m": 60.0, "h": 3600.0}


def parse_duration(text):
    """Parse a Go-style duration ("2s", "500ms", "1m30s") into seconds."""
    raw = text.strip()
    if re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", raw):
        return float(raw)
    sign = 1.0
    body = raw
    if body[:1] in "+-" and body:
        sign = -1.0 if body[0] == "-" else 1.0
        body = body[1:]
    if not body:
        raise CfgError(f"invalid duration {text!r}")
    pos = 0
    total = 0.0
    while pos < len(body):
        m = _DURATION_RE.match(body, pos)
        if not m:
            raise CfgError(f"invalid duration {text!r}")
        total += float(m.group(1)) * _UNITS[m.group(2)]
        pos = m.end()
    return sign * total


VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator", "format", "output", "priority",
               "error-format", "float-precision", "env-prefix",
               "store-timeout", "store-retries")
ERROR_FORMATS = ("text", "json")
_ERROR_FORMAT = ["text"]


def scan_error_format(argv):
    """Leniently find the last --error-format value among the global flags.
    Returns 'json' only if that value is valid json; otherwise 'text'."""
    found = "text"
    i = 0
    multi = ("--optional", "--require", "--explain-path", "--env-file", "--env")
    while i < len(argv):
        item = argv[i]
        if not item.startswith("-") or item == "-":
            break
        if item == "--error-format":
            found = argv[i + 1] if i + 1 < len(argv) else None
            i += 2
            continue
        if item.startswith("--error-format="):
            found = item.split("=", 1)[1]
            i += 1
            continue
        if item in multi or item in tuple("--" + n for n in VALUE_FLAGS):
            i += 2
            continue
        i += 1
    return "json" if found == "json" else "text"


def _stderr_line(text):
    with _OUT_LOCK:
        sys.stdout.flush()
        sys.stderr.write(text + "\n")
        sys.stderr.flush()


def warn(text):
    if _ERROR_FORMAT[0] == "json":
        _stderr_line(json.dumps({"warning": text}, separators=(",", ":")))
    else:
        _stderr_line(f"cfgpipe: warning: {text}")


def report(exc):
    """Write the error line for exc; return its exit status."""
    code = getattr(exc, "code", "USAGE")
    if _ERROR_FORMAT[0] == "json":
        obj = {"code": code, "message": str(exc) or code}
        obj.update(getattr(exc, "extra", {}))
        _stderr_line(json.dumps(obj, separators=(",", ":")))
    else:
        extra = getattr(exc, "extra", {})
        details = []
        for k, v in extra.items():
            if isinstance(v, list):
                v = ", ".join(v)
            details.append(f"{k}: {v}")
        suffix = f" [{'; '.join(details)}]" if details else ""
        _stderr_line(f"cfgpipe: error: {exc}{suffix}")
    return EXIT_CODES.get(code, 2)
FORMATS = ("json", "env", "flat")


def parse_global_flags(argv):
    """Split argv (without program name) into (flags, rest)."""
    flags = {}
    i = 0
    while i < len(argv):
        item = argv[i]
        if item in ("--optional", "--require", "--explain-path",
                    "--env-file", "--env"):
            if i + 1 >= len(argv):
                raise CfgError(f"{item} requires a value", flag=item)
            flags.setdefault(item[2:], []).append(argv[i + 1])
            i += 2
            continue
        if item.startswith(("--optional=", "--require=", "--explain-path=",
                            "--env-file=", "--env=")):
            name, value = item[2:].split("=", 1)
            flags.setdefault(name, []).append(value)
            i += 1
            continue
        if item in ("--watch", "--env-export", "--legacy-priority",
                    "--print-priority", "--allow-unresolved",
                    "--prune-empty-groups", "--explain", "--strict-args",
                    "--migrate-schema", "--ignore-environment",
                    "--env-fallback", "--legacy-lists", "--check"):
            flags[item[2:]] = True
            i += 1
            continue
        matched = False
        for name in VALUE_FLAGS:
            if item == "--" + name:
                if i + 1 >= len(argv):
                    raise CfgError(f"--{name} requires a value", flag="--" + name)
                flags[name] = argv[i + 1]
                i += 2
                matched = True
                break
            if item.startswith("--" + name + "="):
                flags[name] = item.split("=", 1)[1]
                i += 1
                matched = True
                break
        if matched:
            continue
        if item.startswith("-") and item != "-":
            raise CfgError(f"unknown global flag {item!r}", flag=item)
        break
    assignments = {}
    for token in flags.get("env", ()):
        name, sep, value = token.partition("=")
        if not sep or not _ENV_NAME_RE.fullmatch(name):
            raise CfgError(f"invalid --env assignment {token!r} (expected "
                           f"NAME=value)", flag="--env", value=token)
        assignments[name] = value
    flags["env-assignments"] = assignments
    if "store-timeout" in flags:
        raw = flags["store-timeout"]
        try:
            seconds = parse_duration_value(raw)
        except ParseError:
            seconds = 0
        if not seconds > 0:
            raise CfgError(f"invalid --store-timeout {raw!r} (expected a "
                           "strictly positive duration such as 5s or 1m30s)",
                           flag="--store-timeout", value=raw)
        STORE_TIMEOUT[0] = float(seconds)
    if "store-retries" in flags:
        raw = flags["store-retries"]
        if not re.fullmatch(r"[0-9]+", raw):
            raise CfgError(f"invalid --store-retries {raw!r} (expected a "
                           "non-negative decimal integer)",
                           flag="--store-retries", value=raw)
        STORE_RETRIES[0] = int(raw)
    if "error-format" in flags and flags["error-format"] not in ERROR_FORMATS:
        raise CfgError(f"invalid --error-format {flags['error-format']!r} "
                       f"(expected one of {', '.join(ERROR_FORMATS)})")
    return flags, argv[i:]


def check_output_flags(flags, watch):
    """Validate --format/--output/--env-export; return (format, output)."""
    fmt = flags.get("format", "json")
    if fmt not in FORMATS:
        raise CfgError(f"unsupported --format {fmt!r} "
                       f"(expected one of {', '.join(FORMATS)})",
                       flag="--format", value=fmt)
    if flags.get("env-export") and fmt != "env":
        raise CfgError("--env-export requires --format env", flag="--env-export")
    output = flags.get("output")
    if watch:
        if fmt != "json":
            raise CfgError(f"--format {fmt} cannot be used with --watch")
        if output is not None:
            raise CfgError("--output cannot be used with --watch")
    if output is not None:
        if output == "":
            raise CfgError("--output requires a non-empty path",
                           flag="--output", value=output)
        parent = os.path.dirname(os.path.abspath(output))
        if not os.path.isdir(parent):
            raise CfgError(f"output directory {parent!r} does not exist",
                           flag="--output", value=output)
        if os.path.isdir(output):
            raise CfgError(f"output path {output!r} is a directory",
                           flag="--output", value=output)
    return fmt, output


_ENV_KEEP = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def env_key(name):
    out = []
    for c in name:
        if "a" <= c <= "z":
            c = chr(ord(c) - 32)
        out.append(c if c in _ENV_KEEP else "_")
    return "".join(out)


def check_env_keys(schema):
    owners = {}
    for path, _ in schema:
        name = dotted(path)
        key = env_key(name)
        if key in owners:
            raise CfgError(
                f"parameters {owners[key]!r} and {name!r} both map to "
                f"environment key {key!r}", paths=[owners[key], name],
            )
        owners[key] = name


def env_text(params, export):
    prefix = "export " if export else ""
    rows = sorted(
        (env_key(p.name).encode("utf-8"), render(p.type, p.effective()))
        for p in params if p.resolved
    )
    return "".join(f"{prefix}{k.decode('utf-8')}={v}\n" for k, v in rows)


def flat_text(params):
    return "{" + ",".join(
        json.dumps(p.name) + ":" + to_json(Leaf(p.type, p.effective()), compact=True)
        for p in params if p.resolved
    ) + "}\n"


def explain_value(param, value):
    if isinstance(value, Pending):
        return MASK if param.type == "redacted" else value.text
    return render(param.type, value)


def explain_entry(param, stores):
    decl = param.decl
    consulted = [s for s in param.order if s in decl]
    provided = [s for s in consulted if s in param.layers]
    source = param.effective_source()
    keys = {}
    for field in ("primary-store", "secondary-store"):
        if field in decl:
            store = stores.get(field)
            keys[field] = store.compose(decl[field]) if store else decl[field]
    return {
        "type": param.type,
        "source": source,
        "value": None if source is None else render(param.type, param.effective()),
        "consulted": consulted,
        "provided": provided,
        "values": {s: explain_value(param, param.layers[s]) for s in provided},
        "keys": keys,
    }


def explain_text(params, stores):
    return json.dumps({p.name: explain_entry(p, stores) for p in params},
                      separators=(",", ":")) + "\n"


def main(argv):
    _ERROR_FORMAT[0] = scan_error_format(argv[1:])
    try:
        flags, rest = parse_global_flags(argv[1:])
        LEGACY_LISTS[0] = bool(flags.get("legacy-lists"))
        if not rest:
            if _ERROR_FORMAT[0] == "json":
                raise CfgError("missing schema argument; " + USAGE)
            print(USAGE, file=sys.stderr)
            return 2
        watch = flags.get("watch", False)
        migrate = flags.get("migrate-schema", False)
        if migrate:
            for name in ("watch", "output", "print-priority", "explain"):
                if name in flags:
                    raise CfgError(
                        f"--migrate-schema cannot be used with --{name}")
            if flags.get("format", "json") != "json":
                raise CfgError(f"--migrate-schema cannot be used with "
                               f"--format {flags['format']}")
        if flags.get("check"):
            for name in ("watch", "output", "print-priority", "explain",
                         "migrate-schema"):
                if name in flags:
                    raise CfgError(f"--check cannot be used with --{name}")
            if flags.get("format", "json") != "json":
                raise CfgError(f"--check cannot be used with "
                               f"--format {flags['format']}")
        order = PRIORITY
        if "priority" in flags:
            if flags.get("legacy-priority"):
                raise CfgError(
                    "--priority and --legacy-priority cannot be combined")
            try:
                order = check_order(flags["priority"].split(","))
            except ValueError as exc:
                raise CfgError(f"invalid --priority: {exc}",
                               flag="--priority", value=flags["priority"])
        elif flags.get("legacy-priority"):
            order = LEGACY_PRIORITY
        if flags.get("print-priority"):
            if watch:
                raise CfgError("--print-priority cannot be used with --watch")
            if "output" in flags:
                raise CfgError("--print-priority cannot be used with --output")
            if flags.get("format", "json") != "json":
                raise CfgError(
                    f"--print-priority cannot be used with --format "
                    f"{flags['format']}")
        explain = flags.get("explain", False)
        if "explain-path" in flags and not explain:
            raise CfgError("--explain-path requires --explain",
                           flag="--explain-path")
        if explain:
            if watch:
                raise CfgError("--explain cannot be used with --watch")
            if flags.get("print-priority"):
                raise CfgError("--explain cannot be used with --print-priority")
            if flags.get("format", "json") != "json":
                raise CfgError(
                    f"--explain cannot be used with --format {flags['format']}")
        if ("secondary-store-key-prefix" in flags
                and "secondary-store-key-separator" not in flags):
            raise CfgError(
                "--secondary-store-key-prefix requires "
                "--secondary-store-key-separator",
                flag="--secondary-store-key-prefix",
            )
        fmt, output = check_output_flags(flags, watch)
        if "float-precision" in flags:
            fp = flags["float-precision"]
            if not (_PRECISION_RE.match(fp) and 1 <= int(fp) <= 15):
                raise CfgError(
                    f"invalid --float-precision {fp!r} (expected an integer "
                    f"from 1 to 15)", flag="--float-precision", value=fp)
            FLOAT_PRECISION[0] = int(fp)
        if flags.get("check"):
            try:
                doc = read_schema_document(rest[0])
            except CfgError as exc:
                raise as_code(exc, "SCHEMA")
            result = check_document(doc)
            sys.stdout.write(json.dumps(result, separators=(",", ":"),
                                        ensure_ascii=False) + "\n")
            sys.stdout.flush()
            return 0 if result["valid"] else 3
        try:
            schema = load_schema(rest[0])
        except CfgError as exc:
            raise as_code(exc, "SCHEMA")
        names = [dotted(p) for p, _ in schema]

        def selects(sel, name):
            return name == sel or name.startswith(sel + ".")

        for field in ("optional", "require", "explain-path"):
            for sel in flags.get(field, ()):
                if not any(selects(sel, n) for n in names):
                    raise CfgError(
                        f"--{field} path {sel!r} selects no parameter",
                        flag="--" + field, value=sel)
        if migrate:
            sys.stdout.write(json.dumps(migrate_document(schema),
                                        separators=(",", ":"),
                                        ensure_ascii=False) + "\n")
            sys.stdout.flush()
            return 0
        req_paths = flags.get("require", ())
        opt_paths = flags.get("optional", ())
        allow = flags.get("allow-unresolved", False)

        def is_required(name, decl):
            if any(selects(s, name) for s in req_paths):
                return True
            if allow or any(selects(s, name) for s in opt_paths):
                return False
            return decl.get("required", True)

        if flags.get("print-priority"):
            text = "{" + ",".join(
                json.dumps(dotted(path)) + ":"
                + json.dumps(list(effective_order(decl, order)),
                             separators=(",", ":"))
                for path, decl in schema
            ) + "}\n"
            sys.stdout.write(text)
            return 0
        if fmt == "env":
            try:
                check_env_keys(schema)
            except CfgError as exc:
                raise as_code(exc, "SCHEMA")
        ENV[0] = EnvLookup(
            prefix=flags.get("env-prefix", ""),
            assignments=flags["env-assignments"],
            use_process=not flags.get("ignore-environment", False),
            files=[read_env_file(f) for f in flags.get("env-file", ())],
            fallback=flags.get("env-fallback", False))
        cli = parse_cli_args(rest[1:], schema, flags.get("strict-args", False))
        stores = {}
        makers = {
            "primary-store": lambda url: PrimaryStore(
                url, flags.get("primary-store-prefix")),
            "secondary-store": lambda url: SecondaryStore(
                url, flags.get("secondary-store-key-prefix"),
                flags.get("secondary-store-key-separator")),
        }
        for field, cls in makers.items():
            if field in flags:
                if not flags[field]:
                    raise CfgError(f"--{field} requires a non-empty base URL")
                stores[field] = cls(flags[field])
        for path, decl in schema:
            for field in makers:
                if field in decl and field not in stores:
                    kind = field.split("-")[0]
                    needs = [dotted(p) for p, d in schema if field in d]
                    raise CfgError(
                        f"{kind} store is not configured (--{field}) but "
                        "required by parameter(s): " + ", ".join(needs),
                        path=dotted(path), source=field,
                    )
        for field, store in stores.items():
            store.declarers = {}
            for path, decl in schema:
                if field in decl:
                    store.declarers.setdefault(
                        store.compose(decl[field]), []).append(dotted(path))
            if field == "secondary-store":
                store.batch_keys = list(store.declarers)
        interval = DEFAULT_POLL_INTERVAL
        poll_secondary = watch and "secondary-store" in stores
        if poll_secondary:
            if "secondary-store-poll-interval" in flags:
                raw_interval = flags["secondary-store-poll-interval"]
                try:
                    interval = parse_duration(raw_interval)
                except CfgError as exc:
                    raise as_code(exc, "USAGE",
                                  flag="--secondary-store-poll-interval",
                                  value=raw_interval)
                if not interval > 0:
                    raise CfgError(
                        "--secondary-store-poll-interval must be strictly "
                        "positive", flag="--secondary-store-poll-interval",
                        value=raw_interval)
            else:
                raise CfgError(
                    "watch mode with a secondary store requires a poll "
                    "interval (--secondary-store-poll-interval)")
            if not any("secondary-store" in d for _, d in schema):
                raise CfgError(
                    "watch mode with --secondary-store requires at least one "
                    "parameter declaring a 'secondary-store' key"
                )
        params = resolve_params(schema, cli, stores, order, is_required)
        config = build_config(schema, params,
                              prune=flags.get("prune-empty-groups", False))
        for param in params:
            source = param.effective_source()
            if "deprecated" in param.decl and source not in (None, "default"):
                warn(f"parameter {param.name!r} is "
                     f"deprecated: {param.decl['deprecated']}")
        sys.stderr.flush()
    except CfgError as exc:
        return report(exc)
    if not watch:
        if explain:
            sel = flags.get("explain-path", ())
            text = explain_text(
                [p for p in params
                 if not sel or any(selects(s, p.name) for s in sel)],
                stores)
        elif fmt == "env":
            text = env_text(params, flags.get("env-export", False))
        elif fmt == "flat":
            text = flat_text(params)
        else:
            text = to_json(config) + "\n"
        if output is None:
            sys.stdout.write(text)
            return 0
        try:
            with open(output, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        except OSError as exc:
            return report(CfgError(
                f"cannot write output file {output!r}: {exc.strerror or exc}",
                flag="--output", value=output))
        return 0

    for param in params:
        if param.resolved:
            change_event(param, None, param.effective())
    with _OUT_LOCK:
        sys.stdout.write(to_json(config, compact=True) + "\n")
        sys.stdout.flush()

    derived = Derived(params, getattr(schema, "interp", {}), is_required)
    watch_prim = "primary-store" in stores and any(
        "primary-store" in p.decl for p in params
    )
    if poll_secondary:
        t = threading.Thread(
            target=watch_secondary,
            args=(stores["secondary-store"], params, interval, derived),
            daemon=True,
        )
        t.start()
    try:
        if watch_prim:
            watch_primary(stores["primary-store"], params, derived)
        elif poll_secondary:
            while True:
                time.sleep(3600)
    except CfgError as exc:
        status = report(as_code(exc, "STORE", source="primary-store"))
        os._exit(status)
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
