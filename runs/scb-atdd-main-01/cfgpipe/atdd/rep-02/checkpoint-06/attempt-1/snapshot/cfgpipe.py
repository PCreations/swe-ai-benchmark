#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution + primary store)."""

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

SOURCE_ORDER = ("default", "env", "file", "primary-store", "secondary-store", "arg")
STORE_SOURCES = ("primary-store", "secondary-store")
WATCH_TIMEOUT = 300
DEFAULT_POLL_INTERVAL = 1.0
PRIMARY_TIMEOUT = 15
SOURCE_FIELDS = set(SOURCE_ORDER)


class CfgError(Exception):
    """Fatal error: reported on stderr, exit non-zero."""


class ParseError(Exception):
    """A raw value could not be parsed against the declared type."""


# ------------------------------------------------------------------ types
#
# Parsers return a type-native Python value.  Each type also provides a
# string representation (used in change events and for change detection) and
# a JSON serialization (used in the resolved configuration).

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_TRUE = {"true", "1", "yes", "y", "on", "t"}
_FALSE = {"false", "0", "no", "n", "off", "f"}
_DUR_FULL_RE = re.compile(r"^(?:[0-9]+[hms])+$")
_DUR_PART_RE = re.compile(r"([0-9]+)([hms])")
_DUR_SECONDS = {"h": 3600, "m": 60, "s": 1}
MASK = "<masked>"


class Secret:
    """Wrapper for redacted values; never renders the underlying value."""

    __slots__ = ("_value",)

    def __init__(self, value):
        self._value = value

    def __eq__(self, other):
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self):
        return hash(self._value)

    def __repr__(self):
        return MASK

    __str__ = __repr__


def parse_string(raw):
    return raw


def parse_integer(raw):
    s = raw.strip()
    if not _INT_RE.match(s):
        raise ParseError(f"{raw!r} is not a valid decimal integer")
    return int(s)


def parse_float(raw):
    s = raw.strip()
    if not _FLOAT_RE.match(s):
        raise ParseError(f"{raw!r} is not a valid decimal number")
    value = float(s)
    if not math.isfinite(value):
        raise ParseError(f"{raw!r} is out of range for a float")
    return value


def parse_port(raw):
    s = raw.strip()
    if not s or not s.isascii() or not s.isdigit():
        raise ParseError(f"{raw!r} is not a valid base-10 port number")
    value = int(s)
    if value > 65535:
        raise ParseError(f"{raw!r} is out of range for a port (0-65535)")
    return value


def parse_boolean(raw):
    s = raw.strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise ParseError(f"{raw!r} is not a recognized boolean value")


def parse_duration_value(raw):
    if not _DUR_FULL_RE.match(raw):
        raise ParseError(
            f"{raw!r} is not a valid duration (expected integer-unit pairs "
            "using units h, m, s, e.g. '1m30s')"
        )
    return sum(int(n) * _DUR_SECONDS[u] for n, u in _DUR_PART_RE.findall(raw))


def format_duration(total):
    if total == 0:
        return "0s"
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    out = ""
    if hours:
        out += f"{hours}h"
    if minutes:
        out += f"{minutes}m"
    if seconds:
        out += f"{seconds}s"
    return out


def parse_pattern(raw):
    try:
        re.compile(raw)
    except (re.error, RecursionError, OverflowError, ValueError) as exc:
        raise ParseError(f"invalid regular expression {raw!r}: {exc}")
    return raw


def parse_map(raw):
    result = {}
    if raw == "":
        return result
    for segment in raw.split(","):
        if ":" not in segment:
            raise ParseError(
                f"map entry {segment!r} in {raw!r} has no ':' separator "
                "(expected key:value)"
            )
        key, value = segment.split(":", 1)
        result[key] = value
    return result


def parse_list(raw):
    return [] if raw == "" else raw.split(",")


def parse_redacted(raw):
    return Secret(raw)


PARSERS = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
    "port": parse_port,
    "duration": parse_duration_value,
    "pattern": parse_pattern,
    "map": parse_map,
    "list": parse_list,
    "redacted": parse_redacted,
}
KNOWN_TYPES = tuple(PARSERS)


def string_repr(ptype, value):
    """String representation used in change events."""
    if value is None:
        return ""
    if ptype == "float":
        return f"{value:.6f}"
    if ptype == "boolean":
        return "true" if value else "false"
    if ptype in ("integer", "port"):
        return str(value)
    if ptype == "duration":
        return format_duration(value)
    if ptype == "map":
        return ",".join(f"{k}:{value[k]}" for k in sorted(value))
    if ptype == "list":
        return ",".join(value)
    if ptype == "redacted":
        return MASK
    return value


def compare_key(ptype, value):
    """Key deciding whether a value change is externally visible."""
    if ptype == "redacted":
        return value
    return string_repr(ptype, value)


def json_text(ptype, value):
    """Type-native JSON serialization (as JSON text) of a resolved value."""
    if ptype in ("integer", "float"):
        return string_repr(ptype, value)
    if ptype == "boolean":
        return "true" if value else "false"
    return json.dumps(string_repr(ptype, value))


class RawJSON:
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def dump_json(obj, compact=False):
    """Serialize nested dicts whose leaves are RawJSON fragments."""
    if isinstance(obj, RawJSON):
        return obj.text
    sep, kv = (",", ":") if compact else (", ", ": ")
    if isinstance(obj, list):
        return "[" + sep.join(dump_json(v, compact) for v in obj) + "]"
    if not isinstance(obj, dict):
        return json.dumps(obj)
    items = (json.dumps(k) + kv + dump_json(v, compact) for k, v in obj.items())
    return "{" + sep.join(items) + "}"


# ------------------------------------------------------------------ schema

def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CfgError(f"schema: duplicate key {key!r}")
        result[key] = value
    return result


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    except UnicodeDecodeError as exc:
        raise CfgError(f"schema file {path!r} is not valid UTF-8: {exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CfgError(f"schema file {path!r} is not valid JSON: {exc}")
    validate_schema(schema)
    return schema


def is_parameter(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def iter_parameters(schema, prefix=()):
    """Yield (path_tuple, declaration) for every parameter, depth-first."""
    for name, node in schema.items():
        path = prefix + (name,)
        if is_parameter(node):
            yield path, node
        else:
            yield from iter_parameters(node, path)


def dotted(path):
    return ".".join(path)


def _validate_parameter(path, decl):
    name = dotted(path)
    ptype = decl["type"]
    if ptype not in PARSERS:
        raise CfgError(
            f"schema: parameter {name!r}: unknown type {ptype!r} "
            f"(expected one of {', '.join(KNOWN_TYPES)})"
        )
    for field in SOURCE_ORDER:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                f"schema: parameter {name!r}: field {field!r} must be a string"
            )


def _validate_group(path, group):
    where = f"group {dotted(path)!r}" if path else "schema root"
    if not group:
        raise CfgError(f"schema: {where}: must not be empty")
    if "type" in group and not isinstance(group["type"], dict):
        raise CfgError(
            f"schema: {where}: field 'type' must be a string (parameter) "
            f"or an object (nested group)"
        )
    for field in SOURCE_ORDER:
        if field in group and not isinstance(group[field], dict):
            raise CfgError(
                f"schema: {where}: groups must not carry source annotation {field!r}"
            )
    for name, node in group.items():
        child = path + (name,)
        if not isinstance(node, dict):
            raise CfgError(
                f"schema: {where}: entry {name!r} ({dotted(child)!r}) must be an object"
            )
        if is_parameter(node):
            _validate_parameter(child, node)
        else:
            _validate_group(child, node)


def validate_schema(schema):
    if not isinstance(schema, dict):
        raise CfgError("schema: root must be a JSON object")
    _validate_group((), schema)
    for source in STORE_SOURCES:
        owners = {}
        for path, decl in iter_parameters(schema):
            key = decl.get(source)
            if key is None:
                continue
            name = dotted(path)
            if key in owners:
                raise CfgError(
                    f"schema: parameters {owners[key]!r} and {name!r} share "
                    f"{source} key {key!r}"
                )
            owners[key] = name


# ------------------------------------------------------------------ sources

def parse_cli_args(argv):
    """Map arg name -> value for `--name=value` / `-name=value`; last wins."""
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
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError):
        return None
    content = content.strip()
    return content if content else None




# ------------------------------------------------------------------ http

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _quote(value):
    return urllib.parse.quote(value, safe="", encoding="utf-8")


def http_request(url, where, data=None, timeout=PRIMARY_TIMEOUT):
    """Return (status, decoded-JSON-or-None). Raises CfgError on transport failure."""
    headers = {}
    if data is not None:
        data = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read()
        except Exception:
            body = b""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise CfgError(f"{where}: request failed: {reason}")
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    return status, parsed


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


class PrimaryStore:
    """Client for the network-backed primary store."""

    def __init__(self, base_url, prefix=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = None if prefix is None else prefix.strip("/")

    def compose(self, key):
        if self.prefix is None:
            return key
        key = key.lstrip("/")
        return f"{self.prefix}/{key}" if self.prefix else key

    def get(self, key):
        """Return (value, version) or None when the key is missing."""
        url = f"{self.base_url}/v1/primary/kv?key={_quote(key)}"
        where = f"primary store: key {key!r}"
        status, data = http_request(url, where)
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise CfgError(f"{where}: malformed 404 response")
        if status != 200:
            raise CfgError(f"{where}: unexpected HTTP status {status}")
        if not isinstance(data, dict):
            raise CfgError(f"{where}: malformed response body")
        if data.get("found") is not True:
            raise CfgError(f"{where}: malformed response ('found' is not true)")
        value = data.get("value")
        if not isinstance(value, str):
            raise CfgError(f"{where}: malformed response ('value' is not a string)")
        version = data.get("version")
        return value, (version if _is_int(version) else None)

    def watch(self, cursor, keys):
        """Return (next_cursor, [(key, value, version), ...])."""
        query = urllib.parse.urlencode(
            [("cursor", str(cursor))] + [("key", k) for k in keys],
            quote_via=urllib.parse.quote, safe="",
        )
        url = f"{self.base_url}/v1/primary/watch?{query}"
        where = "primary store watch"
        status, data = http_request(url, where, timeout=WATCH_TIMEOUT)
        if status != 200:
            raise CfgError(f"{where}: unexpected HTTP status {status}")
        if not isinstance(data, dict):
            raise CfgError(f"{where}: malformed response body")
        next_cursor = data.get("cursor")
        events = data.get("events")
        if not _is_int(next_cursor):
            raise CfgError(f"{where}: malformed response ('cursor' is not an integer)")
        if not isinstance(events, list):
            raise CfgError(f"{where}: malformed response ('events' is not an array)")
        result = []
        for item in events:
            if not isinstance(item, dict):
                raise CfgError(f"{where}: malformed event (not an object)")
            key, value, version = item.get("key"), item.get("value"), item.get("version")
            if not isinstance(key, str) or not isinstance(value, str) or not _is_int(version):
                raise CfgError(f"{where}: malformed event {item!r}")
            result.append((key, value, version))
        return next_cursor, result


class SecondaryStore:
    """Client for the poll-based secondary store."""

    def __init__(self, base_url, prefix=None, separator=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix or None
        self.separator = separator or ""

    def compose(self, key):
        if self.prefix is None:
            return key
        return f"{self.prefix}{self.separator}{key}"

    def get(self, key):
        """Return (value, None) or None when the key is missing."""
        url = f"{self.base_url}/v1/secondary/kv?key={_quote(key)}"
        where = f"secondary store: key {key!r}"
        status, data = http_request(url, where)
        if status not in (200, 404):
            raise CfgError(f"{where}: unexpected HTTP status {status}")
        if not isinstance(data, dict):
            raise CfgError(f"{where}: malformed response body")
        found = data.get("found")
        if found is False:
            return None
        if found is not True or status != 200:
            raise CfgError(f"{where}: malformed response ('found' is not a boolean)")
        value = data.get("value")
        if not isinstance(value, str):
            raise CfgError(f"{where}: malformed response ('value' is not a string)")
        return value, None

    def batch_read(self, keys):
        """Return {key: ("ok", value) | ("missing",) | ("error", msg)}."""
        url = f"{self.base_url}/v1/secondary/batch-read"
        where = "secondary store batch-read"
        status, data = http_request(url, where, data={"keys": list(keys)})
        if status != 200:
            raise CfgError(f"{where}: unexpected HTTP status {status}")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise CfgError(f"{where}: malformed response body")
        items = data["items"]
        result = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if not isinstance(key, str):
                key = keys[index] if index < len(keys) else None
            if key is None:
                continue
            st = item.get("status")
            if st == "ok" and isinstance(item.get("value"), str):
                result[key] = ("ok", item["value"])
            elif st == "missing":
                result[key] = ("missing",)
            else:
                result[key] = ("error", item.get("error"))
        return result


# ------------------------------------------------------------------ resolution

class Param:
    def __init__(self, path, decl):
        self.path = path
        self.name = dotted(path)
        self.decl = decl
        self.type = decl["type"]
        self.parser = PARSERS[self.type]
        self.layers = {}           # source -> parsed type-native value
        self.primary_version = None

    def effective(self):
        for source in reversed(SOURCE_ORDER):
            if self.layers.get(source) is not None:
                return self.layers[source]
        return None


def lookup_source(source, key, cli_values, stores):
    """Return (raw, version) or None."""
    if source == "default":
        return key, None
    if source == "env":
        raw = os.environ.get(key)
    elif source == "file":
        raw = read_file_source(key)
    elif source in STORE_SOURCES:
        store = stores[source]
        return store.get(store.compose(key))
    elif source == "arg":
        raw = cli_values.get(key)
    else:
        raw = None
    return None if raw is None else (raw, None)


def seed(schema, cli_values, stores):
    params = []
    unresolved = []
    for path, decl in iter_parameters(schema):
        param = Param(path, decl)
        for source in SOURCE_ORDER:
            if source not in decl:
                continue
            found = lookup_source(source, decl[source], cli_values, stores)
            if found is None:
                continue
            raw, version = found
            try:
                param.layers[source] = param.parser(raw)
            except ParseError as exc:
                raise CfgError(
                    f"parameter {param.name!r}: source {source!r}: "
                    f"cannot parse as {param.type}: {exc}"
                )
            if source == "primary-store":
                param.primary_version = version
        if param.effective() is None:
            unresolved.append(param.name)
        params.append(param)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return params


def build_config(params):
    resolved = {}
    for param in params:
        target = resolved
        for part in param.path[:-1]:
            target = target.setdefault(part, {})
        value = param.effective()
        if param.type == "map":
            leaf = dict(value)
        elif param.type == "list":
            leaf = list(value)
        else:
            leaf = RawJSON(json_text(param.type, value))
        target[param.path[-1]] = leaf
    return resolved


def resolve(schema, cli_values, stores=None):
    return build_config(seed(schema, cli_values, stores or {}))


# ------------------------------------------------------------------ watch mode

class Emitter:
    def __init__(self):
        self.lock = threading.RLock()

    def line(self, obj):
        text = dump_json(obj, compact=True)
        with self.lock:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()

    def event(self, param, previous, current):
        self.line({
            "path": param.name,
            "type": param.type,
            "previous": string_repr(param.type, previous),
            "current": string_repr(param.type, current),
        })


def fatal(message):
    try:
        sys.stdout.flush()
    except Exception:
        pass
    sys.stderr.write(f"cfgpipe: error: {message}\n")
    sys.stderr.flush()
    os._exit(1)


def apply_layer(emitter, param, source, value):
    """Apply an already-parsed runtime value; emit an event on visible change.

    Must be called with emitter.lock held."""
    before = param.effective()
    param.layers[source] = value
    after = param.effective()
    if compare_key(param.type, before) != compare_key(param.type, after):
        emitter.event(param, before, after)


def apply_raw(emitter, param, source, raw):
    """Parse and apply a runtime value.  Returns False on parse failure."""
    try:
        value = param.parser(raw)
    except ParseError:
        return False
    apply_layer(emitter, param, source, value)
    return True


def primary_loop(store, params, emitter):
    by_key = {store.compose(p.decl["primary-store"]): p
              for p in params if "primary-store" in p.decl}
    keys = list(by_key)
    cursor = 0
    try:
        while True:
            cursor, events = store.watch(cursor, keys)
            with emitter.lock:
                for key, raw, version in events:
                    param = by_key.get(key)
                    if param is None:
                        continue
                    if param.primary_version is not None and version <= param.primary_version:
                        continue
                    if apply_raw(emitter, param, "primary-store", raw):
                        param.primary_version = version
    except CfgError as exc:
        fatal(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        fatal(f"primary store watch: {exc}")


def secondary_loop(store, params, emitter, interval):
    by_key = {store.compose(p.decl["secondary-store"]): p
              for p in params if "secondary-store" in p.decl}
    keys = list(by_key)
    last = {}  # key -> last successfully observed representation
    while True:
        try:
            observed = store.batch_read(keys)
        except Exception as exc:  # per-cycle failure: keep monitoring
            sys.stderr.write(f"cfgpipe: warning: {exc}\n")
            sys.stderr.flush()
            observed = {}
        with emitter.lock:
            for key, param in by_key.items():
                obs = observed.get(key)
                if obs is None or obs[0] != "ok":
                    continue
                try:
                    value = param.parser(obs[1])
                except ParseError:
                    continue
                value_key = compare_key(param.type, value)
                if key in last and last[key] == value_key:
                    continue
                last[key] = value_key
                apply_layer(emitter, param, "secondary-store", value)
        time.sleep(interval)


# ------------------------------------------------------------------ cli

USAGE = (
    "usage: python cfgpipe.py [--primary-store URL] [--secondary-store URL] "
    "[--secondary-store-poll-interval DURATION] [--primary-store-prefix PATH] "
    "[--secondary-store-key-prefix PREFIX --secondary-store-key-separator SEP] [--watch] <schema-file> [arg-candidates...]"
)

_DURATION_UNITS = {
    "ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0,
}
_DURATION_PART = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(ns|us|µs|ms|s|m|h)")


def parse_duration(text):
    """Parse a Go-style duration (e.g. '2s', '1m30s', '500ms') into seconds."""
    s = text.strip()
    sign = 1.0
    if s[:1] in "+-" and s:
        sign = -1.0 if s[0] == "-" else 1.0
        s = s[1:]
    if not s:
        raise CfgError(f"invalid duration {text!r}")
    try:
        return sign * float(s)  # bare number: seconds
    except ValueError:
        pass
    total = 0.0
    pos = 0
    while pos < len(s):
        m = _DURATION_PART.match(s, pos)
        if not m:
            raise CfgError(f"invalid duration {text!r}")
        total += float(m.group(1)) * _DURATION_UNITS[m.group(2)]
        pos = m.end()
    return sign * total


VALUE_FLAGS = ("primary-store", "secondary-store", "secondary-store-poll-interval",
               "primary-store-prefix", "secondary-store-key-prefix",
               "secondary-store-key-separator")
BOOL_FLAGS = ("watch",)


def parse_global_flags(argv):
    """Consume global flags preceding the schema path."""
    flags = {name: None for name in VALUE_FLAGS}
    flags["watch"] = False
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--":
            i += 1
            break
        if not item.startswith("--"):
            break
        body = item[2:]
        name, eq, value = body.partition("=")
        if name in VALUE_FLAGS:
            if eq:
                flags[name] = value
                i += 1
            else:
                if i + 1 >= len(argv):
                    raise CfgError(f"--{name} requires a value")
                flags[name] = argv[i + 1]
                i += 2
        elif name in BOOL_FLAGS and not eq:
            flags[name] = True
            i += 1
        else:
            break
    return flags, argv[i:]


def _make_stores(flags, schema):
    stores = {}
    for source in STORE_SOURCES:
        url = flags[source]
        if url is not None:
            if not url:
                raise CfgError(f"--{source} requires a non-empty base URL")
            if source == "primary-store":
                stores[source] = PrimaryStore(url, flags["primary-store-prefix"])
            else:
                stores[source] = SecondaryStore(
                    url, flags["secondary-store-key-prefix"],
                    flags["secondary-store-key-separator"])
        else:
            needing = [dotted(p) for p, d in iter_parameters(schema) if source in d]
            if needing:
                raise CfgError(
                    f"{source.replace('-', ' ')} not configured (--{source} missing) "
                    "but required by parameter(s): " + ", ".join(needing)
                )
    return stores


def main(argv):
    flags, rest = parse_global_flags(argv)
    if (flags["secondary-store-key-prefix"] is not None
            and flags["secondary-store-key-separator"] is None):
        raise CfgError(
            "--secondary-store-key-prefix requires --secondary-store-key-separator")
    if not rest:
        raise CfgError(USAGE)
    schema = load_schema(rest[0])
    cli_values = parse_cli_args(rest[1:])
    stores = _make_stores(flags, schema)

    interval = None
    if flags["watch"] and "secondary-store" in stores:
        raw = flags["secondary-store-poll-interval"]
        interval = DEFAULT_POLL_INTERVAL if raw is None else parse_duration(raw)
        if not interval > 0:
            raise CfgError(
                f"--secondary-store-poll-interval must be strictly positive (got {raw!r})"
            )
        if not any("secondary-store" in d for _, d in iter_parameters(schema)):
            raise CfgError(
                "watch mode with --secondary-store requires at least one parameter "
                "declaring a secondary-store key"
            )

    params = seed(schema, cli_values, stores)
    config = build_config(params)
    if not flags["watch"]:
        return config

    emitter = Emitter()
    with emitter.lock:
        for param in params:
            emitter.event(param, None, param.effective())
        emitter.line(config)

    threads = []
    if "primary-store" in stores and any("primary-store" in p.decl for p in params):
        threads.append(threading.Thread(
            target=primary_loop, args=(stores["primary-store"], params, emitter), daemon=True))
    if interval is not None:
        threads.append(threading.Thread(
            target=secondary_loop,
            args=(stores["secondary-store"], params, emitter, interval), daemon=True))
    for t in threads:
        t.start()
    try:
        for t in threads:
            while t.is_alive():
                t.join(1.0)
    except KeyboardInterrupt:
        pass
    return None


if __name__ == "__main__":
    try:
        result = main(sys.argv[1:])
    except CfgError as exc:
        sys.stderr.write(f"cfgpipe: error: {exc}\n")
        sys.exit(1)
    if result is not None:
        sys.stdout.write(dump_json(result) + "\n")
    sys.stdout.flush()
    sys.exit(0)
