"""Deterministic, safe parsing of raw JSON / YAML (1.2 core subset) / TOML text."""

import datetime
import json
import math
import re

import tomli
import yaml


class RawParseError(Exception):
    def __init__(self, message, reason, **extra):
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.extra = extra


# --------------------------------------------------------------------------
# JSON
# --------------------------------------------------------------------------

def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


def parse_json_text(text):
    if text.startswith("﻿"):
        text = text[1:]
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise RawParseError("raw content is not valid JSON: %s" % exc, "parse_error")


# --------------------------------------------------------------------------
# YAML (1.2 core schema, JSON-compatible subset)
# --------------------------------------------------------------------------

_Y_NULL = re.compile(r"^(?:~|null|Null|NULL|)$")
_Y_TRUE = re.compile(r"^(?:true|True|TRUE)$")
_Y_FALSE = re.compile(r"^(?:false|False|FALSE)$")
_Y_INT10 = re.compile(r"^[-+]?[0-9]+$")
_Y_INT8 = re.compile(r"^0o[0-7]+$")
_Y_INT16 = re.compile(r"^0x[0-9a-fA-F]+$")
_Y_FLOAT = re.compile(r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$")
_Y_INF = re.compile(r"^[-+]?\.(?:inf|Inf|INF)$")
_Y_NAN = re.compile(r"^\.(?:nan|NaN|NAN)$")

_CORE = "tag:yaml.org,2002:"
_ALLOWED_TAGS = {_CORE + t for t in ("str", "int", "float", "bool", "null", "map", "seq")}


def _not_allowed(message, **extra):
    return RawParseError(message, "yaml_feature_not_allowed", **extra)


def _resolve_plain(value):
    if _Y_NULL.match(value):
        return None
    if _Y_TRUE.match(value):
        return True
    if _Y_FALSE.match(value):
        return False
    if _Y_INT10.match(value):
        return int(value)
    if _Y_INT8.match(value):
        return int(value[2:], 8)
    if _Y_INT16.match(value):
        return int(value[2:], 16)
    if _Y_FLOAT.match(value):
        return _finite(float(value))
    if _Y_INF.match(value) or _Y_NAN.match(value):
        raise RawParseError("non-finite numbers are not representable in JSON", "non_json_type")
    return value


def _finite(f):
    if not math.isfinite(f):
        raise RawParseError("non-finite numbers are not representable in JSON", "non_json_type")
    return f


def _scalar(event):
    tag = event.tag
    plain = event.style is None or event.style == ""
    if tag is not None and tag != "!":
        if tag not in _ALLOWED_TAGS:
            raise _not_allowed("YAML tag not allowed: %s" % tag, feature="tag", tag=tag)
        v = event.value
        kind = tag[len(_CORE):]
        try:
            if kind == "str":
                return v
            if kind == "null":
                if _Y_NULL.match(v):
                    return None
            elif kind == "bool":
                if _Y_TRUE.match(v):
                    return True
                if _Y_FALSE.match(v):
                    return False
            elif kind == "int":
                r = _resolve_plain(v)
                if isinstance(r, int) and not isinstance(r, bool):
                    return r
            elif kind == "float":
                r = _resolve_plain(v)
                if isinstance(r, (int, float)) and not isinstance(r, bool):
                    return float(r)
        except RawParseError:
            raise
        raise RawParseError("value %r does not match tag %s" % (v, tag), "parse_error")
    if tag == "!" or not plain:
        return event.value
    return _resolve_plain(event.value)


def parse_yaml_text(text):
    try:
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise RawParseError("raw content is not valid YAML: %s" % exc, "parse_error")

    docs = []
    stack = []  # entries: [container, pending_key_or_marker]
    _NOKEY = object()

    def add(value, is_scalar_key_candidate=False):
        if not stack:
            docs.append(value)
            return
        top = stack[-1]
        container = top[0]
        if isinstance(container, list):
            container.append(value)
            return
        if top[1] is _NOKEY:
            if not isinstance(value, str):
                raise _not_allowed("YAML mapping keys must be strings", feature="non_string_key")
            if value == "<<" and is_scalar_key_candidate:
                raise _not_allowed("YAML merge keys are not allowed", feature="merge_key")
            if value in container:
                raise RawParseError("duplicate mapping key: %s" % value, "duplicate_key", key=value)
            top[1] = value
        else:
            container[top[1]] = value
            top[1] = _NOKEY

    for ev in events:
        anchor = getattr(ev, "anchor", None)
        if isinstance(ev, yaml.AliasEvent):
            raise _not_allowed("YAML aliases are not allowed", feature="alias")
        if anchor is not None:
            raise _not_allowed("YAML anchors are not allowed", feature="anchor")
        if isinstance(ev, yaml.ScalarEvent):
            plain = ev.style is None or ev.style == ""
            add(_scalar(ev), is_scalar_key_candidate=plain and ev.tag is None)
        elif isinstance(ev, yaml.MappingStartEvent):
            if ev.tag is not None and ev.tag not in ("!", _CORE + "map"):
                raise _not_allowed("YAML tag not allowed: %s" % ev.tag, feature="tag", tag=ev.tag)
            stack.append([{}, _NOKEY])
        elif isinstance(ev, yaml.SequenceStartEvent):
            if ev.tag is not None and ev.tag not in ("!", _CORE + "seq"):
                raise _not_allowed("YAML tag not allowed: %s" % ev.tag, feature="tag", tag=ev.tag)
            stack.append([[], None])
        elif isinstance(ev, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            container = stack.pop()[0]
            add(container)
        elif isinstance(ev, yaml.DocumentStartEvent):
            if ev.tags:
                raise _not_allowed("YAML %TAG directives are not allowed", feature="tag_directive")
    if len(docs) > 1:
        raise RawParseError("multiple YAML documents are not allowed", "multiple_documents")
    return docs[0] if docs else None


# --------------------------------------------------------------------------
# TOML
# --------------------------------------------------------------------------

def _check_toml(value, path):
    if isinstance(value, dict):
        for k, v in value.items():
            _check_toml(v, path + [k])
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _check_toml(v, path + [i])
    elif isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        raise RawParseError(
            "TOML date/time values are not JSON types; provide them as strings",
            "non_json_type", path="".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path),
        )
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise RawParseError("non-finite numbers are not representable in JSON", "non_json_type")


def parse_toml_text(text):
    try:
        data = tomli.loads(text)
    except (tomli.TOMLDecodeError, ValueError, RecursionError) as exc:
        raise RawParseError("raw content is not valid TOML: %s" % exc, "parse_error")
    _check_toml(data, [])
    return data


PARSERS = {
    "json": parse_json_text,
    "yaml": parse_yaml_text,
    "toml": parse_toml_text,
}
