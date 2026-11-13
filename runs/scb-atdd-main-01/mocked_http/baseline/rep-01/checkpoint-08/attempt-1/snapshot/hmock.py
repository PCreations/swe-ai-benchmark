#!/usr/bin/env python3
"""hmock - a YAML driven multi-protocol mock server (HTTP)."""
import datetime
import http.client
import json
import os
import re
import signal
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, parse_qsl, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yaml  # noqa: E402

import gotemplate  # noqa: E402
from gotemplate import GoStruct, GoValues, TemplateError  # noqa: E402
import helpers  # noqa: E402
import redisstore  # noqa: E402
import messaging  # noqa: E402
import grpcmock  # noqa: E402

helpers.register(gotemplate.FUNCS)

_redis = None


def _redis_backend():
    global _redis
    if _redis is None:
        _redis = redisstore.make_backend(os.environ.get("HM_REDIS_TYPE", "memory"),
                                         os.environ.get("HM_REDIS_URL", "redis://redis:6379"))
    return _redis


INTERNAL_PREFIX = "__hmock_internal:"
_BLOCKED_CMDS = ("SWAPDB","MOVE", "MIGRATE", "EVAL", "EVALSHA",
                 "EVAL_RO", "EVALSHA_RO", "SCRIPT", "FUNCTION", "FCALL", "FCALL_RO", "RANDOMKEY")


def _touches_internal(cmd, sargs):
    for a in [cmd] + list(sargs):
        if a.lower().startswith(INTERNAL_PREFIX.lower()):
            return True
    return cmd.strip().upper() in _BLOCKED_CMDS


def _filter_internal(v):
    if isinstance(v, list):
        return [_filter_internal(x) for x in v
                if not (isinstance(x, str) and x.startswith(INTERNAL_PREFIX))]
    return v


def redis_do(command, *args):
    cmd = gotemplate.strval(command)
    sargs = [gotemplate.strval(a) for a in args]
    if _touches_internal(cmd, sargs):
        log("error", "redisDo blocked: reserved keyspace", command=cmd)
        raise TemplateError("redisDo: access to reserved keyspace %s* is not allowed"
                            % INTERNAL_PREFIX)
    try:
        v = _redis_backend().do(cmd, *sargs)
    except Exception as e:
        log("error", "redisDo failed", command=cmd, err=str(e))
        return ""
    if cmd.strip().upper() in ("KEYS", "SCAN"):
        v = _filter_internal(v)
    return redisstore.format_reply(v)


gotemplate.FUNCS["redisDo"] = redis_do

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LEVELS = {"debug": 10, "info": 20, "warn": 30, "warning": 30, "error": 40}
_log_lock = threading.Lock()
_log_level = 20


def set_log_level(name):
    global _log_level
    _log_level = LEVELS.get((name or "info").strip().lower(), 20)


def log(level, msg, **fields):
    if LEVELS[level] < _log_level:
        return
    rec = {"level": level, "msg": msg,
           "time": datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")}
    rec.update(fields)
    line = json.dumps(rec, default=str, ensure_ascii=False)
    with _log_lock:
        try:
            sys.stderr.write(line + "\n")
            sys.stderr.flush()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Mock loading
# ---------------------------------------------------------------------------

class LoadError(Exception):
    pass


def scalar_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return v
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    if isinstance(v, float):
        return gotemplate.go_float(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    return str(v)


_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
              "s": 1.0, "m": 60.0, "h": 3600.0}
_DUR_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")


def parse_duration(v):
    """Parse a Go-style duration; returns seconds."""
    if isinstance(v, bool):
        raise LoadError("invalid duration %r" % v)
    if isinstance(v, (int, float)):
        return float(v) / 1e9  # bare integers are nanoseconds (time.Duration)
    s = str(v).strip()
    if s in ("0", "+0", "-0"):
        return 0.0
    sign = 1.0
    if s[:1] in "+-":
        sign = -1.0 if s[0] == "-" else 1.0
        s = s[1:]
    if not s:
        raise LoadError("invalid duration %r" % v)
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise LoadError("invalid duration %r" % v)
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    return max(0.0, sign * total)


class PathPattern(object):
    def __init__(self, pattern):
        self.pattern = pattern
        self.names = []
        rx = []
        i = 0
        n = len(pattern)
        while i < n:
            c = pattern[i]
            if c == ":":
                j = i + 1
                while j < n and pattern[j] != "/":
                    j += 1
                self.names.append(pattern[i + 1:j])
                rx.append("([^/]+)")
                i = j
            elif c == "*":
                self.names.append("*")
                rx.append("(.*)")
                i += 1
            else:
                j = i
                while j < n and pattern[j] not in ":*":
                    j += 1
                rx.append(re.escape(pattern[i:j]))
                i = j
        self.regex = re.compile("^" + "".join(rx) + "$", re.S)

    def match(self, path):
        m = self.regex.match(path)
        if not m:
            return None
        return list(zip(self.names, m.groups()))


class FsSnapshot(object):
    """Immutable in-memory copy of the templates directory."""

    def __init__(self, root, exclude=()):
        self.root = root
        self.exclude = set(os.path.normcase(os.path.abspath(x)) for x in exclude if x)
        self.files = {}
        self.yaml_files = []
        self.exists = os.path.isdir(root)
        self.sig = fs_signature(root, self.exclude)
        if self.exists:
            self._capture(root)

    def _capture(self, d):
        try:
            names = sorted(os.listdir(d))
        except OSError as e:
            log("error", "failed to read templates dir", dir=d, err=str(e))
            return
        for name in names:
            p = os.path.join(d, name)
            if os.path.isdir(p):
                self._capture(p)
                continue
            if not os.path.isfile(p) or self._excluded(p):
                continue
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except OSError as e:
                log("warn", "failed to read template file", file=p, err=str(e))
                continue
            self.files[self._norm(p)] = data
            if name.lower().endswith((".yaml", ".yml")):
                self.yaml_files.append(p)

    @staticmethod
    def _norm(p):
        return os.path.normcase(os.path.normpath(os.path.abspath(p)))

    def _excluded(self, p):
        n = self._norm(p)
        return n in self.exclude or n.endswith(".hmock_store.json") or \
            n.endswith(".hmock_store.json.tmp")

    def read(self, path):
        n = self._norm(path)
        if n in self.files:
            return self.files[n]
        with open(path, "rb") as f:
            return f.read()


def fs_signature(root, exclude=()):
    out = []

    def walk(d):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            return
        for name in names:
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if os.path.isdir(p):
                walk(p)
                continue
            n = os.path.normcase(os.path.normpath(os.path.abspath(p)))
            if n in exclude or n.endswith(".hmock_store.json") or n.endswith(".hmock_store.json.tmp"):
                continue
            out.append((p, st.st_mtime_ns, st.st_size))
    if os.path.isdir(root):
        walk(root)
    return tuple(out)


class Behavior(object):
    def _file_path(self, rel, templates_dir):
        return rel if os.path.isabs(rel) else os.path.join(templates_dir or ".", rel)

    def _read_file(self, rel, templates_dir, field):
        path = self._file_path(rel, templates_dir)
        try:
            if self.snap is not None:
                return self.snap.read(path)
            with open(path, "rb") as f:
                return f.read()
        except OSError as e:
            raise LoadError("mock %r: failed to read %s %s: %s" % (self.key, field, path, e))

    def _load_body_file(self, rel, templates_dir):
        return self._read_file(rel, templates_dir, "body_from_file").decode("utf-8", "replace")

    def _binary(self, spec, body, templates_dir):
        bbf = spec.get("body_from_binary_file")
        if body != "" or bbf is None or scalar_str(bbf) == "":
            return None, ""
        rel = scalar_str(bbf)
        data = self._read_file(rel, templates_dir, "body_from_binary_file")
        name = spec.get("binary_file_name")
        name = scalar_str(name) if name is not None else ""
        return data, name

    def __init__(self, raw, source, templates_dir=None, snap=None):
        self.snap = snap
        self.raw = raw
        self.source = source
        self.key = raw["key"]
        self.kind = raw.get("kind") or "Behavior"
        values = raw.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise LoadError("mock %r: values must be a mapping" % self.key)
        self.values = values
        expect = raw.get("expect") or {}
        if not isinstance(expect, dict):
            raise LoadError("mock %r: expect must be a mapping" % self.key)
        http = expect.get("http")
        self.http = None
        if isinstance(http, dict):
            method = scalar_str(http.get("method")).strip().upper()
            path = scalar_str(http.get("path"))
            self.http = (method, PathPattern(path) if path else None, path)
        kafka = expect.get("kafka")
        self.kafka = None
        if isinstance(kafka, dict):
            self.kafka = scalar_str(kafka.get("topic"))
        amqp = expect.get("amqp")
        self.amqp = None
        if isinstance(amqp, dict):
            rk = scalar_str(amqp.get("routing_key"))
            q = scalar_str(amqp.get("queue")) or rk
            self.amqp = (scalar_str(amqp.get("exchange")), rk, q)
        grpc_ex = expect.get("grpc")
        self.grpc = None
        if isinstance(grpc_ex, dict):
            self.grpc = (scalar_str(grpc_ex.get("service")).strip(),
                         scalar_str(grpc_ex.get("method")).strip())
        cond = expect.get("condition")
        self.condition = "" if cond is None else scalar_str(cond)
        self.template = scalar_str(raw.get("template")) if raw.get("template") is not None else None
        self.actions = []
        actions = raw.get("actions") or []
        if not isinstance(actions, list):
            raise LoadError("mock %r: actions must be a list" % self.key)
        replies = 0
        ordered = []
        for idx, a in enumerate(actions):
            if not isinstance(a, dict):
                raise LoadError("mock %r: invalid action %r" % (self.key, a))
            order = a.get("order", 0)
            if order is None:
                order = 0
            if isinstance(order, bool):
                raise LoadError("mock %r: invalid action order %r" % (self.key, order))
            try:
                if isinstance(order, float) and order != int(order):
                    raise ValueError()
                order = int(order)
            except (TypeError, ValueError):
                raise LoadError("mock %r: invalid action order %r" % (self.key, order))
            ordered.append((order, idx, a))
        ordered.sort(key=lambda t: (t[0], t[1]))
        for _, _, a in ordered:
            if "reply_http" in a:
                replies += 1
                r = a.get("reply_http") or {}
                if not isinstance(r, dict):
                    raise LoadError("mock %r: reply_http must be a mapping" % self.key)
                status = r.get("status_code", 200)
                try:
                    status = int(status)
                except (TypeError, ValueError):
                    raise LoadError("mock %r: invalid status_code %r" % (self.key, status))
                headers = r.get("headers") or {}
                if not isinstance(headers, dict):
                    raise LoadError("mock %r: headers must be a mapping" % self.key)
                headers = [(scalar_str(k), scalar_str(v)) for k, v in headers.items()]
                body = scalar_str(r.get("body"))
                bff = r.get("body_from_file")
                if body == "" and bff is not None and scalar_str(bff) != "":
                    body = self._load_body_file(scalar_str(bff), templates_dir)
                binary, bname = self._binary(r, body, templates_dir)
                self.actions.append(("reply_http", (status, headers, body, binary, bname)))
            if "sleep" in a:
                s = a.get("sleep") or {}
                if not isinstance(s, dict) or "duration" not in s:
                    raise LoadError("mock %r: sleep requires duration" % self.key)
                self.actions.append(("sleep", parse_duration(s.get("duration"))))
            if "redis" in a:
                items = a.get("redis") or []
                if not isinstance(items, list):
                    items = [items]
                self.actions.append(("redis", [scalar_str(x) for x in items]))
            if "send_http" in a:
                s = a.get("send_http") or {}
                if not isinstance(s, dict):
                    raise LoadError("mock %r: send_http must be a mapping" % self.key)
                url = scalar_str(s.get("url"))
                method = scalar_str(s.get("method")).strip().upper() or "GET"
                headers = s.get("headers") or {}
                if not isinstance(headers, dict):
                    raise LoadError("mock %r: send_http headers must be a mapping" % self.key)
                headers = [(scalar_str(k), scalar_str(v)) for k, v in headers.items()]
                body = scalar_str(s.get("body"))
                bff = s.get("body_from_file")
                if body == "" and bff is not None and scalar_str(bff) != "":
                    body = self._load_body_file(scalar_str(bff), templates_dir)
                binary, bname = self._binary(s, body, templates_dir)
                if binary is not None and not bname:
                    bname = os.path.basename(scalar_str(s.get("body_from_binary_file")))
                self.actions.append(("send_http", (url, method, headers, body, binary, bname)))
            if "publish_kafka" in a:
                s = a.get("publish_kafka") or {}
                if not isinstance(s, dict):
                    raise LoadError("mock %r: publish_kafka must be a mapping" % self.key)
                topic = scalar_str(s.get("topic"))
                if topic == "":
                    raise LoadError("mock %r: publish_kafka requires topic" % self.key)
                payload = self._payload(s, templates_dir, "publish_kafka")
                self.actions.append(("publish_kafka", (topic, payload)))
            if "publish_amqp" in a:
                s = a.get("publish_amqp") or {}
                if not isinstance(s, dict):
                    raise LoadError("mock %r: publish_amqp must be a mapping" % self.key)
                if s.get("exchange") is None:
                    raise LoadError("mock %r: publish_amqp requires exchange" % self.key)
                rk = scalar_str(s.get("routing_key"))
                if rk == "":
                    raise LoadError("mock %r: publish_amqp requires routing_key" % self.key)
                payload = self._payload(s, templates_dir, "publish_amqp")
                self.actions.append(("publish_amqp", (scalar_str(s.get("exchange")), rk, payload)))
            if "reply_grpc" in a:
                s = a.get("reply_grpc") or {}
                if not isinstance(s, dict):
                    raise LoadError("mock %r: reply_grpc must be a mapping" % self.key)
                headers = s.get("headers") or {}
                if not isinstance(headers, dict):
                    raise LoadError("mock %r: reply_grpc headers must be a mapping" % self.key)
                headers = [(scalar_str(k), scalar_str(v)) for k, v in headers.items()]
                payload = self._payload(s, templates_dir, "reply_grpc")
                self.actions.append(("reply_grpc", (payload, headers)))
            if not any(k in a for k in ("reply_http", "sleep", "redis", "send_http", "order",
                                        "publish_kafka", "publish_amqp", "reply_grpc")):
                log("warn", "unsupported action ignored", key=self.key,
                    action=",".join(str(k) for k in a.keys()))
        if replies > 1:
            raise LoadError("mock %r: more than one reply_http action" % self.key)

    def _payload(self, s, templates_dir, action):
        pff = s.get("payload_from_file")
        payload = scalar_str(s.get("payload"))
        if payload == "" and pff is not None and scalar_str(pff) != "":
            return self._read_file(scalar_str(pff), templates_dir,
                                   "payload_from_file").decode("utf-8", "replace")
        if s.get("payload") is None and (pff is None or scalar_str(pff) == ""):
            raise LoadError("mock %r: %s requires payload or payload_from_file" % (self.key, action))
        return payload

    def match(self, method, path):
        if self.http is None:
            return None
        m, pat, _ = self.http
        if m and m != method:
            return None
        if pat is None:
            return None
        return pat.match(path)


def _walk_files(root):
    """Lexical-order walk (like Go filepath.Walk)."""
    try:
        names = sorted(os.listdir(root))
    except OSError as e:
        log("error", "failed to read templates dir", dir=root, err=str(e))
        return
    for name in names:
        p = os.path.join(root, name)
        if os.path.isdir(p):
            for x in _walk_files(p):
                yield x
        elif name.lower().endswith((".yaml", ".yml")) and os.path.isfile(p):
            yield p


def load_mocks(templates_dir, extra=None, snap=None):
    if snap is None:
        snap = FsSnapshot(templates_dir)
    raw_items = []
    if not snap.exists:
        log("warn", "templates dir not found", dir=templates_dir)
    else:
        for path in snap.yaml_files:
            try:
                docs = list(yaml.safe_load_all(snap.read(path)))
            except Exception as e:
                raise LoadError("failed to parse %s: %s" % (path, e))
            for doc in docs:
                if doc is None:
                    continue
                if isinstance(doc, dict):
                    doc = [doc]
                if not isinstance(doc, list):
                    raise LoadError("%s: expected a list of mocks" % path)
                for item in doc:
                    raw_items.append((item, path))
    for item, src in (extra or []):
        raw_items.append((item, src))

    raws = {}
    for item, path in raw_items:
        if not isinstance(item, dict):
            raise LoadError("%s: mock must be a mapping, got %r" % (path, item))
        if "key" not in item or item.get("key") is None:
            raise LoadError("%s: mock key is required" % path)
        key = item.get("key")
        if not isinstance(key, str) or key == "":
            raise LoadError("%s: mock key must be a non-empty string" % path)
        if key in raws:
            log("warn", "mock key overridden", key=key, previous=raws[key][1], file=path)
            del raws[key]  # keep insertion order of the latest definition
        raws[key] = (item, path)

    resolved = {}

    def resolve(key, stack):
        if key in resolved:
            return resolved[key]
        item, path = raws[key]
        parent_key = item.get("extend")
        merged = dict(item)
        if parent_key is not None and scalar_str(parent_key) != "":
            pk = scalar_str(parent_key)
            if pk in stack:
                raise LoadError("%s: mock %r: circular extend via %r" % (path, key, pk))
            if pk in raws:
                parent = resolve(pk, stack + [key])
                merged = merge_mock(parent, item)
            else:
                log("warn", "extended mock not found, skipping extend", key=key, extend=pk)
        resolved[key] = merged
        return merged

    mocks = []
    for key, (item, path) in raws.items():
        merged = resolve(key, [])
        validate_mock(merged, item, path)
        b = Behavior(merged, path, templates_dir, snap)
        b.own = item
        mocks.append(b)
    return mocks


def _is_zero(v):
    return v is None or v == "" or v == {} or v == [] or v is False or (
        isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0)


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


def merge_mock(parent, child):
    out = {}
    for k, v in parent.items():
        if k == "extend":
            continue
        out[k] = v
    for k, v in child.items():
        if k == "values":
            pv = out.get("values")
            if isinstance(pv, dict) and isinstance(v, dict):
                nv = dict(pv)
                nv.update(v)
                out[k] = nv
            elif not _is_zero(v):
                out[k] = v
        elif k == "actions":
            pa = out.get("actions") or []
            ca = v or []
            if isinstance(pa, list) and isinstance(ca, list):
                out[k] = list(pa) + list(ca)
            else:
                out[k] = v
        elif k == "expect":
            out[k] = _deep_merge(out.get("expect"), v) if k in out else v
        elif k in out:
            if not _is_zero(v):
                out[k] = v
        else:
            out[k] = v
    return out


VALID_KINDS = ("Behavior", "Template", "AbstractBehavior")


def validate_mock(m, own, path):
    key = m.get("key")
    if not isinstance(key, str) or key == "":
        raise LoadError("%s: mock key is required" % path)
    kind = m.get("kind")
    if kind is None or kind == "":
        if own.get("extend") is not None and scalar_str(own.get("extend")) != "":
            raise LoadError("%s: mock %r: kind is required" % (path, key))
        kind = "Behavior"
        m["kind"] = kind
    if not isinstance(kind, str) or kind not in VALID_KINDS:
        raise LoadError("%s: mock %r: invalid kind %r" % (path, key, kind))
    present = lambda f: f in m and m.get(f) is not None  # noqa: E731
    if kind == "Template":
        for f in ("expect", "actions", "values", "extend"):
            if present(f):
                raise LoadError("%s: mock %r: Template must not define %s" % (path, key, f))
    else:
        if present("template"):
            raise LoadError("%s: mock %r: %s must not define template" % (path, key, kind))
    if own.get("kind") == "AbstractBehavior" and present("extend") and scalar_str(own.get("extend")) != "":
        raise LoadError("%s: mock %r: AbstractBehavior must not define extend" % (path, key))
    if present("values") and not isinstance(m.get("values"), dict):
        raise LoadError("%s: mock %r: values must be a mapping" % (path, key))
    actions = m.get("actions") or []
    if isinstance(actions, list):
        replies = sum(1 for a in actions if isinstance(a, dict) and "reply_http" in a)
        if replies > 1:
            raise LoadError("%s: mock %r: more than one reply_http action" % (path, key))


# ---------------------------------------------------------------------------
# HTTP serving
# ---------------------------------------------------------------------------

class App(object):
    def __init__(self, mocks):
        self.mocks = mocks
        self.behaviors = [m for m in mocks if m.kind == "Behavior" and m.http is not None]
        self.kafka_behaviors = [m for m in mocks if m.kind == "Behavior" and m.kafka]
        self.amqp_behaviors = [m for m in mocks if m.kind == "Behavior" and m.amqp is not None]
        self.grpc_behaviors = [m for m in mocks if m.kind == "Behavior" and m.grpc is not None]
        self.named = {m.key: m.template for m in mocks
                      if m.kind == "Template" and m.template is not None}

    def render(self, src, ctx):
        return gotemplate.render(src, ctx, self.named)

    def build_context(self, req, params, route, values=None):
        qs = req["query"]
        qvals = GoValues(canonical=False, typename="url.Values")
        for k, v in parse_qsl(qs, keep_blank_values=True):
            qvals.add(k, v)
        pdict = dict(params)

        def param(name):
            return pdict.get(gotemplate._need_str(name), "")

        def qparam(name):
            vs = dict.get(qvals, gotemplate._need_str(name))
            return vs[0] if vs else ""

        url = GoStruct("*url.URL",
                       {"Path": req["path"], "RawQuery": qs, "Scheme": "", "Host": req["host"]},
                       {"Query": (lambda: qvals, 0)})
        request = GoStruct("*http.Request",
                           {"Method": req["method"], "URL": url, "Host": req["host"],
                            "RequestURI": req["uri"], "Header": req["headers"],
                            "Proto": req["proto"]},
                           {})
        echo_ctx = GoStruct("echo.Context", {}, {
            "Param": (param, 1),
            "QueryParam": (qparam, 1),
            "QueryParams": (lambda: qvals, 0),
            "QueryString": (lambda: qs, 0),
            "Path": (lambda: route, 0),
            "ParamNames": (lambda: [k for k, _ in params], 0),
            "ParamValues": (lambda: [v for _, v in params], 0),
            "Request": (lambda: request, 0),
            "RealIP": (lambda: req["client"], 0),
        })
        return GoStruct("templates.Context", {
            "HTTPContext": echo_ctx,
            "HTTPHeader": req["headers"],
            "HTTPBody": req["body"],
            "HTTPPath": req["uri"],
            "HTTPQueryString": qs,
            "Values": values if values is not None else {},
            "KafkaTopic": "", "KafkaPayload": "",
            "AMQPExchange": "", "AMQPRoutingKey": "", "AMQPQueue": "", "AMQPPayload": "",
            "GRPCService": "", "GRPCMethod": "", "GRPCPayload": "", "GRPCHeader": GoValues(),
        })

    @staticmethod
    def message_context(values, **fields):
        base = {
            "HTTPContext": None, "HTTPHeader": GoValues(), "HTTPBody": "", "HTTPPath": "",
            "HTTPQueryString": "", "Values": values if values is not None else {},
            "KafkaTopic": "", "KafkaPayload": "",
            "AMQPExchange": "", "AMQPRoutingKey": "", "AMQPQueue": "", "AMQPPayload": "",
            "GRPCService": "", "GRPCMethod": "", "GRPCPayload": "", "GRPCHeader": GoValues(),
        }
        base.update(fields)
        return GoStruct("templates.Context", base)

    def handle_kafka(self, topic, payload):
        keys = []
        for b in self.kafka_behaviors:
            if b.kafka != topic:
                continue
            ctx = self.message_context(b.values, KafkaTopic=topic, KafkaPayload=payload)
            if not self.condition_ok(b, ctx):
                continue
            keys.append(b.key)
            self.execute(b, ctx)
        log("info", "", kafka_topic=topic, kafka_payload=payload, keys=keys)
        return keys

    def handle_amqp(self, exchange, routing_key, queue, payload):
        keys = []
        for b in self.amqp_behaviors:
            if b.amqp[2] != queue:
                continue
            ctx = self.message_context(b.values, AMQPExchange=exchange, AMQPRoutingKey=routing_key,
                                       AMQPQueue=queue, AMQPPayload=payload)
            if not self.condition_ok(b, ctx):
                continue
            keys.append(b.key)
            self.execute(b, ctx)
        log("info", "", amqp_exchange=exchange, amqp_routing_key=routing_key, amqp_queue=queue,
            amqp_payload=payload, keys=keys)
        return keys

    def uses_grpc(self):
        return any(m.grpc is not None or any(k == "reply_grpc" for k, _ in m.actions)
                   for m in self.mocks if m.kind == "Behavior")

    def handle_grpc(self, service, method, payload, headers):
        """Returns (key, payload_json, headers, err) or None when nothing matched."""
        hdr = GoValues()
        for k, v in headers:
            hdr.add(k, v)
        for b in self.grpc_behaviors:
            if b.grpc != (service, method):
                continue
            ctx = self.message_context(b.values, GRPCService=service, GRPCMethod=method,
                                       GRPCPayload=payload, GRPCHeader=hdr)
            if not self.condition_ok(b, ctx):
                continue
            out = {"payload": "", "headers": []}
            err = [None]

            def reply(arg):
                tpl, hs = arg
                try:
                    out["headers"] = [(k, self.render(v, ctx)) for k, v in hs]
                    out["payload"] = self.render(tpl, ctx)
                except Exception as e:
                    err[0] = "failed to render reply_grpc: %s" % e
            self.execute(b, ctx, grpc_reply=reply)
            return b.key, out["payload"], out["headers"], err[0]
        return None

    def condition_ok(self, b, ctx):
        if b.condition == "":
            return True
        try:
            out = self.render(b.condition, ctx)
        except TemplateError as e:
            log("debug", "condition render failed", key=b.key, err=str(e))
            return False
        except Exception as e:  # defensive
            log("debug", "condition render failed", key=b.key, err=str(e))
            return False
        return out == "true"

    def handle(self, req):
        """Returns (status, [(header, value)], body_bytes, key)."""
        for b in self.behaviors:
            params = b.match(req["method"], req["path"])
            if params is None:
                continue
            ctx = self.build_context(req, params, b.http[2], b.values)
            if not self.condition_ok(b, ctx):
                continue
            return self.execute(b, ctx)
        return 404, [("Content-Type", "text/plain; charset=utf-8")], b"not found", None

    def execute(self, b, ctx, grpc_reply=None):
        response = None
        for kind, arg in b.actions:
            if kind == "reply_grpc":
                if grpc_reply is not None:
                    grpc_reply(arg)
            elif kind == "sleep":
                if arg > 0:
                    time.sleep(arg)
            elif kind == "redis":
                for item in arg:
                    try:
                        self.render(item, ctx)
                    except Exception as e:
                        log("error", "failed to render redis action", key=b.key, err=str(e))
            elif kind == "send_http":
                self.send_http(b, ctx, arg)
            elif kind == "publish_kafka":
                self.publish_kafka(b, ctx, arg)
            elif kind == "publish_amqp":
                self.publish_amqp(b, ctx, arg)
            elif kind == "reply_http":
                status, headers, body, binary, bname = arg
                try:
                    out_headers = []
                    for k, v in headers:
                        out_headers.append((gotemplate.canonical_header_key(k), self.render(v, ctx)))
                    if binary is not None:
                        out_body = binary
                    else:
                        out_body = self.render(body, ctx).encode("utf-8")
                except TemplateError as e:
                    log("error", "failed to render reply_http", key=b.key, err=str(e))
                    return (500, [("Content-Type", "application/json; charset=UTF-8")],
                            b'{"message":"Internal Server Error"}\n', b.key)
                if not any(k.lower() == "content-type" for k, _ in out_headers):
                    out_headers.insert(0, ("Content-Type", "application/octet-stream"
                                           if binary is not None else "application/json"))
                if binary is not None and bname and \
                        not any(k.lower() == "content-disposition" for k, _ in out_headers):
                    out_headers.append(("Content-Disposition", 'inline; filename="%s"' % bname))
                response = (status, out_headers, out_body, b.key)
        if response is None:
            response = (200, [], b"", b.key)
        return response

    def publish_kafka(self, b, ctx, arg):
        topic, payload = arg
        if messaging.BUS.kafka is None:
            log("warn", "publish_kafka skipped: kafka is disabled", key=b.key)
            return
        try:
            out_topic = self.render(topic, ctx).strip()
            out = self.render(payload, ctx)
        except Exception as e:
            log("error", "failed to render publish_kafka", key=b.key, err=str(e))
            return
        try:
            messaging.BUS.kafka.publish(out_topic, out)
            log("debug", "publish_kafka done", key=b.key, topic=out_topic)
        except Exception as e:
            log("error", "publish_kafka failed", key=b.key, topic=out_topic, err=str(e))

    def publish_amqp(self, b, ctx, arg):
        exchange, rk, payload = arg
        if messaging.BUS.amqp is None:
            log("warn", "publish_amqp skipped: amqp is disabled", key=b.key)
            return
        try:
            out_ex = self.render(exchange, ctx).strip()
            out_rk = self.render(rk, ctx).strip()
            out = self.render(payload, ctx)
        except Exception as e:
            log("error", "failed to render publish_amqp", key=b.key, err=str(e))
            return
        try:
            messaging.BUS.amqp.publish(out_ex, out_rk, out)
            log("debug", "publish_amqp done", key=b.key, exchange=out_ex, routing_key=out_rk)
        except Exception as e:
            log("error", "publish_amqp failed", key=b.key, exchange=out_ex, routing_key=out_rk,
                err=str(e))

    def send_http(self, b, ctx, arg):
        url, method, headers, body, binary, bname = arg
        try:
            out_url = self.render(url, ctx).strip()
            out_headers = [(k, self.render(v, ctx)) for k, v in headers]
            out_body = self.render(body, ctx) if binary is None else ""
        except Exception as e:
            log("error", "failed to render send_http", key=b.key, err=str(e))
            return
        try:
            if "://" not in out_url:
                out_url = "http://" + out_url
            u = urlsplit(out_url)
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=10,
                                                   context=ssl._create_unverified_context())
            else:
                conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
            target = u.path or "/"
            if u.query:
                target += "?" + u.query
            data = out_body.encode("utf-8")
            hdrs = {}
            for k, v in out_headers:
                hdrs[k] = v
            if binary is not None:
                if method == "POST":
                    part_ct = "application/octet-stream"
                    for k in list(hdrs):
                        if k.lower() == "content-type":
                            part_ct = hdrs.pop(k) or part_ct
                    for k in list(hdrs):
                        if k.lower() == "content-length":
                            hdrs.pop(k)
                    boundary = "hmockboundary" + os.urandom(12).hex()
                    fname = bname.replace("\\", "\\\\").replace('"', '\\"')
                    data = b"".join([
                        b"--" + boundary.encode("ascii") + b"\r\n",
                        ('Content-Disposition: form-data; name="file"; filename="%s"\r\n'
                         % fname).encode("utf-8"),
                        ("Content-Type: %s\r\n\r\n" % part_ct).encode("utf-8"),
                        binary,
                        b"\r\n--" + boundary.encode("ascii") + b"--\r\n",
                    ])
                    hdrs["Content-Type"] = "multipart/form-data; boundary=" + boundary
                else:
                    data = binary
            if not any(k.lower() == "content-length" for k in hdrs):
                if data or method not in ("GET", "HEAD", "DELETE", "OPTIONS"):
                    hdrs["Content-Length"] = str(len(data))
            try:
                conn.request(method, target, body=data if data else None, headers=hdrs)
                resp = conn.getresponse()
                status = resp.status
                resp.read()
            finally:
                conn.close()
            log("debug", "send_http done", key=b.key, url=out_url, method=method, status=status)
        except Exception as e:
            log("error", "send_http failed", key=b.key, url=out_url, method=method, err=str(e))


CORS_HEADERS = (
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "*"),
    ("Access-Control-Allow-Headers", "*"),
    ("Access-Control-Allow-Credentials", "true"),
)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""
    app = None
    cors = False

    def version_string(self):
        return self.server_version

    def log_message(self, fmt, *args):
        log("debug", "http server: " + (fmt % args))

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._handle_any
        raise AttributeError(name)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = self.rfile.readline(65537)
                if not line:
                    break
                size = int(line.split(b";", 1)[0].strip() or b"0", 16)
                if size == 0:
                    # trailers
                    while True:
                        t = self.rfile.readline(65537)
                        if not t or t in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline(65537)
            return b"".join(chunks)
        cl = self.headers.get("Content-Length")
        if cl:
            try:
                n = int(cl)
            except ValueError:
                n = 0
            if n > 0:
                return self.rfile.read(n)
        return b""

    def _handle_any(self):
        try:
            raw_body = self._read_body()
        except Exception:
            self.close_connection = True
            return
        uri = self.path
        if "://" in uri.split("?", 1)[0]:
            # absolute-form request target
            rest = uri.split("://", 1)[1]
            uri = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
        raw_path, _, query = uri.partition("?")
        query = query.split("#", 1)[0]
        raw_path = raw_path.split("#", 1)[0]
        headers = GoValues()
        for k, v in self.headers.items():
            headers.add(k, v)
        host = self.headers.get("Host", "")
        body_str = raw_body.decode("utf-8", "replace")
        req = {
            "method": self.command.upper(),
            "path": unquote(raw_path) or "/",
            "uri": uri,
            "query": query,
            "headers": headers,
            "host": host,
            "body": body_str,
            "proto": self.request_version,
            "client": self.client_address[0] if self.client_address else "",
        }
        try:
            status, out_headers, out_body, key = self.app.handle(req)
        except Exception as e:
            log("error", "request handling failed", err=str(e))
            status, out_headers, out_body, key = (
                500, [("Content-Type", "application/json; charset=UTF-8")],
                b'{"message":"Internal Server Error"}\n', None)
        if self.cors:
            if key is None and req["method"] == "OPTIONS" and status == 404:
                status, out_headers, out_body = 200, [], b""
            present = set(k.lower() for k, _ in out_headers)
            out_headers = list(out_headers)
            for k, v in CORS_HEADERS:
                if k.lower() not in present:
                    out_headers.append((k, v))
        no_body = self.command.upper() == "HEAD" or status in (204, 304) or 100 <= status < 200
        try:
            self.send_response(status)
            for k, v in out_headers:
                if k.lower() in ("content-length",):
                    continue
                self.send_header(k, v)
            if not (status in (204, 304) or 100 <= status < 200):
                self.send_header("Content-Length", str(len(out_body)))
            self.end_headers()
            if not no_body and out_body:
                self.wfile.write(out_body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        log("info", "", http_path=req["path"], http_method=req["method"], http_host=host,
            http_req=body_str, http_res=out_body.decode("utf-8", "replace"),
            http_status=status, key=key)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        log("debug", "connection error", client=str(client_address), err=str(sys.exc_info()[1]))


# ---------------------------------------------------------------------------
# Persistent storage for API-added mocks
# ---------------------------------------------------------------------------

def _jsonable(v):
    """Round-trip through JSON so persisted and active definitions are identical."""
    return json.loads(json.dumps(v, default=str, ensure_ascii=False))


class FileStore(object):
    """Stores API mocks in a JSON file (used with the embedded memory redis)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path, "rb") as f:
                doc = json.loads(f.read().decode("utf-8") or "{}")
        except FileNotFoundError:
            doc = {}
        except Exception as e:
            log("error", "failed to read mock store", path=self.path, err=str(e))
            doc = {}
        if not isinstance(doc, dict):
            doc = {}
        tpl = doc.get("templates")
        sets = doc.get("sets")
        return {"templates": tpl if isinstance(tpl, list) else [],
                "sets": sets if isinstance(sets, list) else []}

    def _write(self, doc):
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
        os.replace(tmp, self.path)

    def snapshot(self):
        with self.lock:
            doc = self._read()
        tpl = [m for m in doc["templates"] if isinstance(m, dict)]
        sets = []
        for s in doc["sets"]:
            if isinstance(s, dict) and isinstance(s.get("key"), str) and isinstance(s.get("mocks"), list):
                sets.append((s["key"], [m for m in s["mocks"] if isinstance(m, dict)]))
        return tpl, sets

    def put_templates(self, mocks):
        with self.lock:
            doc = self._read()
            keys = set(m.get("key") for m in mocks)
            doc["templates"] = [m for m in doc["templates"]
                                if not (isinstance(m, dict) and m.get("key") in keys)] + list(mocks)
            self._write(doc)

    def delete_template(self, key):
        with self.lock:
            doc = self._read()
            before = len(doc["templates"])
            doc["templates"] = [m for m in doc["templates"]
                                if not (isinstance(m, dict) and m.get("key") == key)]
            if len(doc["templates"]) == before:
                return False
            self._write(doc)
            return True

    def delete_all_templates(self):
        with self.lock:
            doc = self._read()
            doc["templates"] = []
            self._write(doc)

    def put_set(self, set_key, mocks):
        with self.lock:
            doc = self._read()
            doc["sets"] = [s for s in doc["sets"]
                           if not (isinstance(s, dict) and s.get("key") == set_key)]
            doc["sets"].append({"key": set_key, "mocks": list(mocks)})
            self._write(doc)

    def delete_set(self, set_key):
        with self.lock:
            doc = self._read()
            before = len(doc["sets"])
            doc["sets"] = [s for s in doc["sets"]
                           if not (isinstance(s, dict) and s.get("key") == set_key)]
            if len(doc["sets"]) != before:
                self._write(doc)
            return len(doc["sets"]) != before


class RedisStore(object):
    """Stores API mocks inside the reserved Redis keyspace."""
    TEMPLATES = INTERNAL_PREFIX + "templates"
    SETS_INDEX = INTERNAL_PREFIX + "template_sets"
    SET_PREFIX = INTERNAL_PREFIX + "template_sets:"

    def __init__(self, backend):
        self.r = backend
        self.lock = threading.Lock()

    @staticmethod
    def _pairs(v):
        v = v or []
        return [(v[i], v[i + 1]) for i in range(0, len(v) - 1, 2)]

    def _next_seq(self):
        return int(self.r.do("INCR", INTERNAL_PREFIX + "seq")) if hasattr(self.r, "sock") else \
            int(time.time() * 1e6)

    def snapshot(self):
        with self.lock:
            items = []
            for _, v in self._pairs(self.r.do("HGETALL", self.TEMPLATES)):
                try:
                    rec = json.loads(v)
                    items.append((rec.get("seq", 0), rec["mock"]))
                except Exception:
                    continue
            items.sort(key=lambda t: t[0])
            sets = []
            for k, seq in self._pairs(self.r.do("HGETALL", self.SETS_INDEX)):
                raw = self.r.do("GET", self.SET_PREFIX + k)
                try:
                    mocks = json.loads(raw) if raw else []
                except Exception:
                    mocks = []
                try:
                    seqn = int(seq)
                except ValueError:
                    seqn = 0
                sets.append((seqn, k, [m for m in mocks if isinstance(m, dict)]))
            sets.sort(key=lambda t: (t[0], t[1]))
        return [m for _, m in items if isinstance(m, dict)], [(k, ms) for _, k, ms in sets]

    def put_templates(self, mocks):
        with self.lock:
            for m in mocks:
                rec = {"seq": self._next_seq(), "mock": m}
                self.r.do("HSET", self.TEMPLATES, m["key"], json.dumps(rec, ensure_ascii=False))

    def delete_template(self, key):
        with self.lock:
            return int(self.r.do("HDEL", self.TEMPLATES, key) or 0) > 0

    def delete_all_templates(self):
        with self.lock:
            self.r.do("DEL", self.TEMPLATES)

    def put_set(self, set_key, mocks):
        with self.lock:
            self.r.do("SET", self.SET_PREFIX + set_key, json.dumps(list(mocks), ensure_ascii=False))
            self.r.do("HSET", self.SETS_INDEX, set_key, str(self._next_seq()))

    def delete_set(self, set_key):
        with self.lock:
            self.r.do("DEL", self.SET_PREFIX + set_key)
            return int(self.r.do("HDEL", self.SETS_INDEX, set_key) or 0) > 0


def make_store(templates_dir):
    if (os.environ.get("HM_REDIS_TYPE", "memory") or "").strip().lower() == "redis":
        return RedisStore(_redis_backend())
    path = os.environ.get("HM_STORE_PATH") or os.path.join(templates_dir, ".hmock_store.json")
    return FileStore(path)


class Manager(object):
    """Owns the active mock set and rebuilds it on admin mutations."""

    def __init__(self, templates_dir, store, hot_reload=True, exclude=()):
        self.templates_dir = templates_dir
        self.store = store
        self.lock = threading.RLock()
        self.app = None
        self.signature = None
        self.hot_reload = hot_reload
        self.exclude = tuple(exclude)
        self.fs_snap = FsSnapshot(templates_dir, self.exclude)

    def _refresh_fs(self):
        if not self.hot_reload:
            return
        excl = self.fs_snap.exclude
        sig = fs_signature(self.templates_dir, excl)
        if sig != self.fs_snap.sig:
            self.fs_snap = FsSnapshot(self.templates_dir, self.exclude)

    @staticmethod
    def _extras(tpl, sets):
        extra = [(m, "api") for m in tpl]
        for k, ms in sets:
            extra.extend((m, "template_set:" + k) for m in ms)
        return extra

    def build(self, tpl, sets):
        return App(load_mocks(self.templates_dir, self._extras(tpl, sets), self.fs_snap))

    def _snapshot(self):
        try:
            return self.store.snapshot()
        except Exception as e:
            log("error", "failed to read persisted mocks", err=str(e))
            return None

    def reload(self, force=False):
        with self.lock:
            snap = self._snapshot()
            if snap is None:
                if self.app is not None:
                    return self.app
                snap = ([], [])
            self._refresh_fs()
            sig = json.dumps([snap, self.fs_snap.sig], sort_keys=True, default=str)
            if not force and sig == self.signature and self.app is not None:
                return self.app
            try:
                app = self.build(*snap)
            except LoadError as e:
                if self.app is None:
                    log("error", "failed to load persisted mocks, using filesystem only", err=str(e))
                    app = App(load_mocks(self.templates_dir, None, self.fs_snap))
                else:
                    log("error", "reload failed, keeping previous mocks", err=str(e))
                    self.signature = sig
                    return self.app
            self.app = app
            self.signature = sig
            Handler.app = app
            try:
                messaging.BUS.update(app)
            except Exception as e:
                log("error", "failed to update message consumers", err=str(e))
            return app

    def reload_loop(self, interval):
        while True:
            time.sleep(interval)
            try:
                self.reload()
            except Exception as e:
                log("error", "periodic reload failed", err=str(e))

    def validate(self, tpl_extra=None, set_key=None, set_mocks=None):
        self._refresh_fs()
        snap = self._snapshot() or ([], [])
        tpl, sets = snap
        if tpl_extra is not None:
            keys = set(m["key"] for m in tpl_extra)
            tpl = [m for m in tpl if m.get("key") not in keys] + list(tpl_extra)
        if set_key is not None:
            sets = [(k, ms) for k, ms in sets if k != set_key] + [(set_key, list(set_mocks))]
        self.build(tpl, sets)


class AdminError(Exception):
    def __init__(self, status, msg):
        Exception.__init__(self, msg)
        self.status = status


def parse_mock_body(raw):
    text = raw.decode("utf-8", "replace")
    if text.strip() == "":
        raise AdminError(400, "request body is empty")
    try:
        data = json.loads(text)
    except ValueError:
        try:
            docs = [d for d in yaml.safe_load_all(text) if d is not None]
        except Exception as e:
            raise AdminError(400, "invalid request body: %s" % e)
        data = []
        for d in docs:
            data.extend(d if isinstance(d, list) else [d])
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise AdminError(400, "expected a list of mocks")
    data = _jsonable(data)
    seen = {}
    for m in data:
        if not isinstance(m, dict):
            raise AdminError(400, "mock must be an object, got %r" % (m,))
        key = m.get("key")
        if not isinstance(key, str) or key == "":
            raise AdminError(400, "mock key is required and must be a non-empty string")
        seen.pop(key, None)
        seen[key] = m
    return list(seen.values())


class AdminHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock-admin"
    sys_version = ""
    manager = None

    def version_string(self):
        return self.server_version

    def log_message(self, fmt, *args):
        log("debug", "admin http server: " + (fmt % args))

    def _send(self, status, obj=None):
        body = b""
        if obj is not None and status != 204:
            body = (json.dumps(obj, default=str, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", "application/json; charset=UTF-8")
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _body(self):
        return Handler._read_body(self)

    def do_GET(self):
        self._dispatch()

    do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = do_GET

    def _dispatch(self):
        try:
            raw = self._body()
        except Exception:
            self.close_connection = True
            return
        path = unquote(self.path.split("?", 1)[0].split("#", 1)[0])
        if len(path) > 1:
            path = path.rstrip("/")
        method = self.command.upper()
        mgr = self.manager
        try:
            status, obj = self._route(method, path, raw, mgr)
        except AdminError as e:
            status, obj = e.status, {"message": str(e)}
        except LoadError as e:
            status, obj = 400, {"message": str(e)}
        except Exception as e:
            log("error", "admin request failed", err=str(e))
            status, obj = 500, {"message": "Internal Server Error"}
        self._send(status, obj)
        log("info", "admin request", http_path=path, http_method=method, http_status=status)

    def _route(self, method, path, raw, mgr):
        if path == "/api/v1/health":
            if method in ("GET", "HEAD"):
                return 200, {"status": "OK"}
            return 405, {"message": "Method Not Allowed"}
        if path == "/api/v1/evaluate":
            if method == "POST":
                return 200, evaluate(mgr, raw)
            return 405, {"message": "Method Not Allowed"}
        if path == "/api/v1/templates":
            if method in ("GET", "HEAD"):
                app = mgr.reload()
                return 200, [_jsonable(getattr(m, "own", m.raw)) for m in app.mocks]
            if method == "POST":
                mocks = parse_mock_body(raw)
                with mgr.lock:
                    mgr.validate(tpl_extra=mocks)
                    mgr.store.put_templates(mocks)
                    mgr.reload(force=True)
                return 200, mocks
            if method == "DELETE":
                with mgr.lock:
                    mgr.store.delete_all_templates()
                    mgr.reload(force=True)
                return 204, None
            return 405, {"message": "Method Not Allowed"}
        pfx = "/api/v1/templates/"
        if path.startswith(pfx) and path[len(pfx):]:
            key = path[len(pfx):]
            if method == "DELETE":
                with mgr.lock:
                    if not mgr.store.delete_template(key):
                        raise AdminError(404, "template %r not found" % key)
                    mgr.reload(force=True)
                return 204, None
            if method in ("GET", "HEAD"):
                app = mgr.reload()
                for m in reversed(app.mocks):
                    if m.key == key:
                        return 200, _jsonable(getattr(m, "own", m.raw))
                raise AdminError(404, "template %r not found" % key)
            return 405, {"message": "Method Not Allowed"}
        pfx = "/api/v1/template_sets/"
        if path.startswith(pfx) and path[len(pfx):]:
            set_key = path[len(pfx):]
            if method == "POST":
                mocks = parse_mock_body(raw)
                with mgr.lock:
                    mgr.validate(set_key=set_key, set_mocks=mocks)
                    mgr.store.put_set(set_key, mocks)
                    mgr.reload(force=True)
                return 200, mocks
            if method == "DELETE":
                with mgr.lock:
                    mgr.store.delete_set(set_key)
                    mgr.reload(force=True)
                return 204, None
            return 405, {"message": "Method Not Allowed"}
        return 404, {"message": "Not Found"}


# ---------------------------------------------------------------------------
# Dry-run evaluation
# ---------------------------------------------------------------------------

def _need_obj(v, name):
    if v is None:
        return None
    if not isinstance(v, dict):
        raise AdminError(400, "%s must be an object" % name)
    return v


def _ctx_str(c, field, name):
    v = c.get(field)
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        if field in ("body", "payload"):
            return json.dumps(v, ensure_ascii=False)
        raise AdminError(400, "%s.%s must be a string" % (name, field))
    return scalar_str(v)


def _ctx_headers(c, field, name):
    v = c.get(field)
    if v is None:
        return []
    if not isinstance(v, dict):
        raise AdminError(400, "%s.%s must be a string map" % (name, field))
    out = []
    for k, x in v.items():
        if isinstance(x, list):
            out.extend((k, scalar_str(i)) for i in x)
        else:
            out.append((k, scalar_str(x)))
    return out


_MATCHER_FIELDS = {
    "http": ("method", "path"),
    "kafka": ("topic",),
    "amqp": ("exchange", "routing_key"),
    "grpc": ("service", "method"),
}


def evaluate(mgr, raw):
    text = raw.decode("utf-8", "replace")
    if text.strip() == "":
        raise AdminError(400, "request body is empty")
    try:
        data = json.loads(text)
    except ValueError:
        try:
            data = yaml.safe_load(text)
        except Exception as e:
            raise AdminError(400, "invalid request body: %s" % e)
    if not isinstance(data, dict):
        raise AdminError(400, "request body must be an object")
    data = _jsonable(data)
    mock = data.get("mock")
    if not isinstance(mock, dict):
        raise AdminError(400, "mock is required and must be an object")
    key = mock.get("key")
    if not isinstance(key, str) or key.strip() == "":
        raise AdminError(400, "mock.key is required")
    expect = mock.get("expect")
    if not isinstance(expect, dict):
        raise AdminError(400, "mock.expect is required")
    declared = []
    for ch, fields in _MATCHER_FIELDS.items():
        if ch not in expect or expect.get(ch) is None:
            continue
        m = expect.get(ch)
        if not isinstance(m, dict):
            raise AdminError(400, "mock.expect.%s must be an object" % ch)
        for f in fields:
            if scalar_str(m.get(f)).strip() == "":
                raise AdminError(400, "mock.expect.%s.%s is required" % (ch, f))
        declared.append(ch)
    if not declared:
        raise AdminError(400, "mock.expect must include one of http, kafka, amqp or grpc")
    context = data.get("context")
    if not isinstance(context, dict):
        raise AdminError(400, "context is required and must be an object")
    hc = _need_obj(context.get("http_context"), "context.http_context")
    kc = _need_obj(context.get("kafka_context"), "context.kafka_context")
    ac = _need_obj(context.get("amqp_context"), "context.amqp_context")
    gc = _need_obj(context.get("grpc_context"), "context.grpc_context")
    provided = {"http": hc, "kafka": kc, "amqp": ac, "grpc": gc}
    usable = [ch for ch in declared if provided[ch] is not None]
    if not usable:
        raise AdminError(400, "context must include %s" % " or ".join(
            "%s_context" % ch for ch in declared))

    m2 = dict(mock)
    if not m2.get("kind"):
        m2["kind"] = "Behavior"
    if m2.get("kind") != "Behavior":
        raise AdminError(400, "mock.kind must be Behavior")
    m2.pop("extend", None)
    app = mgr.reload() if mgr is not None else App([])
    tdir = mgr.templates_dir if mgr is not None else "."
    snap = mgr.fs_snap if mgr is not None else None
    try:
        validate_mock(m2, mock, "evaluate")
        b = Behavior(m2, "evaluate", tdir, snap)
    except LoadError as e:
        raise AdminError(400, str(e))

    # Build merged context.
    req = None
    params = []
    route = ""
    if hc is not None:
        method = _ctx_str(hc, "method", "context.http_context").strip().upper()
        uri_path = _ctx_str(hc, "path", "context.http_context") or "/"
        qs = _ctx_str(hc, "query_string", "context.http_context")
        if "?" in uri_path and not qs:
            uri_path, _, qs = uri_path.partition("?")
        if qs.startswith("?"):
            qs = qs[1:]
        headers = GoValues()
        for k, v in _ctx_headers(hc, "headers", "context.http_context"):
            headers.add(k, v)
        req = {
            "method": method, "path": unquote(uri_path) or "/",
            "uri": uri_path + ("?" + qs if qs else ""), "query": qs, "headers": headers,
            "host": headers._get("Host"), "body": _ctx_str(hc, "body", "context.http_context"),
            "proto": "HTTP/1.1", "client": "",
        }
    fields = {}
    if kc is not None:
        fields["KafkaTopic"] = _ctx_str(kc, "topic", "context.kafka_context")
        fields["KafkaPayload"] = _ctx_str(kc, "payload", "context.kafka_context")
    if ac is not None:
        rk = _ctx_str(ac, "routing_key", "context.amqp_context")
        fields["AMQPExchange"] = _ctx_str(ac, "exchange", "context.amqp_context")
        fields["AMQPRoutingKey"] = rk
        fields["AMQPQueue"] = _ctx_str(ac, "queue", "context.amqp_context") or rk
        fields["AMQPPayload"] = _ctx_str(ac, "payload", "context.amqp_context")
    if gc is not None:
        gh = GoValues()
        for k, v in _ctx_headers(gc, "headers", "context.grpc_context"):
            gh.add(k, v)
        fields["GRPCService"] = _ctx_str(gc, "service", "context.grpc_context")
        fields["GRPCMethod"] = _ctx_str(gc, "method", "context.grpc_context")
        fields["GRPCPayload"] = _ctx_str(gc, "payload", "context.grpc_context")
        fields["GRPCHeader"] = gh

    # Channel matching.
    passed = False
    for ch in usable:
        if ch == "http":
            p = b.match(req["method"], req["path"])
            if p is not None:
                passed = True
                params = p
                route = b.http[2]
        elif ch == "kafka":
            passed = passed or b.kafka == fields["KafkaTopic"]
        elif ch == "amqp":
            ex, rk, q = b.amqp
            passed = passed or (ex == fields["AMQPExchange"] and rk == fields["AMQPRoutingKey"]
                                and q == fields["AMQPQueue"])
        elif ch == "grpc":
            passed = passed or b.grpc == (fields["GRPCService"].strip(),
                                          fields["GRPCMethod"].strip())
    if not passed:
        return {"expect_passed": False, "actions_performed": []}

    if req is not None:
        ctx = app.build_context(req, params, route, b.values)
        for k, v in fields.items():
            ctx.fields[k] = v
    else:
        ctx = app.message_context(b.values, **fields)

    if b.condition == "":
        rendered, cond_ok = "", True
    else:
        try:
            rendered = app.render(b.condition, ctx)
        except Exception as e:
            log("debug", "condition render failed", key=b.key, err=str(e))
            rendered = ""
        cond_ok = rendered == "true"
    if not cond_ok:
        return {"expect_passed": True, "condition_passed": False,
                "condition_rendered": rendered, "actions_performed": []}

    performed = []
    for kind, arg in b.actions:
        if kind == "reply_http":
            status, headers, body, binary, bname = arg
            try:
                out_headers = []
                for k, v in headers:
                    out_headers.append((gotemplate.canonical_header_key(k), app.render(v, ctx)))
                out_body = binary if binary is not None else app.render(body, ctx).encode("utf-8")
            except Exception as e:
                log("error", "failed to render reply_http", key=b.key, err=str(e))
                status = 500
                out_headers = [("Content-Type", "application/json; charset=UTF-8")]
                out_body = b'{"message":"Internal Server Error"}\n'
            hmap = {}
            for k, v in out_headers:
                if k.lower() == "content-length":
                    continue
                hmap[k] = v
            ct = None
            for k, v in hmap.items():
                if k.lower() == "content-type":
                    ct = v
            if ct is None:
                ct = "application/octet-stream" if binary is not None else "application/json"
                hmap["Content-Type"] = ct
            if binary is not None and bname and \
                    not any(k.lower() == "content-disposition" for k in hmap):
                hmap["Content-Disposition"] = 'inline; filename="%s"' % bname
            hmap["Content-Length"] = str(len(out_body))
            performed.append({"reply_http_action_performed": {
                "status_code": str(status), "content_type": ct,
                "body": out_body.decode("utf-8", "replace"), "headers": hmap}})
        elif kind == "publish_kafka":
            topic, payload = arg
            try:
                out_topic = app.render(topic, ctx).strip()
                out = app.render(payload, ctx)
            except Exception as e:
                log("error", "failed to render publish_kafka", key=b.key, err=str(e))
                continue
            performed.append({"publish_kafka_action_performed": {
                "topic": out_topic, "payload": out}})
    return {"expect_passed": True, "condition_passed": True,
            "condition_rendered": rendered, "actions_performed": performed}


def _env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "t", "yes", "y", "on")


def main():
    set_log_level(os.environ.get("HM_LOG_LEVEL", "info"))
    templates_dir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("HM_HTTP_PORT", "9999"))
    except ValueError:
        log("error", "invalid HM_HTTP_PORT", value=os.environ.get("HM_HTTP_PORT"))
        return 1
    admin_enabled = _env_bool("HM_ADMIN_HTTP_ENABLED", True)
    admin_host = os.environ.get("HM_ADMIN_HTTP_HOST", "0.0.0.0")
    try:
        admin_port = int(os.environ.get("HM_ADMIN_HTTP_PORT", "9998"))
    except ValueError:
        log("error", "invalid HM_ADMIN_HTTP_PORT", value=os.environ.get("HM_ADMIN_HTTP_PORT"))
        return 1
    try:
        load_mocks(templates_dir)  # filesystem mocks must be valid on their own
    except LoadError as e:
        log("error", "failed to load mocks", err=str(e))
        return 1
    store = make_store(templates_dir)
    messaging.BUS.start(
        log,
        lambda topic, payload: Handler.app.handle_kafka(topic, payload),
        lambda ex, rk, q, payload: Handler.app.handle_amqp(ex, rk, q, payload))
    Handler.cors = _env_bool("HM_CORS_ENABLED", False)
    manager = Manager(templates_dir, store, _env_bool("HM_TEMPLATES_DIR_HOT_RELOAD", True),
                      [getattr(store, "path", None)])
    try:
        app = manager.reload(force=True)
    except LoadError as e:
        log("error", "failed to load mocks", err=str(e))
        return 1
    log("info", "mocks loaded", count=len(app.mocks), dir=templates_dir)
    for m in app.behaviors:
        log("debug", "registered behavior", key=m.key, method=m.http[0], path=m.http[2])
    grpc_enabled = _env_bool("HM_GRPC_ENABLED", False)
    if grpc_enabled:
        grpc_host = os.environ.get("HM_GRPC_HOST", "0.0.0.0") or "0.0.0.0"
        try:
            grpc_port = int(os.environ.get("HM_GRPC_PORT", "50051") or "50051")
        except ValueError:
            log("error", "invalid HM_GRPC_PORT", value=os.environ.get("HM_GRPC_PORT"))
            return 1
        desc_paths = os.environ.get("HM_GRPC_DESCRIPTOR_SET_PATHS", "")
        desc_state = {"desc": None}
        desc_lock = threading.Lock()

        def get_desc():
            with desc_lock:
                if desc_state["desc"] is None:
                    desc_state["desc"] = grpcmock.load_descriptors(desc_paths, templates_dir)
                return desc_state["desc"]
        if app.uses_grpc() or desc_paths.strip():
            try:
                get_desc()
            except grpcmock.DescriptorError as e:
                if app.uses_grpc():
                    log("error", "failed to load grpc descriptors", err=str(e))
                    return 1
                log("warn", "failed to load grpc descriptors", err=str(e))
            if desc_state["desc"] is not None:
                for m in app.grpc_behaviors:
                    if desc_state["desc"].method(*m.grpc) is None:
                        log("warn", "grpc method not found in descriptors", key=m.key,
                            service=m.grpc[0], method=m.grpc[1])
    try:
        server = Server((host, port), Handler)
    except OSError as e:
        log("error", "failed to start http server", err=str(e), host=host, port=port)
        return 1
    servers = [server]
    grpc_server = None
    if grpc_enabled:
        try:
            grpc_server = grpcmock.GRPCServer(
                grpc_host, grpc_port,
                lambda svc, meth, payload, hdrs: Handler.app.handle_grpc(svc, meth, payload, hdrs),
                get_desc, log)
            grpc_server.start()
        except Exception as e:
            log("error", "failed to start grpc server", err=str(e), host=grpc_host, port=grpc_port)
            server.server_close()
            return 1
        log("info", "starting grpc server", host=grpc_host, port=grpc_port)
    if admin_enabled:
        AdminHandler.manager = manager
        try:
            admin = Server((admin_host, admin_port), AdminHandler)
        except OSError as e:
            log("error", "failed to start admin http server", err=str(e),
                host=admin_host, port=admin_port)
            server.server_close()
            return 1
        servers.append(admin)
        threading.Thread(target=admin.serve_forever, kwargs={"poll_interval": 0.2},
                         daemon=True).start()
        log("info", "starting admin http server", host=admin_host, port=admin_port)
    threading.Thread(target=manager.reload_loop, args=(0.5,), daemon=True).start()

    def stop(signum, frame):
        for s in servers:
            threading.Thread(target=s.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log("info", "starting http server", host=host, port=port)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        for s in servers:
            s.server_close()
        if grpc_server is not None:
            grpc_server.stop()
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "omctl":
        import omctl
        sys.exit(omctl.main(sys.argv[2:]))
    sys.exit(main())
