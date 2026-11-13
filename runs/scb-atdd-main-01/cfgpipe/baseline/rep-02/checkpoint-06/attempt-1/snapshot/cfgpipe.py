#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver."""
import json
import os
import re
import signal
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean", "duration", "pattern", "map", "list",
         "redacted")
CUSTOM_TYPES = ("port",)
ALL_TYPES = TYPES + CUSTOM_TYPES
PORT_RE = re.compile(r"^[0-9]+$")
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Resolution priority, highest first.
RESOLUTION_ORDER = ("arg", "secondary-store", "primary-store", "file", "env", "default")
PRIMARY_STORE_TIMEOUT = 10
PRIMARY_WATCH_TIMEOUT = 600
DEFAULT_POLL_INTERVAL = 1.0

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
    for field in ("primary-store", "secondary-store"):
        owners = {}
        for name, decl in params:
            if field in decl:
                key = decl[field]
                if key in owners:
                    raise CfgError("parameters %r and %r share the same %s key %r"
                                   % (owners[key], name, field, key))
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
            out[name] = to_json_value(entry["type"], resolved[path])
        else:
            out[name] = build_output(entry, resolved, path)
    return out


TYPED_DURATION_RE = re.compile(r"^(?:[0-9]+[hms])+$")
TYPED_DURATION_PART_RE = re.compile(r"([0-9]+)([hms])")
DURATION_UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1}
REDACTED_MASK = "<masked>"


class Redacted(object):
    """Wrapper that hides a secret value from every external representation."""
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return isinstance(other, Redacted) and other.value == self.value

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(self.value)

    def __repr__(self):
        return "Redacted(%s)" % REDACTED_MASK


def parse_value(ptype, raw):
    """Parse raw text into a native value for the given type."""
    if ptype == "string":
        return raw
    if ptype == "redacted":
        return Redacted(raw)
    if ptype == "pattern":
        try:
            re.compile(raw)
        except (re.error, RecursionError, OverflowError, ValueError) as exc:
            raise ParseError("invalid pattern %r: %s" % (raw, exc))
        return raw
    if ptype == "list":
        if raw == "":
            return []
        return raw.split(",")
    if ptype == "map":
        result = {}
        if raw == "":
            return result
        for seg in raw.split(","):
            if ":" not in seg:
                raise ParseError("%r is not a valid map: entry %r has no ':' separator"
                                 % (raw, seg))
            k, v = seg.split(":", 1)
            result[k] = v
        return result
    s = raw.strip()
    if ptype == "duration":
        if not TYPED_DURATION_RE.match(s):
            raise ParseError("%r is not a valid duration (expected e.g. 5s, 1m30s, 2h)" % raw)
        total = 0
        for num, unit in TYPED_DURATION_PART_RE.findall(s):
            total += int(num) * DURATION_UNIT_SECONDS[unit]
        return total
    if ptype == "integer":
        if not INT_RE.match(s):
            raise ParseError("%r is not a valid integer" % raw)
        return int(s)
    if ptype == "float":
        if not FLOAT_RE.match(s):
            raise ParseError("%r is not a valid float" % raw)
        try:
            val = float(s)
        except OverflowError:
            raise ParseError("%r is out of range for a float" % raw)
        if val != val or val in (float("inf"), float("-inf")):
            raise ParseError("%r is out of range for a float" % raw)
        return val
    if ptype == "boolean":
        low = s.lower()
        if low in TRUE_VALUES:
            return True
        if low in FALSE_VALUES:
            return False
        raise ParseError("%r is not a valid boolean" % raw)
    if ptype == "port":
        if not PORT_RE.match(s):
            raise ParseError("%r is not a valid port (expected base-10 integer 0-65535)" % raw)
        val = int(s)
        if val > 65535:
            raise ParseError("%r is out of range for a port (0-65535)" % raw)
        return val
    raise ParseError("unknown type %r" % ptype)


def format_duration(total):
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    out = ""
    if h:
        out += "%dh" % h
    if m:
        out += "%dm" % m
    if sec:
        out += "%ds" % sec
    return out or "0s"


def format_float(val):
    text = "%.6f" % val
    if text.startswith("-") and float(text) == 0:
        text = text[1:]
    return text


def to_string(ptype, value):
    """String representation used by change events."""
    if value is None:
        return ""
    if ptype == "redacted":
        return REDACTED_MASK
    if ptype == "float":
        return format_float(value)
    if ptype == "boolean":
        return "true" if value else "false"
    if ptype in ("integer", "port"):
        return str(value)
    if ptype == "duration":
        return format_duration(value)
    if ptype == "map":
        return ",".join("%s:%s" % (k, value[k]) for k in sorted(value))
    if ptype == "list":
        return ",".join(value)
    return value


class RawJSON(object):
    """Pre-encoded JSON text (used for numbers needing exact formatting)."""
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def to_json_value(ptype, value):
    """Return the type-native JSON form of a resolved value."""
    if ptype == "integer":
        return RawJSON(str(value))
    if ptype == "float":
        return RawJSON(format_float(value))
    if ptype == "boolean":
        return bool(value)
    if ptype == "map":
        return dict(value)
    if ptype == "list":
        return list(value)
    return to_string(ptype, value)


def dump_json(obj, compact=False):
    item_sep, key_sep = (",", ":") if compact else (", ", ": ")

    def enc(o):
        if isinstance(o, RawJSON):
            return o.text
        if isinstance(o, dict):
            return "{" + item_sep.join(json.dumps(str(k)) + key_sep + enc(v)
                                       for k, v in o.items()) + "}"
        if isinstance(o, list):
            return "[" + item_sep.join(enc(v) for v in o) + "]"
        return json.dumps(o)

    return enc(obj)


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


def http_request(opener, url, body=None, timeout=PRIMARY_STORE_TIMEOUT):
    """Perform an HTTP request. Returns (status, parsed_json_or_None).

    Raises OSError-like exceptions on network failure."""
    headers = {}
    data = None
    method = "GET"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        resp = opener.open(req, timeout=timeout)
        status = resp.getcode()
        raw = resp.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read()
        except Exception:
            raw = b""
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        parsed = None
    return status, parsed


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        """Return (value, version), or None if the key is missing. Raises CfgError on failure."""
        url = "%s/v1/primary/kv?key=%s" % (self.base_url, urllib.parse.quote(key, safe=""))

        def err(reason):
            return CfgError("parameter %r: source 'primary-store': lookup of key %r failed: %s"
                            % (name, key, reason))

        try:
            status, data = http_request(self.opener, url)
        except Exception as exc:
            raise err("network error: %s" % exc)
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
        if not _is_int(version):
            raise err("malformed response: 'version' is not an integer")
        return value, version

    def watch(self, cursor, keys):
        """Return (next_cursor, events). Raises CfgError on any failure."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = "%s/v1/primary/watch?%s" % (
            self.base_url, urllib.parse.urlencode(query, quote_via=urllib.parse.quote))

        def err(reason):
            return CfgError("primary-store watch failed: %s" % reason)

        try:
            status, data = http_request(self.opener, url, timeout=PRIMARY_WATCH_TIMEOUT)
        except Exception as exc:
            raise err("network error: %s" % exc)
        if status != 200:
            raise err("unexpected HTTP status %s" % status)
        if not isinstance(data, dict):
            raise err("malformed response body")
        nxt = data.get("cursor")
        if not _is_int(nxt):
            raise err("malformed response: 'cursor' is not an integer")
        events = data.get("events")
        if not isinstance(events, list):
            raise err("malformed response: 'events' is not an array")
        out = []
        for ev in events:
            if not isinstance(ev, dict):
                raise err("malformed response: event is not an object")
            k = ev.get("key")
            v = ev.get("value")
            ver = ev.get("version")
            if not isinstance(k, str):
                raise err("malformed response: event 'key' is not a string")
            if v is not None and not isinstance(v, str):
                raise err("malformed response: event 'value' is not a string")
            if not _is_int(ver):
                raise err("malformed response: event 'version' is not an integer")
            out.append((k, v, ver))
        return nxt, out


class SecondaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        """Return value string, or None if missing. Raises CfgError on failure."""
        url = "%s/v1/secondary/kv?key=%s" % (self.base_url, urllib.parse.quote(key, safe=""))

        def err(reason):
            return CfgError("parameter %r: source 'secondary-store': lookup of key %r failed: %s"
                            % (name, key, reason))

        try:
            status, data = http_request(self.opener, url)
        except Exception as exc:
            raise err("network error: %s" % exc)
        if status not in (200, 404):
            raise err("unexpected HTTP status %s" % status)
        if not isinstance(data, dict):
            raise err("malformed response body")
        found = data.get("found")
        if found is False:
            return None
        if found is not True or status != 200:
            raise err("malformed response: 'found' is not a boolean")
        value = data.get("value")
        if not isinstance(value, str):
            raise err("malformed response: 'value' is not a string")
        return value

    def batch_read(self, keys):
        """Return list of (status, value) aligned with keys. Raises CfgError on failure."""
        url = "%s/v1/secondary/batch-read" % self.base_url
        status, data = http_request(self.opener, url, body={"keys": list(keys)})
        if status != 200 or not isinstance(data, dict):
            raise CfgError("secondary-store batch-read failed")
        items = data.get("items")
        if not isinstance(items, list) or len(items) != len(keys):
            raise CfgError("secondary-store batch-read: malformed items")
        out = []
        for key, item in zip(keys, items):
            if not isinstance(item, dict):
                out.append(("error", None))
                continue
            st = item.get("status")
            if item.get("key") is not None and item.get("key") != key:
                out.append(("error", None))
            elif st == "ok" and isinstance(item.get("value"), str):
                out.append(("ok", item["value"]))
            elif st == "missing":
                out.append(("missing", None))
            else:
                out.append(("error", None))
        return out


def lookup_static(source, key, cli):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli.get(key)
    return None


def _parse_fatal(name, source, ptype, raw):
    try:
        return parse_value(ptype, raw)
    except ParseError as exc:
        raise CfgError("parameter %r: failed to parse value from source %r as %s: %s"
                       % (name, source, ptype, exc))


def resolve(params, cli, store=None, sstore=None, full=False):
    """Resolve parameters.

    Returns (resolved, layers, pversions). With full=True every source is looked
    up (needed by watch mode); the winning source's parse failure is fatal, while
    lower-priority parse failures are ignored."""
    resolved = {}
    layers = {}
    pversions = {}
    unresolved = []
    for name, decl in params:
        ptype = decl["type"]
        lay = {}
        winner = None
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            if winner is not None and not full:
                break
            key = decl[source]
            if source == "primary-store":
                res = store.get(name, key)
                if res is None:
                    raw = None
                else:
                    raw, pversions[name] = res
            elif source == "secondary-store":
                raw = sstore.get(name, key)
            else:
                raw = lookup_static(source, key, cli)
            if raw is None:
                continue
            if winner is None:
                lay[source] = _parse_fatal(name, source, ptype, raw)
                winner = source
                resolved[name] = lay[source]
            else:
                try:
                    lay[source] = parse_value(ptype, raw)
                except ParseError:
                    pass
        layers[name] = lay
        if winner is None:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved, layers, pversions


DURATION_RE = re.compile(r"([0-9]*\.?[0-9]+)(ns|us|µs|ms|s|m|h)")
DURATION_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0,
                  "m": 60.0, "h": 3600.0}


def parse_duration(text):
    """Parse a duration like '2s', '500ms', '1m30s' or a bare number of seconds."""
    s = text.strip()
    sign = 1.0
    if s[:1] in "+-" and s:
        if s[0] == "-":
            sign = -1.0
        s = s[1:]
    if not s:
        raise CfgError("invalid duration %r" % text)
    if re.match(r"^[0-9]*\.?[0-9]+$", s):
        return sign * float(s)
    pos = 0
    total = 0.0
    for m in DURATION_RE.finditer(s):
        if m.start() != pos:
            raise CfgError("invalid duration %r" % text)
        total += float(m.group(1)) * DURATION_UNITS[m.group(2)]
        pos = m.end()
    if pos != len(s) or pos == 0:
        raise CfgError("invalid duration %r" % text)
    return sign * total


def render(ptype, value):
    return to_string(ptype, value)


class Watcher:
    def __init__(self, params, layers, pversions, store, sstore, interval):
        self.decls = dict(params)
        self.order = [n for n, _ in params]
        self.layers = layers
        self.pversions = pversions
        self.store = store
        self.sstore = sstore
        self.interval = interval
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.fatal = None
        self.pkeys = {}
        self.skeys = {}
        for name, decl in params:
            if store is not None and "primary-store" in decl:
                self.pkeys[decl["primary-store"]] = name
            if sstore is not None and "secondary-store" in decl:
                self.skeys[decl["secondary-store"]] = name

    def effective(self, name):
        lay = self.layers[name]
        for source in RESOLUTION_ORDER:
            if source in lay:
                return lay[source]
        return None

    def emit(self, name, previous, current):
        ptype = self.decls[name]["type"]
        line = json.dumps({"path": name, "type": ptype,
                           "previous": render(ptype, previous),
                           "current": render(ptype, current)}, separators=(",", ":"))
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def seed_events(self):
        for name in self.order:
            self.emit(name, None, self.effective(name))

    def has_monitors(self):
        return bool(self.pkeys) or bool(self.skeys)

    def set_layer(self, name, source, value):
        """Set (or clear when value is None) a layer; emit if effective changes."""
        old = self.effective(name)
        if value is None:
            self.layers[name].pop(source, None)
        else:
            self.layers[name][source] = value
        new = self.effective(name)
        if new != old:
            self.emit(name, old, new)

    def primary_loop(self):
        keys = list(self.pkeys)
        cursor = 0
        try:
            while not self.done.is_set():
                cursor, events = self.store.watch(cursor, keys)
                with self.lock:
                    for key, value, version in events:
                        name = self.pkeys.get(key)
                        if name is None:
                            continue
                        last = self.pversions.get(name)
                        if last is not None and version <= last:
                            continue
                        parsed = None
                        if value is not None:
                            try:
                                parsed = parse_value(self.decls[name]["type"], value)
                            except ParseError:
                                continue
                        self.pversions[name] = version
                        self.set_layer(name, "primary-store", parsed)
        except CfgError as exc:
            self.fail(str(exc))
        except Exception as exc:
            self.fail("primary-store watch failed: %s" % exc)

    def secondary_loop(self):
        keys = list(self.skeys)
        unset = object()
        missing = object()
        last = dict((k, unset) for k in keys)
        while not self.done.is_set():
            items = self.read_secondary(keys)
            if items is not None:
                with self.lock:
                    for key, (status, value) in zip(keys, items):
                        name = self.skeys[key]
                        if status == "ok":
                            try:
                                parsed = parse_value(self.decls[name]["type"], value)
                            except ParseError:
                                continue
                            prev = last[key]
                            last[key] = parsed
                            if prev is unset:
                                self.layers[name]["secondary-store"] = parsed
                                if self.effective(name) == parsed:
                                    self.emit(name, None, parsed)
                            elif prev is missing or prev != parsed:
                                self.set_layer(name, "secondary-store", parsed)
                        elif status == "missing":
                            prev = last[key]
                            last[key] = missing
                            if prev is not missing:
                                self.set_layer(name, "secondary-store", None)
            if self.done.wait(self.interval):
                break

    def read_secondary(self, keys):
        """Read all monitored keys; per-key failures yield ("error", None)."""
        try:
            return self.sstore.batch_read(keys)
        except Exception:
            pass
        out = []
        for key in keys:
            try:
                value = self.sstore.get(self.skeys[key], key)
            except Exception:
                out.append(("error", None))
                continue
            if value is None:
                out.append(("missing", None))
            else:
                out.append(("ok", value))
        return out

    def fail(self, msg):
        with self.lock:
            if self.fatal is None:
                self.fatal = msg
        self.done.set()

    def run(self):
        threads = []
        if self.pkeys:
            threads.append(threading.Thread(target=self.primary_loop, daemon=True))
        if self.skeys:
            threads.append(threading.Thread(target=self.secondary_loop, daemon=True))
        for t in threads:
            t.start()
        while not self.done.wait(0.2):
            pass
        sys.stdout.flush()
        if self.fatal is not None:
            sys.stderr.write("cfgpipe: error: %s\n" % self.fatal)
            sys.stderr.flush()
            os._exit(1)
        os._exit(0)


USAGE = ("usage: cfgpipe.py [--primary-store <base-url>] [--primary-store-prefix <path>] "
         "[--secondary-store <base-url>] [--secondary-store-key-prefix <prefix> "
         "--secondary-store-key-separator <separator>] "
         "[--secondary-store-poll-interval <duration>] [--watch] <schema-file> [arg-candidates...]")

VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator")


def parse_global_flags(argv):
    opts = {"primary-store": None, "secondary-store": None,
            "secondary-store-poll-interval": None, "watch": False,
            "primary-store-prefix": None, "secondary-store-key-prefix": None,
            "secondary-store-key-separator": None}
    i = 0
    while i < len(argv) and argv[i].startswith("-") and argv[i] != "-":
        arg = argv[i]
        if arg == "--":
            i += 1
            break
        if arg == "--watch":
            opts["watch"] = True
            i += 1
            continue
        for flag in sorted(VALUE_FLAGS, key=len, reverse=True):
            if arg == "--" + flag:
                if i + 1 >= len(argv):
                    raise CfgError("--%s requires a value" % flag)
                opts[flag] = argv[i + 1]
                i += 2
                break
            if arg.startswith("--" + flag + "="):
                opts[flag] = arg[len(flag) + 3:]
                i += 1
                break
        else:
            raise CfgError("unknown global flag: %s" % arg)
    for flag in ("primary-store", "secondary-store"):
        if opts[flag] is not None and not opts[flag]:
            raise CfgError("--%s requires a non-empty base URL" % flag)
    if (opts["secondary-store-key-prefix"] is not None
            and opts["secondary-store-key-separator"] is None):
        raise CfgError("--secondary-store-key-prefix requires "
                       "--secondary-store-key-separator")
    return opts, argv[i:]


def make_primary_composer(prefix):
    if prefix is None:
        return lambda key: key
    p = prefix.strip("/")

    def compose(key):
        k = key.lstrip("/")
        return "%s/%s" % (p, k) if p else k
    return compose


def make_secondary_composer(prefix, separator):
    if not prefix:
        return lambda key: key
    sep = separator or ""
    return lambda key: "%s%s%s" % (prefix, sep, key)


def apply_key_composition(params, field, compose):
    """Return params with the given store field rewritten to composed keys."""
    out = []
    owners = {}
    for name, decl in params:
        if field in decl:
            decl = dict(decl)
            decl[field] = compose(decl[field])
            key = decl[field]
            if key in owners:
                raise CfgError("parameters %r and %r share the same %s key %r"
                               % (owners[key], name, field, key))
            owners[key] = name
        out.append((name, decl))
    return out


def _handle_signal(signum, frame):
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(0)


def main(argv):
    try:
        opts, rest = parse_global_flags(argv)
        if not rest:
            fail(USAGE)
        schema, params = load_schema(rest[0])
        store = None
        sstore = None
        if opts["primary-store"] is not None:
            store = PrimaryStore(opts["primary-store"])
        else:
            needing = [n for n, d in params if "primary-store" in d]
            if needing:
                raise CfgError("primary store is not configured (--primary-store missing) "
                               "but required by parameter(s): %s" % ", ".join(needing))
        if opts["secondary-store"] is not None:
            sstore = SecondaryStore(opts["secondary-store"])
        else:
            needing = [n for n, d in params if "secondary-store" in d]
            if needing:
                raise CfgError("secondary store is not configured (--secondary-store missing) "
                               "but required by parameter(s): %s" % ", ".join(needing))
        interval = DEFAULT_POLL_INTERVAL
        if opts["watch"] and sstore is not None:
            if opts["secondary-store-poll-interval"] is not None:
                interval = parse_duration(opts["secondary-store-poll-interval"])
            if not interval > 0:
                raise CfgError("--secondary-store-poll-interval must be strictly positive")
            if not any("secondary-store" in d for _, d in params):
                raise CfgError("watch mode with --secondary-store requires at least one "
                               "parameter declaring a secondary-store key")
        params = apply_key_composition(
            params, "primary-store", make_primary_composer(opts["primary-store-prefix"]))
        params = apply_key_composition(
            params, "secondary-store",
            make_secondary_composer(opts["secondary-store-key-prefix"],
                                    opts["secondary-store-key-separator"]))
        cli = parse_cli_args(rest[1:])
        resolved, layers, pversions = resolve(params, cli, store, sstore, full=opts["watch"])
        output = build_output(schema, resolved)
        watcher = None
        if opts["watch"]:
            watcher = Watcher(params, layers, pversions, store, sstore, interval)
    except CfgError as exc:
        fail(str(exc))
    if watcher is None:
        sys.stdout.write(dump_json(output) + "\n")
        return 0
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    watcher.seed_events()
    sys.stdout.write(dump_json(output, compact=True) + "\n")
    sys.stdout.flush()
    if not watcher.has_monitors():
        return 0
    watcher.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
