"""cfgpipe - command-line configuration resolver."""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean", "port")
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Consultation order: lowest priority first. Every source that provides a
# value is parsed; a later valid value overrides an earlier one, and the
# first parse failure halts resolution.
PRIORITY = ("default", "env", "file", "primary-store", "arg")
STORE_TIMEOUT = 10
USAGE = "usage: python cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]"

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


_PORT_RE = re.compile(r"[0-9]+\Z")


def parse_port(raw):
    if not _PORT_RE.match(raw):
        raise ParseError(f"invalid port {raw!r}: expected a base-10 integer")
    value = int(raw)
    if value > 65535:
        raise ParseError(f"invalid port {raw!r}: out of range 0-65535")
    return str(value)


PARSERS = {
    "port": parse_port,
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
    if not doc:
        raise CfgError("schema root must be a non-empty JSON object")
    params = Schema()
    _collect(doc, (), params)
    owners = {}
    for path, decl in params:
        key = decl.get("primary-store")
        if key is None:
            continue
        if key in owners:
            raise CfgError(
                f"duplicate primary-store key {key!r} declared by "
                f"{dotted(owners[key])!r} and {dotted(path)!r}"
            )
        owners[key] = path
    return params


def dotted(path):
    return ".".join(path)


def is_param(obj):
    return isinstance(obj.get("type"), str)


def has_object_children(obj):
    return any(isinstance(v, dict) for v in obj.values())


class Schema(list):
    """List of (path, decl) parameters, plus the paths of all groups."""

    def __init__(self):
        super().__init__()
        self.groups = []


def _check_param(path, decl):
    name = dotted(path)
    ptype = decl["type"]
    if ptype not in TYPES:
        raise CfgError(
            f"parameter {name!r}: unrecognized type {ptype!r} "
            f"(expected one of {', '.join(TYPES)})"
        )
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                f"parameter {name!r}: source field {field!r} must be a string"
            )


def _collect(group, prefix, out):
    """Validate a group and append (path, decl) for every parameter."""
    gname = dotted(prefix) if prefix else "<root>"
    if prefix:
        groups = getattr(out, "groups", None)
        if groups is not None:
            groups.append(prefix)
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError(
                f"group {gname!r}: source annotation {field!r} is not allowed "
                f"on a group"
            )
    for key, value in group.items():
        path = prefix + (key,)
        if not isinstance(value, dict):
            if key == "type" and prefix:
                raise CfgError(
                    f"group {gname!r}: field 'type' must be a string naming a "
                    f"parameter type, or the entry must be an object"
                )
            raise CfgError(
                f"entry {dotted(path)!r}: declaration must be an object"
            )
        if is_param(value) and has_object_children(value):
            raise CfgError(
                f"group {dotted(path)!r}: a group must not define its own "
                f"'type' field (type {value['type']!r} given on an object "
                f"containing nested entries)"
            )
        if is_param(value):
            _check_param(path, value)
            out.append((path, value))
        else:
            _collect(value, path, out)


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


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        host = urllib.parse.urlsplit(self.base_url).hostname or ""
        handlers = []
        if host in ("localhost", "127.0.0.1", "::1"):
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = urllib.request.build_opener(*handlers)

    def get(self, key, param=None):
        """Return the value for key, or None if the key is missing."""
        who = f"parameter {param!r}: " if param is not None else ""
        malformed = (
            f"{who}primary-store returned a malformed response for key {key!r}"
        )
        url = (
            f"{self.base_url}/v1/primary/kv?key="
            + urllib.parse.quote(key, safe="")
        )
        try:
            with self.opener.open(url, timeout=STORE_TIMEOUT) as resp:
                status, body = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise CfgError(
                f"{who}primary-store request for key {key!r} failed: {exc}"
            )
        if status not in (200, 404):
            raise CfgError(
                f"{who}primary-store request for key {key!r} failed: "
                f"HTTP status {status}"
            )
        try:
            doc = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise CfgError(malformed + ": body is not valid JSON")
        if not isinstance(doc, dict):
            raise CfgError(malformed + ": body is not a JSON object")
        if status == 404:
            if doc.get("found") is False:
                return None
            raise CfgError(malformed + ": 404 body must be {\"found\": false}")
        if doc.get("found") is not True:
            raise CfgError(malformed + ": 'found' must be true")
        if not isinstance(doc.get("value"), str):
            raise CfgError(malformed + ": 'value' must be a string")
        version = doc.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            raise CfgError(malformed + ": 'version' must be an integer")
        return doc["value"]


def lookup(source, ref, cli, store=None, param=None):
    if source == "default":
        return ref
    if source == "env":
        return os.environ.get(ref)
    if source == "file":
        return read_file_source(ref)
    if source == "primary-store":
        return store.get(ref, param)
    if source == "arg":
        return cli.get(ref)
    return None


# ------------------------------------------------------------------ resolution

def resolve(params, cli, store=None):
    result = {}
    unresolved = []
    for gpath in getattr(params, "groups", ()):
        node = result
        for part in gpath:
            node = node.setdefault(part, {})
    for path, decl in params:
        name = dotted(path)
        parser = PARSERS[decl["type"]]
        value = None
        for source in PRIORITY:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli, store, name)
            if raw is None:
                continue
            try:
                value = parser(raw)
            except ParseError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"'{source}' as {decl['type']}: {exc}"
                )
        if value is None:
            unresolved.append(name)
            continue
        node = result
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = value
    if unresolved:
        raise CfgError(
            "unresolved parameters: " + ", ".join(unresolved)
        )
    return result


def parse_global_flags(argv):
    """Split argv (without program name) into (flags, rest)."""
    flags = {}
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
        elif item.startswith("-") and item != "-":
            raise CfgError(f"unknown global flag {item!r}")
        else:
            break
    return flags, argv[i:]


def main(argv):
    try:
        flags, rest = parse_global_flags(argv[1:])
        if not rest:
            print(USAGE, file=sys.stderr)
            return 2
        schema = load_schema(rest[0])
        needs = [dotted(p) for p, d in schema if "primary-store" in d]
        store = None
        if "primary-store" in flags:
            if not flags["primary-store"]:
                raise CfgError("--primary-store requires a non-empty base URL")
            store = PrimaryStore(flags["primary-store"])
        elif needs:
            raise CfgError(
                "primary store is not configured (--primary-store) but required "
                "by parameter(s): " + ", ".join(needs)
            )
        cli = parse_cli_args(rest[1:])
        result = resolve(schema, cli, store)
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
