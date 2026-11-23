#!/usr/bin/env python3
"""cfgpipe - resolve configuration parameters from layered sources.

Usage: python cfgpipe.py [--primary-store <base-url>] [--secondary-store <base-url>]
                         [--secondary-store-poll-interval <duration>] [--watch]
                         <schema-file> [arg-candidates...]

Each parameter's declared sources are consulted in the order default, env,
file, primary-store, secondary-store, arg; every provided value is parsed (a
parse failure halts resolution immediately) and later sources override earlier
ones. Resolved values are written to stdout as a JSON object using
type-native serialization (numbers, booleans, objects, arrays, strings);
change events use string representations.

With --watch, one change event per parameter is emitted at seed time, then the
resolved configuration line, then runtime change events from primary-store
long-poll monitoring and secondary-store polling (newline-delimited JSON).
"""
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TYPES = ("string", "integer", "float", "boolean", "duration", "pattern", "map",
         "list", "redacted")
CUSTOM_TYPES = ("port",)
ALL_TYPES = TYPES + CUSTOM_TYPES
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Consultation order: later sources override earlier ones.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "secondary-store", "arg")
WATCH_TIMEOUT = 300.0
PRIMARY_TIMEOUT = 10.0

_INT_RE = re.compile(r"[+-]?[0-9]+")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_PORT_RE = re.compile(r"[0-9]+")
_TRUE ={"true", "t", "1", "yes", "y", "on"}
_FALSE = {"false", "f", "0", "no", "n", "off"}
_DURATION_VALUE_RE = re.compile(r"(?:[0-9]+[hms])+")
_DURATION_PAIR_RE = re.compile(r"([0-9]+)([hms])")
_UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1}
REDACTED_MASK = "<masked>"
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


def _join(prefix, name):
    return f"{prefix}.{name}" if prefix else name


def is_parameter(obj):
    """A parameter declaration is an object with a string-valued `type` field."""
    return isinstance(obj, dict) and isinstance(obj.get("type"), str)


def iter_parameters(schema, parts=()):
    """Yield (composed path, path parts, declaration) in schema order.

    Path parts are kept separately because names may themselves contain dots.
    """
    for name, entry in schema.items():
        here = (*parts, name)
        if is_parameter(entry):
            yield ".".join(here), here, entry
        else:
            yield from iter_parameters(entry, here)


def _validate_group(group, prefix):
    where = f"group {prefix!r}" if prefix else "schema root"
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            raise CfgError(
                f"schema error: {where} carries source annotation {field!r}; "
                f"groups cannot hold a parameter value"
            )
    for name, entry in group.items():
        path = _join(prefix, name)
        if not isinstance(entry, dict):
            raise CfgError(
                f"schema error: entry {path!r} in {where} must be an object "
                f"(parameter declaration or group)"
            )
        if is_parameter(entry) and any(isinstance(v, dict) for v in entry.values()):
            # Object-valued children make this a group; groups must not
            # declare a `type` of their own.
            raise CfgError(
                f"schema error: group {path!r} defines a string-valued 'type' "
                f"field ({entry['type']!r}); groups cannot declare a type"
            )
        if is_parameter(entry):
            _validate_parameter(path, entry)
        else:
            _validate_group(entry, path)


def _validate_parameter(path, decl):
    ptype = decl["type"]
    if ptype not in ALL_TYPES:
        raise CfgError(
            f"schema error: parameter {path!r} has unrecognized type {ptype!r} "
            f"(expected one of {', '.join(ALL_TYPES)})"
        )
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                f"schema error: parameter {path!r} field {field!r} must be a string"
            )


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise CfgError("schema error: root must be a JSON object")
    if not schema:
        raise CfgError("schema error: root must be a non-empty JSON object")
    _validate_group(schema, "")
    for field in ("primary-store", "secondary-store"):
        owners = {}
        for path, _parts, decl in iter_parameters(schema):
            key = decl.get(field)
            if key is None:
                continue
            if key in owners:
                raise CfgError(
                    f"schema error: duplicate {field} key {key!r} declared by "
                    f"parameters {owners[key]!r} and {path!r}"
                )
            owners[key] = path


# ---------------------------------------------------------------- types


class Redacted:
    """Wrapper for a secret value; never rendered verbatim."""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return isinstance(other, Redacted) and other.value == self.value

    def __hash__(self):
        return hash(self.value)

    def __repr__(self):
        return "Redacted(<masked>)"


def parse_value(ptype, raw):
    """Parse raw text into the type's native value (see render/to_json)."""
    if ptype == "string":
        return raw
    if ptype == "redacted":
        return Redacted(raw)
    if ptype == "pattern":
        try:
            re.compile(raw)
        except re.error as exc:
            raise ParseError(f"invalid pattern {raw!r}: {exc}")
        return raw
    if ptype == "map":
        if raw == "":
            return {}
        result = {}
        for segment in raw.split(","):
            key, sep, value = segment.partition(":")
            if not sep:
                raise ParseError(
                    f"{raw!r} is not a valid map: entry {segment!r} has no ':' separator")
            result[key] = value
        return result
    if ptype == "list":
        return [] if raw == "" else raw.split(",")
    text = raw.strip()
    if ptype == "duration":
        if not _DURATION_VALUE_RE.fullmatch(text):
            raise ParseError(
                f"{raw!r} is not a valid duration (expected integer-unit pairs "
                "using h, m, s, e.g. 1m30s)")
        return sum(int(n) * _UNIT_SECONDS[u] for n, u in _DURATION_PAIR_RE.findall(text))
    if ptype == "integer":
        if not _INT_RE.fullmatch(text):
            raise ParseError(f"{raw!r} is not a valid decimal integer")
        return int(text)
    if ptype == "float":
        if not _FLOAT_RE.fullmatch(text):
            raise ParseError(f"{raw!r} is not a valid float")
        return float(text)
    if ptype == "boolean":
        low = raw.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ParseError(f"{raw!r} is not a valid boolean")
    if ptype == "port":
        if not _PORT_RE.fullmatch(text):
            raise ParseError(f"{raw!r} is not a valid port (base-10 integer 0-65535)")
        value = int(text)
        if value > 65535:
            raise ParseError(f"{raw!r} is out of range for a port (0-65535)")
        return str(value)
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


def _http(url, data=None, timeout=PRIMARY_TIMEOUT):
    """Perform a request; return (status, body). ConnectorError on transport failure."""
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read() or b""
        except Exception:
            body = b""
        return exc.code, body
    except Exception as exc:  # network errors, invalid URL, timeouts
        raise ConnectorError(f"request to {url} failed: {exc}")


def _q(key):
    return urllib.parse.quote(key, safe="")


class PrimaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def lookup_versioned(self, key):
        """Return (value, version) for key, None if missing; ConnectorError on failure."""
        url = f"{self.base_url}/v1/primary/kv?key={_q(key)}"
        status, body = _http(url)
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
        return data["value"], data["version"]

    def lookup(self, key):
        found = self.lookup_versioned(key)
        return None if found is None else found[0]

    def watch(self, cursor, keys):
        """Long-poll for updates; return (next cursor, [(key, value, version)])."""
        query = "&".join([f"cursor={cursor}"] + [f"key={_q(k)}" for k in keys])
        url = f"{self.base_url}/v1/primary/watch?{query}"
        status, body = _http(url, timeout=WATCH_TIMEOUT)
        if status != 200:
            raise ConnectorError(f"unexpected HTTP status {status} from {url}")
        data = _decode_json(body)
        if (not isinstance(data, dict) or type(data.get("cursor")) is not int
                or not isinstance(data.get("events"), list)):
            raise ConnectorError(f"malformed watch response from {url}")
        events = []
        for item in data["events"]:
            if (not isinstance(item, dict) or not isinstance(item.get("key"), str)
                    or not isinstance(item.get("value"), str)
                    or type(item.get("version")) is not int):
                raise ConnectorError(f"malformed watch event from {url}")
            events.append((item["key"], item["value"], item["version"]))
        return data["cursor"], events


class SecondaryStore:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def lookup(self, key):
        url = f"{self.base_url}/v1/secondary/kv?key={_q(key)}"
        status, body = _http(url)
        data = _decode_json(body) if body.strip() else None
        if status in (200, 404) and isinstance(data, dict) and data.get("found") is False:
            return None
        if status == 404 and data is None:
            return None
        if status != 200:
            raise ConnectorError(f"unexpected HTTP status {status} from {url}")
        if (not isinstance(data, dict) or data.get("found") is not True
                or not isinstance(data.get("value"), str)):
            raise ConnectorError(f"malformed response from {url}")
        return data["value"]

    def batch_read(self, keys):
        """Return a list of (key, status, value-or-None) in request order."""
        url = f"{self.base_url}/v1/secondary/batch-read"
        status, body = _http(url, data=json.dumps({"keys": list(keys)}).encode())
        if status != 200:
            raise ConnectorError(f"unexpected HTTP status {status} from {url}")
        data = _decode_json(body)
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list) or len(items) != len(keys):
            raise ConnectorError(f"malformed batch-read response from {url}")
        out = []
        for key, item in zip(keys, items):
            if not isinstance(item, dict) or item.get("status") not in ("ok", "missing", "error"):
                raise ConnectorError(f"malformed batch-read item from {url}")
            if item["status"] == "ok":
                if not isinstance(item.get("value"), str):
                    raise ConnectorError(f"malformed batch-read item from {url}")
                out.append((key, "ok", item["value"]))
            else:
                out.append((key, item["status"], None))
        return out


def _skeleton(group):
    """Nested dict mirroring the group hierarchy (groups only, no leaves)."""
    return {name: _skeleton(entry) for name, entry in group.items()
            if not is_parameter(entry)}


class Param:
    """Per-parameter resolution state: the parsed value held by each source."""

    def __init__(self, path, parts, decl):
        self.path, self.parts, self.decl = path, parts, decl
        self.type = decl["type"]
        self.layers = {}         # source -> parsed native value
        self.primary_version = None

    def effective(self):
        for source in reversed(RESOLUTION_ORDER):
            if source in self.layers:
                return self.layers[source]
        return None

    def effective_source(self):
        for source in reversed(RESOLUTION_ORDER):
            if source in self.layers:
                return source
        return None


def compose_primary_key(prefix, key):
    """Apply the --primary-store-prefix folder composition to a declared key."""
    if prefix is None:
        return key
    prefix = prefix.strip("/")
    key = key.lstrip("/")
    return f"{prefix}/{key}" if prefix else key


def compose_secondary_key(prefix, separator, key):
    """Apply --secondary-store-key-prefix/--secondary-store-key-separator."""
    if not prefix:
        return key
    return f"{prefix}{separator or ''}{key}"


def store_key(stores, source, decl):
    """Runtime store key for a parameter's declared primary/secondary key."""
    key = decl[source]
    mapper = stores.get("keymap", {}).get(source)
    return mapper(key) if mapper else key


def _seed_raw(source, decl, args, stores, param):
    key = decl[source]
    if source in ("primary-store", "secondary-store"):
        key = store_key(stores, source, decl)
    try:
        if source == "primary-store":
            found = stores["primary"].lookup_versioned(key)
            if found is None:
                return None
            param.primary_version = found[1]
            return found[0]
        if source == "secondary-store":
            return stores["secondary"].lookup(key)
    except ConnectorError as exc:
        raise CfgError(
            f"{source} error: parameter {param.path!r} from source {source!r}: {exc}"
        )
    if source == "arg":
        return args.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "env":
        return os.environ.get(key)
    return key  # default


def seed(schema, args, stores):
    """Resolve every parameter; return the list of Param states (schema order)."""
    params = []
    unresolved = []
    for path, parts, decl in iter_parameters(schema):
        param = Param(path, parts, decl)
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = _seed_raw(source, decl, args, stores, param)
            if raw is None:
                continue
            try:
                param.layers[source] = parse_value(decl["type"], raw)
            except ParseError as exc:
                raise CfgError(
                    f"parse error: parameter {path!r} from source {source!r} "
                    f"(type {decl['type']}): {exc}"
                )
        if param.effective() is None:
            unresolved.append(path)
        params.append(param)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return params


def build_output(schema, params):
    resolved = _skeleton(schema)
    for param in params:
        node = resolved
        for part in param.parts[:-1]:
            node = node[part]
        node[param.parts[-1]] = to_json_value(param.type, param.effective())
    return resolved


def resolve(schema, args, stores):
    return build_output(schema, seed(schema, args, stores))


# ---------------------------------------------------------------- watch


def format_duration(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    out = ""
    if hours:
        out += f"{hours}h"
    if minutes:
        out += f"{minutes}m"
    if secs or not out:
        out += f"{secs}s"
    return out


def render(ptype, value):
    """String representation used in change events."""
    if value is None:
        return ""
    if ptype == "float":
        return format(value, ".6f")
    if ptype == "integer":
        return str(value)
    if ptype == "boolean":
        return "true" if value else "false"
    if ptype == "duration":
        return format_duration(value)
    if ptype == "map":
        return ",".join(f"{k}:{value[k]}" for k in sorted(value))
    if ptype == "list":
        return ",".join(value)
    if ptype == "redacted":
        return REDACTED_MASK
    return value


class _Raw:
    """Pre-serialized JSON fragment (numbers that need exact formatting)."""

    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def to_json_value(ptype, value):
    """Type-native JSON value for the resolved configuration."""
    if ptype in ("integer", "float"):
        return _Raw(render(ptype, value))
    if ptype == "boolean":
        return bool(value)
    if ptype == "map":
        return {k: value[k] for k in sorted(value)}
    if ptype == "list":
        return list(value)
    return render(ptype, value)


def dump_json(obj, compact=False):
    item_sep, key_sep = (",", ":") if compact else (", ", ": ")
    if isinstance(obj, _Raw):
        return obj.text
    if isinstance(obj, dict):
        return "{" + item_sep.join(
            json.dumps(k) + key_sep + dump_json(v, compact) for k, v in obj.items()) + "}"
    if isinstance(obj, list):
        return "[" + item_sep.join(dump_json(v, compact) for v in obj) + "]"
    return json.dumps(obj)


class Emitter:
    def __init__(self):
        self.lock = threading.Lock()

    def line(self, obj):
        with self.lock:
            sys.stdout.write(dump_json(obj, compact=True) + "\n")
            sys.stdout.flush()

    def event(self, param, previous, current):
        self.line({
            "path": param.path,
            "type": param.type,
            "previous": render(param.type, previous),
            "current": render(param.type, current),
        })


def _fatal(msg):
    try:
        sys.stdout.flush()
    except Exception:
        pass
    sys.stderr.write(f"cfgpipe: {msg}\n")
    sys.stderr.flush()
    os._exit(1)


class Watcher:
    def __init__(self, params, stores, emitter, interval):
        self.params = params
        self.stores = stores
        self.emitter = emitter
        self.interval = interval
        self.state_lock = threading.Lock()
        self.by_primary = {store_key(stores, "primary-store", p.decl): p for p in params
                           if "primary-store" in p.decl}
        self.by_secondary = {store_key(stores, "secondary-store", p.decl): p for p in params
                             if "secondary-store" in p.decl}
        self.secondary_seen = {}   # key -> last successful representation

    def _set_layer(self, param, source, value):
        before = param.effective()
        param.layers[source] = value
        after = param.effective()
        if after != before:
            self.emitter.event(param, before, after)

    def primary_loop(self):
        store = self.stores["primary"]
        keys = list(self.by_primary)
        cursor = 0
        try:
            while True:
                cursor, events = store.watch(cursor, keys)
                with self.state_lock:
                    for key, raw, version in events:
                        param = self.by_primary.get(key)
                        if param is None:
                            continue
                        if param.primary_version is not None and version <= param.primary_version:
                            continue
                        param.primary_version = version
                        try:
                            value = parse_value(param.type, raw)
                        except ParseError:
                            continue
                        self._set_layer(param, "primary-store", value)
        except ConnectorError as exc:
            _fatal(f"primary-store watch error: {exc}")
        except Exception as exc:
            _fatal(f"primary-store watch error: {exc}")

    def secondary_loop(self):
        store = self.stores["secondary"]
        keys = list(self.by_secondary)
        try:
            while True:
                try:
                    results = store.batch_read(keys)
                except ConnectorError:
                    # Operational failure for every key this cycle: keep the
                    # last successful observations and retry next cycle.
                    results = []
                with self.state_lock:
                    for key, status, raw in results:
                        if status != "ok":
                            continue
                        param = self.by_secondary[key]
                        try:
                            value = parse_value(param.type, raw)
                        except ParseError:
                            continue
                        if key not in self.secondary_seen:
                            # Baseline observation: reported as a first assignment
                            # unless a CLI argument overrides the parameter.
                            self.secondary_seen[key] = value
                            param.layers["secondary-store"] = value
                            if param.effective_source() == "secondary-store":
                                self.emitter.event(param, None, value)
                            continue
                        if value == self.secondary_seen[key]:
                            continue
                        self.secondary_seen[key] = value
                        self._set_layer(param, "secondary-store", value)
                time.sleep(self.interval)
        except ConnectorError as exc:
            _fatal(f"secondary-store poll error: {exc}")
        except Exception as exc:
            _fatal(f"secondary-store poll error: {exc}")

    def run(self):
        threads = []
        if self.by_primary and self.stores.get("primary"):
            threads.append(threading.Thread(target=self.primary_loop, daemon=True))
        if self.by_secondary and self.stores.get("secondary") and self.interval:
            threads.append(threading.Thread(target=self.secondary_loop, daemon=True))
        if not threads:
            return 0
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            for t in threads:
                t.join(timeout=1.0)
        return 0


# ---------------------------------------------------------------- main


USAGE = ("usage: cfgpipe.py [--primary-store <base-url>] [--secondary-store <base-url>] "
         "[--secondary-store-poll-interval <duration>] [--primary-store-prefix <path>] "
         "[--secondary-store-key-prefix <prefix>] [--secondary-store-key-separator <sep>] "
         "[--watch] "
         "<schema-file> [arg-candidates...]")

VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator")

_DURATION_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0,
                   "m": 60.0, "h": 3600.0}
_DURATION_PART = re.compile(r"([0-9]*\.?[0-9]+)(ns|us|µs|ms|s|m|h)")


def parse_duration(text):
    """Parse a Go-style duration ("2s", "500ms", "1m30s"; bare number = seconds)."""
    t = text.strip()
    sign = 1.0
    if t[:1] in "+-" and t:
        sign = -1.0 if t[0] == "-" else 1.0
        t = t[1:]
    if not t:
        raise CfgError(f"invalid duration {text!r}")
    if re.fullmatch(r"[0-9]*\.?[0-9]+", t):
        return sign * float(t)
    pos, total = 0, 0.0
    while pos < len(t):
        m = _DURATION_PART.match(t, pos)
        if not m:
            raise CfgError(f"invalid duration {text!r}")
        total += float(m.group(1)) * _DURATION_UNITS[m.group(2)]
        pos = m.end()
    return sign * total


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {name: None for name in VALUE_FLAGS}
    opts["watch"] = False
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--watch":
            opts["watch"] = True
            i += 1
            continue
        for name in VALUE_FLAGS:
            flag = "--" + name
            if item == flag:
                if i + 1 >= len(argv):
                    raise CfgError(f"{flag} requires a value")
                opts[name] = argv[i + 1]
                i += 2
                break
            if item.startswith(flag + "="):
                opts[name] = item[len(flag) + 1:]
                i += 1
                break
        else:
            break
    return opts, argv[i:]


def setup_stores(schema, opts):
    stores = {}
    for name, field, cls in (("primary", "primary-store", PrimaryStore),
                             ("secondary", "secondary-store", SecondaryStore)):
        base_url = opts[field]
        users = [p for p, _parts, d in iter_parameters(schema) if field in d]
        if users and not base_url:
            raise CfgError(
                f"{name} store not configured (--{field} missing) but required by "
                "parameter(s): " + ", ".join(users)
            )
        stores[name] = cls(base_url) if base_url else None
    primary_prefix = opts["primary-store-prefix"]
    sec_prefix = opts["secondary-store-key-prefix"]
    sec_sep = opts["secondary-store-key-separator"]
    stores["keymap"] = {
        "primary-store": lambda k: compose_primary_key(primary_prefix, k),
        "secondary-store": lambda k: compose_secondary_key(sec_prefix, sec_sep, k),
    }
    return stores


def check_key_prefix_setup(opts):
    if (opts["secondary-store-key-prefix"] is not None
            and opts["secondary-store-key-separator"] is None):
        raise CfgError("--secondary-store-key-prefix requires "
                       "--secondary-store-key-separator")


def check_watch_setup(schema, opts):
    """Validate secondary-store watch requirements; return poll interval (seconds)."""
    if not (opts["watch"] and opts["secondary-store"]):
        return None
    raw = opts["secondary-store-poll-interval"]
    interval = 1.0 if raw is None else parse_duration(raw)
    if not interval > 0:
        raise CfgError(f"secondary-store poll interval must be strictly positive (got {raw!r})")
    if not any("secondary-store" in d for _p, _parts, d in iter_parameters(schema)):
        raise CfgError("watch mode with --secondary-store requires at least one parameter "
                       "declaring a secondary-store key")
    return interval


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
        check_key_prefix_setup(opts)
        schema = load_schema(rest[0])
        interval = check_watch_setup(schema, opts)
        stores = setup_stores(schema, opts)
        params = seed(schema, parse_args(rest[1:]), stores)
    except CfgError as exc:
        print(f"cfgpipe: {exc}", file=sys.stderr)
        return 1
    if not opts["watch"]:
        sys.stdout.write(dump_json(build_output(schema, params)) + "\n")
        return 0
    emitter = Emitter()
    for param in params:
        emitter.event(param, None, param.effective())
    emitter.line(build_output(schema, params))
    return Watcher(params, stores, emitter, interval).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
