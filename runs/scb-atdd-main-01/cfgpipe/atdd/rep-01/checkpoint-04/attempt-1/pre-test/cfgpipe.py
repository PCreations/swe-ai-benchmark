#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Effective precedence: highest-priority source is consulted first.
RESOLUTION_ORDER = ("arg", "primary-store", "file", "env", "default")
STORE_TIMEOUT = 10


class CfgError(Exception):
    pass


# ------------------------------------------------------------------ types

_INT_RE = re.compile(r"[+-]?[0-9]+")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_TRUE = {"true", "t", "yes", "y", "on", "1"}
_FALSE = {"false", "f", "no", "n", "off", "0"}


def parse_string(raw):
    return raw


def parse_integer(raw):
    if not _INT_RE.fullmatch(raw):
        raise ValueError(f"invalid integer {raw!r}: expected a decimal integer")
    return str(int(raw))


def parse_float(raw):
    if not _FLOAT_RE.fullmatch(raw):
        raise ValueError(f"invalid float {raw!r}: expected a decimal number")
    d = Decimal(raw)
    text = format(d, "f")
    if "." not in text:
        text += ".0"
    if text.startswith("+"):
        text = text[1:]
    return text


def parse_boolean(raw):
    low = raw.lower()
    if low in _TRUE:
        return "true"
    if low in _FALSE:
        return "false"
    raise ValueError(f"invalid boolean {raw!r}: expected true/false")


_PORT_RE = re.compile(r"[0-9]+")


def parse_port(raw):
    if not _PORT_RE.fullmatch(raw):
        raise ValueError(f"invalid port {raw!r}: expected a decimal integer 0-65535")
    value = int(raw)
    if value > 65535:
        raise ValueError(f"invalid port {raw!r}: out of range 0-65535")
    return str(value)


BUILTIN_TYPES = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
}
CUSTOM_TYPES = {
    "port": parse_port,
}
TYPES = {**BUILTIN_TYPES, **CUSTOM_TYPES}


# ------------------------------------------------------------------ schema

def _reject_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise CfgError(f"schema: duplicate key {key!r}")
        seen[key] = value
    return seen


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_reject_duplicates)
    except ValueError as exc:
        raise CfgError(f"invalid schema JSON in {path!r}: {exc}")
    if not isinstance(schema, dict):
        raise CfgError("schema: root must be a JSON object")
    if not schema:
        raise CfgError("schema: root object must not be empty")
    params = []
    _walk_group(schema, (), params)
    owners = {}
    for path, decl in params:
        key = decl.get("primary-store")
        if key is None:
            continue
        if key in owners:
            raise CfgError(
                f"schema: parameters {owners[key]!r} and {path!r} share the same "
                f"primary-store key {key!r}"
            )
        owners[key] = path
    return schema, params


def is_parameter(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def _walk_group(group, prefix, params):
    """Validate a group recursively; append (dotted_path, decl) for leaves."""
    gpath = ".".join(prefix)
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            where = f"group {gpath!r}" if gpath else "schema root group"
            raise CfgError(
                f"schema: {where} must not carry source annotation {field!r}"
            )
    for name, node in group.items():
        path = ".".join(prefix + (name,))
        if not isinstance(node, dict):
            raise CfgError(
                f"schema: entry {path!r} must be an object "
                f"(parameter declaration or group)"
            )
        if is_parameter(node):
            _validate_parameter(path, node)
            params.append((path, node))
        else:
            _walk_group(node, prefix + (name,), params)


def _validate_parameter(path, decl):
    ptype = decl["type"]
    if ptype not in TYPES:
        raise CfgError(
            f"schema: parameter {path!r} has unrecognized type {ptype!r} "
            f"(expected one of {', '.join(TYPES)})"
        )
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                f"schema: parameter {path!r} field {field!r} must be a string"
            )


# ------------------------------------------------------------------ sources

_ARG_RE = re.compile(r"--?([^=]+)=(.*)", re.DOTALL)


def parse_args(candidates):
    values = {}
    for cand in candidates:
        m = _ARG_RE.fullmatch(cand)
        if m:
            values[m.group(1)] = m.group(2)  # last wins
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


class PrimaryStore:
    """Client for the primary-store KV endpoint."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        # Talk to the configured URL directly; never route via env proxies.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        """Return the stored string value, or None if the key is missing."""
        url = (self.base_url + "/v1/primary/kv?key="
               + urllib.parse.quote(key, safe=""))
        prefix = (f"parameter {name!r}: source 'primary-store': lookup of key "
                  f"{key!r} failed")
        try:
            with self.opener.open(url, timeout=STORE_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise CfgError(f"{prefix}: connection error: {exc}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise CfgError(f"{prefix}: malformed 404 response")
        if status != 200:
            raise CfgError(f"{prefix}: unexpected HTTP status {status}")
        if (not isinstance(data, dict) or data.get("found") is not True
                or not isinstance(data.get("value"), str)):
            raise CfgError(f"{prefix}: malformed response")
        return data["value"]


def lookup(source, key, args, name=None, store=None):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return args.get(key)
    if source == "primary-store":
        return store.get(name, key)
    return None


def _build_skeleton(group):
    out = {}
    for name, node in group.items():
        # Placeholders keep schema order; every parameter is filled or reported.
        out[name] = None if is_parameter(node) else _build_skeleton(node)
    return out


def resolve(schema, params, args, store=None):
    result = _build_skeleton(schema)
    unresolved = []
    for name, decl in params:
        parser = TYPES[decl["type"]]
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], args, name, store)
            if raw is None:
                continue
            try:
                value = parser(raw)
            except ValueError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"{source!r} as {decl['type']}: {exc}"
                )
            target = result
            parts = name.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
            break
        else:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return result


USAGE = ("usage: cfgpipe.py [--primary-store <base-url>] <schema-file> "
         "[arg-candidates...]")


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {"primary-store": None}
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("--primary-store requires a base URL")
            opts["primary-store"] = argv[i + 1]
            i += 2
        elif tok.startswith("--primary-store="):
            opts["primary-store"] = tok.split("=", 1)[1]
            i += 1
        else:
            break
    return opts, argv[i:]


def main(argv):
    try:
        opts, argv = parse_global_flags(argv)
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 2
    if len(argv) < 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        schema, params = load_schema(argv[0])
        store = None
        base_url = opts["primary-store"]
        if base_url is not None:
            if not base_url:
                raise CfgError("--primary-store requires a non-empty base URL")
            store = PrimaryStore(base_url)
        else:
            needing = [n for n, d in params if "primary-store" in d]
            if needing:
                raise CfgError(
                    "primary store is not configured (--primary-store missing) "
                    "but required by parameter(s): " + ", ".join(needing)
                )
        result = resolve(schema, params, parse_args(argv[1:]), store)
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
