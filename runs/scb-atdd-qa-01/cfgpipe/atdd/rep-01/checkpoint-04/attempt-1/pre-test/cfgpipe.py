"""cfgpipe - resolve configuration parameters from local sources."""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

BUILTIN_TYPES = ("string", "integer", "float", "boolean")
CUSTOM_TYPES = ("port",)
TYPES = BUILTIN_TYPES + CUSTOM_TYPES
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Sources are consulted in priority order default, env, file, primary-store, arg. Every source
# that provides a value is parsed; a parse failure halts resolution immediately,
# and a later source's valid value overrides an earlier one.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "arg")
PRIMARY_STORE_TIMEOUT = 10.0

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")
_PORT_RE = re.compile(r"^[0-9]+$")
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
    if type_name == "port":
        if not _PORT_RE.match(raw):
            raise ParseError(f"invalid port {raw!r}: expected a base-10 integer")
        value = int(raw)
        if value > 65535:
            raise ParseError(f"invalid port {raw!r}: out of range 0-65535")
        return str(value)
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
    if not schema:
        raise CfgError("schema root must be a non-empty JSON object")
    params = []
    groups = []
    _walk_group(schema, (), params, groups)
    owners = {}
    for path, decl in params:
        key = decl.get("primary-store")
        if key is None:
            continue
        if key in owners:
            raise CfgError(
                f"schema error: duplicate primary-store key {key!r}: parameters "
                f"{owners[key]!r} and {dotted(path)!r} share the same primary-store key"
            )
        owners[key] = dotted(path)
    return params, groups


def dotted(path):
    return ".".join(path)


def is_parameter(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def _walk_group(group, prefix, params, groups):
    """Validate a group recursively, appending (path tuple, decl) for parameters
    and path tuples for (non-root) groups."""
    where = f"group {dotted(prefix)!r}" if prefix else "schema root"
    for name, entry in group.items():
        path = prefix + (name,)
        if not isinstance(entry, dict):
            if name in SOURCE_FIELDS:
                raise CfgError(
                    f"schema error: {where} must not carry source annotation {name!r}"
                )
            raise CfgError(
                f"schema error: entry {dotted(path)!r} in {where} must be an object"
            )
        if is_parameter(entry):
            nested = [k for k, v in entry.items() if isinstance(v, dict)]
            if nested:
                raise CfgError(
                    f"schema error: group {dotted(path)!r} must not define a "
                    f"type field (type {entry['type']!r}); it contains nested "
                    f"entries: {', '.join(repr(dotted(path + (k,))) for k in nested)}"
                )
            _check_parameter(path, entry)
            params.append((path, entry))
        else:
            groups.append(path)
            _walk_group(entry, path, params, groups)


def _check_parameter(path, decl):
    name = dotted(path)
    if decl["type"] not in TYPES:
        raise CfgError(
            f"schema error: parameter {name!r}: unrecognized type {decl['type']!r}"
        )
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(f"parameter {name!r}: field {field!r} must be a string")


# ---------- primary store ----------

class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, key):
        """Return the stored string value, or None if the key is missing.

        Any connector failure raises CfgError (never treated as missing)."""
        url = (f"{self.base_url}/v1/primary/kv?key="
               f"{urllib.parse.quote(key, safe='')}")
        try:
            with self._opener.open(url, timeout=PRIMARY_STORE_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise CfgError(f"primary-store request for key {key!r} failed: {exc}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            data = None
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise CfgError(f"primary-store returned malformed 404 response for key {key!r}")
        if status != 200:
            raise CfgError(f"primary-store returned HTTP {status} for key {key!r}")
        if (not isinstance(data, dict) or data.get("found") is not True
                or not isinstance(data.get("value"), str)
                or not isinstance(data.get("version"), int)
                or isinstance(data.get("version"), bool)):
            raise CfgError(f"primary-store returned malformed response for key {key!r}")
        return data["value"]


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


def lookup(source, key, cli_values, store=None):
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


def resolve(params, cli_values, store=None, groups=()):
    resolved = {}
    for gpath in groups:
        node = resolved
        for part in gpath:
            node = node.setdefault(part, {})
    unresolved = []
    for path, decl in params:
        name = dotted(path)
        value = None
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli_values, store)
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
            node = resolved
            for part in path[:-1]:
                node = node.setdefault(part, {})
            node[path[-1]] = value
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return resolved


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
            opts["primary-store"] = item.split("=", 1)[1]
            i += 1
        else:
            break
    return opts, argv[i:]


def main(argv):
    try:
        opts, argv = parse_global_flags(argv)
    except CfgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        schema, groups = load_schema(argv[0])
        store = None
        base_url = opts["primary-store"]
        if base_url:
            store = PrimaryStore(base_url)
        else:
            needing = [dotted(p) for p, d in schema if "primary-store" in d]
            if needing:
                raise CfgError(
                    "--primary-store is not configured but required by parameter(s): "
                    + ", ".join(needing)
                )
        result = resolve(schema, parse_cli_args(argv[1:]), store, groups)
    except CfgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
