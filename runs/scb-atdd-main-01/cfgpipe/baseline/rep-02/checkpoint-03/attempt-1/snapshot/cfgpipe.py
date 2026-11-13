#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver."""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean")
CUSTOM_TYPES = ("port",)
ALL_TYPES = TYPES + CUSTOM_TYPES
PORT_RE = re.compile(r"^[0-9]+$")
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "arg")
# Resolution priority, highest first.
RESOLUTION_ORDER = ("arg", "primary-store", "file", "env", "default")
PRIMARY_STORE_TIMEOUT = 10

INT_RE = re.compile(r"^[+-]?[0-9]+$")
FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
TRUE_VALUES = {"true", "t", "yes", "y", "on", "1"}
FALSE_VALUES = {"false", "f", "no", "n", "off", "0"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


def fail(msg):
    sys.stderr.write("cfgpipe: error: %s\n" % msg)
    sys.exit(1)


def _no_dup_pairs(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise CfgError("duplicate key %r in schema" % k)
        obj[k] = v
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema file not found: %s" % path)
    except (IsADirectoryError, PermissionError, OSError, UnicodeDecodeError) as exc:
        raise CfgError("cannot read schema file %s: %s" % (path, exc))
    try:
        schema = json.loads(text, object_pairs_hook=_no_dup_pairs)
    except json.JSONDecodeError as exc:
        raise CfgError("invalid JSON in schema file %s: %s" % (path, exc))
    if not isinstance(schema, dict):
        raise CfgError("schema root must be a JSON object")
    if not schema:
        raise CfgError("schema root must be a non-empty JSON object")
    params = []
    _walk_group(schema, "", params)
    owners = {}
    for name, decl in params:
        if "primary-store" in decl:
            key = decl["primary-store"]
            if key in owners:
                raise CfgError("parameters %r and %r share the same primary-store key %r"
                               % (owners[key], name, key))
            owners[key] = name
    return schema, params


def _join(prefix, name):
    return "%s.%s" % (prefix, name) if prefix else name


def _is_param(entry):
    return isinstance(entry.get("type"), str)


def _walk_group(group, prefix, params):
    """Validate a group (dict) and collect (composed_path, decl) pairs."""
    gdesc = ("group %r" % prefix) if prefix else "schema root"
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError("%s: a group must not carry source annotation %r"
                           % (gdesc, field))
    for name, entry in group.items():
        path = _join(prefix, name)
        if name == "":
            raise CfgError("%s: entry names must be non-empty" % gdesc)
        if not isinstance(entry, dict):
            raise CfgError("%r: entry inside %s must be an object" % (path, gdesc))
        if _is_param(entry):
            _check_param(path, entry)
            params.append((path, entry))
        else:
            _walk_group(entry, path, params)


def _check_param(path, decl):
    ptype = decl["type"]
    if ptype not in ALL_TYPES:
        raise CfgError("parameter %r: unrecognized type %r (expected one of %s)"
                       % (path, ptype, ", ".join(ALL_TYPES)))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError("parameter %r: source field %r must be a string"
                           % (path, field))


def build_output(group, resolved, prefix=""):
    out = {}
    for name, entry in group.items():
        path = _join(prefix, name)
        if _is_param(entry):
            out[name] = resolved[path]
        else:
            out[name] = build_output(entry, resolved, path)
    return out


def parse_value(ptype, raw):
    if ptype == "string":
        return raw
    s = raw.strip()
    if ptype == "integer":
        if not INT_RE.match(s):
            raise ParseError("%r is not a valid integer" % raw)
        return str(int(s))
    if ptype == "float":
        if not FLOAT_RE.match(s):
            raise ParseError("%r is not a valid float" % raw)
        val = float(s)
        if val != val or val in (float("inf"), float("-inf")):
            raise ParseError("%r is out of range for a float" % raw)
        return repr(val)
    if ptype == "boolean":
        low = s.lower()
        if low in TRUE_VALUES:
            return "true"
        if low in FALSE_VALUES:
            return "false"
        raise ParseError("%r is not a valid boolean" % raw)
    if ptype == "port":
        if not PORT_RE.match(s):
            raise ParseError("%r is not a valid port (expected base-10 integer 0-65535)" % raw)
        val = int(s)
        if val > 65535:
            raise ParseError("%r is out of range for a port (0-65535)" % raw)
        return str(val)
    raise ParseError("unknown type %r" % ptype)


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
    return content if content else None


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        """Return value string, or None if the key is missing. Raises CfgError on failure."""
        url = "%s/v1/primary/kv?key=%s" % (self.base_url, urllib.parse.quote(key, safe=""))

        def err(reason):
            return CfgError("parameter %r: source 'primary-store': lookup of key %r failed: %s"
                            % (name, key, reason))

        try:
            resp = self.opener.open(url, timeout=PRIMARY_STORE_TIMEOUT)
            status = resp.getcode()
            body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise err("network error: %s" % exc)
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            data = None
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise err("malformed 404 response")
        if status != 200:
            raise err("unexpected HTTP status %s" % status)
        if not isinstance(data, dict):
            raise err("malformed response body")
        if data.get("found") is not True:
            raise err("malformed response: 'found' is not true")
        value = data.get("value")
        if not isinstance(value, str):
            raise err("malformed response: 'value' is not a string")
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            raise err("malformed response: 'version' is not an integer")
        return value


def lookup(source, key, cli, name=None, store=None):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli.get(key)
    if source == "primary-store":
        return store.get(name, key)
    return None


def resolve(params, cli, store=None):
    resolved = {}
    unresolved = []
    for name, decl in params:
        ptype = decl["type"]
        found = False
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli, name, store)
            if raw is None:
                continue
            try:
                resolved[name] = parse_value(ptype, raw)
            except ParseError as exc:
                raise CfgError("parameter %r: failed to parse value from source %r as %s: %s"
                               % (name, source, ptype, exc))
            found = True
            break
        if not found:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved


USAGE = "usage: cfgpipe.py [--primary-store <base-url>] <schema-file> [arg-candidates...]"


def parse_global_flags(argv):
    opts = {"primary-store": None}
    i = 0
    while i < len(argv) and argv[i].startswith("-") and argv[i] != "-":
        arg = argv[i]
        if arg == "--":
            i += 1
            break
        if arg == "--primary-store":
            if i + 1 >= len(argv):
                raise CfgError("--primary-store requires a base URL")
            opts["primary-store"] = argv[i + 1]
            i += 2
        elif arg.startswith("--primary-store="):
            opts["primary-store"] = arg[len("--primary-store="):]
            i += 1
        else:
            raise CfgError("unknown global flag: %s" % arg)
    if opts["primary-store"] is not None and not opts["primary-store"]:
        raise CfgError("--primary-store requires a non-empty base URL")
    return opts, argv[i:]


def main(argv):
    try:
        opts, rest = parse_global_flags(argv)
        if not rest:
            fail(USAGE)
        schema, params = load_schema(rest[0])
        store = None
        if opts["primary-store"] is not None:
            store = PrimaryStore(opts["primary-store"])
        else:
            needing = [n for n, d in params if "primary-store" in d]
            if needing:
                raise CfgError("primary store is not configured (--primary-store missing) "
                               "but required by parameter(s): %s" % ", ".join(needing))
        cli = parse_cli_args(rest[1:])
        resolved = build_output(schema, resolve(params, cli, store))
    except CfgError as exc:
        fail(str(exc))
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
