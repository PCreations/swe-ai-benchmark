#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Sources are consulted in this order. Every provided value is parsed (a parse
# failure halts resolution immediately); later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "arg")
PRIMARY_TIMEOUT = 10.0
KNOWN_FIELDS = ("type",) + SOURCE_FIELDS
BUILTIN_TYPES = ("string", "integer", "float", "boolean")
CUSTOM_TYPES = ("port",)
TYPES = BUILTIN_TYPES + CUSTOM_TYPES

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


def parse_port(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(s)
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
    if not doc:
        raise CfgError("schema error: root must be a non-empty JSON object")

    params = []
    _walk_group(doc, (), params)

    seen = {}
    for parts, decl in params:
        path = ".".join(parts)
        key = decl.get("primary-store")
        if key is None:
            continue
        if key in seen:
            raise CfgError("schema error: duplicate primary-store key %s: "
                           "parameters %s and %s both declare primary-store key %s"
                           % (json.dumps(key), json.dumps(seen[key]),
                              json.dumps(path), json.dumps(key)))
        seen[key] = path
    return doc, params


def is_param(obj):
    return isinstance(obj, dict) and isinstance(obj.get("type"), str)


def _walk_group(group, prefix, params):
    label = json.dumps(".".join(prefix)) if prefix else "<root>"
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError("schema error: group %s: groups must not carry source "
                           "annotation %s" % (label, json.dumps(field)))
    for name, entry in group.items():
        parts = prefix + (name,)
        if not isinstance(entry, dict):
            raise CfgError("schema error: %s: entry must be an object "
                           "(parameter declaration or group)"
                           % json.dumps(".".join(parts)))
        if is_param(entry):
            _check_param(".".join(parts), entry)
            params.append((parts, entry))
        else:
            _walk_group(entry, parts, params)


def _check_param(path, decl):
    ptype = decl["type"]
    nested = [k for k, v in decl.items()
              if k not in KNOWN_FIELDS and isinstance(v, dict)]
    if nested:
        raise CfgError("schema error: group %s: groups must not define a "
                       "\"type\" field (found type %s alongside nested entry %s)"
                       % (json.dumps(path), json.dumps(ptype),
                          json.dumps(path + "." + nested[0])))
    if ptype not in TYPES:
        raise CfgError("schema error: parameter %s: unrecognized type %s"
                       % (json.dumps(path), json.dumps(ptype)))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError("schema error: parameter %s: field %s must be a string"
                           % (json.dumps(path), json.dumps(field)))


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


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def _fail(self, key, reason):
        return CfgError("primary-store error: key %s: %s" % (json.dumps(key), reason))

    def get(self, key):
        url = "%s/v1/primary/kv?key=%s" % (self.base_url,
                                            urllib.parse.quote(key, safe=""))
        try:
            req = urllib.request.Request(url, method="GET",
                                         headers={"Accept": "application/json"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=PRIMARY_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise self._fail(key, "connection failed: %s" % exc)

        if status not in (200, 404):
            raise self._fail(key, "unexpected HTTP status %s" % status)
        try:
            doc = json.loads(body.decode("utf-8"))
        except Exception:
            raise self._fail(key, "malformed response (HTTP %s)" % status)
        if not isinstance(doc, dict) or not isinstance(doc.get("found"), bool):
            raise self._fail(key, "malformed response (HTTP %s)" % status)
        if status == 404:
            if doc["found"] is not False:
                raise self._fail(key, "malformed response (HTTP 404)")
            return None
        if doc["found"] is not True:
            raise self._fail(key, "malformed response (HTTP 200)")
        value = doc.get("value")
        version = doc.get("version")
        if not isinstance(value, str):
            raise self._fail(key, "malformed response: \"value\" must be a string")
        if isinstance(version, bool) or not isinstance(version, int):
            raise self._fail(key, "malformed response: \"version\" must be an integer")
        return value


def lookup(source, ref, cli, store=None):
    if source == "default":
        return ref
    if source == "env":
        return os.environ.get(ref)
    if source == "file":
        return read_file_source(ref)
    if source == "primary-store":
        return store.get(ref) if store is not None else None
    if source == "arg":
        return cli.get(ref)
    return None


def _set_value(tree, parts, value):
    node = tree
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _empty_groups(group):
    out = {}
    for name, entry in group.items():
        # placeholders keep schema order; every leaf is filled or resolution fails
        out[name] = None if is_param(entry) else _empty_groups(entry)
    return out


def resolve(schema, params, cli, store=None):
    resolved = _empty_groups(schema)
    unresolved = []
    for parts, decl in params:
        name = ".".join(parts)
        parser = PARSERS[decl["type"]]
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli, store)
            if raw is None:
                continue
            try:
                _set_value(resolved, parts, parser(raw))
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

USAGE = ("usage: python cfgpipe.py [--primary-store <base-url>] "
         "<schema-file> [arg-candidates...]\n")


def parse_global_flags(argv):
    opts = {"primary-store": None}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("usage error: --primary-store requires a value")
            opts["primary-store"] = argv[i + 1]
            i += 2
        elif arg.startswith("--primary-store="):
            opts["primary-store"] = arg[len("--primary-store="):]
            i += 1
        elif arg == "--":
            i += 1
            break
        elif arg.startswith("--") and len(arg) > 2:
            raise CfgError("usage error: unknown global flag %s" % arg)
        else:
            break
    if opts["primary-store"] == "":
        raise CfgError("usage error: --primary-store requires a non-empty value")
    return opts, argv[i:]


def main(argv):
    try:
        opts, rest = parse_global_flags(argv)
    except CfgError as exc:
        sys.stderr.write("cfgpipe: %s\n" % exc)
        sys.stderr.write(USAGE)
        return 2
    if len(rest) < 1:
        sys.stderr.write(USAGE)
        return 2
    try:
        schema_path = rest[0]
        schema, params = load_schema(schema_path)
        needing = [".".join(p) for p, d in params if "primary-store" in d]
        store = None
        if opts["primary-store"] is not None:
            store = PrimaryStore(opts["primary-store"])
        elif needing:
            raise CfgError("configuration error: parameter %s declares primary-store "
                           "but --primary-store is not configured"
                           % ", ".join(json.dumps(n) for n in needing))
        cli = parse_cli_args(rest[1:])
        resolved = resolve(schema, params, cli, store)
    except CfgError as exc:
        sys.stderr.write("cfgpipe: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
