"""cfgpipe - resolve configuration parameters from local sources."""

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BUILTIN_TYPES = ("string", "integer", "float", "boolean", "duration", "pattern",
                 "map", "list", "redacted")
CUSTOM_TYPES = ("port",)
TYPES = BUILTIN_TYPES + CUSTOM_TYPES
SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store", "arg")
# Sources are consulted in priority order default, env, file, primary-store, arg. Every source
# that provides a value is parsed; a parse failure halts resolution immediately,
# and a later source's valid value overrides an earlier one.
RESOLUTION_ORDER = ("default", "env", "file", "primary-store", "secondary-store", "arg")
PRIMARY_STORE_TIMEOUT = 10.0

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")
_PORT_RE = re.compile(r"^[0-9]+$")
_DURATION_VALUE_RE = re.compile(r"^(?:[0-9]+[hms])+$")
_DURATION_PART_RE = re.compile(r"([0-9]+)([hms])")
_DURATION_SECONDS = {"h": 3600, "m": 60, "s": 1}
REDACTED_MASK = "<masked>"
_TRUE = {"true", "t", "1", "yes", "y", "on"}
_FALSE = {"false", "f", "0", "no", "n", "off"}


class CfgError(Exception):
    pass


class ParseError(Exception):
    pass


# ---------- type parsing ----------

def parse_value(type_name, raw):
    """Parse a raw source string into the type's native value."""
    if type_name in ("string", "redacted"):
        return raw
    if type_name == "integer":
        if not _INT_RE.match(raw):
            raise ParseError(f"invalid integer {raw!r}")
        return int(raw)
    if type_name == "float":
        if not _FLOAT_RE.match(raw):
            raise ParseError(f"invalid float {raw!r}")
        return float(raw)
    if type_name == "boolean":
        low = raw.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ParseError(f"invalid boolean {raw!r}")
    if type_name == "port":
        if not _PORT_RE.match(raw):
            raise ParseError(f"invalid port {raw!r}: expected a base-10 integer")
        value = int(raw)
        if value > 65535:
            raise ParseError(f"invalid port {raw!r}: out of range 0-65535")
        return value
    if type_name == "duration":
        if not _DURATION_VALUE_RE.match(raw):
            raise ParseError(
                f"invalid duration {raw!r}: expected integer-unit pairs with units h, m, s")
        return sum(int(n) * _DURATION_SECONDS[u] for n, u in _DURATION_PART_RE.findall(raw))
    if type_name == "pattern":
        try:
            re.compile(raw)
        except re.error as exc:
            raise ParseError(f"invalid pattern {raw!r}: {exc}")
        return raw
    if type_name == "map":
        result = {}
        if raw == "":
            return result
        for segment in raw.split(","):
            if ":" not in segment:
                raise ParseError(
                    f"invalid map {raw!r}: entry {segment!r} is not a key:value pair")
            key, value = segment.split(":", 1)
            result[key] = value
        return result
    if type_name == "list":
        return [] if raw == "" else raw.split(",")
    raise ParseError(f"unknown type {type_name!r}")


def format_duration(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    out = ""
    if hours:
        out += f"{hours}h"
    if minutes:
        out += f"{minutes}m"
    if secs:
        out += f"{secs}s"
    return out or "0s"


def string_repr(type_name, value):
    """String representation of a native value (used by change events)."""
    if type_name == "redacted":
        return REDACTED_MASK
    if type_name == "float":
        return f"{value:.6f}"
    if type_name == "boolean":
        return "true" if value else "false"
    if type_name in ("integer", "port"):
        return str(value)
    if type_name == "duration":
        return format_duration(value)
    if type_name == "map":
        return ",".join(f"{k}:{value[k]}" for k in sorted(value))
    if type_name == "list":
        return ",".join(value)
    return value


def change_key(type_name, value):
    """Identity used to decide whether a visible value changed."""
    if type_name == "redacted":
        return ("redacted", value)
    return string_repr(type_name, value)


class Typed:
    """A resolved leaf value tagged with its type, for JSON output."""
    __slots__ = ("type_name", "value")

    def __init__(self, type_name, value):
        self.type_name = type_name
        self.value = value


def _json_leaf(type_name, value, sep):
    if type_name == "integer":
        return str(value)
    if type_name == "float":
        return f"{value:.6f}"
    if type_name == "boolean":
        return "true" if value else "false"
    if type_name == "map":
        item_sep, kv_sep = sep
        return "{" + item_sep.join(
            json.dumps(k) + kv_sep + json.dumps(value[k]) for k in value) + "}"
    if type_name == "list":
        return "[" + sep[0].join(json.dumps(v) for v in value) + "]"
    return json.dumps(string_repr(type_name, value))


def to_json(node, compact=False):
    """Serialize a resolved tree with type-native leaves."""
    sep = (",", ":") if compact else (", ", ": ")
    if isinstance(node, Typed):
        return _json_leaf(node.type_name, node.value, sep)
    return "{" + sep[0].join(
        json.dumps(k) + sep[1] + to_json(v, compact) for k, v in node.items()) + "}"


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
    for field in ("primary-store", "secondary-store"):
        owners = {}
        for path, decl in params:
            key = decl.get(field)
            if key is None:
                continue
            if key in owners:
                raise CfgError(
                    f"schema error: duplicate {field} key {key!r}: parameters "
                    f"{owners[key]!r} and {dotted(path)!r} share the same {field} key"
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




# ---------- HTTP helpers ----------

def _http(opener, url, what, data=None, timeout=PRIMARY_STORE_TIMEOUT):
    """Perform a request; return (status, decoded JSON or None).

    Transport failures raise CfgError."""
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
    except Exception as exc:
        raise CfgError(f"{what} failed: {exc}")
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        parsed = None
    return status, parsed


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _quote(key):
    return urllib.parse.quote(key, safe="")


# ---------- primary store ----------

def compose_primary_key(prefix, key):
    """Compose a declared primary-store key with an optional folder prefix."""
    if prefix is None:
        return key
    prefix = prefix.strip("/")
    key = key.lstrip("/")
    return f"{prefix}/{key}" if prefix else key


def compose_secondary_key(prefix, separator, key):
    """Compose a declared secondary-store key with an optional dynamic prefix."""
    if not prefix:
        return key
    return f"{prefix}{separator or ''}{key}"


class PrimaryStore:
    def __init__(self, base_url, prefix=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.versions = {}

    def compose(self, key):
        return compose_primary_key(self.prefix, key)

    def get(self, key):
        """Return the stored string value, or None if the key is missing.

        Any connector failure raises CfgError (never treated as missing)."""
        url = f"{self.base_url}/v1/primary/kv?key={_quote(key)}"
        status, data = _http(self._opener, url,
                             f"primary-store request for key {key!r}")
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise CfgError(f"primary-store returned malformed 404 response for key {key!r}")
        if status != 200:
            raise CfgError(f"primary-store returned HTTP {status} for key {key!r}")
        if (not isinstance(data, dict) or data.get("found") is not True
                or not isinstance(data.get("value"), str)
                or not _is_int(data.get("version"))):
            raise CfgError(f"primary-store returned malformed response for key {key!r}")
        self.versions[key] = data["version"]
        return data["value"]

    def watch(self, cursor, keys):
        """One watch round trip; return (next cursor, [(key, value, version)])."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = (f"{self.base_url}/v1/primary/watch?"
               + urllib.parse.urlencode(query, quote_via=urllib.parse.quote, safe=""))
        status, data = _http(self._opener, url, "primary-store watch request",
                             timeout=None)
        if status != 200:
            raise CfgError(f"primary-store watch returned HTTP {status}")
        if (not isinstance(data, dict) or not _is_int(data.get("cursor"))
                or not isinstance(data.get("events"), list)):
            raise CfgError("primary-store watch returned malformed response")
        events = []
        for item in data["events"]:
            if (not isinstance(item, dict) or not isinstance(item.get("key"), str)
                    or not isinstance(item.get("value"), str)
                    or not _is_int(item.get("version"))):
                raise CfgError("primary-store watch returned malformed event")
            events.append((item["key"], item["value"], item["version"]))
        return data["cursor"], events


# ---------- secondary store ----------

class SecondaryStore:
    def __init__(self, base_url, prefix=None, separator=None):
        self.base_url = base_url.rstrip("/")
        self.prefix = prefix
        self.separator = separator
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def compose(self, key):
        return compose_secondary_key(self.prefix, self.separator, key)

    def get(self, key):
        url = f"{self.base_url}/v1/secondary/kv?key={_quote(key)}"
        status, data = _http(self._opener, url,
                             f"secondary-store request for key {key!r}")
        if isinstance(data, dict) and data.get("found") is False and status in (200, 404):
            return None
        if status != 200:
            raise CfgError(f"secondary-store returned HTTP {status} for key {key!r}")
        if (not isinstance(data, dict) or data.get("found") is not True
                or not isinstance(data.get("value"), str)):
            raise CfgError(f"secondary-store returned malformed response for key {key!r}")
        return data["value"]

    def batch_read(self, keys):
        """Return {key: value} for items with status ok. Raises CfgError on failure."""
        url = f"{self.base_url}/v1/secondary/batch-read"
        payload = json.dumps({"keys": list(keys)}).encode("utf-8")
        status, data = _http(self._opener, url, "secondary-store batch-read", data=payload)
        if status != 200:
            raise CfgError(f"secondary-store batch-read returned HTTP {status}")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise CfgError("secondary-store batch-read returned malformed response")
        result = {}
        for idx, item in enumerate(data["items"]):
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if not isinstance(key, str) and idx < len(keys):
                key = keys[idx]
            if item.get("status") == "ok" and isinstance(item.get("value"), str):
                result[key] = item["value"]
        return result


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


def lookup(source, key, cli_values, stores):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source in ("primary-store", "secondary-store"):
        store = stores[source]
        return store.get(store.compose(key))
    if source == "arg":
        return cli_values.get(key)
    return None


def resolve_layers(params, cli_values, stores):
    """Return {dotted name: {source: parsed value}} for every parameter."""
    layers = {}
    unresolved = []
    for path, decl in params:
        name = dotted(path)
        found = {}
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], cli_values, stores)
            if raw is None:
                continue
            try:
                found[source] = parse_value(decl["type"], raw)
            except ParseError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"'{source}' as {decl['type']}: {exc}"
                )
        if not found:
            unresolved.append(name)
        layers[name] = found
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return layers


def effective(found):
    for source in reversed(RESOLUTION_ORDER):
        if source in found:
            return found[source]
    return None


def build_tree(params, groups, values):
    resolved = {}
    for gpath in groups:
        node = resolved
        for part in gpath:
            node = node.setdefault(part, {})
    for path, _decl in params:
        node = resolved
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = Typed(_decl["type"], values[dotted(path)])
    return resolved


def resolve(params, cli_values, stores, groups=()):
    layers = resolve_layers(params, cli_values, stores)
    return build_tree(params, groups,
                      {n: effective(f) for n, f in layers.items()})


# ---------- watch mode ----------

class Watcher:
    def __init__(self, params, layers, stores, poll_interval):
        self.params = params
        self.decls = {dotted(p): d for p, d in params}
        self.layers = layers
        self.stores = stores
        self.poll_interval = poll_interval
        self.lock = threading.Lock()
        self.fatal = None
        self.done = threading.Event()

    def emit(self, name, previous, current):
        decl = self.decls[name]
        line = json.dumps({
            "path": name,
            "type": decl["type"],
            "previous": "" if previous is None else string_repr(decl["type"], previous),
            "current": string_repr(decl["type"], current),
        }, separators=(",", ":"))
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def emit_seed(self, groups):
        values = {}
        for path, decl in self.params:
            name = dotted(path)
            values[name] = effective(self.layers[name])
            self.emit(name, None, values[name])
        sys.stdout.write(to_json(build_tree(self.params, groups, values),
                                 compact=True) + "\n")
        sys.stdout.flush()

    def _update(self, name, source, value):
        """Set a layer value; emit if the visible value changes. Caller holds lock."""
        found = self.layers[name]
        before = effective(found)
        found[source] = value
        after = effective(found)
        type_name = self.decls[name]["type"]
        if change_key(type_name, after) != change_key(type_name, before):
            self.emit(name, before, after)

    # primary-store monitoring
    def _primary_loop(self, store, owners):
        try:
            keys = list(owners)
            cursor = 0
            while True:
                cursor, events = store.watch(cursor, keys)
                for key, raw, version in events:
                    name = owners.get(key)
                    if name is None:
                        continue
                    last = store.versions.get(key)
                    if last is not None and version <= last:
                        continue
                    store.versions[key] = version
                    try:
                        value = parse_value(self.decls[name]["type"], raw)
                    except ParseError:
                        continue
                    with self.lock:
                        self._update(name, "primary-store", value)
        except CfgError as exc:
            self._fail(str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            self._fail(f"primary-store monitoring failed: {exc}")

    # secondary-store polling
    def _secondary_loop(self, store, owners):
        keys = list(owners)
        observed = {}
        while not self.done.is_set():
            try:
                values = store.batch_read(keys)
            except Exception as exc:  # operational failure: retry next cycle
                sys.stderr.write(f"warning: {exc}\n")
                sys.stderr.flush()
                values = {}
            for key in keys:
                if key not in values:
                    continue
                name = owners[key]
                type_name = self.decls[name]["type"]
                try:
                    value = parse_value(type_name, values[key])
                except ParseError:
                    continue
                rep = change_key(type_name, value)
                prev = observed.get(key)
                observed[key] = (rep, value)
                with self.lock:
                    if prev is None:
                        # baseline observation: only reported when it changes
                        # the visible value established at seed time
                        self._update(name, "secondary-store", value)
                    elif prev[0] != rep:
                        found = self.layers[name]
                        found["secondary-store"] = value
                        if "arg" not in found:
                            sys.stdout.write(json.dumps({
                                "path": name, "type": type_name,
                                "previous": string_repr(type_name, prev[1]),
                                "current": string_repr(type_name, value)},
                                separators=(",", ":")) + "\n")
                            sys.stdout.flush()
            if self.done.wait(self.poll_interval):
                break

    def _fail(self, message):
        with self.lock:
            if self.fatal is None:
                self.fatal = message
        self.done.set()

    def run(self):
        """Monitor stores; return an error message on fatal failure, or None."""
        threads = []
        primary = self.stores.get("primary-store")
        if primary is not None:
            owners = {primary.compose(d["primary-store"]): dotted(p) for p, d in self.params
                      if "primary-store" in d}
            if owners:
                threads.append(threading.Thread(
                    target=self._primary_loop, args=(primary, owners), daemon=True))
        secondary = self.stores.get("secondary-store")
        if secondary is not None:
            owners = {secondary.compose(d["secondary-store"]): dotted(p) for p, d in self.params
                      if "secondary-store" in d}
            if owners:
                threads.append(threading.Thread(
                    target=self._secondary_loop, args=(secondary, owners), daemon=True))
        if not threads:
            return None
        for t in threads:
            t.start()
        try:
            while not self.done.wait(0.5):
                pass
        except KeyboardInterrupt:
            return None
        return self.fatal


# ---------- CLI ----------

_DURATION_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|ms|s|m|h)")
_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(text):
    """Parse a Go-style duration (e.g. 2s, 500ms, 1m30s) into seconds."""
    s = text.strip()
    sign = 1.0
    if s[:1] in "+-" and s:
        sign = -1.0 if s[0] == "-" else 1.0
        s = s[1:]
    if s == "0":
        return 0.0
    if re.fullmatch(r"\d+(\.\d*)?", s):
        return sign * float(s)
    if not s or not re.fullmatch(r"(?:" + _DURATION_RE.pattern + r")+", s):
        raise CfgError(f"invalid duration {text!r}")
    total = sum(float(n) * _UNITS[u] for n, u in _DURATION_RE.findall(s))
    return sign * total


USAGE = ("usage: cfgpipe.py [--primary-store <base-url>] [--secondary-store <base-url>] "
         "[--secondary-store-poll-interval <duration>] [--primary-store-prefix <path>] "
         "[--secondary-store-key-prefix <prefix>] "
         "[--secondary-store-key-separator <separator>] [--watch] "
         "<schema-file> [arg-candidates...]")

_VALUE_FLAGS = ("--primary-store", "--secondary-store", "--secondary-store-poll-interval",
                "--primary-store-prefix", "--secondary-store-key-prefix",
                "--secondary-store-key-separator")


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {f[2:]: None for f in _VALUE_FLAGS}
    opts["watch"] = False
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--watch":
            opts["watch"] = True
            i += 1
            continue
        matched = False
        for flag in _VALUE_FLAGS:
            if item == flag:
                if i + 1 >= len(argv):
                    raise CfgError(f"{flag} requires a value")
                opts[flag[2:]] = argv[i + 1]
                i += 2
                matched = True
                break
            if item.startswith(flag + "="):
                opts[flag[2:]] = item.split("=", 1)[1]
                i += 1
                matched = True
                break
        if not matched:
            break
    return opts, argv[i:]


def setup_stores(opts, schema):
    stores = {}
    if (opts["secondary-store-key-prefix"] is not None
            and opts["secondary-store-key-separator"] is None):
        raise CfgError("--secondary-store-key-prefix requires "
                       "--secondary-store-key-separator")
    for field in ("primary-store", "secondary-store"):
        base_url = opts[field]
        needing = [dotted(p) for p, d in schema if field in d]
        if base_url:
            if field == "primary-store":
                stores[field] = PrimaryStore(base_url, opts["primary-store-prefix"])
            else:
                stores[field] = SecondaryStore(
                    base_url, opts["secondary-store-key-prefix"],
                    opts["secondary-store-key-separator"])
        elif needing:
            raise CfgError(
                f"--{field} is not configured but required by parameter(s): "
                + ", ".join(needing)
            )
    poll_interval = None
    if opts["watch"] and opts["secondary-store"]:
        raw = opts["secondary-store-poll-interval"]
        poll_interval = 1.0 if raw is None else parse_duration(raw)
        if not poll_interval > 0:
            raise CfgError(
                f"--secondary-store-poll-interval must be strictly positive (got {raw!r})")
        if not any("secondary-store" in d for _p, d in schema):
            raise CfgError(
                "--watch with --secondary-store requires at least one parameter "
                "declaring a secondary-store key")
    return stores, poll_interval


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
        stores, poll_interval = setup_stores(opts, schema)
        cli_values = parse_cli_args(argv[1:])
        if not opts["watch"]:
            result = resolve(schema, cli_values, stores, groups)
            sys.stdout.write(to_json(result) + "\n")
            return 0
        layers = resolve_layers(schema, cli_values, stores)
    except CfgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    watcher = Watcher(schema, layers, stores, poll_interval)
    watcher.emit_seed(groups)
    error = watcher.run()
    if error:
        sys.stdout.flush()
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
