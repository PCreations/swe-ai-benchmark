"""hmock - a YAML driven mock server (HTTP).

Run with:  python hmock.py
"""
import datetime
import errno
import hashlib
import json
import os
import re
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gotemplate import TemplateError, render, set_templates
import helpers  # noqa: F401  (registers extra template functions)
import redisstore
import brokers
import grpcmock

# --------------------------------------------------------------------- logging

_LEVELS = {"debug": 10, "info": 20, "warn": 30, "warning": 30, "error": 40,
           "fatal": 50, "panic": 60}
_log_lock = threading.Lock()
_log_threshold = 20


def configure_logging(level):
    global _log_threshold
    _log_threshold = _LEVELS.get((level or "info").strip().lower(), 20)


def log(level, msg, **fields):
    if _LEVELS[level] < _log_threshold:
        return
    rec = {"level": level, "msg": msg,
           "time": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    rec.update(fields)
    line = json.dumps(rec, default=str, ensure_ascii=False)
    data = (line + "\n").encode("utf-8", "replace")
    with _log_lock:
        # Structured logs go to both standard streams so that consumers
        # reading either one (Go loggers default to stderr) see them; when
        # both streams share one file descriptor, write only once.
        streams = [sys.stdout]
        if not _same_stream():
            streams.append(sys.stderr)
        for stream in streams:
            w = _writer_for(stream)
            if w is not None:
                w.write(data)
                continue
            try:
                stream.flush()
                buf = getattr(stream, "buffer", None)
                if buf is not None:
                    buf.write(data)
                    buf.flush()
                else:
                    stream.write(data.decode("utf-8"))
                    stream.flush()
            except (OSError, ValueError, AttributeError):
                pass


class _PipeWriter:
    """Writes log lines to a pipe without ever blocking the caller.

    Lines are written immediately when the pipe has room. When the reader
    does not keep up (or never reads that stream at all), the remaining
    data is handed to a background thread, so a full pipe can never stall
    request handling or broker consumers."""

    MAX_PENDING = 20000

    def __init__(self, fd):
        self.fd = fd
        self.pending = []
        self.cond = threading.Condition()
        self.thread = None

    def write(self, data):
        with self.cond:
            if not self.pending:
                try:
                    n = os.write(self.fd, data)
                except BlockingIOError:
                    n = 0
                except OSError:
                    return
                if n >= len(data):
                    return
                data = data[n:]
            if len(self.pending) >= self.MAX_PENDING:
                return  # reader gone: drop instead of growing forever
            self.pending.append(data)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
            self.cond.notify()

    def _run(self):
        import select
        while True:
            with self.cond:
                while not self.pending:
                    self.cond.wait()
                data = self.pending[0]
            try:
                select.select([], [self.fd], [], 0.5)
                n = os.write(self.fd, data)
            except BlockingIOError:
                continue
            except (OSError, ValueError):
                with self.cond:
                    self.pending.clear()
                    self.cond.notify_all()
                continue
            with self.cond:
                if n >= len(data):
                    self.pending.pop(0)
                else:
                    self.pending[0] = data[n:]
                self.cond.notify_all()

    def drain(self, timeout):
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.pending and time.monotonic() < deadline:
                self.cond.wait(0.05)


_WRITERS = {}


def _writer_for(stream):
    """A non-blocking pipe writer for `stream` when it is a pipe, else None."""
    try:
        fd = stream.fileno()
    except (OSError, ValueError, AttributeError):
        return None
    if fd in _WRITERS:
        return _WRITERS[fd]
    w = None
    try:
        import stat
        if stat.S_ISFIFO(os.fstat(fd).st_mode):
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
            os.set_blocking(fd, False)
            w = _PipeWriter(fd)
    except (OSError, ValueError, AttributeError):
        w = None
    _WRITERS[fd] = w
    return w


def _drain_logs():
    for w in list(_WRITERS.values()):
        if w is not None:
            w.drain(2.0)


import atexit  # noqa: E402

atexit.register(_drain_logs)


_SAME_STREAM = []


def _same_stream():
    if not _SAME_STREAM:
        try:
            a = os.fstat(sys.stdout.fileno())
            b = os.fstat(sys.stderr.fileno())
            same = (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
        except (OSError, ValueError, AttributeError):
            same = False
        _SAME_STREAM.append(same)
    return _SAME_STREAM[0]


# --------------------------------------------------------------------- durations

_DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
              "s": 1.0, "m": 60.0, "h": 3600.0}
_DUR_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")


def parse_duration(value):
    """Parse a Go-style duration into seconds."""
    if isinstance(value, bool):
        raise ValueError("invalid duration %r" % value)
    if isinstance(value, (int, float)):
        return float(value) * 1e-9  # bare numbers are nanoseconds, as in Go
    s = str(value).strip()
    if s in ("0", "+0", "-0"):
        return 0.0
    sign = 1.0
    if s[:1] in "+-":
        sign = -1.0 if s[0] == "-" else 1.0
        s = s[1:]
    if not s:
        raise ValueError("invalid duration %r" % value)
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise ValueError("invalid duration %r" % value)
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    return sign * total


# --------------------------------------------------------------------- mocks


class MockError(Exception):
    pass


class Behavior:
    def __init__(self, raw, source, templates_dir="."):
        self.raw = raw
        self.source = source
        self.key = raw.get("key")
        self.kind = raw.get("kind") or "Behavior"
        expect = raw.get("expect") or {}
        if not isinstance(expect, dict):
            raise MockError("expect must be a mapping")
        http = expect.get("http")
        self.http = None
        if http is not None:
            if not isinstance(http, dict):
                raise MockError("expect.http must be a mapping")
            method = str(http.get("method") or "").upper()
            path = str(http.get("path") or "")
            self.http = (method, path, compile_path(path))
        self.kafka = parse_expect_kafka(expect.get("kafka"))
        self.amqp = parse_expect_amqp(expect.get("amqp"))
        self.grpc = parse_expect_grpc(expect.get("grpc"))
        cond = expect.get("condition")
        if cond is None:
            cond = ""
        elif isinstance(cond, bool):
            cond = "true" if cond else "false"
        self.condition = str(cond)
        actions = raw.get("actions") or []
        if not isinstance(actions, list):
            raise MockError("actions must be a list")
        values = raw.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise MockError("values of %r must be a mapping" % self.key)
        self.values = values
        ordered = []  # (order, index, action)
        replies = 0
        for a in actions:
            if not isinstance(a, dict):
                raise MockError("each action must be a mapping")
            order = a.get("order", 0)
            if order is None:
                order = 0
            if isinstance(order, bool) or not isinstance(order, (int, float, str)):
                raise MockError("action order of %r must be an integer" % self.key)
            try:
                order = int(order)
            except (TypeError, ValueError):
                raise MockError("action order of %r must be an integer" % self.key)
            for name, spec in a.items():
                if name == "reply_http":
                    replies += 1
                    act = ("reply_http", parse_reply(spec, templates_dir))
                elif name == "sleep":
                    if not isinstance(spec, dict) or "duration" not in spec:
                        raise MockError("sleep.duration is required")
                    try:
                        dur = parse_duration(spec["duration"])
                    except ValueError as e:
                        raise MockError(str(e))
                    act = ("sleep", dur)
                elif name == "redis":
                    if spec is None:
                        spec = []
                    if isinstance(spec, (str, int, float, bool)):
                        spec = [spec]
                    if not isinstance(spec, list):
                        raise MockError("redis action must be a list of strings")
                    act = ("redis", [_scalar_str(x) for x in spec])
                elif name == "send_http":
                    act = ("send_http", parse_send_http(spec, templates_dir))
                elif name == "publish_kafka":
                    act = ("publish_kafka", parse_publish(spec, templates_dir, "publish_kafka",
                                                          ("topic",)))
                elif name == "publish_amqp":
                    act = ("publish_amqp", parse_publish(spec, templates_dir, "publish_amqp",
                                                         ("exchange", "routing_key")))
                elif name == "reply_grpc":
                    act = ("reply_grpc", parse_reply_grpc(spec, templates_dir))
                elif name == "order":
                    continue
                else:
                    log("warn", "unsupported action ignored", key=self.key, action=name)
                    continue
                ordered.append((order, len(ordered), act))
        if replies > 1:
            raise MockError("behavior %r has more than one reply_http action" % self.key)
        ordered.sort(key=lambda t: (t[0], t[1]))
        self.actions = [t[2] for t in ordered]


def parse_reply(spec, templates_dir="."):
    if not isinstance(spec, dict):
        raise MockError("reply_http must be a mapping")
    if "status_code" not in spec:
        raise MockError("reply_http.status_code is required")
    try:
        status = int(spec["status_code"])
    except (TypeError, ValueError):
        raise MockError("reply_http.status_code must be an integer")
    headers = spec.get("headers") or {}
    if not isinstance(headers, dict):
        raise MockError("reply_http.headers must be a mapping")
    headers = {str(k): _scalar_str(v) for k, v in headers.items()}
    body = spec.get("body")
    body = "" if body is None else _scalar_str(body)
    body_file = spec.get("body_from_file")
    if body == "" and body_file not in (None, ""):
        body = _read_body_file(templates_dir, str(body_file))
    binary, binary_name, _ = _binary_spec(spec, body, templates_dir, "reply_http")
    return {"status_code": status, "headers": headers, "body": body,
            "binary": binary, "binary_name": binary_name}


def parse_send_http(spec, templates_dir="."):
    if not isinstance(spec, dict):
        raise MockError("send_http must be a mapping")
    url = spec.get("url")
    if url is None or _scalar_str(url).strip() == "":
        raise MockError("send_http.url is required")
    method = spec.get("method")
    if method is None or _scalar_str(method).strip() == "":
        # Go's http.NewRequest treats an empty method as GET.
        method = "GET"
    headers = spec.get("headers") or {}
    if not isinstance(headers, dict):
        raise MockError("send_http.headers must be a mapping")
    headers = {str(k): _scalar_str(v) for k, v in headers.items()}
    body = spec.get("body")
    body = "" if body is None else _scalar_str(body)
    body_file = spec.get("body_from_file")
    if body == "" and body_file not in (None, ""):
        body = _read_body_file(templates_dir, str(body_file), "send_http")
    binary, binary_name, binary_path = _binary_spec(spec, body, templates_dir, "send_http")
    return {"url": _scalar_str(url), "method": _scalar_str(method).strip().upper(),
            "headers": headers, "body": body, "binary": binary,
            "binary_name": binary_name, "binary_path": binary_path}


def parse_expect_kafka(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise MockError("expect.kafka must be a mapping")
    topic = _scalar_str(spec.get("topic") if spec.get("topic") is not None else "").strip()
    if topic == "":
        raise MockError("expect.kafka.topic is required")
    return {"topic": topic}


def parse_expect_grpc(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise MockError("expect.grpc must be a mapping")
    out = {}
    for f in ("service", "method"):
        v = spec.get(f)
        out[f] = "" if v is None else _scalar_str(v).strip()
        if out[f] == "":
            raise MockError("expect.grpc.%s is required" % f)
    out["service"] = out["service"].lstrip(".")
    return out


def parse_reply_grpc(spec, templates_dir="."):
    if not isinstance(spec, dict):
        raise MockError("reply_grpc must be a mapping")
    payload = spec.get("payload")
    payload = "" if payload is None else _scalar_str(payload)
    pfile = spec.get("payload_from_file")
    if payload == "" and pfile not in (None, ""):
        payload = _read_body_file(templates_dir, _scalar_str(pfile), "reply_grpc",
                                  "payload_from_file")
    elif payload == "" and "payload" not in spec:
        raise MockError("reply_grpc.payload or reply_grpc.payload_from_file is required")
    headers = spec.get("headers") or {}
    if not isinstance(headers, dict):
        raise MockError("reply_grpc.headers must be a mapping")
    headers = {str(k): _scalar_str(v) for k, v in headers.items()}
    return {"payload": payload, "headers": headers}


def parse_expect_amqp(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise MockError("expect.amqp must be a mapping")
    out = {}
    for f in ("exchange", "routing_key", "queue"):
        v = spec.get(f)
        out[f] = "" if v is None else _scalar_str(v).strip()
    if out["queue"] == "":
        out["queue"] = out["routing_key"]
    if out["queue"] == "":
        raise MockError("expect.amqp.queue or expect.amqp.routing_key is required")
    return out


def parse_publish(spec, templates_dir, action, required):
    if not isinstance(spec, dict):
        raise MockError("%s must be a mapping" % action)
    out = {}
    for f in required:
        v = spec.get(f)
        if v is None or _scalar_str(v).strip() == "":
            raise MockError("%s.%s is required" % (action, f))
        out[f] = _scalar_str(v)
    payload = spec.get("payload")
    payload = "" if payload is None else _scalar_str(payload)
    pfile = spec.get("payload_from_file")
    if payload == "":
        if pfile not in (None, ""):
            payload = _read_body_file(templates_dir, str(pfile), action, "payload_from_file")
        elif "payload" not in spec:
            raise MockError("%s.payload or %s.payload_from_file is required" % (action, action))
    out["payload"] = payload
    return out


def _binary_spec(spec, body, templates_dir, action):
    """Snapshot `body_from_binary_file` (used only when `body` is empty)."""
    rel = spec.get("body_from_binary_file")
    name = spec.get("binary_file_name")
    name = "" if name is None else _scalar_str(name)
    if body != "" or rel in (None, ""):
        return None, name, ""
    rel = _scalar_str(rel)
    path = rel if os.path.isabs(rel) else os.path.join(templates_dir, rel)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise MockError("%s.body_from_binary_file %r cannot be read: %s" % (action, rel, e))
    return data, name, rel


def _read_body_file(templates_dir, rel, action="reply_http", field="body_from_file"):
    """Load a snapshot of a body file, resolved relative to the templates dir."""
    path = rel if os.path.isabs(rel) else os.path.join(templates_dir, rel)
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError as e:
        raise MockError("%s.%s %r cannot be read: %s" % (action, field, rel, e))


def _scalar_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def compile_path(path):
    segs = path.strip("/").split("/") if path.strip("/") else []
    out = []
    for s in segs:
        if s.startswith(":") and len(s) > 1:
            out.append(("param", s[1:]))
        elif s == "*":
            out.append(("wild", "*"))
        else:
            out.append(("static", s))
    return out


def match_path(compiled, path):
    """Return dict of params if `path` matches the compiled route, else None."""
    segs = path.strip("/").split("/") if path.strip("/") else []
    params = {}
    for i, (kind, val) in enumerate(compiled):
        if kind == "wild":
            params["*"] = "/".join(segs[i:])
            return params
        if i >= len(segs):
            return None
        if kind == "param":
            if segs[i] == "":
                return None
            params[val] = urllib.parse.unquote(segs[i])
        elif urllib.parse.unquote(segs[i]) != val and segs[i] != val:
            return None
    if len(segs) != len(compiled):
        return None
    return params


def _tab_variants(text):
    """Yield tab-normalized versions of `text` for lenient YAML parsing."""
    lines = text.split("\n")
    # 1. every tab becomes a single space
    yield text.replace("\t", " ")
    # 2. leading tabs expand to 8-column tab stops, other tabs become spaces
    out = []
    for line in lines:
        stripped = line.lstrip(" \t")
        lead = line[:len(line) - len(stripped)]
        out.append(lead.expandtabs(8) + stripped.replace("\t", " "))
    yield "\n".join(out)
    # 3. a line indented with tabs continues the previous line: indent it
    #    deeper than the previous non-blank line
    out = []
    prev_indent = 0
    for line in lines:
        stripped = line.lstrip(" \t")
        lead = line[:len(line) - len(stripped)]
        if not stripped:
            out.append("")
            continue
        if "\t" in lead:
            indent = max(len(lead.expandtabs(8)), prev_indent + 2)
        else:
            indent = len(lead)
            prev_indent = indent
        out.append(" " * indent + stripped.replace("\t", " "))
    yield "\n".join(out)


_TPL_VALUE_RE = re.compile(r"^([ \t]*(?:-[ \t]+)?[^\s#'\"][^:#]*:[ \t]+)(\{\{.*)$")
_BLOCK_START_RE = re.compile(
    r"^[ \t]*(?:-[ \t]+)?(?:[^\s#'\"\-][^:#]*:[ \t]+|-[ \t]*)?[|>][0-9+\-]*[ \t]*(?:#.*)?$")
_KEY_ONLY_RE = re.compile(r"^([ \t]*(?:-[ \t]+)?[^\s#'\"\-][^:#]*:)[ \t]*$")


_FLOW_VALUE_RE = re.compile(r"^([ \t]*(?:-[ \t]+)?[^\s#'\"\-][^:#]*:[ \t]+)((?:\[|\{(?!\{)).*)$")


def _quote_flow_templates(text):
    """Turn flow-collection values ({...} / [...]) that embed unquoted
    template actions into single-quoted scalars (whitespace folded)."""
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\r")
        m = _FLOW_VALUE_RE.match(line)
        if not m:
            out.append(lines[i])
            i += 1
            continue
        prefix, value = m.group(1), m.group(2)
        parts = [value.strip(" \t")]
        depth = 0
        j = i
        while True:
            seg = lines[j].rstrip("\r") if j > i else value
            in_str = False
            k = 0
            while k < len(seg):
                ch = seg[k]
                if in_str:
                    if ch == "\\":
                        k += 1
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch in "{[":
                    depth += 1
                elif ch in "}]":
                    depth -= 1
                k += 1
            if depth <= 0 or j + 1 >= len(lines):
                break
            j += 1
            parts.append(lines[j].strip(" \t\r"))
        joined = " ".join(x for x in parts if x)
        if "{{" not in joined or depth > 0:
            out.append(lines[i])
            i += 1
            continue
        out.append(prefix + "'" + joined.replace("'", "''") + "'")
        i = j + 1
    return "\n".join(out)


def _quote_template_values(text):
    """Turn plain scalars that start with '{{' (which YAML would read as a
    flow mapping) into single-quoted scalars, folding continuation lines."""
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        bm = _BLOCK_START_RE.match(line.rstrip("\r"))
        if bm:
            # block scalar: its content lines are template text, keep as is
            base = len(line) - len(line.lstrip(" \t"))
            out.append(line)
            i += 1
            while i < len(lines):
                nxt = lines[i].rstrip("\r")
                stripped = nxt.lstrip(" \t")
                if stripped and len(nxt) - len(stripped) <= base \
                        and "\t" not in nxt[:len(nxt) - len(stripped)]:
                    break
                out.append(lines[i])
                i += 1
            continue
        m = _TPL_VALUE_RE.match(line.rstrip("\r"))
        if not m:
            # "key:" with the template starting on the following line
            km = _KEY_ONLY_RE.match(line.rstrip("\r"))
            if km and i + 1 < len(lines):
                nxt = lines[i + 1].rstrip("\r")
                stripped = nxt.lstrip(" \t")
                lead = nxt[:len(nxt) - len(stripped)]
                base = len(line) - len(line.lstrip(" \t"))
                if stripped.startswith("{{") and ("\t" in lead or len(lead) > base):
                    lines[i + 1] = km.group(1) + " " + stripped
                    i += 1
                    continue
            out.append(line)
            i += 1
            continue
        prefix, value = m.group(1), m.group(2)
        base = len(line) - len(line.lstrip(" \t"))
        parts = [value.strip(" \t")]
        i += 1
        while i < len(lines):
            nxt = lines[i].rstrip("\r")
            stripped = nxt.lstrip(" \t")
            lead = nxt[:len(nxt) - len(stripped)]
            if not stripped:
                # blank (possibly tab-only) line: keep folding when the next
                # non-blank line is still a continuation of this value
                j = i + 1
                while j < len(lines) and not lines[j].strip(" \t\r"):
                    j += 1
                if j < len(lines):
                    n2 = lines[j].rstrip("\r")
                    s2 = n2.lstrip(" \t")
                    l2 = n2[:len(n2) - len(s2)]
                    if "\t" in l2 or len(l2) > base:
                        i = j
                        continue
                break
            if "\t" in lead or len(lead) > base:
                parts.append(stripped.strip(" \t"))
                i += 1
                continue
            break
        joined = " ".join(p for p in parts if p)
        # a YAML comment after the last action is not part of the value
        last = joined.rfind("}}")
        if last != -1:
            cm = re.search(r"[ \t]#", joined[last + 2:])
            if cm:
                joined = joined[:last + 2 + cm.start()].rstrip(" \t")
        out.append(prefix + "'" + joined.replace("'", "''") + "'")
    return "\n".join(out)


def _yaml_candidates(text):
    yield text
    variants = list(_tab_variants(text)) if "\t" in text else []
    for v in variants:
        yield v
    if "{{" in text:
        yield _quote_template_values(text)
        for v in variants:
            yield _quote_template_values(v)
        yield _quote_template_values(_quote_flow_templates(text))
        for v in variants:
            yield _quote_template_values(_quote_flow_templates(v))


def _make_loader():
    """SafeLoader where only true/false are booleans (as in YAML 1.2 / Go):
    yes/no/on/off stay plain strings, e.g. `key: on`."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    resolvers = {}
    for ch, lst in yaml.SafeLoader.yaml_implicit_resolvers.items():
        resolvers[ch] = [(tag, rx) for tag, rx in lst
                         if tag != "tag:yaml.org,2002:bool"]
    Loader.yaml_implicit_resolvers = resolvers
    Loader.add_implicit_resolver(
        "tag:yaml.org,2002:bool",
        re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
        list("tTfF"))
    return Loader


_LOADER = None


def _load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    return parse_yaml_text(text)


def parse_yaml_text(text):
    import yaml
    global _LOADER
    if _LOADER is None:
        _LOADER = _make_loader()
    # PyYAML is stricter than YAML 1.2 about tab characters, and unquoted
    # values starting with '{{' look like flow mappings. Templates treat
    # tabs/newlines as spaces anyway, so retry with progressively more
    # lenient normalizations.
    docs = None
    first_err = None
    for variant in _yaml_candidates(text):
        try:
            docs = [d for d in yaml.load_all(variant, Loader=_LOADER) if d is not None]
            break
        except yaml.YAMLError as e:
            if first_err is None:
                first_err = e
    if docs is None:
        # Last resort: whitespace inside template actions ({{ ... }}) is
        # insignificant to the template engine, so collapse it (tabs, line
        # breaks, CR, NEL, ...) to single spaces and retry.
        collapsed = _collapse_action_whitespace(text)
        if collapsed != text:
            for variant in _yaml_candidates(collapsed):
                try:
                    docs = [d for d in yaml.load_all(variant, Loader=_LOADER)
                            if d is not None]
                    break
                except yaml.YAMLError:
                    pass
    if docs is None:
        docs = _load_with_placeholders(text)
    if docs is None:
        raise first_err
    items = []
    for d in docs:
        if isinstance(d, list):
            items.extend(d)
        else:
            items.append(d)
    return items


_ACTION_RE = re.compile(r"\{\{(.*?)\}\}", re.S)
_WS_RUN_RE = re.compile(r"[\s\x85\u2028\u2029]+")


_DQ_ESCAPES = {"\\": "\\", '"': '"', "t": "\t", "n": "\n", "r": "\r", "/": "/",
               "0": "\0", " ": " ", "\t": "\t", "a": "\a", "b": "\b", "e": "\x1b",
               "f": "\f", "v": "\v"}


def _yaml_dq_unescape(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in _DQ_ESCAPES:
            out.append(_DQ_ESCAPES[s[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


_VALUE_QUOTE_RE = re.compile(r"""^[ \t]*(?:-[ \t]+)?(?:[^'"#\s][^#]*?:[ \t]+)?(['"])""")


def _load_with_placeholders(text):
    """Last resort: hide every template action from the YAML parser behind
    an opaque token, parse, then put the actions back into the strings."""
    import yaml
    if "{{" not in text:
        return None
    actions = {}
    out = []
    pos = 0
    for m in _ACTION_RE.finditer(text):
        out.append(text[pos:m.start()])
        raw = m.group(0)
        line_start = text.rfind("\n", 0, m.start()) + 1
        qm = _VALUE_QUOTE_RE.match(text[line_start:m.start()])
        if qm and qm.group(1) == "'":
            raw = raw.replace("''", "'")
        elif qm and qm.group(1) == '"':
            raw = _yaml_dq_unescape(raw)
        # line breaks inside an action are insignificant whitespace
        raw = re.sub("[ \t]*[\r\n\x85\u2028\u2029]+[ \t]*", " ", raw)
        token = "HMTPLX%dX" % len(actions)
        while token in text:
            token += "Q"
        actions[token] = raw
        out.append(token)
        pos = m.end()
    out.append(text[pos:])
    hidden = "".join(out)
    if not actions:
        return None
    tok_re = re.compile("|".join(re.escape(t) for t in
                                 sorted(actions, key=len, reverse=True)))

    def restore(v):
        if isinstance(v, str):
            return tok_re.sub(lambda mm: actions[mm.group(0)], v)
        if isinstance(v, list):
            return [restore(x) for x in v]
        if isinstance(v, dict):
            return {restore(k): restore(x) for k, x in v.items()}
        return v

    for variant in _yaml_candidates(hidden):
        try:
            docs = [d for d in yaml.load_all(variant, Loader=_LOADER) if d is not None]
        except yaml.YAMLError:
            continue
        return [restore(d) for d in docs]
    return None


def _collapse_action_whitespace(text):
    def repl(m):
        inner = m.group(1)
        lead = "-" if inner.startswith("-") and inner[1:2].isspace() else ""
        trail = "-" if inner.endswith("-") and inner[-2:-1].isspace() else ""
        core = inner[len(lead):len(inner) - len(trail)]
        core = _WS_RUN_RE.sub(" ", core).strip(" ")
        return "{{" + lead + " " + core + " " + trail + "}}"
    return _ACTION_RE.sub(repl, text)


def read_fs_mocks(templates_dir):
    """Return [(raw, source)] for every mock definition under templates_dir."""
    files = []
    if os.path.isdir(templates_dir):
        for root, dirs, names in os.walk(templates_dir, followlinks=True):
            dirs.sort()
            for n in sorted(names):
                if n.lower().endswith((".yaml", ".yml")):
                    files.append(os.path.join(root, n))
    else:
        log("warn", "templates directory not found", templates_dir=templates_dir)
    entries = []
    for path in files:
        try:
            items = _load_yaml(path)
        except Exception as e:
            raise MockError("failed to parse %s: %s" % (path, e))
        for raw in items:
            check_raw(raw, path)
            entries.append((raw, path))
    return entries


def check_raw(raw, source):
    if not isinstance(raw, dict):
        raise MockError("mock in %s must be a mapping" % source)
    key = raw.get("key")
    if not isinstance(key, str) or not key.strip():
        raise MockError("mock in %s has a missing or empty key" % source)
    _validate_fields(raw, source)


def build_mocks(entries, templates_dir):
    """Merge [(raw, source)] (last loaded wins) into behaviors.

    Returns (behaviors, templates, active) where `active` is the list of raw
    definitions effectively in use, in load order."""
    ordered = []  # list of keys in load order
    by_key = {}  # key -> (raw, source)
    for raw, source in entries:
        key = raw["key"]
        if key in by_key:
            log("warn", "mock key overridden", key=key,
                previous=by_key[key][1], current=source)
        else:
            ordered.append(key)
        by_key[key] = (raw, source)

    templates = {}
    for key in ordered:
        raw, _ = by_key[key]
        if _kind_of(raw) == "Template":
            templates[key] = raw["template"]

    resolved = {}
    behaviors = []
    for key in ordered:
        raw, path = by_key[key]
        if _kind_of(raw) == "Template":
            continue
        merged = _resolve(key, by_key, resolved, ())
        behaviors.append(Behavior(merged, path, templates_dir))
    return behaviors, templates, [by_key[k][0] for k in ordered]


def load_mocks(templates_dir):
    behaviors, templates, _ = build_mocks(read_fs_mocks(templates_dir), templates_dir)
    set_templates(templates)
    return behaviors


KINDS = ("Behavior", "Template", "AbstractBehavior")
ALLOWED_FIELDS = {
    "Behavior": {"key", "kind", "extend", "expect", "actions", "values"},
    "AbstractBehavior": {"key", "kind", "expect", "actions", "values"},
    "Template": {"key", "kind", "template"},
}


def _kind_of(raw):
    return raw.get("kind") or "Behavior"


def _validate_fields(raw, path):
    key = raw.get("key")
    kind = _kind_of(raw)
    if kind not in KINDS:
        raise MockError("mock %r in %s has unsupported kind %r" % (key, path, kind))
    extra = sorted(str(f) for f in raw if f not in ALLOWED_FIELDS[kind])
    if extra:
        raise MockError("mock %r (%s) in %s has fields not allowed: %s"
                        % (key, kind, path, ", ".join(extra)))
    if kind == "Template":
        if not isinstance(raw.get("template"), str):
            raise MockError("template %r in %s must define a string template" % (key, path))
    if kind == "Behavior" and "extend" in raw:
        ext = raw.get("extend")
        if ext is not None and not isinstance(ext, str):
            raise MockError("extend of %r in %s must be a string" % (key, path))


def _is_zero(v):
    return v is None or v == "" or v == {} or v == [] or v is False or v == 0


def _merge_expect(parent, child):
    if not isinstance(parent, dict) or not isinstance(child, dict):
        return child if not _is_zero(child) else parent
    out = dict(parent)
    for k, v in child.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge_expect(out[k], v)
        elif not _is_zero(v) or k not in out:
            out[k] = v
    return out


def _merge(parent, child):
    out = {}
    for k in set(parent) | set(child):
        if k in ("extend",):
            continue
        p, c = parent.get(k), child.get(k)
        if k == "values":
            pv = p if isinstance(p, dict) else {}
            if c is not None and not isinstance(c, dict):
                out[k] = c  # invalid; reported when the behavior is built
            else:
                merged = dict(pv)
                merged.update(c or {})
                out[k] = merged
        elif k == "actions":
            pa = p if isinstance(p, list) else ([] if p is None else p)
            ca = c if isinstance(c, list) else ([] if c is None else c)
            if not isinstance(pa, list) or not isinstance(ca, list):
                out[k] = ca if not isinstance(ca, list) else pa
            else:
                out[k] = list(pa) + list(ca)
        elif k == "expect":
            if p is None:
                out[k] = c
            elif c is None:
                out[k] = p
            else:
                out[k] = _merge_expect(p, c)
        else:
            out[k] = c if not _is_zero(c) else p
    return out


def _require_complete(raw, path):
    """A Behavior whose extension was skipped is validated with only its own
    fields: it must define its HTTP expectation and at least one action."""
    key = raw.get("key")
    expect = raw.get("expect")
    http = expect.get("http") if isinstance(expect, dict) else None
    has_msg = isinstance(expect, dict) and (isinstance(expect.get("kafka"), dict)
                                            or isinstance(expect.get("amqp"), dict)
                                            or isinstance(expect.get("grpc"), dict))
    if not has_msg and (not isinstance(http, dict) or not str(http.get("method") or "").strip()
                        or not str(http.get("path") or "").strip()):
        raise MockError("behavior %r in %s: expect.http.method and expect.http.path "
                        "are required (extended mock not found)" % (key, path))
    actions = raw.get("actions")
    if not isinstance(actions, list) or not actions:
        raise MockError("behavior %r in %s: actions are required "
                        "(extended mock not found)" % (key, path))


def _resolve(key, by_key, resolved, chain):
    """Return the raw definition of `key` with its `extend` chain merged in."""
    if key in resolved:
        return resolved[key]
    raw, path = by_key[key]
    parent_key = raw.get("extend") if _kind_of(raw) == "Behavior" else None
    if parent_key:
        if key in chain:
            raise MockError("circular extend involving %r" % key)
        if parent_key not in by_key:
            log("warn", "extended mock not found, extension skipped",
                key=key, extend=parent_key, source=path)
            result = {k: v for k, v in raw.items() if k != "extend"}
            _require_complete(result, path)
        else:
            praw, ppath = by_key[parent_key]
            pkind = _kind_of(praw)
            if pkind == "Template":
                raise MockError("mock %r cannot extend template %r" % (key, parent_key))
            if parent_key in chain or parent_key == key:
                raise MockError("circular extend involving %r" % key)
            parent = _resolve(parent_key, by_key, resolved, chain + (key,))
            result = _merge(parent, raw)
            result["kind"] = _kind_of(raw)
            result["key"] = key
    else:
        result = {k: v for k, v in raw.items() if k != "extend"}
    resolved[key] = result
    return result


# --------------------------------------------------------------------- request context


class HTTPHeader:
    """Go-like http.Header with a case-insensitive Get."""

    def __init__(self, pairs):
        self._h = {}
        for k, v in pairs:
            self._h.setdefault(self._canon(k), []).append(v)

    @staticmethod
    def _canon(k):
        return "-".join(p[:1].upper() + p[1:].lower() for p in str(k).split("-"))

    def Get(self, name):
        vals = self._h.get(self._canon(name))
        return vals[0] if vals else ""

    def Values(self, name):
        return list(self._h.get(self._canon(name), []))

    def __goindex__(self, name):
        return self._h.get(str(name))

    def __len__(self):
        return len(self._h)

    def __gostr__(self):
        return "map[" + " ".join("%s:[%s]" % (k, " ".join(v)) for k, v in sorted(self._h.items())) + "]"


class HTTPContext:
    """Exposes captured path params and query params."""

    def __init__(self, params, query, path):
        self._params = params
        self._query = query
        self._path = path

    def Param(self, name):
        return self._params.get(name, "")

    def QueryParam(self, name):
        vals = self._query.get(name)
        return vals[0] if vals else ""

    def Path(self):
        return self._path


def build_context(req, params):
    query = urllib.parse.parse_qs(req["query"], keep_blank_values=True)
    return {
        "HTTPHeader": HTTPHeader(req["headers"]),
        "HTTPBody": req["body"].decode("utf-8", "replace"),
        "HTTPPath": req["uri"],
        "HTTPQueryString": req["query"],
        "HTTPParams": dict(params),
        "HTTPContext": HTTPContext(params, query, req["path"]),
    }


def condition_passes(b, ctx):
    if b.condition.strip(" \t\r\n") == "":
        return True
    try:
        # Surrounding whitespace (e.g. the trailing newline of a YAML block
        # scalar) is normalized away before parsing.
        return render(b.condition.strip(" \t\r\n"), ctx) == "true"
    except TemplateError as e:
        log("debug", "condition render failed", key=b.key, error=str(e))
        return False
    except Exception as e:  # defensive: any failure means no match
        log("debug", "condition render failed", key=b.key, error=repr(e))
        return False


def find_behavior(behaviors, req):
    for b in behaviors:
        if b.kind != "Behavior" or b.http is None:
            continue
        method, _, compiled = b.http
        if method != req["method"]:
            continue
        params = match_path(compiled, req["path"])
        if params is None:
            continue
        ctx = build_context(req, params)
        ctx["Values"] = b.values
        if condition_passes(b, ctx):
            return b, ctx
    return None, None


def build_reply(reply, ctx):
    """Return (status, [(name, value)], body_bytes)."""
    headers = []
    has_ct = False
    for name, value in reply["headers"].items():
        headers.append((name, render(value, ctx)))
        if name.lower() == "content-type":
            has_ct = True
    if not has_ct:
        headers.insert(0, ("Content-Type", "application/json"))
    binary = reply.get("binary")
    if binary is not None:
        # Binary payloads are sent untouched (never template-rendered).
        body = binary
        if reply.get("binary_name"):
            headers = [(n, v) for n, v in headers if n.lower() != "content-disposition"]
            headers.append(("Content-Disposition",
                            'inline; filename="%s"' % reply["binary_name"]))
    else:
        body = render(reply["body"], ctx).encode("utf-8")
    headers = [(n, v) for n, v in headers if n.lower() != "content-length"]
    headers.append(("Content-Length", str(len(body))))
    return reply["status_code"], headers, body


def run_redis(items, ctx, key):
    for item in items:
        try:
            render(item, ctx)
        except Exception as e:
            log("error", "failed to render redis action", key=key, error=str(e))


SEND_HTTP_TIMEOUT = 10.0


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ENV_OPENER = urllib.request.build_opener()


def _opener_for(url):
    """Like Go's ProxyFromEnvironment: never proxy loopback destinations."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in ("localhost", "::1") or host.endswith(".localhost") \
            or host.startswith("127."):
        return _DIRECT_OPENER
    return _ENV_OPENER


def _open_status(opener, rq):
    try:
        with opener.open(rq, timeout=SEND_HTTP_TIMEOUT) as resp:
            resp.read()
            return resp.status
    except urllib.error.HTTPError as he:
        status = he.code
        he.close()
        return status


def _deliver(rq, url):
    """Send directly to the target first (webhook receivers are usually
    reachable from the mock); use the environment proxy only when the
    direct connection cannot be established."""
    has_proxy = bool(urllib.request.getproxies()) and _opener_for(url) is _ENV_OPENER
    try:
        return _open_status(_DIRECT_OPENER, rq)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        refused = isinstance(reason, (ConnectionRefusedError, socket.gaierror,
                                      OSError)) and not isinstance(reason, TimeoutError)
        if not has_proxy or not refused:
            raise
    return _open_status(_ENV_OPENER, rq)


def _multipart(boundary, field, filename, content_type, data):
    """Encode a single-file multipart/form-data body."""
    fn = filename.replace("\\", "\\\\").replace('"', '\\"')
    head = ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
            "Content-Type: %s\r\n\r\n" % (boundary, field, fn, content_type))
    return head.encode("utf-8") + data + ("\r\n--%s--\r\n" % boundary).encode("ascii")


def run_send_http(spec, ctx, key):
    """Perform an outbound HTTP request; failures are logged and ignored."""
    try:
        url = render(spec["url"], ctx).strip()
        headers = {n: render(v, ctx) for n, v in spec["headers"].items()}
        body = render(spec["body"], ctx).encode("utf-8")
    except Exception as e:
        log("error", "failed to render send_http action", key=key, error=str(e))
        return
    method = spec["method"]
    if spec.get("binary") is not None:
        if method == "POST":
            fname = spec.get("binary_name") or os.path.basename(spec.get("binary_path") or "") \
                or "file"
            part_ct = "application/octet-stream"
            for n in list(headers):
                if n.lower() == "content-type":
                    v = headers.pop(n)
                    if v.strip() and not v.strip().lower().startswith("multipart/"):
                        part_ct = v.strip()
            boundary = "hmock-" + uuid.uuid4().hex
            body = _multipart(boundary, "file", fname, part_ct, spec["binary"])
            headers["Content-Type"] = "multipart/form-data; boundary=%s" % boundary
        else:
            body = spec["binary"]
        headers = {n: v for n, v in headers.items() if n.lower() != "content-length"}
    # No body: send none at all (http.client still adds Content-Length: 0
    # for methods that expect one), like Go's http.NewRequest with nil body.
    data = body if body else None
    try:
        if "://" not in url:
            url = "http://" + url
        rq = urllib.request.Request(url, data=data, method=method)
        for n, v in headers.items():
            rq.add_header(n, v)
        if data is None and not any(n.lower() == "content-length" for n in headers):
            # Explicit empty body: receivers that read Content-Length
            # unconditionally (or wait for a body) must still see the request.
            rq.add_header("Content-length", "0")
        status = _deliver(rq, url)
        log("info", "send_http done", key=key, url=url, method=method, status=status)
    except Exception as e:
        log("error", "send_http failed", key=key, url=url, method=method, error=str(e))


CORS_ENABLED = False
CORS_HEADERS = (
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "*"),
    ("Access-Control-Allow-Headers", "*"),
    ("Access-Control-Allow-Credentials", "true"),
)


def _with_cors(headers):
    """Add the global CORS headers; mock-defined values take precedence."""
    present = {n.lower() for n, _ in headers}
    return list(headers) + [(n, v) for n, v in CORS_HEADERS if n.lower() not in present]


KAFKA = None  # brokers.KafkaBridge when HM_KAFKA_ENABLED
AMQP = None  # brokers.AmqpBridge when HM_AMQP_ENABLED


def run_publish_kafka(spec, ctx, key):
    try:
        topic = render(spec["topic"], ctx).strip()
        payload = render(spec["payload"], ctx)
    except Exception as e:
        log("error", "failed to render publish_kafka action", key=key, error=str(e))
        return
    if KAFKA is None:
        log("warn", "kafka is disabled, publish_kafka skipped", key=key, topic=topic)
        return
    KAFKA.publish(topic, payload)


def run_publish_amqp(spec, ctx, key):
    try:
        exchange = render(spec["exchange"], ctx).strip()
        routing_key = render(spec["routing_key"], ctx).strip()
        payload = render(spec["payload"], ctx)
    except Exception as e:
        log("error", "failed to render publish_amqp action", key=key, error=str(e))
        return
    if AMQP is None:
        log("warn", "amqp is disabled, publish_amqp skipped", key=key, exchange=exchange,
            routing_key=routing_key)
        return
    AMQP.publish(exchange, routing_key, payload)


def run_message_actions(b, ctx):
    """Execute the actions of a message-triggered behavior (no HTTP reply)."""
    for kind, spec in b.actions:
        try:
            if kind == "sleep":
                if spec > 0:
                    time.sleep(spec)
            elif kind == "redis":
                run_redis(spec, ctx, b.key)
            elif kind == "send_http":
                run_send_http(spec, ctx, b.key)
            elif kind == "publish_kafka":
                run_publish_kafka(spec, ctx, b.key)
            elif kind == "publish_amqp":
                run_publish_amqp(spec, ctx, b.key)
        except Exception as e:
            log("error", "action failed", key=b.key, action=kind, error=str(e))


def _active_behaviors():
    return [b for b in (Handler.behaviors or []) if b.kind == "Behavior"]


def kafka_topics():
    return [b.kafka["topic"] for b in _active_behaviors() if b.kafka]


def amqp_bindings():
    return [b.amqp for b in _active_behaviors() if b.amqp]


def on_kafka_message(topic, payload):
    for b in _active_behaviors():
        if not b.kafka or b.kafka["topic"] != topic:
            continue
        ctx = {"KafkaTopic": topic, "KafkaPayload": payload, "Values": b.values}
        if condition_passes(b, ctx):
            log("info", "kafka message matched", key=b.key, topic=topic)
            run_message_actions(b, ctx)


def on_amqp_message(exchange, routing_key, queue, payload):
    for b in _active_behaviors():
        if not b.amqp or b.amqp["queue"] != queue:
            continue
        ctx = {"AMQPExchange": exchange, "AMQPRoutingKey": routing_key,
               "AMQPQueue": queue, "AMQPPayload": payload, "Values": b.values}
        if condition_passes(b, ctx):
            log("info", "amqp message matched", key=b.key, queue=queue)
            run_message_actions(b, ctx)


GRPC_DESCRIPTORS = None  # grpcmock.Descriptors when descriptor sets are configured


def grpc_context(service, method, payload, header_pairs):
    return {"GRPCService": service, "GRPCMethod": method, "GRPCPayload": payload,
            "GRPCHeader": HTTPHeader(header_pairs)}


def on_grpc_call(service, method, request, metadata):
    """Handle one unary gRPC call; returns (bytes, headers) or None."""
    candidates = [b for b in _active_behaviors()
                  if b.grpc and b.grpc["service"] == service and b.grpc["method"] == method]
    if not candidates:
        return None
    desc = GRPC_DESCRIPTORS
    classes = desc.method(service, method) if desc is not None else None
    if classes is None:
        raise RuntimeError("no protobuf descriptor for %s/%s" % (service, method))
    in_cls, out_cls = classes
    payload = grpcmock.to_json(in_cls, request)
    for b in candidates:
        ctx = grpc_context(service, method, payload, metadata)
        ctx["Values"] = b.values
        if not condition_passes(b, ctx):
            continue
        log("info", "grpc request matched", key=b.key, grpc_service=service,
            grpc_method=method, grpc_req=payload)
        body = b""
        headers = []
        replied = False
        for kind, spec in b.actions:
            try:
                if kind == "reply_grpc" and not replied:
                    rendered = render(spec["payload"], ctx)
                    body = grpcmock.from_json(out_cls, rendered)
                    headers = [(n, render(v, ctx)) for n, v in spec["headers"].items()]
                    replied = True
                elif kind == "sleep":
                    if spec > 0:
                        time.sleep(spec)
                elif kind == "redis":
                    run_redis(spec, ctx, b.key)
                elif kind == "send_http":
                    run_send_http(spec, ctx, b.key)
                elif kind == "publish_kafka":
                    run_publish_kafka(spec, ctx, b.key)
                elif kind == "publish_amqp":
                    run_publish_amqp(spec, ctx, b.key)
            except Exception as e:
                if kind == "reply_grpc":
                    raise
                log("error", "action failed", key=b.key, action=kind, error=str(e))
        return body, headers
    return None


def _needs_grpc_descriptors(behaviors):
    for b in behaviors:
        if b.grpc or any(k == "reply_grpc" for k, _ in b.actions):
            return True
    return False


def _descriptor_paths():
    raw = os.environ.get("HM_GRPC_DESCRIPTOR_SET_PATHS") or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def handle(behaviors, req, send):
    """Process a request. `send(status, headers, body)` writes the response."""
    b, ctx = find_behavior(behaviors, req)
    if b is None and CORS_ENABLED and req["method"] == "OPTIONS":
        # Unmatched OPTIONS: treat as a CORS preflight.
        send(200, [("Content-Length", "0")], b"")
        return
    if b is None:
        body = b"not found"
        send(404, [("Content-Type", "text/plain; charset=utf-8"),
                   ("Content-Length", str(len(body)))], body)
        return
    replied = False
    for kind, spec in b.actions:
        if kind == "sleep":
            if spec > 0:
                time.sleep(spec)
        elif kind == "redis":
            run_redis(spec, ctx, b.key)
        elif kind == "send_http":
            run_send_http(spec, ctx, b.key)
        elif kind == "publish_kafka":
            run_publish_kafka(spec, ctx, b.key)
        elif kind == "publish_amqp":
            run_publish_amqp(spec, ctx, b.key)
        elif kind == "reply_http" and not replied:
            try:
                status, headers, body = build_reply(spec, ctx)
            except TemplateError as e:
                log("error", "failed to render reply", key=b.key, error=str(e))
                body = ("template error: %s" % e).encode("utf-8")
                status, headers = 500, [("Content-Type", "text/plain; charset=utf-8"),
                                        ("Content-Length", str(len(body)))]
            send(status, headers, body)
            replied = True
    if not replied:
        send(200, [("Content-Type", "application/json"), ("Content-Length", "0")], b"")


# --------------------------------------------------------------------- HTTP server


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""
    behaviors = []

    def version_string(self):
        return self.server_version

    def log_message(self, format, *args):  # silence default stderr logging
        pass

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

    def _dispatch(self):
        body = self._read_body()
        uri = self.path
        if uri.startswith("http://") or uri.startswith("https://"):
            parts = urllib.parse.urlsplit(uri)
            uri = parts.path + ("?" + parts.query if parts.query else "")
        path, _, query = uri.partition("?")
        query = query.split("#", 1)[0]
        req = {
            "method": self.command.upper(),
            "uri": uri,
            "path": path or "/",
            "query": query,
            "headers": list(self.headers.items()),
            "body": body,
        }
        host = self.headers.get("Host") or ""
        sent = {}

        def send(status, headers, resp_body):
            if sent:
                return
            sent["status"] = status
            sent["body"] = resp_body
            # Log before writing so the record exists once the client has
            # the response (later actions such as sleep must not delay it).
            log("info", "http request", http_path=req["path"],
                http_method=self.command, http_host=host,
                http_req=body.decode("utf-8", "replace"),
                http_res=(resp_body or b"").decode("utf-8", "replace"),
                http_status=status)
            self.send_response(status)
            if CORS_ENABLED:
                headers = _with_cors(headers)
            for n, v in headers:
                self.send_header(n, v)
            self.end_headers()
            if self.command.upper() != "HEAD" and status not in (204, 304) and resp_body:
                self.wfile.write(resp_body)
            self.wfile.flush()

        try:
            handle(Handler.behaviors, req, send)
        except Exception as e:
            log("error", "request handling failed", error=repr(e))
            send(500, [("Content-Type", "text/plain; charset=utf-8"),
                       ("Content-Length", "21")], b"internal server error")

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(name)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# --------------------------------------------------------------- admin API

INTERNAL_PREFIX = redisstore.INTERNAL_PREFIX
TEMPLATES_KEY = INTERNAL_PREFIX + "templates"
SETS_INDEX_KEY = INTERNAL_PREFIX + "template_sets"
SET_KEY_PREFIX = INTERNAL_PREFIX + "template_sets:"
STORE_FILE_NAME = ".hmock_internal_store.json"


class FileStore:
    """Persistent store for the in-memory backend: a JSON file."""

    def __init__(self, paths):
        if isinstance(paths, str):
            paths = [paths]
        # De-duplicate while keeping order (primary location first).
        self.paths = []
        seen = set()
        for p in paths:
            ap = os.path.abspath(p)
            if ap not in seen:
                seen.add(ap)
                self.paths.append(ap)
        self.path = self.paths[0] if self.paths else None
        self.data = {"templates": [], "template_sets": {}}
        # Load the most recently written copy among the known locations.
        best = None
        for p in self.paths:
            try:
                mtime = os.stat(p).st_mtime_ns
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as e:
                log("warn", "failed to read persisted mocks", path=p, error=str(e))
                continue
            if isinstance(d, dict) and (best is None or mtime > best[0]):
                best = (mtime, d)
        if best is not None:
            d = best[1]
            if isinstance(d.get("templates"), list):
                self.data["templates"] = d["templates"]
            if isinstance(d.get("template_sets"), dict):
                self.data["template_sets"] = d["template_sets"]

    def _save(self):
        saved = False
        for path in self.paths:
            tmp = path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, default=str)
                os.replace(tmp, path)
                saved = True
            except OSError as e:
                log("debug", "failed to persist mocks", path=path, error=str(e))
        if self.paths and not saved:
            log("error", "failed to persist mocks", paths=self.paths)

    def get_base(self):
        return list(self.data["templates"])

    def set_base(self, mocks):
        self.data["templates"] = list(mocks)
        self._save()

    def get_sets(self):
        return {k: list(v) for k, v in self.data["template_sets"].items()}

    def set_set(self, name, mocks):
        self.data["template_sets"][name] = list(mocks)
        self._save()

    def del_set(self, name):
        self.data["template_sets"].pop(name, None)
        self._save()


class RedisStore:
    """Persistent store kept in the reserved `__hmock_internal:*` keys."""

    def _do(self, *args):
        return redisstore.backend().do(*args)

    def _get_list(self, key):
        raw = self._do("GET", key)
        if raw is None or raw == "":
            return []
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            v = json.loads(raw)
        except ValueError:
            return []
        return v if isinstance(v, list) else []

    def get_base(self):
        return self._get_list(TEMPLATES_KEY)

    def set_base(self, mocks):
        self._do("SET", TEMPLATES_KEY, json.dumps(list(mocks), default=str))

    # Only plain string commands (GET/SET/DEL, KEYS as a fallback) are used so
    # the store works with any Redis-compatible server.
    def _set_names(self):
        names = []
        try:
            raw = self._do("GET", SETS_INDEX_KEY)
        except Exception:
            raw = None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if raw:
            try:
                v = json.loads(raw)
                if isinstance(v, list):
                    names = [str(n) for n in v]
            except ValueError:
                pass
        try:
            keys = self._do("KEYS", SET_KEY_PREFIX + "*") or []
        except Exception:
            keys = []
        for k in keys if isinstance(keys, list) else []:
            if isinstance(k, bytes):
                k = k.decode("utf-8")
            n = str(k)[len(SET_KEY_PREFIX):]
            if n and n not in names:
                names.append(n)
        return names

    def get_sets(self):
        out = {}
        for n in self._set_names():
            if self._do("GET", SET_KEY_PREFIX + n) is None:
                continue
            out[n] = self._get_list(SET_KEY_PREFIX + n)
        return out

    def _save_names(self, names):
        try:
            self._do("DEL", SETS_INDEX_KEY)  # may hold an old-style set
        except Exception:
            pass
        self._do("SET", SETS_INDEX_KEY, json.dumps(sorted(set(names))))

    def set_set(self, name, mocks):
        self._do("SET", SET_KEY_PREFIX + name, json.dumps(list(mocks), default=str))
        names = self._set_names()
        if name not in names:
            names.append(name)
        self._save_names(names)

    def del_set(self, name):
        self._do("DEL", SET_KEY_PREFIX + name)
        self._save_names([n for n in self._set_names() if n != name])


class MockManager:
    """Owns the active mock set: filesystem mocks + persisted API mocks."""

    def __init__(self, templates_dir, fs_entries, store):
        self.templates_dir = templates_dir
        self.fs_entries = fs_entries
        self.store = store
        self.lock = threading.RLock()
        self.active = []
        self.base = []
        self.sets = {}

    def _entries(self, base, sets):
        entries = list(self.fs_entries)
        entries.extend((raw, "api") for raw in base)
        for name in sorted(sets):
            entries.extend((raw, "template_set:%s" % name) for raw in sets[name])
        return entries

    def build(self, base, sets):
        """Validate and build; raises MockError on invalid definitions."""
        for raw in base:
            check_raw(raw, "api")
        for name, mocks in sets.items():
            for raw in mocks:
                check_raw(raw, "template_set:%s" % name)
        try:
            return build_mocks(self._entries(base, sets), self.templates_dir)
        except MockError:
            raise
        except Exception as e:
            raise MockError(str(e))

    def apply(self, base, sets):
        behaviors, templates, active = self.build(base, sets)
        set_templates(templates)
        Handler.behaviors = behaviors
        self.active = active
        self.base = base
        self.sets = sets

    def reload_fs(self, fs_entries):
        """Swap in freshly read filesystem mocks; keep the old ones if invalid."""
        with self.lock:
            old = self.fs_entries
            self.fs_entries = fs_entries
            try:
                self.apply(self.base, self.sets)
            except MockError:
                self.fs_entries = old
                raise

    def load_from_store(self):
        with self.lock:
            try:
                base = self.store.get_base()
                sets = self.store.get_sets()
            except Exception as e:
                log("warn", "failed to read persisted mocks", error=str(e))
                return
            if base == self.base and sets == self.sets and self.active:
                return
            base = [m for m in base if isinstance(m, dict)]
            sets = {k: [m for m in v if isinstance(m, dict)] for k, v in sets.items()}
            try:
                self.apply(base, sets)
            except MockError as e:
                log("error", "persisted mocks are invalid", error=str(e))

    def post_templates(self, mocks):
        with self.lock:
            base = list(self.base)
            for m in mocks:
                base = [b for b in base if b.get("key") != m.get("key")]
                base.append(m)
            self.build(base, self.sets)  # validate before persisting
            self.store.set_base(base)
            self.apply(base, self.sets)

    def delete_all_templates(self):
        with self.lock:
            self.store.set_base([])
            self.apply([], self.sets)

    def delete_template(self, key):
        with self.lock:
            if not any(b.get("key") == key for b in self.base):
                return False
            base = [b for b in self.base if b.get("key") != key]
            self.build(base, self.sets)
            self.store.set_base(base)
            self.apply(base, self.sets)
            return True

    def post_set(self, name, mocks):
        with self.lock:
            sets = dict(self.sets)
            sets[name] = list(mocks)
            self.build(self.base, sets)
            self.store.set_set(name, mocks)
            self.apply(self.base, sets)

    def delete_set(self, name):
        with self.lock:
            sets = dict(self.sets)
            sets.pop(name, None)
            self.build(self.base, sets)
            self.store.del_set(name)
            self.apply(self.base, sets)


def parse_mock_payload(body):
    text = body.decode("utf-8")
    if not text.strip():
        raise MockError("request body must contain mock definitions")
    try:
        data = json.loads(text)
    except ValueError:
        try:
            items = parse_yaml_text(text)
        except Exception as e:
            raise MockError("invalid YAML/JSON body: %s" % e)
        if items is None:
            raise MockError("invalid YAML/JSON body")
        data = items
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise MockError("request body must be a list of mocks")
    for raw in data:
        check_raw(raw, "request")
    return data


# --------------------------------------------------------------------- evaluate

_MATCHERS = (("http", "http_context", ("method", "path")),
             ("kafka", "kafka_context", ("topic",)),
             ("amqp", "amqp_context", ("exchange", "routing_key")),
             ("grpc", "grpc_context", ("service", "method")))


def _ctx_str(obj, name):
    v = obj.get(name)
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return _scalar_str(v)


def _ctx_headers(obj, name):
    h = obj.get(name)
    if h is None:
        return []
    if not isinstance(h, dict):
        raise MockError("context %s must be a string map" % name)
    out = []
    for k, v in h.items():
        if isinstance(v, list):
            out.extend((str(k), _scalar_str(x)) for x in v)
        else:
            out.append((str(k), "" if v is None else _scalar_str(v)))
    return out


def evaluate_request(body, templates_dir="."):
    """Dry-run evaluation of one mock against simulated channel contexts."""
    try:
        data = json.loads(body.decode("utf-8") if body else "")
    except (ValueError, UnicodeDecodeError) as e:
        raise MockError("invalid JSON body: %s" % e)
    if not isinstance(data, dict):
        raise MockError("request body must be a JSON object")
    mock = data.get("mock")
    context = data.get("context")
    if not isinstance(mock, dict):
        raise MockError("mock must be an object")
    if not isinstance(context, dict):
        raise MockError("context must be an object")
    key = mock.get("key")
    if not isinstance(key, str) or not key.strip():
        raise MockError("mock.key is required")
    expect = mock.get("expect")
    if not isinstance(expect, dict):
        raise MockError("mock.expect is required")
    declared = []
    for name, ctx_name, required in _MATCHERS:
        spec = expect.get(name)
        if spec is None:
            continue
        if not isinstance(spec, dict):
            raise MockError("mock.expect.%s must be an object" % name)
        for f in required:
            v = spec.get(f)
            if v is None or _scalar_str(v).strip() == "":
                raise MockError("mock.expect.%s.%s is required" % (name, f))
        sub = context.get(ctx_name)
        if not isinstance(sub, dict):
            raise MockError("context.%s is required for expect.%s" % (ctx_name, name))
        declared.append(name)
    if not declared:
        raise MockError("mock.expect must include one of http, kafka, amqp or grpc")
    for _, ctx_name, _ in _MATCHERS:
        sub = context.get(ctx_name)
        if sub is not None and not isinstance(sub, dict):
            raise MockError("context.%s must be an object" % ctx_name)
    raw = dict(mock)
    raw.pop("extend", None)
    raw.pop("kind", None)
    b = Behavior(raw, "evaluate", templates_dir)

    # Template context from every provided sub-context.
    ctx = {}
    params = {}
    passed = True
    hc = context.get("http_context")
    if isinstance(hc, dict):
        uri = _ctx_str(hc, "path") or "/"
        path, _, q = uri.partition("?")
        query = _ctx_str(hc, "query_string") or q
        req = {"method": _ctx_str(hc, "method").upper(), "uri": uri if not query or q
               else uri + "?" + query, "path": path or "/", "query": query,
               "headers": _ctx_headers(hc, "headers"),
               "body": _ctx_str(hc, "body").encode("utf-8")}
        if b.http is not None:
            method, _, compiled = b.http
            got = match_path(compiled, req["path"]) if method == req["method"] else None
            if got is None:
                passed = False
            else:
                params = got
        ctx.update(build_context(req, params))
    kc = context.get("kafka_context")
    if isinstance(kc, dict):
        topic = _ctx_str(kc, "topic")
        if b.kafka is not None and b.kafka["topic"] != topic.strip():
            passed = False
        ctx.update({"KafkaTopic": topic, "KafkaPayload": _ctx_str(kc, "payload")})
    ac = context.get("amqp_context")
    if isinstance(ac, dict):
        exchange = _ctx_str(ac, "exchange")
        routing_key = _ctx_str(ac, "routing_key")
        queue = _ctx_str(ac, "queue") or routing_key
        if b.amqp is not None and (b.amqp["exchange"] != exchange.strip()
                                   or b.amqp["queue"] != queue.strip()):
            passed = False
        ctx.update({"AMQPExchange": exchange, "AMQPRoutingKey": routing_key,
                    "AMQPQueue": queue, "AMQPPayload": _ctx_str(ac, "payload")})
    gc = context.get("grpc_context")
    if isinstance(gc, dict):
        service = _ctx_str(gc, "service").strip().lstrip(".")
        method = _ctx_str(gc, "method").strip()
        if b.grpc is not None and (b.grpc["service"] != service or b.grpc["method"] != method):
            passed = False
        ctx.update(grpc_context(service, method, _ctx_str(gc, "payload"),
                                _ctx_headers(gc, "headers")))
    ctx["Values"] = b.values

    result = {"expect_passed": False, "condition_passed": False, "condition_rendered": "",
              "actions_performed": []}
    if not passed:
        # Matcher failed: the condition is never rendered.
        return {"expect_passed": False, "actions_performed": []}
    result["expect_passed"] = True
    cond = b.condition.strip(" \t\r\n")
    if cond == "":
        result["condition_passed"] = True
    else:
        try:
            rendered = render(cond, ctx)
        except Exception as e:
            result["condition_rendered"] = ""
            result["error"] = str(e)
            return result
        result["condition_rendered"] = rendered
        result["condition_passed"] = rendered == "true"
        if not result["condition_passed"]:
            return result
    performed = []
    replied = False
    for kind, spec in b.actions:
        if kind == "reply_http" and not replied:
            replied = True
            status, headers, body_bytes = build_reply(spec, ctx)
            hdrs = {}
            for n, v in headers:
                hdrs[n] = v
            ctype = next((v for n, v in headers if n.lower() == "content-type"),
                         "application/json")
            performed.append({"reply_http_action_performed": {
                "status_code": str(status),
                "content_type": ctype,
                "body": body_bytes.decode("utf-8", "replace"),
                "headers": hdrs,
            }})
        elif kind == "publish_kafka":
            performed.append({"publish_kafka_action_performed": {
                "topic": render(spec["topic"], ctx).strip(),
                "payload": render(spec["payload"], ctx),
            }})
    result["actions_performed"] = performed
    return result


class AdminHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock-admin"
    sys_version = ""
    manager = None

    def log_message(self, format, *args):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def _send(self, status, obj=None):
        data = b"" if obj is None else json.dumps(obj, default=str).encode("utf-8")
        self.send_response(status)
        if obj is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)
        self.wfile.flush()

    def _route(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip("/")
        method = self.command.upper()
        body = self._body()
        m = self.manager
        log("debug", "admin request", method=method, path=path)
        try:
            if path == "/api/v1/health" and method == "GET":
                return self._send(200, {"status": "OK"})
            if path == "/api/v1/evaluate":
                if method != "POST":
                    return self._send(405, {"error": "method not allowed"})
                try:
                    return self._send(200, evaluate_request(body, m.templates_dir))
                except TemplateError as e:
                    raise MockError("template error: %s" % e)
            if path == "/api/v1/templates":
                if method == "GET":
                    return self._send(200, list(m.active))
                if method == "POST":
                    mocks = parse_mock_payload(body)
                    m.post_templates(mocks)
                    return self._send(200, mocks)
                if method == "DELETE":
                    m.delete_all_templates()
                    return self._send(204)
                return self._send(405, {"error": "method not allowed"})
            prefix = "/api/v1/templates/"
            if path.startswith(prefix):
                key = urllib.parse.unquote(path[len(prefix):])
                if method == "DELETE":
                    if not m.delete_template(key):
                        return self._send(404, {"error": "template %r not found" % key})
                    return self._send(204)
                return self._send(405, {"error": "method not allowed"})
            prefix = "/api/v1/template_sets/"
            if path.startswith(prefix) and len(path) > len(prefix):
                name = urllib.parse.unquote(path[len(prefix):])
                if method == "POST":
                    mocks = parse_mock_payload(body)
                    m.post_set(name, mocks)
                    return self._send(200, mocks)
                if method == "DELETE":
                    m.delete_set(name)
                    return self._send(204)
                return self._send(405, {"error": "method not allowed"})
            return self._send(404, {"error": "not found"})
        except MockError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            log("error", "admin request failed", error=repr(e))
            return self._send(500, {"error": str(e)})

    do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = do_HEAD = _route


def _env_bool(name, default):
    v = os.environ.get(name)
    if v is None or not v.strip():
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "t", "y")


def _store_file(fs_entries):
    """Location of the persisted-mock store for the memory backend.

    The memory backend is an embedded, per-process store (like an in-memory
    Redis): API mocks and template sets live as long as the process.
    Persisting them to a shared file made mocks posted to one instance leak
    into unrelated instances, so cross-process persistence is only done when
    HM_ADMIN_STORE_FILE is set (or with HM_REDIS_TYPE=redis).
    """
    explicit = os.environ.get("HM_ADMIN_STORE_FILE")
    if explicit:
        return [explicit]
    return []


def start_admin(manager):
    host = os.environ.get("HM_ADMIN_HTTP_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("HM_ADMIN_HTTP_PORT", "9998"))
    except ValueError:
        log("error", "invalid HM_ADMIN_HTTP_PORT", value=os.environ.get("HM_ADMIN_HTTP_PORT"))
        return None
    AdminHandler.manager = manager
    try:
        srv = Server((host, port), AdminHandler)
    except OSError as e:
        log("error", "failed to start admin server", host=host, port=port, error=str(e))
        return None
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2},
                     daemon=True).start()
    log("info", "admin server started", host=host, port=port)
    return srv


RELOAD_INTERVAL = 2.0


def _reload_loop(manager, stop):
    while not stop.wait(RELOAD_INTERVAL):
        manager.load_from_store()


HOT_RELOAD_INTERVAL = 0.3


def _dir_signature(templates_dir):
    """Cheap fingerprint of every file under the templates directory."""
    sig = []
    if not os.path.isdir(templates_dir):
        return None
    for root, dirs, names in os.walk(templates_dir, followlinks=True):
        dirs.sort()
        for n in sorted(names):
            path = os.path.join(root, n)
            try:
                st = os.stat(path)
            except OSError:
                continue
            sig.append((path, st.st_mtime_ns, st.st_size, st.st_ino))
    return sig


def _hot_reload_loop(manager, templates_dir, stop):
    last = _dir_signature(templates_dir)
    failed = None
    while not stop.wait(HOT_RELOAD_INTERVAL):
        try:
            sig = _dir_signature(templates_dir)
        except Exception as e:
            log("debug", "templates directory scan failed", error=str(e))
            continue
        if sig == last:
            continue
        # Let in-progress writes settle, then require a stable snapshot.
        if stop.wait(0.1):
            return
        if _dir_signature(templates_dir) != sig:
            continue
        try:
            entries = read_fs_mocks(templates_dir)
            manager.reload_fs(entries)
        except Exception as e:
            if failed != sig:
                log("error", "failed to reload templates directory", error=str(e))
            failed = sig
            # Retry on the next change (or if files were half-written).
            last = sig
            continue
        last = sig
        failed = None
        log("info", "templates directory reloaded", count=len(Handler.behaviors))


# --------------------------------------------------------------------- omctl


def _omctl_request(method, url, body=None, headers=None):
    rq = urllib.request.Request(url, data=body, method=method)
    for n, v in (headers or {}).items():
        rq.add_header(n, v)
    if body is None:
        rq.add_header("Content-length", "0")
    try:
        with _opener_for(url).open(rq, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as he:
        data = he.read()
        he.close()
        return he.code, data


def _omctl_collect(directory):
    if not os.path.isdir(directory):
        raise MockError("directory %r not found" % directory)
    items = []
    for root, dirs, names in os.walk(directory, followlinks=True):
        dirs.sort()
        for n in sorted(names):
            if not n.lower().endswith((".yaml", ".yml")):
                continue
            path = os.path.join(root, n)
            try:
                docs = _load_yaml(path)
            except Exception as e:
                raise MockError("failed to parse %s: %s" % (path, e))
            for d in docs or []:
                if isinstance(d, list):
                    items.extend(d)
                elif d is not None:
                    items.append(d)
    return items


def omctl_main(argv):
    import argparse
    parser = argparse.ArgumentParser(prog="omctl", description="hmock admin CLI")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    push = sub.add_parser("push", help="upload YAML templates")
    push.add_argument("-d", "--directory", default="./demo_templates")
    push.add_argument("-u", "--url", default="http://localhost:9998")
    push.add_argument("-k", "--set-key", dest="set_key", default=None)
    delete = sub.add_parser("delete", help="delete a template set")
    delete.add_argument("-u", "--url", default="http://localhost:9998")
    delete.add_argument("-k", "--set-key", dest="set_key", required=True)
    args = parser.parse_args(argv)
    base = args.url.rstrip("/")
    if "://" not in base:
        base = "http://" + base
    try:
        if args.command == "push":
            items = _omctl_collect(args.directory)
            payload = json.dumps(items, default=str, indent=2).encode("utf-8")
            if args.set_key:
                url = "%s/api/v1/template_sets/%s" % (base, urllib.parse.quote(args.set_key, safe=""))
            else:
                url = "%s/api/v1/templates" % base
            status, data = _omctl_request("POST", url, payload,
                                          {"Content-Type": "application/yaml"})
            if not 200 <= status < 300:
                sys.stderr.write("push failed: HTTP %d: %s\n"
                                 % (status, data.decode("utf-8", "replace")))
                return 1
            sys.stdout.write("pushed %d template(s) to %s\n" % (len(items), url))
            return 0
        url = "%s/api/v1/template_sets/%s" % (base, urllib.parse.quote(args.set_key, safe=""))
        status, data = _omctl_request("DELETE", url)
        if status != 204:
            sys.stderr.write("delete failed: HTTP %d: %s\n"
                             % (status, data.decode("utf-8", "replace")))
            return 1
        sys.stdout.write("deleted template set %s\n" % args.set_key)
        return 0
    except (MockError, OSError, urllib.error.URLError, ValueError) as e:
        sys.stderr.write("omctl: %s\n" % e)
        return 1


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "omctl":
        return omctl_main(sys.argv[2:])
    configure_logging(os.environ.get("HM_LOG_LEVEL", "info"))
    try:
        # Deeply nested templates/regexes must not exhaust small default
        # thread stacks (e.g. musl-based images).
        threading.stack_size(32 * 1024 * 1024)
    except (ValueError, RuntimeError):
        pass
    templates_dir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("HM_HTTP_PORT", "9999"))
    except ValueError:
        log("fatal", "invalid HM_HTTP_PORT", value=os.environ.get("HM_HTTP_PORT"))
        return 1
    redisstore.set_logger(log)
    global CORS_ENABLED
    CORS_ENABLED = _env_bool("HM_CORS_ENABLED", False)
    redis_type = (os.environ.get("HM_REDIS_TYPE") or "memory").strip().lower()
    if redis_type not in ("memory", "redis"):
        log("warn", "unknown HM_REDIS_TYPE, using memory", value=redis_type)
        redis_type = "memory"
    redisstore.configure(redis_type, os.environ.get("HM_REDIS_URL") or "redis://redis:6379")
    try:
        fs_entries = read_fs_mocks(templates_dir)
        behaviors, templates, _ = build_mocks(fs_entries, templates_dir)
    except MockError as e:
        log("fatal", "failed to load mocks", error=str(e))
        return 1
    set_templates(templates)
    Handler.behaviors = behaviors
    store = RedisStore() if redis_type == "redis" else FileStore(_store_file(fs_entries))
    manager = MockManager(templates_dir, fs_entries, store)
    manager.active = [raw for raw, _ in fs_entries]
    try:
        manager.apply([], {})
    except MockError:
        pass
    manager.load_from_store()
    behaviors = Handler.behaviors
    log("info", "mocks loaded", count=len(behaviors), templates_dir=templates_dir)
    admin = None
    reload_stop = threading.Event()
    if _env_bool("HM_ADMIN_HTTP_ENABLED", True):
        admin = start_admin(manager)
        if redis_type == "redis":
            threading.Thread(target=_reload_loop, args=(manager, reload_stop),
                             daemon=True).start()

    if _env_bool("HM_TEMPLATES_DIR_HOT_RELOAD", True):
        threading.Thread(target=_hot_reload_loop, args=(manager, templates_dir, reload_stop),
                         daemon=True).start()

    global KAFKA, AMQP
    brokers.set_logger(log)
    if _env_bool("HM_KAFKA_ENABLED", False):
        KAFKA = brokers.KafkaBridge(kafka_topics, on_kafka_message)
        KAFKA.start()
        log("info", "kafka enabled")
    if _env_bool("HM_AMQP_ENABLED", False):
        AMQP = brokers.AmqpBridge(amqp_bindings, on_amqp_message)
        AMQP.start()
        log("info", "amqp enabled")

    grpc_server = None
    if _env_bool("HM_GRPC_ENABLED", False):
        global GRPC_DESCRIPTORS
        grpcmock.set_logger(log)
        needed = _needs_grpc_descriptors(Handler.behaviors or [])
        paths = _descriptor_paths()
        if not paths and needed:
            log("fatal", "HM_GRPC_DESCRIPTOR_SET_PATHS is required by gRPC mocks")
            _hard_exit(1)
        if paths:
            try:
                GRPC_DESCRIPTORS = grpcmock.Descriptors(paths, templates_dir)
            except Exception as e:
                if needed:
                    log("fatal", "failed to load gRPC descriptor sets", error=str(e))
                    _hard_exit(1)
                log("error", "failed to load gRPC descriptor sets", error=str(e))
        if GRPC_DESCRIPTORS is not None:
            for b in Handler.behaviors or []:
                if b.grpc and GRPC_DESCRIPTORS.method(b.grpc["service"],
                                                      b.grpc["method"]) is None:
                    log("warn", "gRPC method not found in descriptor sets", key=b.key,
                        service=b.grpc["service"], method=b.grpc["method"])
        ghost = os.environ.get("HM_GRPC_HOST") or "0.0.0.0"
        try:
            gport = int(os.environ.get("HM_GRPC_PORT") or "50051")
            grpc_server = grpcmock.GrpcServer(ghost, gport, on_grpc_call)
            grpc_server.start()
        except Exception as e:
            log("fatal", "failed to start gRPC server", error=str(e))
            _hard_exit(1)
        log("info", "grpc server started", host=ghost, port=gport)

    # A previous instance on the same port may still be shutting down
    # (e.g. right after a restart): retry for a short while.
    bind_deadline = time.monotonic() + 10.0
    while True:
        try:
            server = Server((host, port), Handler)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE or time.monotonic() >= bind_deadline:
                raise
            time.sleep(0.2)

    def _force_exit():
        # Never linger after a stop request (a stale instance would keep
        # serving old mocks and consuming broker messages).
        time.sleep(3.0)
        _hard_exit(0)

    def _stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
        threading.Thread(target=_force_exit, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log("info", "http server started", host=host, port=port)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        reload_stop.set()
        for bridge in (KAFKA, AMQP):
            if bridge is not None:
                bridge.stop()
        server.server_close()
        if admin is not None:
            try:
                admin.server_close()
            except Exception:
                pass
    _hard_exit(0)
    return 0


def _hard_exit(code):
    """Flush logs and exit immediately, skipping interpreter finalization
    and third-party atexit hooks (broker clients) that could delay exit."""
    try:
        _drain_logs()
    except Exception:
        pass
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except Exception:
            pass
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
