#!/usr/bin/env python3
"""cfgpipe - resolve configuration parameters from local sources.

Usage: python cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]

Each parameter's declared sources are consulted in the order default, env,
file, primary-store, arg; every provided value is parsed (a parse failure halts resolution
immediately) and later sources override earlier ones, so arg ends up with the
highest priority. Resolved values are written to stdout as a JSON object of
strings.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean")
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Consultation order: later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "arg")
PRIMARY_TIMEOUT = 10.0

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
    owners = {}
    for name, decl in schema.items():
        key = decl.get("primary-store")
        if key is None:
            continue
        if key in owners:
            raise CfgError(
                f"schema error: duplicate primary-store key {key!r} declared by "
                f"parameters {owners[key]!r} and {name!r}"
            )
        owners[key] = name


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


class ConnectorError(Exception):
    pass


def _decode_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def lookup(self, key):
        """Return the value for key, None if missing; ConnectorError on failure."""
        url = f"{self.base_url}/v1/primary/kv?key={urllib.parse.quote(key, safe='')}"
        try:
            with urllib.request.urlopen(url, timeout=PRIMARY_TIMEOUT) as resp:
                status, body = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read() or b""
            except Exception:
                body = b""
        except Exception as exc:  # network errors, invalid URL, timeouts
            raise ConnectorError(f"request to {url} failed: {exc}")
        if status == 404:
            data = _decode_json(body) if body.strip() else {"found": False}
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise ConnectorError(f"malformed 404 response from {url}")
        if status != 200:
            raise ConnectorError(f"unexpected HTTP status {status} from {url}")
        data = _decode_json(body)
        if (
            not isinstance(data, dict)
            or data.get("found") is not True
            or not isinstance(data.get("value"), str)
            or type(data.get("version")) is not int
        ):
            raise ConnectorError(f"malformed response from {url}")
        return data["value"]


def raw_from_source(source, decl, args, store=None):
    key = decl[source]
    if source == "primary-store":
        return store.lookup(key)
    if source == "arg":
        return args.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "env":
        return os.environ.get(key)
    return key  # default


def resolve(schema, args, store=None):
    resolved = {}
    unresolved = []
    for name, decl in schema.items():
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            try:
                raw = raw_from_source(source, decl, args, store)
            except ConnectorError as exc:
                raise CfgError(
                    f"primary-store error: parameter {name!r} from source "
                    f"'primary-store': {exc}"
                )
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


USAGE = "usage: cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]"


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {"primary-store": None}
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("--primary-store requires a base URL")
            opts["primary-store"] = argv[i + 1]
            i += 2
        elif item.startswith("--primary-store="):
            opts["primary-store"] = item[len("--primary-store="):]
            i += 1
        else:
            break
    return opts, argv[i:]


def setup_store(schema, base_url):
    users = [n for n, d in schema.items() if "primary-store" in d]
    if users and not base_url:
        raise CfgError(
            "primary store not configured (--primary-store missing) but required by "
            "parameter(s): " + ", ".join(users)
        )
    return PrimaryStore(base_url) if base_url else None


def main(argv):
    try:
        opts, rest = parse_global_flags(argv)
    except CfgError as exc:
        print(f"cfgpipe: {exc}", file=sys.stderr)
        return 2
    if len(rest) < 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        schema = load_schema(rest[0])
        store = setup_store(schema, opts["primary-store"])
        result = resolve(schema, parse_args(rest[1:]), store)
    except CfgError as exc:
        print(f"cfgpipe: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
