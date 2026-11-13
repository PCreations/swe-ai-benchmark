#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution + primary store)."""

import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SOURCE_ORDER = ("default", "env", "file", "primary-store", "arg")
PRIMARY_TIMEOUT = 15
SOURCE_FIELDS = set(SOURCE_ORDER)
KNOWN_TYPES = ("string", "integer", "float", "boolean", "port")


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


def parse_port(raw):
    s = raw.strip()
    if not s or not s.isascii() or not s.isdigit():
        raise ParseError(f"{raw!r} is not a valid base-10 port number")
    value = int(s)
    if value > 65535:
        raise ParseError(f"{raw!r} is out of range for a port (0-65535)")
    return str(value)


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
    "port": parse_port,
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


def is_parameter(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def iter_parameters(schema, prefix=()):
    """Yield (path_tuple, declaration) for every parameter, depth-first."""
    for name, node in schema.items():
        path = prefix + (name,)
        if is_parameter(node):
            yield path, node
        else:
            yield from iter_parameters(node, path)


def dotted(path):
    return ".".join(path)


def _validate_parameter(path, decl):
    name = dotted(path)
    ptype = decl["type"]
    if ptype not in PARSERS:
        raise CfgError(
            f"schema: parameter {name!r}: unknown type {ptype!r} "
            f"(expected one of {', '.join(KNOWN_TYPES)})"
        )
    for field in SOURCE_ORDER:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                f"schema: parameter {name!r}: field {field!r} must be a string"
            )


def _validate_group(path, group):
    where = f"group {dotted(path)!r}" if path else "schema root"
    if not group:
        raise CfgError(f"schema: {where}: must not be empty")
    if "type" in group and not isinstance(group["type"], dict):
        raise CfgError(
            f"schema: {where}: field 'type' must be a string (parameter) "
            f"or an object (nested group)"
        )
    for field in SOURCE_ORDER:
        if field in group and not isinstance(group[field], dict):
            raise CfgError(
                f"schema: {where}: groups must not carry source annotation {field!r}"
            )
    for name, node in group.items():
        child = path + (name,)
        if not isinstance(node, dict):
            raise CfgError(
                f"schema: {where}: entry {name!r} ({dotted(child)!r}) must be an object"
            )
        if is_parameter(node):
            _validate_parameter(child, node)
        else:
            _validate_group(child, node)


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise CfgError("schema: root must be a JSON object")
    _validate_group((), schema)
    owners = {}
    for path, decl in iter_parameters(schema):
        key = decl.get("primary-store")
        if key is None:
            continue
        name = dotted(path)
        if key in owners:
            raise CfgError(
                f"schema: parameters {owners[key]!r} and {name!r} share "
                f"primary-store key {key!r}"
            )
        owners[key] = name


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


class PrimaryStore:
    """Client for the network-backed primary store."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        # Never route through environment proxies.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, key):
        """Return the string value, or None when the key is missing."""
        url = (
            f"{self.base_url}/v1/primary/kv?key="
            f"{urllib.parse.quote(key, safe='', encoding='utf-8')}"
        )
        where = f"primary store: key {key!r}"
        try:
            with self.opener.open(url, timeout=PRIMARY_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            raise CfgError(f"{where}: request failed: {reason}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise CfgError(f"{where}: malformed 404 response")
        if status != 200:
            raise CfgError(f"{where}: unexpected HTTP status {status}")
        if not isinstance(data, dict):
            raise CfgError(f"{where}: malformed response body")
        if data.get("found") is not True:
            raise CfgError(f"{where}: malformed response ('found' is not true)")
        value = data.get("value")
        if not isinstance(value, str):
            raise CfgError(f"{where}: malformed response ('value' is not a string)")
        return value


def lookup_source(source, key, cli_values, store=None):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "primary-store":
        return store.get(key)
    if source == "arg":
        return cli_values.get(key)
    return None


# ------------------------------------------------------------------ resolution

def resolve(schema, cli_values, store=None):
    resolved = {}
    unresolved = []
    for path, decl in iter_parameters(schema):
        name = dotted(path)
        parser = PARSERS[decl["type"]]
        value = None
        for source in SOURCE_ORDER:
            if source not in decl:
                continue
            raw = lookup_source(source, decl[source], cli_values, store)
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
            target = resolved
            for part in path[:-1]:
                target = target.setdefault(part, {})
            target[path[-1]] = value
    if unresolved:
        raise CfgError(
            "unresolved parameters: " + ", ".join(unresolved)
        )
    return resolved


USAGE = "usage: python cfgpipe.py [global-flags...] <schema-file> [arg-candidates...]"


def parse_global_flags(argv):
    """Consume global flags preceding the schema path."""
    flags = {"primary-store": None}
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("--primary-store requires a base URL")
            flags["primary-store"] = argv[i + 1]
            i += 2
        elif item.startswith("--primary-store="):
            flags["primary-store"] = item.split("=", 1)[1]
            i += 1
        elif item == "--":
            i += 1
            break
        else:
            break
    return flags, argv[i:]


def main(argv):
    flags, rest = parse_global_flags(argv)
    if not rest:
        raise CfgError(USAGE)
    schema = load_schema(rest[0])
    cli_values = parse_cli_args(rest[1:])
    store = None
    if flags["primary-store"] is not None:
        if not flags["primary-store"]:
            raise CfgError("--primary-store requires a non-empty base URL")
        store = PrimaryStore(flags["primary-store"])
    else:
        needing = [
            dotted(p) for p, d in iter_parameters(schema) if "primary-store" in d
        ]
        if needing:
            raise CfgError(
                "primary store not configured (--primary-store missing) but "
                "required by parameter(s): " + ", ".join(needing)
            )
    return resolve(schema, cli_values, store)


if __name__ == "__main__":
    try:
        result = main(sys.argv[1:])
    except CfgError as exc:
        sys.stderr.write(f"cfgpipe: error: {exc}\n")
        sys.exit(1)
    sys.stdout.write(json.dumps(result) + "\n")
    sys.exit(0)
