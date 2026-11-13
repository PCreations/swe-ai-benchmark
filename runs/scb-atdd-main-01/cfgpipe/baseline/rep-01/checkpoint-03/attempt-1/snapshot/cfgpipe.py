#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Sources are consulted from highest to lowest precedence; the first one that
# provides a value wins (default is the lowest-precedence fallback).
LOOKUP_ORDER = ("arg", "primary-store", "file", "env", "default")
STORE_TIMEOUT = 10
TYPES = ("string", "integer", "float", "boolean")
CUSTOM_TYPES = ("port",)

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


def parse_port(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(s, 10)
    if value < 0 or value > 65535:
        raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
    return str(value)


PARSERS = {
    "port": parse_port,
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


def is_param(obj):
    return isinstance(obj, dict) and isinstance(obj.get("type"), str)


def collect_params(schema, keys=()):
    """Validate the grouped schema; return list of (path, keys, decl)."""
    prefix = ".".join(keys)
    params = []
    for name, entry in schema.items():
        ckeys = keys + (name,)
        path = ".".join(ckeys)
        if not isinstance(entry, dict):
            if keys and name in SOURCE_FIELDS:
                raise CfgError(
                    "schema: group %r must not carry source annotation %r"
                    % (prefix, name))
            if keys and name == "type":
                raise CfgError(
                    "schema: group %r has non-string field 'type'" % prefix)
            raise CfgError(
                "schema: entry %r in group %s must be an object"
                % (path, repr(prefix) if keys else "<root>"))
        if is_param(entry):
            validate_param(path, entry)
            params.append((path, ckeys, entry))
        else:
            params.extend(collect_params(entry, ckeys))
    return params


def validate_param(path, decl):
    ptype = decl["type"]
    if ptype not in TYPES and ptype not in CUSTOM_TYPES:
        raise CfgError(
            "schema: parameter %r has unrecognized type %r" % (path, ptype))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                "schema: parameter %r source field %r must be a string" % (path, field))


def validate_schema(schema):
    if not schema:
        raise CfgError("schema root must be a non-empty JSON object")
    params = collect_params(schema)
    owners = {}
    for path, _keys, decl in params:
        if "primary-store" not in decl:
            continue
        key = decl["primary-store"]
        if key in owners:
            raise CfgError(
                "schema: parameters %r and %r share the same primary-store key %s"
                % (owners[key], path, json.dumps(key))
            )
        owners[key] = path
    return params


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


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        """Return the value string, or None if the key is missing."""
        url = "%s/v1/primary/kv?key=%s" % (
            self.base_url, urllib.parse.quote(key, safe=""))

        def fail(reason):
            return CfgError(
                "parameter %r: source 'primary-store': lookup of key %s failed: %s"
                % (name, json.dumps(key), reason)
            )

        try:
            try:
                resp = self.opener.open(url, timeout=STORE_TIMEOUT)
                status = resp.getcode()
                body = resp.read()
            except urllib.error.HTTPError as exc:
                status = exc.code
                try:
                    body = exc.read()
                except Exception:
                    body = b""
        except Exception as exc:
            raise fail("connection error: %s" % exc)

        if status not in (200, 404):
            raise fail("unexpected HTTP status %s" % status)
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            raise fail("malformed response body (HTTP %s)" % status)
        if not isinstance(data, dict):
            raise fail("malformed response body (HTTP %s)" % status)
        if status == 404:
            if data.get("found") is not False:
                raise fail("malformed not-found response")
            return None
        if data.get("found") is not True:
            raise fail("malformed response: 'found' must be true")
        value = data.get("value")
        if not isinstance(value, str):
            raise fail("malformed response: 'value' must be a string")
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            raise fail("malformed response: 'version' must be an integer")
        return value


def lookup(source, key, cli, name=None, store=None):
    if source == "primary-store":
        return store.get(name, key)
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli.get(key)
    return None


def build_skeleton(schema):
    out = {}
    for name, entry in schema.items():
        if not is_param(entry):
            out[name] = build_skeleton(entry)
    return out


def resolve(schema, params, cli, store=None):
    resolved = build_skeleton(schema)
    unresolved = []
    for path, keys, decl in params:
        parser = PARSERS[decl["type"]]
        found = False
        for source in LOOKUP_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli, path, store)
            if raw is None:
                continue
            try:
                value = parser(raw)
            except ParseError as exc:
                raise CfgError(
                    "parameter %r: failed to parse value from source '%s' as %s: %s"
                    % (path, source, decl["type"], exc)
                )
            node = resolved
            for part in keys[:-1]:
                node = node[part]
            node[keys[-1]] = value
            found = True
            break
        if not found:
            unresolved.append(path)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved


USAGE = "usage: cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]\n"


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {"primary-store": None}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            i += 1
            break
        if not arg.startswith("-") or arg == "-":
            break
        if arg == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("--primary-store requires a base URL")
            value = argv[i + 1]
            i += 2
        elif arg.startswith("--primary-store="):
            value = arg[len("--primary-store="):]
            i += 1
        else:
            raise CfgError("unknown global flag: %s" % arg)
        if value.strip() == "":
            raise CfgError("--primary-store requires a non-empty base URL")
        opts["primary-store"] = value
    return opts, argv[i:]


def main(argv):
    try:
        opts, rest = parse_global_flags(argv)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        sys.stderr.write(USAGE)
        return 2
    if len(rest) < 1:
        sys.stderr.write(USAGE)
        return 2
    try:
        schema = load_schema(rest[0])
        params = validate_schema(schema)
        store = None
        if opts["primary-store"] is not None:
            store = PrimaryStore(opts["primary-store"])
        else:
            needing = [n for n, _k, d in params if "primary-store" in d]
            if needing:
                raise CfgError(
                    "primary store not configured (--primary-store missing) "
                    "but required by parameter(s): %s" % ", ".join(needing)
                )
        cli = parse_cli_args(rest[1:])
        resolved = resolve(schema, params, cli, store)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
