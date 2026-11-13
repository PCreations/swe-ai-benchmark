#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver."""
import json
import os
import re
import sys

TYPES = ("string", "integer", "float", "boolean")
SOURCE_FIELDS = ("default", "env", "file", "arg")
# Resolution priority, highest first (arg overrides file overrides env overrides default).
RESOLUTION_ORDER = ("arg", "file", "env", "default")

INT_RE = re.compile(r"^[+-]?[0-9]+$")
FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
TRUE_VALUES = {"true", "t", "yes", "y", "on", "1"}
FALSE_VALUES = {"false", "f", "no", "n", "off", "0"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


def fail(msg):
    sys.stderr.write("cfgpipe: error: %s\n" % msg)
    sys.exit(1)


def _no_dup_pairs(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise CfgError("duplicate key %r in schema" % k)
        obj[k] = v
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema file not found: %s" % path)
    except (IsADirectoryError, PermissionError, OSError, UnicodeDecodeError) as exc:
        raise CfgError("cannot read schema file %s: %s" % (path, exc))
    try:
        schema = json.loads(text, object_pairs_hook=_no_dup_pairs)
    except json.JSONDecodeError as exc:
        raise CfgError("invalid JSON in schema file %s: %s" % (path, exc))
    if not isinstance(schema, dict):
        raise CfgError("schema root must be a JSON object")
    for name, decl in schema.items():
        if not isinstance(decl, dict):
            raise CfgError("parameter %r: declaration must be an object" % name)
        if "type" not in decl:
            raise CfgError("parameter %r: missing required field 'type'" % name)
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in TYPES:
            raise CfgError("parameter %r: unsupported type %r (expected one of %s)"
                           % (name, ptype, ", ".join(TYPES)))
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError("parameter %r: source field %r must be a string"
                               % (name, field))
    return schema


def parse_value(ptype, raw):
    if ptype == "string":
        return raw
    s = raw.strip()
    if ptype == "integer":
        if not INT_RE.match(s):
            raise ParseError("%r is not a valid integer" % raw)
        return str(int(s))
    if ptype == "float":
        if not FLOAT_RE.match(s):
            raise ParseError("%r is not a valid float" % raw)
        val = float(s)
        if val != val or val in (float("inf"), float("-inf")):
            raise ParseError("%r is out of range for a float" % raw)
        return repr(val)
    if ptype == "boolean":
        low = s.lower()
        if low in TRUE_VALUES:
            return "true"
        if low in FALSE_VALUES:
            return "false"
        raise ParseError("%r is not a valid boolean" % raw)
    raise ParseError("unknown type %r" % ptype)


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
                raise CfgError("parameter %r: failed to parse value from source %r as %s: %s"
                               % (name, source, ptype, exc))
            found = True
            break
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved


def main(argv):
    if not argv:
        fail("usage: cfgpipe.py <schema-file> [arg-candidates...]")
    try:
        schema = load_schema(argv[0])
        cli = parse_cli_args(argv[1:])
        resolved = resolve(schema, cli)
    except CfgError as exc:
        fail(str(exc))
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
