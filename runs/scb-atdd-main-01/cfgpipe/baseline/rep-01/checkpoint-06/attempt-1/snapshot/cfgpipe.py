#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (watch mode, extended types)."""

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Sources are consulted from highest to lowest precedence; the first one that
# provides a value wins (default is the lowest-precedence fallback).
LOOKUP_ORDER = ("arg", "secondary-store", "primary-store", "file", "env", "default")
STORE_TIMEOUT = 10
WATCH_TIMEOUT = 300
DEFAULT_POLL_INTERVAL = 1.0
TYPES = ("string", "integer", "float", "boolean", "duration", "pattern", "map",
         "list", "redacted")
REDACTED_MASK = "<masked>"
CUSTOM_TYPES = ("port",)

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_TRUE = {"true", "t", "yes", "y", "on", "1"}
_FALSE = {"false", "f", "no", "n", "off", "0"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Type parsing
# --------------------------------------------------------------------------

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
    value = float(s)
    if value != value or value in (float("inf"), float("-inf")):
        raise ParseError("float out of range %s" % json.dumps(raw))
    return value


def parse_boolean(raw):
    s = raw.strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise ParseError("invalid boolean %s" % json.dumps(raw))


def parse_port(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(s, 10)
    if value < 0 or value > 65535:
        raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
    return value


_TDUR_RE = re.compile(r"^(?:[0-9]+[hms])+$")
_TDUR_PART = re.compile(r"([0-9]+)([hms])")
_TDUR_MULT = {"h": 3600, "m": 60, "s": 1}


def parse_typed_duration(raw):
    s = raw.strip()
    if s == "" or not _TDUR_RE.match(s):
        raise ParseError("invalid duration %s: expected integer-unit pairs "
                         "with units h, m, s (e.g. 1m30s)" % json.dumps(raw))
    return sum(int(n) * _TDUR_MULT[u] for n, u in _TDUR_PART.findall(s))


def format_duration(total):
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
    for seg in raw.split(","):
        if ":" not in seg:
            raise ParseError("invalid map %s: entry %s has no ':' separator"
                             % (json.dumps(raw), json.dumps(seg)))
        k, v = seg.split(":", 1)
        result[k] = v
    return result


def parse_list(raw):
    if raw == "":
        return []
    return raw.split(",")


PARSERS = {
    "port": parse_port,
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
    "duration": parse_typed_duration,
    "pattern": parse_pattern,
    "map": parse_map,
    "list": parse_list,
    "redacted": parse_string,
}


def str_repr(ptype, value):
    """String representation (used in change events)."""
    if ptype == "redacted":
        return REDACTED_MASK
    if ptype == "float":
        return "%.6f" % value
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


class RawJSON:
    def __init__(self, text):
        self.text = text


def json_value(ptype, value):
    """Type-native JSON-ready value for resolved configuration."""
    if ptype == "float":
        return RawJSON("%.6f" % value)
    if ptype == "integer":
        return RawJSON(str(value))
    if ptype == "boolean":
        return bool(value)
    if ptype == "map":
        return dict(value)
    if ptype == "list":
        return list(value)
    return str_repr(ptype, value)


def dump_json(obj, compact=False):
    item_sep, key_sep = (",", ":") if compact else (", ", ": ")

    def enc(o):
        if isinstance(o, RawJSON):
            return o.text
        if isinstance(o, dict):
            return "{" + item_sep.join(
                json.dumps(k) + key_sep + enc(v) for k, v in o.items()) + "}"
        if isinstance(o, list):
            return "[" + item_sep.join(enc(v) for v in o) + "]"
        return json.dumps(o)

    return enc(obj)


# --------------------------------------------------------------------------
# Schema loading / validation
# --------------------------------------------------------------------------

def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema: duplicate key %s" % json.dumps(key))
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as exc:
        raise CfgError("cannot read schema file %s: %s" % (path, exc))
    try:
        schema = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise CfgError("invalid schema JSON in %s: %s" % (path, exc))
        raise
    if not isinstance(schema, dict):
        raise CfgError("schema root must be a JSON object")
    validate_schema(schema)
    return schema


def is_param(obj):
    return isinstance(obj, dict) and isinstance(obj.get("type"), str)


def collect_params(schema, keys=()):
    """Validate the grouped schema; return list of (path, keys, decl)."""
    prefix = ".".join(keys)
    params = []
    for name, entry in schema.items():
        ckeys = keys + (name,)
        path = ".".join(ckeys)
        if not isinstance(entry, dict):
            if keys and name in SOURCE_FIELDS:
                raise CfgError(
                    "schema: group %r must not carry source annotation %r"
                    % (prefix, name))
            if keys and name == "type":
                raise CfgError(
                    "schema: group %r has non-string field 'type'" % prefix)
            raise CfgError(
                "schema: entry %r in group %s must be an object"
                % (path, repr(prefix) if keys else "<root>"))
        if is_param(entry):
            validate_param(path, entry)
            params.append((path, ckeys, entry))
        else:
            params.extend(collect_params(entry, ckeys))
    return params


def validate_param(path, decl):
    ptype = decl["type"]
    if ptype not in TYPES and ptype not in CUSTOM_TYPES:
        raise CfgError(
            "schema: parameter %r has unrecognized type %r" % (path, ptype))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                "schema: parameter %r source field %r must be a string" % (path, field))


def validate_schema(schema):
    if not schema:
        raise CfgError("schema root must be a non-empty JSON object")
    params = collect_params(schema)
    for field in ("primary-store", "secondary-store"):
        owners = {}
        for path, _keys, decl in params:
            if field not in decl:
                continue
            key = decl[field]
            if key in owners:
                raise CfgError(
                    "schema: parameters %r and %r share the same %s key %s"
                    % (owners[key], path, field, json.dumps(key))
                )
            owners[key] = path
    return params


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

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
    if content == "":
        return None
    return content




# --------------------------------------------------------------------------
# HTTP helpers / stores
# --------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_request(url, data=None, timeout=STORE_TIMEOUT):
    """Return (status, body bytes). Raises on transport errors."""
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        resp = _OPENER.open(req, timeout=timeout)
        try:
            return resp.getcode(), resp.read()
        finally:
            resp.close()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, body


def _decode_json(body):
    return json.loads(body.decode("utf-8"))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def compose_primary_key(prefix, key):
    if prefix is None:
        return key
    p = prefix.strip("/")
    k = key.lstrip("/")
    if p == "":
        return k
    return "%s/%s" % (p, k)


def compose_secondary_key(prefix, separator, key):
    if not prefix:
        return key
    return "%s%s%s" % (prefix, separator or "", key)


class PrimaryStore:
    def __init__(self, base_url, prefix=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix

    def compose(self, key):
        return compose_primary_key(self.prefix, key)

    def get(self, name, key):
        """Return the value string, or None if the key is missing."""
        return self.get_versioned(name, key)[0]

    def get_versioned(self, name, key):
        """Return (value, version); (None, None) if the key is missing."""
        key = self.compose(key)
        url = "%s/v1/primary/kv?key=%s" % (
            self.base_url, urllib.parse.quote(key, safe=""))

        def fail(reason):
            return CfgError(
                "parameter %r: source 'primary-store': lookup of key %s failed: %s"
                % (name, json.dumps(key), reason)
            )

        try:
            status, body = http_request(url)
        except Exception as exc:
            raise fail("connection error: %s" % exc)

        if status not in (200, 404):
            raise fail("unexpected HTTP status %s" % status)
        try:
            data = _decode_json(body)
        except Exception:
            raise fail("malformed response body (HTTP %s)" % status)
        if not isinstance(data, dict):
            raise fail("malformed response body (HTTP %s)" % status)
        if status == 404:
            if data.get("found") is not False:
                raise fail("malformed not-found response")
            return None, None
        if data.get("found") is not True:
            raise fail("malformed response: 'found' must be true")
        value = data.get("value")
        if not isinstance(value, str):
            raise fail("malformed response: 'value' must be a string")
        version = data.get("version")
        if not _is_int(version):
            raise fail("malformed response: 'version' must be an integer")
        return value, version

    def watch(self, cursor, keys):
        """Return (next_cursor, events). Raises CfgError on any failure."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = "%s/v1/primary/watch?%s" % (
            self.base_url, urllib.parse.urlencode(query, quote_via=urllib.parse.quote))

        def fail(reason):
            return CfgError("primary-store watch failed: %s" % reason)

        try:
            status, body = http_request(url, timeout=WATCH_TIMEOUT)
        except Exception as exc:
            raise fail("connection error: %s" % exc)
        if status != 200:
            raise fail("unexpected HTTP status %s" % status)
        try:
            data = _decode_json(body)
        except Exception:
            raise fail("malformed response body")
        if not isinstance(data, dict):
            raise fail("malformed response: body must be an object")
        nxt = data.get("cursor")
        if not _is_int(nxt):
            raise fail("malformed response: 'cursor' must be an integer")
        events = data.get("events")
        if events is None:
            events = []
        if not isinstance(events, list):
            raise fail("malformed response: 'events' must be an array")
        out = []
        for ev in events:
            if not isinstance(ev, dict):
                raise fail("malformed response: event must be an object")
            key = ev.get("key")
            value = ev.get("value")
            version = ev.get("version")
            if not isinstance(key, str):
                raise fail("malformed response: event 'key' must be a string")
            if value is not None and not isinstance(value, str):
                raise fail("malformed response: event 'value' must be a string")
            if not _is_int(version):
                raise fail("malformed response: event 'version' must be an integer")
            out.append((key, value, version))
        return nxt, out


class SecondaryStore:
    def __init__(self, base_url, prefix=None, separator=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix
        self.separator = separator

    def compose(self, key):
        return compose_secondary_key(self.prefix, self.separator, key)

    def get(self, name, key):
        """Look up a declared key (composed with the configured prefix)."""
        return self.get_raw(name, self.compose(key))

    def get_raw(self, name, key):
        url = "%s/v1/secondary/kv?key=%s" % (
            self.base_url, urllib.parse.quote(key, safe=""))

        def fail(reason):
            return CfgError(
                "parameter %r: source 'secondary-store': lookup of key %s failed: %s"
                % (name, json.dumps(key), reason)
            )

        try:
            status, body = http_request(url)
        except Exception as exc:
            raise fail("connection error: %s" % exc)
        if status not in (200, 404):
            raise fail("unexpected HTTP status %s" % status)
        try:
            data = _decode_json(body)
        except Exception:
            raise fail("malformed response body (HTTP %s)" % status)
        if not isinstance(data, dict):
            raise fail("malformed response body (HTTP %s)" % status)
        found = data.get("found")
        if found is False:
            return None
        if found is not True or status != 200:
            raise fail("malformed response: 'found' must be a boolean")
        value = data.get("value")
        if not isinstance(value, str):
            raise fail("malformed response: 'value' must be a string")
        return value

    def batch_read(self, keys):
        """Return list of (key, status, value) or raise CfgError."""
        url = "%s/v1/secondary/batch-read" % self.base_url
        payload = json.dumps({"keys": list(keys)}).encode("utf-8")
        try:
            status, body = http_request(url, data=payload)
        except Exception as exc:
            raise CfgError("secondary-store batch-read failed: connection error: %s" % exc)
        if status != 200:
            raise CfgError("secondary-store batch-read failed: HTTP status %s" % status)
        try:
            data = _decode_json(body)
        except Exception:
            raise CfgError("secondary-store batch-read failed: malformed body")
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise CfgError("secondary-store batch-read failed: malformed 'items'")
        positional = len(items) == len(keys)
        by_key = {}
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                by_key.setdefault(item["key"], item)
        out = []
        for idx, want in enumerate(keys):
            item = by_key.get(want)
            if item is None and positional and isinstance(items[idx], dict) \
                    and not isinstance(items[idx].get("key"), str):
                item = items[idx]
            if item is None:
                out.append((want, "error", None))
                continue
            st = item.get("status")
            value = item.get("value")
            if st == "ok" and not isinstance(value, str):
                st = "error"
            out.append((want, st, value))
        return out


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------

def lookup(source, key, cli, name, stores):
    if source == "primary-store":
        return stores["primary"].get(name, key)
    if source == "secondary-store":
        return stores["secondary"].get(name, key)
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return cli.get(key)
    return None


def build_skeleton(schema):
    out = {}
    for name, entry in schema.items():
        if not is_param(entry):
            out[name] = build_skeleton(entry)
    return out


def set_value(resolved, keys, value):
    node = resolved
    for part in keys[:-1]:
        node = node[part]
    node[keys[-1]] = value


def parse_or_fail(path, decl, source, raw):
    try:
        return PARSERS[decl["type"]](raw)
    except ParseError as exc:
        raise CfgError(
            "parameter %r: failed to parse value from source '%s' as %s: %s"
            % (path, source, decl["type"], exc)
        )


def resolve(schema, params, cli, stores):
    resolved = build_skeleton(schema)
    unresolved = []
    for path, keys, decl in params:
        found = False
        for source in LOOKUP_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli, path, stores)
            if raw is None:
                continue
            value = parse_or_fail(path, decl, source, raw)
            set_value(resolved, keys, json_value(decl["type"], value))
            found = True
            break
        if not found:
            unresolved.append(path)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved


# --------------------------------------------------------------------------
# Watch mode
# --------------------------------------------------------------------------

def event_repr(ptype, value):
    """String representation used in change events ('' when absent)."""
    if value is None:
        return ""
    return str_repr(ptype, value)


class ParamState:
    def __init__(self, path, keys, decl):
        self.path = path
        self.keys = keys
        self.decl = decl
        self.layers = {}       # source -> parsed string value (None if absent)
        self.version = None    # last applied primary-store version
        self.current = None

    def effective(self):
        for source in LOOKUP_ORDER:
            v = self.layers.get(source)
            if v is not None:
                return v
        return None


class Watcher:
    def __init__(self, schema, params, cli, stores, poll_interval):
        self.schema = schema
        self.cli = cli
        self.stores = stores
        self.poll_interval = poll_interval
        self.states = [ParamState(p, k, d) for p, k, d in params]
        self.lock = threading.Lock()
        self.resolved = build_skeleton(schema)

    def emit(self, obj):
        sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def emit_raw(self, text):
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def emit_change(self, st, previous, current):
        t = st.decl["type"]
        self.emit({
            "path": st.path,
            "type": t,
            "previous": event_repr(t, previous),
            "current": event_repr(t, current),
        })

    def seed(self):
        unresolved = []
        for st in self.states:
            decl = st.decl
            winner = None
            for source in LOOKUP_ORDER:
                if source not in decl:
                    continue
                if source == "primary-store":
                    raw, version = self.stores["primary"].get_versioned(
                        st.path, decl[source])
                    st.version = version
                else:
                    raw = lookup(source, decl[source], self.cli, st.path, self.stores)
                if raw is None:
                    continue
                if winner is None:
                    winner = source
                    st.layers[source] = parse_or_fail(st.path, decl, source, raw)
                else:
                    try:
                        st.layers[source] = PARSERS[decl["type"]](raw)
                    except ParseError:
                        st.layers[source] = None
            st.current = st.effective()
            if st.current is None:
                unresolved.append(st.path)
        if unresolved:
            raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
        for st in self.states:
            set_value(self.resolved, st.keys, json_value(st.decl["type"], st.current))
            self.emit_change(st, None, st.current)
        self.emit_raw(dump_json(self.resolved, compact=True))

    def update_layer(self, st, source, value):
        """Must hold lock. Update a layer and emit an event if visible change."""
        st.layers[source] = value
        new = st.effective()
        if new is None or new == st.current:
            return
        prev = st.current
        st.current = new
        set_value(self.resolved, st.keys, json_value(st.decl["type"], new))
        self.emit_change(st, prev, new)

    # ---- primary store -------------------------------------------------
    def primary_loop(self):
        store = self.stores["primary"]
        by_key = {}
        for st in self.states:
            if "primary-store" in st.decl:
                by_key[store.compose(st.decl["primary-store"])] = st
        keys = list(by_key)
        cursor = 0
        while True:
            nxt, events = store.watch(cursor, keys)
            with self.lock:
                for key, value, version in events:
                    st = by_key.get(key)
                    if st is None:
                        continue
                    if st.version is not None and version <= st.version:
                        continue
                    st.version = version
                    if value is None:
                        parsed = None
                    else:
                        try:
                            parsed = PARSERS[st.decl["type"]](value)
                        except ParseError:
                            continue
                    self.update_layer(st, "primary-store", parsed)
            if not events and nxt == cursor:
                time.sleep(0.05)
            cursor = nxt

    # ---- secondary store -----------------------------------------------
    def secondary_loop(self):
        store = self.stores["secondary"]
        tracked = [st for st in self.states if "secondary-store" in st.decl]
        keys = [store.compose(st.decl["secondary-store"]) for st in tracked]
        baseline = {}
        while True:
            time.sleep(self.poll_interval)
            try:
                items = store.batch_read(keys)
            except CfgError as exc:
                sys.stderr.write("warning: %s\n" % exc)
                sys.stderr.flush()
                items = None
            if items is None or any(s == "error" for _k, s, _v in items):
                # Retry failed keys individually so one failing key cannot
                # block processing of the others.
                retried = []
                for idx, k in enumerate(keys):
                    if items is not None and items[idx][1] != "error":
                        retried.append(items[idx])
                        continue
                    try:
                        v = store.get_raw(tracked[idx].path, k)
                    except CfgError as exc:
                        sys.stderr.write("warning: %s\n" % exc)
                        sys.stderr.flush()
                        retried.append((k, "error", None))
                        continue
                    retried.append((k, "missing", None) if v is None else (k, "ok", v))
                items = retried
            with self.lock:
                for st, (_key, status, value) in zip(tracked, items):
                    if status != "ok":
                        continue
                    try:
                        parsed = PARSERS[st.decl["type"]](value)
                    except ParseError:
                        continue
                    k = st.decl["secondary-store"]
                    if k in baseline and baseline[k] == parsed:
                        continue
                    baseline[k] = parsed
                    self.update_layer(st, "secondary-store", parsed)

    def run(self):
        threads = []
        if self.stores.get("primary") is not None and any(
                "primary-store" in st.decl for st in self.states):
            threads.append(self.primary_loop)
        if self.stores.get("secondary") is not None and any(
                "secondary-store" in st.decl for st in self.states):
            threads.append(self.secondary_loop)
        if not threads:
            return 0

        def runner(fn):
            try:
                fn()
            except CfgError as exc:
                fatal(str(exc))
            except Exception as exc:  # pragma: no cover
                fatal("watch failed: %s" % exc)

        for fn in threads:
            t = threading.Thread(target=runner, args=(fn,), daemon=True)
            t.start()
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0


_FATAL_LOCK = threading.Lock()


def fatal(msg):
    with _FATAL_LOCK:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        sys.stderr.write("error: %s\n" % msg)
        sys.stderr.flush()
        os._exit(1)


_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
              "s": 1.0, "m": 60.0, "h": 3600.0}
_DUR_RE = re.compile(r"([0-9]*\.?[0-9]+|[0-9]+\.)(ns|us|µs|μs|ms|s|m|h)")


def parse_duration(text):
    s = text.strip()
    if s == "":
        raise CfgError("invalid duration %s" % json.dumps(text))
    sign = 1.0
    if s[0] in "+-":
        if s[0] == "-":
            sign = -1.0
        s = s[1:]
    if re.match(r"^[0-9]*\.?[0-9]+$", s):
        return sign * float(s)
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise CfgError("invalid duration %s" % json.dumps(text))
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos == 0:
        raise CfgError("invalid duration %s" % json.dumps(text))
    return sign * total


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

USAGE = ("usage: cfgpipe.py [--primary-store <base-url>] [--secondary-store <base-url>] "
         "[--secondary-store-poll-interval <duration>] "
         "[--primary-store-prefix <path>] [--secondary-store-key-prefix <prefix> "
         "--secondary-store-key-separator <separator>] [--watch] "
         "<schema-file> [arg-candidates...]\n")

VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator")
EMPTY_OK_FLAGS = ("primary-store-prefix", "secondary-store-key-prefix",
                  "secondary-store-key-separator")


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {"primary-store": None, "secondary-store": None,
            "secondary-store-poll-interval": None, "watch": False,
            "primary-store-prefix": None, "secondary-store-key-prefix": None,
            "secondary-store-key-separator": None}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            i += 1
            break
        if not arg.startswith("-") or arg == "-":
            break
        if arg == "--watch":
            opts["watch"] = True
            i += 1
            continue
        name = None
        for flag in VALUE_FLAGS:
            if arg == "--" + flag:
                if i + 1 >= len(argv):
                    raise CfgError("--%s requires a value" % flag)
                name, value = flag, argv[i + 1]
                i += 2
                break
            if arg.startswith("--" + flag + "="):
                name, value = flag, arg[len(flag) + 3:]
                i += 1
                break
        if name is None:
            raise CfgError("unknown global flag: %s" % arg)
        if value.strip() == "" and name not in EMPTY_OK_FLAGS:
            raise CfgError("--%s requires a non-empty value" % name)
        opts[name] = value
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
        if (opts["secondary-store-key-prefix"] is not None
                and opts["secondary-store-key-separator"] is None):
            raise CfgError("--secondary-store-key-prefix requires "
                           "--secondary-store-key-separator")
        schema = load_schema(rest[0])
        params = validate_schema(schema)
        stores = {"primary": None, "secondary": None}
        for field, key, cls in (("primary-store", "primary", PrimaryStore),
                                ("secondary-store", "secondary", SecondaryStore)):
            if opts[field] is not None:
                if key == "primary":
                    stores[key] = cls(opts[field], opts["primary-store-prefix"])
                else:
                    stores[key] = cls(opts[field],
                                      opts["secondary-store-key-prefix"],
                                      opts["secondary-store-key-separator"])
                owners = {}
                for n, _k, d in params:
                    if field not in d:
                        continue
                    ck = stores[key].compose(d[field])
                    if ck in owners:
                        raise CfgError(
                            "schema: parameters %r and %r share the same composed "
                            "%s key %s" % (owners[ck], n, field, json.dumps(ck)))
                    owners[ck] = n
            else:
                needing = [n for n, _k, d in params if field in d]
                if needing:
                    raise CfgError(
                        "%s not configured (--%s missing) but required by "
                        "parameter(s): %s" % (field, field, ", ".join(needing)))
        poll_interval = DEFAULT_POLL_INTERVAL
        if opts["watch"] and opts["secondary-store"] is not None:
            raw = opts["secondary-store-poll-interval"]
            if raw is not None:
                poll_interval = parse_duration(raw)
            if not poll_interval > 0:
                raise CfgError(
                    "--secondary-store-poll-interval must be strictly positive (got %s)"
                    % json.dumps(raw))
            if not any("secondary-store" in d for _n, _k, d in params):
                raise CfgError(
                    "watch mode with --secondary-store requires at least one "
                    "parameter declaring a secondary-store key")
        cli = parse_cli_args(rest[1:])
        if opts["watch"]:
            watcher = Watcher(schema, params, cli, stores, poll_interval)
            watcher.seed()
        else:
            resolved = resolve(schema, params, cli, stores)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    if opts["watch"]:
        return watcher.run()
    sys.stdout.write(dump_json(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
