"""hmock - a YAML-driven mock server (HTTP)."""
import hashlib
import json
import os
import re
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import yaml

import admin
import gotemplate
from gotemplate import TemplateError, render
from redisstore import make_backend, make_redis_do
import messaging

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LEVELS = {"debug": 10, "info": 20, "warn": 30, "warning": 30, "error": 40}
_log_lock = threading.Lock()


class Logger:
    def __init__(self, level="info", stream=None):
        self.stream = stream
        self.threshold = LEVELS.get(str(level).strip().lower(), 20)

    def log(self, level, msg, **fields):
        if LEVELS[level] < self.threshold:
            return
        entry = {"time": datetime.now(timezone.utc).isoformat(), "level": level, "msg": msg}
        entry.update(fields)
        line = json.dumps(entry, default=str, separators=(",", ":"), sort_keys=True)
        with _log_lock:
            streams = [self.stream] if self.stream else [sys.stdout, sys.stderr]
            for stream in streams:
                try:
                    stream.write(line + "\n")
                    stream.flush()
                except (OSError, ValueError):
                    pass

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
_DUR_PART = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")


def parse_duration(value):
    """Parse a Go-style duration into seconds."""
    if isinstance(value, bool):
        raise ValueError("invalid duration %r" % value)
    if isinstance(value, (int, float)):
        if value == 0:
            return 0.0
        raise ValueError("missing unit in duration %r" % value)
    s = str(value).strip()
    sign = 1
    if s[:1] in "+-":
        sign = -1 if s[0] == "-" else 1
        s = s[1:]
    if s == "0":
        return 0.0
    if not s:
        raise ValueError("invalid duration %r" % value)
    total = 0.0
    pos = 0
    for m in _DUR_PART.finditer(s):
        if m.start() != pos:
            raise ValueError("invalid duration %r" % value)
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos != len(s):
        raise ValueError("invalid duration %r" % value)
    return sign * total


# ---------------------------------------------------------------------------
# Mock loading / validation
# ---------------------------------------------------------------------------

class InvalidMock(Exception):
    pass


class Behavior:
    def __init__(self, raw, source, templates_dir=None):
        self.raw = raw
        self.source = source
        if not isinstance(raw, dict):
            raise InvalidMock("mock must be a mapping")
        key = raw.get("key")
        if not isinstance(key, str) or key == "":
            raise InvalidMock("key is required and must be a non-empty string")
        self.key = key
        self.kind = raw.get("kind") or "Behavior"
        if self.kind not in ("Behavior", "AbstractBehavior"):
            raise InvalidMock("unsupported kind %r" % (self.kind,))
        if "template" in raw:
            raise InvalidMock("%s must not define template" % self.kind)
        if self.kind == "AbstractBehavior" and raw.get("extend") not in (None, ""):
            raise InvalidMock("AbstractBehavior must not define extend")
        values = raw.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise InvalidMock("values must be a mapping")
        self.values = values
        expect = raw.get("expect") or {}
        if not isinstance(expect, dict):
            raise InvalidMock("expect must be a mapping")
        http = expect.get("http") or {}
        if not isinstance(http, dict):
            raise InvalidMock("expect.http must be a mapping")
        self.method = str(http.get("method") or "").strip().upper()
        self.path = str(http.get("path") or "").strip()
        cond = expect.get("condition")
        # Surrounding whitespace (e.g. the trailing newline kept by YAML block
        # scalars) is not part of the condition expression.
        self.condition = "" if cond is None else str(cond).strip()
        self.path_re, self.param_names = compile_path(self.path) if self.path else (None, [])
        kafka = expect.get("kafka")
        if kafka in (None, ""):
            kafka = None
        elif not isinstance(kafka, dict):
            raise InvalidMock("expect.kafka must be a mapping")
        self.kafka_topic = ""
        if kafka is not None:
            self.kafka_topic = "" if kafka.get("topic") is None else str(kafka.get("topic")).strip()
            if self.kind == "Behavior" and not self.kafka_topic:
                raise InvalidMock("expect.kafka.topic is required")
        amqp = expect.get("amqp")
        if amqp in (None, ""):
            amqp = None
        elif not isinstance(amqp, dict):
            raise InvalidMock("expect.amqp must be a mapping")
        self.amqp = None
        if amqp is not None:
            ex = "" if amqp.get("exchange") is None else str(amqp.get("exchange")).strip()
            rk = "" if amqp.get("routing_key") is None else str(amqp.get("routing_key")).strip()
            q = "" if amqp.get("queue") is None else str(amqp.get("queue")).strip()
            if self.kind == "Behavior" and not (ex or rk or q):
                raise InvalidMock("expect.amqp requires exchange, routing_key or queue")
            self.amqp = {"exchange": ex, "routing_key": rk, "queue": q or rk}
        grpc = expect.get("grpc")
        if grpc in (None, ""):
            grpc = None
        elif not isinstance(grpc, dict):
            raise InvalidMock("expect.grpc must be a mapping")
        self.grpc = None
        if grpc is not None:
            svc = "" if grpc.get("service") is None else str(grpc.get("service")).strip()
            meth = "" if grpc.get("method") is None else str(grpc.get("method")).strip()
            if self.kind == "Behavior" and not (svc and meth):
                raise InvalidMock("expect.grpc requires service and method")
            self.grpc = {"service": svc.lstrip("."), "method": meth}
        if self.kind == "Behavior" and not self.path and not self.kafka_topic \
                and self.amqp is None and self.grpc is None:
            raise InvalidMock("expect.http.path is required")

        actions = raw.get("actions") or []
        if not isinstance(actions, list):
            raise InvalidMock("actions must be a list")
        self.actions = []
        orders = []
        replies = 0
        for a in actions:
            if not isinstance(a, dict) or not a:
                raise InvalidMock("invalid action %r" % (a,))
            order = a.get("order")
            if order is None:
                order = 0
            if isinstance(order, bool):
                raise InvalidMock("action order must be an integer")
            try:
                order = int(order)
            except (TypeError, ValueError):
                raise InvalidMock("action order must be an integer")
            orders.append(order)
            if "reply_http" in a:
                replies += 1
                r = a["reply_http"]
                if not isinstance(r, dict):
                    raise InvalidMock("reply_http must be a mapping")
                if "status_code" not in r:
                    raise InvalidMock("reply_http.status_code is required")
                try:
                    status = int(r["status_code"])
                except (TypeError, ValueError):
                    raise InvalidMock("reply_http.status_code must be an integer")
                headers = r.get("headers") or {}
                if not isinstance(headers, dict):
                    raise InvalidMock("reply_http.headers must be a mapping")
                body = r.get("body")
                body = "" if body is None else str(body)
                body_file = r.get("body_from_file")
                if body == "" and body_file not in (None, ""):
                    body = _read_body_file(templates_dir or os.path.dirname(source), str(body_file))
                binary, binary_name = _binary_fields(r, body, templates_dir or os.path.dirname(source))
                self.actions.append(("reply_http", {
                    "status_code": status,
                    "headers": {str(k): "" if v is None else str(v) for k, v in headers.items()},
                    "body": body,
                    "binary": binary,
                    "binary_name": binary_name,
                }))
            elif "sleep" in a:
                s = a["sleep"]
                if not isinstance(s, dict) or "duration" not in s:
                    raise InvalidMock("sleep.duration is required")
                try:
                    secs = parse_duration(s["duration"])
                except ValueError as e:
                    raise InvalidMock(str(e))
                self.actions.append(("sleep", max(0.0, secs)))
            elif "redis" in a:
                items = a["redis"]
                if items is None:
                    items = []
                if not isinstance(items, list):
                    raise InvalidMock("redis must be a list of template strings")
                self.actions.append(("redis", ["" if i is None else str(i) for i in items]))
            elif "send_http" in a:
                h = a["send_http"]
                if not isinstance(h, dict):
                    raise InvalidMock("send_http must be a mapping")
                url = h.get("url")
                if url in (None, ""):
                    raise InvalidMock("send_http.url is required")
                method = h.get("method")
                if method in (None, ""):
                    raise InvalidMock("send_http.method is required")
                headers = h.get("headers") or {}
                if not isinstance(headers, dict):
                    raise InvalidMock("send_http.headers must be a mapping")
                body = h.get("body")
                body = "" if body is None else str(body)
                body_file = h.get("body_from_file")
                if body == "" and body_file not in (None, ""):
                    body = _read_body_file(templates_dir or os.path.dirname(source), str(body_file))
                binary, binary_name = _binary_fields(h, body, templates_dir or os.path.dirname(source))
                self.actions.append(("send_http", {
                    "url": str(url),
                    "method": str(method).strip().upper(),
                    "headers": {str(k): "" if v is None else str(v) for k, v in headers.items()},
                    "body": body,
                    "binary": binary,
                    "binary_name": binary_name,
                    "binary_path": "" if binary is None else str(h.get("body_from_binary_file")),
                }))
            elif "reply_grpc" in a:
                r = a["reply_grpc"]
                if not isinstance(r, dict):
                    raise InvalidMock("reply_grpc must be a mapping")
                headers = r.get("headers") or {}
                if not isinstance(headers, dict):
                    raise InvalidMock("reply_grpc.headers must be a mapping")
                payload = r.get("payload")
                payload = "" if payload is None else str(payload)
                pfile = r.get("payload_from_file")
                if payload == "" and pfile not in (None, ""):
                    payload = _read_body_file(templates_dir or os.path.dirname(source), str(pfile),
                                              "reply_grpc.payload_from_file")
                elif payload == "" and "payload" not in r:
                    raise InvalidMock("reply_grpc.payload or payload_from_file is required")
                self.actions.append(("reply_grpc", {
                    "payload": payload,
                    "headers": {str(k): "" if v is None else str(v) for k, v in headers.items()},
                }))
            elif "publish_kafka" in a or "publish_amqp" in a:
                kind = "publish_kafka" if "publish_kafka" in a else "publish_amqp"
                p = a[kind]
                if not isinstance(p, dict):
                    raise InvalidMock("%s must be a mapping" % kind)
                fields = ("topic",) if kind == "publish_kafka" else ("exchange", "routing_key")
                spec = {}
                for f in fields:
                    v = p.get(f)
                    v = "" if v is None else str(v).strip()
                    if v == "":
                        raise InvalidMock("%s.%s is required" % (kind, f))
                    spec[f] = v
                payload = p.get("payload")
                payload = "" if payload is None else str(payload)
                pfile = p.get("payload_from_file")
                if payload == "" and pfile not in (None, ""):
                    payload = _read_body_file(templates_dir or os.path.dirname(source), str(pfile),
                                              "%s.payload_from_file" % kind)
                elif payload == "" and "payload" not in p:
                    raise InvalidMock("%s.payload or payload_from_file is required" % kind)
                spec["payload"] = payload
                self.actions.append((kind, spec))
            else:
                raise InvalidMock("unknown action %s" % ",".join(map(str, a.keys())))
        if replies > 1:
            raise InvalidMock("behavior has more than one reply_http action")
        # Stable sort: equal orders keep their original relative position.
        idx = sorted(range(len(self.actions)), key=lambda i: orders[i])
        self.actions = [self.actions[i] for i in idx]


KINDS = ("Behavior", "Template", "AbstractBehavior")


def _validate_template(raw):
    key = raw.get("key")
    if not isinstance(key, str) or key == "":
        raise InvalidMock("key is required and must be a non-empty string")
    extra = sorted(str(k) for k in raw if k not in ("key", "kind", "template"))
    if extra:
        raise InvalidMock("Template may only define key and template (got %s)" % ", ".join(extra))
    tpl = raw.get("template")
    if tpl is None:
        tpl = ""
    if not isinstance(tpl, str):
        raise InvalidMock("template must be a string")
    return key, tpl


def _is_zero(v):
    return v is None or v == "" or v == {} or v == [] or v is False or v == 0


def _deep_merge(parent, child):
    out = dict(parent)
    for k, v in child.items():
        pv = out.get(k)
        if isinstance(pv, dict) and isinstance(v, dict):
            out[k] = _deep_merge(pv, v)
        elif _is_zero(v) and k in out:
            continue
        else:
            out[k] = v
    return out


def _merge_raw(parent, child):
    merged = {}
    for k in set(parent) | set(child):
        if k in ("values", "actions", "expect", "extend"):
            continue
        cv = child.get(k)
        merged[k] = parent.get(k) if _is_zero(cv) and k in parent else cv
    pvals = parent.get("values") if isinstance(parent.get("values"), dict) else {}
    cvals = child.get("values") if isinstance(child.get("values"), dict) else {}
    if "values" in parent or "values" in child:
        v = dict(pvals)
        v.update(cvals)
        if not isinstance(child.get("values", {}), (dict, type(None))):
            v = child.get("values")
        merged["values"] = v
    pacts = parent.get("actions") if isinstance(parent.get("actions"), list) else []
    cacts = child.get("actions")
    if cacts is not None and not isinstance(cacts, list):
        merged["actions"] = cacts  # invalid: reported by validation
    elif "actions" in parent or "actions" in child:
        merged["actions"] = list(pacts) + list(cacts or [])
    pexp, cexp = parent.get("expect"), child.get("expect")
    if isinstance(pexp, dict) and isinstance(cexp, dict):
        merged["expect"] = _deep_merge(pexp, cexp)
    elif cexp is None or (isinstance(cexp, dict) and not cexp):
        if pexp is not None:
            merged["expect"] = pexp
    else:
        merged["expect"] = cexp
    return merged


def _resolve(key, raws, cache, stack):
    """Return the raw definition of `key` with its extension chain applied."""
    if key in cache:
        return cache[key]
    raw, _ = raws[key]
    parent_key = raw.get("extend")
    if isinstance(parent_key, str) and parent_key and parent_key in raws \
            and parent_key not in stack and raw.get("kind", "Behavior") in (None, "", "Behavior"):
        parent = _resolve(parent_key, raws, cache, stack | {key})
        merged = _merge_raw(parent, raw)
    else:
        if parent_key not in (None, "") and raw.get("kind") in (None, "", "Behavior"):
            log.warn("parent behavior not found, extension skipped", key=key, extend=parent_key)
        merged = dict(raw)
        merged.pop("extend", None) if raw.get("kind") in (None, "", "Behavior") else None
    cache[key] = merged
    return merged


def _read_body_file(templates_dir, rel, field="body_from_file"):
    """Load a body file once; the snapshot is kept for the loaded configuration."""
    path = rel if os.path.isabs(rel) else os.path.join(templates_dir, rel)
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError as e:
        log.error("failed to read %s" % field, file=path, error=str(e))
        raise InvalidMock("cannot read %s %s: %s" % (field, rel, e))


def _read_binary_file(templates_dir, rel):
    """Load a binary payload once; the bytes are kept for the loaded configuration."""
    path = rel if os.path.isabs(rel) else os.path.join(templates_dir, rel)
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        log.error("failed to read body_from_binary_file", file=path, error=str(e))
        raise InvalidMock("cannot read body_from_binary_file %s: %s" % (rel, e))


def _binary_fields(spec, body, templates_dir):
    """Return (bytes or None, filename) for body_from_binary_file/binary_file_name."""
    name = spec.get("binary_file_name")
    name = "" if name is None else str(name)
    rel = spec.get("body_from_binary_file")
    if body != "" or rel in (None, ""):
        return None, name
    return _read_binary_file(templates_dir, str(rel)), name


def compile_path(path):
    names = []
    parts = []
    for seg in path.split("/"):
        if seg.startswith(":") and len(seg) > 1:
            names.append(seg[1:])
            parts.append("(?P<p%d>[^/]+)" % (len(names) - 1))
        else:
            parts.append(re.escape(seg))
    return re.compile("^" + "/".join(parts) + "$"), names


def _iter_yaml_files(root, _seen=None):
    """Yield mock files in lexical walk order (entries of a directory sorted
    by name, sub-directories visited where they sort)."""
    if _seen is None:
        _seen = set()
    try:
        real = os.path.realpath(root)
        if real in _seen:
            return
        _seen.add(real)
        names = sorted(os.listdir(root))
    except OSError:
        return
    for name in names:
        path = os.path.join(root, name)
        if os.path.isdir(path):
            yield from _iter_yaml_files(path, _seen)
        elif name.lower().endswith((".yaml", ".yml")) and os.path.isfile(path):
            yield path


_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_LEADING_WS = re.compile(r"^[ \t]*")


def _untab_line(line):
    lead = _LEADING_WS.match(line).group(0)
    return lead + line[len(lead):].replace("\t", " ")


def _parse_yaml(text):
    """Parse YAML documents.

    Prefer libyaml. Both libyaml and the pure-Python loader reject tabs used
    as separation whitespace in some positions (e.g. after "-"), so on a
    parse error retry with non-indentation tabs turned into spaces
    (templates normalize tabs to spaces anyway).
    """
    try:
        return list(yaml.load_all(text, Loader=_YAML_LOADER))
    except yaml.YAMLError as first_error:
        error = first_error
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Whitespace-only lines are blank lines in YAML; libyaml chokes on tabs there.
    lines = ["" if not line.strip(" \t") else line for line in text.split("\n")]
    candidates = [
        "\n".join(_untab_line(line) for line in lines),
        "\n".join(_untab_line(_LEADING_WS.sub(lambda m: m.group(0).replace("\t", "  "), line))
                  for line in lines),
    ]
    candidates.append(_reindent_tab_lines(lines))
    candidates.append(_reindent_tab_lines(lines, continuation=True))
    for fixed in candidates:
        try:
            return list(yaml.load_all(fixed, Loader=_YAML_LOADER))
        except yaml.YAMLError:
            continue
    raise error


_BLOCK_HEADER = re.compile(r"(^|[:\s-])\s*[|>][0-9+-]*\s*(#.*)?$")


def _reindent_tab_lines(lines, continuation=False):
    """Re-indent lines whose indentation contains tabs.

    Inside a block scalar such a line gets the block's indentation;
    elsewhere it gets the previous line's indentation (one level deeper
    after a line opening a nested mapping).
    """
    out = []
    prev_indent, prev_opens = "", False
    header_indent = None   # indentation of a block scalar header just seen
    block_indent = None    # indentation of the current block scalar content
    for line in lines:
        if not line.strip(" \t"):
            out.append(line)
            continue
        lead = _LEADING_WS.match(line).group(0)
        content = line[len(lead):]
        if header_indent is not None:
            if "\t" in lead:
                block_indent = header_indent + "  "
            elif len(lead) > len(header_indent):
                block_indent = lead
            header_indent = None
            if block_indent is not None:
                out.append(block_indent + content)
                continue
        elif block_indent is not None:
            if "\t" in lead:
                out.append(block_indent + content)
                continue
            if len(lead) >= len(block_indent):
                out.append(line)
                continue
            block_indent = None
        if "\t" in lead:
            # With continuation=True a tab-indented line after "key: value"
            # continues that (plain multi-line) scalar.
            lead = prev_indent + ("  " if prev_opens or continuation else "")
            content = content.replace("\t", " ")
            line = lead + content
        out.append(line)
        if _BLOCK_HEADER.search(content):
            header_indent = lead
        prev_indent, prev_opens = lead, content.rstrip().endswith(":")
    return "\n".join(out)


_DOC_SEPARATOR = re.compile(r"^---(?=[ \t]|$)", re.M)


def _parse_documents_individually(text, path):
    """Load each YAML document of a file on its own so that one broken
    document does not discard its valid siblings."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    bounds = [m.start() for m in _DOC_SEPARATOR.finditer(text)]
    if not bounds:
        return []
    chunks = []
    start = 0
    for b in bounds:
        chunks.append(text[start:b])
        start = b
    chunks.append(text[start:])
    docs = []
    for chunk in chunks:
        if not chunk.strip():
            continue
        try:
            docs.extend(_parse_yaml(chunk))
        except yaml.YAMLError as e:
            log.error("skipping invalid YAML document", file=path, error=str(e))
    return docs


_BOMS = (
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xfe\xff", "utf-16-be"),
    (b"\xff\xfe", "utf-16-le"),
)


def _decode_yaml_bytes(data):
    """Decode a YAML stream: UTF-8 by default, UTF-16/32 when a BOM says so.

    Raises UnicodeError when the bytes are not valid in that encoding.
    """
    for bom, enc in _BOMS:
        if data.startswith(bom):
            return data[len(bom):].decode(enc)
    # BOM-less UTF-16 (YAML spec: detected from the leading NUL pattern).
    if len(data) >= 2 and data[0] == 0 and data[1] != 0:
        return data.decode("utf-16-be")
    if len(data) >= 2 and data[0] != 0 and data[1] == 0:
        return data.decode("utf-16-le")
    return data.decode("utf-8")


class StartupError(Exception):
    pass


def _check_entry(raw, path, reject):
    """Validate the shape of one raw document item; returns a normalized copy."""
    if not isinstance(raw, dict):
        reject(raw, path, InvalidMock("mock must be a mapping"))
    kind = raw.get("kind")
    if kind in (None, ""):
        kind = "Behavior"
    if kind not in KINDS:
        reject(raw, path, InvalidMock("unsupported kind %r" % (kind,)))
    if kind == "Template":
        try:
            _validate_template(raw)
        except InvalidMock as e:
            reject(raw, path, e)
        return raw
    key = raw.get("key")
    if not isinstance(key, str) or key == "":
        reject(raw, path, InvalidMock("key is required and must be a non-empty string"))
    raw = dict(raw)
    raw["kind"] = kind
    return raw


def _startup_reject(raw, path, e):
    key = raw.get("key") if isinstance(raw, dict) else None
    log.error("invalid mock rejected", file=path, key=key, error=str(e))
    raise StartupError("invalid mock in %s: %s" % (path, e))


def _plain_reject(raw, path, e):
    raise InvalidMock(str(e))


def load_fs_entries(root, reject=_startup_reject):
    """Read every mock document under root; returns [(raw, path)] in load order."""
    entries = []
    if not os.path.isdir(root):
        log.warn("templates directory not found", dir=root)
        return entries
    for path in _iter_yaml_files(root):
        try:
            with open(path, "rb") as f:
                text = _decode_yaml_bytes(f.read())
        except (OSError, UnicodeError) as e:
            log.error("failed to load mock file", file=path, error=str(e))
            continue
        try:
            docs = _parse_yaml(text)
        except yaml.YAMLError as e:
            log.error("failed to load mock file", file=path, error=str(e))
            docs = _parse_documents_individually(text, path)
        for doc in docs:
            if doc is None:
                continue
            items = doc if isinstance(doc, list) else [doc]
            for raw in items:
                entries.append((_check_entry(raw, path, reject), path))
    return entries


def build_behaviors(entries, root, reject=_startup_reject, apply=True, quiet=False):
    """Merge entries (last definition of a key wins) and compile behaviors.

    Returns (behaviors, definitions) where definitions are the active raw
    mock definitions."""
    by_key = {}       # behavior key -> (raw, path), last definition wins
    templates = {}    # template key -> (source, raw)
    for raw, path in entries:
        raw = _check_entry(raw, path, reject)
        if raw.get("kind") == "Template":
            key, src = _validate_template(raw)
            if key in templates and not quiet:
                log.warn("duplicate template key overrides previous definition",
                         key=key, file=path)
            templates.pop(key, None)
            templates[key] = (src, raw)
            continue
        key = raw["key"]
        if key in by_key:
            if not quiet:
                log.warn("duplicate mock key overrides previous definition",
                         key=key, file=path, previous_file=by_key[key][1])
            del by_key[key]
        by_key[key] = (raw, path)

    cache = {}
    behaviors = []
    for key, (raw, path) in by_key.items():
        try:
            merged = _resolve(key, by_key, cache, frozenset())
            b = Behavior(merged, path, root)
        except InvalidMock as e:
            reject(raw, path, e)
        if b.kind == "Behavior":
            behaviors.append(b)
    if apply:
        gotemplate.set_named_templates({k: v[0] for k, v in templates.items()})
    definitions = [raw for raw, _ in by_key.values()] + [v[1] for v in templates.values()]
    return behaviors, definitions


def load_behaviors(root):
    entries = load_fs_entries(root)
    behaviors, defs = build_behaviors(entries, root)
    log.info("mocks loaded", count=len(behaviors),
             templates=sum(1 for d in defs if d.get("kind") == "Template"), dir=root)
    return behaviors


# ---------------------------------------------------------------------------
# Request context
# ---------------------------------------------------------------------------

class HeaderMap:
    def __init__(self, pairs):
        self._pairs = list(pairs)

    def Get(self, name):
        name = str(name).lower()
        for k, v in self._pairs:
            if k.lower() == name:
                return v
        return ""

    def Values(self, name):
        name = str(name).lower()
        return [v for k, v in self._pairs if k.lower() == name]

    def Has(self, name):
        name = str(name).lower()
        return any(k.lower() == name for k, _ in self._pairs)

    def template_index(self, key):
        """`index .HTTPHeader "Name"` yields the list of values (Go http.Header)."""
        return self.Values(key)

    def __len__(self):
        return len({k.lower() for k, _ in self._pairs})

    def __str__(self):
        groups = {}
        for k, v in self._pairs:
            groups.setdefault(k.title(), []).append(v)
        return "map[" + " ".join("%s:[%s]" % (k, " ".join(v)) for k, v in sorted(groups.items())) + "]"


class QueryValues:
    """Go url.Values: Get/Has/index on the parsed query string."""

    def __init__(self, raw_query):
        self._pairs = parse_qsl(raw_query or "", keep_blank_values=True)

    def Get(self, name):
        name = str(name)
        for k, v in self._pairs:
            if k == name:
                return v
        return ""

    def Has(self, name):
        return any(k == str(name) for k, _ in self._pairs)

    def template_index(self, key):
        return [v for k, v in self._pairs if k == str(key)]

    def __len__(self):
        return len({k for k, _ in self._pairs})

    def __str__(self):
        groups = {}
        for k, v in self._pairs:
            groups.setdefault(k, []).append(v)
        return "map[" + " ".join("%s:[%s]" % (k, " ".join(v)) for k, v in sorted(groups.items())) + "]"


class URLInfo:
    def __init__(self, path, raw_query, params):
        self.Path = path
        self.RawQuery = raw_query
        self.Params = params

    def Query(self):
        return QueryValues(self.RawQuery)

    def __str__(self):
        return self.Path + ("?" + self.RawQuery if self.RawQuery else "")


def build_context(header_pairs, body, raw_path, params, values=None):
    parts = urlsplit(raw_path)
    return {
        "Values": values if values is not None else {},
        "HTTPHeader": HeaderMap(header_pairs),
        "HTTPBody": body,
        "HTTPPath": raw_path,
        "HTTPQueryString": parts.query,
        "HTTPURL": URLInfo(parts.path, parts.query, params),
        "HTTPPathParams": params,
    }


def find_behavior(behaviors, method, raw_path, header_pairs, body):
    path = urlsplit(raw_path).path
    decoded = unquote(path)
    for b in behaviors:
        if b.method and b.method != method.upper():
            continue
        if b.path_re is None:
            continue
        m = b.path_re.match(path) or (decoded != path and b.path_re.match(decoded))
        if not m:
            continue
        params = {name: m.group("p%d" % i) for i, name in enumerate(b.param_names)}
        ctx = build_context(header_pairs, body, raw_path, params, b.values)
        if not b.condition.strip():
            return b, ctx
        try:
            out = render(b.condition, ctx)
        except TemplateError as e:
            log.debug("condition render failed", key=b.key, error=str(e))
            continue
        # Whitespace around the rendered result (e.g. from a multi-line
        # template, after newline/tab normalization) is not significant.
        if out.strip() == "true":
            return b, ctx
    return None, None


# ---------------------------------------------------------------------------
# Outbound HTTP
# ---------------------------------------------------------------------------

SEND_HTTP_TIMEOUT = 10.0


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _opener_for(url):
    """Outbound side effects always connect directly to their target.

    Proxy settings in the environment (e.g. for package installation) must
    not divert webhooks aimed at local or test-network endpoints such as
    ``0.0.0.0``, the host name, or a service name.
    """
    return _DIRECT_OPENER


def _multipart(filename, content_type, payload):
    """Encode payload as multipart/form-data with a single "file" field."""
    boundary = "hmock-" + hashlib.sha256(payload).hexdigest()[:32]
    while boundary.encode("ascii") in payload:
        boundary = "hmock-" + hashlib.sha256(boundary.encode("ascii")).hexdigest()[:32]
    fname = filename.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")
    head = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
            'Content-Type: %s\r\n\r\n' % (boundary, fname, content_type)).encode("utf-8")
    tail = ("\r\n--%s--\r\n" % boundary).encode("ascii")
    return head + payload + tail, "multipart/form-data; boundary=%s" % boundary


def send_http(key, spec, ctx):
    """Perform an outbound request; failures are logged and otherwise ignored."""
    try:
        url = render(spec["url"], ctx).strip()
        headers = {k: render(v, ctx) for k, v in spec["headers"].items()}
        body = render(spec["body"], ctx) if spec["body"] else ""
    except TemplateError as e:
        log.error("send_http render failed", key=key, error=str(e))
        return
    data = body.encode("utf-8") if body != "" else None
    if spec.get("binary") is not None:
        if spec["method"] == "POST":
            filename = spec.get("binary_name") or os.path.basename(spec.get("binary_path") or "") \
                or "file"
            part_type = "application/octet-stream"
            for k in list(headers):
                if k.lower() == "content-type":
                    v = headers.pop(k)
                    if v.strip() and not v.lower().startswith("multipart/"):
                        part_type = v
            data, ctype = _multipart(filename, part_type, spec["binary"])
            headers["Content-Type"] = ctype
        else:
            data = spec["binary"]
    try:
        req = urllib.request.Request(url, data=data, method=spec["method"])
        for k, v in headers.items():
            req.add_header(k, v)
        if data is None and spec["method"] not in ("GET", "HEAD") \
                and not any(k.lower() in ("content-length", "transfer-encoding") for k in headers):
            # Bodiless requests with methods that may carry a body announce
            # an explicit empty body.
            req.add_header("Content-Length", "0")
        with _opener_for(url).open(req, timeout=SEND_HTTP_TIMEOUT) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
    except Exception as e:  # noqa: BLE001
        log.error("send_http failed", key=key, url=url, method=spec["method"], error=str(e))
        return
    log.info("send_http", key=key, url=url, method=spec["method"], status=status)


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

def run_actions(behavior, ctx):
    """Execute the (already ordered) actions; returns (status, headers, body)."""
    status, headers, resp_body = 200, {"Content-Type": "application/json"}, b""
    for kind, spec in behavior.actions:
        if kind == "sleep":
            if spec > 0:
                time.sleep(spec)
        elif kind == "redis":
            for item in spec:
                try:
                    render(item, ctx)
                except TemplateError as e:
                    log.error("redis action failed", key=behavior.key, error=str(e))
        elif kind == "send_http":
            send_http(behavior.key, spec, ctx)
        elif kind in ("publish_kafka", "publish_amqp"):
            messaging.publish(kind, behavior.key, spec, ctx, render)
        elif kind == "reply_http":
            try:
                hdrs = {"Content-Type": "application/json"}
                for k, v in spec["headers"].items():
                    for existing in list(hdrs):
                        if existing.lower() == k.lower():
                            del hdrs[existing]
                    hdrs[k] = render(v, ctx)
                if spec.get("binary") is not None:
                    # Binary payloads are sent verbatim, never template-rendered.
                    payload = spec["binary"]
                    if spec.get("binary_name") and not any(
                            k.lower() == "content-disposition" for k in hdrs):
                        hdrs["Content-Disposition"] = 'inline; filename="%s"' % spec["binary_name"]
                else:
                    payload = render(spec["body"], ctx).encode("utf-8")
                status, headers, resp_body = spec["status_code"], hdrs, payload
            except TemplateError as e:
                log.error("template render failed", key=behavior.key, error=str(e))
                status = 500
                headers = {"Content-Type": "text/plain; charset=utf-8"}
                resp_body = ("template error: %s" % e).encode("utf-8")
    return status, headers, resp_body


CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "*",
    "Access-Control-Allow-Headers": "*",
    "Access-Control-Allow-Credentials": "true",
}
CORS_ENABLED = False


def make_handler(behaviors):
    if isinstance(behaviors, list):
        _fixed = behaviors
        behaviors_of = lambda: _fixed  # noqa: E731
    else:
        behaviors_of = lambda: behaviors.behaviors  # noqa: E731

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "hmock"
        sys_version = ""

        def log_message(self, fmt, *args):  # silence default stderr logging
            pass

        def _handle(self):
            raw_body = self._read_body()
            body = raw_body.decode("utf-8", "replace")
            header_pairs = list(self.headers.items())
            method = self.command
            behavior, ctx = find_behavior(behaviors_of(), method, self.path, header_pairs, body)

            status, headers, resp_body = 404, {"Content-Type": "text/plain; charset=utf-8"}, b"not found"
            key = None
            log_path = urlsplit(self.path).path
            if behavior is not None:
                key = behavior.key
                # The log reports the matched route (e.g. "/users/:id").
                log_path = behavior.path
                status, headers, resp_body = self._run_actions(behavior, ctx)
            elif method == "OPTIONS" and CORS_ENABLED:
                # Unmatched OPTIONS requests are answered as CORS preflight.
                status, headers, resp_body = 200, {}, b""

            log.info("http request", key=key, http_path=log_path, http_method=method,
                     http_host=self.headers.get("Host", ""), http_req=body, http_res=resp_body.decode("utf-8", "replace"),
                     http_status=status)
            self._send(status, headers, resp_body)

        def _read_body(self):
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                chunks = []
                while True:
                    line = self.rfile.readline(65537)
                    if not line:
                        break
                    try:
                        size = int(line.split(b";", 1)[0].strip() or b"0", 16)
                    except ValueError:
                        break
                    if size <= 0:
                        # Skip trailers up to the terminating empty line.
                        while True:
                            t = self.rfile.readline(65537)
                            if not t or t in (b"\r\n", b"\n"):
                                break
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline(65537)  # CRLF after chunk data
                return b"".join(chunks)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(length) if length > 0 else b""

        def _run_actions(self, behavior, ctx):
            return run_actions(behavior, ctx)

        def _send(self, status, headers, body):
            if CORS_ENABLED:
                headers = dict(headers)
                present = {k.lower() for k in headers}
                for k, v in CORS_HEADERS.items():
                    if k.lower() not in present:
                        headers[k] = v
            self.send_response(status)
            for k, v in headers.items():
                if k.lower() == "content-length":
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            self.wfile.flush()

        def __getattr__(self, name):
            if name.startswith("do_"):
                return self._handle
            raise AttributeError(name)

    return Handler


def _env_bool(v):
    return str(v).strip().lower() not in ("false", "0", "no", "off", "")


def _instance_digest(templates):
    """Identity of an instance: the content of its filesystem mocks."""
    h = hashlib.sha256()
    for path in _iter_yaml_files(templates):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        rel = os.path.relpath(path, templates).replace(os.sep, "/")
        h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    digest = h.hexdigest()[:16]
    return digest


def store_namespace(templates):
    """Keyspace of the persisted mocks in a shared (external) Redis.

    A shared Redis serves many unrelated instances; the persisted API state
    belongs to one instance identity (its filesystem mocks), exactly like
    the embedded store's file, so restarts of the same instance find it
    again while other instances never inherit it."""
    return _instance_digest(templates)


def _store_path(templates):
    """File used by the embedded store to persist API-added mocks."""
    explicit = os.environ.get("HM_STORE_FILE")
    if explicit:
        return explicit
    # The templates directory is an input only: program state lives in the
    # instance's working directory, never next to the mock sources.  Several
    # unrelated instances may share a working directory, so the store is
    # scoped to the instance identity: its filesystem mocks.  Ports are
    # transport details (a restart may bind fresh ones), so restarting the
    # same instance (same mocks) finds its store again; an instance with
    # other mocks never inherits it.
    digest = _instance_digest(templates)
    local = os.path.abspath(".hmock_store-%s.json" % digest)
    # The working directory is not part of the instance configuration
    # either: a restart from another working directory (same templates
    # directory and mocks) finds its state in a copy scoped to the
    # templates directory, kept outside of it.
    loc = hashlib.sha256(os.path.realpath(templates).encode("utf-8", "replace")).hexdigest()[:16]
    scoped = os.path.join(tempfile.gettempdir(), "hmock-store",
                          "%s-%s.json" % (loc, digest))
    return (local, scoped)


def _hard_exit(code):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(code)


def main():
    global CORS_ENABLED
    if len(sys.argv) > 1 and sys.argv[1] == "omctl":
        import omctl
        sys.exit(omctl.main(sys.argv[2:]))
    CORS_ENABLED = _env_bool(os.environ.get("HM_CORS_ENABLED", "false"))
    templates = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    port = int(os.environ.get("HM_HTTP_PORT", "9999"))
    backend = make_backend(os.environ.get("HM_REDIS_TYPE", "memory"),
                           os.environ.get("HM_REDIS_URL", "redis://redis:6379"),
                           _store_path(templates))
    gotemplate.FUNCS["redisDo"] = make_redis_do(backend)
    fs_fp = admin.fs_fingerprint(templates)
    try:
        fs_entries = load_fs_entries(templates)
        fs_behaviors, fs_defs = build_behaviors(fs_entries, templates)
    except StartupError as e:
        log.error("failed to load mocks, aborting startup", error=str(e))
        sys.exit(1)
    log.info("mocks loaded", count=len(fs_behaviors),
             templates=sum(1 for d in fs_defs if d.get("kind") == "Template"), dir=templates)
    registry = admin.Registry(sys.modules[__name__], admin.Store(backend, store_namespace(templates)
                                         if not hasattr(backend, "rebind") else ""), templates, fs_entries)
    registry.behaviors, registry.definitions = fs_behaviors, fs_defs
    registry.set_initial_snapshot(([], {}))
    registry.set_fs_fingerprint(fs_fp)
    registry.reload()
    registry.start_watcher(
        hot_reload=_env_bool(os.environ.get("HM_TEMPLATES_DIR_HOT_RELOAD", "true")))

    messaging.start(registry, log, render, run_actions)

    import grpcserver
    try:
        grpc_server = grpcserver.start(registry, templates, log, render, run_actions, HeaderMap)
    except grpcserver.DescriptorError as e:
        log.error("invalid gRPC descriptor configuration, aborting startup", error=str(e))
        _hard_exit(1)
    except OSError as e:
        # Like the admin API, the gRPC server is an add-on: keep serving the
        # HTTP / messaging mocks when its port cannot be bound.
        log.error("failed to start grpc server", error=str(e))
        grpc_server = None

    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    try:
        server = ThreadingHTTPServer((host, port), make_handler(registry))
    except OSError as e:
        log.error("failed to start http server", host=host, port=port, error=str(e))
        sys.exit(1)

    admin_server = None
    if _env_bool(os.environ.get("HM_ADMIN_HTTP_ENABLED", "true")):
        admin_host = os.environ.get("HM_ADMIN_HTTP_HOST", "0.0.0.0")
        admin_port = int(os.environ.get("HM_ADMIN_HTTP_PORT", "9998"))
        try:
            admin_server = ThreadingHTTPServer((admin_host, admin_port),
                                               admin.make_admin_handler(registry, log))
        except OSError as e:
            # The admin API is an add-on: keep serving mocks without it.
            log.error("failed to start admin http server", host=admin_host, port=admin_port,
                      error=str(e))
            admin_server = None
        if admin_server is not None:
            threading.Thread(target=admin_server.serve_forever, daemon=True,
                             name="hmock-admin").start()
            log.info("admin http server listening", host=admin_host, port=admin_port)

    def _force_exit():
        # Never linger after a stop request (a lingering process would keep
        # serving its mocks on the ports of the next instance).
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
        os._exit(0)

    def _stop(signum, frame):
        watchdog = threading.Timer(3.0, _force_exit)
        watchdog.daemon = True
        watchdog.start()
        threading.Thread(target=server.shutdown, daemon=True).start()
        if admin_server is not None:
            threading.Thread(target=admin_server.shutdown, daemon=True).start()
        if grpc_server is not None:
            threading.Thread(target=grpc_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _stop)
    log.info("http server listening", host=host, port=port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if admin_server is not None:
            try:
                admin_server.server_close()
            except OSError:
                pass
        log.info("http server stopped")
    # Broker client libraries register exit hooks that may wait on an
    # unreachable broker; stop right away so the process (and its ports)
    # never lingers after shutdown.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(0)


if __name__ == "__main__":
    main()
