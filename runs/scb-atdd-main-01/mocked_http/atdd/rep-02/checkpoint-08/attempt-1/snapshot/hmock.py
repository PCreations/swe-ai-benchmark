"""hmock - a YAML driven mock server (HTTP)."""

import datetime
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gotemplate import Template, TemplateError  # noqa: E402
import helpers  # noqa: E402,F401  (registers extra template functions)
import redisstore  # noqa: E402
import persist  # noqa: E402
import messaging  # noqa: E402
import grpcproto  # noqa: E402
from gotemplate import FUNCS, TEMPLATES  # noqa: E402

try:
    import yaml as _yaml

    def _make_loader():
        class _Loader(_yaml.SafeLoader):
            """SafeLoader with YAML 1.2 booleans (only true/false), like Go's yaml.v3."""

        _Loader.yaml_implicit_resolvers = {
            k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
            for k, v in _yaml.SafeLoader.yaml_implicit_resolvers.items()
        }
        _Loader.add_implicit_resolver(
            "tag:yaml.org,2002:bool",
            re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
            list("tTfF"))
        return _Loader

    try:
        _LOADER = _make_loader()
    except Exception:  # noqa: BLE001  pragma: no cover
        _LOADER = _yaml.SafeLoader

    def yaml_load(text):
        return _yaml.load(text, Loader=_LOADER)

    YAMLError = _yaml.YAMLError
except ImportError:  # pragma: no cover - fallback when PyYAML is not installed
    import minyaml as _yaml

    def yaml_load(text):
        try:
            return json.loads(text)  # JSON is valid YAML
        except ValueError:
            return _yaml.safe_load(text)

    YAMLError = _yaml.YAMLError


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LEVELS = {"debug": 10, "info": 20, "warn": 30, "warning": 30, "error": 40}


class Logger:
    def __init__(self, level="info"):
        self.level = LEVELS.get((level or "info").strip().lower(), 20)
        self.lock = threading.Lock()

    def log(self, level, msg, **fields):
        if LEVELS[level] < self.level:
            return
        entry = {
            "level": level,
            "time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "msg": msg,
        }
        entry.update(fields)
        line = json.dumps(entry, default=str)
        with self.lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def debug(self, msg, **f):
        self.log("debug", msg, **f)

    def info(self, msg, **f):
        self.log("info", msg, **f)

    def warn(self, msg, **f):
        self.log("warn", msg, **f)

    def error(self, msg, **f):
        self.log("error", msg, **f)


log = Logger(os.environ.get("HM_LOG_LEVEL", "info"))


# ---------------------------------------------------------------------------
# Durations
# ---------------------------------------------------------------------------

_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}
_DUR_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")


def parse_duration(value):
    """Parse a Go-style duration string; returns seconds."""
    if isinstance(value, bool):
        raise ValueError(f"invalid duration {value!r}")
    if isinstance(value, (int, float)):
        if value == 0:
            return 0.0
        raise ValueError(f"missing unit in duration {value!r}")
    s = str(value).strip()
    if s in ("0", "+0", "-0"):
        return 0.0
    sign = 1.0
    if s[:1] in "+-":
        if s[0] == "-":
            sign = -1.0
        s = s[1:]
    if not s:
        raise ValueError(f"invalid duration {value!r}")
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise ValueError(f"invalid duration {value!r}")
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    return sign * total


# ---------------------------------------------------------------------------
# Mock loading
# ---------------------------------------------------------------------------

class MockError(Exception):
    pass


class ReplyHTTP:
    def __init__(self, spec, base_dir="."):
        if not isinstance(spec, dict):
            raise MockError("reply_http must be a mapping")
        if "status_code" not in spec or spec["status_code"] is None:
            raise MockError("reply_http.status_code is required")
        try:
            self.status_code = int(spec["status_code"])
        except (TypeError, ValueError):
            raise MockError("reply_http.status_code must be an integer")
        if not 100 <= self.status_code <= 999:
            raise MockError("reply_http.status_code out of range")
        headers = spec.get("headers") or {}
        if not isinstance(headers, dict):
            raise MockError("reply_http.headers must be a mapping")
        self.headers = []
        for k, v in headers.items():
            self.headers.append((str(k), _compile(_scalar_str(v))))
        body = _scalar_str(spec.get("body"))
        body_file = spec.get("body_from_file")
        from_file = False
        if body == "" and body_file not in (None, ""):
            from_file = True
            path = os.path.join(base_dir, str(body_file))
            try:
                with open(path, encoding="utf-8") as f:
                    body = f.read()
            except (OSError, UnicodeDecodeError) as e:
                raise MockError(f"cannot read body_from_file {body_file!r}: {e}")
        # Inline templates have whitespace normalized; file content is kept verbatim.
        self.body = _compile(body, normalize_whitespace=not from_file)
        self.binary = None
        self.binary_file_name = _scalar_str(spec.get("binary_file_name"))
        bin_file = spec.get("body_from_binary_file")
        if body == "" and bin_file not in (None, ""):
            self.binary = _read_binary(base_dir, bin_file, "reply_http")


def _read_binary(base_dir, rel, where):
    path = os.path.join(base_dir, str(rel))
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise MockError(f"cannot read {where}.body_from_binary_file {rel!r}: {e}")


class Sleep:
    def __init__(self, spec):
        if not isinstance(spec, dict) or "duration" not in spec:
            raise MockError("sleep.duration is required")
        try:
            self.seconds = parse_duration(spec["duration"])
        except ValueError as e:
            raise MockError(str(e))


class RedisAction:
    def __init__(self, spec):
        if spec is None:
            spec = []
        if isinstance(spec, str):
            spec = [spec]
        if not isinstance(spec, list):
            raise MockError("redis must be a list of template strings")
        self.items = [_compile(_scalar_str(x)) for x in spec]


class SendHTTP:
    def __init__(self, spec, base_dir="."):
        if not isinstance(spec, dict):
            raise MockError("send_http must be a mapping")
        url = _scalar_str(spec.get("url"))
        if url.strip() == "":
            raise MockError("send_http.url is required")
        method = _scalar_str(spec.get("method")).strip().upper()
        if method == "":
            raise MockError("send_http.method is required")
        self.url = _compile(url)
        self.method = method
        headers = spec.get("headers") or {}
        if not isinstance(headers, dict):
            raise MockError("send_http.headers must be a mapping")
        self.headers = [(str(k), _compile(_scalar_str(v))) for k, v in headers.items()]
        body = _scalar_str(spec.get("body"))
        body_file = spec.get("body_from_file")
        from_file = False
        if body == "" and body_file not in (None, ""):
            from_file = True
            path = os.path.join(base_dir, str(body_file))
            try:
                with open(path, encoding="utf-8") as f:
                    body = f.read()
            except (OSError, UnicodeDecodeError) as e:
                raise MockError(f"cannot read send_http.body_from_file {body_file!r}: {e}")
        self.body = _compile(body, normalize_whitespace=not from_file)
        self.binary = None
        self.binary_file_name = ""
        bin_file = spec.get("body_from_binary_file")
        if body == "" and bin_file not in (None, ""):
            self.binary = _read_binary(base_dir, bin_file, "send_http")
            self.binary_file_name = (_scalar_str(spec.get("binary_file_name"))
                                     or os.path.basename(str(bin_file)))


class PublishKafka:
    def __init__(self, spec, base_dir="."):
        if not isinstance(spec, dict):
            raise MockError("publish_kafka must be a mapping")
        topic = _scalar_str(spec.get("topic"))
        if topic.strip() == "":
            raise MockError("publish_kafka.topic is required")
        self.topic = _compile(topic)
        self.payload = _payload_template(spec, base_dir, "publish_kafka")


class PublishAMQP:
    def __init__(self, spec, base_dir="."):
        if not isinstance(spec, dict):
            raise MockError("publish_amqp must be a mapping")
        exchange = _scalar_str(spec.get("exchange"))
        if exchange.strip() == "":
            raise MockError("publish_amqp.exchange is required")
        rk = _scalar_str(spec.get("routing_key"))
        if rk.strip() == "":
            raise MockError("publish_amqp.routing_key is required")
        self.exchange = _compile(exchange)
        self.routing_key = _compile(rk)
        self.payload = _payload_template(spec, base_dir, "publish_amqp")


class ReplyGRPC:
    def __init__(self, spec, base_dir="."):
        if not isinstance(spec, dict):
            raise MockError("reply_grpc must be a mapping")
        self.payload = _payload_template(spec, base_dir, "reply_grpc")
        headers = spec.get("headers") or {}
        if not isinstance(headers, dict):
            raise MockError("reply_grpc.headers must be a mapping")
        self.headers = [(str(k), _compile(_scalar_str(v))) for k, v in headers.items()]


def _payload_template(spec, base_dir, where):
    payload = _scalar_str(spec.get("payload"))
    pfile = spec.get("payload_from_file")
    from_file = False
    if payload == "" and pfile not in (None, ""):
        from_file = True
        path = os.path.join(base_dir, str(pfile))
        try:
            with open(path, encoding="utf-8") as f:
                payload = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise MockError(f"cannot read {where}.payload_from_file {pfile!r}: {e}")
    elif "payload" not in spec or spec.get("payload") is None:
        raise MockError(f"{where}.payload or {where}.payload_from_file is required")
    return _compile(payload, normalize_whitespace=not from_file)


def _scalar_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def _compile(src, normalize_whitespace=True):
    try:
        return Template(src, normalize_whitespace=normalize_whitespace)
    except TemplateError as e:
        raise MockError(f"invalid template {src!r}: {e}")


def compile_path(path):
    path = str(path or "/")
    if not path.startswith("/"):
        path = "/" + path
    segs = path.split("/")[1:]
    parts = []
    for seg in segs:
        if seg.startswith(":") and len(seg) > 1:
            parts.append(("param", seg[1:]))
        elif seg == "*":
            parts.append(("wild", None))
        else:
            parts.append(("lit", seg))
    return parts


def match_path(parts, path):
    segs = path.split("/")[1:] if path.startswith("/") else path.split("/")
    params = {}
    if parts and parts[-1][0] == "wild":
        if len(segs) < len(parts) - 1:
            return None
        head = parts[:-1]
        tail = "/".join(segs[len(head):])
        segs = segs[:len(head)]
        params["*"] = tail
    else:
        head = parts
        if len(segs) != len(parts):
            return None
    for (kind, val), seg in zip(head, segs):
        if kind == "lit":
            if val != seg:
                return None
        else:
            if seg == "":
                return None
            params[val] = urllib.parse.unquote(seg)
    return params


class Behavior:
    def __init__(self, raw, source, base_dir="."):
        if not isinstance(raw, dict):
            raise MockError("mock must be a mapping")
        key = raw.get("key")
        if not isinstance(key, str) or key == "":
            raise MockError("key is required and must be a non-empty string")
        self.key = key
        self.source = source
        self.kind = raw.get("kind") or "Behavior"
        values = raw.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise MockError("values must be a mapping")
        self.values = values
        expect = raw.get("expect") or {}
        if not isinstance(expect, dict):
            raise MockError("expect must be a mapping")
        http = expect.get("http")
        self.method = None
        self.path_parts = None
        self.path = None
        if http is not None:
            if not isinstance(http, dict):
                raise MockError("expect.http must be a mapping")
            self.method = str(http.get("method") or "GET").upper()
            self.path = str(http.get("path") or "/")
            self.path_parts = compile_path(self.path)
        self.kafka_topic = None
        kafka = expect.get("kafka")
        if kafka is not None:
            if not isinstance(kafka, dict):
                raise MockError("expect.kafka must be a mapping")
            topic = _scalar_str(kafka.get("topic"))
            if topic.strip() == "":
                raise MockError("expect.kafka.topic is required")
            self.kafka_topic = topic
        self.amqp = None
        amqp = expect.get("amqp")
        if amqp is not None:
            if not isinstance(amqp, dict):
                raise MockError("expect.amqp must be a mapping")
            exchange = _scalar_str(amqp.get("exchange"))
            rk = _scalar_str(amqp.get("routing_key"))
            queue = _scalar_str(amqp.get("queue")) or rk
            if queue == "":
                raise MockError("expect.amqp.queue or expect.amqp.routing_key is required")
            self.amqp = (exchange, rk, queue)
        self.grpc = None
        grpc = expect.get("grpc")
        if grpc is not None:
            if not isinstance(grpc, dict):
                raise MockError("expect.grpc must be a mapping")
            service = _scalar_str(grpc.get("service")).strip()
            gmethod = _scalar_str(grpc.get("method")).strip()
            if service == "":
                raise MockError("expect.grpc.service is required")
            if gmethod == "":
                raise MockError("expect.grpc.method is required")
            self.grpc = (service, gmethod)
        cond = expect.get("condition")
        cond = _scalar_str(cond)
        self.condition = _compile(cond) if cond.strip() != "" else None
        actions = raw.get("actions") or []
        if not isinstance(actions, list):
            raise MockError("actions must be a list")
        ordered = []
        replies = 0
        for a in actions:
            if not isinstance(a, dict):
                raise MockError("action must be a mapping")
            order = a.get("order", 0)
            if order is None:
                order = 0
            if isinstance(order, bool) or not isinstance(order, int):
                if isinstance(order, float) and order.is_integer():
                    order = int(order)
                else:
                    raise MockError("action order must be an integer")
            # Actions keep the base_dir of the file that defined them.
            adir = a.get("__base_dir__", base_dir) if "__base_dir__" in a else base_dir
            if "reply_http" in a:
                replies += 1
                act = ReplyHTTP(a["reply_http"], adir)
            elif "sleep" in a:
                act = Sleep(a["sleep"])
            elif "redis" in a:
                act = RedisAction(a["redis"])
            elif "send_http" in a:
                act = SendHTTP(a["send_http"], adir)
            elif "publish_kafka" in a:
                act = PublishKafka(a["publish_kafka"], adir)
            elif "publish_amqp" in a:
                act = PublishAMQP(a["publish_amqp"], adir)
            elif "reply_grpc" in a:
                act = ReplyGRPC(a["reply_grpc"], adir)
            else:
                log.warn("unsupported action ignored", key=key,
                         action=[k for k in a.keys() if k != "__base_dir__"])
                continue
            ordered.append((order, act))
        if replies > 1:
            raise MockError("a behavior may contain at most one reply_http action")
        ordered.sort(key=lambda x: x[0])  # stable sort keeps relative order
        self.actions = [act for _, act in ordered]


def find_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.lower().endswith((".yaml", ".yml")):
                out.append(os.path.join(dirpath, fn))
    return out


KINDS = ("Behavior", "Template", "AbstractBehavior")
KNOWN_FIELDS = ("key", "kind", "extend", "expect", "actions", "values", "template")
ALLOWED_FIELDS = {
    "Behavior": ("key", "kind", "extend", "expect", "actions", "values"),
    "AbstractBehavior": ("key", "kind", "expect", "actions", "values"),
    "Template": ("key", "kind", "template"),
}


def _validate_raw(raw):
    """Basic structural validation; returns the kind."""
    if not isinstance(raw, dict):
        raise MockError("mock must be a mapping")
    key = raw.get("key")
    if not isinstance(key, str) or key == "":
        raise MockError("key is required and must be a non-empty string")
    kind = raw.get("kind")
    if kind is None or kind == "":
        kind = "Behavior"
    if kind not in KINDS:
        raise MockError(f"unknown kind {kind!r}")
    allowed = ALLOWED_FIELDS[kind]
    for f in raw:
        if f in KNOWN_FIELDS and f not in allowed and raw[f] is not None:
            raise MockError(f"field {f!r} is not allowed for kind {kind}")
    if kind == "Template":
        if "template" not in raw or isinstance(raw["template"], (dict, list)):
            raise MockError("template is required and must be a string")
    else:
        ext = raw.get("extend")
        if ext is not None and not isinstance(ext, str):
            raise MockError("extend must be a string")
        if raw.get("values") is not None and not isinstance(raw["values"], dict):
            raise MockError("values must be a mapping")
        if raw.get("actions") is not None and not isinstance(raw["actions"], list):
            raise MockError("actions must be a list")
        if raw.get("expect") is not None and not isinstance(raw["expect"], dict):
            raise MockError("expect must be a mapping")
    return kind


def _is_zero(v):
    return v is None or v == "" or v == {} or v == []


def _deep_merge(parent, child):
    if not isinstance(parent, dict) or not isinstance(child, dict):
        return child if not _is_zero(child) else parent
    out = dict(parent)
    for k, v in child.items():
        if k in out:
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _tag_actions(actions, base_dir):
    out = []
    for a in actions or []:
        if isinstance(a, dict) and "__base_dir__" not in a:
            a = dict(a)
            a["__base_dir__"] = base_dir
        out.append(a)
    return out


def _merge(parent, child):
    out = {}
    for k in set(parent) | set(child):
        if k in ("values", "actions", "expect", "extend"):
            continue
        cv = child.get(k)
        out[k] = cv if not _is_zero(cv) else parent.get(k)
    out["values"] = {**(parent.get("values") or {}), **(child.get("values") or {})}
    out["actions"] = list(parent.get("actions") or []) + list(child.get("actions") or [])
    out["expect"] = _deep_merge(parent.get("expect") or {}, child.get("expect") or {})
    return out


def _resolve(key, entries, cache, stack):
    if key in cache:
        return cache[key]
    raw, path, base_dir = entries[key]
    own = dict(raw)
    own["actions"] = _tag_actions(raw.get("actions"), base_dir)
    own.pop("extend", None)
    parent_key = raw.get("extend")
    if isinstance(parent_key, str) and parent_key != "":
        if parent_key in stack:
            raise MockError(f"circular extend detected via {parent_key!r}")
        if parent_key in entries:
            parent = _resolve(parent_key, entries, cache, stack | {key})
            own = _merge(parent, own)
        else:
            log.warn("extended parent not found, skipping extension", key=key, extend=parent_key)
    cache[key] = own
    return own


def _read_mock_files(root):
    docs = []
    for path in find_files(root):
        try:
            with open(path, encoding="utf-8") as f:
                data = yaml_load(f.read())
        except (OSError, YAMLError, UnicodeDecodeError) as e:
            log.error("failed to load mock file", file=path, error=str(e))
            continue
        if data is None:
            continue
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            log.error("mock file must contain a list of mocks", file=path)
            continue
        for raw in data:
            docs.append((raw, path))
    return docs


def build_mocks(docs):
    """Build the active mock set from (raw, source, base_dir, origin) docs; last loaded wins.

    Returns (behaviors, templates, active_raws, errors) where errors maps
    (origin, key) -> message for rejected definitions. Does not touch globals.
    """
    behaviors = []
    errors = {}
    entries = {}  # key -> (raw, path, base_dir, origin) for Behavior / AbstractBehavior
    order = []  # keys in definition order (duplicates move to the end)
    templates = {}
    tpl_raws = {}
    for raw, path, base_dir, origin in docs:
        try:
            kind = _validate_raw(raw)
        except MockError as e:
            key = raw.get("key") if isinstance(raw, dict) else None
            log.error("invalid mock rejected", file=path, key=key, error=str(e))
            errors[(origin, key)] = str(e)
            continue
        key = raw["key"]
        if kind == "Template":
            try:
                tpl = _compile(_scalar_str(raw.get("template")))
            except MockError as e:
                log.error("invalid template rejected", file=path, key=key, error=str(e))
                errors[(origin, key)] = str(e)
                continue
            if key in templates:
                log.warn("duplicate template key overrides previous definition", key=key, file=path)
                tpl_raws.pop(key, None)
            templates[key] = tpl
            tpl_raws[key] = raw
            continue
        if key in entries:
            log.warn("duplicate mock key overrides previous definition",
                     key=key, file=path, previous_file=entries[key][1])
            order.remove(key)
        entries[key] = (raw, path, base_dir, origin)
        order.append(key)

    plain = {k: v[:3] for k, v in entries.items()}
    cache = {}
    active = []
    for key in order:
        raw, path, base_dir, origin = entries[key]
        try:
            merged = _resolve(key, plain, cache, frozenset())
        except MockError as e:
            log.error("invalid mock rejected", file=path, key=key, error=str(e))
            errors[(origin, key)] = str(e)
            continue
        if (raw.get("kind") or "Behavior") != "Behavior":
            active.append(raw)
            continue  # abstract behaviors never match directly
        merged = dict(merged)
        merged["kind"] = "Behavior"
        try:
            b = Behavior(merged, path, base_dir)
        except MockError as e:
            log.error("invalid mock rejected", file=path, key=key, error=str(e))
            errors[(origin, key)] = str(e)
            continue
        behaviors.append(b)
        active.append(raw)
    active.extend(tpl_raws.values())
    return behaviors, templates, active, errors


def read_fs_docs(root):
    if not os.path.isdir(root):
        log.warn("templates directory not found", dir=root)
        return []
    return [(raw, path, root, "fs") for raw, path in _read_mock_files(root)]


def load_mocks(root):
    behaviors, templates, _, _ = build_mocks(read_fs_docs(root))
    TEMPLATES.clear()
    TEMPLATES.update(templates)
    log.info("mocks loaded", count=len(behaviors), templates=len(templates), dir=root)
    return behaviors


# ---------------------------------------------------------------------------
# Template context
# ---------------------------------------------------------------------------

class HeaderMap:
    template_fields = ("Get", "Values")

    def __init__(self, items):
        self.items = list(items)

    def Get(self, name):  # noqa: N802
        n = str(name).lower()
        for k, v in self.items:
            if k.lower() == n:
                return v
        return ""

    def Values(self, name):  # noqa: N802
        n = str(name).lower()
        return [v for k, v in self.items if k.lower() == n]

    def go_string(self):
        d = {}
        for k, v in self.items:
            d.setdefault(k, []).append(v)
        return "map[" + " ".join(f"{k}:[{' '.join(v)}]" for k, v in sorted(d.items())) + "]"


class HTTPContext:
    template_fields = ("Param", "QueryParam", "Params", "Path", "Method")

    def __init__(self, method, path, params, query):
        self.Method = method
        self.Path = path
        self.Params = params
        self._query = query

    def Param(self, name):  # noqa: N802
        return self.Params.get(str(name), "")

    def QueryParam(self, name):  # noqa: N802
        vals = self._query.get(str(name))
        return vals[0] if vals else ""


def build_context(method, raw_path, headers, body, params, values=None):
    parsed = urllib.parse.urlsplit(raw_path)
    query = parsed.query
    return {
        "Values": values if values is not None else {},
        "HTTPHeader": HeaderMap(headers),
        "HTTPBody": body,
        "HTTPPath": raw_path,
        "HTTPQueryString": query,
        "HTTPPathParams": dict(params),
        "HTTPContext": HTTPContext(method, parsed.path, dict(params), urllib.parse.parse_qs(query)),
    }


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

CORS_ENABLED = False
CORS_HEADERS = [
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "*"),
    ("Access-Control-Allow-Headers", "*"),
    ("Access-Control-Allow-Credentials", "true"),
]


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""
    behaviors = []

    def log_message(self, fmt, *args):  # silence default stderr logging
        log.debug("http server", detail=fmt % args)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                size = int(line.split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while True:
                        trailer = self.rfile.readline()
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if length:
            try:
                n = int(length)
            except ValueError:
                n = 0
            if n > 0:
                return self.rfile.read(n)
        return b""

    def handle_any(self):
        body_bytes = self._read_body()
        body = body_bytes.decode("utf-8", errors="replace")
        method = self.command.upper()
        raw_path = self.path
        parsed = urllib.parse.urlsplit(raw_path)
        if parsed.scheme:  # absolute-form request target
            raw_path = parsed.path + ("?" + parsed.query if parsed.query else "")
            parsed = urllib.parse.urlsplit(raw_path)
        path_only = parsed.path or "/"
        header_items = list(self.headers.items())

        status, headers, out = 404, [("Content-Type", "text/plain; charset=utf-8")], "not found"
        matched_key = None
        for b in self.behaviors:
            if b.method is None or b.method != method:
                continue
            params = match_path(b.path_parts, path_only)
            if params is None:
                continue
            ctx = build_context(method, raw_path, header_items, body, params, b.values)
            if b.condition is not None:
                try:
                    res = b.condition.render(ctx)
                except Exception as e:  # noqa: BLE001
                    log.debug("condition render failed", key=b.key, error=str(e))
                    continue
                if res != "true":
                    continue
            matched_key = b.key
            status, headers, out = self._run_actions(b, ctx)
            break

        if matched_key is None and method == "OPTIONS" and CORS_ENABLED:
            status, headers, out = 200, [], b""  # CORS preflight
        if CORS_ENABLED:
            present = {k.lower() for k, _ in headers}
            headers = list(headers) + [(k, v) for k, v in CORS_HEADERS if k.lower() not in present]

        if isinstance(out, bytes):
            out_bytes = out
            out = f"<binary {len(out_bytes)} bytes>" if out_bytes else ""
        else:
            out_bytes = out.encode("utf-8")
        self.send_response(status)
        has_ct = False
        for k, v in headers:
            if k.lower() == "content-length":
                continue
            if k.lower() == "content-type":
                has_ct = True
            self.send_header(k, v)
        if not has_ct:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out_bytes)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(out_bytes)
        self.wfile.flush()

        req_dump = f"{method} {raw_path} {self.request_version}\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in header_items) + "\r\n" + body
        res_dump = f"HTTP/1.1 {status}\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in headers) + "\r\n" + out
        log.info("http request",
                 http_path=path_only,
                 http_method=method,
                 http_host=self.headers.get("Host", ""),
                 http_req=req_dump,
                 http_res=res_dump,
                 http_status=status,
                 key=matched_key)

    def _run_actions(self, b, ctx):
        status, headers, out = 200, [], ""
        replied = False
        for a in b.actions:
            if isinstance(a, Sleep):
                if a.seconds > 0:
                    time.sleep(a.seconds)
            elif isinstance(a, RedisAction):
                for t in a.items:
                    try:
                        t.render(ctx)
                    except Exception as e:  # noqa: BLE001
                        log.error("redis action render failed", key=b.key, error=str(e))
            elif isinstance(a, SendHTTP):
                send_http(a, ctx, b.key)
            elif isinstance(a, (PublishKafka, PublishAMQP)):
                MESSAGING.publish_action(a, ctx, b.key)
            elif isinstance(a, ReplyHTTP):
                replied = True
                status = a.status_code
                headers = []
                try:
                    for k, t in a.headers:
                        headers.append((k, t.render(ctx)))
                    if a.binary is not None:
                        out = a.binary
                        if a.binary_file_name and not any(
                                k.lower() == "content-disposition" for k, _ in headers):
                            headers.append(("Content-Disposition",
                                            f'inline; filename="{a.binary_file_name}"'))
                    else:
                        out = a.body.render(ctx)
                except Exception as e:  # noqa: BLE001
                    log.error("template render failed", key=b.key, error=str(e))
                    return 500, [("Content-Type", "text/plain; charset=utf-8")], "template render error: " + str(e)
        if not replied:
            status = 200
        return status, headers, out

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.handle_any
        raise AttributeError(name)


SEND_HTTP_TIMEOUT = 10.0
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def send_http(a, ctx, key):
    try:
        url = a.url.render(ctx).strip()
        headers = {k: t.render(ctx) for k, t in a.headers}
        body = a.body.render(ctx)
    except Exception as e:  # noqa: BLE001
        log.error("send_http render failed", key=key, error=str(e))
        return
    try:
        if a.binary is not None and a.method == "POST":
            data, ctype = _multipart(a.binary, a.binary_file_name, headers)
            headers["Content-Type"] = ctype
        elif a.binary is not None:
            data = a.binary
        else:
            data = body.encode("utf-8") if body != "" or a.method not in ("GET", "HEAD") else None
        req = urllib.request.Request(url, data=data, headers=headers, method=a.method)
        try:
            with _OPENER.open(req, timeout=SEND_HTTP_TIMEOUT) as resp:
                resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            status = e.code
        log.info("send_http done", key=key, url=url, method=a.method, status=status)
    except Exception as e:  # noqa: BLE001
        log.error("send_http failed", key=key, url=url, method=a.method, error=str(e))


def _multipart(data, filename, headers):
    """Build a multipart/form-data body with a single 'file' part."""
    part_ct = "application/octet-stream"
    for k in list(headers):
        if k.lower() == "content-type":
            v = headers.pop(k)
            if v.strip() and not v.lower().startswith("multipart/"):
                part_ct = v.strip()
    boundary = "hmock" + os.urandom(16).hex()
    fname = filename.replace("\\", "\\\\").replace('"', '\\"')
    head = (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n'
            f"Content-Type: {part_ct}\r\n\r\n").encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + data + tail, f"multipart/form-data; boundary={boundary}"


def _redis_arg(v):
    return redisstore.format_result(v) if isinstance(v, (list, tuple)) else _scalar_str(v)


def setup_redis():
    kind = (os.environ.get("HM_REDIS_TYPE") or "memory").strip().lower()
    url = os.environ.get("HM_REDIS_URL") or "redis://redis:6379"
    if kind not in ("memory", "redis"):
        log.warn("unknown HM_REDIS_TYPE, using memory", value=kind)
        kind = "memory"
    store = redisstore.make_store(kind, url)

    def redis_do(cmd, *args):
        for x in (cmd,) + args:
            if _redis_arg(x).startswith(persist.INTERNAL_PREFIX):
                log.error("redisDo blocked on reserved keyspace", command=str(cmd))
                raise TemplateError(
                    f"redisDo: access to reserved keyspace {persist.INTERNAL_PREFIX}* is forbidden")
        try:
            return redisstore.format_result(store.do(_redis_arg(cmd), *[_redis_arg(x) for x in args]))
        except redisstore.RedisError as e:
            log.error("redisDo failed", command=str(cmd), error=str(e))
            return ""

    FUNCS["redisDo"] = redis_do
    log.info("redis backend ready", type=kind)
    return kind, store


# ---------------------------------------------------------------------------
# Kafka / AMQP
# ---------------------------------------------------------------------------

def _env_str(name):
    v = os.environ.get(name)
    return v if v is not None and v.strip() != "" else None


def kafka_side_config(side):
    """Resolve broker/SASL/TLS settings for 'PRODUCER' or 'CONSUMER'."""
    brokers = (_env_str(f"HM_KAFKA_{side}_SEED_BROKERS") or _env_str("HM_KAFKA_SEED_BROKERS")
               or "kafka:9092")
    user = os.environ.get(f"HM_KAFKA_SASL_{side}_USERNAME")
    if user is None or user == "":
        user = os.environ.get("HM_KAFKA_SASL_USERNAME", "")
    pw = os.environ.get(f"HM_KAFKA_SASL_{side}_PASSWORD")
    if pw is None or pw == "":
        pw = os.environ.get("HM_KAFKA_SASL_PASSWORD", "")
    if _env_str(f"HM_KAFKA_TLS_{side}_ENABLED") is not None:
        tls = _env_bool(f"HM_KAFKA_TLS_{side}_ENABLED", False)
    else:
        tls = _env_bool("HM_KAFKA_TLS_ENABLED", False)
    sasl = (user, pw) if user and pw else None
    return {"brokers": [b.strip() for b in brokers.split(",") if b.strip()],
            "sasl": sasl, "tls": tls}


def kafka_context(topic, payload, values):
    return {"Values": values if values is not None else {},
            "KafkaTopic": topic, "KafkaPayload": payload}


def amqp_context(exchange, rk, queue, payload, values):
    return {"Values": values if values is not None else {},
            "AMQPExchange": exchange, "AMQPRoutingKey": rk,
            "AMQPQueue": queue, "AMQPPayload": payload}


class Messaging:
    def __init__(self):
        self.kafka_enabled = False
        self.amqp_enabled = False
        self.kafka_producer = None
        self.amqp_publisher = None

    def start(self):
        self.kafka_enabled = _env_bool("HM_KAFKA_ENABLED", False)
        self.amqp_enabled = _env_bool("HM_AMQP_ENABLED", False)
        if self.kafka_enabled:
            client_id = os.environ.get("HM_KAFKA_CLIENT_ID") or "hmock"
            p = kafka_side_config("PRODUCER")
            c = kafka_side_config("CONSUMER")
            self.kafka_producer = messaging.KafkaClient(p["brokers"], client_id, p["tls"], p["sasl"])
            consumer = messaging.KafkaClient(c["brokers"], client_id, c["tls"], c["sasl"])
            messaging.KafkaConsumer(consumer, self.kafka_topics, self.on_kafka, log).start()
            log.info("kafka enabled", producer_brokers=p["brokers"], consumer_brokers=c["brokers"],
                     producer_sasl=p["sasl"] is not None, consumer_sasl=c["sasl"] is not None,
                     producer_tls=p["tls"], consumer_tls=c["tls"])
        if self.amqp_enabled:
            url = os.environ.get("HM_AMQP_URL") or "amqp://guest:guest@rabbitmq:5672"
            self.amqp_publisher = messaging.AMQPPublisher(url, log)
            threading.Thread(target=self.amqp_publisher.keepalive_loop, daemon=True).start()
            messaging.AMQPConsumer(url, self.amqp_bindings, self.on_amqp, log).start()
            log.info("amqp enabled")

    @staticmethod
    def kafka_topics():
        return {b.kafka_topic for b in MockHandler.behaviors if b.kafka_topic}

    @staticmethod
    def amqp_bindings():
        return [b.amqp for b in MockHandler.behaviors if b.amqp]

    @staticmethod
    def _run_matching(behaviors, make_ctx, kind):
        for b in behaviors:
            ctx = make_ctx(b)
            if b.condition is not None:
                try:
                    if b.condition.render(ctx) != "true":
                        continue
                except Exception as e:  # noqa: BLE001
                    log.debug("condition render failed", key=b.key, error=str(e))
                    continue
            log.info(f"{kind} message matched", key=b.key)
            MockHandler._run_actions(None, b, ctx)

    def on_kafka(self, topic, value):
        payload = value.decode("utf-8", errors="replace")
        log.info("kafka message received", kafka_topic=topic, kafka_payload=payload)
        matching = [b for b in MockHandler.behaviors if b.kafka_topic == topic]
        self._run_matching(matching, lambda b: kafka_context(topic, payload, b.values), "kafka")

    def on_amqp(self, exchange, rk, queue, body):
        payload = body.decode("utf-8", errors="replace")
        log.info("amqp message received", amqp_exchange=exchange, amqp_routing_key=rk,
                 amqp_queue=queue, amqp_payload=payload)
        matching = [b for b in MockHandler.behaviors if b.amqp and b.amqp[2] == queue]
        self._run_matching(matching, lambda b: amqp_context(exchange, rk, queue, payload, b.values),
                           "amqp")

    def publish_action(self, a, ctx, key):
        if isinstance(a, PublishKafka):
            try:
                topic = a.topic.render(ctx).strip()
                payload = a.payload.render(ctx)
            except Exception as e:  # noqa: BLE001
                log.error("publish_kafka render failed", key=key, error=str(e))
                return
            if not self.kafka_enabled:
                log.warn("publish_kafka skipped: kafka disabled", key=key, topic=topic)
                return
            try:
                self.kafka_producer.produce(topic, payload.encode("utf-8"))
                log.info("publish_kafka done", key=key, topic=topic, payload=payload)
            except Exception as e:  # noqa: BLE001
                log.error("publish_kafka failed", key=key, topic=topic, error=str(e))
        else:
            try:
                exchange = a.exchange.render(ctx).strip()
                rk = a.routing_key.render(ctx).strip()
                payload = a.payload.render(ctx)
            except Exception as e:  # noqa: BLE001
                log.error("publish_amqp render failed", key=key, error=str(e))
                return
            if not self.amqp_enabled:
                log.warn("publish_amqp skipped: amqp disabled", key=key, exchange=exchange)
                return
            try:
                self.amqp_publisher.publish(exchange, rk, payload.encode("utf-8"))
                log.info("publish_amqp done", key=key, exchange=exchange, routing_key=rk,
                         payload=payload)
            except Exception as e:  # noqa: BLE001
                log.error("publish_amqp failed", key=key, exchange=exchange, error=str(e))


MESSAGING = Messaging()


# ---------------------------------------------------------------------------
# gRPC
# ---------------------------------------------------------------------------

GRPC_POOL = None  # grpcproto.DescriptorPool once descriptor sets are loaded


def grpc_context(service, method, payload, headers, values):
    return {"Values": values if values is not None else {},
            "GRPCService": service, "GRPCMethod": method,
            "GRPCPayload": payload, "GRPCHeader": HeaderMap(headers)}


def needs_descriptors(behaviors):
    return any(b.grpc is not None or any(isinstance(a, ReplyGRPC) for a in b.actions)
               for b in behaviors)


def descriptor_paths(templates_dir):
    raw = os.environ.get("HM_GRPC_DESCRIPTOR_SET_PATHS") or ""
    out = []
    for p in raw.split(","):
        p = p.strip()
        if not p:
            continue
        if not os.path.isabs(p):
            p = os.path.join(templates_dir, p)
        out.append(p)
    return out


def grpc_handle(service, method, headers, message):
    pool = GRPC_POOL
    matching = [b for b in MockHandler.behaviors if b.grpc == (service, method)]
    if not matching:
        log.info("grpc request unmatched", grpc_service=service, grpc_method=method)
        raise grpcproto.GrpcError(grpcproto.GRPC_UNIMPLEMENTED,
                                  f"no behavior matches {service}/{method}")
    if pool is None:
        raise grpcproto.GrpcError(grpcproto.GRPC_INTERNAL, "no protobuf descriptors loaded")
    try:
        in_md, out_md = pool.method(service, method)
    except grpcproto.ProtoError as e:
        raise grpcproto.GrpcError(grpcproto.GRPC_UNIMPLEMENTED, str(e))
    try:
        payload = json.dumps(grpcproto.decode_message(in_md, message), separators=(",", ":"))
    except grpcproto.ProtoError as e:
        raise grpcproto.GrpcError(grpcproto.GRPC_INVALID_ARGUMENT,
                                  f"cannot decode request: {e}")
    log.info("grpc request received", grpc_service=service, grpc_method=method,
             grpc_payload=payload)
    for b in matching:
        ctx = grpc_context(service, method, payload, headers, b.values)
        if b.condition is not None:
            try:
                if b.condition.render(ctx) != "true":
                    continue
            except Exception as e:  # noqa: BLE001
                log.debug("condition render failed", key=b.key, error=str(e))
                continue
        log.info("grpc request matched", key=b.key, grpc_service=service, grpc_method=method)
        return _run_grpc_actions(b, ctx, out_md)
    raise grpcproto.GrpcError(grpcproto.GRPC_UNIMPLEMENTED,
                              f"no behavior condition matches {service}/{method}")


def _run_grpc_actions(b, ctx, out_md):
    metadata = []
    reply = None
    for a in b.actions:
        if isinstance(a, Sleep):
            if a.seconds > 0:
                time.sleep(a.seconds)
        elif isinstance(a, RedisAction):
            for t in a.items:
                try:
                    t.render(ctx)
                except Exception as e:  # noqa: BLE001
                    log.error("redis action render failed", key=b.key, error=str(e))
        elif isinstance(a, SendHTTP):
            send_http(a, ctx, b.key)
        elif isinstance(a, (PublishKafka, PublishAMQP)):
            MESSAGING.publish_action(a, ctx, b.key)
        elif isinstance(a, ReplyGRPC) and reply is None:
            try:
                text = a.payload.render(ctx)
                metadata = [(k, t.render(ctx)) for k, t in a.headers]
            except Exception as e:  # noqa: BLE001
                log.error("template render failed", key=b.key, error=str(e))
                raise grpcproto.GrpcError(grpcproto.GRPC_INTERNAL, f"template render error: {e}")
            try:
                obj = json.loads(text) if text.strip() else {}
            except ValueError as e:
                log.error("reply_grpc payload is not valid JSON", key=b.key, error=str(e))
                raise grpcproto.GrpcError(grpcproto.GRPC_INTERNAL,
                                          f"reply payload is not valid JSON: {e}")
            try:
                reply = grpcproto.encode_message(out_md, obj)
            except grpcproto.ProtoError as e:
                log.error("reply_grpc payload encoding failed", key=b.key, error=str(e))
                raise grpcproto.GrpcError(grpcproto.GRPC_INTERNAL,
                                          f"cannot encode reply: {e}")
    return metadata, reply if reply is not None else b""


def start_grpc(templates_dir):
    """Start the gRPC server if enabled; exits the process on configuration errors."""
    global GRPC_POOL
    if not _env_bool("HM_GRPC_ENABLED", False):
        return None
    host = os.environ.get("HM_GRPC_HOST") or "0.0.0.0"
    try:
        port = int(os.environ.get("HM_GRPC_PORT") or "50051")
    except ValueError:
        log.error("invalid HM_GRPC_PORT", value=os.environ.get("HM_GRPC_PORT"))
        sys.exit(1)
    required = needs_descriptors(MockHandler.behaviors)
    paths = descriptor_paths(templates_dir)
    if paths:
        try:
            GRPC_POOL = grpcproto.load_descriptor_sets(paths)
            log.info("grpc descriptor sets loaded", paths=paths,
                     methods=len(GRPC_POOL.methods))
        except grpcproto.ProtoError as e:
            if required:
                log.error("failed to load grpc descriptor sets", error=str(e))
                sys.exit(1)
            log.warn("failed to load grpc descriptor sets", error=str(e))
    elif required:
        log.error("gRPC behaviors require HM_GRPC_DESCRIPTOR_SET_PATHS")
        sys.exit(1)
    if GRPC_POOL is not None:
        for b in MockHandler.behaviors:
            if b.grpc is not None and b.grpc not in GRPC_POOL.methods:
                log.warn("grpc method not found in descriptor sets", key=b.key,
                         grpc_service=b.grpc[0], grpc_method=b.grpc[1])
    try:
        srv = grpcproto.GrpcServer(host, port, grpc_handle, log)
    except OSError as e:
        log.error("failed to start gRPC server", error=str(e), host=host, port=port)
        sys.exit(1)
    srv.start()
    log.info("gRPC server listening", host=host, port=port)
    return srv


# ---------------------------------------------------------------------------
# Dry-run evaluation
# ---------------------------------------------------------------------------

def _nonempty(d, field):
    v = d.get(field)
    return v is not None and not isinstance(v, (dict, list)) and _scalar_str(v).strip() != ""


def _ctx_str(d, field):
    return _scalar_str(d.get(field))


def _ctx_headers(d, where):
    h = d.get("headers")
    if h is None:
        return []
    if not isinstance(h, dict):
        raise MockError(f"{where}.headers must be an object")
    out = []
    for k, v in h.items():
        if isinstance(v, list):
            out.extend((str(k), _scalar_str(x)) for x in v)
        else:
            out.append((str(k), _scalar_str(v)))
    return out


def evaluate_request(req, base_dir):
    """Evaluate a mock against simulated contexts. Raises MockError on validation errors."""
    if not isinstance(req, dict):
        raise MockError("request body must be a JSON object")
    mock = req.get("mock")
    if not isinstance(mock, dict):
        raise MockError("mock is required and must be an object")
    key = mock.get("key")
    if not isinstance(key, str) or key.strip() == "":
        raise MockError("mock.key is required")
    expect = mock.get("expect")
    if not isinstance(expect, dict):
        raise MockError("mock.expect is required and must be an object")
    channels = [c for c in ("http", "kafka", "amqp", "grpc") if expect.get(c) is not None]
    if not channels:
        raise MockError("mock.expect must include one of http, kafka, amqp or grpc")
    required = {"http": ("method", "path"), "kafka": ("topic",),
                "amqp": ("exchange", "routing_key"), "grpc": ("service", "method")}
    for c in channels:
        spec = expect[c]
        if not isinstance(spec, dict):
            raise MockError(f"mock.expect.{c} must be an object")
        for f in required[c]:
            if not _nonempty(spec, f):
                raise MockError(f"mock.expect.{c}.{f} is required")
    context = req.get("context")
    if not isinstance(context, dict):
        raise MockError("context is required and must be an object")
    for name in ("http_context", "kafka_context", "amqp_context", "grpc_context"):
        if context.get(name) is not None and not isinstance(context[name], dict):
            raise MockError(f"context.{name} must be an object")
    for c in channels:
        if not isinstance(context.get(c + "_context"), dict):
            raise MockError(f"context.{c}_context is required to evaluate expect.{c}")
    raw = dict(mock)
    raw.pop("extend", None)
    raw["kind"] = "Behavior"
    try:
        _validate_raw(raw)
        b = Behavior(raw, "evaluate", base_dir)
    except MockError as e:
        raise MockError(f"invalid mock: {e}")

    # Build the merged template context.
    ctx = {"Values": b.values}
    hc = context.get("http_context")
    if isinstance(hc, dict):
        method = _ctx_str(hc, "method").upper()
        path = _ctx_str(hc, "path") or "/"
        qs = _ctx_str(hc, "query_string").lstrip("?")
        if "?" in path and not qs:
            path, qs = path.split("?", 1)
        params = {}
        if b.path_parts is not None:
            params = match_path(b.path_parts, urllib.parse.urlsplit(path).path or "/") or {}
        raw_path = path + ("?" + qs if qs else "")
        hctx = build_context(method, raw_path, _ctx_headers(hc, "context.http_context"),
                             _ctx_str(hc, "body"), params, b.values)
        hctx["HTTPPath"] = path
        hctx["HTTPQueryString"] = qs
        ctx.update(hctx)
    kc = context.get("kafka_context")
    if isinstance(kc, dict):
        ctx.update(kafka_context(_ctx_str(kc, "topic"), _ctx_str(kc, "payload"), b.values))
    ac = context.get("amqp_context")
    if isinstance(ac, dict):
        ctx.update(amqp_context(_ctx_str(ac, "exchange"), _ctx_str(ac, "routing_key"),
                                _ctx_str(ac, "queue"), _ctx_str(ac, "payload"), b.values))
    gc = context.get("grpc_context")
    if isinstance(gc, dict):
        ctx.update(grpc_context(_ctx_str(gc, "service"), _ctx_str(gc, "method"),
                                _ctx_str(gc, "payload"),
                                _ctx_headers(gc, "context.grpc_context"), b.values))

    # Channel-specific matching.
    passed = True
    if b.path_parts is not None:
        path_only = urllib.parse.urlsplit(ctx["HTTPPath"]).path or "/"
        if b.method != ctx["HTTPContext"].Method or match_path(b.path_parts, path_only) is None:
            passed = False
    if b.kafka_topic is not None and b.kafka_topic != ctx.get("KafkaTopic"):
        passed = False
    if b.amqp is not None and b.amqp != (ctx.get("AMQPExchange"), ctx.get("AMQPRoutingKey"),
                                         ctx.get("AMQPQueue")):
        passed = False
    if b.grpc is not None and b.grpc != (ctx.get("GRPCService"), ctx.get("GRPCMethod")):
        passed = False
    if not passed:
        return {"expect_passed": False, "condition_passed": False, "condition_rendered": "",
                "actions_performed": []}

    rendered = ""
    if b.condition is not None:
        try:
            rendered = b.condition.render(ctx)
        except Exception as e:  # noqa: BLE001
            return {"expect_passed": True, "condition_passed": False,
                    "condition_rendered": "", "condition_error": str(e),
                    "actions_performed": []}
        if rendered != "true":
            return {"expect_passed": True, "condition_passed": False,
                    "condition_rendered": rendered, "actions_performed": []}
    elif expect.get("condition") is not None:
        rendered = _scalar_str(expect.get("condition"))

    performed = []
    for a in b.actions:  # already sorted by order
        try:
            if isinstance(a, ReplyHTTP):
                headers = {}
                for k, t in a.headers:
                    headers[k] = t.render(ctx)
                if a.binary is not None:
                    out = a.binary
                    body = out.decode("utf-8", errors="replace")
                    if a.binary_file_name and not any(
                            k.lower() == "content-disposition" for k in headers):
                        headers["Content-Disposition"] = \
                            f'inline; filename="{a.binary_file_name}"'
                else:
                    body = a.body.render(ctx)
                    out = body.encode("utf-8")
                for k in list(headers):
                    if k.lower() == "content-length":
                        del headers[k]
                ctype = next((v for k, v in headers.items() if k.lower() == "content-type"),
                             None)
                if ctype is None:
                    ctype = "application/json"
                    headers["Content-Type"] = ctype
                headers["Content-Length"] = str(len(out))
                performed.append({"reply_http_action_performed": {
                    "status_code": str(a.status_code), "content_type": ctype,
                    "body": body, "headers": headers}})
            elif isinstance(a, PublishKafka):
                performed.append({"publish_kafka_action_performed": {
                    "topic": a.topic.render(ctx).strip(), "payload": a.payload.render(ctx)}})
        except Exception as e:  # noqa: BLE001
            raise MockError(f"action render failed: {e}")
    return {"expect_passed": True, "condition_passed": True, "condition_rendered": rendered,
            "actions_performed": performed}


class MockState:
    """Holds the active mock set: filesystem + persisted API mocks + template sets."""

    def __init__(self, templates_dir, store):
        self.templates_dir = templates_dir
        self.store = store
        self.lock = threading.RLock()
        self.active = []

    def docs(self, extra=None):
        docs = read_fs_docs(self.templates_dir)
        base_dir = self.templates_dir
        for raw in self.store.base():
            docs.append((raw, "api", base_dir, "api"))
        for name, mocks in self.store.sets().items():
            for raw in mocks:
                docs.append((raw, f"template_set:{name}", base_dir, "set:" + name))
        if extra:
            docs.extend(extra)
        return docs

    def reload(self):
        with self.lock:
            try:
                docs = self.docs()
            except Exception as e:  # noqa: BLE001
                log.error("failed to read persisted mocks", error=str(e))
                return
            behaviors, templates, active, _ = build_mocks(docs)
            TEMPLATES.clear()
            TEMPLATES.update(templates)
            MockHandler.behaviors = behaviors
            self.active = active
            log.info("mocks loaded", count=len(behaviors), templates=len(templates),
                     dir=self.templates_dir)

    def validate(self, mocks, origin, replace_set=None):
        """Raise MockError if any submitted mock is invalid in the context of the active set."""
        for m in mocks:
            _validate_raw(m)
        docs = read_fs_docs(self.templates_dir)
        base_dir = self.templates_dir
        for raw in self.store.base():
            docs.append((raw, "api", base_dir, "api"))
        for name, ms in self.store.sets().items():
            if name == replace_set:
                continue
            for raw in ms:
                docs.append((raw, "set", base_dir, "set:" + name))
        docs.extend((m, "submitted", base_dir, "submitted") for m in mocks)
        _, _, _, errors = build_mocks(docs)
        for (o, key), msg in errors.items():
            if o == "submitted":
                raise MockError(f"mock {key!r}: {msg}")


def parse_mocks_body(body):
    text = body.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        try:
            data = yaml_load(text)
        except YAMLError as e:
            raise MockError(f"invalid request body: {e}")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise MockError("request body must be a list of mocks")
    for m in data:
        _validate_raw(m)
    return data


class AdminHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock-admin"
    sys_version = ""
    state = None

    def log_message(self, fmt, *args):
        log.debug("admin http server", detail=fmt % args)

    def _send(self, status, payload=None):
        if payload is None:
            data = b""
        else:
            data = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)
        self.wfile.flush()

    def _body(self):
        n = self.headers.get("Content-Length")
        try:
            n = int(n) if n else 0
        except ValueError:
            n = 0
        return self.rfile.read(n) if n > 0 else b""

    def _route(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
        method = self.command.upper()
        body = self._body()
        st = self.state
        if path == "/api/v1/health" and method == "GET":
            return self._send(200, {"status": "OK"})
        if path == "/api/v1/evaluate":
            if method != "POST":
                return self._send(405, {"error": "method not allowed"})
            try:
                req = json.loads(body.decode("utf-8", errors="replace"))
            except ValueError as e:
                return self._send(400, {"error": f"invalid JSON body: {e}"})
            try:
                result = evaluate_request(req, st.templates_dir)
            except MockError as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, result)
        if path == "/api/v1/templates":
            if method == "GET":
                with st.lock:
                    return self._send(200, list(st.active))
            if method == "POST":
                try:
                    mocks = parse_mocks_body(body)
                    with st.lock:
                        st.validate(mocks, "api")
                        st.store.upsert_base(mocks)
                        st.reload()
                except MockError as e:
                    return self._send(400, {"error": str(e)})
                log.info("api templates added", keys=[m["key"] for m in mocks])
                return self._send(200, mocks)
            if method == "DELETE":
                with st.lock:
                    st.store.clear_base()
                    st.reload()
                return self._send(204)
            return self._send(405, {"error": "method not allowed"})
        if path.startswith("/api/v1/templates/"):
            key = urllib.parse.unquote(path[len("/api/v1/templates/"):])
            if method != "DELETE":
                return self._send(405, {"error": "method not allowed"})
            with st.lock:
                found = st.store.delete_base(key)
                if found:
                    st.reload()
            if not found:
                return self._send(404, {"error": f"template {key!r} not found"})
            return self._send(204)
        if path.startswith("/api/v1/template_sets/"):
            name = urllib.parse.unquote(path[len("/api/v1/template_sets/"):])
            if not name:
                return self._send(404, {"error": "not found"})
            if method == "POST":
                try:
                    mocks = parse_mocks_body(body)
                    with st.lock:
                        st.validate(mocks, "set:" + name, replace_set=name)
                        st.store.put_set(name, mocks)
                        st.reload()
                except MockError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, mocks)
            if method == "DELETE":
                with st.lock:
                    st.store.delete_set(name)
                    st.reload()
                return self._send(204)
            return self._send(405, {"error": "method not allowed"})
        return self._send(404, {"error": "not found"})

    def _handle(self):
        try:
            self._route()
        except Exception as e:  # noqa: BLE001
            log.error("admin request failed", error=str(e))
            try:
                self._send(500, {"error": str(e)})
            except OSError:
                pass

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _handle


def _env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "t", "y")


def dir_signature(root):
    """Snapshot of every file under root (path, mtime, size) used to detect changes."""
    sig = []
    if not os.path.isdir(root):
        return tuple(sig)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames.sort()
        for fn in sorted(filenames):
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            sig.append((p, st.st_mtime_ns, st.st_size))
    return tuple(sig)


# ---------------------------------------------------------------------------
# omctl - admin CLI
# ---------------------------------------------------------------------------

def _omctl_payload(directory):
    mocks = []
    for path in find_files(directory):
        with open(path, encoding="utf-8") as f:
            data = yaml_load(f.read())
        if data is None:
            continue
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            raise ValueError(f"{path}: file must contain a list of mocks")
        mocks.extend(data)
    try:
        import yaml as pyyaml
        return pyyaml.safe_dump(mocks, sort_keys=False, allow_unicode=True)
    except ImportError:  # pragma: no cover
        return json.dumps(mocks, indent=2, default=str) + "\n"


def _omctl_request(method, url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with _OPENER.open(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def omctl_main(argv):
    import argparse

    parser = argparse.ArgumentParser(prog="omctl", description="hmock admin CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("push", help="push a directory of YAML templates")
    p.add_argument("-d", "--directory", default="./demo_templates")
    p.add_argument("-u", "--url", default="http://localhost:9998")
    p.add_argument("-k", "--set-key", dest="set_key", default=None)
    d = sub.add_parser("delete", help="delete a template set")
    d.add_argument("-u", "--url", default="http://localhost:9998")
    d.add_argument("-k", "--set-key", dest="set_key", required=True)
    args = parser.parse_args(argv)
    base = args.url.rstrip("/")
    try:
        if args.command == "push":
            if not os.path.isdir(args.directory):
                print(f"omctl: directory not found: {args.directory}", file=sys.stderr)
                return 1
            payload = _omctl_payload(args.directory).encode("utf-8")
            if args.set_key:
                url = f"{base}/api/v1/template_sets/{urllib.parse.quote(args.set_key, safe='')}"
            else:
                url = f"{base}/api/v1/templates"
            status, body = _omctl_request("POST", url, payload,
                                          {"Content-Type": "application/yaml"})
            if not 200 <= status < 300:
                print(f"omctl: push failed: HTTP {status}: {body.decode('utf-8', 'replace')}",
                      file=sys.stderr)
                return 1
            print(f"pushed templates to {url}")
            return 0
        url = f"{base}/api/v1/template_sets/{urllib.parse.quote(args.set_key, safe='')}"
        status, body = _omctl_request("DELETE", url)
        if status != 204:
            print(f"omctl: delete failed: HTTP {status}: {body.decode('utf-8', 'replace')}",
                  file=sys.stderr)
            return 1
        print(f"deleted template set {args.set_key}")
        return 0
    except (OSError, ValueError, YAMLError) as e:
        print(f"omctl: {e}", file=sys.stderr)
        return 1


def main():
    global CORS_ENABLED
    CORS_ENABLED = _env_bool("HM_CORS_ENABLED", False)
    templates_dir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("HM_HTTP_PORT", "9999"))
    except ValueError:
        log.error("invalid HM_HTTP_PORT", value=os.environ.get("HM_HTTP_PORT"))
        sys.exit(1)

    kind, rstore = setup_redis()
    state = MockState(templates_dir, persist.make_store(kind, rstore))
    initial_sig = dir_signature(templates_dir)
    state.reload()
    AdminHandler.state = state
    MESSAGING.start()
    start_grpc(templates_dir)

    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True

    admin_server = None
    if _env_bool("HM_ADMIN_HTTP_ENABLED", True):
        ahost = os.environ.get("HM_ADMIN_HTTP_HOST", "0.0.0.0")
        try:
            aport = int(os.environ.get("HM_ADMIN_HTTP_PORT", "9998"))
        except ValueError:
            log.error("invalid HM_ADMIN_HTTP_PORT", value=os.environ.get("HM_ADMIN_HTTP_PORT"))
            sys.exit(1)
        try:
            admin_server = ThreadingHTTPServer((ahost, aport), AdminHandler)
        except OSError as e:
            log.error("failed to start admin HTTP server", error=str(e), host=ahost, port=aport)
        if admin_server is not None:
            threading.Thread(target=admin_server.serve_forever, daemon=True).start()
            log.info("admin HTTP server listening", host=ahost, port=aport)

    if kind == "redis":
        # Other instances may mutate the shared store: poll for changes.
        def poll():
            while True:
                time.sleep(5)
                state.reload()
        threading.Thread(target=poll, daemon=True).start()

    if _env_bool("HM_TEMPLATES_DIR_HOT_RELOAD", True):
        def watch():
            last = initial_sig
            pending = None
            while True:
                time.sleep(0.3)
                try:
                    cur = dir_signature(templates_dir)
                except Exception:  # noqa: BLE001
                    continue
                if cur == last:
                    pending = None
                    continue
                # Debounce: reload once the directory has been stable for one interval,
                # so partially written files are not loaded.
                if cur != pending:
                    pending = cur
                    continue
                last, pending = cur, None
                log.info("templates directory changed, reloading", dir=templates_dir)
                state.reload()
        threading.Thread(target=watch, daemon=True).start()

    try:
        server = ThreadingHTTPServer((host, port), MockHandler)
    except OSError as e:
        log.error("failed to start HTTP server", error=str(e), host=host, port=port)
        sys.exit(1)
    log.info("HTTP server listening", host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if admin_server is not None:
            admin_server.server_close()


if __name__ == "__main__":
    import signal

    if len(sys.argv) > 1 and sys.argv[1] == "omctl":
        sys.exit(omctl_main(sys.argv[2:]))

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    main()
