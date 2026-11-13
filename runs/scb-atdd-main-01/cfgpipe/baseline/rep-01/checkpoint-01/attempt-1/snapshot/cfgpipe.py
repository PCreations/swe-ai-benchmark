#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import os
import re
import sys

SOURCE_FIELDS = ("default", "env", "file", "arg")
# Sources are consulted from highest to lowest precedence; the first one that
# provides a value wins (default is the lowest-precedence fallback).
LOOKUP_ORDER = ("arg", "file", "env", "default")
TYPES = ("string", "integer", "float", "boolean")

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_TRUE = {"true", "t", "yes", "y", "on", "1"}
_FALSE = {"false", "f", "no", "n", "off", "0"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Type parsing
# --------------------------------------------------------------------------

def parse_string(raw):
    return raw


def parse_integer(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid integer %s" % json.dumps(raw))
    return str(int(s))


def parse_float(raw):
    s = raw.strip()
    if not _FLOAT_RE.match(s):
        raise ParseError("invalid float %s" % json.dumps(raw))
    value = float(s)
    if value != value or value in (float("inf"), float("-inf")):
        raise ParseError("float out of range %s" % json.dumps(raw))
    return repr(value)


def parse_boolean(raw):
    s = raw.strip().lower()
    if s in _TRUE:
        return "true"
    if s in _FALSE:
        return "false"
    raise ParseError("invalid boolean %s" % json.dumps(raw))


PARSERS = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
}


# --------------------------------------------------------------------------
# Schema loading / validation
# --------------------------------------------------------------------------

def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema: duplicate key %s" % json.dumps(key))
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as exc:
        raise CfgError("cannot read schema file %s: %s" % (path, exc))
    try:
        schema = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise CfgError("invalid schema JSON in %s: %s" % (path, exc))
        raise
    if not isinstance(schema, dict):
        raise CfgError("schema root must be a JSON object")
    validate_schema(schema)
    return schema


def validate_schema(schema):
    for name, decl in schema.items():
        if not isinstance(decl, dict):
            raise CfgError("schema: parameter %r must be an object" % name)
        if "type" not in decl:
            raise CfgError("schema: parameter %r is missing required field 'type'" % name)
        ptype = decl["type"]
        if not isinstance(ptype, str):
            raise CfgError("schema: parameter %r field 'type' must be a string" % name)
        if ptype not in TYPES:
            raise CfgError("schema: parameter %r has unknown type %r" % (name, ptype))
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError(
                    "schema: parameter %r source field %r must be a string" % (name, field)
                )


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def parse_cli_args(argv):
    """Return mapping name -> value for --name=value / -name=value (last wins)."""
    result = {}
    for arg in argv:
        if arg.startswith("--"):
            body = arg[2:]
        elif arg.startswith("-"):
            body = arg[1:]
        else:
            continue
        if "=" not in body:
            continue
        name, value = body.split("=", 1)
        if name:
            result[name] = value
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


def lookup(source, key, cli):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli.get(key)
    return None


def resolve(schema, cli):
    resolved = {}
    unresolved = []
    for name, decl in schema.items():
        parser = PARSERS[decl["type"]]
        found = False
        for source in LOOKUP_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli)
            if raw is None:
                continue
            try:
                resolved[name] = parser(raw)
            except ParseError as exc:
                raise CfgError(
                    "parameter %r: failed to parse value from source '%s' as %s: %s"
                    % (name, source, decl["type"], exc)
                )
            found = True
            break
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved


def main(argv):
    if len(argv) < 1:
        sys.stderr.write("usage: cfgpipe.py <schema-file> [arg-candidates...]\n")
        return 2
    try:
        schema = load_schema(argv[0])
        cli = parse_cli_args(argv[1:])
        resolved = resolve(schema, cli)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
