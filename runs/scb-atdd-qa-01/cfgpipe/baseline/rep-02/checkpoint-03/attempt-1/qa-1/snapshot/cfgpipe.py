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
# Sources are consulted in priority order
# default -> env -> file -> primary-store -> arg.
# Every source that provides a value is parsed (a parse failure halts
# resolution immediately); later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "arg")
TYPES = ("string", "integer", "float", "boolean")

TRUE_WORDS = {"true", "t", "yes", "y", "on", "1"}
FALSE_WORDS = {"false", "f", "no", "n", "off", "0"}

INT_RE = re.compile(r"^[+-]?[0-9]+$")
FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")


def _parse_port(raw):
    text = raw.strip()
    if not INT_RE.match(text):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(text)
    if value < 0 or value > 65535:
        raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
    return str(value)


# Custom types: name -> function(raw string) -> rendered string (or ParseError)
CUSTOM_TYPES = {"port": _parse_port}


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
    if not isinstance(doc, dict) or not doc:
        raise CfgError("schema error: root must be a non-empty JSON object")
    params = []
    groups = []
    _walk_group(doc, "", (), params, groups)
    GROUPS[:] = groups
    seen = {}
    for path, decl, _parts in params:
        key = decl.get("primary-store")
        if key is None:
            continue
        if key in seen:
            raise CfgError("schema error: duplicate primary-store key %s: declared by "
                           "both parameters %r and %r"
                           % (json.dumps(key), seen[key], path))
        seen[key] = path
    return doc, params


GROUPS = []


def is_param(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def _walk_group(group, prefix, parts, params, groups=None):
    """Validate a group and collect (path, decl) for every parameter beneath it."""
    label = prefix if prefix else "<root>"
    if groups is None:
        groups = []
    if "type" in group and isinstance(group["type"], str):
        raise CfgError("schema error: group %r must not define a string 'type' field" % label)
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError("schema error: group %r carries source annotation %r; "
                           "groups cannot have source annotations" % (label, field))
    for name, node in group.items():
        path = "%s.%s" % (prefix, name) if prefix else name
        if not isinstance(node, dict):
            if name == "type":
                raise CfgError("schema error: %r: field 'type' must be a string, got %s"
                               % (label, json.dumps(node)))
            raise CfgError("schema error: %r: entry must be an object "
                           "(parameter declaration or group)" % path)
        if is_param(node):
            nested = [k for k, v in node.items() if isinstance(v, dict)]
            if nested:
                raise CfgError("schema error: group %r must not define a string 'type' field "
                               "(it contains nested entries %s, so it is a group, but also "
                               "declares type %s)"
                               % (path, ", ".join(repr(k) for k in nested),
                                  json.dumps(node["type"])))
            _validate_param(path, node)
            params.append((path, node, parts + (name,)))
        else:
            groups.append(parts + (name,))
            _walk_group(node, path, parts + (name,), params, groups)


def _validate_param(path, decl):
    ptype = decl["type"]
    if ptype not in TYPES and ptype not in CUSTOM_TYPES:
        raise CfgError("schema error: parameter %r: unrecognized type %s"
                       % (path, json.dumps(ptype)))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError("schema error: parameter %r: field %r must be a string"
                           % (path, field))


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
    custom = CUSTOM_TYPES.get(ptype)
    if custom is not None:
        return custom(raw)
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


class PrimaryStore:
    def __init__(self, base_url, timeout=10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, key):
        """Return the stored string value, or None if the key is missing.

        Any connector failure raises CfgError (never treated as missing)."""
        url = "%s/v1/primary/kv?key=%s" % (self.base_url, urllib.parse.quote(key, safe=""))
        status = None
        body = b""
        try:
            with self._opener.open(url, timeout=self.timeout) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise CfgError("primary-store error: key %s: request failed: %s"
                           % (json.dumps(key), exc))
        try:
            doc = json.loads(body.decode("utf-8"))
        except Exception:
            doc = None
        if status == 200:
            if (isinstance(doc, dict) and doc.get("found") is True
                    and isinstance(doc.get("value"), str)
                    and isinstance(doc.get("version"), int)
                    and not isinstance(doc.get("version"), bool)):
                return doc["value"]
            raise CfgError("primary-store error: key %s: malformed response"
                           % json.dumps(key))
        if status == 404:
            if isinstance(doc, dict) and doc.get("found") is False:
                return None
            raise CfgError("primary-store error: key %s: malformed 404 response"
                           % json.dumps(key))
        raise CfgError("primary-store error: key %s: unexpected HTTP status %s"
                       % (json.dumps(key), status))


def lookup(source, key, cli, store=None):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "primary-store":
        if store is None:
            return None
        return store.get(key)
    if source == "arg":
        return cli.get(key)
    return None


def resolve(params, cli, store=None):
    resolved = {}
    unresolved = []
    parts_of = {}
    for name, decl, parts in params:
        parts_of[name] = parts
        ptype = decl["type"]
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            try:
                raw = lookup(source, decl[source], cli, store)
            except CfgError as exc:
                raise CfgError("parameter %r from source %r: %s" % (name, source, exc))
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
    return nest(resolved, parts_of)


def nest(flat, parts_of):
    out = {}
    for gparts in GROUPS:
        node = out
        for part in gparts:
            node = node.setdefault(part, {})
    for path, value in flat.items():
        parts = parts_of[path]
        node = out
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return out


USAGE = "usage: python cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]\n"


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("option --primary-store requires a value")
            opts["primary-store"] = argv[i + 1]
            i += 2
        elif arg.startswith("--primary-store="):
            opts["primary-store"] = arg[len("--primary-store="):]
            i += 1
        else:
            break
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
        schema, params = load_schema(rest[0])
        base_url = opts.get("primary-store")
        if not base_url:
            needing = [n for n, d, _p in params if "primary-store" in d]
            if needing:
                raise CfgError("setup error: --primary-store not configured but required by "
                               "parameter(s): %s" % ", ".join(repr(n) for n in needing))
            store = None
        else:
            store = PrimaryStore(base_url)
        cli = parse_cli_args(rest[1:])
        result = resolve(params, cli, store)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
