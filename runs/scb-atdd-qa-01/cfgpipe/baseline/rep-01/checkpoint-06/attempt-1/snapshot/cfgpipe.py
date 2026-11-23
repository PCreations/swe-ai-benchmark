#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Sources are consulted in this order. Every provided value is parsed (a parse
# failure halts resolution immediately); later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "secondary-store",
                    "arg")
PRIMARY_TIMEOUT = 10.0
WATCH_TIMEOUT = 600.0
DEFAULT_POLL_INTERVAL = 1.0
KNOWN_FIELDS = ("type",) + SOURCE_FIELDS
BUILTIN_TYPES = ("string", "integer", "float", "boolean", "duration", "pattern",
                 "map", "list", "redacted")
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


class OperationalError(CfgError):
    """Transport-level or unexpected-status failure talking to a store."""
    pass


# ---------------------------------------------------------------- types

def parse_string(raw):
    return raw


def parse_integer(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid integer %s" % json.dumps(raw))
    return int(s)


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
    return value


def parse_boolean(raw):
    if raw != raw.strip():
        raise ParseError("invalid boolean %s" % json.dumps(raw))
    s = raw.lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise ParseError("invalid boolean %s" % json.dumps(raw))


def parse_port(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(s)
    if value < 0 or value > 65535:
        raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
    return value


_DURATION_FULL_RE = re.compile(r"^(?:[0-9]+[hms])+$")
_DURATION_PART_RE = re.compile(r"([0-9]+)([hms])")
_DURATION_MULT = {"h": 3600, "m": 60, "s": 1}


def parse_duration_value(raw):
    if not _DURATION_FULL_RE.match(raw):
        raise ParseError("invalid duration %s: expected one or more "
                         "<integer><unit> pairs with units h, m, s"
                         % json.dumps(raw))
    total = 0
    for num, unit in _DURATION_PART_RE.findall(raw):
        total += int(num) * _DURATION_MULT[unit]
    return total


def duration_str(total):
    if total == 0:
        return "0s"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    out = ""
    if h:
        out += "%dh" % h
    if m:
        out += "%dm" % m
    if s:
        out += "%ds" % s
    return out


def parse_pattern(raw):
    try:
        re.compile(raw)
    except (re.error, RecursionError, OverflowError, ValueError) as exc:
        raise ParseError("invalid pattern %s: %s" % (json.dumps(raw), exc))
    return raw


def parse_map(raw):
    result = {}
    if raw == "":
        return result
    for segment in raw.split(","):
        if ":" not in segment:
            raise ParseError("invalid map entry %s in %s: expected key:value"
                             % (json.dumps(segment), json.dumps(raw)))
        key, value = segment.split(":", 1)
        result[key] = value
    return result


def map_str(value):
    return ",".join("%s:%s" % (k, value[k]) for k in sorted(value))


def parse_list(raw):
    if raw == "":
        return []
    return raw.split(",")


REDACTED_MASK = "<masked>"


PARSERS = {
    "port": parse_port,
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
    "duration": parse_duration_value,
    "pattern": parse_pattern,
    "map": parse_map,
    "list": parse_list,
    "redacted": parse_string,
}


def value_str(ptype, value):
    """String representation used in change events."""
    if ptype == "float":
        return "%.6f" % value
    if ptype == "boolean":
        return "true" if value else "false"
    if ptype in ("integer", "port"):
        return str(value)
    if ptype == "duration":
        return duration_str(value)
    if ptype == "map":
        return map_str(value)
    if ptype == "list":
        return ",".join(value)
    if ptype == "redacted":
        return REDACTED_MASK
    return value


def value_json(ptype, value):
    """Type-native JSON text for resolved output."""
    if ptype in ("float", "integer", "boolean"):
        return value_str(ptype, value)
    if ptype == "map":
        return json.dumps(value, separators=(",", ":"))
    if ptype == "list":
        return json.dumps(list(value), separators=(",", ":"))
    return json.dumps(value_str(ptype, value))


class Leaf:
    __slots__ = ("ptype", "value")

    def __init__(self, ptype, value):
        self.ptype = ptype
        self.value = value


def dump_tree(node):
    if isinstance(node, Leaf):
        return value_json(node.ptype, node.value)
    if isinstance(node, dict):
        return "{" + ",".join("%s:%s" % (json.dumps(k), dump_tree(v))
                              for k, v in node.items()) + "}"
    return json.dumps(node, separators=(",", ":"))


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

    for field in ("primary-store", "secondary-store"):
        seen = {}
        for parts, decl in params:
            path = ".".join(parts)
            key = decl.get(field)
            if key is None:
                continue
            if key in seen:
                raise CfgError("schema error: duplicate %s key %s: "
                               "parameters %s and %s both declare %s key %s"
                               % (field, json.dumps(key), json.dumps(seen[key]),
                                  json.dumps(path), field, json.dumps(key)))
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




def _http(method, url, body=None, timeout=PRIMARY_TIMEOUT):
    """Return (status, body-bytes); raises on transport failure."""
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
        except Exception:
            payload = b""
        return exc.code, payload


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class PrimaryStore:
    def __init__(self, base_url, prefix=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix

    def compose(self, key):
        if self.prefix is None:
            return key
        prefix = self.prefix.strip("/")
        rest = key.lstrip("/")
        if prefix == "":
            return rest
        return "%s/%s" % (prefix, rest)

    def _fail(self, key, reason):
        return CfgError("primary-store error: key %s: %s" % (json.dumps(key), reason))

    def get_versioned(self, key):
        """Return (value, version) or None when the key is missing."""
        url = "%s/v1/primary/kv?key=%s" % (self.base_url,
                                            urllib.parse.quote(key, safe=""))
        try:
            status, body = _http("GET", url)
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
        if not _is_int(version):
            raise self._fail(key, "malformed response: \"version\" must be an integer")
        return value, version

    def get(self, key):
        res = self.get_versioned(key)
        return None if res is None else res[0]

    def watch(self, cursor, keys):
        """Long-poll for changes; return (next_cursor, [(key, value, version)])."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = "%s/v1/primary/watch?%s" % (
            self.base_url, urllib.parse.urlencode(query, quote_via=urllib.parse.quote))

        def fail(reason):
            return CfgError("primary-store watch error: %s" % reason)

        try:
            status, body = _http("GET", url, timeout=WATCH_TIMEOUT)
        except Exception as exc:
            raise fail("connection failed: %s" % exc)
        if status != 200:
            raise fail("unexpected HTTP status %s" % status)
        try:
            doc = json.loads(body.decode("utf-8"))
        except Exception:
            raise fail("malformed response: invalid JSON")
        if not isinstance(doc, dict):
            raise fail("malformed response: body must be an object")
        nxt = doc.get("cursor")
        events = doc.get("events")
        if not _is_int(nxt):
            raise fail("malformed response: \"cursor\" must be an integer")
        if not isinstance(events, list):
            raise fail("malformed response: \"events\" must be an array")
        out = []
        for ev in events:
            if not isinstance(ev, dict):
                raise fail("malformed response: event must be an object")
            k, v, ver = ev.get("key"), ev.get("value"), ev.get("version")
            if not isinstance(k, str):
                raise fail("malformed response: event \"key\" must be a string")
            if not isinstance(v, str):
                raise fail("malformed response: event \"value\" must be a string")
            if not _is_int(ver):
                raise fail("malformed response: event \"version\" must be an integer")
            out.append((k, v, ver))
        return nxt, out


class SecondaryStore:
    def __init__(self, base_url, key_prefix=None, key_separator=""):
        self.base_url = base_url.rstrip("/")
        self.key_prefix = key_prefix
        self.key_separator = key_separator or ""

    def compose(self, key):
        if not self.key_prefix:
            return key
        return "%s%s%s" % (self.key_prefix, self.key_separator, key)

    def _fail(self, key, reason):
        return CfgError("secondary-store error: key %s: %s" % (json.dumps(key), reason))

    def get(self, key):
        url = "%s/v1/secondary/kv?key=%s" % (self.base_url,
                                              urllib.parse.quote(key, safe=""))
        try:
            status, body = _http("GET", url)
        except Exception as exc:
            raise OperationalError(str(self._fail(key, "connection failed: %s" % exc)))
        if status not in (200, 404):
            raise OperationalError(str(self._fail(key, "unexpected HTTP status %s"
                                                  % status)))
        try:
            doc = json.loads(body.decode("utf-8"))
        except Exception:
            raise self._fail(key, "malformed response (HTTP %s)" % status)
        if not isinstance(doc, dict) or not isinstance(doc.get("found"), bool):
            raise self._fail(key, "malformed response (HTTP %s)" % status)
        if doc["found"] is False:
            return None
        if status != 200:
            raise self._fail(key, "malformed response (HTTP %s)" % status)
        value = doc.get("value")
        if not isinstance(value, str):
            raise self._fail(key, "malformed response: \"value\" must be a string")
        return value

    def batch_read(self, keys):
        """Return list of (key, status, value-or-None) in request order."""
        url = "%s/v1/secondary/batch-read" % self.base_url

        def fail(reason):
            return CfgError("secondary-store poll error: %s" % reason)

        try:
            status, body = _http("POST", url, body={"keys": list(keys)})
        except Exception as exc:
            raise OperationalError(str(fail("connection failed: %s" % exc)))
        if status != 200:
            raise OperationalError(str(fail("unexpected HTTP status %s" % status)))
        try:
            doc = json.loads(body.decode("utf-8"))
        except Exception:
            raise fail("malformed response: invalid JSON")
        items = doc.get("items") if isinstance(doc, dict) else None
        if not isinstance(items, list) or len(items) != len(keys):
            raise fail("malformed response: \"items\" must be an array matching "
                       "the requested keys")
        out = []
        for want, item in zip(keys, items):
            if not isinstance(item, dict):
                raise fail("malformed response: item must be an object")
            k, st = item.get("key"), item.get("status")
            if k != want:
                raise fail("malformed response: item key %s does not match "
                           "requested key %s" % (json.dumps(k), json.dumps(want)))
            if st == "ok":
                v = item.get("value")
                if not isinstance(v, str):
                    raise fail("malformed response: item \"value\" must be a string")
                out.append((k, st, v))
            elif st in ("missing", "error"):
                out.append((k, st, None))
            else:
                raise fail("malformed response: invalid item status %s"
                           % json.dumps(st))
        return out


# ---------------------------------------------------------------- resolution

class Param:
    def __init__(self, parts, decl):
        self.parts = parts
        self.decl = decl
        self.path = ".".join(parts)
        self.type = decl["type"]
        self.parser = PARSERS[self.type]
        self.layers = {}          # source -> canonical string value
        self.primary_version = None

    def effective(self):
        for source in reversed(RESOLUTION_ORDER):
            if source in self.layers:
                return self.layers[source]
        return None


def lookup(source, ref, cli, stores, param):
    if source == "default":
        return ref
    if source == "env":
        return os.environ.get(ref)
    if source == "file":
        return read_file_source(ref)
    if source == "primary-store":
        store = stores.get("primary-store")
        if store is None:
            return None
        res = store.get_versioned(store.compose(ref))
        if res is None:
            return None
        param.primary_version = res[1]
        return res[0]
    if source == "secondary-store":
        store = stores.get("secondary-store")
        return store.get(store.compose(ref)) if store is not None else None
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


def resolve(schema, params, cli, stores):
    """Resolve every parameter; return (tree, [Param])."""
    resolved = _empty_groups(schema)
    unresolved = []
    states = []
    for parts, decl in params:
        param = Param(parts, decl)
        states.append(param)
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli, stores, param)
            if raw is None:
                continue
            try:
                param.layers[source] = param.parser(raw)
            except ParseError as exc:
                raise CfgError("parse error: parameter %s: source %s: %s"
                               % (json.dumps(param.path), source, exc))
        value = param.effective()
        if value is None:
            unresolved.append(param.path)
        else:
            _set_value(resolved, parts, Leaf(param.type, value))
    if unresolved:
        raise CfgError("unresolved parameters: %s"
                       % ", ".join(json.dumps(n) for n in unresolved))
    return resolved, states


# ---------------------------------------------------------------- watch mode

def event_repr(ptype, value):
    if value is None:
        return ""
    return value_str(ptype, value)


def dump_line(obj):
    return json.dumps(obj, separators=(",", ":"))


class Watcher:
    def __init__(self, states, stores, poll_interval):
        self.states = states
        self.stores = stores
        self.poll_interval = poll_interval
        self.lock = threading.Lock()
        self.primary = {}    # key -> Param
        self.secondary = {}  # key -> Param
        self.secondary_last = {}  # key -> last successful canonical value
        for p in states:
            if "primary-store" in p.decl and stores.get("primary-store") is not None:
                key = stores["primary-store"].compose(p.decl["primary-store"])
                self.primary[key] = p
            if "secondary-store" in p.decl and stores.get("secondary-store") is not None:
                key = stores["secondary-store"].compose(p.decl["secondary-store"])
                self.secondary[key] = p

    def monitorable(self):
        return bool(self.primary) or bool(self.secondary)

    def emit(self, line):
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def emit_change(self, param, previous, current):
        self.emit(dump_line({
            "path": param.path,
            "type": param.type,
            "previous": event_repr(param.type, previous),
            "current": event_repr(param.type, current),
        }))

    def apply(self, param, source, value):
        with self.lock:
            before = param.effective()
            param.layers[source] = value
            after = param.effective()
            if after != before:
                self.emit_change(param, before, after)

    def fatal(self, exc):
        with self.lock:
            try:
                sys.stdout.flush()
            except Exception:
                pass
            sys.stderr.write("cfgpipe: %s\n" % exc)
            sys.stderr.flush()
            os._exit(1)

    def primary_loop(self):
        store = self.stores["primary-store"]
        keys = list(self.primary)
        cursor = 0
        try:
            while True:
                cursor, events = store.watch(cursor, keys)
                for key, raw, version in events:
                    param = self.primary.get(key)
                    if param is None:
                        continue
                    if param.primary_version is not None and \
                            version <= param.primary_version:
                        continue
                    try:
                        value = param.parser(raw)
                    except ParseError:
                        continue
                    param.primary_version = version
                    self.apply(param, "primary-store", value)
        except CfgError as exc:
            self.fatal(exc)
        except Exception as exc:
            self.fatal("primary-store watch error: %s" % exc)

    def poll_secondary(self, store, keys):
        """Read all monitored keys; per-key operational failures are isolated.

        Returns (key, status, value) tuples; failed keys get status "error"."""
        try:
            return store.batch_read(keys)
        except OperationalError:
            pass
        out = []
        for key in keys:
            try:
                raw = store.get(key)
            except OperationalError:
                out.append((key, "error", None))
                continue
            out.append((key, "missing" if raw is None else "ok", raw))
        return out

    def secondary_loop(self):
        store = self.stores["secondary-store"]
        keys = list(self.secondary)
        try:
            while True:
                time.sleep(self.poll_interval)
                for key, status, raw in self.poll_secondary(store, keys):
                    if status != "ok":
                        continue
                    param = self.secondary[key]
                    try:
                        value = param.parser(raw)
                    except ParseError:
                        continue
                    last = self.secondary_last.get(key)
                    self.secondary_last[key] = value
                    if last is not None and last == value:
                        continue
                    self.apply(param, "secondary-store", value)
        except CfgError as exc:
            self.fatal(exc)
        except Exception as exc:
            self.fatal("secondary-store poll error: %s" % exc)

    def run(self):
        threads = []
        if self.primary:
            threads.append(threading.Thread(target=self.primary_loop, daemon=True))
        if self.secondary:
            threads.append(threading.Thread(target=self.secondary_loop, daemon=True))
        for t in threads:
            t.start()
        try:
            while any(t.is_alive() for t in threads):
                for t in threads:
                    t.join(0.5)
        except KeyboardInterrupt:
            return 130
        return 0


_DUR_RE = re.compile(r"([0-9]*\.?[0-9]+|[0-9]+\.)(ns|us|µs|μs|ms|s|m|h)")
_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
              "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(text):
    """Parse a Go-style duration (e.g. 2s, 500ms, 1m30s) into seconds."""
    s = text.strip()
    sign = 1.0
    if s[:1] in ("+", "-"):
        if s[0] == "-":
            sign = -1.0
        s = s[1:]
    if s == "0":
        return 0.0
    if not s:
        raise CfgError("invalid duration %s" % json.dumps(text))
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise CfgError("invalid duration %s" % json.dumps(text))
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    return sign * total


# ---------------------------------------------------------------- main

USAGE = ("usage: python cfgpipe.py [--primary-store <base-url>] "
         "[--primary-store-prefix <path>] "
         "[--secondary-store <base-url>] [--secondary-store-poll-interval <duration>] "
         "[--secondary-store-key-prefix <prefix> "
         "--secondary-store-key-separator <separator>] "
         "[--watch] <schema-file> [arg-candidates...]\n")

VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator")


def parse_global_flags(argv):
    opts = {"primary-store": None, "secondary-store": None,
            "secondary-store-poll-interval": None, "watch": False,
            "primary-store-prefix": None, "secondary-store-key-prefix": None,
            "secondary-store-key-separator": None}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--watch":
            opts["watch"] = True
            i += 1
            continue
        matched = False
        for name in VALUE_FLAGS:
            flag = "--" + name
            if arg == flag:
                if i + 1 >= len(argv):
                    raise CfgError("usage error: %s requires a value" % flag)
                opts[name] = argv[i + 1]
                i += 2
                matched = True
                break
            if arg.startswith(flag + "="):
                opts[name] = arg[len(flag) + 1:]
                i += 1
                matched = True
                break
        if matched:
            continue
        if arg == "--":
            i += 1
            break
        if arg.startswith("--") and len(arg) > 2:
            raise CfgError("usage error: unknown global flag %s" % arg)
        break
    for name in ("primary-store", "secondary-store"):
        if opts[name] == "":
            raise CfgError("usage error: --%s requires a non-empty value" % name)
    return opts, argv[i:]


def _require_store(params, field, configured):
    needing = [".".join(p) for p, d in params if field in d]
    if not configured and needing:
        raise CfgError("configuration error: parameter %s declares %s "
                       "but --%s is not configured"
                       % (", ".join(json.dumps(n) for n in needing), field, field))
    return needing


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
    watch = opts["watch"]
    try:
        schema_path = rest[0]
        schema, params = load_schema(schema_path)
        stores = {}
        if opts["secondary-store-key-prefix"] is not None and \
                opts["secondary-store-key-separator"] is None:
            raise CfgError("configuration error: --secondary-store-key-prefix "
                           "requires --secondary-store-key-separator")
        _require_store(params, "primary-store", opts["primary-store"] is not None)
        sec_needing = _require_store(params, "secondary-store",
                                     opts["secondary-store"] is not None)
        if opts["primary-store"] is not None:
            stores["primary-store"] = PrimaryStore(opts["primary-store"],
                                                   opts["primary-store-prefix"])
        poll_interval = DEFAULT_POLL_INTERVAL
        if opts["secondary-store"] is not None:
            stores["secondary-store"] = SecondaryStore(
                opts["secondary-store"], opts["secondary-store-key-prefix"],
                opts["secondary-store-key-separator"])
            if watch:
                raw = opts["secondary-store-poll-interval"]
                if raw is not None:
                    try:
                        poll_interval = parse_duration(raw)
                    except CfgError as exc:
                        raise CfgError("configuration error: "
                                       "--secondary-store-poll-interval: %s" % exc)
                if not poll_interval > 0:
                    raise CfgError("configuration error: "
                                   "--secondary-store-poll-interval must be "
                                   "strictly positive (got %s)" % json.dumps(raw))
                if not sec_needing:
                    raise CfgError("configuration error: watch mode with "
                                   "--secondary-store requires at least one "
                                   "declared secondary-store key, but no "
                                   "parameter declares a secondary-store key")
        cli = parse_cli_args(rest[1:])
        resolved, states = resolve(schema, params, cli, stores)
    except CfgError as exc:
        sys.stderr.write("cfgpipe: %s\n" % exc)
        return 1

    if not watch:
        sys.stdout.write(dump_tree(resolved) + "\n")
        return 0

    watcher = Watcher(states, stores, poll_interval)
    with watcher.lock:
        for param in states:
            watcher.emit_change(param, None, param.effective())
        watcher.emit(dump_tree(resolved))
    if not watcher.monitorable():
        return 0
    return watcher.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
