#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import os
import re
import sys
from decimal import Decimal

SOURCE_FIELDS = ("default", "env", "file", "arg")
# Effective precedence: highest-priority source is consulted first.
RESOLUTION_ORDER = ("arg", "file", "env", "default")


class CfgError(Exception):
    pass


# ------------------------------------------------------------------ types

_INT_RE = re.compile(r"[+-]?[0-9]+")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_TRUE = {"true", "t", "yes", "y", "on", "1"}
_FALSE = {"false", "f", "no", "n", "off", "0"}


def parse_string(raw):
    return raw


def parse_integer(raw):
    if not _INT_RE.fullmatch(raw):
        raise ValueError(f"invalid integer {raw!r}: expected a decimal integer")
    return str(int(raw))


def parse_float(raw):
    if not _FLOAT_RE.fullmatch(raw):
        raise ValueError(f"invalid float {raw!r}: expected a decimal number")
    d = Decimal(raw)
    text = format(d, "f")
    if "." not in text:
        text += ".0"
    if text.startswith("+"):
        text = text[1:]
    return text


def parse_boolean(raw):
    low = raw.lower()
    if low in _TRUE:
        return "true"
    if low in _FALSE:
        return "false"
    raise ValueError(f"invalid boolean {raw!r}: expected true/false")


TYPES = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
}


# ------------------------------------------------------------------ schema

def _reject_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise CfgError(f"schema: duplicate key {key!r}")
        seen[key] = value
    return seen


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_reject_duplicates)
    except ValueError as exc:
        raise CfgError(f"invalid schema JSON in {path!r}: {exc}")
    if not isinstance(schema, dict):
        raise CfgError("schema: root must be a JSON object")
    for name, decl in schema.items():
        if not isinstance(decl, dict):
            raise CfgError(f"schema: parameter {name!r} declaration must be an object")
        if "type" not in decl:
            raise CfgError(f"schema: parameter {name!r} is missing required field 'type'")
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in TYPES:
            raise CfgError(
                f"schema: parameter {name!r} has unsupported type {ptype!r} "
                f"(expected one of {', '.join(TYPES)})"
            )
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError(
                    f"schema: parameter {name!r} field {field!r} must be a string"
                )
    return schema


# ------------------------------------------------------------------ sources

_ARG_RE = re.compile(r"--?([^=]+)=(.*)", re.DOTALL)


def parse_args(candidates):
    values = {}
    for cand in candidates:
        m = _ARG_RE.fullmatch(cand)
        if m:
            values[m.group(1)] = m.group(2)  # last wins
    return values


def read_file_source(path):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError):
        return None
    content = content.strip()
    return content if content else None


def lookup(source, key, args):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return args.get(key)
    return None


def resolve(schema, args):
    result = {}
    unresolved = []
    for name, decl in schema.items():
        parser = TYPES[decl["type"]]
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], args)
            if raw is None:
                continue
            try:
                result[name] = parser(raw)
            except ValueError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"{source!r} as {decl['type']}: {exc}"
                )
            break
        else:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return result


def main(argv):
    if len(argv) < 1:
        print("usage: cfgpipe.py <schema-file> [arg-candidates...]", file=sys.stderr)
        return 2
    try:
        schema = load_schema(argv[0])
        result = resolve(schema, parse_args(argv[1:]))
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
