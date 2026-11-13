#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (with watch mode)."""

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
TYPES = ("string", "integer", "float", "boolean")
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
    return str(int(s))


def parse_float(raw):
    s = raw.strip()
    if not _FLOAT_RE.match(s):
        raise ParseError("invalid float %s" % json.dumps(raw))
    value = float(s)
    if value != value or value in (float("inf"), float("-inf")):
        raise ParseError("float out of range %s" % json.dumps(raw))
    return repr(value)


def parse_boolean(raw):
    s = raw.strip().lower()
    if s in _TRUE:
        return "true"
    if s in _FALSE:
        return "false"
    raise ParseError("invalid boolean %s" % json.dumps(raw))


def parse_port(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(s, 10)
    if value < 0 or value > 65535:
        raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
    return str(value)


PARSERS = {
    "port": parse_port,
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
}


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


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def get(self, name, key):
        """Return the value string, or None if the key is missing."""
        return self.get_versioned(name, key)[0]

    def get_versioned(self, name, key):
        """Return (value, version); (None, None) if the key is missing."""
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
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def get(self, name, key):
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
        if not isinstance(items, list) or len(items) != len(keys):
            raise CfgError("secondary-store batch-read failed: malformed 'items'")
        out = []
        for want, item in zip(keys, items):
            if not isinstance(item, dict):
                raise CfgError("secondary-store batch-read failed: malformed item")
            key = item.get("key", want)
            st = item.get("status")
            value = item.get("value")
            if st == "ok" and not isinstance(value, str):
                st = "error"
            out.append((key if isinstance(key, str) else want, st, value))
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
            set_value(resolved, keys, parse_or_fail(path, decl, source, raw))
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
    """String representation used in change events."""
    if value == "":
        return ""
    if ptype == "float":
        try:
            return "%.6f" % float(value)
        except ValueError:
            return value
    return value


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

    def emit_change(self, st, previous, current):
        t = st.decl["type"]
        self.emit({
            "path": st.path,
            "type": t,
            "previous": event_repr(t, previous or ""),
            "current": event_repr(t, current or ""),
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
            set_value(self.resolved, st.keys, st.current)
            self.emit_change(st, "", st.current)
        self.emit(self.resolved)

    def update_layer(self, st, source, value):
        """Must hold lock. Update a layer and emit an event if visible change."""
        st.layers[source] = value
        new = st.effective()
        if new is None or new == st.current:
            return
        prev = st.current
        st.current = new
        set_value(self.resolved, st.keys, new)
        self.emit_change(st, prev, new)

    # ---- primary store -------------------------------------------------
    def primary_loop(self):
        store = self.stores["primary"]
        by_key = {}
        for st in self.states:
            if "primary-store" in st.decl:
                by_key[st.decl["primary-store"]] = st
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
        keys = [st.decl["secondary-store"] for st in tracked]
        baseline = {}
        while True:
            time.sleep(self.poll_interval)
            try:
                items = store.batch_read(keys)
            except CfgError as exc:
                sys.stderr.write("warning: %s\n" % exc)
                sys.stderr.flush()
                continue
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
         "[--secondary-store-poll-interval <duration>] [--watch] "
         "<schema-file> [arg-candidates...]\n")

VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval")


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {"primary-store": None, "secondary-store": None,
            "secondary-store-poll-interval": None, "watch": False}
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
        if value.strip() == "":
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
        schema = load_schema(rest[0])
        params = validate_schema(schema)
        stores = {"primary": None, "secondary": None}
        for field, key, cls in (("primary-store", "primary", PrimaryStore),
                                ("secondary-store", "secondary", SecondaryStore)):
            if opts[field] is not None:
                stores[key] = cls(opts[field])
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
    sys.stdout.write(json.dumps(resolved) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
