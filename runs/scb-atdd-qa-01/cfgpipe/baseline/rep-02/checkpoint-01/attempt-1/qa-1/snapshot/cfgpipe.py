#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import math
import os
import re
import sys

SOURCE_FIELDS = ("default", "env", "file", "arg")
# Sources are consulted in priority order default -> env -> file -> arg.
# Every source that provides a value is parsed (a parse failure halts
# resolution immediately); later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "arg")
TYPES = ("string", "integer", "float", "boolean")

TRUE_WORDS = {"true", "t", "yes", "y", "on", "1"}
FALSE_WORDS = {"false", "f", "no", "n", "off", "0"}

INT_RE = re.compile(r"^[+-]?[0-9]+$")
FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ---------------------------------------------------------------- schema

def _no_dup_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema error: duplicate key %r" % key)
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema error: file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as exc:
        raise CfgError("schema error: cannot read %s: %s" % (path, exc))
    try:
        doc = json.loads(text, object_pairs_hook=_no_dup_pairs)
    except ValueError as exc:
        if isinstance(exc, CfgError):
            raise
        raise CfgError("schema error: invalid JSON in %s: %s" % (path, exc))
    if not isinstance(doc, dict):
        raise CfgError("schema error: root must be a JSON object")
    for name, decl in doc.items():
        if not isinstance(decl, dict):
            raise CfgError("schema error: parameter %r: declaration must be an object" % name)
        if "type" not in decl:
            raise CfgError("schema error: parameter %r: missing required field 'type'" % name)
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in TYPES:
            raise CfgError("schema error: parameter %r: unsupported type %s"
                           % (name, json.dumps(ptype)))
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError("schema error: parameter %r: field %r must be a string"
                               % (name, field))
    return doc


# ---------------------------------------------------------------- types

def parse_value(ptype, raw):
    if ptype == "string":
        return raw
    text = raw.strip()
    if ptype == "integer":
        if not INT_RE.match(text):
            raise ParseError("invalid integer %s" % json.dumps(raw))
        return str(int(text))
    if ptype == "float":
        if not FLOAT_RE.match(text):
            raise ParseError("invalid float %s" % json.dumps(raw))
        value = float(text)
        if math.isinf(value) or math.isnan(value):
            raise ParseError("float out of range %s" % json.dumps(raw))
        if value == 0:
            value = 0.0  # normalise -0.0
        return repr(value)
    if ptype == "boolean":
        low = raw.lower()
        if low in TRUE_WORDS:
            return "true"
        if low in FALSE_WORDS:
            return "false"
        raise ParseError("invalid boolean %s" % json.dumps(raw))
    raise ParseError("unsupported type %r" % ptype)


# ---------------------------------------------------------------- sources

def parse_cli_args(args):
    """Return mapping name -> value for --name=value / -name=value (last wins)."""
    result = {}
    for arg in args:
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
    return content if content else None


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
        ptype = decl["type"]
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli)
            if raw is None:
                continue
            try:
                resolved[name] = parse_value(ptype, raw)
            except ParseError as exc:
                raise CfgError("parse error: parameter %r from source %r: %s"
                               % (name, source, exc))
            found = True
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved


def main(argv):
    if len(argv) < 1:
        sys.stderr.write("usage: python cfgpipe.py <schema-file> [arg-candidates...]\n")
        return 2
    try:
        schema = load_schema(argv[0])
        cli = parse_cli_args(argv[1:])
        result = resolve(schema, cli)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
