"""cfgpipe - command-line configuration resolver."""
import json
import os
import re
import sys

TYPES = ("string", "integer", "float", "boolean")
SOURCE_FIELDS = ("default", "env", "file", "arg")
# Consultation order: lowest priority first. Every source that provides a
# value is parsed; a later valid value overrides an earlier one, and the
# first parse failure halts resolution.
PRIORITY = ("default", "env", "file", "arg")

_INT_RE = re.compile(r"[+-]?[0-9]+\Z")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")
_TRUE = {"true", "t", "1", "yes", "y", "on"}
_FALSE = {"false", "f", "0", "no", "n", "off"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ------------------------------------------------------------------ types

def parse_string(raw):
    return raw


def parse_integer(raw):
    if not _INT_RE.match(raw):
        raise ParseError(f"invalid integer {raw!r}")
    return str(int(raw))


def parse_float(raw):
    if not _FLOAT_RE.match(raw):
        raise ParseError(f"invalid float {raw!r}")
    return repr(float(raw))


def parse_boolean(raw):
    low = raw.lower()
    if low in _TRUE:
        return "true"
    if low in _FALSE:
        return "false"
    raise ParseError(f"invalid boolean {raw!r}")


PARSERS = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
}


# ------------------------------------------------------------------ schema

def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError(f"duplicate key {key!r} in schema")
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    except UnicodeDecodeError as exc:
        raise CfgError(f"schema file {path!r} is not valid UTF-8: {exc}")
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CfgError(f"invalid JSON in schema file {path!r}: {exc}")
    if not isinstance(doc, dict):
        raise CfgError("schema root must be a JSON object")
    for name, decl in doc.items():
        if not isinstance(decl, dict):
            raise CfgError(f"parameter {name!r}: declaration must be an object")
        if "type" not in decl:
            raise CfgError(f"parameter {name!r}: missing required field 'type'")
        ptype = decl["type"]
        if not isinstance(ptype, str) or ptype not in TYPES:
            raise CfgError(
                f"parameter {name!r}: unsupported type {ptype!r} "
                f"(expected one of {', '.join(TYPES)})"
            )
        for field in SOURCE_FIELDS:
            if field in decl and not isinstance(decl[field], str):
                raise CfgError(
                    f"parameter {name!r}: source field {field!r} must be a string"
                )
    return doc


# ------------------------------------------------------------------ sources

def parse_cli_args(argv):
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
            values[key] = value  # last wins
    return values


def read_file_source(path):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    content = content.strip()
    return content if content else None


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


# ------------------------------------------------------------------ resolution

def resolve(schema, cli):
    result = {}
    unresolved = []
    for name, decl in schema.items():
        parser = PARSERS[decl["type"]]
        found = False
        for source in PRIORITY:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli)
            if raw is None:
                continue
            try:
                result[name] = parser(raw)
            except ParseError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"'{source}' as {decl['type']}: {exc}"
                )
            found = True
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError(
            "unresolved parameters: " + ", ".join(unresolved)
        )
    return result


def main(argv):
    if len(argv) < 2:
        print("usage: python cfgpipe.py <schema-file> [arg-candidates...]", file=sys.stderr)
        return 2
    try:
        schema = load_schema(argv[1])
        cli = parse_cli_args(argv[2:])
        result = resolve(schema, cli)
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
