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

TYPES = ("string", "integer", "float", "boolean")
CUSTOM_TYPES = ("port",)
ALL_TYPES = TYPES + CUSTOM_TYPES
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Every present source is parsed in this order; the first parse failure halts.
# Precedence: later sources override earlier ones
# (arg > primary-store > file > env > default).
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "arg")
PRIMARY_TIMEOUT = 10

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_PORT_RE = re.compile(r"^[+]?[0-9]+$")
_TRUE = {"true", "t", "yes", "y", "1", "on"}
_FALSE = {"false", "f", "no", "n", "0", "off"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Type parsing
# --------------------------------------------------------------------------

def parse_value(type_name, raw):
    if type_name == "string":
        return raw
    # Values are parsed exactly as given; only file contents are trimmed
    # (done when the file is read).
    text = raw
    if type_name == "integer":
        if not _INT_RE.match(text):
            raise ParseError("invalid integer %s" % json.dumps(raw))
        return str(int(text))
    if type_name == "float":
        if not _FLOAT_RE.match(text):
            raise ParseError("invalid float %s" % json.dumps(raw))
        value = float(text)
        if math.isinf(value) or math.isnan(value):
            raise ParseError("float out of range %s" % json.dumps(raw))
        if value == 0:
            value = 0.0  # normalize -0.0
        return repr(value)
    if type_name == "boolean":
        low = text.lower()
        if low in _TRUE:
            return "true"
        if low in _FALSE:
            return "false"
        raise ParseError("invalid boolean %s" % json.dumps(raw))
    if type_name == "port":
        if not _PORT_RE.match(text):
            raise ParseError("invalid port %s: must be a base-10 integer" % json.dumps(raw))
        value = int(text)
        if value < 0 or value > 65535:
            raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
        return str(value)
    raise ParseError("unknown type %s" % json.dumps(type_name))


# --------------------------------------------------------------------------
# Schema loading
# --------------------------------------------------------------------------

def _pairs_hook(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema error: duplicate key %s" % json.dumps(key))
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema error: file not found: %s" % path)
    except OSError as exc:
        raise CfgError("schema error: cannot read %s: %s" % (path, exc.strerror or exc))
    except UnicodeDecodeError as exc:
        raise CfgError("schema error: invalid encoding in %s: %s" % (path, exc))
    try:
        schema = json.loads(text, object_pairs_hook=_pairs_hook)
    except CfgError:
        raise
    except ValueError as exc:
        raise CfgError("schema error: invalid JSON in %s: %s" % (path, exc))
    validate_schema(schema)
    return schema


def is_param_decl(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def iter_params(schema, prefix=()):
    """Yield (path_tuple, decl) for every parameter in a (validated) schema."""
    for name, node in schema.items():
        path = prefix + (name,)
        if is_param_decl(node):
            yield path, node
        else:
            for item in iter_params(node, path):
                yield item


def dotted(path):
    return ".".join(path)


def _validate_param(path, decl):
    name = json.dumps(dotted(path))
    ptype = decl["type"]
    if ptype not in ALL_TYPES:
        raise CfgError("schema error: parameter %s: unrecognized type %s (expected one of %s)"
                       % (name, json.dumps(ptype), ", ".join(ALL_TYPES)))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError("schema error: parameter %s: field %s must be a string"
                           % (name, json.dumps(field)))


def _validate_group(path, group):
    gname = json.dumps(dotted(path)) if path else "<root>"
    if "type" in group and isinstance(group["type"], str):
        raise CfgError("schema error: group %s: groups must not define \"type\"" % gname)
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError("schema error: group %s: group must not carry source annotation %s"
                           % (gname, json.dumps(field)))
    for name, node in group.items():
        child = path + (name,)
        if not isinstance(node, dict):
            raise CfgError("schema error: entry %s in group %s must be an object"
                           % (json.dumps(dotted(child)), gname))
        if is_param_decl(node) and any(isinstance(v, dict) for v in node.values()):
            # Object-valued children make this node a group; a group must not
            # define a string-valued "type" for itself.
            raise CfgError("schema error: group %s: groups must not define \"type\" "
                           "(found \"type\": %s alongside object-valued entries)"
                           % (json.dumps(dotted(child)), json.dumps(node["type"])))
        if is_param_decl(node):
            _validate_param(child, node)
        else:
            _validate_group(child, node)


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise CfgError("schema error: root must be a JSON object")
    if not schema:
        raise CfgError("schema error: root must be a non-empty JSON object")
    _validate_group((), schema)
    groups = {}
    for path, decl in iter_params(schema):
        key = decl.get("primary-store")
        if key is None:
            continue
        groups.setdefault(key, []).append(dotted(path))
    for key, names in groups.items():
        if len(names) > 1:
            raise CfgError("schema error: duplicate primary-store key %s shared by parameters %s"
                           % (json.dumps(key), ", ".join(json.dumps(n) for n in names)))


def check_primary_config(schema, base_url):
    if base_url is not None:
        return
    missing = [dotted(p) for p, decl in iter_params(schema) if "primary-store" in decl]
    if missing:
        raise CfgError("setup error: parameter %s declares primary-store but "
                       "--primary-store is not configured"
                       % ", ".join(json.dumps(n) for n in missing))


# --------------------------------------------------------------------------
# Primary store connector
# --------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def primary_lookup(base_url, key, name):
    """Return the string value for key, or None if the key is missing."""
    url = "%s/v1/primary/kv?key=%s" % (base_url.rstrip("/"),
                                       urllib.parse.quote(key, safe=""))

    def fail(reason):
        return CfgError("primary-store error: parameter %s: source primary-store: key %s: %s"
                        % (json.dumps(name), json.dumps(key), reason))

    try:
        with _OPENER.open(url, timeout=PRIMARY_TIMEOUT) as resp:
            status = resp.status
            body = resp.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read()
        except Exception:
            body = b""
    except Exception as exc:
        raise fail("request failed: %s" % (getattr(exc, "reason", None) or exc))

    if status not in (200, 404):
        raise fail("unexpected HTTP status %d" % status)
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise fail("malformed response (HTTP %d)" % status)
    if not isinstance(data, dict):
        raise fail("malformed response (HTTP %d)" % status)
    if status == 404:
        if data.get("found") is not False:
            raise fail("malformed response (HTTP 404)")
        return None
    if data.get("found") is not True:
        raise fail("malformed response: expected found=true")
    value = data.get("value")
    if not isinstance(value, str):
        raise fail("malformed response: value must be a string")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise fail("malformed response: version must be an integer")
    return value


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def parse_cli_args(argv):
    """Return mapping name -> value for --name=value / -name=value (last wins)."""
    result = {}
    for token in argv:
        if token.startswith("--"):
            body = token[2:]
        elif token.startswith("-"):
            body = token[1:]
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


def lookup_source(source, ref, cli, name=None, base_url=None):
    if source == "default":
        return ref
    if source == "env":
        return os.environ.get(ref)
    if source == "file":
        return read_file_source(ref)
    if source == "primary-store":
        return primary_lookup(base_url, ref, name)
    if source == "arg":
        return cli.get(ref)
    return None


def _build_tree(schema, values, prefix=()):
    out = {}
    for name, node in schema.items():
        path = prefix + (name,)
        if is_param_decl(node):
            out[name] = values[path]
        else:
            out[name] = _build_tree(node, values, path)
    return out


def resolve(schema, cli, base_url=None):
    values = {}
    unresolved = []
    for path, decl in iter_params(schema):
        name = dotted(path)
        ptype = decl["type"]
        value = None
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup_source(source, decl[source], cli, name, base_url)
            if raw is None:
                continue
            try:
                value = parse_value(ptype, raw)
            except ParseError as exc:
                raise CfgError("parse error: parameter %s: source %s: type %s: %s"
                               % (json.dumps(name), source, ptype, exc))
        if value is None:
            unresolved.append(name)
        else:
            values[path] = value
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return _build_tree(schema, values)


USAGE = "usage: python cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]\n"


def parse_global_flags(argv):
    """Consume leading global flags. Returns (options, remaining argv)."""
    opts = {"primary-store": None}
    i = 0
    while i < len(argv) and argv[i].startswith("--"):
        tok = argv[i]
        if tok == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("usage error: --primary-store requires a value")
            opts["primary-store"] = argv[i + 1]
            i += 2
        elif tok.startswith("--primary-store="):
            opts["primary-store"] = tok[len("--primary-store="):]
            i += 1
        else:
            raise CfgError("usage error: unknown global flag %s" % tok)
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
    base_url = opts["primary-store"]
    try:
        schema = load_schema(rest[0])
        check_primary_config(schema, base_url)
        cli = parse_cli_args(rest[1:])
        result = resolve(schema, cli, base_url)
    except CfgError as exc:
        sys.stderr.write("cfgpipe: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
