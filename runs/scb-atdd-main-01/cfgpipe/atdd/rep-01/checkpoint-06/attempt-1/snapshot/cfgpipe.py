#!/usr/bin/env python3
"""cfgpipe - command-line configuration resolver (core resolution)."""

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

SOURCE_FIELDS = ("default", "env", "file", "primary-store", "secondary-store",
                 "arg")
# Effective precedence: highest-priority source is consulted first.
RESOLUTION_ORDER = ("arg", "secondary-store", "primary-store", "file", "env",
                    "default")
WATCH_TIMEOUT = 300
DEFAULT_POLL_INTERVAL = "5s"
STORE_TIMEOUT = 10


class CfgError(Exception):
    pass


# ------------------------------------------------------------------ types

_INT_RE = re.compile(r"[+-]?[0-9]+")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_TRUE = {"true", "t", "yes", "y", "on", "1"}
_FALSE = {"false", "f", "no", "n", "off", "0"}


def parse_string(raw):
    return raw


def parse_integer(raw):
    if not _INT_RE.fullmatch(raw):
        raise ValueError(f"invalid integer {raw!r}: expected a decimal integer")
    return int(raw)


def parse_float(raw):
    if not _FLOAT_RE.fullmatch(raw):
        raise ValueError(f"invalid float {raw!r}: expected a decimal number")
    return Decimal(raw)


def parse_boolean(raw):
    low = raw.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    raise ValueError(f"invalid boolean {raw!r}: expected true/false")


_PORT_RE = re.compile(r"[0-9]+")


def parse_port(raw):
    if not _PORT_RE.fullmatch(raw):
        raise ValueError(f"invalid port {raw!r}: expected a decimal integer 0-65535")
    value = int(raw)
    if value > 65535:
        raise ValueError(f"invalid port {raw!r}: out of range 0-65535")
    return str(value)


_DUR_VALUE_RE = re.compile(r"(?:[0-9]+[hms])+")
_DUR_PART_RE = re.compile(r"([0-9]+)([hms])")
_DUR_MULT = {"h": 3600, "m": 60, "s": 1}


def parse_duration_value(raw):
    if not _DUR_VALUE_RE.fullmatch(raw):
        raise ValueError(
            f"invalid duration {raw!r}: expected integer-unit pairs using "
            f"h, m, s (e.g. '1m30s')")
    return sum(int(n) * _DUR_MULT[u] for n, u in _DUR_PART_RE.findall(raw))


def format_duration(seconds):
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    out = ""
    if h:
        out += f"{h}h"
    if m:
        out += f"{m}m"
    if s:
        out += f"{s}s"
    return out or "0s"


def parse_pattern(raw):
    try:
        re.compile(raw)
    except (re.error, RecursionError, OverflowError, ValueError) as exc:
        raise ValueError(f"invalid pattern '{raw}': {exc}")
    return raw


def parse_map(raw):
    out = {}
    if raw == "":
        return out
    for segment in raw.split(","):
        if ":" not in segment:
            raise ValueError(
                f"invalid map {raw!r}: entry {segment!r} is not a key:value pair")
        key, value = segment.split(":", 1)
        out[key] = value
    return out


def parse_list(raw):
    return [] if raw == "" else raw.split(",")


MASK = "<masked>"


class Secret:
    """Wrapper keeping a redacted value out of any output."""
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def __repr__(self):
        return "Secret(<masked>)"


def parse_redacted(raw):
    return Secret(raw)


BUILTIN_TYPES = {
    "string": parse_string,
    "integer": parse_integer,
    "float": parse_float,
    "boolean": parse_boolean,
    "duration": parse_duration_value,
    "pattern": parse_pattern,
    "map": parse_map,
    "list": parse_list,
    "redacted": parse_redacted,
}
CUSTOM_TYPES = {
    "port": parse_port,
}
TYPES = {**BUILTIN_TYPES, **CUSTOM_TYPES}


# ------------------------------------------------------------------ schema

def _reject_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise CfgError(f"schema: duplicate key {key!r}")
        seen[key] = value
    return seen


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise CfgError(f"cannot read schema file {path!r}: {exc.strerror or exc}")
    try:
        schema = json.loads(text, object_pairs_hook=_reject_duplicates)
    except ValueError as exc:
        raise CfgError(f"invalid schema JSON in {path!r}: {exc}")
    if not isinstance(schema, dict):
        raise CfgError("schema: root must be a JSON object")
    if not schema:
        raise CfgError("schema: root object must not be empty")
    params = []
    _walk_group(schema, (), params)
    for store_field in ("primary-store", "secondary-store"):
        owners = {}
        for path, decl in params:
            key = decl.get(store_field)
            if key is None:
                continue
            if key in owners:
                raise CfgError(
                    f"schema: parameters {owners[key]!r} and {path!r} share the "
                    f"same {store_field} key {key!r}"
                )
            owners[key] = path
    return schema, params


def is_parameter(node):
    return isinstance(node, dict) and isinstance(node.get("type"), str)


def _walk_group(group, prefix, params):
    """Validate a group recursively; append (dotted_path, decl) for leaves."""
    gpath = ".".join(prefix)
    for field in SOURCE_FIELDS:
        if field in group and not isinstance(group[field], dict):
            where = f"group {gpath!r}" if gpath else "schema root group"
            raise CfgError(
                f"schema: {where} must not carry source annotation {field!r}"
            )
    for name, node in group.items():
        path = ".".join(prefix + (name,))
        if not isinstance(node, dict):
            raise CfgError(
                f"schema: entry {path!r} must be an object "
                f"(parameter declaration or group)"
            )
        if is_parameter(node):
            _validate_parameter(path, node)
            params.append((path, node))
        else:
            _walk_group(node, prefix + (name,), params)


def _validate_parameter(path, decl):
    ptype = decl["type"]
    if ptype not in TYPES:
        raise CfgError(
            f"schema: parameter {path!r} has unrecognized type {ptype!r} "
            f"(expected one of {', '.join(TYPES)})"
        )
    for field in SOURCE_FIELDS:
        if field in decl and not isinstance(decl[field], str):
            raise CfgError(
                f"schema: parameter {path!r} field {field!r} must be a string"
            )


# ------------------------------------------------------------------ sources

_ARG_RE = re.compile(r"--?([^=]+)=(.*)", re.DOTALL)


def parse_args(candidates):
    values = {}
    for cand in candidates:
        m = _ARG_RE.fullmatch(cand)
        if m:
            values[m.group(1)] = m.group(2)  # last wins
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


class PrimaryStore:
    """Client for the primary-store KV endpoint."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        # Talk to the configured URL directly; never route via env proxies.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        """Return the stored string value, or None if the key is missing."""
        found = self.get_versioned(name, key)
        return None if found is None else found[0]

    def get_versioned(self, name, key):
        """Return (value, version) or None if the key is missing."""
        url = (self.base_url + "/v1/primary/kv?key="
               + urllib.parse.quote(key, safe=""))
        prefix = (f"parameter {name!r}: source 'primary-store': lookup of key "
                  f"{key!r} failed")
        try:
            with self.opener.open(url, timeout=STORE_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise CfgError(f"{prefix}: connection error: {exc}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if status == 404:
            if isinstance(data, dict) and data.get("found") is False:
                return None
            raise CfgError(f"{prefix}: malformed 404 response")
        if status != 200:
            raise CfgError(f"{prefix}: unexpected HTTP status {status}")
        if (not isinstance(data, dict) or data.get("found") is not True
                or not isinstance(data.get("value"), str)):
            raise CfgError(f"{prefix}: malformed response")
        version = data.get("version")
        if not _is_int(version):
            version = None
        return data["value"], version

    def watch(self, cursor, keys):
        """Perform one watch request; return (next_cursor, events)."""
        query = [("cursor", str(cursor))] + [("key", k) for k in keys]
        url = (self.base_url + "/v1/primary/watch?"
               + urllib.parse.urlencode(query, quote_via=urllib.parse.quote,
                                        safe=""))
        prefix = "primary-store watch failed"
        try:
            with self.opener.open(url, timeout=WATCH_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            raise CfgError(f"{prefix}: unexpected HTTP status {exc.code}")
        except Exception as exc:
            raise CfgError(f"{prefix}: connection error: {exc}")
        if status != 200:
            raise CfgError(f"{prefix}: unexpected HTTP status {status}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise CfgError(f"{prefix}: malformed response (invalid JSON)")
        if (not isinstance(data, dict) or not _is_int(data.get("cursor"))
                or not isinstance(data.get("events"), list)):
            raise CfgError(f"{prefix}: malformed response shape")
        events = []
        for item in data["events"]:
            if (not isinstance(item, dict) or not isinstance(item.get("key"), str)
                    or not isinstance(item.get("value"), str)
                    or not _is_int(item.get("version"))):
                raise CfgError(f"{prefix}: malformed event in response")
            events.append((item["key"], item["value"], item["version"]))
        return data["cursor"], events


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


class SecondaryStore:
    """Client for the secondary-store KV and batch-read endpoints."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, name, key):
        url = (self.base_url + "/v1/secondary/kv?key="
               + urllib.parse.quote(key, safe=""))
        prefix = (f"parameter {name!r}: source 'secondary-store': lookup of key "
                  f"{key!r} failed")
        try:
            with self.opener.open(url, timeout=STORE_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body = exc.read()
            except Exception:
                body = b""
        except Exception as exc:
            raise CfgError(f"{prefix}: connection error: {exc}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if status not in (200, 404):
            raise CfgError(f"{prefix}: unexpected HTTP status {status}")
        if isinstance(data, dict) and data.get("found") is False:
            return None
        if (status != 200 or not isinstance(data, dict)
                or data.get("found") is not True
                or not isinstance(data.get("value"), str)):
            raise CfgError(f"{prefix}: malformed response")
        return data["value"]

    def batch_read(self, keys):
        """Return {key: value} for keys observed with status ok."""
        url = self.base_url + "/v1/secondary/batch-read"
        payload = json.dumps({"keys": list(keys)}).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        with self.opener.open(req, timeout=STORE_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out = {}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("malformed batch-read response")
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if not isinstance(key, str) and i < len(keys):
                key = keys[i]
            if item.get("status") == "ok" and isinstance(item.get("value"), str):
                out[key] = item["value"]
        return out


def lookup(source, key, args, name=None, store=None, secondary=None,
           seed_versions=None):
    if source == "default":
        return key
    if source == "env":
        return os.environ.get(key)
    if source == "file":
        return read_file_source(key)
    if source == "arg":
        return args.get(key)
    if source == "primary-store":
        found = store.get_versioned(name, key)
        if found is None:
            return None
        if seed_versions is not None:
            seed_versions[name] = found[1]
        return found[0]
    if source == "secondary-store":
        return secondary.get(name, key)
    return None


def _build_skeleton(group):
    out = {}
    for name, node in group.items():
        # Placeholders keep schema order; every parameter is filled or reported.
        out[name] = None if is_parameter(node) else _build_skeleton(node)
    return out


def resolve(schema, params, args, store=None, secondary=None, values=None,
            seed_versions=None):
    result = _build_skeleton(schema)
    unresolved = []
    for name, decl in params:
        parser = TYPES[decl["type"]]
        for source in RESOLUTION_ORDER:
            if source not in decl:
                continue
            raw = lookup(source, decl[source], args, name, store, secondary,
                         seed_versions)
            if raw is None:
                continue
            try:
                value = parser(raw)
            except ValueError as exc:
                raise CfgError(
                    f"parameter {name!r}: failed to parse value from source "
                    f"{source!r} as {decl['type']}: {exc}"
                )
            target = result
            parts = name.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = RawJSON(to_json(decl["type"], value))
            if values is not None:
                values[name] = value
            break
        else:
            unresolved.append(name)
    if unresolved:
        raise CfgError("unresolved parameters: " + ", ".join(unresolved))
    return result


USAGE = ("usage: cfgpipe.py [--primary-store <base-url>] "
         "[--secondary-store <base-url>] "
         "[--primary-store-prefix <path>] "
         "[--secondary-store-key-prefix <prefix>] "
         "[--secondary-store-key-separator <separator>] "
         "[--secondary-store-poll-interval <duration>] [--watch] "
         "<schema-file> [arg-candidates...]")

_VALUE_FLAGS = ("primary-store-prefix", "primary-store",
                "secondary-store-key-prefix", "secondary-store-key-separator",
                "secondary-store-poll-interval", "secondary-store")


def compose_primary_key(prefix, key):
    """Join the primary-store folder prefix and a declared key."""
    if prefix is None:
        return key
    prefix = prefix.strip("/")
    key = key.lstrip("/")
    return f"{prefix}/{key}" if prefix else key


def compose_secondary_key(prefix, separator, key):
    """Apply the dynamic secondary-store key prefix to a declared key."""
    if not prefix:
        return key
    return f"{prefix}{separator}{key}"


def apply_key_composition(params, opts):
    """Return params with store keys replaced by their composed lookup keys."""
    out = []
    for name, decl in params:
        decl = dict(decl)
        if "primary-store" in decl:
            decl["primary-store"] = compose_primary_key(
                opts["primary-store-prefix"], decl["primary-store"])
        if "secondary-store" in decl:
            decl["secondary-store"] = compose_secondary_key(
                opts["secondary-store-key-prefix"],
                opts["secondary-store-key-separator"], decl["secondary-store"])
        out.append((name, decl))
    return out


def parse_global_flags(argv):
    """Consume leading global flags; return (options, remaining argv)."""
    opts = {name: None for name in _VALUE_FLAGS}
    opts["watch"] = False
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--watch":
            opts["watch"] = True
            i += 1
            continue
        matched = False
        for name in _VALUE_FLAGS:
            flag = "--" + name
            if tok == flag:
                if i + 1 >= len(argv):
                    raise CfgError(f"{flag} requires a value")
                opts[name] = argv[i + 1]
                i += 2
                matched = True
                break
            if tok.startswith(flag + "="):
                opts[name] = tok.split("=", 1)[1]
                i += 1
                matched = True
                break
        if not matched:
            break
    return opts, argv[i:]


_DURATION_RE = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(ns|us|µs|ms|s|m|h)")
_UNITS = {"ns": Decimal("1e-9"), "us": Decimal("1e-6"), "µs": Decimal("1e-6"),
          "ms": Decimal("0.001"), "s": Decimal(1), "m": Decimal(60),
          "h": Decimal(3600)}


def parse_duration(text):
    """Parse a duration such as '2s', '500ms', '1m30s'; return seconds."""
    raw = text.strip()
    if raw == "":
        raise CfgError("invalid poll interval '': empty duration")
    if re.fullmatch(r"[0-9]+(?:\.[0-9]*)?", raw):
        return float(Decimal(raw))  # bare number: seconds
    pos = 0
    total = Decimal(0)
    for m in _DURATION_RE.finditer(raw):
        if m.start() != pos:
            break
        total += Decimal(m.group(1)) * _UNITS[m.group(2)]
        pos = m.end()
    if pos != len(raw):
        raise CfgError(f"invalid poll interval {text!r}: expected a duration "
                       f"such as '2s' or '500ms'")
    return float(total)


# ------------------------------------------------------------------ events

def render(ptype, value):
    """String representation of a parsed value (used by change events)."""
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
        return MASK
    return value


def identity(ptype, value):
    """Comparison key used to detect value changes."""
    if ptype == "redacted":
        return ("secret", value.value)
    return render(ptype, value)


def to_json(ptype, value):
    """Type-native JSON text for a parsed value."""
    if ptype in ("float", "integer", "boolean"):
        return render(ptype, value)
    if ptype == "map":
        return "{" + ", ".join(f"{json.dumps(k)}: {json.dumps(v)}"
                               for k, v in value.items()) + "}"
    if ptype == "list":
        return json.dumps(value)
    return json.dumps(render(ptype, value))


class RawJSON:
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def dump_json(obj, compact=False):
    item_sep, key_sep = (",", ":") if compact else (", ", ": ")
    if isinstance(obj, RawJSON):
        return obj.text
    if isinstance(obj, dict):
        return "{" + item_sep.join(
            json.dumps(k) + key_sep + dump_json(v, compact)
            for k, v in obj.items()) + "}"
    return json.dumps(obj, separators=(item_sep, key_sep))


class Emitter:
    def __init__(self):
        self.lock = threading.Lock()

    def line(self, obj):
        with self.lock:
            sys.stdout.write(dump_json(obj, compact=True) + "\n")
            sys.stdout.flush()

    def event(self, path, ptype, previous, current):
        self.line({"path": path, "type": ptype, "previous": previous,
                   "current": current})


def fatal(msg):
    try:
        sys.stdout.flush()
    except Exception:
        pass
    sys.stderr.write(f"cfgpipe: error: {msg}\n")
    sys.stderr.flush()
    os._exit(1)


class Watcher:
    def __init__(self, params, values, seed_versions, emitter):
        self.decls = dict(params)
        self.lock = threading.Lock()
        self.emitter = emitter
        # Current (identity, rendered) per parameter.
        self.current = {n: self._snap(n, v) for n, v in values.items()}
        self.versions = dict(seed_versions)

    def primary_loop(self, store, params):
        owners = {d["primary-store"]: n for n, d in params
                  if "primary-store" in d}
        keys = list(owners)
        cursor = 0
        while True:
            try:
                cursor, events = store.watch(cursor, keys)
            except CfgError as exc:
                fatal(str(exc))
            for key, raw, version in events:
                name = owners.get(key)
                if name is None:
                    continue
                self._apply_primary(name, raw, version)

    def _apply_primary(self, name, raw, version):
        decl = self.decls[name]
        with self.lock:
            last = self.versions.get(name)
            if last is not None and version <= last:
                return  # stale or duplicate
            try:
                value = TYPES[decl["type"]](raw)
            except ValueError:
                return
            self.versions[name] = version
            new = self._snap(name, value)
            old = self.current.get(name, (None, ""))
            if new[0] == old[0]:
                return
            self.current[name] = new
            self.emitter.event(name, decl["type"], old[1], new[1])

    def _snap(self, name, value):
        ptype = self.decls[name]["type"]
        return identity(ptype, value), render(ptype, value)

    def secondary_loop(self, store, params, interval):
        owners = {d["secondary-store"]: n for n, d in params
                  if "secondary-store" in d}
        keys = list(owners)
        observed = {}
        while True:
            try:
                obs = store.batch_read(keys)
            except Exception:
                obs = {}
            for key, raw in obs.items():
                name = owners.get(key)
                if name is None:
                    continue
                decl = self.decls[name]
                try:
                    new = self._snap(name, TYPES[decl["type"]](raw))
                except ValueError:
                    continue  # parse failures are skipped silently
                with self.lock:
                    if name not in observed:
                        observed[name] = new  # baseline, no event
                        continue
                    old = observed[name]
                    if new[0] == old[0]:
                        continue
                    observed[name] = new
                    self.current[name] = new
                    self.emitter.event(name, decl["type"], old[1], new[1])
            time.sleep(interval)


def main(argv):
    try:
        opts, argv = parse_global_flags(argv)
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 2
    if len(argv) < 1:
        print(USAGE, file=sys.stderr)
        return 2
    watch = opts["watch"]
    try:
        schema, params = load_schema(argv[0])
        store = None
        base_url = opts["primary-store"]
        if base_url is not None:
            if not base_url:
                raise CfgError("--primary-store requires a non-empty base URL")
            store = PrimaryStore(base_url)
        else:
            needing = [n for n, d in params if "primary-store" in d]
            if needing:
                raise CfgError(
                    "primary store is not configured (--primary-store missing) "
                    "but required by parameter(s): " + ", ".join(needing)
                )
        secondary = None
        sec_url = opts["secondary-store"]
        sec_params = [n for n, d in params if "secondary-store" in d]
        if sec_url is not None:
            if not sec_url:
                raise CfgError("--secondary-store requires a non-empty base URL")
            secondary = SecondaryStore(sec_url)
        elif sec_params:
            raise CfgError(
                "secondary store is not configured (--secondary-store missing) "
                "but required by parameter(s): " + ", ".join(sec_params)
            )
        interval = None
        if watch and secondary is not None:
            raw_iv = opts["secondary-store-poll-interval"]
            interval = parse_duration(
                DEFAULT_POLL_INTERVAL if raw_iv is None else raw_iv)
            if interval <= 0:
                raise CfgError(
                    f"--secondary-store-poll-interval must be strictly "
                    f"positive (got {raw_iv!r})")
            if not sec_params:
                raise CfgError(
                    "watch mode with --secondary-store requires at least one "
                    "parameter declaring a secondary-store key")
        if (opts["secondary-store-key-prefix"] is not None
                and opts["secondary-store-key-separator"] is None):
            raise CfgError("--secondary-store-key-prefix requires "
                           "--secondary-store-key-separator")
        params = apply_key_composition(params, opts)
        values = {}
        seed_versions = {}
        result = resolve(schema, params, parse_args(argv[1:]), store, secondary,
                         values, seed_versions)
    except CfgError as exc:
        print(f"cfgpipe: error: {exc}", file=sys.stderr)
        return 1
    if not watch:
        sys.stdout.write(dump_json(result) + "\n")
        return 0

    emitter = Emitter()
    for name, decl in params:
        emitter.event(name, decl["type"], "", render(decl["type"], values[name]))
    emitter.line(result)

    watcher = Watcher(params, values, seed_versions, emitter)
    has_primary = store is not None and any(
        "primary-store" in d for _, d in params)
    has_secondary = interval is not None
    if not has_primary and not has_secondary:
        return 0
    if has_secondary:
        t = threading.Thread(target=watcher.secondary_loop,
                             args=(secondary, params, interval), daemon=True)
        t.start()
    try:
        if has_primary:
            watcher.primary_loop(store, params)
        else:
            while True:
                time.sleep(3600)
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
