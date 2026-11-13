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

helpers.register(gotemplate.FUNCS)

_redis = None


def _redis_backend():
    global _redis
    if _redis is None:
        _redis = redisstore.make_backend(os.environ.get("HM_REDIS_TYPE", "memory"),
                                         os.environ.get("HM_REDIS_URL", "redis://redis:6379"))
    return _redis


def redis_do(command, *args):
    cmd = gotemplate.strval(command)
    sargs = [gotemplate.strval(a) for a in args]
    try:
        v = _redis_backend().do(cmd, *sargs)
    except Exception as e:
        log("error", "redisDo failed", command=cmd, err=str(e))
        return ""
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


class Behavior(object):
    def _load_body_file(self, rel, templates_dir):
        path = rel if os.path.isabs(rel) else os.path.join(templates_dir or ".", rel)
        try:
            with open(path, "rb") as f:
                return f.read().decode("utf-8", "replace")
        except OSError as e:
            raise LoadError("mock %r: failed to read body_from_file %s: %s" % (self.key, path, e))

    def __init__(self, raw, source, templates_dir=None):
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
                self.actions.append(("reply_http", (status, headers, body)))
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
                self.actions.append(("send_http", (url, method, headers, body)))
            if not any(k in a for k in ("reply_http", "sleep", "redis", "send_http", "order")):
                log("warn", "unsupported action ignored", key=self.key,
                    action=",".join(str(k) for k in a.keys()))
        if replies > 1:
            raise LoadError("mock %r: more than one reply_http action" % self.key)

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


def load_mocks(templates_dir):
    raw_items = []
    if not os.path.isdir(templates_dir):
        log("warn", "templates dir not found", dir=templates_dir)
    else:
        for path in _walk_files(templates_dir):
            try:
                with open(path, "rb") as f:
                    docs = list(yaml.safe_load_all(f))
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
        mocks.append(Behavior(merged, path, templates_dir))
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
        })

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

    def execute(self, b, ctx):
        response = None
        for kind, arg in b.actions:
            if kind == "sleep":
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
            elif kind == "reply_http":
                status, headers, body = arg
                try:
                    out_headers = []
                    for k, v in headers:
                        out_headers.append((gotemplate.canonical_header_key(k), self.render(v, ctx)))
                    out_body = self.render(body, ctx).encode("utf-8")
                except TemplateError as e:
                    log("error", "failed to render reply_http", key=b.key, err=str(e))
                    return (500, [("Content-Type", "application/json; charset=UTF-8")],
                            b'{"message":"Internal Server Error"}\n', b.key)
                if not any(k.lower() == "content-type" for k, _ in out_headers):
                    out_headers.insert(0, ("Content-Type", "application/json"))
                response = (status, out_headers, out_body, b.key)
        if response is None:
            response = (200, [], b"", b.key)
        return response

    def send_http(self, b, ctx, arg):
        url, method, headers, body = arg
        try:
            out_url = self.render(url, ctx).strip()
            out_headers = [(k, self.render(v, ctx)) for k, v in headers]
            out_body = self.render(body, ctx)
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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""
    app = None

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


def main():
    set_log_level(os.environ.get("HM_LOG_LEVEL", "info"))
    templates_dir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("HM_HTTP_PORT", "9999"))
    except ValueError:
        log("error", "invalid HM_HTTP_PORT", value=os.environ.get("HM_HTTP_PORT"))
        return 1
    try:
        mocks = load_mocks(templates_dir)
    except LoadError as e:
        log("error", "failed to load mocks", err=str(e))
        return 1
    app = App(mocks)
    log("info", "mocks loaded", count=len(mocks), dir=templates_dir)
    for m in app.behaviors:
        log("debug", "registered behavior", key=m.key, method=m.http[0], path=m.http[2])
    Handler.app = app
    try:
        server = Server((host, port), Handler)
    except OSError as e:
        log("error", "failed to start http server", err=str(e), host=host, port=port)
        return 1

    def stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log("info", "starting http server", host=host, port=port)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
