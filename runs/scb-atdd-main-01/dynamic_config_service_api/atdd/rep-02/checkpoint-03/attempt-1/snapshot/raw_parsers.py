"""Strict parsers turning raw JSON / YAML (1.2 JSON subset) / TOML text into JSON values."""

import datetime
import json
import math
import re

import yaml

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover - older interpreters
    import tomli as tomllib


class ParseError(Exception):
    def __init__(self, message, reason="parse_error", **extra):
        super().__init__(message)
        self.message = message
        self.details = {"reason": reason}
        self.details.update(extra)


# ----------------------------------------------------------------------- JSON


def _reject_constant(name):
    raise ValueError("non-standard JSON constant %s" % name)


def _parse_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


def parse_json_text(text):
    try:
        return json.loads(text, parse_constant=_reject_constant, parse_float=_parse_float)
    except RecursionError:
        raise ParseError("JSON nesting too deep")
    except ValueError as exc:
        raise ParseError("invalid JSON: %s" % exc)


# ----------------------------------------------------------------------- YAML

_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")
_BOOL_TRUE_RE = re.compile(r"^(?:true|True|TRUE)$")
_BOOL_FALSE_RE = re.compile(r"^(?:false|False|FALSE)$")
_INT_RE = re.compile(r"^[-+]?[0-9]+$")
_OCT_RE = re.compile(r"^0o[0-7]+$")
_HEX_RE = re.compile(r"^0x[0-9a-fA-F]+$")
_FLOAT_RE = re.compile(r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$")
_INF_NAN_RE = re.compile(r"^(?:[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$")

_CORE = "tag:yaml.org,2002:"
_ALLOWED_TAGS = {
    _CORE + "str", _CORE + "int", _CORE + "float", _CORE + "bool", _CORE + "null",
    _CORE + "map", _CORE + "seq",
}


def _not_allowed(what, mark=None):
    extra = {}
    if mark is not None:
        extra = {"line": mark.line + 1, "column": mark.column + 1}
    return ParseError("YAML feature not allowed: %s" % what, "yaml_feature_not_allowed",
                      feature=what, **extra)


def _resolve_plain(value):
    if _NULL_RE.match(value):
        return None
    if _BOOL_TRUE_RE.match(value):
        return True
    if _BOOL_FALSE_RE.match(value):
        return False
    if _INT_RE.match(value):
        return int(value, 10)
    if _OCT_RE.match(value):
        return int(value[2:], 8)
    if _HEX_RE.match(value):
        return int(value[2:], 16)
    if _FLOAT_RE.match(value):
        return float(value)
    if _INF_NAN_RE.match(value):
        raise ParseError("YAML value %r is not representable in JSON" % value, "non_json_type")
    return value


def _scalar_value(ev):
    tag = ev.tag
    if tag is not None and tag != "!":
        if tag not in _ALLOWED_TAGS:
            raise _not_allowed("tag %s" % tag, ev.start_mark)
        kind = tag[len(_CORE):]
        if kind == "str":
            return ev.value
        value = _resolve_plain(ev.value)
        expected = {"int": int, "float": (int, float), "bool": bool, "null": type(None)}.get(kind)
        if expected is None or not isinstance(value, expected) or \
                (kind == "int" and isinstance(value, bool)):
            raise ParseError("YAML value %r does not match tag %s" % (ev.value, tag))
        return float(value) if kind == "float" else value
    if ev.implicit[0] and ev.style is None:  # plain scalar
        return _resolve_plain(ev.value)
    return ev.value


class _Builder:
    def __init__(self, events):
        self.events = events
        self.pos = 0

    def next(self):
        ev = self.events[self.pos]
        self.pos += 1
        return ev

    def node(self):
        ev = self.next()
        if isinstance(ev, yaml.AliasEvent):
            raise _not_allowed("alias", ev.start_mark)
        if getattr(ev, "anchor", None) is not None:
            raise _not_allowed("anchor", ev.start_mark)
        if isinstance(ev, yaml.ScalarEvent):
            return _scalar_value(ev), ev
        if isinstance(ev, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            tag = ev.tag
            want = _CORE + ("map" if isinstance(ev, yaml.MappingStartEvent) else "seq")
            if tag is not None and tag != "!" and tag != want:
                raise _not_allowed("tag %s" % tag, ev.start_mark)
        if isinstance(ev, yaml.SequenceStartEvent):
            out = []
            while not isinstance(self.events[self.pos], yaml.SequenceEndEvent):
                out.append(self.node()[0])
            self.pos += 1
            return out, ev
        if isinstance(ev, yaml.MappingStartEvent):
            out = {}
            while not isinstance(self.events[self.pos], yaml.MappingEndEvent):
                kev = self.events[self.pos]
                key, kev = self.node()
                if isinstance(kev, yaml.ScalarEvent) and kev.style is None and \
                        kev.tag is None and kev.value == "<<":
                    raise _not_allowed("merge key", kev.start_mark)
                if not isinstance(key, str):
                    raise ParseError("YAML mapping keys must be strings",
                                     "non_string_key", line=kev.start_mark.line + 1)
                value = self.node()[0]
                if key in out:
                    raise ParseError("duplicate YAML mapping key %r" % key, "duplicate_key")
                out[key] = value
            self.pos += 1
            return out, ev
        raise ParseError("unexpected YAML event %s" % type(ev).__name__)


def parse_yaml_text(text):
    try:
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise ParseError("invalid YAML: %s" % str(exc).replace("\n", " "))
    except RecursionError:
        raise ParseError("YAML nesting too deep")
    docs = []
    b = _Builder(events)
    try:
        while b.pos < len(events):
            ev = events[b.pos]
            if isinstance(ev, yaml.DocumentStartEvent):
                b.pos += 1
                docs.append(b.node()[0])
            else:
                b.pos += 1
    except RecursionError:
        raise ParseError("YAML nesting too deep")
    if len(docs) != 1:
        raise ParseError("YAML input must contain exactly one document")
    return docs[0]


# ----------------------------------------------------------------------- TOML


def _check_toml(value, path):
    if isinstance(value, dict):
        for k, v in value.items():
            _check_toml(v, path + [k])
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _check_toml(v, path + [i])
    elif isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        pointer = "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path)
        raise ParseError("TOML value at %s is a date/time; provide it as a string" % pointer,
                         "non_json_type", path=pointer)
    elif isinstance(value, float) and not math.isfinite(value):
        pointer = "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path)
        raise ParseError("TOML value at %s is not representable in JSON" % pointer,
                         "non_json_type", path=pointer)


def parse_toml_text(text):
    try:
        value = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ParseError("invalid TOML: %s" % exc)
    except RecursionError:
        raise ParseError("TOML nesting too deep")
    _check_toml(value, [])
    return value


# --------------------------------------------------------------------- common


def normalize(value):
    """Canonicalize parsed values: integral floats become ints."""
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ParseError("number is not representable in JSON", "non_json_type")
        if value.is_integer() and abs(value) < 2 ** 53:
            return int(value)
    return value


PARSERS = {"json": parse_json_text, "yaml": parse_yaml_text, "toml": parse_toml_text}


def parse_raw(text, fmt, allowed):
    """Parse `text` in `fmt`; raises KeyError for unsupported formats."""
    if fmt not in allowed:
        raise KeyError(fmt)
    if text.startswith("﻿"):
        text = text[1:]
    return normalize(PARSERS[fmt](text))
