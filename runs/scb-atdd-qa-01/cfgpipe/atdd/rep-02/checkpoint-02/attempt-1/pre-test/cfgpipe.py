#!/usr/bin/env python3
"""cfgpipe - resolve configuration parameters from local sources.

Usage: python cfgpipe.py <schema-file> [arg-candidates...]

Each parameter's declared sources are consulted in the order default, env,
file, arg; every provided value is parsed (a parse failure halts resolution
immediately) and later sources override earlier ones, so arg ends up with the
highest priority. Resolved values are written to stdout as a JSON object of
strings.
"""
import json
import os
import re
import sys

TYPES = ("string", "integer", "float", "boolean")
SOURCE_FIELDS = ("default", "env", "file", "arg")
# Consultation order: later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "arg")

_INT_RE = re.compile(r"[+-]?[0-9]+")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_TRUE = {"true", "t", "1", "yes", "y", "on"}
_FALSE = {"false", "f", "0", "no", "n", "off"}
_ARG_RE = re.compile(r"--?([^=\-][^=]*)=(.*)", re.DOTALL)


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ---------------------------------------------------------------- schema


def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError(f"schema error: duplicate key {key!r}")
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    except UnicodeDecodeError as exc:
        raise CfgError(f"cannot decode schema file {path!r}: {exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CfgError(f"invalid JSON in schema file {path!r}: {exc}")
    validate_schema(schema)
    return schema


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise CfgError("schema error: root must be a JSON object")
    for name, decl in schema.items():
        if not isinstance(decl, dict):
            raise CfgError(f"schema error: parameter {name!r} must be an object")
        if "type" not in decl:
            raise CfgError(f"schema error: parameter {name!r} is missing required field 'type'")
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in TYPES:
            raise CfgError(
                f"schema error: parameter {name!r} has unsupported type {ptype!r} "
                f"(expected one of {', '.join(TYPES)})"
            )
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError(
                    f"schema error: parameter {name!r} field {field!r} must be a string"
                )


# ---------------------------------------------------------------- types


def parse_value(ptype, raw):
    if ptype == "string":
        return raw
    text = raw.strip()
    if ptype == "integer":
        if not _INT_RE.fullmatch(text):
            raise ParseError(f"{raw!r} is not a valid decimal integer")
        return str(int(text))
    if ptype == "float":
        if not _FLOAT_RE.fullmatch(text):
            raise ParseError(f"{raw!r} is not a valid float")
        return repr(float(text))
    if ptype == "boolean":
        low = raw.lower()
        if low in _TRUE:
            return "true"
        if low in _FALSE:
            return "false"
        raise ParseError(f"{raw!r} is not a valid boolean")
    raise ParseError(f"unsupported type {ptype!r}")


# ---------------------------------------------------------------- sources


def parse_args(argv):
    """Map arg name -> value for --name=value / -name=value; last wins."""
    values = {}
    for item in argv:
        m = _ARG_RE.fullmatch(item)
        if m:
            values[m.group(1)] = m.group(2)
    return values


def read_file_source(path):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace").strip()
    return text or None


def raw_from_source(source, decl, args):
    key = decl[source]
    if source == "arg":
        return args.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "env":
        return os.environ.get(key)
    return key  # default


def resolve(schema, args):
    resolved = {}
    unresolved = []
    for name, decl in schema.items():
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = raw_from_source(source, decl, args)
            if raw is None:
                continue
            try:
                resolved[name] = parse_value(decl["type"], raw)
            except ParseError as exc:
                raise CfgError(
                    f"parse error: parameter {name!r} from source {source!r} "
                    f"(type {decl['type']}): {exc}"
                )
            found = True
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return resolved


# ---------------------------------------------------------------- main


def main(argv):
    if len(argv) < 1:
        print("usage: cfgpipe.py <schema-file> [arg-candidates...]", file=sys.stderr)
        return 2
    try:
        schema = load_schema(argv[0])
        result = resolve(schema, parse_args(argv[1:]))
    except CfgError as exc:
        print(f"cfgpipe: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
