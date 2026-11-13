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
                else:
                    log.warn("unsupported action ignored", key=key, action=name)
            for act in self.actions[start:]:
                ordered.append((order, len(ordered), act))
        ordered.sort(key=lambda t: (t[0], t[1]))
        self.actions = [act for _, _, act in ordered]

    def is_http(self):
        return self.method is not None or self.path is not None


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
            with open(fpath, "rb") as fh:
                body = fh.read().decode("utf-8", "replace")
        except OSError as e:
            raise ConfigError("%s: %s: cannot read body_from_file %r: %s" % (source, key, bff, e))
    return {
        "status_code": sc,
        "headers": [(str(k), _tpl_str(v)) for k, v in headers.items()],
        "body": body,
    }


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
            with open(fpath, "rb") as fh:
                body = fh.read().decode("utf-8", "replace")
        except OSError as e:
            raise ConfigError("%s: %s: cannot read body_from_file %r: %s" % (source, key, bff, e))
    return {
        "url": _tpl_str(url),
        "method": str(method).upper(),
        "headers": [(str(k), _tpl_str(v)) for k, v in headers.items()],
        "body": body,
    }


def do_send_http(spec, ctx, key):
    url = safe_render(spec["url"], ctx, "send_http.url", key).strip()
    headers = []
    for k, v in spec["headers"]:
        val = safe_render(v, ctx, "send_http.header " + k, key)
        headers.append((k, val.replace("\r", " ").replace("\n", " ")))
    body = safe_render(spec["body"], ctx, "send_http.body", key).encode("utf-8")
    method = spec["method"]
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
        status, headers, body = None, [], b""
        for kind, spec in b.actions:
            if kind == "sleep":
                if spec > 0:
                    time.sleep(spec)
            elif kind == "redis":
                for i, item in enumerate(spec):
                    safe_render(item, ctx, "redis[%d]" % i, b.key)
            elif kind == "send_http":
                do_send_http(spec, ctx, b.key)
            elif kind == "reply_http":
                status = spec["status_code"]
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
        return status, headers, body

    def send_reply(self, status, headers, body):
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


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    tdir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    port_s = os.environ.get("HM_HTTP_PORT", "9999")
    try:
        port = int(port_s)
    except ValueError:
        log.error("invalid HM_HTTP_PORT", value=port_s)
        return 1
    try:
        fs_raws = load_raws(tdir)
        build_behaviors(fs_raws, tdir, apply=False, quiet=True)
    except ConfigError as e:
        log.error("invalid mock definitions", error=str(e))
        return 1
    import redisstore
    redisstore.get_client()
    log.info("redis backend ready", type=os.environ.get("HM_REDIS_TYPE", "memory"))
    import admin
    manager = admin.MockManager(sys.modules[__name__], fs_raws, tdir, Handler)
    manager.reload(force=True)
    manager.start_background_reload()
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
