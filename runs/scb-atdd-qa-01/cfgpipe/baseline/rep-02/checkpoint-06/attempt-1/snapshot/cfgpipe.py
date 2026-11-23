#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import math
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Sources are consulted in priority order
# default -> env -> file -> primary-store -> arg.
# Every source that provides a value is parsed (a parse failure halts
# resolution immediately); later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "secondary-store", "arg")
TYPES = ("string", "integer", "float", "boolean", "duration", "pattern", "map", "list",
         "redacted")
REDACTED_MASK = "<masked>"

TRUE_WORDS = {"true", "t", "yes", "y", "on", "1"}
FALSE_WORDS = {"false", "f", "no", "n", "off", "0"}

INT_RE = re.compile(r"^[+-]?[0-9]+$")
FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")


def _parse_port(raw):
    text = raw.strip()
    if not INT_RE.match(text):
        raise ParseError("invalid port %s: not a base-10 integer" % json.dumps(raw))
    value = int(text)
    if value < 0 or value > 65535:
        raise ParseError("invalid port %s: out of range 0-65535" % json.dumps(raw))
    return str(value)


# Custom types: name -> function(raw string) -> rendered string (or ParseError)
CUSTOM_TYPES = {"port": _parse_port}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ---------------------------------------------------------------- schema

def _no_dup_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise CfgError("schema error: duplicate key %r" % key)
        obj[key] = value
    return obj


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        raise CfgError("schema error: file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as exc:
        raise CfgError("schema error: cannot read %s: %s" % (path, exc))
    try:
        doc = json.loads(text, object_pairs_hook=_no_dup_pairs)
    except ValueError as exc:
        if isinstance(exc, CfgError):
            raise
        raise CfgError("schema error: invalid JSON in %s: %s" % (path, exc))
    if not isinstance(doc, dict) or not doc:
        raise CfgError("schema error: root must be a non-empty JSON object")
    params = []
    groups = []
    _walk_group(doc, "", (), params, groups)
    GROUPS[:] = groups
    for field in ("primary-store", "secondary-store"):
        seen = {}
        for path, decl, _parts in params:
            key = decl.get(field)
            if key is None:
                continue
            if key in seen:
                raise CfgError("schema error: duplicate %s key %s: declared by "
                               "both parameters %r and %r"
                               % (field, json.dumps(key), seen[key], path))
            seen[key] = path
    return doc, params


GROUPS = []


def is_param(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def _walk_group(group, prefix, parts, params, groups=None):
    """Validate a group and collect (path, decl) for every parameter beneath it."""
    label = prefix if prefix else "<root>"
    if groups is None:
        groups = []
    if "type" in group and isinstance(group["type"], str):
        raise CfgError("schema error: group %r must not define a string 'type' field" % label)
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError("schema error: group %r carries source annotation %r; "
                           "groups cannot have source annotations" % (label, field))
    for name, node in group.items():
        path = "%s.%s" % (prefix, name) if prefix else name
        if not isinstance(node, dict):
            if name == "type":
                raise CfgError("schema error: %r: field 'type' must be a string, got %s"
                               % (label, json.dumps(node)))
            raise CfgError("schema error: %r: entry must be an object "
                           "(parameter declaration or group)" % path)
        if is_param(node):
            nested = [k for k, v in node.items() if isinstance(v, dict)]
            if nested:
                raise CfgError("schema error: group %r must not define a string 'type' field "
                               "(it contains nested entries %s, so it is a group, but also "
                               "declares type %s)"
                               % (path, ", ".join(repr(k) for k in nested),
                                  json.dumps(node["type"])))
            _validate_param(path, node)
            params.append((path, node, parts + (name,)))
        else:
            groups.append(parts + (name,))
            _walk_group(node, path, parts + (name,), params, groups)


def _validate_param(path, decl):
    ptype = decl["type"]
    if ptype not in TYPES and ptype not in CUSTOM_TYPES:
        raise CfgError("schema error: parameter %r: unrecognized type %s"
                       % (path, json.dumps(ptype)))
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError("schema error: parameter %r: field %r must be a string"
                           % (path, field))


# ---------------------------------------------------------------- types

DURATION_RE = re.compile(r"^(?:[0-9]+[hms])+$")
DURATION_PART_RE = re.compile(r"([0-9]+)([hms])")


def parse_typed_duration(raw):
    text = raw.strip()
    if not text or not DURATION_RE.match(text):
        raise ParseError("invalid duration %s: expected integer-unit pairs with units "
                         "h, m, s (e.g. 1m30s)" % json.dumps(raw))
    mult = {"h": 3600, "m": 60, "s": 1}
    total = sum(int(n) * mult[u] for n, u in DURATION_PART_RE.findall(text))
    if total == 0:
        return "0s"
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    out = ""
    if hours:
        out += "%dh" % hours
    if minutes:
        out += "%dm" % minutes
    if seconds:
        out += "%ds" % seconds
    return out


def parse_map(raw):
    if raw == "":
        return {}
    result = {}
    for segment in raw.split(","):
        if ":" not in segment:
            raise ParseError("invalid map %s: entry %s has no ':' separator"
                             % (json.dumps(raw), json.dumps(segment)))
        key, value = segment.split(":", 1)
        result[key] = value
    return result


def render_map(mapping):
    return ",".join("%s:%s" % (k, mapping[k]) for k in sorted(mapping))


def parse_list(raw):
    if raw == "":
        return []
    return raw.split(",")


def parse_value(ptype, raw):
    if ptype in ("string", "redacted"):
        return raw
    if ptype == "duration":
        return parse_typed_duration(raw)
    if ptype == "pattern":
        try:
            re.compile(raw)
        except (re.error, RecursionError, OverflowError) as exc:
            raise ParseError("invalid pattern %s: %s" % (json.dumps(raw), exc))
        return raw
    if ptype == "map":
        return render_map(parse_map(raw))
    if ptype == "list":
        return ",".join(parse_list(raw))
    text = raw.strip()
    if ptype == "integer":
        if not INT_RE.match(text):
            raise ParseError("invalid integer %s" % json.dumps(raw))
        return str(int(text))
    if ptype == "float":
        if not FLOAT_RE.match(text):
            raise ParseError("invalid float %s" % json.dumps(raw))
        value = float(text)
        if math.isinf(value) or math.isnan(value):
            raise ParseError("float out of range %s" % json.dumps(raw))
        if value == 0:
            value = 0.0  # normalise -0.0
        return repr(value)
    if ptype == "boolean":
        low = raw.lower()
        if low in TRUE_WORDS:
            return "true"
        if low in FALSE_WORDS:
            return "false"
        raise ParseError("invalid boolean %s" % json.dumps(raw))
    custom = CUSTOM_TYPES.get(ptype)
    if custom is not None:
        return custom(raw)
    raise ParseError("unsupported type %r" % ptype)


# ---------------------------------------------------------------- sources

def parse_cli_args(args):
    """Return mapping name -> value for --name=value / -name=value (last wins)."""
    result = {}
    for arg in args:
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


def _http(opener, url, timeout, data=None):
    """Perform an HTTP request; return (status, parsed-json-or-None).

    Transport failures raise the original exception."""
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read()
        except Exception:
            body = b""
    try:
        doc = json.loads(body.decode("utf-8"))
    except Exception:
        doc = None
    return status, doc


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class PrimaryStore:
    def __init__(self, base_url, timeout=10.0, prefix=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.versions = {}

    def compose(self, key):
        """Apply the optional folder prefix to a declared key."""
        if self.prefix is None:
            return key
        prefix = self.prefix.strip("/")
        rest = key.lstrip("/")
        if not prefix:
            return rest
        return "%s/%s" % (prefix, rest)

    def get(self, key):
        """Return the stored string value, or None if the key is missing.

        Any connector failure raises CfgError (never treated as missing)."""
        url = "%s/v1/primary/kv?key=%s" % (self.base_url, urllib.parse.quote(key, safe=""))
        try:
            status, doc = _http(self._opener, url, self.timeout)
        except Exception as exc:
            raise CfgError("primary-store error: key %s: request failed: %s"
                           % (json.dumps(key), exc))
        if status == 200:
            if (isinstance(doc, dict) and doc.get("found") is True
                    and isinstance(doc.get("value"), str)
                    and _is_int(doc.get("version"))):
                self.versions[key] = doc["version"]
                return doc["value"]
            raise CfgError("primary-store error: key %s: malformed response"
                           % json.dumps(key))
        if status == 404:
            if isinstance(doc, dict) and doc.get("found") is False:
                return None
            raise CfgError("primary-store error: key %s: malformed 404 response"
                           % json.dumps(key))
        raise CfgError("primary-store error: key %s: unexpected HTTP status %s"
                       % (json.dumps(key), status))

    def watch(self, cursor, keys, timeout=330.0):
        """One long-poll round. Returns (next_cursor, events) or raises CfgError.

        Returns None on a plain read timeout (caller retries)."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = "%s/v1/primary/watch?%s" % (
            self.base_url, urllib.parse.urlencode(query, quote_via=urllib.parse.quote))
        try:
            status, doc = _http(self._opener, url, timeout)
        except socket.timeout:
            return None
        except Exception as exc:
            raise CfgError("primary-store watch error: request failed: %s" % exc)
        if status != 200:
            raise CfgError("primary-store watch error: unexpected HTTP status %s" % status)
        if not (isinstance(doc, dict) and _is_int(doc.get("cursor"))
                and isinstance(doc.get("events"), list)):
            raise CfgError("primary-store watch error: malformed response")
        events = []
        for ev in doc["events"]:
            if not (isinstance(ev, dict) and isinstance(ev.get("key"), str)
                    and isinstance(ev.get("value"), str) and _is_int(ev.get("version"))):
                raise CfgError("primary-store watch error: malformed event in response")
            events.append((ev["key"], ev["value"], ev["version"]))
        return doc["cursor"], events


class SecondaryStore:
    def __init__(self, base_url, timeout=10.0, prefix=None, separator=""):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix
        self.separator = separator if separator is not None else ""
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def compose(self, key):
        """Apply the optional dynamic key prefix to a declared key."""
        if not self.prefix:
            return key
        return "%s%s%s" % (self.prefix, self.separator, key)

    def get(self, key):
        url = "%s/v1/secondary/kv?key=%s" % (self.base_url, urllib.parse.quote(key, safe=""))
        try:
            status, doc = _http(self._opener, url, self.timeout)
        except Exception as exc:
            raise CfgError("secondary-store error: key %s: request failed: %s"
                           % (json.dumps(key), exc))
        if status in (200, 404) and isinstance(doc, dict):
            if doc.get("found") is True and isinstance(doc.get("value"), str):
                return doc["value"]
            if doc.get("found") is False:
                return None
            raise CfgError("secondary-store error: key %s: malformed response"
                           % json.dumps(key))
        raise CfgError("secondary-store error: key %s: unexpected HTTP status %s"
                       % (json.dumps(key), status))

    def batch_read(self, keys):
        """Return list of (key, status, value-or-None)."""
        url = "%s/v1/secondary/batch-read" % self.base_url
        data = json.dumps({"keys": list(keys)}).encode("utf-8")
        try:
            status, doc = _http(self._opener, url, self.timeout, data=data)
        except Exception as exc:
            raise CfgError("secondary-store poll error: request failed: %s" % exc)
        if status != 200:
            raise CfgError("secondary-store poll error: unexpected HTTP status %s" % status)
        if not (isinstance(doc, dict) and isinstance(doc.get("items"), list)
                and len(doc["items"]) == len(keys)):
            raise CfgError("secondary-store poll error: malformed response")
        out = []
        for want, item in zip(keys, doc["items"]):
            if not (isinstance(item, dict) and item.get("key") == want
                    and item.get("status") in ("ok", "missing", "error")):
                raise CfgError("secondary-store poll error: malformed item for key %s"
                               % json.dumps(want))
            if item["status"] == "ok":
                if not isinstance(item.get("value"), str):
                    # per-key operational failure: skip this key this cycle
                    out.append((want, "error", None))
                    continue
                out.append((want, "ok", item["value"]))
            else:
                out.append((want, item["status"], None))
        return out


def lookup(source, key, cli, stores):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source in ("primary-store", "secondary-store"):
        store = stores.get(source)
        if store is None:
            return None
        return store.get(store.compose(key))
    if source == "arg":
        return cli.get(key)
    return None


def resolve_layers(params, cli, stores):
    """Return (flat effective values, per-param layer values)."""
    resolved = {}
    layers = {}
    unresolved = []
    for name, decl, parts in params:
        ptype = decl["type"]
        layer = {}
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            try:
                raw = lookup(source, decl[source], cli, stores)
            except CfgError as exc:
                raise CfgError("parameter %r from source %r: %s" % (name, source, exc))
            if raw is None:
                continue
            try:
                layer[source] = parse_value(ptype, raw)
            except ParseError as exc:
                raise CfgError("parse error: parameter %r from source %r: %s"
                               % (name, source, exc))
            resolved[name] = layer[source]
        layers[name] = layer
        if name not in resolved:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: %s" % ", ".join(unresolved))
    return resolved, layers


def resolve(params, cli, stores):
    flat, _layers = resolve_layers(params, cli, stores)
    return nest(flat, {n: p for n, _d, p in params})


def effective(layer):
    for source in reversed(RESOLUTION_ORDER):
        if source in layer:
            return layer[source]
    return None


def nest(flat, parts_of):
    out = {}
    for gparts in GROUPS:
        node = out
        for part in gparts:
            node = node.setdefault(part, {})
    for path, value in flat.items():
        parts = parts_of[path]
        node = out
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return out


# ---------------------------------------------------------------- output

class RawJSON(object):
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def json_leaf(ptype, value):
    """Convert a canonical string value into its type-native JSON text."""
    if ptype in ("integer", "port"):
        return RawJSON(str(int(value)))
    if ptype == "float":
        return RawJSON("%.6f" % float(value))
    if ptype == "boolean":
        return RawJSON("true" if value == "true" else "false")
    if ptype == "redacted":
        return RawJSON(json.dumps(REDACTED_MASK))
    if ptype == "map":
        return RawJSON(json.dumps(parse_map(value), sort_keys=True))
    if ptype == "list":
        return RawJSON(json.dumps(parse_list(value)))
    return RawJSON(json.dumps(value))


def dump_json(obj, compact=False):
    item_sep, key_sep = ((",", ":") if compact else (", ", ": "))
    if isinstance(obj, RawJSON):
        text = obj.text
        if compact and text[:1] in "{[":
            text = json.dumps(json.loads(text), separators=(",", ":"))
        return text
    if isinstance(obj, dict):
        return "{" + item_sep.join(json.dumps(k) + key_sep + dump_json(v, compact)
                                   for k, v in obj.items()) + "}"
    return json.dumps(obj)


def typed_flat(flat, params):
    return {n: json_leaf(d["type"], flat[n]) for n, d, _p in params if n in flat}


# ---------------------------------------------------------------- watch mode

def render_event_value(ptype, value):
    if ptype == "redacted":
        return REDACTED_MASK if value is not None else ""
    if value is None or value == "":
        return ""
    if ptype == "float":
        try:
            return "%.6f" % float(value)
        except ValueError:
            return value
    return value


_OUT_LOCK = threading.Lock()


def emit(obj):
    line = dump_json(obj, compact=True) + "\n"
    with _OUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def emit_event(path, ptype, previous, current):
    emit({"path": path, "type": ptype,
          "previous": render_event_value(ptype, previous),
          "current": render_event_value(ptype, current)})


class Watcher:
    def __init__(self, params, layers, primary, secondary, interval):
        self.params = {n: d for n, d, _p in params}
        self.layers = layers
        self.primary = primary
        self.secondary = secondary
        self.interval = interval
        self.lock = threading.Lock()
        self.failure = None
        self.done = threading.Event()
        self.primary_keys = {}
        self.secondary_keys = {}
        for name, decl, _p in params:
            if "primary-store" in decl and primary is not None:
                self.primary_keys[primary.compose(decl["primary-store"])] = name
            if "secondary-store" in decl and secondary is not None:
                self.secondary_keys[secondary.compose(decl["secondary-store"])] = name
        self.last_version = dict(primary.versions) if primary else {}
        # Seed-time secondary-store reads count as the initial observation.
        self.last_observed = {}
        for key, name in self.secondary_keys.items():
            if "secondary-store" in layers.get(name, {}):
                self.last_observed[key] = layers[name]["secondary-store"]

    def _set_layer(self, name, source, value):
        """Update a layer value; return (previous, current) effective, or None."""
        layer = self.layers[name]
        before = effective(layer)
        layer[source] = value
        after = effective(layer)
        if before == after:
            return None
        return before, after

    def apply_primary(self, key, raw, version):
        name = self.primary_keys.get(key)
        if name is None:
            return
        last = self.last_version.get(key)
        if last is not None and version <= last:
            return
        self.last_version[key] = version
        ptype = self.params[name]["type"]
        try:
            value = parse_value(ptype, raw)
        except ParseError:
            return
        change = self._set_layer(name, "primary-store", value)
        if change is not None:
            emit_event(name, ptype, change[0], change[1])

    def apply_secondary(self, key, raw):
        name = self.secondary_keys.get(key)
        if name is None:
            return
        ptype = self.params[name]["type"]
        try:
            value = parse_value(ptype, raw)
        except ParseError:
            return
        previous = self.last_observed.get(key)
        self.last_observed[key] = value
        self.layers[name]["secondary-store"] = value
        if previous == value:
            return
        if "arg" in self.layers[name]:
            return  # overridden by CLI argument; no visible change
        if previous is None:
            previous = "" if ptype != "redacted" else REDACTED_MASK
        emit_event(name, ptype, previous, value)

    def _fail(self, exc):
        with self.lock:
            if self.failure is None:
                self.failure = exc
        self.done.set()

    def run_primary(self):
        try:
            keys = list(self.primary_keys)
            cursor = 0
            while not self.done.is_set():
                result = self.primary.watch(cursor, keys)
                if result is None:
                    continue
                cursor, events = result
                with self.lock:
                    for key, value, version in events:
                        self.apply_primary(key, value, version)
                if not events:
                    time.sleep(0.05)
        except CfgError as exc:
            self._fail(exc)
        except Exception as exc:  # pragma: no cover
            self._fail(CfgError("primary-store watch error: %s" % exc))

    def _poll_secondary(self, keys):
        """Read all monitored keys; isolate per-key operational failures.

        Tries the batch endpoint first; if it fails, falls back to individual
        reads so one failing key does not block the others. Only if every
        key fails individually is the batch failure reported."""
        try:
            return self.secondary.batch_read(keys)
        except CfgError as batch_exc:
            out = []
            any_ok = False
            for key in keys:
                try:
                    value = self.secondary.get(key)
                except CfgError:
                    out.append((key, "error", None))
                    continue
                any_ok = True
                out.append((key, "ok" if value is not None else "missing", value))
            if not any_ok:
                raise batch_exc
            return out

    def run_secondary(self):
        try:
            keys = list(self.secondary_keys)
            while not self.done.is_set():
                items = self._poll_secondary(keys)
                with self.lock:
                    for key, status, value in items:
                        if status == "ok":
                            self.apply_secondary(key, value)
                if self.done.wait(self.interval):
                    break
        except CfgError as exc:
            self._fail(exc)
        except Exception as exc:  # pragma: no cover
            self._fail(CfgError("secondary-store poll error: %s" % exc))

    def run(self):
        threads = []
        if self.primary is not None and self.primary_keys:
            threads.append(threading.Thread(target=self.run_primary, daemon=True))
        if self.secondary is not None and self.secondary_keys:
            threads.append(threading.Thread(target=self.run_secondary, daemon=True))
        if not threads:
            return None
        for t in threads:
            t.start()
        try:
            while not self.done.wait(0.5):
                pass
        except KeyboardInterrupt:
            return None
        return self.failure


_DUR_RE = re.compile(r"([0-9]*\.?[0-9]+)(ns|us|µs|ms|s|m|h)")
_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(text):
    """Parse a duration like '2s', '500ms', '1m30s' or a bare number of seconds."""
    t = text.strip()
    sign = 1.0
    if t[:1] in "+-" and t:
        if t[0] == "-":
            sign = -1.0
        t = t[1:]
    if re.match(r"^[0-9]*\.?[0-9]+$", t):
        return sign * float(t)
    if not t:
        raise CfgError("invalid duration %s" % json.dumps(text))
    pos = 0
    total = 0.0
    for m in _DUR_RE.finditer(t):
        if m.start() != pos:
            raise CfgError("invalid duration %s" % json.dumps(text))
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos != len(t):
        raise CfgError("invalid duration %s" % json.dumps(text))
    return sign * total


# ---------------------------------------------------------------- CLI

USAGE = ("usage: python cfgpipe.py [--primary-store <base-url>] [--secondary-store <base-url>] "
         "[--secondary-store-poll-interval <duration>] [--primary-store-prefix <path>] "
         "[--secondary-store-key-prefix <prefix> --secondary-store-key-separator <sep>] "
         "[--watch] "
         "<schema-file> [arg-candidates...]\n")

VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator")


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--watch":
            opts["watch"] = True
            i += 1
            continue
        matched = False
        for flag in VALUE_FLAGS:
            if arg == "--" + flag:
                if i + 1 >= len(argv):
                    raise CfgError("option --%s requires a value" % flag)
                opts[flag] = argv[i + 1]
                i += 2
                matched = True
                break
            if arg.startswith("--" + flag + "="):
                opts[flag] = arg[len(flag) + 3:]
                i += 1
                matched = True
                break
        if not matched:
            break
    rest = argv[i:]
    # --watch carries no '=' so it can never be an arg candidate; accept it anywhere.
    if "--watch" in rest[1:]:
        opts["watch"] = True
        rest = rest[:1] + [a for a in rest[1:] if a != "--watch"]
    return opts, rest


DEFAULT_POLL_INTERVAL = 1.0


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
    watch = bool(opts.get("watch"))
    try:
        if ("secondary-store-key-prefix" in opts
                and "secondary-store-key-separator" not in opts):
            raise CfgError("setup error: --secondary-store-key-prefix requires "
                           "--secondary-store-key-separator")
        schema, params = load_schema(rest[0])
        if watch and opts.get("secondary-store"):
            if not any("secondary-store" in d for _n, d, _p in params):
                raise CfgError("setup error: watch mode with --secondary-store requires at "
                               "least one parameter declaring a secondary-store key")
        stores = {}
        for field, cls in (("primary-store", PrimaryStore),
                           ("secondary-store", SecondaryStore)):
            base_url = opts.get(field)
            needing = [n for n, d, _p in params if field in d]
            if not base_url:
                if needing:
                    raise CfgError("setup error: --%s not configured but required by "
                                   "parameter(s): %s"
                                   % (field, ", ".join(repr(n) for n in needing)))
            else:
                if field == "primary-store":
                    stores[field] = PrimaryStore(
                        base_url, prefix=opts.get("primary-store-prefix"))
                else:
                    stores[field] = SecondaryStore(
                        base_url, prefix=opts.get("secondary-store-key-prefix"),
                        separator=opts.get("secondary-store-key-separator", ""))
        interval = DEFAULT_POLL_INTERVAL
        if watch and "secondary-store" in stores:
            if "secondary-store-poll-interval" in opts:
                interval = parse_duration(opts["secondary-store-poll-interval"])
            if not interval > 0:
                raise CfgError("setup error: --secondary-store-poll-interval must be "
                               "strictly positive, got %s"
                               % json.dumps(opts["secondary-store-poll-interval"]))
            if not any("secondary-store" in d for _n, d, _p in params):
                raise CfgError("setup error: watch mode with --secondary-store requires at "
                               "least one parameter declaring a secondary-store key")
        cli = parse_cli_args(rest[1:])
        flat, layers = resolve_layers(params, cli, stores)
    except CfgError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    result = nest(typed_flat(flat, params), {n: p for n, _d, p in params})
    if not watch:
        sys.stdout.write(dump_json(result) + "\n")
        return 0
    for name, decl, _p in params:
        emit_event(name, decl["type"], None, flat[name])
    emit(result)
    watcher = Watcher(params, layers, stores.get("primary-store"),
                      stores.get("secondary-store"), interval)
    failure = watcher.run()
    if failure is not None:
        sys.stdout.flush()
        sys.stderr.write("error: %s\n" % failure)
        sys.stderr.flush()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
