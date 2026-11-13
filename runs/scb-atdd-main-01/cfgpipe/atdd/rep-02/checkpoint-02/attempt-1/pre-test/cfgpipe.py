#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import math
import os
import re
import sys

SOURCE_ORDER = ("default", "env", "file", "arg")
SOURCE_FIELDS = set(SOURCE_ORDER)
KNOWN_TYPES = ("string", "integer", "float", "boolean")


class CfgError(Exception):
    """Fatal error: reported on stderr, exit non-zero."""


class ParseError(Exception):
    """A raw value could not be parsed against the declared type."""


# ------------------------------------------------------------------ types

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_TRUE = {"true", "1", "yes", "y", "on", "t"}
_FALSE = {"false", "0", "no", "n", "off", "f"}


def parse_string(raw):
    return raw


def parse_integer(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError(f"{raw!r} is not a valid decimal integer")
    return str(int(s))


def parse_float(raw):
    s = raw.strip()
    if not _FLOAT_RE.match(s):
        raise ParseError(f"{raw!r} is not a valid decimal number")
    value = float(s)
    if not math.isfinite(value):
        raise ParseError(f"{raw!r} is out of range for a float")
    return repr(value)


def parse_boolean(raw):
    s = raw.strip().lower()
    if s in _TRUE:
        return "true"
    if s in _FALSE:
        return "false"
    raise ParseError(f"{raw!r} is not a recognized boolean value")


PARSERS = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
}


# ------------------------------------------------------------------ schema

def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CfgError(f"schema: duplicate key {key!r}")
        result[key] = value
    return result


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    except UnicodeDecodeError as exc:
        raise CfgError(f"schema file {path!r} is not valid UTF-8: {exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CfgError(f"schema file {path!r} is not valid JSON: {exc}")
    validate_schema(schema)
    return schema


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise CfgError("schema: root must be a JSON object")
    for name, decl in schema.items():
        if not isinstance(decl, dict):
            raise CfgError(f"schema: parameter {name!r}: declaration must be an object")
        if "type" not in decl:
            raise CfgError(f"schema: parameter {name!r}: missing required field 'type'")
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in PARSERS:
            raise CfgError(
                f"schema: parameter {name!r}: unknown type {ptype!r} "
                f"(expected one of {', '.join(KNOWN_TYPES)})"
            )
        for field in SOURCE_ORDER:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError(
                    f"schema: parameter {name!r}: field {field!r} must be a string"
                )


# ------------------------------------------------------------------ sources

def parse_cli_args(argv):
    """Map arg name -> value for `--name=value` / `-name=value`; last wins."""
    values = {}
    for item in argv:
        if item.startswith("--"):
            body = item[2:]
        elif item.startswith("-"):
            body = item[1:]
        else:
            continue
        if "=" not in body:
            continue
        key, value = body.split("=", 1)
        if key:
            values[key] = value
    return values


def read_file_source(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError):
        return None
    content = content.strip()
    return content if content else None


def lookup_source(source, key, cli_values):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli_values.get(key)
    return None


# ------------------------------------------------------------------ resolution

def resolve(schema, cli_values):
    resolved = {}
    unresolved = []
    for name, decl in schema.items():
        parser = PARSERS[decl["type"]]
        value = None
        for source in SOURCE_ORDER:
            if source not in decl:
                continue
            raw = lookup_source(source, decl[source], cli_values)
            if raw is None:
                continue
            try:
                value = parser(raw)
            except ParseError as exc:
                raise CfgError(
                    f"parameter {name!r}: source {source!r}: "
                    f"cannot parse as {decl['type']}: {exc}"
                )
        if value is None:
            unresolved.append(name)
        else:
            resolved[name] = value
    if unresolved:
        raise CfgError(
            "unresolved parameters: " + ", ".join(unresolved)
        )
    return resolved


def main(argv):
    if not argv:
        raise CfgError("usage: python cfgpipe.py <schema-file> [arg-candidates...]")
    schema = load_schema(argv[0])
    cli_values = parse_cli_args(argv[1:])
    return resolve(schema, cli_values)


if __name__ == "__main__":
    try:
        result = main(sys.argv[1:])
    except CfgError as exc:
        sys.stderr.write(f"cfgpipe: error: {exc}\n")
        sys.exit(1)
    sys.stdout.write(json.dumps(result) + "\n")
    sys.exit(0)
