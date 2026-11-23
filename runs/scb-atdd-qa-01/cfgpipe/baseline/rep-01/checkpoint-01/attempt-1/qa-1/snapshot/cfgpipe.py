#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import math
import os
import re
import sys

SOURCE_FIELDS = ("default", "env", "file", "arg")
# Sources are consulted in this order. Every provided value is parsed (a parse
# failure halts resolution immediately); later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "arg")
KNOWN_FIELDS = ("type",) + SOURCE_FIELDS
TYPES = ("string", "integer", "float", "boolean")

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_TRUE = {"true", "t", "yes", "y", "on", "1"}
_FALSE = {"false", "f", "no", "n", "off", "0"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ---------------------------------------------------------------- types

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
    try:
        value = float(s)
    except (ValueError, OverflowError):
        raise ParseError("invalid float %s" % json.dumps(raw))
    if math.isinf(value) or math.isnan(value):
        raise ParseError("float out of range %s" % json.dumps(raw))
    return repr(value)


def parse_boolean(raw):
    if raw != raw.strip():
        raise ParseError("invalid boolean %s" % json.dumps(raw))
    s = raw.lower()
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


# ---------------------------------------------------------------- schema

def _reject_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema error: duplicate key %s" % json.dumps(key))
        obj[key] = value
    return obj


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema error: file not found: %s" % path)
    except IsADirectoryError:
        raise CfgError("schema error: not a regular file: %s" % path)
    except (OSError, UnicodeDecodeError) as exc:
        raise CfgError("schema error: cannot read %s: %s" % (path, exc))

    try:
        doc = json.loads(text, object_pairs_hook=_reject_duplicates,
                         parse_constant=_reject_constant)
    except CfgError:
        raise
    except ValueError as exc:
        raise CfgError("schema error: invalid JSON in %s: %s" % (path, exc))

    if not isinstance(doc, dict):
        raise CfgError("schema error: root must be a JSON object")

    for name, decl in doc.items():
        if not isinstance(decl, dict):
            raise CfgError("schema error: parameter %s: declaration must be an object"
                           % json.dumps(name))
        if "type" not in decl:
            raise CfgError("schema error: parameter %s: missing required field \"type\""
                           % json.dumps(name))
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in TYPES:
            raise CfgError("schema error: parameter %s: unsupported type %s"
                           % (json.dumps(name), json.dumps(ptype)))
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError("schema error: parameter %s: field %s must be a string"
                               % (json.dumps(name), json.dumps(field)))
    return doc


# ---------------------------------------------------------------- sources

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
        if not name:
            continue
        result[name] = value
    return result


def read_file_source(path):
    if not path:
        return None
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


def lookup(source, ref, cli):
    if source == "default":
        return ref
    if source == "env":
        return os.environ.get(ref)
    if source == "file":
        return read_file_source(ref)
    if source == "arg":
        return cli.get(ref)
    return None


def resolve(schema, cli):
    resolved = {}
    unresolved = []
    for name, decl in schema.items():
        parser = PARSERS[decl["type"]]
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli)
            if raw is None:
                continue
            try:
                resolved[name] = parser(raw)
            except ParseError as exc:
                raise CfgError("parse error: parameter %s: source %s: %s"
                               % (json.dumps(name), source, exc))
            found = True
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s"
                       % ", ".join(json.dumps(n) for n in unresolved))
    return resolved


# ---------------------------------------------------------------- main

def main(argv):
    if len(argv) < 1:
        sys.stderr.write("usage: python cfgpipe.py <schema-file> [arg-candidates...]\n")
        return 2
    try:
        schema = load_schema(argv[0])
        cli = parse_cli_args(argv[1:])
        resolved = resolve(schema, cli)
    except CfgError as exc:
        sys.stderr.write("cfgpipe: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
