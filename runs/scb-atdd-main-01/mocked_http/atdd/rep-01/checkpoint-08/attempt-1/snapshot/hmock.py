"""hmock - a mock server driven by YAML mock definitions (HTTP)."""

import datetime
import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yaml  # noqa: E402

from gotemplate import Context, Header, TemplateError, render, set_named_templates  # noqa: E402

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LEVELS = {"debug": 10, "info": 20, "warn": 30, "warning": 30, "error": 40}
LEVEL_NAMES = {10: "debug", 20: "info", 30: "warn", 40: "error"}


class Logger:
    def __init__(self, level="info"):
        self.level = LEVELS.get(str(level).strip().lower(), 20)
        self.lock = threading.Lock()

    def log(self, level, msg, **fields):
        if level < self.level:
            return
        rec = {
            "level": LEVEL_NAMES[level],
            "time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "msg": msg,
        }
        rec.update(fields)
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with self.lock:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except (OSError, ValueError):
                pass

    def debug(self, msg, **f):
        self.log(10, msg, **f)

    def info(self, msg, **f):
        self.log(20, msg, **f)

    def warn(self, msg, **f):
        self.log(30, msg, **f)

    def error(self, msg, **f):
        self.log(40, msg, **f)


log = Logger(os.environ.get("HM_LOG_LEVEL", "info"))


# ---------------------------------------------------------------------------
# YAML loading (YAML 1.2-like booleans: only true/false)
# ---------------------------------------------------------------------------

class _Loader(yaml.SafeLoader):
    pass


_Loader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


class ConfigError(Exception):
    pass


_DUR_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")
_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
          "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(v):
    """Parse a Go-style duration; returns seconds."""
    if isinstance(v, bool):
        raise ConfigError("invalid duration %r" % v)
    if isinstance(v, (int, float)):
        return float(v) * 1e-9  # Go time.Duration integer = nanoseconds
    s = str(v).strip()
    if not s:
        raise ConfigError("invalid duration %r" % v)
    sign = 1.0
    if s[0] in "+-":
        if s[0] == "-":
            sign = -1.0
        s = s[1:]
    if s == "0":
        return 0.0
    total = 0.0
    pos = 0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise ConfigError("invalid duration %r" % v)
        total += float(m.group(1)) * _UNITS[m.group(2)]
        pos = m.end()
    if pos == 0:
        raise ConfigError("invalid duration %r" % v)
    return sign * total


def _tpl_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


_FILE_CACHE = {}
_FILE_CACHE_LOCK = threading.Lock()


def read_file_snapshot(path):
    """Read a file once per loaded configuration (stable snapshot)."""
    key = os.path.abspath(path)
    with _FILE_CACHE_LOCK:
        if key in _FILE_CACHE:
            return _FILE_CACHE[key]
    with open(path, "rb") as fh:
        data = fh.read()
    with _FILE_CACHE_LOCK:
        return _FILE_CACHE.setdefault(key, data)


def clear_file_cache():
    with _FILE_CACHE_LOCK:
        _FILE_CACHE.clear()


def env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "t", "y")


def _load_binary(spec, field, source, key, base_dir):
    bbf = spec.get("body_from_binary_file")
    if bbf in (None, ""):
        return None
    if not isinstance(bbf, str):
        raise ConfigError("%s: %s: %s.body_from_binary_file must be a string" % (source, key, field))
    try:
        return read_file_snapshot(os.path.join(base_dir, bbf))
    except OSError as e:
        raise ConfigError("%s: %s: cannot read body_from_binary_file %r: %s" % (source, key, bbf, e))


class Behavior:
    def __init__(self, raw, source, base_dir="."):
        if not isinstance(raw, dict):
            raise ConfigError("%s: mock must be a mapping" % source)
        key = raw.get("key")
        if key is None:
            raise ConfigError("%s: key is required" % source)
        if not isinstance(key, str) or key == "":
            raise ConfigError("%s: key must be a non-empty string" % source)
        self.key = key
        self.source = source
        kind = raw.get("kind")
        self.kind = "Behavior" if kind in (None, "") else str(kind)
        values = raw.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise ConfigError("%s: %s: values must be a mapping" % (source, key))
        self.values = values
        expect = raw.get("expect") or {}
        if not isinstance(expect, dict):
            raise ConfigError("%s: %s: expect must be a mapping" % (source, key))
        cond = expect.get("condition")
        self.condition = "" if cond is None else _tpl_str(cond)
        http = expect.get("http")
        self.method = None
        self.path = None
        self.path_re = None
        self.param_names = []
        if http is not None:
            if not isinstance(http, dict):
                raise ConfigError("%s: %s: expect.http must be a mapping" % (source, key))
            method = http.get("method")
            self.method = str(method).upper() if method else None
            path = http.get("path")
            if path is not None:
                self.path = str(path)
                self.path_re, self.param_names = compile_path(self.path)
        self.kafka_topic = None
        kafka = expect.get("kafka")
        if kafka is not None:
            if not isinstance(kafka, dict):
                raise ConfigError("%s: %s: expect.kafka must be a mapping" % (source, key))
            topic = _tpl_str(kafka.get("topic"))
            if topic == "":
                raise ConfigError("%s: %s: expect.kafka.topic is required" % (source, key))
            self.kafka_topic = topic
        self.amqp = None
        amqp = expect.get("amqp")
        if amqp is not None:
            if not isinstance(amqp, dict):
                raise ConfigError("%s: %s: expect.amqp must be a mapping" % (source, key))
            ex = _tpl_str(amqp.get("exchange"))
            rk = _tpl_str(amqp.get("routing_key"))
            q = _tpl_str(amqp.get("queue"))
            if rk == "":
                raise ConfigError("%s: %s: expect.amqp.routing_key is required" % (source, key))
            self.amqp = {"exchange": ex, "routing_key": rk, "queue": q or rk}
        self.grpc = None
        grpc = expect.get("grpc")
        if grpc is not None:
            if not isinstance(grpc, dict):
                raise ConfigError("%s: %s: expect.grpc must be a mapping" % (source, key))
            svc = _tpl_str(grpc.get("service")).strip()
            meth = _tpl_str(grpc.get("method")).strip()
            if svc == "":
                raise ConfigError("%s: %s: expect.grpc.service is required" % (source, key))
            if meth == "":
                raise ConfigError("%s: %s: expect.grpc.method is required" % (source, key))
            self.grpc = {"service": svc.lstrip("."), "method": meth}
        self.actions = []
        replies = 0
        actions = raw.get("actions") or []
        if not isinstance(actions, list):
            raise ConfigError("%s: %s: actions must be a list" % (source, key))
        ordered = []
        for a in actions:
            if not isinstance(a, dict):
                raise ConfigError("%s: %s: invalid action" % (source, key))
            order = a.get("order", 0)
            if order is None:
                order = 0
            if isinstance(order, bool) or not isinstance(order, (int, float)):
                try:
                    order = int(str(order).strip())
                except ValueError:
                    raise ConfigError("%s: %s: invalid action order %r" % (source, key, order))
            start = len(self.actions)
            for name, spec in a.items():
                if name == "order":
                    continue
                if name == "reply_http":
                    replies += 1
                    if replies > 1:
                        raise ConfigError("%s: %s: more than one reply_http action" % (source, key))
                    self.actions.append(("reply_http", parse_reply(spec, source, key, base_dir)))
                elif name == "sleep":
                    if not isinstance(spec, dict) or "duration" not in spec:
                        raise ConfigError("%s: %s: sleep requires duration" % (source, key))
                    self.actions.append(("sleep", parse_duration(spec["duration"])))
                elif name == "redis":
                    if spec is None:
                        spec = []
                    elif isinstance(spec, str):
                        spec = [spec]
                    if not isinstance(spec, list):
                        raise ConfigError("%s: %s: redis must be a list of strings" % (source, key))
                    self.actions.append(("redis", [_tpl_str(x) for x in spec]))
                elif name == "send_http":
                    self.actions.append(("send_http", parse_send_http(spec, source, key, base_dir)))
                elif name == "publish_kafka":
                    self.actions.append(("publish_kafka", parse_publish(
                        spec, name, ("topic",), source, key, base_dir)))
                elif name == "reply_grpc":
                    self.actions.append(("reply_grpc", parse_reply_grpc(spec, source, key, base_dir)))
                elif name == "publish_amqp":
                    self.actions.append(("publish_amqp", parse_publish(
                        spec, name, ("exchange", "routing_key"), source, key, base_dir)))
                else:
                    log.warn("unsupported action ignored", key=key, action=name)
            for act in self.actions[start:]:
                ordered.append((order, len(ordered), act))
        ordered.sort(key=lambda t: (t[0], t[1]))
        self.actions = [act for _, _, act in ordered]

    def is_http(self):
        return self.method is not None or self.path is not None

    def uses_grpc(self):
        return self.grpc is not None or any(k == "reply_grpc" for k, _ in self.actions)


def parse_reply_grpc(spec, source, key, base_dir="."):
    if not isinstance(spec, dict):
        raise ConfigError("%s: %s: reply_grpc must be a mapping" % (source, key))
    headers = spec.get("headers") or {}
    if not isinstance(headers, dict):
        raise ConfigError("%s: %s: reply_grpc.headers must be a mapping" % (source, key))
    payload = spec.get("payload")
    payload = "" if payload is None else _tpl_str(payload)
    pff = spec.get("payload_from_file")
    if payload == "" and pff not in (None, ""):
        if not isinstance(pff, str):
            raise ConfigError("%s: %s: reply_grpc.payload_from_file must be a string" % (source, key))
        try:
            payload = read_file_snapshot(os.path.join(base_dir, pff)).decode("utf-8", "replace")
        except OSError as e:
            raise ConfigError("%s: %s: cannot read payload_from_file %r: %s" % (source, key, pff, e))
    elif payload == "" and "payload" not in spec:
        raise ConfigError("%s: %s: reply_grpc.payload is required" % (source, key))
    return {"payload": payload,
            "headers": [(str(k), _tpl_str(v)) for k, v in headers.items()]}


def parse_reply(spec, source, key, base_dir="."):
    if not isinstance(spec, dict):
        raise ConfigError("%s: %s: reply_http must be a mapping" % (source, key))
    sc = spec.get("status_code")
    if sc is None or isinstance(sc, bool):
        raise ConfigError("%s: %s: reply_http.status_code is required" % (source, key))
    try:
        sc = int(sc)
    except (TypeError, ValueError):
        raise ConfigError("%s: %s: invalid status_code %r" % (source, key, sc))
    if sc < 100 or sc > 999:
        raise ConfigError("%s: %s: invalid status_code %r" % (source, key, sc))
    headers = spec.get("headers") or {}
    if not isinstance(headers, dict):
        raise ConfigError("%s: %s: reply_http.headers must be a mapping" % (source, key))
    body = _tpl_str(spec.get("body"))
    bff = spec.get("body_from_file")
    if body == "" and bff not in (None, ""):
        if not isinstance(bff, str):
            raise ConfigError("%s: %s: reply_http.body_from_file must be a string" % (source, key))
        fpath = os.path.join(base_dir, bff)
        try:
            # Snapshot the file content at load time.
            body = read_file_snapshot(fpath).decode("utf-8", "replace")
        except OSError as e:
            raise ConfigError("%s: %s: cannot read body_from_file %r: %s" % (source, key, bff, e))
    binary = None
    if body == "":
        binary = _load_binary(spec, "reply_http", source, key, base_dir)
    bname = spec.get("binary_file_name")
    return {
        "status_code": sc,
        "headers": [(str(k), _tpl_str(v)) for k, v in headers.items()],
        "body": body,
        "binary": binary,
        "binary_file_name": None if bname in (None, "") else _tpl_str(bname),
    }


def parse_publish(spec, action, required, source, key, base_dir="."):
    if not isinstance(spec, dict):
        raise ConfigError("%s: %s: %s must be a mapping" % (source, key, action))
    out = {}
    for f in required:
        v = _tpl_str(spec.get(f))
        if v == "":
            raise ConfigError("%s: %s: %s.%s is required" % (source, key, action, f))
        out[f] = v
    payload = spec.get("payload")
    payload = None if payload is None else _tpl_str(payload)
    pff = spec.get("payload_from_file")
    if (payload is None or payload == "") and pff not in (None, ""):
        if not isinstance(pff, str):
            raise ConfigError("%s: %s: %s.payload_from_file must be a string" % (source, key, action))
        try:
            payload = read_file_snapshot(os.path.join(base_dir, pff)).decode("utf-8", "replace")
        except OSError as e:
            raise ConfigError("%s: %s: cannot read payload_from_file %r: %s" % (source, key, pff, e))
    elif payload is None or payload == "":
        raise ConfigError("%s: %s: %s.payload is required" % (source, key, action))
    out["payload"] = payload
    return out


def parse_send_http(spec, source, key, base_dir="."):
    if not isinstance(spec, dict):
        raise ConfigError("%s: %s: send_http must be a mapping" % (source, key))
    url = spec.get("url")
    if url in (None, ""):
        raise ConfigError("%s: %s: send_http.url is required" % (source, key))
    method = spec.get("method")
    if method in (None, ""):
        raise ConfigError("%s: %s: send_http.method is required" % (source, key))
    headers = spec.get("headers") or {}
    if not isinstance(headers, dict):
        raise ConfigError("%s: %s: send_http.headers must be a mapping" % (source, key))
    body = _tpl_str(spec.get("body"))
    bff = spec.get("body_from_file")
    if body == "" and bff not in (None, ""):
        if not isinstance(bff, str):
            raise ConfigError("%s: %s: send_http.body_from_file must be a string" % (source, key))
        fpath = os.path.join(base_dir, bff)
        try:
            body = read_file_snapshot(fpath).decode("utf-8", "replace")
        except OSError as e:
            raise ConfigError("%s: %s: cannot read body_from_file %r: %s" % (source, key, bff, e))
    binary = None
    bname = None
    if body == "":
        binary = _load_binary(spec, "send_http", source, key, base_dir)
        if binary is not None:
            bname = spec.get("binary_file_name")
            bname = (os.path.basename(spec["body_from_binary_file"]) if bname in (None, "")
                     else _tpl_str(bname))
    return {
        "url": _tpl_str(url),
        "method": str(method).upper(),
        "headers": [(str(k), _tpl_str(v)) for k, v in headers.items()],
        "body": body,
        "binary": binary,
        "binary_file_name": bname,
    }


def do_send_http(spec, ctx, key):
    url = safe_render(spec["url"], ctx, "send_http.url", key).strip()
    headers = []
    for k, v in spec["headers"]:
        val = safe_render(v, ctx, "send_http.header " + k, key)
        headers.append((k, val.replace("\r", " ").replace("\n", " ")))
    method = spec["method"]
    if spec.get("binary") is not None:
        if method == "POST":
            part_ct = "application/octet-stream"
            rest = []
            for k, v in headers:
                if k.lower() == "content-type" and not v.lower().startswith("multipart/"):
                    part_ct = v
                elif k.lower() != "content-type":
                    rest.append((k, v))
            boundary = "hmock-" + os.urandom(12).hex()
            fname = spec["binary_file_name"].replace('"', "%22").replace("\r", "").replace("\n", "")
            body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                     "Content-Type: %s\r\n\r\n" % (boundary, fname, part_ct)).encode("utf-8")
                    + spec["binary"] + ("\r\n--%s--\r\n" % boundary).encode("ascii"))
            headers = rest + [("Content-Type", "multipart/form-data; boundary=" + boundary)]
        else:
            body = spec["binary"]
    else:
        body = safe_render(spec["body"], ctx, "send_http.body", key).encode("utf-8")
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("invalid url %r" % url)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port, timeout=10)
        try:
            target = (u.path or "/") + ("?" + u.query if u.query else "")
            conn.putrequest(method, target)
            for k, v in headers:
                if k.lower() == "content-length":
                    continue
                conn.putheader(k, v)
            if body or method in ("POST", "PUT", "PATCH"):
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body if body else None)
            resp = conn.getresponse()
            resp.read()
            log.info("send_http done", key=key, url=url, method=method, status=resp.status)
        finally:
            conn.close()
    except Exception as e:
        log.error("send_http failed", key=key, url=url, method=method, error=str(e))


def compile_path(path):
    names = []
    parts = []
    for seg in re.split(r"(/)", path):
        if seg == "/":
            parts.append("/")
        elif seg.startswith(":") and len(seg) > 1:
            names.append(seg[1:])
            parts.append("(?P<p%d>[^/]+)" % (len(names) - 1))
        elif seg == "*":
            names.append("*")
            parts.append("(?P<p%d>.*)" % (len(names) - 1))
        else:
            parts.append(re.escape(seg))
    return re.compile("^" + "".join(parts) + "$"), names


def load_mocks(directory):
    return build_behaviors(load_raws(directory), directory)


def load_raws(directory):
    raws = []
    if not os.path.isdir(directory):
        log.warn("templates directory not found", dir=directory)
        return []
    files = []
    for root, dirs, fnames in os.walk(directory, followlinks=True):
        dirs.sort()
        for fn in sorted(fnames):
            if fn.lower().endswith((".yaml", ".yml")):
                files.append(os.path.join(root, fn))
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                docs = list(yaml.load_all(fh, Loader=_Loader))
        except (OSError, yaml.YAMLError, UnicodeDecodeError) as e:
            raise ConfigError("%s: cannot load: %s" % (path, e))
        for doc in docs:
            if doc is None:
                continue
            items = doc if isinstance(doc, list) else [doc]
            for item in items:
                raws.append((item, path))
    return raws


KINDS = ("Behavior", "Template", "AbstractBehavior")
FORBIDDEN = {
    "Behavior": ("template",),
    "AbstractBehavior": ("template", "extend"),
    "Template": ("expect", "actions", "values", "extend"),
}


def _validate_raw(raw, src):
    if not isinstance(raw, dict):
        raise ConfigError("%s: mock must be a mapping" % src)
    key = raw.get("key")
    if key is None:
        raise ConfigError("%s: key is required" % src)
    if not isinstance(key, str) or key == "":
        raise ConfigError("%s: key must be a non-empty string" % src)
    kind = raw.get("kind")
    if kind in (None, ""):
        kind = "Behavior"
    if kind not in KINDS:
        raise ConfigError("%s: %s: invalid kind %r" % (src, key, kind))
    for f in FORBIDDEN[kind]:
        if f in raw:
            raise ConfigError("%s: %s: field %r not allowed for kind %s" % (src, key, f, kind))
    if kind == "Template":
        t = raw.get("template")
        if t is not None and not isinstance(t, str):
            raise ConfigError("%s: %s: template must be a string" % (src, key))
    else:
        ext = raw.get("extend")
        if ext is not None and not isinstance(ext, str):
            raise ConfigError("%s: %s: extend must be a string" % (src, key))
    out = dict(raw)
    out["kind"] = kind
    return out


def _is_zero(v):
    return v is None or v == "" or v == {} or v == [] or v is False or v == 0


def _merge_expect(parent, child):
    if not isinstance(parent, dict) or not isinstance(child, dict):
        return child if not _is_zero(child) else parent
    out = dict(parent)
    for k, v in child.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge_expect(out[k], v)
        elif not _is_zero(v):
            out[k] = v
        elif k not in out:
            out[k] = v
    return out


def _merge(parent, child):
    out = dict(parent)
    for k, v in child.items():
        if k in ("values", "actions", "expect", "extend"):
            continue
        if not _is_zero(v):
            out[k] = v
    pv = parent.get("values") if isinstance(parent.get("values"), dict) else {}
    cv = child.get("values")
    if isinstance(cv, dict):
        vals = dict(pv)
        vals.update(cv)
        out["values"] = vals
    elif cv is not None:
        out["values"] = cv  # invalid; let Behavior validation report it
    else:
        out["values"] = dict(pv)
    pa = parent.get("actions") or []
    ca = child.get("actions") or []
    if isinstance(pa, list) and isinstance(ca, list):
        out["actions"] = list(pa) + list(ca)
    else:
        out["actions"] = ca if child.get("actions") is not None else pa
    if "expect" in child or "expect" in parent:
        pe = parent.get("expect") or {}
        ce = child.get("expect") or {}
        out["expect"] = _merge_expect(pe, ce)
    out.pop("extend", None)
    return out


def dedupe_raws(raws):
    """Apply the duplicate-key rule (last loaded wins) to raw definitions."""
    out = {}
    for raw, _src in raws:
        if isinstance(raw, dict) and isinstance(raw.get("key"), str):
            out.pop(raw["key"], None)
            out[raw["key"]] = raw
    return list(out.values())


def build_behaviors(raws, directory=".", apply=True, quiet=False):
    defs = []
    index = {}
    for raw, src in raws:
        d = _validate_raw(raw, src)
        key = d["key"]
        if key in index and not quiet:
            log.warn("duplicate mock key, overriding previous definition",
                     key=key, previous=index[key][1], file=src)
            defs = [x for x in defs if x[0]["key"] != key]
        index[key] = (d, src)
        defs.append((d, src))

    templates = {}
    resolved = {}

    def resolve(key, stack):
        if key in resolved:
            return resolved[key]
        d, src = index[key]
        ext = d.get("extend")
        if d["kind"] != "Template" and ext not in (None, ""):
            parent = index.get(ext)
            if parent is None or parent[0]["kind"] == "Template":
                log.warn("parent behavior not found, extension skipped", key=key, extend=ext)
                d = dict(d)
                d.pop("extend", None)
            elif ext in stack:
                raise ConfigError("%s: %s: cyclic extend via %r" % (src, key, ext))
            else:
                pd = resolve(ext, stack | {key})
                child = dict(d)
                child.pop("kind", None)  # child kind is always set; keep it explicitly
                merged = _merge(pd, child)
                merged["kind"] = d["kind"]
                merged["key"] = key
                d = merged
        resolved[key] = d
        return d

    behaviors = []
    for d, src in defs:
        key = d["key"]
        if d["kind"] == "Template":
            templates[key] = _tpl_str(d.get("template"))
            continue
        full = resolve(key, frozenset())
        b = Behavior(full, src, directory)
        if b.kind == "Behavior":
            behaviors.append(b)
    if apply:
        set_named_templates(templates)
        log.info("mocks loaded", count=len(behaviors), dir=directory)
    return behaviors


# ---------------------------------------------------------------------------
# HTTP serving
# ---------------------------------------------------------------------------

def render_condition(cond, ctx):
    if cond is None or cond == "":
        return True
    try:
        return render(cond, ctx) == "true"
    except TemplateError as e:
        log.debug("condition render failed", error=str(e))
        return False
    except Exception as e:  # defensive: never crash a request on a template
        log.debug("condition render failed", error=repr(e))
        return False


def safe_render(src, ctx, what, key):
    try:
        return render(src, ctx)
    except Exception as e:
        log.error("template render failed", key=key, field=what, error=str(e))
        return ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""

    def version_string(self):
        return self.server_version
    behaviors = []
    cors_enabled = False

    def log_message(self, format, *args):  # silence default stderr logging
        pass

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.handle_any
        raise AttributeError(name)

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
                        tl = self.rfile.readline()
                        if not tl or tl in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(chunks)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        return self.rfile.read(n) if n > 0 else b""

    def handle_any(self):
        raw_body = self._read_body()
        body = raw_body.decode("utf-8", "replace")
        target = self.path
        if "://" in target and not target.startswith("/"):
            u = urllib.parse.urlsplit(target)
            target = u.path + ("?" + u.query if u.query else "")
        path, _, query = target.partition("?")
        query = query.split("#", 1)[0]
        path = path.split("#", 1)[0]
        hdr = Header()
        for k, v in self.headers.items():
            hdr.add(k, v)
        method = self.command.upper()
        match_path = urllib.parse.unquote(path)

        status, resp_headers, resp_body = None, [], b""
        for b in self.behaviors:
            if b.method is None or b.path_re is None:
                continue
            if b.method != method:
                continue
            m = b.path_re.match(match_path) or b.path_re.match(path)
            if not m:
                continue
            params = {name: m.group("p%d" % i) for i, name in enumerate(b.param_names)}
            ctx = Context(
                HTTPHeader=hdr,
                HTTPBody=body,
                HTTPPath=target,
                HTTPQueryString=query,
                HTTPPathParams=params,
                Values=b.values,
            )
            if not render_condition(b.condition, ctx):
                continue
            log.debug("behavior matched", key=b.key)
            status, resp_headers, resp_body = self.run_actions(b, ctx)
            break
        else:
            if method == "OPTIONS" and self.cors_enabled:
                status, resp_headers, resp_body = 200, [], b""
            else:
                status = 404
                resp_headers = [("Content-Type", "text/plain; charset=utf-8")]
                resp_body = b"not found"
        if status is None:
            status = 200
            resp_headers = [("Content-Type", "application/json")]
            resp_body = b""
        self.send_reply(status, resp_headers, resp_body)
        self.log_pair(method, target, hdr, body, status, resp_headers, resp_body)

    def run_actions(self, b, ctx):
        return execute_actions(b, ctx)

    def send_reply(self, status, headers, body):
        if self.cors_enabled:
            present = {k.lower() for k, _ in headers}
            headers = list(headers) + [(k, v) for k, v in CORS_HEADERS if k.lower() not in present]
        try:
            self.send_response(status)
            for k, v in headers:
                self.send_header(k, v)
            no_body = status in (204, 304) or 100 <= status < 200
            if not no_body:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not no_body and self.command != "HEAD":
                self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_pair(self, method, target, hdr, body, status, headers, resp_body):
        req_lines = ["%s %s %s" % (method, target, self.request_version)]
        for k in sorted(hdr):
            for v in hdr[k]:
                req_lines.append("%s: %s" % (k, v))
        req = "\r\n".join(req_lines) + "\r\n\r\n" + body
        res_lines = ["HTTP/1.1 %d %s" % (status, self.responses.get(status, ("",))[0])]
        for k, v in headers:
            res_lines.append("%s: %s" % (k, v))
        res_lines.append("Content-Length: %d" % len(resp_body))
        res = "\r\n".join(res_lines) + "\r\n\r\n" + resp_body.decode("utf-8", "replace")
        log.info("http request", http_path=target, http_method=method,
                 http_host=self.headers.get("Host", ""), http_req=req, http_res=res)


# ---------------------------------------------------------------------------
# Actions and messaging (Kafka / AMQP)
# ---------------------------------------------------------------------------

KAFKA = None   # kafkasvc.KafkaService when enabled
AMQP = None    # amqpclient.AMQPService when enabled
MESSAGE_BEHAVIORS = []


def do_publish_kafka(spec, ctx, key):
    topic = safe_render(spec["topic"], ctx, "publish_kafka.topic", key)
    payload = safe_render(spec["payload"], ctx, "publish_kafka.payload", key)
    if KAFKA is None:
        log.debug("kafka disabled, publish skipped", key=key, topic=topic)
        return
    try:
        KAFKA.publish(topic, payload)
        log.info("publish_kafka done", key=key, topic=topic)
    except Exception as e:
        log.error("publish_kafka failed", key=key, topic=topic, error=str(e))


def do_publish_amqp(spec, ctx, key):
    ex = safe_render(spec["exchange"], ctx, "publish_amqp.exchange", key)
    rk = safe_render(spec["routing_key"], ctx, "publish_amqp.routing_key", key)
    payload = safe_render(spec["payload"], ctx, "publish_amqp.payload", key)
    if AMQP is None:
        log.debug("amqp disabled, publish skipped", key=key, exchange=ex, routing_key=rk)
        return
    try:
        AMQP.publish(ex, rk, payload)
        log.info("publish_amqp done", key=key, exchange=ex, routing_key=rk)
    except Exception as e:
        log.error("publish_amqp failed", key=key, exchange=ex, routing_key=rk, error=str(e))


def set_message_behaviors(behaviors):
    """Called whenever the active behavior set changes."""
    global MESSAGE_BEHAVIORS
    set_grpc_behaviors(behaviors)
    MESSAGE_BEHAVIORS = [b for b in behaviors if b.kafka_topic is not None or b.amqp is not None]
    if KAFKA is not None:
        KAFKA.set_topics([b.kafka_topic for b in MESSAGE_BEHAVIORS if b.kafka_topic is not None])
    if AMQP is not None:
        AMQP.set_targets([(b.amqp["exchange"], b.amqp["routing_key"], b.amqp["queue"])
                          for b in MESSAGE_BEHAVIORS if b.amqp is not None])


def handle_kafka_message(topic, payload):
    for b in list(MESSAGE_BEHAVIORS):
        if b.kafka_topic != topic:
            continue
        ctx = Context(KafkaTopic=topic, KafkaPayload=payload, Values=b.values)
        if not render_condition(b.condition, ctx):
            continue
        log.info("kafka behavior matched", key=b.key, topic=topic)
        execute_actions(b, ctx)


def handle_amqp_message(exchange, routing_key, queue, payload):
    from amqpclient import topic_match
    for b in list(MESSAGE_BEHAVIORS):
        a = b.amqp
        if a is None or a["queue"] != queue:
            continue
        if a["exchange"] and a["exchange"] != exchange:
            continue
        if not topic_match(a["routing_key"], routing_key):
            continue
        ctx = Context(AMQPExchange=exchange, AMQPRoutingKey=routing_key, AMQPQueue=queue,
                      AMQPPayload=payload, Values=b.values)
        if not render_condition(b.condition, ctx):
            continue
        log.info("amqp behavior matched", key=b.key, exchange=exchange, routing_key=routing_key)
        execute_actions(b, ctx)


def start_messaging():
    global KAFKA, AMQP
    import kafkasvc
    kcfg = kafkasvc.resolve_kafka_config()
    if kcfg["enabled"]:
        KAFKA = kafkasvc.KafkaService(kcfg, log, handle_kafka_message)
        log.info("kafka enabled", client_id=kcfg["client_id"])
    if env_bool("HM_AMQP_ENABLED", False):
        import amqpclient
        url = os.environ.get("HM_AMQP_URL") or "amqp://guest:guest@rabbitmq:5672"
        AMQP = amqpclient.AMQPService(url, log, handle_amqp_message)
        log.info("amqp enabled")


def execute_actions(b, ctx, grpc_out=None):
    status, headers, body = None, [], b""
    for kind, spec in b.actions:
        if kind == "reply_grpc":
            if grpc_out is not None:
                grpc_out["payload"] = safe_render(spec["payload"], ctx, "reply_grpc.payload", b.key)
                hs = []
                for k, v in spec["headers"]:
                    val = safe_render(v, ctx, "reply_grpc.header " + k, b.key)
                    hs.append((k, val.replace("\r", " ").replace("\n", " ")))
                grpc_out["headers"] = hs
            continue
        if kind == "sleep":
            if spec > 0:
                time.sleep(spec)
        elif kind == "redis":
            for i, item in enumerate(spec):
                safe_render(item, ctx, "redis[%d]" % i, b.key)
        elif kind == "send_http":
            do_send_http(spec, ctx, b.key)
        elif kind == "publish_kafka":
            do_publish_kafka(spec, ctx, b.key)
        elif kind == "publish_amqp":
            do_publish_amqp(spec, ctx, b.key)
        elif kind == "reply_http":
            status = spec["status_code"]
            if spec.get("binary") is not None:
                body = spec["binary"]
            else:
                body = safe_render(spec["body"], ctx, "body", b.key).encode("utf-8")
            headers = []
            has_ct = False
            for k, v in spec["headers"]:
                if k.lower() == "content-length":
                    continue
                if k.lower() == "content-type":
                    has_ct = True
                val = safe_render(v, ctx, "header " + k, b.key)
                val = val.replace("\r", " ").replace("\n", " ")
                headers.append((k, val))
            if not has_ct:
                headers.insert(0, ("Content-Type", "application/json"))
            if spec.get("binary") is not None and spec.get("binary_file_name"):
                fname = spec["binary_file_name"].replace('"', "%22")
                fname = fname.replace("\r", " ").replace("\n", " ")
                headers = [(k, v) for k, v in headers if k.lower() != "content-disposition"]
                headers.append(("Content-Disposition", 'inline; filename="%s"' % fname))
    return status, headers, body


# ---------------------------------------------------------------------------
# gRPC
# ---------------------------------------------------------------------------

GRPC_ENABLED = False
GRPC_POOL = None          # protodesc.DescriptorPool once loaded
GRPC_BEHAVIORS = []
_GRPC_LOCK = threading.Lock()


def grpc_descriptor_paths(tdir):
    raw = os.environ.get("HM_GRPC_DESCRIPTOR_SET_PATHS", "") or ""
    paths = [p.strip() for p in raw.split(",") if p.strip()]
    return [p if os.path.isabs(p) else os.path.join(tdir, p) for p in paths]


def load_grpc_pool(tdir):
    """Load descriptor sets; raise ConfigError when missing/unreadable/invalid."""
    import protodesc
    paths = grpc_descriptor_paths(tdir)
    if not paths:
        raise ConfigError("HM_GRPC_DESCRIPTOR_SET_PATHS is required for gRPC behaviors")
    try:
        return protodesc.load_pool(paths)
    except OSError as e:
        raise ConfigError("cannot read descriptor set: %s" % e)
    except protodesc.ProtoError as e:
        raise ConfigError("invalid descriptor set: %s" % e)


def set_grpc_behaviors(behaviors):
    global GRPC_BEHAVIORS, GRPC_POOL
    GRPC_BEHAVIORS = [b for b in behaviors if b.grpc is not None]
    if GRPC_ENABLED and GRPC_POOL is None and any(b.uses_grpc() for b in behaviors):
        with _GRPC_LOCK:
            if GRPC_POOL is None:
                try:
                    GRPC_POOL = load_grpc_pool(os.environ.get("HM_TEMPLATES_DIR", "./templates"))
                except ConfigError as e:
                    log.error("cannot load gRPC descriptors", error=str(e))


def _grpc_error(code, msg):
    return ([(":status", "200"), ("content-type", "application/grpc")], b"",
            [("grpc-status", str(code)), ("grpc-message", urllib.parse.quote(msg, safe=" "))])


def handle_grpc(req_headers, body):
    import protodesc
    import struct
    path = ""
    hdr = Header()
    for k, v in req_headers:
        if k == ":path":
            path = v
        elif not k.startswith(":"):
            hdr.add(k, v)
    path = path.split("?", 1)[0]
    parts = path.lstrip("/").split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return _grpc_error(12, "malformed method path %s" % path)
    service, method = parts
    pool = GRPC_POOL
    md = pool.method(service, method) if pool is not None else None
    candidates = [b for b in list(GRPC_BEHAVIORS)
                  if b.grpc["service"] == service and b.grpc["method"] == method]
    if not candidates:
        log.info("grpc request unmatched", grpc_service=service, grpc_method=method)
        return _grpc_error(12, "no behavior for %s/%s" % (service, method))
    if md is None:
        log.error("grpc method not found in descriptors", grpc_service=service, grpc_method=method)
        return _grpc_error(12, "unknown method %s/%s" % (service, method))
    # Unframe the (single) request message
    if len(body) >= 5:
        flag = body[0]
        ln = struct.unpack(">I", body[1:5])[0]
        if flag != 0:
            return _grpc_error(12, "compressed messages are not supported")
        msg = body[5:5 + ln]
    else:
        msg = b""
    try:
        payload = protodesc.binary_to_json(md.input, msg)
    except protodesc.ProtoError as e:
        return _grpc_error(13, "cannot decode request: %s" % e)
    for b in candidates:
        ctx = Context(GRPCService=service, GRPCMethod=method, GRPCPayload=payload,
                      GRPCHeader=hdr, Values=b.values)
        if not render_condition(b.condition, ctx):
            continue
        log.info("grpc behavior matched", key=b.key, grpc_service=service, grpc_method=method)
        out = {}
        execute_actions(b, ctx, grpc_out=out)
        try:
            resp = protodesc.json_to_binary(md.output, out.get("payload", "{}"))
        except protodesc.ProtoError as e:
            log.error("grpc reply encoding failed", key=b.key, error=str(e))
            return _grpc_error(13, "cannot encode response: %s" % e)
        headers = [(":status", "200"), ("content-type", "application/grpc")]
        for k, v in out.get("headers", []):
            lk = k.lower()
            if lk in ("content-type", "grpc-status", "grpc-message", "content-length") or lk.startswith(":"):
                continue
            headers.append((lk, v))
        framed = b"\x00" + struct.pack(">I", len(resp)) + resp
        return headers, framed, [("grpc-status", "0"), ("grpc-message", "OK")]
    log.info("grpc request unmatched", grpc_service=service, grpc_method=method)
    return _grpc_error(12, "no behavior for %s/%s" % (service, method))


CORS_HEADERS = [
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "*"),
    ("Access-Control-Allow-Headers", "*"),
    ("Access-Control-Allow-Credentials", "true"),
]


def dir_signature(directory):
    """Cheap fingerprint of every file under the templates directory."""
    sig = []
    if not os.path.isdir(directory):
        return None
    for root, dirs, fnames in os.walk(directory, followlinks=True):
        dirs.sort()
        for fn in sorted(fnames):
            p = os.path.join(root, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            sig.append((p, st.st_mtime_ns, st.st_size, st.st_ino))
    return sig


def start_hot_reload(manager, directory, interval=0.3, initial_signature=None):
    def loop():
        last = initial_signature if initial_signature is not None else dir_signature(directory)
        while True:
            time.sleep(interval)
            try:
                cur = dir_signature(directory)
                if cur == last:
                    continue
                time.sleep(0.05)  # let writers finish
                cur = dir_signature(directory)
                try:
                    raws = load_raws(directory)
                    with _FILE_CACHE_LOCK:
                        saved = dict(_FILE_CACHE)
                    clear_file_cache()
                    try:
                        build_behaviors(raws, directory, apply=False, quiet=True)
                    except ConfigError:
                        with _FILE_CACHE_LOCK:
                            _FILE_CACHE.clear()
                            _FILE_CACHE.update(saved)
                        raise
                except ConfigError as e:
                    log.error("hot reload: invalid mock definitions, keeping previous", error=str(e))
                    last = cur
                    continue
                manager.set_fs_raws(raws)
                last = cur
                log.info("hot reload: templates directory reloaded", dir=directory)
            except Exception as e:  # pragma: no cover
                log.error("hot reload failed", error=repr(e))

    threading.Thread(target=loop, daemon=True, name="hmock-hot-reload").start()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "omctl":
        import omctl
        return omctl.main(sys.argv[2:])
    tdir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    port_s = os.environ.get("HM_HTTP_PORT", "9999")
    try:
        port = int(port_s)
    except ValueError:
        log.error("invalid HM_HTTP_PORT", value=port_s)
        return 1
    hot_reload = env_bool("HM_TEMPLATES_DIR_HOT_RELOAD", True)
    initial_sig = dir_signature(tdir) if hot_reload else None
    try:
        fs_raws = load_raws(tdir)
        initial = build_behaviors(fs_raws, tdir, apply=False, quiet=True)
    except ConfigError as e:
        log.error("invalid mock definitions", error=str(e))
        return 1
    global GRPC_ENABLED, GRPC_POOL
    GRPC_ENABLED = env_bool("HM_GRPC_ENABLED", False)
    grpc_srv = None
    if GRPC_ENABLED:
        if any(b.uses_grpc() for b in initial) or grpc_descriptor_paths(tdir):
            try:
                GRPC_POOL = load_grpc_pool(tdir)
            except ConfigError as e:
                if any(b.uses_grpc() for b in initial):
                    log.error("gRPC startup failed", error=str(e))
                    return 1
                log.warn("gRPC descriptors not loaded", error=str(e))
        ghost = os.environ.get("HM_GRPC_HOST", "0.0.0.0") or "0.0.0.0"
        gport_s = os.environ.get("HM_GRPC_PORT", "50051") or "50051"
        try:
            import h2server
            grpc_srv = h2server.H2Server(ghost, int(gport_s), handle_grpc, log)
        except (OSError, ValueError) as e:
            log.error("cannot listen (grpc)", host=ghost, port=gport_s, error=str(e))
            return 1
    import redisstore
    redisstore.get_client()
    log.info("redis backend ready", type=os.environ.get("HM_REDIS_TYPE", "memory"))
    start_messaging()
    import admin
    manager = admin.MockManager(sys.modules[__name__], fs_raws, tdir, Handler)
    manager.reload(force=True)
    manager.start_background_reload()
    Handler.cors_enabled = env_bool("HM_CORS_ENABLED", False)
    if hot_reload:
        start_hot_reload(manager, tdir, initial_signature=initial_sig if initial_sig is not None else [])
    admin_srv = None
    if admin.env_bool("HM_ADMIN_HTTP_ENABLED", True):
        ahost = os.environ.get("HM_ADMIN_HTTP_HOST", "0.0.0.0")
        aport_s = os.environ.get("HM_ADMIN_HTTP_PORT", "9998")
        try:
            aport = int(aport_s)
        except ValueError:
            log.error("invalid HM_ADMIN_HTTP_PORT", value=aport_s)
            aport = None
        try:
            if aport is None:
                raise OSError("invalid admin port")
            admin_srv = admin.start_admin_server(ahost, aport, manager)
            log.info("admin server listening", host=ahost, port=aport)
        except OSError as e:
            log.error("cannot listen (admin)", host=ahost, port=aport, error=str(e))
    try:
        srv = Server((host, port), Handler)
    except OSError as e:
        log.error("cannot listen", host=host, port=port, error=str(e))
        return 1
    log.info("http server listening", host=host, port=port)
    if grpc_srv is not None:
        grpc_srv.serve_background()
        log.info("grpc server listening", host=ghost, port=gport_s)
    try:
        import signal
        signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    except (ValueError, OSError):
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if admin_srv is not None:
            admin_srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
