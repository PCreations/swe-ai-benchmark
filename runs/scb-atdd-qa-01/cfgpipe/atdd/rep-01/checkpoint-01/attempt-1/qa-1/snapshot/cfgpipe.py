"""cfgpipe - resolve configuration parameters from local sources."""

import json
import os
import re
import sys

TYPES = ("string", "integer", "float", "boolean")
SOURCE_FIELDS = ("default", "env", "file", "arg")
# Sources are consulted in priority order default, env, file, arg. Every source
# that provides a value is parsed; a parse failure halts resolution immediately,
# and a later source's valid value overrides an earlier one.
RESOLUTION_ORDER = ("default", "env", "file", "arg")

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")
_TRUE = {"true", "t", "1", "yes", "y", "on"}
_FALSE = {"false", "f", "0", "no", "n", "off"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ---------- type parsing ----------

def parse_value(type_name, raw):
    if type_name == "string":
        return raw
    if type_name == "integer":
        if not _INT_RE.match(raw):
            raise ParseError(f"invalid integer {raw!r}")
        return str(int(raw))
    if type_name == "float":
        if not _FLOAT_RE.match(raw):
            raise ParseError(f"invalid float {raw!r}")
        return repr(float(raw))
    if type_name == "boolean":
        low = raw.lower()
        if low in _TRUE:
            return "true"
        if low in _FALSE:
            return "false"
        raise ParseError(f"invalid boolean {raw!r}")
    raise ParseError(f"unknown type {type_name!r}")


# ---------- schema loading ----------

def _no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise CfgError(f"duplicate key {key!r} in schema")
        seen[key] = value
    return seen


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CfgError(f"invalid schema JSON in {path!r}: {exc}")
    if not isinstance(schema, dict):
        raise CfgError("schema root must be a JSON object")
    for name, decl in schema.items():
        if not isinstance(decl, dict):
            raise CfgError(f"parameter {name!r}: declaration must be an object")
        if "type" not in decl:
            raise CfgError(f"parameter {name!r}: missing required field 'type'")
        if decl["type"] not in TYPES:
            raise CfgError(f"parameter {name!r}: unsupported type {decl['type']!r}")
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError(f"parameter {name!r}: field {field!r} must be a string")
    return schema


# ---------- sources ----------

def parse_cli_args(argv):
    """Map arg name -> value; last occurrence wins."""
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
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError):
        return None
    content = content.strip()
    return content if content else None


def lookup(source, key, cli_values):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli_values.get(key)
    return None


def resolve(schema, cli_values):
    resolved = {}
    unresolved = []
    for name, decl in schema.items():
        value = None
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli_values)
            if raw is None:
                continue
            try:
                value = parse_value(decl["type"], raw)
            except ParseError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"'{source}' as {decl['type']}: {exc}"
                )
        if value is None:
            unresolved.append(name)
        else:
            resolved[name] = value
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return resolved


def main(argv):
    if not argv:
        print("usage: cfgpipe.py <schema-file> [arg-candidates...]", file=sys.stderr)
        return 2
    try:
        schema = load_schema(argv[0])
        result = resolve(schema, parse_cli_args(argv[1:]))
    except CfgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
