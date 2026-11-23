#!/usr/bin/env python3
"""hmock - a YAML driven mock server (HTTP)."""

import base64
import datetime
import functools
import io
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import uuid
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LEVELS = {"debug": 10, "info": 20, "warn": 30, "warning": 30, "error": 40, "fatal": 50}
LEVEL_NAMES = {10: "debug", 20: "info", 30: "warning", 40: "error", 50: "fatal"}


class Logger:
    def __init__(self, level="info"):
        self.level = LEVELS.get(str(level).strip().lower(), 20)
        self.lock = threading.Lock()

    def _emit(self, lvl, msg, fields):
        if lvl < self.level:
            return
        rec = {
            "level": LEVEL_NAMES[lvl],
            "msg": msg,
            "time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        rec.update(fields)
        line = json.dumps(rec, default=str)
        with self.lock:
            _stdout_write(line, sync=lvl >= 50)
        # stderr mirror is written asynchronously so an unread stderr pipe
        # can never stall request handling
        _stderr_mirror(line, sync=lvl >= 50)

    def debug(self, msg, **f):
        self._emit(10, msg, f)

    def info(self, msg, **f):
        self._emit(20, msg, f)

    def warn(self, msg, **f):
        self._emit(30, msg, f)

    def error(self, msg, **f):
        self._emit(40, msg, f)

    def fatal(self, msg, **f):
        self._emit(50, msg, f)


def _same_stream():
    try:
        a, b = os.fstat(sys.stdout.fileno()), os.fstat(sys.stderr.fileno())
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino) and a.st_ino != 0
    except Exception:
        return False


_STDERR_Q = None
_STDOUT_Q = None
_STDOUT_LOCK = threading.Lock()


def _fd_writer(fd, q):
    while True:
        data = q.get()
        try:
            while data:
                n = os.write(fd, data)
                data = data[n:]
        except Exception:
            pass
        finally:
            q.task_done()


def _stdout_write(line, sync=False):
    """Write a log line to stdout without ever blocking on an unread pipe:
    lines are written directly while stdout accepts them, otherwise handed
    (in order) to a background writer."""
    global _STDOUT_Q
    data = (line + "\n").encode("utf-8", "replace")
    with _STDOUT_LOCK:
        if _STDOUT_Q is None:
            import queue
            _STDOUT_Q = queue.Queue()
            threading.Thread(target=_fd_writer, args=(1, _STDOUT_Q), daemon=True).start()
        if _STDOUT_Q.unfinished_tasks == 0:
            try:
                if sync:
                    w = [1]
                else:
                    import select
                    _, w, _ = select.select([], [1], [], 0)
                if w:
                    n = os.write(1, data if sync or len(data) <= 4096 else data[:4096])
                    data = data[n:]
                    if not data:
                        return
            except Exception:
                pass
        _STDOUT_Q.put(data)


def _write_until(fd, data, deadline):
    """Write data to fd, giving up once the deadline passes (unread pipe)."""
    import select
    try:
        while data:
            left = deadline - time.time()
            if left <= 0:
                return False
            _, w, _ = select.select([], [fd], [], left)
            if not w:
                return False
            n = os.write(fd, data[:4096])
            data = data[n:]
        return True
    except Exception:
        return False


def _drain_stdout(timeout=2.0):
    """Wait (bounded) for the background writer to flush queued lines."""
    q = _STDOUT_Q
    if not q:
        return
    deadline = time.time() + timeout
    while q.unfinished_tasks and time.time() < deadline:
        time.sleep(0.01)


def _stderr_writer(q):
    while True:
        line = q.get()
        try:
            data = (line + "\n").encode("utf-8", "replace")
            while data:
                n = os.write(2, data)
                data = data[n:]
        except Exception:
            pass


_STDERR_LOCK = threading.Lock()


def _stderr_mirror(line, sync=False):
    global _STDERR_Q
    with _STDERR_LOCK:
        if _STDERR_Q is None:
            if _same_stream():
                _STDERR_Q = False
            else:
                import queue
                _STDERR_Q = queue.Queue(maxsize=1000)
                threading.Thread(target=_stderr_writer, args=(_STDERR_Q,), daemon=True).start()
    if _STDERR_Q is False:
        return
    if sync:
        try:
            sys.stderr.write(line + "\n")
            sys.stderr.flush()
        except Exception:
            pass
        return
    # write synchronously when stderr can take the line without blocking, so
    # the entry is visible as soon as the client gets its response; fall back
    # to the background writer otherwise (keeping line order)
    data = (line + "\n").encode("utf-8", "replace")
    with _STDERR_LOCK:
        if _STDERR_Q.empty() and len(data) <= 4096:
            try:
                import select
                _, w, _ = select.select([], [2], [], 0)
                if w:
                    n = os.write(2, data)
                    if n == len(data):
                        return
                    line = data[n:].decode("utf-8", "replace").rstrip("\n")
            except Exception:
                pass
        try:
            _STDERR_Q.put_nowait(line)
        except Exception:
            pass


log = Logger(os.environ.get("HM_LOG_LEVEL", "info"))


# ---------------------------------------------------------------------------
# Go-like value helpers
# ---------------------------------------------------------------------------

class TemplateError(Exception):
    pass


def go_float(f, eprec=21):
    if f != f:
        return "NaN"
    if f == math.inf:
        return "+Inf"
    if f == -math.inf:
        return "-Inf"
    if f == 0:
        return "-0" if math.copysign(1.0, f) < 0 else "0"
    sign, digits, exp = Decimal(repr(f)).as_tuple()
    ds = "".join(map(str, digits))
    stripped = ds.rstrip("0")
    exp += len(ds) - len(stripped)
    ds = stripped or "0"
    x = len(ds) + exp - 1
    s = "-" if sign else ""
    if x < -4 or x >= eprec:
        m = ds[0] + ("." + ds[1:] if len(ds) > 1 else "")
        return s + m + "e" + ("-" if x < 0 else "+") + "%02d" % abs(x)
    if exp >= 0:
        return s + ds + "0" * exp
    point = len(ds) + exp
    if point > 0:
        return s + ds[:point] + "." + ds[point:]
    return s + "0." + "0" * (-point) + ds


def go_str(v):
    if v is None:
        return "<nil>"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return go_float(v)
    if isinstance(v, str):
        return v
    if isinstance(v, (bytes, bytearray)):
        return "[" + " ".join(str(b) for b in v) + "]"
    if isinstance(v, (list, tuple)):
        return "[" + " ".join(go_str(x) for x in v) + "]"
    if isinstance(v, dict):
        try:
            keys = sorted(v.keys())
        except TypeError:
            keys = list(v.keys())
        return "map[" + " ".join(go_str(k) + ":" + go_str(v[k]) for k in keys) + "]"
    if isinstance(v, datetime.datetime):
        z = v.strftime("%z") or "+0000"
        frac = (".%06d" % v.microsecond).rstrip("0") if v.microsecond else ""
        return v.strftime("%Y-%m-%d %H:%M:%S") + frac + " " + z + " " + (v.strftime("%Z") or "UTC")
    return str(v)


def go_type(v):
    if v is None:
        return "<nil>"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float64"
    if isinstance(v, str):
        return "string"
    if isinstance(v, HeaderMap):
        return "http.Header"
    if isinstance(v, (list, tuple)):
        return "[]interface {}"
    if isinstance(v, dict):
        return "map[string]interface {}"
    return type(v).__name__


def is_true(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) > 0
    return True


def go_quote(s):
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\a":
            out.append("\\a")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\v":
            out.append("\\v")
        elif ch.isprintable():
            out.append(ch)
        elif o < 0x80:
            out.append("\\x%02x" % o)
        elif o < 0x10000:
            out.append("\\u%04x" % o)
        else:
            out.append("\\U%08x" % o)
    out.append('"')
    return "".join(out)


def go_sprint(*args):
    out = []
    for i, a in enumerate(args):
        if i > 0 and not isinstance(a, str) and not isinstance(args[i - 1], str):
            out.append(" ")
        out.append(go_str(a))
    return "".join(out)


def go_sprintln(*args):
    return " ".join(go_str(a) for a in args) + "\n"


FMT_RE = re.compile(r"%([-+# 0]*)(\d+|\*)?(\.(\d+|\*)?)?([a-zA-Z%])")


def _bad(verb, a):
    if a is None:
        return "%!" + verb + "(<nil>)"
    return "%!" + verb + "(" + go_type(a) + "=" + go_str(a) + ")"


def _pad(s, flags, width, numeric=False):
    if width is None:
        return s
    w = int(width)
    if len(s) >= w:
        return s
    if "-" in flags:
        return s.ljust(w)
    if "0" in flags and numeric:
        if s and s[0] in "+-":
            return s[0] + s[1:].rjust(w - 1, "0")
        return s.rjust(w, "0")
    return s.rjust(w)


def _isint(a):
    return isinstance(a, int) and not isinstance(a, bool)


def _fmt_one(a, verb, flags, width, prec):
    p = None if prec in (None, "") else int(prec)
    has_prec = prec is not None
    num = False
    if verb == "v":
        if isinstance(a, float):
            s = go_float(a) if p is None else _fmt_g(a, p, "g")
            num = True
        elif isinstance(a, str) and "#" in flags:
            s = go_quote(a)
        else:
            s = go_str(a)
            if _isint(a) and "+" in flags and a >= 0:
                s = "+" + s
            num = _isint(a)
    elif verb == "s":
        if isinstance(a, str):
            s = a
        elif isinstance(a, (list, tuple, dict)):
            s = go_str(a)
        else:
            return _bad(verb, a)
        if p is not None:
            s = s[:p]
    elif verb == "d":
        if _isint(a):
            s = ("+" if "+" in flags and a >= 0 else (" " if " " in flags and a >= 0 else "")) + str(a)
            num = True
        elif isinstance(a, (list, tuple)) and all(_isint(x) for x in a):
            s = go_str(a)
        else:
            return _bad(verb, a)
    elif verb in "feEFgG":
        if not isinstance(a, float):
            return _bad(verb, a)
        if a != a or a in (math.inf, -math.inf):
            s = go_float(a)
        elif verb in "gG" and p is None:
            s = go_float(a, 6 if True else 21)
            s = s if verb == "g" else s.upper()
        else:
            pp = 6 if p is None else p
            s = ("%" + ("+" if "+" in flags else "") + "." + str(pp) + verb.lower()) % a
            if verb in "EG":
                s = s.upper()
        num = True
    elif verb == "t":
        if not isinstance(a, bool):
            return _bad(verb, a)
        s = "true" if a else "false"
    elif verb == "q":
        if isinstance(a, str):
            s = go_quote(a)
        elif _isint(a):
            s = "'" + go_quote(chr(a))[1:-1].replace("'", "\\'").replace('\\"', '"') + "'"
        else:
            return _bad(verb, a)
    elif verb in "xX":
        if _isint(a):
            s = ("-" if a < 0 else "") + ("0x" if "#" in flags else "") + format(abs(a), "x")
            num = True
        elif isinstance(a, str):
            s = a.encode("utf-8", "surrogateescape").hex()
        else:
            return _bad(verb, a)
        if verb == "X":
            s = s.upper()
    elif verb == "c":
        if not _isint(a):
            return _bad(verb, a)
        s = chr(a)
    elif verb == "o":
        if not _isint(a):
            return _bad(verb, a)
        s = ("-" if a < 0 else "") + format(abs(a), "o")
        num = True
    elif verb == "b":
        if not _isint(a):
            return _bad(verb, a)
        s = ("-" if a < 0 else "") + format(abs(a), "b")
        num = True
    elif verb == "U":
        if not _isint(a):
            return _bad(verb, a)
        s = "U+%04X" % a
    elif verb == "T":
        s = go_type(a)
    else:
        return _bad(verb, a)
    return _pad(s, flags, width, num)


def _fmt_g(a, p, verb):
    return ("%." + str(p) + verb) % a


def go_sprintf(fmt, *args):
    if not isinstance(fmt, str):
        raise TemplateError("printf: format must be a string")
    args = list(args)
    ai = 0
    out = []
    pos = 0
    for m in FMT_RE.finditer(fmt):
        out.append(fmt[pos:m.start()])
        pos = m.end()
        flags, width, dotprec, prec, verb = m.groups()
        if verb == "%":
            out.append("%")
            continue
        if width == "*":
            if ai < len(args) and _isint(args[ai]):
                width = str(args[ai])
            else:
                width = None
            ai += 1
        if prec == "*":
            if ai < len(args) and _isint(args[ai]):
                prec = str(args[ai])
            else:
                prec = None
            ai += 1
        if dotprec is not None and prec is None:
            prec = "0"
        if ai >= len(args):
            out.append("%!" + verb + "(MISSING)")
            continue
        a = args[ai]
        ai += 1
        out.append(_fmt_one(a, verb, flags, width, prec))
    out.append(fmt[pos:])
    if ai < len(args):
        out.append("%!(EXTRA " + ", ".join(go_type(a) + "=" + go_str(a) for a in args[ai:]) + ")")
    return "".join(out)


# ---------------------------------------------------------------------------
# Template functions
# ---------------------------------------------------------------------------

def _kind(v):
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    return None


def fn_eq(a, *bs):
    if not bs:
        raise TemplateError("missing argument for comparison")
    ka = _kind(a)
    for b in bs:
        kb = _kind(b)
        if ka is None or kb is None:
            if a is None or b is None:
                truth = a is None and b is None
            else:
                raise TemplateError("non-comparable types %s: %s" % (go_type(a), go_type(b)))
        elif ka == "nil" or kb == "nil":
            truth = ka == kb
        elif ka != kb:
            raise TemplateError("incompatible types for comparison")
        else:
            truth = a == b
        if truth:
            return True
    return False


def fn_ne(a, b):
    return not fn_eq(a, b)


def fn_lt(a, b):
    ka, kb = _kind(a), _kind(b)
    if ka not in ("int", "float", "string") or kb not in ("int", "float", "string"):
        raise TemplateError("invalid type for comparison")
    if ka != kb:
        raise TemplateError("incompatible types for comparison")
    return a < b


def fn_le(a, b):
    return fn_lt(a, b) or fn_eq(a, b)


def fn_gt(a, b):
    return not fn_le(a, b)


def fn_ge(a, b):
    return not fn_lt(a, b)


def fn_not(a):
    return not is_true(a)


def _eval_args(args):
    if len(args) == 1 and isinstance(args[0], str):
        return args[0]
    return go_sprint(*args)


def fn_html(*args):
    s = _eval_args(args)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;").replace("\x00", "�"))


def fn_js(*args):
    s = _eval_args(args)
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "'":
            out.append("\\'")
        elif ch == '"':
            out.append('\\"')
        elif ch == "<":
            out.append("\\u003C")
        elif ch == ">":
            out.append("\\u003E")
        elif ch == "&":
            out.append("\\u0026")
        elif ch == "=":
            out.append("\\u003D")
        elif ord(ch) < 0x20:
            out.append("\\u%04X" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def fn_urlquery(*args):
    return urllib.parse.quote_plus(_eval_args(args), safe="-_.~")


def fn_len(v):
    if isinstance(v, str):
        return len(v.encode("utf-8", "surrogateescape"))
    if isinstance(v, (list, tuple, dict, bytes)):
        return len(v)
    raise TemplateError("len of type %s" % go_type(v))


def fn_index(item, *idx):
    v = item
    for i in idx:
        if v is None:
            raise TemplateError("index of untyped nil")
        if isinstance(v, (list, tuple, str, bytes)):
            if not _isint(i):
                raise TemplateError("cannot index slice/array with type %s" % go_type(i))
            seq = v.encode("utf-8", "surrogateescape") if isinstance(v, str) else v
            if type(v).__name__ == "_NilList" and _isint(i) and i >= 0:
                # no-match result of regexFindAllSubmatch: missing groups are ""
                return ""
            if i < 0 or i >= len(seq):
                raise TemplateError("index out of range: %d" % i)
            v = seq[i]
        elif isinstance(v, dict):
            v = v.get(i)
        else:
            raise TemplateError("can't index item of type %s" % go_type(v))
    return v


def fn_slice(item, *idx):
    if not isinstance(item, (list, tuple, str)):
        raise TemplateError("can't slice item of type %s" % go_type(item))
    if len(idx) > 2:
        idx = idx[:2]
    lo = idx[0] if len(idx) > 0 else 0
    hi = idx[1] if len(idx) > 1 else len(item)
    if lo < 0 or hi < lo or hi > len(item):
        raise TemplateError("index out of range")
    return item[lo:hi]


def fn_call(fn, *args):
    if not callable(fn):
        raise TemplateError("non-function of type %s" % go_type(fn))
    return fn(*args)


def _s(v, name="value"):
    if not isinstance(v, str):
        raise TemplateError("wrong type for value; expected string; got %s" % go_type(v))
    return v


def strval(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return go_str(v)


def to_int64(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (math.inf, -math.inf):
            return 0
        return int(v)
    if isinstance(v, str):
        s = re.sub(r"\.0*$", "", v.strip()) if re.match(r"^[+-]?\d+\.0*$", v.strip()) else v.strip()
        try:
            body = s.lstrip("+-")
            neg = s.startswith("-")
            if re.fullmatch(r"0[0-7]+", body):
                n = int(body, 8)
            else:
                n = int(body, 0)
            return -n if neg else n
        except ValueError:
            return 0
    return 0


def _go_div(a, b):
    if b == 0:
        raise TemplateError("runtime error: integer divide by zero")
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _go_mod(a, b):
    if b == 0:
        raise TemplateError("runtime error: integer divide by zero")
    return a - _go_div(a, b) * b


def fn_empty(v):
    if v is None:
        return True
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v == 0
    if isinstance(v, (str, list, tuple, dict, bytes)):
        return len(v) == 0
    return False


def fn_default(d, *given):
    if not given or fn_empty(given[0]):
        return d
    return given[0]


def fn_coalesce(*vals):
    for v in vals:
        if not fn_empty(v):
            return v
    return None


def fn_ternary(vt, vf, cond):
    if not isinstance(cond, bool):
        raise TemplateError("wrong type for value; expected bool; got %s" % go_type(cond))
    return vt if cond else vf


def _is_sep(ch):
    if ch.isalnum() or ch == "_":
        return False
    if ord(ch) < 0x80:
        return True
    return ch.isspace()


def fn_title(s):
    _s(s)
    out = []
    prev = " "
    for ch in s:
        out.append(ch.upper() if _is_sep(prev) else ch)
        prev = ch
    return "".join(out)


def fn_b64enc(s):
    return base64.b64encode(_s(s).encode("utf-8", "surrogateescape")).decode("ascii")


def fn_b64dec(s):
    try:
        return base64.b64decode(_s(s).encode("utf-8"), validate=True).decode("utf-8", "surrogateescape")
    except Exception as e:  # sprig returns the error text
        return "illegal base64 data: %s" % e


def _go_split(sep, s):
    if sep == "":
        return list(s)
    return s.split(sep)


def fn_split(sep, s):
    parts = _go_split(_s(sep), _s(s))
    return {"_%d" % i: p for i, p in enumerate(parts)}


def fn_split_list(sep, s):
    return _go_split(_s(sep), _s(s))


def strslice(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, (list, tuple)):
        return [strval(x) for x in v if x is not None]
    return [strval(v)]


def fn_join(sep, v):
    return _s(sep).join(strslice(v))


def fn_repeat(count, s):
    if not _isint(count):
        raise TemplateError("wrong type for value; expected int; got %s" % go_type(count))
    if count < 0:
        raise TemplateError("strings: negative Repeat count")
    return _s(s) * count


def fn_add(*vals):
    return sum(to_int64(v) for v in vals)


def fn_mul(a, *vals):
    r = to_int64(a)
    for v in vals:
        r *= to_int64(v)
    return r


def fn_max(a, *vals):
    r = to_int64(a)
    for v in vals:
        r = max(r, to_int64(v))
    return r


def fn_min(a, *vals):
    r = to_int64(a)
    for v in vals:
        r = min(r, to_int64(v))
    return r


def fn_dict(*kv):
    d = {}
    for i in range(0, len(kv), 2):
        k = strval(kv[i])
        d[k] = kv[i + 1] if i + 1 < len(kv) else ""
    return d


def fn_regex_match(regex, s):
    try:
        return _go_regex(regex).search(_s(s)) is not None
    except re.error as e:
        raise TemplateError(str(e))


def fn_substr(start, end, s):
    s = _s(s)
    if start < 0:
        return s[:end]
    if end < 0 or end > len(s):
        return s[start:]
    return s[start:end]


# --- JSON / XML query helpers ------------------------------------------------

_JROOT = "__hmock_root__"
_JITEM = "__hmock_item__"


def _xml_name(k):
    from lxml import etree
    try:
        etree.QName(k)
        if re.fullmatch(r"[A-Za-z_][\w.\-]*", k):
            return k
    except ValueError:
        pass
    return "_"


def _json_num_text(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e21:
            return str(int(v))
        d = format(Decimal(repr(v)), "f")
        return d
    return str(v)


def _json_to_xml(v, el):
    from lxml import etree
    if isinstance(v, dict):
        for k in sorted(v.keys()):
            child = etree.SubElement(el, _xml_name(k))
            _json_to_xml(v[k], child)
    elif isinstance(v, list):
        for item in v:
            child = etree.SubElement(el, _JITEM)
            _json_to_xml(item, child)
    elif v is None:
        pass
    elif isinstance(v, str):
        el.text = v
    else:
        el.text = _json_num_text(v)


def _rewrite_xpath(expr, prefix):
    e = expr.strip()
    if e.startswith("//"):
        return e
    if e.startswith("/"):
        return prefix + e[1:] if prefix != "/" else e
    if re.match(r"[A-Za-z_*@]", e) and not re.match(r"[\w\-.]*\s*\(", e):
        return prefix + e
    return e


def _xpath_first(node, expr):
    try:
        res = node.xpath(expr)
    except Exception as e:
        raise TemplateError("invalid xpath expression %r: %s" % (expr, e))
    if isinstance(res, list):
        if not res:
            return ""
        r = res[0]
        if isinstance(r, str):
            return str(r)
        if hasattr(r, "xpath"):
            return str(r.xpath("string()"))
        return str(r)
    if isinstance(res, bool):
        return "true" if res else "false"
    if isinstance(res, float):
        return _json_num_text(res)
    return str(res)


def _strict_json(s):
    def bad_const(c):
        raise ValueError("invalid json constant %s" % c)
    return json.loads(s, parse_constant=bad_const)


def fn_json_path(expr, data):
    from lxml import etree
    data = strval(data)
    if data == "":
        return ""
    try:
        doc = _strict_json(data)
    except ValueError as e:
        raise TemplateError("invalid json: %s" % e)
    root = etree.Element(_JROOT)
    _json_to_xml(doc, root)
    return _xpath_first(root, _rewrite_xpath(_s(expr), "/" + _JROOT + "/"))


def fn_xml_path(expr, data):
    from lxml import etree
    data = strval(data)
    if data == "":
        return ""
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
        root = etree.fromstring(data.encode("utf-8", "surrogateescape"), parser)
    except etree.XMLSyntaxError as e:
        raise TemplateError("invalid xml: %s" % e)
    return _xpath_first(root, _rewrite_xpath(_s(expr), "/"))


# --- gjson-like dot path ----------------------------------------------------

class _JV:
    """JSON value with its raw text."""
    __slots__ = ("kind", "raw", "val", "items")

    def __init__(self, kind, raw, val=None, items=None):
        self.kind = kind      # obj, arr, str, num, true, false, null
        self.raw = raw
        self.val = val
        self.items = items    # list of (key, _JV) for obj, list of _JV for arr


_JWS = " \t\r\n"


def _jparse(s, i):
    n = len(s)
    while i < n and s[i] in _JWS:
        i += 1
    if i >= n:
        raise ValueError("unexpected end")
    c = s[i]
    start = i
    if c == "{":
        i += 1
        items = []
        while True:
            while i < n and s[i] in _JWS:
                i += 1
            if i < n and s[i] == "}":
                i += 1
                break
            k, i = _jparse(s, i)
            while i < n and s[i] in _JWS:
                i += 1
            i += 1  # ':'
            v, i = _jparse(s, i)
            items.append((k.val, v))
            while i < n and s[i] in _JWS:
                i += 1
            if i < n and s[i] == ",":
                i += 1
                continue
            i += 1  # '}'
            break
        return _JV("obj", s[start:i], items=items), i
    if c == "[":
        i += 1
        items = []
        while True:
            while i < n and s[i] in _JWS:
                i += 1
            if i < n and s[i] == "]":
                i += 1
                break
            v, i = _jparse(s, i)
            items.append(v)
            while i < n and s[i] in _JWS:
                i += 1
            if i < n and s[i] == ",":
                i += 1
                continue
            i += 1
            break
        return _JV("arr", s[start:i], items=items), i
    if c == '"':
        i += 1
        while s[i] != '"':
            i += 2 if s[i] == "\\" else 1
        i += 1
        raw = s[start:i]
        return _JV("str", raw, json.loads(raw)), i
    m = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?").match(s, i)
    if m:
        raw = m.group(0)
        return _JV("num", raw, float(raw)), m.end()
    for word in ("true", "false", "null"):
        if s.startswith(word, i):
            return _JV(word, word, None), i + len(word)
    raise ValueError("invalid json")


def _jv_string(v):
    if v is None:
        return ""
    if v.kind == "str":
        return v.val
    if v.kind == "num":
        if re.fullmatch(r"-?\d+", v.raw):
            return v.raw
        return _json_num_text(v.val)
    if v.kind == "null":
        return ""
    return v.raw


def _split_gpath(path):
    """Split a gjson path into components on unescaped '.' / '|', keeping
    parenthesised query sections intact."""
    parts = []
    cur = []
    depth = 0
    i = 0
    while i < len(path):
        c = path[i]
        if c == "\\" and i + 1 < len(path):
            cur.append(path[i + 1])
            i += 2
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == '"' and depth > 0:
            j = i + 1
            while j < len(path) and path[j] != '"':
                j += 2 if path[j] == "\\" else 1
            cur.append(path[i:j + 1])
            i = j + 1
            continue
        if c in ".|" and depth <= 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _gmatch(pat, key):
    if "*" not in pat and "?" not in pat:
        return pat == key
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pat)
    return re.fullmatch(rx, key, re.S) is not None


_GQ_RE = re.compile(r"^#\((.*?)\s*(==|!=|<=|>=|<|>|%|!%)\s*(.*)\)(#?)$|^#\((.*)\)(#?)$", re.S)


def _gq_literal(lit):
    lit = lit.strip()
    if lit.startswith('"'):
        try:
            return json.loads(lit)
        except ValueError:
            return lit.strip('"')
    if lit in ("true", "false"):
        return lit == "true"
    if lit == "null":
        return None
    try:
        return float(lit)
    except ValueError:
        return lit


def _gq_test(elem, lhs_path, op, rhs):
    v = _gwalk(elem, _split_gpath(lhs_path)) if lhs_path else elem
    if v is None:
        return False
    if op is None:
        return True
    if isinstance(rhs, bool):
        lv = v.kind == "true" if v.kind in ("true", "false") else None
        if lv is None:
            return False
        rv = rhs
    elif isinstance(rhs, float):
        if v.kind != "num":
            return False
        lv, rv = v.val, rhs
    elif rhs is None:
        return (v.kind == "null") == (op == "==")
    else:
        if v.kind != "str":
            return False
        lv, rv = v.val, rhs
    if op == "==":
        return lv == rv
    if op == "!=":
        return lv != rv
    if op in ("%", "!%"):
        ok = isinstance(lv, str) and _gmatch(rv, lv)
        return ok if op == "%" else not ok
    try:
        return {"<": lv < rv, "<=": lv <= rv, ">": lv > rv, ">=": lv >= rv}[op]
    except TypeError:
        return False


def _compose_arr(vals):
    raw = "[" + ",".join(v.raw for v in vals) + "]"
    return _JV("arr", raw, items=list(vals))


def _gwalk(v, parts):
    for idx, p in enumerate(parts):
        if v is None:
            return None
        rest = parts[idx + 1:]
        if v.kind == "arr":
            if p == "#":
                if not rest:
                    n = len(v.items)
                    return _JV("num", str(n), float(n))
                out = []
                for e in v.items:
                    r = _gwalk(e, rest)
                    if r is not None:
                        out.append(r)
                return _compose_arr(out)
            m = _GQ_RE.match(p)
            if m:
                if m.group(2) is not None:
                    lhs, op, rhs, allf = m.group(1), m.group(2), _gq_literal(m.group(3)), m.group(4)
                else:
                    lhs, op, rhs, allf = m.group(5), None, None, m.group(6)
                matches = [e for e in v.items if _gq_test(e, lhs.strip(), op, rhs)]
                if allf:
                    if not rest:
                        return _compose_arr(matches)
                    out = [r for r in (_gwalk(e, rest) for e in matches) if r is not None]
                    return _compose_arr(out)
                v = matches[0] if matches else None
                continue
            if re.fullmatch(r"\d+", p):
                i = int(p)
                v = v.items[i] if i < len(v.items) else None
                continue
            return None
        if v.kind == "obj":
            found = None
            for k, child in v.items:
                if _gmatch(p, k):
                    found = child
                    break
            v = found
            continue
        return None
    return v


def fn_gjson_path(expr, data):
    data = strval(data)
    if data == "":
        return ""
    try:
        _strict_json(data)
        root, _ = _jparse(data, 0)
    except (ValueError, IndexError) as e:
        raise TemplateError("invalid json: %s" % e)
    expr = _s(expr)
    if expr == "":
        return ""
    return _jv_string(_gwalk(root, _split_gpath(expr)))


# --- misc helpers -------------------------------------------------------------

_POSIX_CLASSES = {
    "alnum": "0-9A-Za-z", "alpha": "A-Za-z", "ascii": "\\x00-\\x7f", "blank": "\\t ",
    "cntrl": "\\x00-\\x1f\\x7f", "digit": "0-9", "graph": "!-~", "lower": "a-z",
    "print": " -~", "punct": "!-/:-@\\[-`{-~", "space": "\\t\\n\\v\\f\\r ",
    "upper": "A-Z", "word": "0-9A-Za-z_", "xdigit": "0-9A-Fa-f",
}
_PERL_IN_CLASS = {"d": "0-9", "w": "0-9A-Za-z_", "s": "\\t\\n\\f\\r "}
_PERL_NEG = {"D": "^0-9", "W": "^0-9A-Za-z_", "S": "^\\t\\n\\f\\r "}
_UNI_CLASSES = {
    "L": "^\\W\\d_", "Lu": "A-Z\\u00c0-\\u00de", "Ll": "a-z\\u00df-\\u00ff",
    "N": "\\d", "Nd": "\\d", "Greek": "\\u0370-\\u03ff\\u1f00-\\u1fff",
    "Han": "\\u2e80-\\u2fdf\\u3005\\u3007\\u3021-\\u3029\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff",
    "Latin": "A-Za-z\\u00aa\\u00ba\\u00c0-\\u00d6\\u00d8-\\u00f6\\u00f8-\\u024f",
    "Cyrillic": "\\u0400-\\u052f", "P": "!-#%-*,-/:;?@\\[-\\]_{}\\u00a1\\u00a7\\u00ab\\u00b6\\u00b7\\u00bb\\u00bf",
    "Z": "\\s", "Zs": " \\u00a0\\u1680\\u2000-\\u200a\\u202f\\u205f\\u3000",
    "S": "$+<->^`|~\\u00a2-\\u00a6\\u00a8\\u00a9\\u00ac\\u00ae-\\u00b1\\u00b4\\u00d7\\u00f7",
}


@functools.lru_cache(maxsize=512)
def _go_to_py_regex(p):
    """Translate Go RE2 syntax into Python `re` syntax."""
    out = []
    i = 0
    n = len(p)
    in_class = False
    class_start = False

    def uni(name, neg):
        body = _UNI_CLASSES.get(name)
        if body is None:
            raise re.error("invalid character class range: \\p{%s}" % name)
        if body.startswith("^"):
            # only expressible as negated class
            if in_class:
                raise re.error("unsupported \\p class inside brackets")
            return "[%s]" % body[1:] if neg else "[%s]" % body
        if in_class:
            if neg:
                raise re.error("unsupported \\P class inside brackets")
            return body
        return "[%s%s]" % ("^" if neg else "", body)

    while i < n:
        c = p[i]
        if c == "\\" and i + 1 < n:
            d = p[i + 1]
            if d == "Q":
                j = p.find("\\E", i + 2)
                lit = p[i + 2:] if j < 0 else p[i + 2:j]
                out.append("".join(("\\" + ch) if not ch.isalnum() else ch for ch in lit))
                i = n if j < 0 else j + 2
                continue
            if d == "x" and p.startswith("{", i + 2):
                j = p.find("}", i + 3)
                hx = p[i + 3:j] if j > 0 else ""
                if not re.fullmatch(r"[0-9a-fA-F]{1,8}", hx) or int(hx, 16) > 0x10FFFF:
                    raise re.error("invalid escape sequence: \\x{%s}" % hx)
                out.append("\\U%08x" % int(hx, 16))
                i = j + 1
                class_start = False
                continue
            if d == "z" and not in_class:
                out.append("\\Z")
                i += 2
                continue
            if d in "pP":
                neg = d == "P"
                if i + 2 < n and p[i + 2] == "{":
                    j = p.find("}", i + 3)
                    if j < 0:
                        raise re.error("missing closing }")
                    name = p[i + 3:j]
                    i = j + 1
                else:
                    name = p[i + 2:i + 3]
                    i += 3
                if name.startswith("^"):
                    neg, name = not neg, name[1:]
                out.append(uni(name, neg))
                continue
            if d in _PERL_IN_CLASS:
                body = _PERL_IN_CLASS[d]
                out.append(body if in_class else "[%s]" % body)
                i += 2
                continue
            if d in _PERL_NEG:
                if in_class:
                    out.append("\\" + d)
                else:
                    out.append("[%s]" % _PERL_NEG[d])
                i += 2
                continue
            out.append(p[i:i + 2])
            i += 2
            class_start = False
            continue
        if in_class:
            if c == "[" and p.startswith("[:", i):
                j = p.find(":]", i + 2)
                if j > 0:
                    name = p[i + 2:j]
                    neg = name.startswith("^")
                    if neg:
                        name = name[1:]
                    if name in _POSIX_CLASSES and not neg:
                        out.append(_POSIX_CLASSES[name])
                        i = j + 2
                        class_start = False
                        continue
                out.append("\\[")
                i += 1
                continue
            if c == "[":
                out.append("\\[")
                i += 1
                continue
            if c == "]" and not class_start:
                in_class = False
                out.append("]")
                i += 1
                continue
            if c == "^" and class_start and out and out[-1] == "[":
                out.append("^")
                i += 1
                continue
            class_start = False
            if c in "&~|-" and p[i:i + 2] in ("&&", "~~", "||", "--"):
                out.append("\\" + c)
                i += 1
                continue
            out.append(c)
            i += 1
            continue
        if c == "[":
            in_class = True
            class_start = True
            out.append("[")
            i += 1
            if i < n and p[i] == "^":
                out.append("^")
                i += 1
            continue
        if c == "(" and p.startswith("(?<", i) and not p.startswith("(?<=", i) \
                and not p.startswith("(?<!", i):
            out.append("(?P<")
            i += 3
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _go_regex(pattern):
    pattern = _s(pattern)
    try:
        return re.compile(_go_to_py_regex(pattern))
    except re.error as e:
        raise TemplateError("regexp: Compile(%s): %s" % (go_quote(pattern), e))
    except Exception as e:
        raise TemplateError("regexp: Compile(%s): %s" % (go_quote(pattern), e))


class _NilList(list):
    """Empty result standing in for a Go nil slice (marshals as null)."""


def _json_dumps(v, **kw):
    # Go's encoding/json writes map keys in sorted order
    try:
        return json.dumps(v, sort_keys=True, default=str, **kw)
    except TypeError:
        return json.dumps(v, default=str, **kw)


def _to_json(v):
    if isinstance(v, _NilList):
        return "null"
    return _json_dumps(v, separators=(",", ":"))


def fn_regex_find_all_submatch(pattern, s):
    m = _go_regex(strval(pattern)).search(strval(s))
    if not m:
        return _NilList()
    return [m.group(0)] + [g if g is not None else "" for g in m.groups()]


def fn_regex_find_first_submatch(pattern, s):
    m = _go_regex(strval(pattern)).search(strval(s))
    if not m or not m.groups():
        return ""
    g = m.group(1)
    return g if g is not None else ""


def fn_hmac_sha256(secret, data):
    import hashlib
    import hmac
    return hmac.new(encode_str(strval(secret)), encode_str(strval(data)), hashlib.sha256).hexdigest()


def fn_is_last_index(i, arr):
    if arr is None:
        n = 0
    elif isinstance(arr, (list, tuple, dict, str, bytes)):
        n = len(arr)
    else:
        raise TemplateError("isLastIndex: invalid array type %s" % go_type(arr))
    return to_int64(i) == n - 1


def fn_html_escape_string(s):
    s = strval(s)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;").replace("\x00", "�"))


FUNCS = {
    # builtins
    "eq": fn_eq, "ne": fn_ne, "lt": fn_lt, "gt": fn_gt, "le": fn_le, "ge": fn_ge,
    "and": None, "or": None, "not": fn_not,
    "print": go_sprint, "printf": go_sprintf, "println": go_sprintln,
    "html": fn_html, "js": fn_js, "urlquery": fn_urlquery,
    "len": fn_len, "index": fn_index, "slice": fn_slice, "call": fn_call,
    # strings
    "contains": lambda sub, s: _s(sub) in _s(s),
    "hasPrefix": lambda p, s: _s(s).startswith(_s(p)),
    "hasSuffix": lambda p, s: _s(s).endswith(_s(p)),
    "replace": lambda old, new, src: _s(src).replace(_s(old), _s(new)),
    "trim": lambda s: _s(s).strip(),
    "trimAll": lambda cut, s: _s(s).strip(_s(cut)),
    "trimPrefix": lambda p, s: _s(s)[len(p):] if _s(s).startswith(_s(p)) else s,
    "trimSuffix": lambda p, s: _s(s)[:len(s) - len(p)] if p and _s(s).endswith(_s(p)) else s,
    "upper": lambda s: _s(s).upper(),
    "lower": lambda s: _s(s).lower(),
    "title": fn_title,
    "split": fn_split,
    "splitList": fn_split_list,
    "join": fn_join,
    "repeat": fn_repeat,
    "nospace": lambda s: "".join(_s(s).split()),
    "toString": strval,
    "quote": lambda *a: " ".join(go_quote(strval(x)) for x in a if x is not None),
    "squote": lambda *a: " ".join("'" + strval(x) + "'" for x in a if x is not None),
    "cat": lambda *a: " ".join(strval(x) for x in a if x is not None),
    "substr": fn_substr,
    "regexMatch": fn_regex_match,
    # defaults
    "default": fn_default, "empty": fn_empty, "coalesce": fn_coalesce, "ternary": fn_ternary,
    # encoding
    "b64enc": fn_b64enc, "b64dec": fn_b64dec,
    "toJson": lambda v: _to_json(v),
    # env
    "env": lambda name: os.environ.get(_s(name), ""),
    # math
    "add": fn_add,
    "add1": lambda a: to_int64(a) + 1,
    "sub": lambda a, b: to_int64(a) - to_int64(b),
    "mul": fn_mul,
    "div": lambda a, b: _go_div(to_int64(a), to_int64(b)),
    "mod": lambda a, b: _go_mod(to_int64(a), to_int64(b)),
    "max": fn_max,
    "min": fn_min,
    "int": to_int64,
    "int64": to_int64,
    "atoi": lambda s: to_int64(s),
    # collections
    "list": lambda *a: list(a),
    "dict": fn_dict,
    # uuid
    "uuidv4": lambda: str(uuid.uuid4()),
    "uuid": lambda: str(uuid.uuid4()),
    "uuidv5": lambda data: str(uuid.uuid5(uuid.NAMESPACE_OID, strval(data))),
    # queries
    "jsonPath": fn_json_path,
    "gJsonPath": fn_gjson_path,
    "xmlPath": fn_xml_path,
    # regex / crypto / misc
    "regexFindAllSubmatch": fn_regex_find_all_submatch,
    "regexFindFirstSubmatch": fn_regex_find_first_submatch,
    "hmacSHA256": fn_hmac_sha256,
    "isLastIndex": fn_is_last_index,
    "htmlEscapeString": fn_html_escape_string,
}


# --- additional sprig-compatible functions -----------------------------------

def _to_float(v):
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return 0.0
    return 0.0


def _as_list(v, name="list"):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    raise TemplateError("Cannot find %s on type %s" % (name, go_type(v)))


def _hash_hex(algo):
    import hashlib

    def f(s):
        return hashlib.new(algo, encode_str(strval(s))).hexdigest()
    return f


def _adler32(s):
    import zlib
    return str(zlib.adler32(encode_str(strval(s))))


def _b32enc(s):
    return base64.b32encode(encode_str(strval(s))).decode("ascii")


def _b32dec(s):
    try:
        return decode_bytes(base64.b32decode(strval(s)))
    except Exception as e:
        return str(e)


def _trunc(c, s):
    c = to_int64(c)
    s = strval(s)
    if c < 0 and len(s) + c > 0:
        return s[len(s) + c:]
    if c >= 0 and len(s) > c:
        return s[:c]
    return s


def _abbrev(width, s):
    width = to_int64(width)
    s = strval(s)
    if width < 4 or len(s) <= width:
        return s
    return s[:width - 3] + "..."


def _initials(s):
    return "".join(w[0] for w in strval(s).split() if w)


def _rand_str(chars):
    import random

    def f(n):
        return "".join(random.choice(chars) for _ in range(max(0, to_int64(n))))
    return f


def _indent(n, s):
    pad = " " * to_int64(n)
    return pad + strval(s).replace("\n", "\n" + pad)


def _words(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", strval(s))
    return [w for w in re.split(r"[^A-Za-z0-9]+", s) if w]


def _snake(s):
    return "_".join(w.lower() for w in _words(s))


def _kebab(s):
    return "-".join(w.lower() for w in _words(s))


def _camel(s):
    return "".join(w[:1].upper() + w[1:] for w in re.split(r"[_\-\s]+", strval(s)) if w)


def _swapcase(s):
    return strval(s).swapcase()


def _untitle(s):
    return " ".join(w[:1].lower() + w[1:] for w in strval(s).split(" "))


def _wrap(width, s, sep="\n"):
    import textwrap
    return sep.join(textwrap.wrap(strval(s), max(1, to_int64(width)))) if s else ""


def _plural(one, many, n):
    return strval(one) if to_int64(n) == 1 else strval(many)


def _regex_find(regex, s):
    m = _go_regex(regex).search(strval(s))
    return m.group(0) if m else ""


def _regex_find_all(regex, s, n=-1):
    n = to_int64(n)
    out = [m.group(0) for m in _go_regex(regex).finditer(strval(s))]
    if n >= 0:
        out = out[:n]
    return out


def _go_repl(repl):
    # Go expansion: $1, ${1}, ${name}; $$ is literal $
    def f(m):
        def sub(mm):
            tok = mm.group(0)
            if tok == "$$":
                return "$"
            name = mm.group(1) or mm.group(2)
            try:
                g = m.group(int(name)) if name.isdigit() else m.group(name)
            except (IndexError, error_cls):
                g = ""
            return g or ""
        return re.sub(r"\$\$|\$\{(\w+)\}|\$(\w+)", sub, repl)
    return f


error_cls = re.error


def _regex_replace_all(regex, s, repl):
    return _go_regex(regex).sub(_go_repl(strval(repl)), strval(s))


def _regex_replace_all_literal(regex, s, repl):
    r = strval(repl)
    return _go_regex(regex).sub(lambda m: r, strval(s))


def _regex_split(regex, s, n=-1):
    n = to_int64(n)
    parts = _go_regex(regex).split(strval(s)) if n != 0 else []
    if n > 0 and len(parts) > n:
        rx = _go_regex(regex)
        parts = rx.split(strval(s), maxsplit=n - 1)
    return parts


def _seq(*args):
    a = [to_int64(x) for x in args]
    if len(a) == 1:
        start, step, end = 1, 1 if a[0] >= 1 else -1, a[0]
    elif len(a) == 2:
        start, end = a
        step = 1 if end >= start else -1
    elif len(a) == 3:
        start, step, end = a
    else:
        return ""
    if step == 0:
        return ""
    out = []
    i = start
    while (step > 0 and i <= end) or (step < 0 and i >= end):
        out.append(str(i))
        i += step
    return " ".join(out)


def _until_step(start, stop, step):
    start, stop, step = to_int64(start), to_int64(stop), to_int64(step)
    if step == 0:
        return []
    return list(range(start, stop, step))


def _first(v):
    v = _as_list(v, "first")
    return v[0] if v else None


def _last(v):
    v = _as_list(v, "last")
    return v[-1] if v else None


def _uniq(v):
    out = []
    for x in _as_list(v, "uniq"):
        if x not in out:
            out.append(x)
    return out


def _sort_alpha(v):
    if isinstance(v, (list, tuple)):
        return sorted(strval(x) for x in v)
    return [strval(v)]


def _keys(*dicts):
    out = []
    for d in dicts:
        out.extend(d.keys())
    return out


def _values(d):
    return list(d.values())


def _pick(d, *ks):
    return {k: d[k] for k in ks if k in d}


def _omit(d, *ks):
    return {k: v for k, v in d.items() if k not in ks}


def _set(d, k, v):
    d[k] = v
    return d


def _unset(d, k):
    d.pop(k, None)
    return d


def _merge(dst, *srcs):
    for s in srcs:
        for k, v in s.items():
            if k not in dst:
                dst[k] = v
    return dst


def _merge_overwrite(dst, *srcs):
    for s in srcs:
        dst.update(s)
    return dst


def _dig(*args):
    if len(args) < 3:
        raise TemplateError("dig needs at least three arguments")
    d = args[-1]
    default = args[-2]
    for k in args[:-2]:
        if isinstance(d, dict) and k in d:
            d = d[k]
        else:
            return default
    return d


def _from_json(s):
    try:
        return json.loads(strval(s))
    except ValueError:
        return {}


def _to_pretty_json(v):
    return _json_dumps(v, indent=2, ensure_ascii=False)


def _to_raw_json(v):
    return _json_dumps(v, separators=(",", ":"), ensure_ascii=False)


def _now():
    return datetime.datetime.now().astimezone()


_GO_LAYOUT = [
    ("2006", "%Y"), ("January", "%B"), ("Jan", "%b"), ("Monday", "%A"), ("Mon", "%a"),
    ("MST", "%Z"), ("01", "%m"), ("02", "%d"), ("06", "%y"), ("15", "%H"), ("03", "%I"),
    ("04", "%M"), ("05", "%S"), ("PM", "%p"), ("-0700", "%z"), ("Z07:00", "\x00TZC"),
    ("-07:00", "\x00TZC"),
]


def _go_time_format(t, layout):
    out = []
    i = 0
    layout = strval(layout)
    while i < len(layout):
        if layout.startswith(".000000000", i) or layout.startswith(".999999999", i):
            out.append("." + "%09d" % (t.microsecond * 1000))
            i += 10
            continue
        if layout.startswith(".000000", i):
            out.append(".%06d" % t.microsecond)
            i += 7
            continue
        if layout.startswith(".000", i):
            out.append(".%03d" % (t.microsecond // 1000))
            i += 4
            continue
        for g, p in _GO_LAYOUT:
            if layout.startswith(g, i):
                if p == "\x00TZC":
                    off = t.utcoffset() or datetime.timedelta(0)
                    if off == datetime.timedelta(0) and g.startswith("Z"):
                        out.append("Z")
                    else:
                        z = t.strftime("%z")
                        out.append(z[:3] + ":" + z[3:])
                else:
                    out.append(t.strftime(p))
                i += len(g)
                break
        else:
            if layout.startswith("1", i):
                out.append(str(t.month))
            elif layout.startswith("2", i):
                out.append(str(t.day))
            elif layout.startswith("3", i):
                out.append(str(t.hour % 12 or 12))
            else:
                out.append(layout[i])
            i += 1
    return "".join(out)


def _to_time(v):
    if isinstance(v, datetime.datetime):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return datetime.datetime.fromtimestamp(v).astimezone()
    return _now()


def _date(fmt, t):
    return _go_time_format(_to_time(t), fmt)


def _date_in_zone(fmt, t, zone):
    t = _to_time(t)
    if strval(zone).upper() == "UTC":
        t = t.astimezone(datetime.timezone.utc)
    else:
        try:
            from zoneinfo import ZoneInfo
            t = t.astimezone(ZoneInfo(strval(zone)))
        except Exception:
            t = t.astimezone(datetime.timezone.utc)
    return _go_time_format(t, fmt)


def _unix_epoch(t):
    return str(int(_to_time(t).timestamp()))


def _date_modify(d, t):
    t = _to_time(t)
    return t + datetime.timedelta(seconds=parse_duration(strval(d)))


def _round(v, p, r_min=0.5):
    import decimal
    p = to_int64(p)
    q = Decimal(1).scaleb(-p)
    return float(Decimal(str(_to_float(v))).quantize(q, rounding=decimal.ROUND_HALF_UP))


def _typeis(t, v):
    return t == go_type(v)


def _kind_of(v):
    if v is None:
        return "invalid"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float64"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (list, tuple)):
        return "slice"
    if isinstance(v, dict):
        return "map"
    return "struct"


def _fail(msg):
    raise TemplateError(strval(msg))


def _required(msg, v):
    if v is None or (isinstance(v, str) and v == ""):
        raise TemplateError(strval(msg))
    return v


def _without(lst, *vs):
    return [x for x in _as_list(lst, "without") if x not in vs]


def _compact(lst):
    return [x for x in _as_list(lst, "compact") if not fn_empty(x)]


def _has(needle, hay):
    return needle in _as_list(hay, "has") if hay is not None else False


def _rand_int(lo, hi):
    import random
    lo, hi = to_int64(lo), to_int64(hi)
    return random.randrange(lo, hi) if hi > lo else lo


def _shuffle(s):
    import random
    chars = list(strval(s))
    random.shuffle(chars)
    return "".join(chars)


def _float_list(vals):
    return [_to_float(v) for v in vals]


def _toStrings(v):
    if isinstance(v, (list, tuple)):
        return [strval(x) for x in v]
    return [strval(v)]


def _url_parse(s):
    p = urllib.parse.urlsplit(strval(s))
    return {"scheme": p.scheme, "host": p.netloc, "hostname": p.hostname or "",
            "path": p.path, "query": p.query, "opaque": "", "fragment": p.fragment,
            "userinfo": p.username or ""}


SPRIG_EXTRA = {
    "trunc": _trunc, "abbrev": _abbrev, "initials": _initials, "untitle": _untitle,
    "randAlphaNum": _rand_str("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"),
    "randAlpha": _rand_str("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    "randNumeric": _rand_str("0123456789"),
    "randAscii": _rand_str("".join(chr(c) for c in range(33, 127))),
    "wrap": lambda w, s: _wrap(w, s), "wrapWith": lambda w, sep, s: _wrap(w, s, strval(sep)),
    "plural": _plural, "snakecase": _snake, "camelcase": _camel, "kebabcase": _kebab,
    "swapcase": _swapcase, "shuffle": _shuffle, "indent": _indent,
    "nindent": lambda n, s: "\n" + _indent(n, s),
    "trimall": lambda cut, s: strval(s).strip(strval(cut)),
    "sha1sum": _hash_hex("sha1"), "sha256sum": _hash_hex("sha256"),
    "sha512sum": _hash_hex("sha512"), "md5sum": _hash_hex("md5"), "adler32sum": _adler32,
    "b32enc": _b32enc, "b32dec": _b32dec,
    "regexFind": _regex_find, "mustRegexFind": _regex_find,
    "regexFindAll": _regex_find_all, "mustRegexFindAll": _regex_find_all,
    "mustRegexMatch": fn_regex_match,
    "regexReplaceAll": _regex_replace_all, "mustRegexReplaceAll": _regex_replace_all,
    "regexReplaceAllLiteral": _regex_replace_all_literal,
    "mustRegexReplaceAllLiteral": _regex_replace_all_literal,
    "regexSplit": _regex_split, "mustRegexSplit": _regex_split,
    "regexQuoteMeta": lambda s: re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", strval(s)),
    "seq": _seq, "until": lambda n: _until_step(0, n, 1 if to_int64(n) >= 0 else -1),
    "untilStep": _until_step,
    "first": _first, "mustFirst": _first, "last": _last, "mustLast": _last,
    "rest": lambda v: _as_list(v, "rest")[1:], "mustRest": lambda v: _as_list(v, "rest")[1:],
    "initial": lambda v: _as_list(v, "initial")[:-1],
    "mustInitial": lambda v: _as_list(v, "initial")[:-1],
    "append": lambda v, x: _as_list(v, "append") + [x],
    "push": lambda v, x: _as_list(v, "push") + [x],
    "mustAppend": lambda v, x: _as_list(v, "append") + [x],
    "mustPush": lambda v, x: _as_list(v, "push") + [x],
    "prepend": lambda v, x: [x] + _as_list(v, "prepend"),
    "mustPrepend": lambda v, x: [x] + _as_list(v, "prepend"),
    "concat": lambda *ls: [x for l in ls for x in _as_list(l, "concat")],
    "reverse": lambda v: _as_list(v, "reverse")[::-1],
    "mustReverse": lambda v: _as_list(v, "reverse")[::-1],
    "uniq": _uniq, "mustUniq": _uniq, "without": _without, "mustWithout": _without,
    "has": _has, "mustHas": _has, "compact": _compact, "mustCompact": _compact,
    "sortAlpha": _sort_alpha, "tuple": lambda *a: list(a),
    "keys": _keys, "values": _values, "pick": _pick, "omit": _omit,
    "get": lambda d, k: d.get(k, "") if isinstance(d, dict) else "",
    "set": _set, "unset": _unset, "hasKey": lambda d, k: isinstance(d, dict) and k in d,
    "pluck": lambda k, *ds: [d[k] for d in ds if isinstance(d, dict) and k in d],
    "merge": _merge, "mustMerge": _merge, "mergeOverwrite": _merge_overwrite,
    "mustMergeOverwrite": _merge_overwrite, "dig": _dig,
    "fromJson": _from_json, "mustFromJson": _from_json,
    "mustToJson": lambda v: _to_json(v),
    "toPrettyJson": _to_pretty_json, "mustToPrettyJson": _to_pretty_json,
    "toRawJson": _to_raw_json, "mustToRawJson": _to_raw_json,
    "now": _now, "date": _date, "dateInZone": _date_in_zone, "date_in_zone": _date_in_zone,
    "unixEpoch": _unix_epoch, "dateModify": _date_modify, "date_modify": _date_modify,
    "htmlDate": lambda t: _go_time_format(_to_time(t), "2006-01-02"),
    "htmlDateInZone": lambda t, z: _date_in_zone("2006-01-02", t, z),
    "toDate": lambda fmt, s: _now(),
    "float64": _to_float, "toDecimal": lambda s: int(strval(s), 8) if re.fullmatch(r"[0-7]+", strval(s)) else 0,
    "toStrings": _toStrings,
    "floor": lambda v: float(math.floor(_to_float(v))),
    "ceil": lambda v: float(math.ceil(_to_float(v))),
    "round": _round,
    "addf": lambda *v: sum(_float_list(v)),
    "add1f": lambda v: _to_float(v) + 1,
    "subf": lambda a, *v: _to_float(a) - sum(_float_list(v)),
    "mulf": lambda a, *v: functools.reduce(lambda x, y: x * y, _float_list(v), _to_float(a)),
    "divf": lambda a, *v: functools.reduce(lambda x, y: x / y, _float_list(v), _to_float(a)),
    "maxf": lambda a, *v: max([_to_float(a)] + _float_list(v)),
    "minf": lambda a, *v: min([_to_float(a)] + _float_list(v)),
    "biggest": fn_max, "randInt": _rand_int,
    "typeOf": go_type, "typeIs": _typeis, "typeIsLike": _typeis,
    "kindOf": _kind_of, "kindIs": lambda k, v: k == _kind_of(v),
    "deepEqual": lambda a, b: a == b,
    "fail": _fail, "required": _required,
    "all": lambda *a: all(is_true(x) for x in a),
    "any": lambda *a: any(is_true(x) for x in a),
    "urlParse": _url_parse,
}
for _k, _v in SPRIG_EXTRA.items():
    FUNCS.setdefault(_k, _v)


# ---------------------------------------------------------------------------
# Template lexer
# ---------------------------------------------------------------------------

KEYWORDS = {"if", "else", "end", "range", "with", "define", "template", "block", "break", "continue"}
WS = " \t\r\n"
IDENT_RE = re.compile(r"[^\W\d]\w*")
VAR_RE = re.compile(r"\$\w*")
FIELD_RE = re.compile(r"\.([^\W\d]\w*)")
NUM_RE = re.compile(
    r"[+-]?(?:0[xX][0-9a-fA-F_]+(?:\.[0-9a-fA-F_]*)?(?:[pP][+-]?\d+)?"
    r"|0[bB][01_]+|0[oO][0-7_]+"
    r"|(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d[\d_]*)?)"
)
SIMPLE_ESC = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
              "v": "\v", "\\": "\\", '"': '"', "'": "'"}


class Tok:
    __slots__ = ("kind", "val", "space")

    def __init__(self, kind, val=None, space=False):
        self.kind = kind
        self.val = val
        self.space = space

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


def go_unescape(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= n:
            raise TemplateError("bad escape in string")
        e = s[i]
        if e in SIMPLE_ESC:
            out.append(SIMPLE_ESC[e])
            i += 1
        elif e in "xuU":
            ln = {"x": 2, "u": 4, "U": 8}[e]
            h = s[i + 1:i + 1 + ln]
            if len(h) != ln or not re.fullmatch(r"[0-9a-fA-F]+", h):
                # lenient: keep the sequence verbatim (e.g. regex \x{41})
                out.append("\\" + e)
                i += 1
                continue
            out.append(chr(int(h, 16)))
            i += 1 + ln
        elif e in "01234567":
            o = s[i:i + 3]
            if len(o) != 3 or not re.fullmatch(r"[0-7]+", o):
                # lenient: keep the sequence verbatim (e.g. regex backrefs \1)
                out.append("\\" + e)
                i += 1
                continue
            out.append(chr(int(o, 8)))
            i += 3
        else:
            # lenient: keep unknown escapes verbatim so regex patterns such
            # as "(\\d+)" or "\\." written with a single backslash still work
            out.append("\\" + e)
            i += 1
    return "".join(out)


def parse_number(text):
    t = text.replace("_", "")
    sign = -1 if t.startswith("-") else 1
    body = t.lstrip("+-")
    try:
        low = body.lower()
        if low.startswith("0x"):
            if "." in low or "p" in low:
                return sign * float.fromhex(body)
            return sign * int(body, 16)
        if low.startswith("0b"):
            return sign * int(body[2:], 2)
        if low.startswith("0o"):
            return sign * int(body[2:], 8)
        if re.fullmatch(r"0[0-7]+", body):
            return sign * int(body, 8)
        if re.fullmatch(r"\d+", body):
            return sign * int(body)
        return sign * float(body)
    except ValueError:
        raise TemplateError("bad number syntax: %q" % text)


def lex(src):
    items = []
    pos = 0
    n = len(src)
    trim_next = False
    while True:
        idx = src.find("{{", pos)
        if idx < 0:
            text = src[pos:]
            if trim_next:
                text = text.lstrip(WS)
            if text:
                items.append(("text", text))
            break
        text = src[pos:idx]
        if trim_next:
            text = text.lstrip(WS)
        p = idx + 2
        if p + 1 < n and src[p] == "-" and src[p + 1] in WS:
            text = text.rstrip(WS)
            p += 1
        if text:
            items.append(("text", text))
        trim_next = False
        # comment
        q = p
        while q < n and src[q] in WS:
            q += 1
        if src.startswith("/*", q):
            end = src.find("*/", q + 2)
            if end < 0:
                raise TemplateError("unclosed comment")
            r = end + 2
            while r < n and src[r] in WS:
                r += 1
            if src.startswith("-}}", r) and src[r - 1] in WS:
                trim_next = True
                pos = r + 3
            elif src.startswith("}}", r):
                pos = r + 2
            else:
                raise TemplateError("comment ends before closing delimiter")
            continue
        toks = []
        space = False
        while True:
            if p >= n:
                raise TemplateError("unclosed action")
            c = src[p]
            if c in WS:
                while p < n and src[p] in WS:
                    p += 1
                space = True
                continue
            if src.startswith("}}", p):
                p += 2
                break
            if src.startswith("-}}", p) and p > 0 and src[p - 1] in WS:
                p += 3
                trim_next = True
                break
            sp = space
            space = False
            if c == "|":
                toks.append(Tok("pipe", None, sp))
                p += 1
            elif c == "(":
                toks.append(Tok("lparen", None, sp))
                p += 1
            elif c == ")":
                toks.append(Tok("rparen", None, sp))
                p += 1
            elif c == ",":
                toks.append(Tok("comma", None, sp))
                p += 1
            elif src.startswith(":=", p):
                toks.append(Tok("decl", None, sp))
                p += 2
            elif c == "=":
                toks.append(Tok("assign", None, sp))
                p += 1
            elif c == '"':
                q = p + 1
                while True:
                    if q >= n:
                        raise TemplateError("unterminated quoted string")
                    if src[q] == "\\":
                        q += 2
                        continue
                    if src[q] == '"':
                        break
                    q += 1
                toks.append(Tok("str", go_unescape(src[p + 1:q]), sp))
                p = q + 1
            elif c == "`":
                q = src.find("`", p + 1)
                if q < 0:
                    raise TemplateError("unterminated raw quoted string")
                toks.append(Tok("str", src[p + 1:q], sp))
                p = q + 1
            elif c == "'":
                q = p + 1
                while True:
                    if q >= n:
                        raise TemplateError("unterminated character constant")
                    if src[q] == "\\":
                        q += 2
                        continue
                    if src[q] == "'":
                        break
                    q += 1
                val = go_unescape(src[p + 1:q])
                if len(val) != 1:
                    raise TemplateError("malformed character constant")
                toks.append(Tok("num", ord(val), sp))
                p = q + 1
            elif c == "$":
                m = VAR_RE.match(src, p)
                toks.append(Tok("var", m.group(0), sp))
                p = m.end()
            elif c == "." and not (p + 1 < n and src[p + 1].isdigit()):
                m = FIELD_RE.match(src, p)
                if m:
                    toks.append(Tok("field", m.group(1), sp))
                    p = m.end()
                else:
                    toks.append(Tok("dot", None, sp))
                    p += 1
            elif c.isdigit() or c == "." or (c in "+-" and p + 1 < n and (src[p + 1].isdigit() or src[p + 1] == ".")):
                m = NUM_RE.match(src, p)
                if not m or m.end() == p:
                    raise TemplateError("bad number syntax")
                toks.append(Tok("num", parse_number(m.group(0)), sp))
                p = m.end()
            else:
                m = IDENT_RE.match(src, p)
                if not m:
                    raise TemplateError("unexpected %r in command" % c)
                word = m.group(0)
                if word in KEYWORDS:
                    toks.append(Tok("kw", word, sp))
                elif word in ("true", "false"):
                    toks.append(Tok("const", word == "true", sp))
                elif word == "nil":
                    toks.append(Tok("nil", None, sp))
                else:
                    toks.append(Tok("ident", word, sp))
                p = m.end()
        items.append(("action", toks))
        pos = p
    return items


# ---------------------------------------------------------------------------
# Template parser
# ---------------------------------------------------------------------------

class Text:
    __slots__ = ("s",)

    def __init__(self, s):
        self.s = s


class Action:
    __slots__ = ("pipe",)

    def __init__(self, pipe):
        self.pipe = pipe


class Control:
    __slots__ = ("kind", "pipe", "lst", "else_lst")

    def __init__(self, kind, pipe, lst, else_lst):
        self.kind = kind
        self.pipe = pipe
        self.lst = lst
        self.else_lst = else_lst


class TemplateCall:
    __slots__ = ("name", "pipe")

    def __init__(self, name, pipe):
        self.name = name
        self.pipe = pipe


class LoopCtl:
    __slots__ = ("kind",)

    def __init__(self, kind):
        self.kind = kind


class Pipe:
    __slots__ = ("decls", "is_assign", "cmds")

    def __init__(self, decls, is_assign, cmds):
        self.decls = decls
        self.is_assign = is_assign
        self.cmds = cmds


class Stream:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise TemplateError("unexpected end of action")
        self.i += 1
        return t


class Parser:
    def __init__(self, items):
        self.items = items
        self.i = 0
        self.vars = ["$"]
        self.loop = 0
        self.defs = {}

    def parse(self):
        lst, term = self.parse_list(())
        return lst

    def _parse_body(self):
        saved_vars, saved_loop = self.vars, self.loop
        self.vars, self.loop = ["$"], 0
        lst, term = self.parse_list(("end",))
        if term[0].val != "end" or len(term) > 1:
            raise TemplateError("unexpected tokens after end")
        self.vars, self.loop = saved_vars, saved_loop
        return lst

    def parse_template_call(self, k, toks):
        if not toks or toks[0].kind != "str":
            raise TemplateError("missing name in {{%s}}" % k)
        name = toks[0].val
        pipe = None
        if len(toks) > 1:
            pipe = self.parse_pipeline(toks[1:], k)
        if k == "block":
            self.defs[name] = self._parse_body()
        return TemplateCall(name, pipe)

    def parse_define(self, toks):
        if len(toks) != 1 or toks[0].kind != "str":
            raise TemplateError("malformed {{define}}")
        self.defs[toks[0].val] = self._parse_body()

    def parse_list(self, terms):
        nodes = []
        while self.i < len(self.items):
            kind, v = self.items[self.i]
            self.i += 1
            if kind == "text":
                nodes.append(Text(v))
                continue
            toks = v
            if not toks:
                raise TemplateError("missing value for command")
            t0 = toks[0]
            if t0.kind == "kw":
                k = t0.val
                if k in ("end", "else"):
                    if k in terms:
                        return nodes, toks
                    raise TemplateError("unexpected {{%s}}" % k)
                if k in ("if", "with", "range"):
                    nodes.append(self.parse_control(k, toks[1:]))
                    continue
                if k in ("break", "continue"):
                    if len(toks) != 1:
                        raise TemplateError("unexpected token in {{%s}}" % k)
                    if self.loop <= 0:
                        raise TemplateError("{{%s}} outside {{range}}" % k)
                    nodes.append(LoopCtl(k))
                    continue
                if k in ("template", "block"):
                    nodes.append(self.parse_template_call(k, toks[1:]))
                    continue
                if k == "define":
                    self.parse_define(toks[1:])
                    continue
                raise TemplateError("unsupported action {{%s}}" % k)
            nodes.append(Action(self.parse_pipeline(toks, "command")))
        if terms:
            raise TemplateError("unexpected EOF")
        return nodes, None

    def parse_control(self, k, toks):
        mark = len(self.vars)
        pipe = self.parse_pipeline(toks, k)
        if k == "range":
            self.loop += 1
        lst, term = self.parse_list(("end", "else"))
        if k == "range":
            self.loop -= 1
        else_lst = None
        if term[0].val == "else":
            rest = term[1:]
            if rest and k in ("if", "with") and rest[0].kind == "kw" and rest[0].val in ("if", "with"):
                else_lst = [self.parse_control(rest[0].val, rest[1:])]
            else:
                if rest:
                    raise TemplateError("unexpected tokens after else")
                else_lst, term2 = self.parse_list(("end",))
                if len(term2) > 1:
                    raise TemplateError("unexpected tokens after end")
        elif len(term) > 1:
            raise TemplateError("unexpected tokens after end")
        del self.vars[mark:]
        return Control(k, pipe, lst, else_lst)

    def parse_pipeline(self, toks, context):
        s = Stream(toks)
        decls = []
        is_assign = False
        t0, t1 = s.peek(0), s.peek(1)
        if t0 is not None and t0.kind == "var" and t1 is not None:
            if t1.kind in ("decl", "assign"):
                decls = [t0.val]
                is_assign = t1.kind == "assign"
                s.i += 2
            elif t1.kind == "comma" and context == "range":
                t2, t3 = s.peek(2), s.peek(3)
                if t2 is not None and t2.kind == "var" and t3 is not None and t3.kind in ("decl", "assign"):
                    decls = [t0.val, t2.val]
                    is_assign = t3.kind == "assign"
                    s.i += 4
                else:
                    raise TemplateError("range can only initialize variables")
        if is_assign:
            for d in decls:
                if d not in self.vars:
                    raise TemplateError("undefined variable %r" % d)
        pipe = self.parse_pipe(s, decls, is_assign)
        if s.peek() is not None:
            raise TemplateError("unexpected %s in %s" % (s.peek().kind, context))
        if not is_assign:
            self.vars.extend(decls)
        return pipe

    def parse_pipe(self, s, decls=(), is_assign=False):
        cmds = []
        while True:
            cmd = self.parse_command(s)
            if cmds and cmd[0][0] in ("const", "nil", "dot"):
                raise TemplateError("non executable command in pipeline stage %d" % (len(cmds) + 1))
            cmds.append(cmd)
            t = s.peek()
            if t is None or t.kind == "rparen":
                break
            if t.kind == "pipe":
                s.next()
                continue
            raise TemplateError("unexpected %s in operand" % t.kind)
        return Pipe(list(decls), is_assign, cmds)

    def parse_command(self, s):
        args = []
        while True:
            t = s.peek()
            if t is None or t.kind in ("pipe", "rparen"):
                break
            args.append(self.parse_operand(s))
        if not args:
            raise TemplateError("missing value for command")
        return args

    def parse_operand(self, s):
        node = self.parse_term(s)
        chain = []
        while True:
            t = s.peek()
            if t is not None and t.kind == "field" and not t.space:
                chain.append(s.next().val)
            else:
                break
        if chain:
            k = node[0]
            if k == "field":
                node = ("field", node[1] + chain)
            elif k == "var":
                node = ("var", node[1], node[2] + chain)
            elif k in ("const", "nil", "dot", "ident"):
                raise TemplateError("unexpected . after term")
            else:
                node = ("chain", node, chain)
        return node

    def parse_term(self, s):
        t = s.next()
        k = t.kind
        if k == "ident":
            if t.val not in FUNCS:
                raise TemplateError('function "%s" not defined' % t.val)
            return ("ident", t.val)
        if k == "dot":
            return ("dot",)
        if k == "nil":
            return ("nil",)
        if k == "var":
            if t.val not in self.vars:
                raise TemplateError('undefined variable "%s"' % t.val)
            return ("var", t.val, [])
        if k == "field":
            return ("field", [t.val])
        if k in ("const", "num", "str"):
            return ("const", t.val)
        if k == "lparen":
            pipe = self.parse_pipe(s)
            r = s.next()
            if r.kind != "rparen":
                raise TemplateError("unclosed left paren")
            return ("pipe", pipe)
        raise TemplateError("unexpected %s in operand" % k)


# ---------------------------------------------------------------------------
# Template executor
# ---------------------------------------------------------------------------

MISSING = object()


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class Exec:
    def __init__(self, root, defs=None):
        self.vars = [["$", root]]
        self.out = []
        self.defs = defs or {}
        self.depth = 0

    def get_var(self, name):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                return self.vars[i][1]
        raise TemplateError("undefined variable: %s" % name)

    def set_var(self, name, value):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                self.vars[i][1] = value
                return
        raise TemplateError("undefined variable: %s" % name)

    def walk(self, dot, nodes):
        for n in nodes:
            t = type(n)
            if t is Text:
                self.out.append(n.s)
            elif t is Action:
                v = self.eval_pipeline(dot, n.pipe)
                if not n.pipe.decls:
                    self.out.append("<no value>" if v is None else go_str(v))
            elif t is Control:
                if n.kind == "range":
                    self.walk_range(dot, n)
                else:
                    mark = len(self.vars)
                    try:
                        v = self.eval_pipeline(dot, n.pipe)
                        if is_true(v):
                            self.walk(v if n.kind == "with" else dot, n.lst)
                        elif n.else_lst is not None:
                            self.walk(dot, n.else_lst)
                    finally:
                        del self.vars[mark:]
            elif t is LoopCtl:
                raise _Break() if n.kind == "break" else _Continue()
            elif t is TemplateCall:
                self.exec_template(dot, n)

    def exec_template(self, dot, n):
        tree = self.defs.get(n.name)
        if tree is None:
            tree = lookup_named_template(n.name)
        if tree is None:
            raise TemplateError('no such template "%s"' % n.name)
        data = None
        if n.pipe is not None:
            mark = len(self.vars)
            try:
                data = self.eval_pipeline(dot, n.pipe)
            finally:
                del self.vars[mark:]
        if self.depth > 100:
            raise TemplateError("exceeded maximum template depth")
        saved = self.vars
        self.vars = [["$", data]]
        self.depth += 1
        try:
            self.walk(data, tree)
        finally:
            self.vars = saved
            self.depth -= 1

    def walk_range(self, dot, n):
        mark = len(self.vars)
        try:
            pipe = n.pipe
            v = self.eval_pipeline(dot, pipe, push=False)
            if pipe.is_assign:
                setter = self.set_var
            else:
                for name in pipe.decls:
                    self.vars.append([name, None])

                def setter(name, val):
                    self.set_var(name, val)
            if v is None:
                pairs = []
            elif isinstance(v, (list, tuple)):
                pairs = list(enumerate(v))
            elif isinstance(v, dict):
                try:
                    keys = sorted(v.keys())
                except TypeError:
                    keys = list(v.keys())
                pairs = [(k, v[k]) for k in keys]
            elif _isint(v):
                pairs = [(i, i) for i in range(v)]
            else:
                raise TemplateError("range can't iterate over %s" % go_str(v))
            if not pairs:
                if n.else_lst is not None:
                    self.walk(dot, n.else_lst)
                return
            for k, e in pairs:
                if len(pipe.decls) == 1:
                    setter(pipe.decls[0], e)
                elif len(pipe.decls) == 2:
                    setter(pipe.decls[0], k)
                    setter(pipe.decls[1], e)
                inner = len(self.vars)
                try:
                    self.walk(e, n.lst)
                except _Continue:
                    pass
                except _Break:
                    break
                finally:
                    del self.vars[inner:]
        finally:
            del self.vars[mark:]

    def eval_pipeline(self, dot, pipe, push=True):
        val = MISSING
        for cmd in pipe.cmds:
            val = self.eval_command(dot, cmd, val)
        if push:
            for name in pipe.decls:
                if pipe.is_assign:
                    self.set_var(name, val)
                else:
                    self.vars.append([name, val])
        return val

    @staticmethod
    def not_a_function(args, final):
        if len(args) > 1 or final is not MISSING:
            raise TemplateError("can't give argument to non-function %s" % (args[0],))

    def eval_command(self, dot, cmd, final):
        first = cmd[0]
        k = first[0]
        if k == "field":
            return self.eval_field_chain(dot, dot, first[1], cmd, final)
        if k == "chain":
            recv = self.eval_arg(dot, first[1])
            return self.eval_field_chain(dot, recv, first[2], cmd, final)
        if k == "ident":
            return self.eval_function(dot, first[1], cmd, final)
        if k == "var":
            v = self.get_var(first[1])
            if first[2]:
                return self.eval_field_chain(dot, v, first[2], cmd, final)
            self.not_a_function(cmd, final)
            return v
        self.not_a_function(cmd, final)
        if k == "pipe":
            return self.eval_pipeline(dot, first[1])
        if k == "dot":
            return dot
        if k == "nil":
            raise TemplateError("nil is not a command")
        return first[1]

    def eval_field_chain(self, dot, recv, names, args, final):
        for name in names[:-1]:
            recv = self.eval_field(dot, name, recv, None, MISSING)
        return self.eval_field(dot, names[-1], recv, args, final)

    def eval_field(self, dot, name, recv, args, final):
        extra = args[1:] if args else []
        methods = getattr(type(recv), "_tmpl_methods", None)
        if methods and name in methods:
            argv = [self.eval_arg(dot, a) for a in extra]
            if final is not MISSING:
                argv.append(final)
            fn = getattr(recv, name)
            try:
                return fn(*argv)
            except TypeError as e:
                raise TemplateError("error calling %s: %s" % (name, e))
        has_args = bool(extra) or final is not MISSING
        if isinstance(recv, ValuesMap):
            if has_args:
                raise TemplateError("%s is not a method but has arguments" % name)
            return recv.get(name)
        if isinstance(recv, dict):
            if has_args:
                raise TemplateError("%s is not a method but has arguments" % name)
            if name in recv:
                return recv[name]
            raise TemplateError('map has no entry for key "%s"' % name)
        if recv is None:
            raise TemplateError("nil pointer evaluating interface {}.%s" % name)
        raise TemplateError("can't evaluate field %s in type %s" % (name, go_type(recv)))

    def eval_arg(self, dot, node):
        k = node[0]
        if k == "dot":
            return dot
        if k == "nil":
            return None
        if k == "const":
            return node[1]
        if k == "field":
            return self.eval_field_chain(dot, dot, node[1], [node], MISSING)
        if k == "var":
            v = self.get_var(node[1])
            if node[2]:
                return self.eval_field_chain(dot, v, node[2], [node], MISSING)
            return v
        if k == "pipe":
            return self.eval_pipeline(dot, node[1])
        if k == "chain":
            recv = self.eval_arg(dot, node[1])
            return self.eval_field_chain(dot, recv, node[2], [node], MISSING)
        if k == "ident":
            return self.eval_function(dot, node[1], [node], MISSING)
        raise TemplateError("can't handle %r" % (node,))

    def eval_function(self, dot, name, args, final):
        extra = args[1:]
        if name in ("and", "or"):
            if not extra and final is MISSING:
                raise TemplateError("wrong number of args for %s: want at least 1 got 0" % name)
            v = None
            vals = [lambda a=a: self.eval_arg(dot, a) for a in extra]
            if final is not MISSING:
                vals.append(lambda: final)
            for get in vals:
                v = get()
                t = is_true(v)
                if (name == "and" and not t) or (name == "or" and t):
                    return v
            return v
        argv = [self.eval_arg(dot, a) for a in extra]
        if final is not MISSING:
            argv.append(final)
        fn = FUNCS[name]
        try:
            return fn(*argv)
        except TemplateError:
            raise
        except TypeError as e:
            raise TemplateError("error calling %s: %s" % (name, e))
        except Exception as e:
            raise TemplateError("error calling %s: %s" % (name, e))


def cleanup(raw):
    return raw.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")


class ValuesMap(dict):
    """Map from YAML `values`: missing keys evaluate to <no value>."""


def to_values_map(v):
    if isinstance(v, dict):
        return ValuesMap((k if isinstance(k, str) else go_str(k), to_values_map(x)) for k, x in v.items())
    if isinstance(v, list):
        return [to_values_map(x) for x in v]
    return v


# named templates registered from `kind: Template` mocks
NAMED_TEMPLATES = {}


@functools.lru_cache(maxsize=2048)
def _parse_full(src):
    p = Parser(lex(cleanup(src)))
    tree = p.parse()
    return tree, p.defs


def parse_template(src):
    return _parse_full(src)[0]


def lookup_named_template(name):
    src = NAMED_TEMPLATES.get(name)
    if src is None:
        return None
    return _parse_full(src)[0]


def render(src, ctx):
    if src is None or src == "":
        return ""
    tree, defs = _parse_full(src)
    ex = Exec(ctx, defs)
    try:
        ex.walk(ctx, tree)
    except RecursionError:
        raise TemplateError("template too deeply nested")
    return "".join(ex.out)


# ---------------------------------------------------------------------------
# HTTP context objects
# ---------------------------------------------------------------------------

def canonical_key(k):
    if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+\-.^_`|~]+", k or ""):
        return k
    return "-".join(p[:1].upper() + p[1:].lower() for p in k.split("-"))


class HeaderMap(dict):
    _tmpl_methods = frozenset(["Get", "Values"])

    def Get(self, key):
        v = self.get(canonical_key(_s(key)))
        return v[0] if v else ""

    def Values(self, key):
        return list(self.get(canonical_key(_s(key)), []))


class EchoContext:
    _tmpl_methods = frozenset(["Param", "QueryParam", "ParamNames", "ParamValues", "Path", "QueryString"])

    def __init__(self, route, params, query):
        self._route = route
        self._params = params
        self._query = query

    def Param(self, name):
        return self._params.get(_s(name), "")

    def QueryParam(self, name):
        v = self._query.get(_s(name))
        return v[0] if v else ""

    def ParamNames(self):
        return list(self._params.keys())

    def ParamValues(self):
        return list(self._params.values())

    def Path(self):
        return self._route

    def QueryString(self):
        return ""


# ---------------------------------------------------------------------------
# Mock loading
# ---------------------------------------------------------------------------

class LoadError(Exception):
    pass


DUR_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)")
DUR_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(v):
    if v is None:
        raise LoadError("sleep duration is required")
    if isinstance(v, bool):
        raise LoadError("invalid duration %r" % v)
    if isinstance(v, (int, float)):
        return float(v) * 1e-9
    s = str(v).strip()
    neg = False
    if s[:1] in "+-":
        neg = s[0] == "-"
        s = s[1:]
    if s == "0":
        return 0.0
    if not s:
        raise LoadError("invalid duration %r" % v)
    total = 0.0
    pos = 0
    while pos < len(s):
        m = DUR_RE.match(s, pos)
        if not m:
            raise LoadError("invalid duration %r" % v)
        total += float(m.group(1)) * DUR_UNITS[m.group(2)]
        pos = m.end()
    return -total if neg else total


def compile_path(path):
    parts = re.split(r"(:[^/]+|\*)", path)
    rx = ["^"]
    names = []
    for part in parts:
        if not part:
            continue
        if part.startswith(":") and len(part) > 1:
            names.append(part[1:])
            rx.append("([^/]+)")
        elif part == "*":
            names.append("*")
            rx.append("(.*)")
        else:
            rx.append(re.escape(part))
    rx.append("$")
    return re.compile("".join(rx)), names


def yaml_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return go_float(v)
    if isinstance(v, (dict, list)):
        raise LoadError("expected a string value, got %s" % type(v).__name__)
    return str(v)


class Mock:
    def __init__(self, raw, source):
        self.raw = raw
        self.source = source
        self.key = raw["key"]
        self.kind = raw.get("kind") or "Behavior"
        values = raw.get("values")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise LoadError("mock %s: values must be a mapping" % self.key)
        self.values = to_values_map(values)
        expect = raw.get("expect") or {}
        if not isinstance(expect, dict):
            raise LoadError("mock %s: expect must be a mapping" % self.key)
        http = expect.get("http")
        self.http = None
        if isinstance(http, dict) and (http.get("method") or http.get("path")):
            method = yaml_str(http.get("method")).upper()
            path = yaml_str(http.get("path"))
            rx, names = compile_path(path)
            self.http = (method, path, rx, names)
        self.kafka = None
        kafka = expect.get("kafka")
        if isinstance(kafka, dict) and yaml_str(kafka.get("topic")) != "":
            self.kafka = yaml_str(kafka.get("topic"))
        self.amqp = None
        amqp = expect.get("amqp")
        if isinstance(amqp, dict) and any(not _is_zero(amqp.get(f))
                                          for f in ("exchange", "routing_key", "queue")):
            exch = yaml_str(amqp.get("exchange"))
            rk = yaml_str(amqp.get("routing_key"))
            queue = yaml_str(amqp.get("queue")) or rk
            self.amqp = (exch, rk, queue)
        self.grpc = None
        grpc_spec = expect.get("grpc")
        if isinstance(grpc_spec, dict) and (not _is_zero(grpc_spec.get("service"))
                                            or not _is_zero(grpc_spec.get("method"))):
            svc = yaml_str(grpc_spec.get("service")).strip().lstrip(".")
            meth = yaml_str(grpc_spec.get("method")).strip()
            self.grpc = (svc, meth)
        cond = expect.get("condition")
        self.condition = yaml_str(cond) if cond is not None else ""
        acts = raw.get("actions") or []
        if not isinstance(acts, list):
            raise LoadError("mock %s: actions must be a list" % self.key)
        self.actions = []
        self.body_files = set()
        replies = 0
        ordered = []
        for a in acts:
            if not isinstance(a, dict):
                raise LoadError("mock %s: invalid action" % self.key)
            order = a.get("order", 0)
            if order is None:
                order = 0
            if isinstance(order, bool):
                raise LoadError("mock %s: action order must be an integer" % self.key)
            if isinstance(order, float) and order.is_integer():
                order = int(order)
            if not isinstance(order, int):
                try:
                    order = int(str(order).strip())
                except ValueError:
                    raise LoadError("mock %s: action order must be an integer" % self.key)
            start = len(self.actions)
            for name, spec in a.items():
                if name == "order":
                    continue
                if name == "reply_http":
                    replies += 1
                    spec = spec or {}
                    if not isinstance(spec, dict):
                        raise LoadError("mock %s: reply_http must be a mapping" % self.key)
                    status = spec.get("status_code", 200)
                    try:
                        status = int(status)
                    except (TypeError, ValueError):
                        raise LoadError("mock %s: invalid status_code" % self.key)
                    headers = spec.get("headers") or {}
                    if not isinstance(headers, dict):
                        raise LoadError("mock %s: headers must be a mapping" % self.key)
                    headers = [(str(k), yaml_str(v)) for k, v in headers.items()]
                    body = yaml_str(spec.get("body"))
                    body_file = yaml_str(spec.get("body_from_file"))
                    bin_file = yaml_str(spec.get("body_from_binary_file"))
                    bin_name = yaml_str(spec.get("binary_file_name"))
                    binary = None
                    self._note_files(body_file, bin_file)
                    if body == "" and bin_file != "":
                        binary = self.read_binary_file(bin_file)
                    elif body == "" and body_file != "":
                        body = self.read_body_file(body_file)
                    self.actions.append(("reply_http", status, headers, body, binary, bin_name))
                elif name == "sleep":
                    dur = spec.get("duration") if isinstance(spec, dict) else spec
                    self.actions.append(("sleep", parse_duration(dur)))
                elif name == "redis":
                    if spec is None:
                        spec = []
                    if not isinstance(spec, list):
                        raise LoadError("mock %s: redis must be a list of strings" % self.key)
                    self.actions.append(("redis", [yaml_str(x) for x in spec]))
                elif name == "send_http":
                    spec = spec or {}
                    if not isinstance(spec, dict):
                        raise LoadError("mock %s: send_http must be a mapping" % self.key)
                    url = yaml_str(spec.get("url"))
                    method = yaml_str(spec.get("method")).strip().upper()
                    if url == "":
                        raise LoadError("mock %s: send_http url is required" % self.key)
                    if method == "":
                        raise LoadError("mock %s: send_http method is required" % self.key)
                    headers = spec.get("headers") or {}
                    if not isinstance(headers, dict):
                        raise LoadError("mock %s: send_http headers must be a mapping" % self.key)
                    headers = [(str(k), yaml_str(v)) for k, v in headers.items()]
                    body = yaml_str(spec.get("body"))
                    body_file = yaml_str(spec.get("body_from_file"))
                    bin_file = yaml_str(spec.get("body_from_binary_file"))
                    bin_name = yaml_str(spec.get("binary_file_name"))
                    binary = None
                    self._note_files(body_file, bin_file)
                    if body == "" and bin_file != "":
                        binary = self.read_binary_file(bin_file)
                        if bin_name == "":
                            bin_name = os.path.basename(bin_file)
                    elif body == "" and body_file != "":
                        body = self.read_body_file(body_file)
                    self.actions.append(("send_http", url, method, headers, body, binary, bin_name))
                elif name in ("publish_kafka", "publish_amqp"):
                    spec = spec or {}
                    if not isinstance(spec, dict):
                        raise LoadError("mock %s: %s must be a mapping" % (self.key, name))
                    payload = yaml_str(spec.get("payload"))
                    pfile = yaml_str(spec.get("payload_from_file"))
                    self._note_files(pfile)
                    if payload == "" and pfile != "":
                        payload = self.read_body_file(pfile, "payload_from_file")
                    elif payload == "" and pfile == "":
                        raise LoadError("mock %s: %s payload is required" % (self.key, name))
                    if name == "publish_kafka":
                        topic = yaml_str(spec.get("topic"))
                        if topic == "":
                            raise LoadError("mock %s: publish_kafka topic is required" % self.key)
                        self.actions.append(("publish_kafka", topic, payload))
                    else:
                        exch = yaml_str(spec.get("exchange"))
                        rk = yaml_str(spec.get("routing_key"))
                        if exch == "" and rk == "":
                            raise LoadError("mock %s: publish_amqp exchange and routing_key are required"
                                            % self.key)
                        self.actions.append(("publish_amqp", exch, rk, payload))
                elif name == "reply_grpc":
                    spec = spec or {}
                    if not isinstance(spec, dict):
                        raise LoadError("mock %s: reply_grpc must be a mapping" % self.key)
                    payload = yaml_str(spec.get("payload"))
                    pfile = yaml_str(spec.get("payload_from_file"))
                    self._note_files(pfile)
                    if payload == "" and pfile != "":
                        payload = self.read_body_file(pfile, "payload_from_file")
                    elif payload == "" and pfile == "":
                        raise LoadError("mock %s: reply_grpc payload is required" % self.key)
                    headers = spec.get("headers") or {}
                    if not isinstance(headers, dict):
                        raise LoadError("mock %s: reply_grpc headers must be a mapping" % self.key)
                    headers = [(str(k), yaml_str(v)) for k, v in headers.items()]
                    self.actions.append(("reply_grpc", payload, headers))
                # unknown action types are ignored in this revision
            for act in self.actions[start:]:
                ordered.append((order, len(ordered), act))
        ordered.sort(key=lambda t: (t[0], t[1]))
        self.actions = [t[2] for t in ordered]
        if replies > 1:
            raise LoadError("mock %s: more than one reply_http action" % self.key)

    def _resolve_file(self, rel):
        base = TEMPLATES_ROOT or os.environ.get("HM_TEMPLATES_DIR", "./templates")
        full = os.path.join(base, rel)
        if not os.path.exists(full) and not os.path.isabs(rel):
            src = self.source if isinstance(self.source, str) else ""
            if src and not src.startswith("api:"):
                alt = os.path.join(os.path.dirname(src), rel)
                if os.path.isfile(alt):
                    return alt
        return full

    def _note_files(self, *rels):
        # files referenced as bodies are payloads, never mock definitions,
        # even when an inline body takes precedence over them
        for rel in rels:
            if rel:
                try:
                    self.body_files.add(os.path.realpath(self._resolve_file(rel)))
                except Exception:
                    pass

    def read_binary_file(self, rel):
        full = self._resolve_file(rel)
        self.body_files.add(os.path.realpath(full))
        try:
            with open(full, "rb") as fh:
                return fh.read()
        except OSError as e:
            raise LoadError("mock %s: failed to read body_from_binary_file %s: %s" % (self.key, full, e))

    def read_body_file(self, rel, field="body_from_file"):
        full = self._resolve_file(rel)
        self.body_files.add(os.path.realpath(full))
        try:
            with open(full, "rb") as fh:
                return decode_bytes(fh.read())
        except OSError as e:
            raise LoadError("mock %s: failed to read %s %s: %s" % (self.key, field, full, e))


class GoSafeLoader(yaml.SafeLoader):
    """SafeLoader resolving plain scalars like Go's yaml.v3 does when decoding
    into interface{}: YAML 1.2 booleans only, no sexagesimal numbers, and
    timestamps kept as strings."""


def _go_resolvers():
    drop = {"tag:yaml.org,2002:bool", "tag:yaml.org,2002:int",
            "tag:yaml.org,2002:float", "tag:yaml.org,2002:timestamp"}
    table = {}
    for ch, lst in yaml.SafeLoader.yaml_implicit_resolvers.items():
        table[ch] = [(tag, rx) for tag, rx in lst if tag not in drop]
    GoSafeLoader.yaml_implicit_resolvers = table
    GoSafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:bool",
        re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
        list("tTfF"))
    GoSafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:int",
        re.compile(r"""^(?:[-+]?0b[0-1_]+
                    |[-+]?0o?[0-7_]+
                    |[-+]?(?:0|[1-9][0-9_]*)
                    |[-+]?0x[0-9a-fA-F_]+)$""", re.X),
        list("-+0123456789"))
    GoSafeLoader.add_implicit_resolver(
        "tag:yaml.org,2002:float",
        re.compile(r"""^(?:[-+]?(?:\.[0-9]+|[0-9][0-9_]*(?:\.[0-9_]*)?)(?:[eE][-+]?[0-9]+)?
                    |[-+]?\.(?:inf|Inf|INF)
                    |\.(?:nan|NaN|NAN))$""", re.X),
        list("-+0123456789."))


_go_resolvers()


def _construct_go_int(loader, node):
    value = loader.construct_scalar(node).replace("_", "")
    sign = 1
    if value[:1] in "+-":
        if value[0] == "-":
            sign = -1
        value = value[1:]
    if value.startswith("0o"):
        return sign * int(value[2:], 8)
    if value == "0":
        return 0
    if value.startswith("0b"):
        return sign * int(value[2:], 2)
    if value.startswith("0x"):
        return sign * int(value[2:], 16)
    if value.startswith("0"):
        return sign * int(value, 8)
    return sign * int(value)


GoSafeLoader.add_constructor("tag:yaml.org,2002:int", _construct_go_int)
# Go's yaml.v3 has no "=" value type and only treats "<<" as a merge key
GoSafeLoader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in lst if tag != "tag:yaml.org,2002:value"]
    for ch, lst in GoSafeLoader.yaml_implicit_resolvers.items()}
GoSafeLoader.add_constructor("tag:yaml.org,2002:value", yaml.SafeLoader.construct_yaml_str)


def _construct_merge_scalar(loader, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    raise yaml.constructor.ConstructorError(None, None, "unexpected merge node", node.start_mark)


GoSafeLoader.add_constructor("tag:yaml.org,2002:merge", _construct_merge_scalar)


def _construct_unknown(loader, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


GoSafeLoader.add_constructor(None, _construct_unknown)


class LenientLoader(GoSafeLoader):
    """SafeLoader that, like Go's YAML parser, accepts tab characters as
    separators between tokens and inside plain scalars."""

    def scan_to_next_token(self):
        if self.index == 0 and self.peek() == "\uFEFF":
            self.forward()
        found = False
        while not found:
            while self.peek() in " \t":
                self.forward()
            if self.peek() == "#":
                while self.peek() not in "\0\r\n\x85\u2028\u2029":
                    self.forward()
            if self.scan_line_break():
                if not self.flow_level:
                    self.allow_simple_key = True
            else:
                found = True

    def scan_block_scalar_indicators(self, start_mark):
        # like PyYAML, but a tab may follow the indicators
        chomping = increment = None
        for _ in range(2):
            ch = self.peek()
            if ch in "+-" and chomping is None:
                chomping = ch == "+"
                self.forward()
            elif ch in "0123456789" and increment is None:
                if ch == "0":
                    raise yaml.scanner.ScannerError(
                        "while scanning a block scalar", start_mark,
                        "expected indentation indicator in the range 1-9, but found 0",
                        self.get_mark())
                increment = int(ch)
                self.forward()
            else:
                break
        ch = self.peek()
        if ch not in "\0 \t\r\n\x85  ":
            raise yaml.scanner.ScannerError(
                "while scanning a block scalar", start_mark,
                "expected chomping or indentation indicators, but found %r" % ch,
                self.get_mark())
        return chomping, increment

    def scan_block_scalar_ignored_line(self, start_mark):
        # like PyYAML, but tabs are valid separators after the block header
        while self.peek() in " \t":
            self.forward()
        if self.peek() == "#":
            while self.peek() not in "\0\r\n\x85  ":
                self.forward()
        ch = self.peek()
        if ch not in "\0\r\n\x85  ":
            raise yaml.scanner.ScannerError(
                "while scanning a block scalar", start_mark,
                "expected a comment or a line break, but found %r" % ch, self.get_mark())
        self.scan_line_break()

    def scan_plain_spaces(self, indent, start_mark):
        chunks = []
        length = 0
        while self.peek(length) in " \t":
            length += 1
        whitespaces = self.prefix(length)
        self.forward(length)
        ch = self.peek()
        if ch in "\r\n\x85\u2028\u2029":
            line_break = self.scan_line_break()
            self.allow_simple_key = True
            prefix = self.prefix(3)
            if (prefix == "---" or prefix == "...") \
                    and self.peek(3) in "\0 \t\r\n\x85\u2028\u2029":
                return
            breaks = []
            while self.peek() in " \t\r\n\x85\u2028\u2029":
                if self.peek() in " \t":
                    self.forward()
                else:
                    breaks.append(self.scan_line_break())
                    prefix = self.prefix(3)
                    if (prefix == "---" or prefix == "...") \
                            and self.peek(3) in "\0 \t\r\n\x85\u2028\u2029":
                        return
            if line_break != "\n":
                chunks.append(line_break)
            elif not breaks:
                chunks.append(" ")
            chunks.extend(breaks)
        elif whitespaces:
            chunks.append(whitespaces)
        return chunks


def _fix_leading_tabs(text, extra):
    """Replace line indentation that contains tabs with the indentation of the
    previous non-blank line (plus `extra` spaces).  Templates treat tabs as
    spaces, so this only rescues YAML that uses tabs to indent continuation
    lines of scalars."""
    out = []
    prev_indent = 0
    for line in text.splitlines(True):
        stripped = line.lstrip(" \t")
        lead = line[:len(line) - len(stripped)]
        if stripped.strip() == "":
            out.append(line)
            continue
        if "\t" in lead:
            line = " " * (prev_indent + extra) + stripped
        else:
            prev_indent = len(lead)
        out.append(line)
    return "".join(out)


_YAML_DQ_ESCAPES = set('0abt\tnvfre "/\\N_LPxuU\n\r')


def _fix_dq_escapes(text):
    """Inside double-quoted scalars, turn escape sequences YAML does not know
    (e.g. regex escapes like \\d or \\s) into literal backslashes."""
    out = []
    i = 0
    n = len(text)
    in_dq = in_sq = in_comment = False
    while i < n:
        c = text[i]
        if in_comment:
            if c in "\r\n":
                in_comment = False
            out.append(c)
            i += 1
            continue
        if in_dq:
            if c == "\\" and i + 1 < n:
                d = text[i + 1]
                if d in _YAML_DQ_ESCAPES:
                    out.append(text[i:i + 2])
                else:
                    out.append("\\\\" + d)
                i += 2
                continue
            if c == '"':
                in_dq = False
            out.append(c)
            i += 1
            continue
        if in_sq:
            if c == "'":
                if text.startswith("''", i):
                    out.append("''")
                    i += 2
                    continue
                in_sq = False
            out.append(c)
            i += 1
            continue
        prev = text[i - 1] if i > 0 else "\n"
        token_start = prev in " \t\r\n:[{,-?"
        if c == '"' and token_start:
            in_dq = True
        elif c == "'" and token_start:
            in_sq = True
        elif c == "#" and prev in " \t\r\n":
            in_comment = True
        out.append(c)
        i += 1
    return "".join(out)


def load_yaml_docs(fh):
    text = fh.read()
    try:
        return list(yaml.load_all(text, Loader=GoSafeLoader))
    except yaml.YAMLError:
        pass
    try:
        return list(yaml.load_all(text, Loader=LenientLoader))
    except yaml.YAMLError as first_err:
        err = first_err
    # Last resort: templates treat tabs as spaces anyway, so retry with tabs
    # replaced (first expanded to keep indentation columns, then as single spaces).
    candidates = []
    for extra in (0, 1, 2):
        fixed = _fix_leading_tabs(text, extra)
        if fixed != text:
            candidates.append(fixed)
    candidates += [text.expandtabs(8), text.replace("\t", " ")]
    # control characters YAML refuses (e.g. \v, \f) are template whitespace
    ctl = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    if ctl != text:
        candidates += [ctl, ctl.replace("\t", " "), _fix_leading_tabs(ctl, 0).replace("\t", " ")]
    for extra in (0, 1, 2):
        candidates.append(_fix_leading_tabs(text, extra).replace("\t", " "))
    # whitespace-only lines (e.g. inside block scalars) carry no indentation
    blank = re.sub(r"(?m)^[ \t]+$", "", text)
    if blank != text:
        candidates += [blank, _fix_leading_tabs(blank, 0), blank.replace("\t", " ")]
    # unknown escapes in double-quoted scalars (e.g. "\d+") kept literally
    dq = _fix_dq_escapes(text)
    if dq != text:
        candidates += [dq, _fix_leading_tabs(dq, 0), dq.replace("\t", " ")]
        dqc = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", dq)
        if dqc != dq:
            candidates += [dqc, dqc.replace("\t", " ")]
    # C1 controls and unicode line/paragraph separators used as whitespace
    uni = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\u2028\u2029\x85\ufeff\ufffe\uffff]",
                 " ", text)
    if uni != text:
        unidq = _fix_dq_escapes(uni)
        candidates += [uni, uni.replace("\t", " "), _fix_leading_tabs(uni, 0).replace("\t", " "),
                       unidq, unidq.replace("\t", " ")]
    for candidate in candidates:
        try:
            return list(yaml.load_all(candidate, Loader=LenientLoader))
        except yaml.YAMLError:
            continue
    raise err


def iter_yaml_files(root):
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return
    for name in entries:
        full = os.path.join(root, name)
        if os.path.isdir(full):
            yield from iter_yaml_files(full)
        elif name.endswith((".yaml", ".yml")) and os.path.isfile(full):
            yield full


TEMPLATES_ROOT = None


VALID_KINDS = ("Behavior", "Template", "AbstractBehavior")
KIND_FIELDS = {
    "Behavior": {"key", "kind", "extend", "expect", "actions", "values"},
    "AbstractBehavior": {"key", "kind", "expect", "actions", "values"},
    "Template": {"key", "kind", "template"},
}
MOCK_FIELDS = {"key", "kind", "extend", "expect", "actions", "values", "template"}


def _is_zero(v):
    if v is None:
        return True
    if isinstance(v, str):
        return v == ""
    if isinstance(v, (dict, list)):
        return len(v) == 0
    return False


def _merge_expect(parent, child):
    if not isinstance(parent, dict) or not isinstance(child, dict):
        return parent if _is_zero(child) else child
    out = dict(parent)
    for k, v in child.items():
        pv = out.get(k)
        if isinstance(pv, dict) and isinstance(v, dict):
            out[k] = _merge_expect(pv, v)
        elif not _is_zero(v) or k not in out:
            out[k] = v
    return out


def _merge_values(parent, child):
    out = dict(parent)
    for k, v in child.items():
        pv = out.get(k)
        if isinstance(pv, dict) and isinstance(v, dict):
            out[k] = _merge_values(pv, v)
        else:
            out[k] = v
    return out


def _check_required(raw, where):
    """A concrete Behavior must end up with an HTTP expectation."""
    key = raw.get("key")
    expect = raw.get("expect")
    http = expect.get("http") if isinstance(expect, dict) else None
    if isinstance(expect, dict) and (not isinstance(http, dict) or _is_zero(http)):
        kafka = expect.get("kafka")
        if isinstance(kafka, dict) and not _is_zero(kafka.get("topic")):
            return
        amqp = expect.get("amqp")
        if isinstance(amqp, dict) and any(not _is_zero(amqp.get(f))
                                          for f in ("exchange", "routing_key", "queue")):
            return
        g = expect.get("grpc")
        if isinstance(g, dict) and not _is_zero(g):
            for f in ("service", "method"):
                if _is_zero(g.get(f)):
                    raise LoadError("%s: mock %s: expect.grpc.%s is required" % (where, key, f))
            return
    if not isinstance(http, dict):
        raise LoadError("%s: mock %s: expect.http is required" % (where, key))
    for f in ("method", "path"):
        if _is_zero(http.get(f)):
            raise LoadError("%s: mock %s: expect.http.%s is required" % (where, key, f))


def _merge_raw(parent, child):
    out = {}
    for k in list(parent.keys()) + [k for k in child.keys() if k not in parent]:
        pv, cv = parent.get(k), child.get(k)
        if k == "extend":
            continue
        if k == "values" and isinstance(pv, dict) and isinstance(cv, dict):
            out[k] = _merge_values(pv, cv)
        elif k == "actions" and isinstance(pv, list) and isinstance(cv, list):
            out[k] = list(pv) + list(cv)
        elif k == "expect":
            out[k] = _merge_expect(pv, cv)
        else:
            out[k] = pv if _is_zero(cv) else cv
    if "extend" in child:
        out["extend"] = child["extend"]
    return out


def _check_kind_fields(raw, where):
    key = raw.get("key")
    kind = raw.get("kind") or "Behavior"
    if kind not in VALID_KINDS:
        raise LoadError("%s: mock %s: invalid kind %r (must be one of %s)"
                        % (where, key, kind, ", ".join(VALID_KINDS)))
    allowed = KIND_FIELDS[kind]
    for f in raw:
        if f in MOCK_FIELDS and f not in allowed and not _is_zero(raw.get(f)):
            raise LoadError("%s: mock %s: field %r is not allowed for kind %s" % (where, key, f, kind))
    if kind == "Template":
        t = raw.get("template")
        if isinstance(t, (dict, list)):
            raise LoadError("%s: mock %s: template must be a string" % (where, key))
    if raw.get("extend") is not None and not isinstance(raw.get("extend"), str):
        raise LoadError("%s: mock %s: extend must be a string" % (where, key))
    if raw.get("values") is not None and not isinstance(raw.get("values"), dict):
        raise LoadError("%s: mock %s: values must be a mapping" % (where, key))


def _resolve_raw(key, index, stack):
    raw = index[key][0]
    parent_key = raw.get("extend")
    if not parent_key or parent_key not in index or parent_key in stack:
        if parent_key and parent_key not in index:
            log.debug("extended mock not found, skipping extension", key=key, extend=parent_key)
        return raw
    parent = _resolve_raw(parent_key, index, stack + (key,))
    child = dict(raw)
    if not child.get("kind"):
        child["kind"] = "Behavior"
    return _merge_raw(parent, child)


def _build_all(parsed, excluded):
    """Resolve inheritance and build mocks. Returns (per-file results, index)."""
    index = {}
    order = []
    for path, raws, err in parsed:
        if err is not None or path in excluded:
            continue
        for raw in raws:
            key = raw["key"]
            if key in index:
                log.warn("mock key overridden", key=key, file=path, previous_file=index[key][1])
            else:
                order.append(key)
            index[key] = (raw, path)
    results = []
    for path, raws, err in parsed:
        built = []
        if err is None:
            try:
                for raw in raws:
                    key = raw["key"]
                    resolved = _resolve_raw(key, index, ()) if index.get(key, (None,))[0] is raw else raw
                    _check_kind_fields(resolved, path)
                    kind = resolved.get("kind") or "Behavior"
                    if kind == "Template":
                        continue
                    if kind == "Behavior":
                        _check_required(resolved, path)
                    built.append(Mock(resolved, path))
            except LoadError as e:
                err = e
        results.append((path, built, err))
    return results, index, order


def scan_fs(root):
    parsed = []
    if not os.path.isdir(root):
        log.warn("templates directory not found", templates_dir=root)
        return parsed
    for path in iter_yaml_files(root):
        err = None
        raws = []
        try:
            raws = _load_mock_file(path)
        except LoadError as e:
            if not os.path.exists(path):
                continue  # vanished while scanning
            err = e
        parsed.append((path, raws, err))
    return parsed


def build_mocks(parsed):
    """Resolve and build mocks from parsed sources (later sources win).
    Returns (mocks, named_templates, active_raws)."""
    # files used as body_from_file templates are not mock definitions
    excluded = set()
    for _ in range(5):
        results, index, order = _build_all(parsed, excluded)
        referenced = set()
        for _, built, _ in results:
            for m in built:
                referenced.update(m.body_files)
        new_excluded = {p for p, _, _ in parsed if os.path.realpath(p) in referenced}
        if new_excluded == excluded:
            break
        excluded = new_excluded
    # report mock-level errors (e.g. an unreadable body file) before parse
    # errors of files that may only be body templates of such a mock
    parse_failed = {p for p, _, e in parsed if e is not None}
    errs = [(path in parse_failed, err) for path, _, err in results
            if path not in excluded and err is not None]
    if errs:
        errs.sort(key=lambda t: t[0])
        raise errs[0][1]
    by_key = {}
    for path, built, err in results:
        if path in excluded:
            continue
        for m in built:
            if index.get(m.key, (None, None))[1] == path and m.raw is not None:
                by_key[m.key] = m
    named = {}
    for key, (raw, path) in index.items():
        if (raw.get("kind") or "Behavior") == "Template":
            named[key] = yaml_str(raw.get("template"))
    mocks = []
    for key in order:
        m = by_key.get(key)
        if m is not None and m.kind == "Behavior":
            mocks.append(m)
    active = [index[key][0] for key in order if key in index]
    return mocks, named, active


def load_mocks(root):
    global TEMPLATES_ROOT
    TEMPLATES_ROOT = root
    mocks, named, _ = build_mocks(scan_fs(root))
    NAMED_TEMPLATES.clear()
    NAMED_TEMPLATES.update(named)
    return mocks


def validate_raws(data, where):
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise LoadError("%s: expected a list of mocks" % where)
    out = []
    for raw in data:
        if not isinstance(raw, dict):
            raise LoadError("%s: each mock must be a mapping" % where)
        key = raw.get("key")
        if not isinstance(key, str) or key == "":
            raise LoadError("%s: mock key is required and must be a non-empty string" % where)
        kind = raw.get("kind")
        if kind is not None and not isinstance(kind, str):
            raise LoadError("%s: mock %s: kind must be a string" % (where, key))
        _check_kind_fields(raw, where)
        out.append(raw)
    return out


def _load_mock_file(path):
    try:
        with open(path, "rb") as fh:
            raw_bytes = fh.read()
        text = None
        for bom, enc in ((b"\x00\x00\xfe\xff", "utf-32-be"), (b"\xff\xfe\x00\x00", "utf-32-le"),
                         (b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le"),
                         (b"\xef\xbb\xbf", "utf-8")):
            if raw_bytes.startswith(bom):
                try:
                    text = raw_bytes[len(bom):].decode(enc)
                except UnicodeDecodeError:
                    text = None
                break
        if text is None:
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text = raw_bytes.decode("utf-8", "replace")
        # same newline handling as text-mode reading
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        docs = load_yaml_docs(io.StringIO(text))
    except (OSError, yaml.YAMLError) as e:
        raise LoadError("failed to load %s: %s" % (path, e))
    out = []
    for data in docs:
        if data is None:
            continue
        out.extend(validate_raws(data, path))
    return out


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

MOCKS = []


def decode_bytes(b):
    return b.decode("utf-8", "surrogateescape")


def encode_str(s):
    return s.encode("utf-8", "surrogateescape")


CORS_ENABLED = False
CORS_HEADERS = [
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "*"),
    ("Access-Control-Allow-Headers", "*"),
    ("Access-Control-Allow-Credentials", "true"),
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""

    def log_message(self, fmt, *args):
        log.debug("http server: " + (fmt % args))

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.handle_any
        raise AttributeError(name)

    def read_body(self):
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
        cl = self.headers.get("Content-Length")
        if cl:
            try:
                n = int(cl)
            except ValueError:
                n = 0
            if n > 0:
                return self.rfile.read(n)
        return b""

    def version_string(self):
        return self.server_version

    def emit_request_log(self, res_body):
        pending = getattr(self, "_pending_log", None)
        if pending is None:
            return
        self._pending_log = None
        raw_path, method, host, req_body = pending
        log.info("http request", http_path=raw_path, http_method=method, http_host=host,
                 http_req=req_body, http_res=decode_bytes(res_body))

    def send(self, status, headers, body):
        # log before writing so the entry exists once the client has the response
        self.emit_request_log(body)
        self.send_response(status)
        if not any(k.lower() == "content-length" for k, _ in headers):
            headers = list(headers) + [("Content-Length", str(len(body)))]
        if CORS_ENABLED:
            present = {k.lower() for k, _ in headers}
            headers = list(headers) + [(k, v) for k, v in CORS_HEADERS if k.lower() not in present]
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and status >= 200 and status not in (204, 304):
            self.wfile.write(body)
        self.wfile.flush()

    def dispatch(self, method, path, raw_path, query, headers, body):
        qs = urllib.parse.parse_qs(query, keep_blank_values=True)
        for mock in MOCKS:
            if mock.http is None:
                continue
            m_method, m_path, rx, names = mock.http
            if m_method != method:
                continue
            mt = rx.match(path)
            if not mt:
                continue
            params = {}
            for name, val in zip(names, mt.groups()):
                params[name] = val
            ctx = {
                "HTTPHeader": headers,
                "HTTPBody": body,
                "HTTPPath": raw_path,
                "HTTPQueryString": query,
                "HTTPContext": EchoContext(m_path, params, qs),
                "HTTPPathParams": dict(params),
                "Values": mock.values,
            }
            for k, v in _MSG_CTX_ZERO.items():
                ctx.setdefault(k, v)
            if mock.condition:
                try:
                    out = render(mock.condition, ctx)
                except Exception as e:
                    log.debug("condition render failed", key=mock.key, error=str(e))
                    continue
                if out.strip() != "true":
                    log.debug("condition not met", key=mock.key, result=out)
                    continue
            log.debug("mock matched", key=mock.key)
            pending = getattr(self, "_pending_log", None)
            if pending is not None:
                self._pending_log = (m_path,) + tuple(pending[1:])
            return self.run_actions(mock, ctx)
        if CORS_ENABLED and method == "OPTIONS":
            return (200, [("Content-Length", "0")], b"")
        return (404, [("Content-Type", "text/plain; charset=UTF-8")], b"not found")

    def _flush_reply(self, resp):
        try:
            self.send(*resp)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def run_actions(self, mock, ctx):
        response = None
        pending = None
        for act in mock.actions:
            if act[0] == "sleep":
                # a reply placed before a sleep is delivered before sleeping
                if pending is not None:
                    self._flush_reply(pending)
                    pending = None
                if act[1] > 0:
                    time.sleep(act[1])
            elif act[0] == "redis":
                for item in act[1]:
                    try:
                        render(item, ctx)
                    except Exception as e:
                        log.error("failed to render redis action", key=mock.key, error=str(e))
            elif act[0] == "send_http":
                _, url_tpl, method, hdrs, body_tpl, binary, bin_name = act
                try:
                    url = render(url_tpl, ctx).strip()
                    out_headers = [(k.strip(), render(v, ctx).strip()) for k, v in hdrs]
                    body = render(body_tpl, ctx) if binary is None else ""
                except Exception as e:
                    log.error("failed to render send_http", key=mock.key, error=str(e))
                    continue
                if binary is not None:
                    out_headers, body = _binary_request(method, out_headers, binary, bin_name)
                send_http_request(mock.key, url, method, out_headers, body)
            elif act[0] in ("publish_kafka", "publish_amqp"):
                run_publish_action(mock, act, ctx)
            elif act[0] == "reply_http":
                _, status, hdrs, body_tpl, binary, bin_name = act
                try:
                    out_headers = []
                    has_ct = False
                    for k, v in hdrs:
                        ck = canonical_key(k)
                        if ck.lower() == "content-length":
                            continue
                        if ck.lower() == "content-type":
                            has_ct = True
                        out_headers.append((ck, render(v, ctx)))
                    rendered = render(body_tpl, ctx) if binary is None else ""
                except Exception as e:
                    log.error("failed to render reply_http", key=mock.key, error=str(e))
                    response = (500, [("Content-Type", "application/json")],
                                b'{"message":"Internal Server Error"}')
                    break
                if binary is not None:
                    data = binary
                    if bin_name:
                        out_headers = [(k, v) for k, v in out_headers
                                       if k.lower() != "content-disposition"]
                        out_headers.append(("Content-Disposition",
                                            'inline; filename="%s"' % bin_name))
                else:
                    data = encode_str(rendered)
                if not has_ct:
                    out_headers.insert(0, ("Content-Type", "application/octet-stream"
                                           if binary is not None else "application/json"))
                out_headers.append(("Content-Length", str(len(data))))
                # side effects listed after the reply (redis, send_http) complete
                # before the response is written; a following sleep flushes it
                pending = (status, out_headers, data)
                response = _SentResult(pending)
        if pending is not None:
            self._flush_reply(pending)
        if response is not None:
            return response
        return (200, [("Content-Length", "0")], b"")


class _SentResult(tuple):
    """Marker for responses already written to the client."""

    def __new__(cls, resp):
        return tuple.__new__(cls, resp)


def _handle_any(self):
    body_bytes = self.read_body()
    body = decode_bytes(body_bytes)
    raw_path = self.path
    parsed = urllib.parse.urlsplit(raw_path)
    if parsed.scheme and parsed.netloc:
        raw_path = urllib.parse.urlunsplit(("", "", parsed.path, parsed.query, parsed.fragment)) or "/"
    path = urllib.parse.unquote(parsed.path or "/")
    query = parsed.query
    method = self.command.upper()
    headers = HeaderMap()
    for k, v in self.headers.items():
        headers.setdefault(canonical_key(k), []).append(v)
    self._pending_log = (parsed.path or "/", method, self.headers.get("Host", ""), body)
    try:
        result = self.dispatch(method, path, raw_path, query, headers, body)
    except Exception as e:
        log.error("unexpected error handling request", error=str(e))
        result = (500, [("Content-Type", "application/json")], b'{"message":"Internal Server Error"}')
    status, hdrs, res_body = result
    if not isinstance(result, _SentResult):
        try:
            self.send(status, hdrs, res_body)
        except (BrokenPipeError, ConnectionResetError):
            pass
    self.emit_request_log(res_body)


Handler.handle_any = _handle_any


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# Redis backend
# ---------------------------------------------------------------------------

class RedisError(Exception):
    pass


class RedisNil(Exception):
    pass


def _redis_glob(pattern, s):
    rx = []
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            rx.append(".*")
        elif c == "?":
            rx.append(".")
        elif c == "\\" and i + 1 < n:
            i += 1
            rx.append(re.escape(pattern[i]))
        elif c == "[":
            j = i + 1
            neg = False
            if j < n and pattern[j] == "^":
                neg = True
                j += 1
            buf = []
            while j < n and pattern[j] != "]":
                if pattern[j] == "\\" and j + 1 < n:
                    j += 1
                    buf.append(re.escape(pattern[j]))
                elif pattern[j] == "-" and buf and j + 1 < n and pattern[j + 1] != "]":
                    buf.append("-")
                else:
                    buf.append(re.escape(pattern[j]))
                j += 1
            if j >= n:
                rx.append(re.escape("[") + re.escape(pattern[i + 1:]))
                break
            rx.append("[" + ("^" if neg else "") + "".join(buf) + "]")
            i = j
        else:
            rx.append(re.escape(c))
        i += 1
    try:
        return re.fullmatch("".join(rx), s, re.S) is not None
    except re.error:
        return False


WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"


class MemoryRedis:
    """Tiny embedded Redis-compatible store."""

    def __init__(self):
        self.data = {}
        self.expires = {}
        self.lock = threading.RLock()

    def _expire_check(self, key):
        exp = self.expires.get(key)
        if exp is not None and time.time() >= exp:
            self.data.pop(key, None)
            self.expires.pop(key, None)

    def _get(self, key, typ):
        self._expire_check(key)
        v = self.data.get(key)
        if v is None:
            return None
        if not isinstance(v, typ):
            raise RedisError(WRONGTYPE)
        return v

    def _delete(self, key):
        self.expires.pop(key, None)
        return self.data.pop(key, None) is not None

    @staticmethod
    def _int(v):
        try:
            return int(v)
        except ValueError:
            raise RedisError("ERR value is not an integer or out of range")

    def do(self, cmd, args):
        with self.lock:
            name = cmd.upper()
            h = getattr(self, "cmd_" + name.lower(), None) if name.isalpha() else None
            if h is None:
                raise RedisError("ERR unknown command '%s'" % cmd)
            return h(name, args)

    def _arity(self, name, args, n, exact=False):
        if (exact and len(args) != n) or len(args) < n:
            raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())

    def cmd_ping(self, name, args):
        return args[0] if args else "PONG"

    def cmd_set(self, name, args):
        self._arity(name, args, 2)
        key, val = args[0], args[1]
        nx = xx = get = keepttl = False
        exp = None
        i = 2
        while i < len(args):
            o = args[i].upper()
            if o == "NX":
                nx = True
            elif o == "XX":
                xx = True
            elif o == "GET":
                get = True
            elif o == "KEEPTTL":
                keepttl = True
            elif o in ("EX", "PX", "EXAT", "PXAT") and i + 1 < len(args):
                n = self._int(args[i + 1])
                if n <= 0 and o in ("EX", "PX"):
                    raise RedisError("ERR invalid expire time in 'set' command")
                if o == "EX":
                    exp = time.time() + n
                elif o == "PX":
                    exp = time.time() + n / 1000.0
                elif o == "EXAT":
                    exp = float(n)
                else:
                    exp = n / 1000.0
                i += 1
            else:
                raise RedisError("ERR syntax error")
            i += 1
        if nx and xx:
            raise RedisError("ERR syntax error")
        self._expire_check(key)
        old = self.data.get(key)
        if get and old is not None and not isinstance(old, str):
            raise RedisError(WRONGTYPE)
        exists = old is not None
        if (nx and exists) or (xx and not exists):
            return old if get else None
        self.data[key] = val
        if exp is not None:
            self.expires[key] = exp
        elif not keepttl:
            self.expires.pop(key, None)
        return old if get else "OK"

    def cmd_get(self, name, args):
        self._arity(name, args, 1, True)
        return self._get(args[0], str)

    def _push(self, name, args, left):
        self._arity(name, args, 2)
        key = args[0]
        lst = self._get(key, list)
        if lst is None:
            lst = []
            self.data[key] = lst
        for v in args[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def cmd_rpush(self, name, args):
        return self._push(name, args, False)

    def cmd_lpush(self, name, args):
        return self._push(name, args, True)

    def cmd_lrange(self, name, args):
        self._arity(name, args, 3, True)
        start, stop = self._int(args[1]), self._int(args[2])
        lst = self._get(args[0], list) or []
        n = len(lst)
        if start < 0:
            start = max(n + start, 0)
        if stop < 0:
            stop = n + stop
        if stop >= n:
            stop = n - 1
        if start > stop or start >= n:
            return []
        return list(lst[start:stop + 1])

    def _pop(self, name, args, left):
        if len(args) not in (1, 2):
            self._arity(name, args, 99)
        key = args[0]
        count = None
        if len(args) == 2:
            count = self._int(args[1])
            if count < 0:
                raise RedisError("ERR value is out of range, must be positive")
        lst = self._get(key, list)
        if lst is None:
            return None
        if count is None:
            v = lst.pop(0) if left else lst.pop()
            res = v
        else:
            res = []
            for _ in range(min(count, len(lst))):
                res.append(lst.pop(0) if left else lst.pop())
        if not lst:
            self._delete(key)
        return res

    def cmd_lpop(self, name, args):
        return self._pop(name, args, True)

    def cmd_rpop(self, name, args):
        return self._pop(name, args, False)

    def cmd_hset(self, name, args):
        if len(args) < 3 or len(args) % 2 != 1:
            raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())
        key = args[0]
        h = self._get(key, dict)
        if h is None:
            h = {}
            self.data[key] = h
        added = 0
        for i in range(1, len(args), 2):
            if args[i] not in h:
                added += 1
            h[args[i]] = args[i + 1]
        return added

    def cmd_hget(self, name, args):
        self._arity(name, args, 2, True)
        h = self._get(args[0], dict)
        if h is None:
            return None
        return h.get(args[1])

    def cmd_hgetall(self, name, args):
        self._arity(name, args, 1, True)
        h = self._get(args[0], dict) or {}
        out = []
        for k in sorted(h):
            out.append(k)
            out.append(h[k])
        return out

    def cmd_hdel(self, name, args):
        self._arity(name, args, 2)
        key = args[0]
        h = self._get(key, dict)
        if h is None:
            return 0
        n = 0
        for f in args[1:]:
            if f in h:
                del h[f]
                n += 1
        if not h:
            self._delete(key)
        return n

    def cmd_del(self, name, args):
        self._arity(name, args, 1)
        n = 0
        for k in args:
            self._expire_check(k)
            if self._delete(k):
                n += 1
        return n

    def cmd_exists(self, name, args):
        self._arity(name, args, 1)
        n = 0
        for k in args:
            self._expire_check(k)
            if k in self.data:
                n += 1
        return n

    def cmd_keys(self, name, args):
        self._arity(name, args, 1, True)
        for k in list(self.data):
            self._expire_check(k)
        return sorted(k for k in self.data if _redis_glob(args[0], k))

    def cmd_flushall(self, name, args):
        # the reserved internal keyspace (persisted mocks) survives flushes
        for k in list(self.data):
            if not k.startswith(INTERNAL_PREFIX):
                self._delete(k)
        return "OK"

    cmd_flushdb = cmd_flushall


class RemoteRedis:
    """Minimal RESP client for an external Redis server."""

    def __init__(self, url):
        u = urllib.parse.urlsplit(url)
        self.host = u.hostname or "localhost"
        self.port = u.port or 6379
        self.password = urllib.parse.unquote(u.password) if u.password else None
        self.username = urllib.parse.unquote(u.username) if u.username else None
        db = (u.path or "").strip("/")
        self.db = db if db.isdigit() else None
        self.tls = u.scheme == "rediss"
        self.local = threading.local()

    def _connect(self):
        import socket
        s = socket.create_connection((self.host, self.port), timeout=5)
        if self.tls:
            import ssl
            s = ssl.create_default_context().wrap_socket(s, server_hostname=self.host)
        f = s.makefile("rb")
        self.local.sock, self.local.f = s, f
        if self.password:
            if self.username:
                self._call(["AUTH", self.username, self.password])
            else:
                self._call(["AUTH", self.password])
        if self.db:
            self._call(["SELECT", self.db])

    def _read(self):
        line = self.local.f.readline()
        if not line:
            raise ConnectionError("connection closed")
        t, rest = line[:1], line[1:-2]
        if t == b"+":
            return decode_bytes(rest)
        if t == b"-":
            raise RedisError(decode_bytes(rest))
        if t == b":":
            return int(rest)
        if t == b"$":
            n = int(rest)
            if n < 0:
                return None
            data = self.local.f.read(n + 2)
            return decode_bytes(data[:-2])
        if t == b"*":
            n = int(rest)
            if n < 0:
                return None
            return [self._read() for _ in range(n)]
        raise ConnectionError("protocol error")

    def _call(self, parts):
        buf = [b"*%d\r\n" % len(parts)]
        for p in parts:
            b = encode_str(p)
            buf.append(b"$%d\r\n" % len(b))
            buf.append(b + b"\r\n")
        self.local.sock.sendall(b"".join(buf))
        return self._read()

    def do(self, cmd, args):
        for attempt in (0, 1):
            try:
                if getattr(self.local, "sock", None) is None:
                    self._connect()
                return self._call([cmd] + list(args))
            except RedisError:
                raise
            except Exception:
                try:
                    if getattr(self.local, "sock", None) is not None:
                        self.local.sock.close()
                except Exception:
                    pass
                self.local.sock = None
                if attempt:
                    raise


REDIS = None
REDIS_INIT_LOCK = threading.Lock()


def get_redis():
    global REDIS
    if REDIS is None:
        with REDIS_INIT_LOCK:
            if REDIS is None:
                typ = os.environ.get("HM_REDIS_TYPE", "memory").strip().lower()
                if typ == "redis":
                    REDIS = RemoteRedis(os.environ.get("HM_REDIS_URL", "redis://redis:6379"))
                else:
                    REDIS = MemoryRedis()
    return REDIS


def _redis_arg(v):
    if v is None:
        return ""
    if isinstance(v, bytes):
        return decode_bytes(v)
    return strval(v)


def _redis_reply_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, list):
        return ";;".join(_redis_reply_str(x) for x in v)
    return str(v)


INTERNAL_PREFIX = "__hmock_internal:"


def fn_redis_do(cmd, *args):
    for a in args:
        if _redis_arg(a).startswith(INTERNAL_PREFIX):
            raise TemplateError("redisDo: access to reserved key %r is not allowed" % _redis_arg(a))
    try:
        res = get_redis().do(_redis_arg(cmd), [_redis_arg(a) for a in args])
    except Exception as e:
        log.error("redis command failed", command=_redis_arg(cmd), error=str(e))
        return ""
    if _redis_arg(cmd).upper() == "KEYS" and isinstance(res, list):
        res = [k for k in res if not (isinstance(k, str) and k.startswith(INTERNAL_PREFIX))]
    return _redis_reply_str(res)


FUNCS["redisDo"] = fn_redis_do


# ---------------------------------------------------------------------------
# Outbound HTTP
# ---------------------------------------------------------------------------

SEND_HTTP_WAIT = 3.0


def _binary_request(method, headers, binary, file_name):
    """Build headers/body for a send_http carrying a binary file."""
    ct = None
    rest = []
    for k, v in headers:
        if k.lower() == "content-type":
            ct = v
        elif k.lower() == "content-length":
            continue
        else:
            rest.append((k, v))
    if method != "POST":
        rest.append(("Content-Type", ct or "application/octet-stream"))
        return rest, binary
    boundary = uuid.uuid4().hex
    fname = file_name.replace("\\", "\\\\").replace('"', '\\"')
    part_ct = ct if ct and not ct.lower().startswith("multipart/") else "application/octet-stream"
    data = b"".join([
        b"--" + boundary.encode() + b"\r\n",
        ('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % fname).encode("utf-8"),
        ("Content-Type: %s\r\n\r\n" % part_ct).encode("utf-8"),
        binary,
        b"\r\n--" + boundary.encode() + b"--\r\n",
    ])
    rest.append(("Content-Type", "multipart/form-data; boundary=" + boundary))
    return rest, data


def send_http_request(key, url, method, headers, body):
    import urllib.request
    try:
        if "://" not in url:
            url = "http://" + url
        # percent-encode characters http.client refuses (spaces, controls, non-ASCII)
        url = urllib.parse.quote(url, safe="!#$%&'()*+,/:;=?@[]~-._")
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = encode_str(body) if body != "" else None
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in headers:
            req.add_header(k, v)
        if data is None and method not in ("GET", "HEAD", "OPTIONS", "TRACE") \
                and not any(k.lower() == "content-length" for k, _ in headers):
            req.add_header("Content-Length", "0")
        if data and not any(k.lower() == "content-type" for k, _ in headers):
            req.add_header("Content-Type", "application/json")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    except Exception as e:
        log.error("send_http failed", key=key, url=url, method=method, error=str(e))
        return

    def attempt():
        try:
            with opener.open(req, timeout=10) as resp:
                resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                e.read()
            except Exception:
                pass
        log.debug("send_http done", key=key, url=url, method=method, status=status)

    def is_conn_error(e):
        r = getattr(e, "reason", e)
        return isinstance(r, (ConnectionError, OSError)) and not isinstance(r, (TimeoutError, __import__("socket").timeout)) \
            and not isinstance(e, urllib.error.HTTPError)

    done = threading.Event()
    state = {}

    def first():
        try:
            attempt()
        except Exception as e:
            state["err"] = e
        finally:
            done.set()

    threading.Thread(target=first, daemon=True).start()
    # wait for the outbound call so it normally completes before the inbound
    # response, but never let a slow receiver stall the request indefinitely
    if not done.wait(SEND_HTTP_WAIT):
        log.debug("send_http still in progress, continuing", key=key, url=url, method=method)
        return
    if "err" not in state:
        return
    e = state["err"]
    if not is_conn_error(e):
        log.error("send_http failed", key=key, url=url, method=method, error=str(e))
        return
    first_err = e

    def retry_loop(err):
        # the target may not be accepting connections yet: retry briefly in
        # the background so the inbound response is never delayed
        for delay in (0.1, 0.2, 0.4, 0.8, 1.5):
            time.sleep(delay)
            try:
                attempt()
                return
            except Exception as e:
                err = e
                if not is_conn_error(e):
                    break
        log.error("send_http failed", key=key, url=url, method=method, error=str(err))

    threading.Thread(target=retry_loop, args=(first_err,), daemon=True).start()


# ---------------------------------------------------------------------------
# Persistent storage for API-added mocks
# ---------------------------------------------------------------------------

STORE_TEMPLATES_KEY = INTERNAL_PREFIX + "templates"
STORE_SETS_PREFIX = INTERNAL_PREFIX + "template_sets:"
STORE_SETS_INDEX = INTERNAL_PREFIX + "template_set_index"


def _json_default(o):
    if isinstance(o, bytes):
        return decode_bytes(o)
    return str(o)


def _dump(v):
    return json.dumps(v, default=_json_default)


class FileStore:
    """Persists base templates and template sets into a JSON file."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return {"templates": [], "template_sets": {}}
        except (OSError, ValueError) as e:
            log.error("failed to read template store", path=self.path, error=str(e))
            return {"templates": [], "template_sets": {}}
        if not isinstance(data, dict):
            data = {}
        if not isinstance(data.get("templates"), list):
            data["templates"] = []
        if not isinstance(data.get("template_sets"), dict):
            data["template_sets"] = {}
        return data

    def _write(self, data):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (self.path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(_dump(data))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, self.path)

    def get_templates(self):
        with self.lock:
            return self._read()["templates"]

    def set_templates(self, raws):
        with self.lock:
            data = self._read()
            data["templates"] = raws
            self._write(data)

    def get_sets(self):
        with self.lock:
            return self._read()["template_sets"]

    def set_set(self, key, raws):
        with self.lock:
            data = self._read()
            data["template_sets"][key] = raws
            self._write(data)

    def delete_set(self, key):
        with self.lock:
            data = self._read()
            data["template_sets"].pop(key, None)
            self._write(data)


class RedisStore:
    """Persists base templates and template sets into the configured Redis."""

    def __init__(self, redis):
        self.r = redis
        self.lock = threading.Lock()

    def _load(self, key):
        v = self.r.do("GET", [key])
        if not v:
            return []
        try:
            data = json.loads(v)
        except ValueError:
            return []
        return data if isinstance(data, list) else []

    def get_templates(self):
        return self._load(STORE_TEMPLATES_KEY)

    def set_templates(self, raws):
        if raws:
            self.r.do("SET", [STORE_TEMPLATES_KEY, _dump(raws)])
        else:
            self.r.do("DEL", [STORE_TEMPLATES_KEY])

    def _set_keys(self):
        keys = []
        v = self.r.do("GET", [STORE_SETS_INDEX])
        if v:
            try:
                data = json.loads(v)
                if isinstance(data, list):
                    keys = [k for k in data if isinstance(k, str)]
            except ValueError:
                pass
        return keys

    def _write_set_keys(self, keys):
        if keys:
            self.r.do("SET", [STORE_SETS_INDEX, _dump(sorted(set(keys)))])
        else:
            self.r.do("DEL", [STORE_SETS_INDEX])

    def get_sets(self):
        keys = set(self._set_keys())
        try:
            found = self.r.do("KEYS", [STORE_SETS_PREFIX + "*"]) or []
            if isinstance(found, list):
                for k in found:
                    if isinstance(k, str) and k.startswith(STORE_SETS_PREFIX):
                        keys.add(k[len(STORE_SETS_PREFIX):])
        except Exception:
            pass
        out = {}
        for k in sorted(keys):
            raws = self._load(STORE_SETS_PREFIX + k)
            if raws:
                out[k] = raws
        return out

    def set_set(self, key, raws):
        with self.lock:
            self.r.do("SET", [STORE_SETS_PREFIX + key, _dump(raws)])
            keys = self._set_keys()
            if key not in keys:
                keys.append(key)
            self._write_set_keys(keys)

    def delete_set(self, key):
        with self.lock:
            self.r.do("DEL", [STORE_SETS_PREFIX + key])
            self._write_set_keys([k for k in self._set_keys() if k != key])


def _default_store_path(templates_dir):
    """Location of the JSON store used when no external Redis is configured."""
    # Kept outside the templates directory so that rewriting/recreating the
    # templates directory between restarts does not wipe persisted mocks.  The
    # key includes the identity of the directory's parent so a reused path in a
    # freshly created tree does not pick up stale state.
    import hashlib
    import tempfile
    root = os.path.abspath(templates_dir or ".")
    ident = root
    try:
        st = os.stat(os.path.dirname(root) or root)
        ident = "%s|%d|%d" % (root, st.st_dev, st.st_ino)
    except OSError:
        pass
    digest = hashlib.sha1(ident.encode("utf-8", "surrogateescape")).hexdigest()[:20]
    base = os.path.join(tempfile.gettempdir(), "hmock-store")
    return os.path.join(base, "store-%s.json" % digest)


def make_store(templates_dir):
    # API-added mocks live in the configured external Redis under the reserved
    # __hmock_internal:* keyspace.  With the in-memory Redis backend (which does
    # not survive restarts) they are persisted to a JSON file instead;
    # HM_STORE_PATH selects that file explicitly.
    path = os.environ.get("HM_STORE_PATH", "").strip()
    if path:
        return FileStore(path)
    if isinstance(get_redis(), RemoteRedis):
        return RedisStore(get_redis())
    return FileStore(_default_store_path(templates_dir))


class Registry:
    """Holds the filesystem mocks plus persisted API mocks and builds the active set."""

    def __init__(self, fs_parsed, store):
        self.fs_parsed = fs_parsed
        self.store = store
        self.lock = threading.RLock()
        self.active = []
        self.snapshot = self._snap([], {})

    def _sources(self, base, sets):
        parsed = list(self.fs_parsed)
        parsed.append(("api:templates", list(base), None))
        for k in sorted(sets):
            parsed.append(("api:template_sets:%s" % k, list(sets[k]), None))
        return parsed

    def build(self, base, sets):
        return build_mocks(self._sources(base, sets))

    @staticmethod
    def _snap(base, sets):
        try:
            return _dump([base, sets])
        except Exception:
            return None

    def apply(self, built, base=None, sets=None):
        global MOCKS
        if base is not None and sets is not None:
            self.snapshot = self._snap(base, sets)
        global NAMED_TEMPLATES
        mocks, named, active = built
        NAMED_TEMPLATES = dict(named)
        MOCKS = mocks
        self.active = active
        notify_brokers(mocks, wait=5.0 if _brokers_changed(mocks) else 0.0)

    def _clean(self, base, sets):
        clean_base = []
        for raw in base:
            try:
                clean_base.extend(validate_raws(raw, "api:templates"))
            except LoadError as e:
                log.error("skipping invalid persisted template", error=str(e))
        clean_sets = {}
        for k, raws in sets.items():
            try:
                clean_sets[k] = validate_raws(raws, "api:template_sets:%s" % k)
            except LoadError as e:
                log.error("skipping invalid persisted template set", set=k, error=str(e))
        return clean_base, clean_sets

    def load_persisted(self, quiet=False):
        """(Re)load persisted mocks from the store; returns True if applied."""
        with self.lock:
            try:
                base = self.store.get_templates()
                sets = self.store.get_sets()
            except Exception as e:
                if not quiet:
                    log.error("failed to load persisted templates", error=str(e))
                return False
            snap = self._snap(base, sets)
            if quiet and snap is not None and snap == self.snapshot:
                return False
            clean_base, clean_sets = self._clean(base, sets)
            try:
                built = self.build(clean_base, clean_sets)
            except LoadError as e:
                log.error("failed to apply persisted templates", error=str(e))
                built = self._tolerant_build(clean_base, clean_sets)
            self.apply(built, base, sets)
            return True

    def _tolerant_build(self, base, sets):
        """Build skipping persisted sources that cannot be built."""
        use_base = []
        try:
            self.build(base, {})
            use_base = base
        except LoadError as e:
            log.error("skipping persisted templates", error=str(e))
        use_sets = {}
        for k in sorted(sets):
            trial = dict(use_sets)
            trial[k] = sets[k]
            try:
                self.build(use_base, trial)
                use_sets = trial
            except LoadError as e:
                log.error("skipping persisted template set", set=k, error=str(e))
        return self.build(use_base, use_sets)

    def reload(self):
        return self.load_persisted(quiet=True)

    def _try_build(self, base, sets):
        try:
            return self.build(base, sets)
        except LoadError as e:
            log.error("failed to rebuild mocks", error=str(e))
        try:
            return self._tolerant_build(base, sets)
        except LoadError as e:
            log.error("failed to rebuild mocks", error=str(e))
            return None

    def add_templates(self, raws):
        with self.lock:
            base = list(self.store.get_templates())
            pos = {r.get("key"): i for i, r in enumerate(base)}
            for raw in raws:
                k = raw["key"]
                if k in pos:
                    base[pos[k]] = raw
                else:
                    pos[k] = len(base)
                    base.append(raw)
            sets = self.store.get_sets()
            built = self.build(base, sets)
            self.store.set_templates(base)
            self.apply(built, base, sets)

    def delete_all_templates(self):
        with self.lock:
            sets = self.store.get_sets()
            built = self._try_build([], sets)
            self.store.set_templates([])
            if built is not None:
                self.apply(built, [], sets)
            else:
                self.snapshot = self._snap([], sets)

    def delete_template(self, key):
        with self.lock:
            base = list(self.store.get_templates())
            new = [r for r in base if r.get("key") != key]
            if len(new) == len(base):
                return False
            sets = self.store.get_sets()
            built = self._try_build(new, sets)
            self.store.set_templates(new)
            if built is not None:
                self.apply(built, new, sets)
            else:
                self.snapshot = self._snap(new, sets)
            return True

    def set_template_set(self, set_key, raws):
        with self.lock:
            base = self.store.get_templates()
            sets = dict(self.store.get_sets())
            sets[set_key] = raws
            built = self.build(base, sets)
            self.store.set_set(set_key, raws)
            if not raws:
                sets.pop(set_key, None)
            self.apply(built, base, sets)

    def delete_template_set(self, set_key):
        with self.lock:
            base = self.store.get_templates()
            sets = dict(self.store.get_sets())
            sets.pop(set_key, None)
            built = self._try_build(base, sets)
            self.store.delete_set(set_key)
            if built is not None:
                self.apply(built, base, sets)
            else:
                self.snapshot = self._snap(base, sets)

    def reload_fs(self, root):
        """Rescan the templates directory and rebuild the active mocks."""
        parsed = scan_fs(root)
        with self.lock:
            old = self.fs_parsed
            self.fs_parsed = parsed
            try:
                base = self.store.get_templates()
                sets = self.store.get_sets()
            except Exception as e:
                log.error("failed to load persisted templates", error=str(e))
                base, sets = [], {}
            clean_base, clean_sets = self._clean(base, sets)
            try:
                built = self.build(clean_base, clean_sets)
            except LoadError as e:
                log.error("failed to reload templates directory", error=str(e))
                # skip broken files, keep everything else
                self.fs_parsed = [t for t in parsed if t[2] is None]
                try:
                    built = self._tolerant_build(clean_base, clean_sets)
                except LoadError as e2:
                    log.error("failed to reload templates directory", error=str(e2))
                    self.fs_parsed = old
                    return False
            self.apply(built, base, sets)
            log.debug("templates directory reloaded", count=len(MOCKS))
            return True

    def watch_fs(self, root, interval, last=None):
        if last is None:
            last = _fs_signature(root)
        while True:
            time.sleep(interval)
            try:
                sig = _fs_signature(root)
                if sig != last:
                    # let in-progress writes settle
                    time.sleep(0.05)
                    sig = _fs_signature(root)
                    self.reload_fs(root)
                    last = sig
            except Exception as e:
                log.debug("templates directory watch failed", error=str(e))

    def reload_loop(self, interval):
        while True:
            time.sleep(interval)
            try:
                self.reload()
            except Exception as e:
                log.debug("template reload failed", error=str(e))

REGISTRY = None


def _referenced_files():
    out = set()
    for m in list(MOCKS):
        out.update(getattr(m, "body_files", ()) or ())
    return out


def _fs_signature(root):
    """Cheap fingerprint of the templates directory.

    YAML files and files referenced by loaded mocks (body_from_file,
    body_from_binary_file) are tracked by content; other files only by
    presence, so unrelated files (logs, scratch files) living in the
    directory do not trigger reloads."""
    import hashlib
    referenced = _referenced_files()
    now = time.time()
    sig = []
    seen_dirs = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        try:
            real = os.path.realpath(dirpath)
        except OSError:
            real = dirpath
        if real in seen_dirs:
            dirnames[:] = []
            continue
        seen_dirs.add(real)
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            tracked = name.endswith((".yaml", ".yml"))
            if not tracked and referenced:
                tracked = os.path.realpath(full) in referenced
            if not tracked:
                sig.append((full,))
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            stat_key = (st.st_size, st.st_mtime_ns, st.st_ino, st.st_ctime_ns)
            entry = (full,) + stat_key
            if st.st_size <= 1 << 20:
                # content hashes are cached by stat; files modified very
                # recently are re-hashed since coarse timestamps may hide edits
                cached = _HASH_CACHE.get(full)
                recent = abs(now - st.st_mtime_ns / 1e9) < 3 or abs(now - st.st_ctime_ns / 1e9) < 3
                if cached is not None and cached[0] == stat_key and not recent:
                    digest = cached[1]
                else:
                    try:
                        with open(full, "rb") as fh:
                            digest = hashlib.md5(fh.read()).hexdigest()
                    except OSError:
                        continue
                    _HASH_CACHE[full] = (stat_key, digest)
                entry += (digest,)
            sig.append(entry)
    return tuple(sig)


_HASH_CACHE = {}


# ---------------------------------------------------------------------------
# Admin HTTP server
# ---------------------------------------------------------------------------

def parse_mock_payload(body):
    text = decode_bytes(body).strip()
    if text == "":
        raise LoadError("request body is empty")
    try:
        data = json.loads(text)
    except ValueError:
        try:
            docs = [d for d in load_yaml_docs(io.StringIO(text.replace("\r\n", "\n"))) if d is not None]
        except yaml.YAMLError as e:
            raise LoadError("invalid request body: %s" % e)
        if not docs:
            raise LoadError("request body is empty")
        data = []
        for d in docs:
            if isinstance(d, list):
                data.extend(d)
            else:
                data.append(d)
    if data is None:
        raise LoadError("request body is empty")
    raws = validate_raws(data, "request")
    for raw in raws:
        kind = raw.get("kind") or "Behavior"
        if kind == "Behavior" and not raw.get("extend"):
            _check_required(raw, "request")
    # ensure the payload is JSON-serializable for persistence
    return json.loads(_dump(raws))


class AdminHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hmock"
    sys_version = ""

    def log_message(self, fmt, *args):
        log.debug("admin http server: " + (fmt % args))

    def version_string(self):
        return self.server_version

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.handle_admin
        raise AttributeError(name)

    read_body = Handler.read_body

    def reply(self, status, obj=None):
        body = b"" if obj is None else _dump(obj).encode("utf-8")
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json; charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if status != 204 and self.command != "HEAD":
            self.wfile.write(body)
        self.wfile.flush()

    def handle_admin(self):
        try:
            body = self.read_body()
            path = urllib.parse.urlsplit(self.path).path or "/"
            if len(path) > 1:
                path = path.rstrip("/")
            method = self.command.upper()
            status, obj = self.route(method, path, body)
        except Exception as e:
            log.error("admin request failed", error=str(e))
            status, obj = 500, {"message": str(e)}
        try:
            self.reply(status, obj)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def route(self, method, path, body):
        reg = REGISTRY
        prefix = "/api/v1"
        if path == prefix + "/health":
            if method in ("GET", "HEAD"):
                return 200, {"status": "OK"}
            return 405, {"message": "method not allowed"}
        if path == prefix + "/templates":
            if method == "GET":
                return 200, list(reg.active)
            if method == "POST":
                try:
                    raws = parse_mock_payload(body)
                    reg.add_templates(raws)
                except LoadError as e:
                    return 400, {"message": str(e)}
                log.info("templates added via admin api", count=len(raws))
                return 200, raws
            if method == "DELETE":
                reg.delete_all_templates()
                return 204, None
            return 405, {"message": "method not allowed"}
        if path.startswith(prefix + "/templates/"):
            key = urllib.parse.unquote(path[len(prefix + "/templates/"):])
            if method == "DELETE" and key:
                if not reg.delete_template(key):
                    return 404, {"message": "template %s not found" % key}
                return 204, None
            return 405, {"message": "method not allowed"}
        if path.startswith(prefix + "/template_sets/"):
            set_key = urllib.parse.unquote(path[len(prefix + "/template_sets/"):])
            if not set_key:
                return 404, {"message": "not found"}
            if method == "POST":
                try:
                    raws = parse_mock_payload(body)
                    reg.set_template_set(set_key, raws)
                except LoadError as e:
                    return 400, {"message": str(e)}
                return 200, raws
            if method == "DELETE":
                reg.delete_template_set(set_key)
                return 204, None
            return 405, {"message": "method not allowed"}
        if path == prefix + "/evaluate":
            if method != "POST":
                return 405, {"message": "method not allowed"}
            text = decode_bytes(body).strip()
            if not text:
                return 400, {"message": "request body is empty"}
            try:
                data = json.loads(text)
            except ValueError as e:
                return 400, {"message": "invalid JSON body: %s" % e}
            try:
                return 200, evaluate_request(data)
            except EvaluateError as e:
                return 400, {"message": str(e)}
        return 404, {"message": "not found"}


# ---------------------------------------------------------------------------
# Kafka / AMQP messaging
# ---------------------------------------------------------------------------

_MSG_CTX_ZERO = {
    "KafkaTopic": "",
    "KafkaPayload": "",
    "AMQPExchange": "",
    "AMQPRoutingKey": "",
    "AMQPQueue": "",
    "AMQPPayload": "",
    "GRPCService": "",
    "GRPCMethod": "",
    "GRPCPayload": "",
    "GRPCHeader": HeaderMap(),
}


def _http_ctx_zero():
    return {
        "HTTPHeader": HeaderMap(),
        "HTTPBody": "",
        "HTTPPath": "",
        "HTTPQueryString": "",
        "HTTPContext": None,
        "HTTPPathParams": {},
    }


def _env_str(name):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return None
    return v


def _bool_str(v):
    return v.strip().lower() in ("1", "t", "true", "yes", "y", "on")


def _split_brokers(v):
    return [b.strip() for b in (v or "").split(",") if b.strip()]


def kafka_settings(role):
    """Resolve the connection settings for 'producer' or 'consumer'."""
    brokers = _env_str("HM_KAFKA_%s_SEED_BROKERS" % role.upper())
    if brokers is None:
        brokers = os.environ.get("HM_KAFKA_SEED_BROKERS", "kafka:9092")
    user = _env_str("HM_KAFKA_SASL_%s_USERNAME" % role.upper())
    if user is None:
        user = os.environ.get("HM_KAFKA_SASL_USERNAME", "")
    password = _env_str("HM_KAFKA_SASL_%s_PASSWORD" % role.upper())
    if password is None:
        password = os.environ.get("HM_KAFKA_SASL_PASSWORD", "")
    tls = _env_str("HM_KAFKA_TLS_%s_ENABLED" % role.upper())
    if tls is None:
        tls = os.environ.get("HM_KAFKA_TLS_ENABLED", "") or "false"
    tls = _bool_str(tls)
    sasl = bool(user) and bool(password)
    cfg = {
        "bootstrap_servers": _split_brokers(brokers) or ["kafka:9092"],
        "client_id": os.environ.get("HM_KAFKA_CLIENT_ID", "") or "hmock",
    }
    if sasl:
        cfg["security_protocol"] = "SASL_SSL" if tls else "SASL_PLAINTEXT"
        cfg["sasl_mechanism"] = "PLAIN"
        cfg["sasl_plain_username"] = user
        cfg["sasl_plain_password"] = password
    else:
        cfg["security_protocol"] = "SSL" if tls else "PLAINTEXT"
    return cfg


def _check_condition(mock, ctx):
    if not mock.condition:
        return True
    try:
        out = render(mock.condition, ctx)
    except Exception as e:
        log.debug("condition render failed", key=mock.key, error=str(e))
        return False
    if out.strip() != "true":
        log.debug("condition not met", key=mock.key, result=out)
        return False
    return True


def run_message_actions(mock, ctx):
    """Run the actions of a mock triggered by a broker message."""
    for act in mock.actions:
        try:
            kind = act[0]
            if kind == "sleep":
                if act[1] > 0:
                    time.sleep(act[1])
            elif kind == "redis":
                for item in act[1]:
                    try:
                        render(item, ctx)
                    except Exception as e:
                        log.error("failed to render redis action", key=mock.key, error=str(e))
            elif kind == "send_http":
                _, url_tpl, method, hdrs, body_tpl, binary, bin_name = act
                try:
                    url = render(url_tpl, ctx).strip()
                    out_headers = [(k.strip(), render(v, ctx).strip()) for k, v in hdrs]
                    body = render(body_tpl, ctx) if binary is None else ""
                except Exception as e:
                    log.error("failed to render send_http", key=mock.key, error=str(e))
                    continue
                if binary is not None:
                    out_headers, body = _binary_request(method, out_headers, binary, bin_name)
                send_http_request(mock.key, url, method, out_headers, body)
            elif kind in ("publish_kafka", "publish_amqp"):
                run_publish_action(mock, act, ctx)
            # reply_http has no meaning for broker messages
        except Exception as e:
            log.error("action failed", key=mock.key, action=act[0], error=str(e))


def _render_name(tpl, ctx):
    """Render a templated destination name (topic, exchange, routing key)."""
    if "{{" not in tpl:
        return tpl
    return render(tpl, ctx).strip()


def run_publish_action(mock, act, ctx):
    if act[0] == "publish_kafka":
        _, topic, payload_tpl = act
        try:
            payload = render(payload_tpl, ctx)
            topic = _render_name(topic, ctx)
        except Exception as e:
            log.error("failed to render publish_kafka", key=mock.key, error=str(e))
            return
        if KAFKA is None:
            log.error("kafka is not enabled, skipping publish_kafka", key=mock.key, topic=topic)
            return
        KAFKA.publish(mock.key, topic, payload)
    else:
        _, exch, rk, payload_tpl = act
        try:
            payload = render(payload_tpl, ctx)
            exch = _render_name(exch, ctx)
            rk = _render_name(rk, ctx)
        except Exception as e:
            log.error("failed to render publish_amqp", key=mock.key, error=str(e))
            return
        if AMQP is None:
            log.error("amqp is not enabled, skipping publish_amqp", key=mock.key,
                      exchange=exch, routing_key=rk)
            return
        AMQP.publish(mock.key, exch, rk, payload)


class _Worker:
    """Runs message handlers sequentially, off the network thread."""

    def __init__(self, name, fn):
        import queue
        self.q = queue.Queue()
        self.fn = fn
        threading.Thread(target=self._run, name=name, daemon=True).start()

    def put(self, item):
        self.q.put(item)

    def _run(self):
        while True:
            item = self.q.get()
            try:
                self.fn(*item)
            except Exception as e:
                log.error("message handling failed", error=str(e))


class _Bridge:
    """Common desired-state synchronisation between mocks and a consumer thread."""

    def __init__(self):
        self.cond = threading.Condition()
        self.wanted = None
        self.gen = 0
        self.done_gen = 0

    def set_wanted(self, wanted, wait=0.0, force_wait=False):
        with self.cond:
            if wanted == self.wanted and not force_wait:
                return self.done_gen >= self.gen
            if wanted == self.wanted:
                target = self.gen
            else:
                self.wanted = wanted
                self.gen += 1
                target = self.gen
            if wait > 0:
                deadline = time.time() + wait
                while self.done_gen < target:
                    left = deadline - time.time()
                    if left <= 0:
                        return False
                    self.cond.wait(left)
            return True

    def _report_error(self, msg, **f):
        self.failures = getattr(self, "failures", 0) + 1
        if self.failures == 1 or self.failures % 30 == 0:
            log.error(msg, **f)
        else:
            log.debug(msg, **f)

    def _snapshot(self):
        with self.cond:
            return self.gen, self.wanted

    def _mark_done(self, gen):
        with self.cond:
            if gen > self.done_gen:
                self.done_gen = gen
                self.cond.notify_all()


PROCESS_START_MS = int(time.time() * 1000)


def _kafka_client_conf(cfg):
    """Translate resolved settings into kafka-python client keyword arguments."""
    conf = {
        "bootstrap_servers": list(cfg["bootstrap_servers"]),
        "client_id": cfg["client_id"],
        "security_protocol": cfg["security_protocol"],
        "request_timeout_ms": 15000,
        "reconnect_backoff_ms": 100,
        "reconnect_backoff_max_ms": 1000,
    }
    if "sasl_plain_username" in cfg:
        conf["sasl_mechanism"] = cfg.get("sasl_mechanism", "PLAIN")
        conf["sasl_plain_username"] = cfg["sasl_plain_username"]
        conf["sasl_plain_password"] = cfg["sasl_plain_password"]
    if cfg["security_protocol"] in ("SSL", "SASL_SSL"):
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        conf["ssl_context"] = ctx
    return conf


def _kafka_new(cls, conf):
    """Instantiate a kafka-python client, dropping options its version lacks."""
    conf = dict(conf)
    conf.setdefault("bootstrap_timeout_ms", 5000)
    conf.setdefault("api_version_auto_timeout_ms", 5000)
    known = getattr(cls, "DEFAULT_CONFIG", None)
    if isinstance(known, dict):
        conf = {k: v for k, v in conf.items() if k in known}
    return cls(**conf)


def _quiet_kafka_logging():
    import logging
    lg = logging.getLogger("kafka")
    lg.addHandler(logging.NullHandler())
    lg.propagate = False
    lg.setLevel(logging.CRITICAL)


class _KafkaPythonBridge(_Bridge):
    def __init__(self):
        import kafka  # noqa: F401  (fail early when the client library is missing)
        _Bridge.__init__(self)
        _quiet_kafka_logging()
        self.consumer_cfg = kafka_settings("consumer")
        self.producer_cfg = kafka_settings("producer")
        self.producer = None
        self.plock = threading.Lock()
        self.since = {}
        self.next_offset = {}
        self.worker = _Worker("kafka-worker", self.dispatch)
        threading.Thread(target=self._consume_loop, name="kafka-consumer", daemon=True).start()

    def _late_topics(self):
        lt = getattr(self, "late", None)
        if lt is None:
            lt = self.late = set()
        return lt

    def _note_missing(self, wanted, present):
        """Topics wanted but absent from the cluster metadata: once they get
        created every message they hold was produced after they became wanted,
        so they are consumed from their very beginning."""
        lt = self._late_topics()
        for t in wanted:
            if t not in present:
                lt.add(t)
        for t in list(lt):
            if t not in wanted:
                lt.discard(t)

    def set_wanted(self, wanted, wait=0.0, force_wait=False):
        with self.cond:
            if wanted is not None and wanted != self.wanted:
                now_ms = PROCESS_START_MS if self.wanted is None else int(time.time() * 1000)
                for t in wanted:
                    self.since.setdefault(t, now_ms)
                for t in list(self.since):
                    if t not in wanted:
                        self.since.pop(t, None)
        return _Bridge.set_wanted(self, wanted, wait, force_wait)

    # -- publishing ---------------------------------------------------------
    def _get_producer(self):
        if self.producer is None:
            from kafka import KafkaProducer
            conf = _kafka_client_conf(self.producer_cfg)
            conf.update({"acks": 1, "linger_ms": 0, "retries": 5, "max_block_ms": 10000})
            self.producer = _kafka_new(KafkaProducer, conf)
        return self.producer

    def _close_producer(self):
        p, self.producer = self.producer, None
        if p is not None:
            try:
                p.close(timeout=1)
            except Exception:
                pass

    def publish(self, key, topic, payload):
        data = encode_str(payload)
        err = None
        with self.plock:
            for attempt in range(3):
                try:
                    prod = self._get_producer()
                    prod.send(topic, value=data).get(timeout=12)
                    err = None
                    break
                except Exception as e:
                    err = e
                    log.debug("kafka publish attempt failed", key=key, topic=topic,
                              error=str(e) or type(e).__name__)
                    if type(e).__name__ in ("NoBrokersAvailable", "KafkaConnectionError"):
                        self._close_producer()
                    time.sleep(0.3 * (attempt + 1))
        if err is None:
            log.info("published kafka message", key=key, topic=topic, payload=payload)
            return True
        log.error("failed to publish kafka message", key=key, topic=topic,
                  error=str(err) or type(err).__name__)
        return False

    # -- consuming ----------------------------------------------------------
    def dispatch(self, topic, payload):
        log.debug("kafka message consumed", topic=topic, payload=payload)
        for mock in list(MOCKS):
            if mock.kafka is None or mock.kafka != topic:
                continue
            ctx = _http_ctx_zero()
            ctx.update(_MSG_CTX_ZERO)
            ctx["KafkaTopic"] = topic
            ctx["KafkaPayload"] = payload
            ctx["Values"] = mock.values
            if not _check_condition(mock, ctx):
                continue
            log.debug("mock matched", key=mock.key, topic=topic)
            run_message_actions(mock, ctx)

    def _start_offset(self, consumer, tp):
        """Offset of the first message produced since the topic became wanted."""
        nxt = self.next_offset.get((tp.topic, tp.partition))
        if nxt is not None:
            return nxt
        with self.cond:
            ts = self.since.get(tp.topic, PROCESS_START_MS)
        off = None
        for attempt in range(4):
            try:
                found = consumer.offsets_for_times({tp: ts}, timeout_ms=5000)
                ot = found.get(tp) if found else None
                if ot is not None and ot.offset is not None and ot.offset >= 0:
                    off = ot.offset
                break
            except Exception as e:
                # a transient failure must not make us skip to the end
                log.debug("kafka offsets_for_times failed", topic=tp.topic, error=str(e))
                time.sleep(0.25 * (attempt + 1))
        else:
            if tp.topic in self._late_topics():
                beg = consumer.beginning_offsets([tp], timeout_ms=5000)
                return max(beg.get(tp, 0) or 0, 0)
        if off is None:
            end = consumer.end_offsets([tp], timeout_ms=5000)
            off = end.get(tp, 0) or 0
        return max(off, 0)

    def _consume_loop(self):
        from kafka import KafkaConsumer, TopicPartition
        while True:
            consumer = None
            try:
                conf = _kafka_client_conf(self.consumer_cfg)
                conf.update({
                    "group_id": None,
                    "enable_auto_commit": False,
                    "auto_offset_reset": "earliest",
                    "metadata_max_age_ms": 2000,
                    "fetch_max_wait_ms": 100,
                    "allow_auto_create_topics": False,
                })
                consumer = _kafka_new(KafkaConsumer, conf)
                self.failures = 0
                log.debug("kafka consumer connected")
                assigned = set()
                current = None
                last_refresh = 0.0
                while True:
                    gen, wanted = self._snapshot()
                    wanted = frozenset(wanted or ())
                    have = {tp[0] for tp in assigned}
                    missing = wanted - have
                    interval = 0.5 if missing else 3.0
                    if wanted != current or time.time() - last_refresh > interval:
                        tps = set()
                        if wanted:
                            known = consumer.topics()
                            self._note_missing(wanted, known)
                            for t in wanted:
                                if t not in known:
                                    continue
                                for p in (consumer.partitions_for_topic(t) or ()):
                                    tps.add((t, p))
                        last_refresh = time.time()
                        removed = assigned - tps
                        for tp in removed:
                            if tp[0] not in wanted:
                                self.next_offset.pop(tp, None)
                        fresh = sorted(tps - assigned)
                        if fresh or removed:
                            starts = {}
                            for t, p in fresh:
                                starts[(t, p)] = self._start_offset(consumer, TopicPartition(t, p))
                            consumer.assign([TopicPartition(t, p) for t, p in sorted(tps)])
                            for t, p in sorted(tps):
                                if (t, p) in starts:
                                    off = starts[(t, p)]
                                else:
                                    off = self.next_offset.get((t, p))
                                    if off is None:
                                        off = self._start_offset(consumer, TopicPartition(t, p))
                                consumer.seek(TopicPartition(t, p), off)
                                self.next_offset[(t, p)] = off
                        assigned = tps
                        current = wanted
                        self.failures = 0
                    self._mark_done(gen)
                    if not assigned:
                        time.sleep(0.2)
                        continue
                    batches = consumer.poll(timeout_ms=200, max_records=500)
                    for tp in sorted(batches, key=lambda x: (x.topic, x.partition)):
                        for m in batches[tp]:
                            if (m.topic, m.partition) not in assigned:
                                continue
                            val = m.value if m.value is not None else b""
                            self.next_offset[(m.topic, m.partition)] = m.offset + 1
                            self.worker.put((m.topic, decode_bytes(val)))
            except Exception as e:
                self._report_error("kafka consumer error, reconnecting",
                                   error=str(e) or type(e).__name__)
                # topics are only consumed from their start time; keep them
                time.sleep(1.0)
            finally:
                if consumer is not None:
                    try:
                        consumer.close()
                    except Exception:
                        pass


def _rdkafka_conf(cfg):
    """Translate resolved settings into librdkafka configuration."""
    conf = {
        "bootstrap.servers": ",".join(cfg["bootstrap_servers"]),
        "client.id": cfg["client_id"],
        "security.protocol": cfg["security_protocol"].lower(),
        "log_level": 0,
        "socket.keepalive.enable": True,
        "reconnect.backoff.ms": 100,
        "reconnect.backoff.max.ms": 1000,
        "error_cb": lambda err: log.debug("kafka client error", error=str(err)),
    }
    if "sasl_plain_username" in cfg:
        conf["sasl.mechanisms"] = cfg.get("sasl_mechanism", "PLAIN")
        conf["sasl.username"] = cfg["sasl_plain_username"]
        conf["sasl.password"] = cfg["sasl_plain_password"]
    if cfg["security_protocol"] in ("SSL", "SASL_SSL"):
        conf["enable.ssl.certificate.verification"] = False
    return conf


class KafkaBridge(_KafkaPythonBridge):
    """Kafka support built on librdkafka (confluent-kafka)."""

    def __init__(self):
        import confluent_kafka  # noqa: F401  (fail early when the client library is missing)
        _Bridge.__init__(self)
        self.consumer_cfg = kafka_settings("consumer")
        self.producer_cfg = kafka_settings("producer")
        self.producer = None
        self.plock = threading.Lock()
        self.since = {}
        self.next_offset = {}
        self.worker = _Worker("kafka-worker", self.dispatch)
        threading.Thread(target=self._consume_loop, name="kafka-consumer", daemon=True).start()

    # -- publishing ---------------------------------------------------------
    def _get_producer(self):
        if self.producer is None:
            from confluent_kafka import Producer
            conf = _rdkafka_conf(self.producer_cfg)
            conf.update({"acks": "1", "linger.ms": 0, "message.timeout.ms": 15000,
                         "message.send.max.retries": 10, "retry.backoff.ms": 200})
            self.producer = Producer(conf)
        return self.producer

    def _close_producer(self):
        p, self.producer = self.producer, None
        if p is not None:
            try:
                p.flush(0)
            except Exception:
                pass

    def publish(self, key, topic, payload):
        data = encode_str(payload)
        err = None
        with self.plock:
            for attempt in range(3):
                results = []
                try:
                    prod = self._get_producer()
                    while True:
                        try:
                            prod.produce(topic, value=data,
                                         on_delivery=lambda e, m: results.append(e))
                            break
                        except BufferError:
                            prod.poll(0.2)
                    prod.flush(20)
                    if results and results[0] is None:
                        err = None
                        break
                    err = results[0] if results else "delivery timed out"
                except Exception as e:
                    err = e
                log.debug("kafka publish attempt failed", key=key, topic=topic, error=str(err))
                if not results:
                    self._close_producer()
                time.sleep(0.3 * (attempt + 1))
        if err is None:
            log.info("published kafka message", key=key, topic=topic, payload=payload)
            return True
        log.error("failed to publish kafka message", key=key, topic=topic, error=str(err))
        return False

    # -- consuming ----------------------------------------------------------
    def _start_offset(self, consumer, t, p):
        from confluent_kafka import TopicPartition
        nxt = self.next_offset.get((t, p))
        if nxt is not None:
            return nxt
        with self.cond:
            ts = self.since.get(t, PROCESS_START_MS)
        off = None
        ok = False
        for attempt in range(4):
            try:
                found = consumer.offsets_for_times([TopicPartition(t, p, ts)], timeout=5)
                if found and found[0].error is None:
                    ok = True
                    if found[0].offset >= 0:
                        off = found[0].offset
                    break
                log.debug("kafka offsets_for_times failed", topic=t,
                          error=str(found[0].error) if found else "no result")
            except Exception as e:
                log.debug("kafka offsets_for_times failed", topic=t, error=str(e))
            time.sleep(0.25 * (attempt + 1))
        if not ok and t in self._late_topics():
            # the topic was created after it became wanted: never skip to its
            # end on a lookup failure, its messages are all new
            lo, _hi = consumer.get_watermark_offsets(TopicPartition(t, p), timeout=5, cached=False)
            return max(lo if lo is not None else 0, 0)
        if off is None:
            _lo, hi = consumer.get_watermark_offsets(TopicPartition(t, p), timeout=5, cached=False)
            off = hi if hi is not None and hi >= 0 else 0
        return max(off, 0)

    def _consume_loop(self):
        from confluent_kafka import Consumer, TopicPartition, KafkaError
        while True:
            consumer = None
            try:
                conf = _rdkafka_conf(self.consumer_cfg)
                conf.update({
                    "group.id": "hmock-%d-%d" % (os.getpid(), int(time.time() * 1000)),
                    "enable.auto.commit": False,
                    "enable.auto.offset.store": False,
                    "auto.offset.reset": "earliest",
                    "fetch.wait.max.ms": 100,
                    "topic.metadata.refresh.interval.ms": 2000,
                    "allow.auto.create.topics": False,
                })
                consumer = Consumer(conf)
                self.failures = 0
                assigned = set()
                current = None
                last_refresh = 0.0
                while True:
                    gen, wanted = self._snapshot()
                    wanted = frozenset(wanted or ())
                    have = {tp[0] for tp in assigned}
                    missing = wanted - have
                    interval = 0.5 if missing else 3.0
                    if wanted != current or time.time() - last_refresh > interval:
                        tps = set()
                        if wanted:
                            try:
                                md = consumer.list_topics(timeout=5)
                            except Exception as e:
                                self._report_error("kafka metadata request failed",
                                                   error=str(e) or type(e).__name__)
                                time.sleep(0.5)
                                continue
                            self._note_missing(wanted, {n for n, tm in md.topics.items()
                                                        if tm.error is None and tm.partitions})
                            for t in wanted:
                                tm = md.topics.get(t)
                                if tm is None or tm.error is not None:
                                    continue
                                for p in (tm.partitions or {}):
                                    tps.add((t, p))
                        last_refresh = time.time()
                        removed = assigned - tps
                        for tp in removed:
                            if tp[0] not in wanted:
                                self.next_offset.pop(tp, None)
                        fresh = tps - assigned
                        if fresh or removed:
                            offs = {}
                            for t, p in sorted(tps):
                                offs[(t, p)] = self._start_offset(consumer, t, p)
                            consumer.assign([TopicPartition(t, p, offs[(t, p)])
                                             for t, p in sorted(tps)])
                            for k, v in offs.items():
                                self.next_offset[k] = v
                        assigned = tps
                        current = wanted
                        self.failures = 0
                    self._mark_done(gen)
                    if not assigned:
                        time.sleep(0.2)
                        continue
                    msgs = consumer.consume(num_messages=500, timeout=0.2)
                    for m in msgs:
                        e = m.error()
                        if e is not None:
                            if e.code() != KafkaError._PARTITION_EOF:
                                log.debug("kafka consume error", error=str(e))
                            continue
                        if (m.topic(), m.partition()) not in assigned:
                            continue
                        val = m.value()
                        self.next_offset[(m.topic(), m.partition())] = m.offset() + 1
                        self.worker.put((m.topic(), decode_bytes(val if val is not None else b"")))
            except Exception as e:
                self._report_error("kafka consumer error, reconnecting",
                                   error=str(e) or type(e).__name__)
                time.sleep(1.0)
            finally:
                if consumer is not None:
                    try:
                        consumer.close()
                    except Exception:
                        pass


def _amqp_topic_match(pattern, key):
    pw = pattern.split(".")
    kw = key.split(".")

    @functools.lru_cache(maxsize=None)
    def m(i, j):
        if i == len(pw):
            return j == len(kw)
        if pw[i] == "#":
            return any(m(i + 1, k) for k in range(j, len(kw) + 1))
        if j == len(kw):
            return False
        if pw[i] == "*" or pw[i] == kw[j]:
            return m(i + 1, j + 1)
        return False

    return m(0, 0)


class AMQPBridge(_Bridge):
    def __init__(self):
        import pika  # noqa: F401  (fail early when the client library is missing)
        _Bridge.__init__(self)
        self.url = os.environ.get("HM_AMQP_URL", "") or "amqp://guest:guest@rabbitmq:5672"
        self.pub_conn = None
        self.pub_ch = None
        self.plock = threading.Lock()
        self.worker = _Worker("amqp-worker", self.dispatch)
        threading.Thread(target=self._consume_loop, name="amqp-consumer", daemon=True).start()

    def _params(self):
        import warnings
        warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"pika.*")
        warnings.filterwarnings("ignore", message=".*BlockingConnection is deprecated.*")
        import pika
        params = pika.URLParameters(self.url)
        params.connection_attempts = 1
        params.socket_timeout = 5
        params.blocked_connection_timeout = 30
        try:
            if "heartbeat" not in self.url:
                params.heartbeat = 10
        except Exception:
            pass
        return params

    # -- publishing ---------------------------------------------------------
    def publish(self, key, exchange, routing_key, payload):
        import pika
        err = None
        for attempt in range(3):
            with self.plock:
                try:
                    if self.pub_conn is None or not self.pub_conn.is_open or \
                            self.pub_ch is None or not self.pub_ch.is_open:
                        self._close_pub()
                        self.pub_conn = pika.BlockingConnection(self._params())
                        self.pub_ch = self.pub_conn.channel()
                    else:
                        self.pub_conn.process_data_events(time_limit=0)
                    self.pub_ch.basic_publish(exchange=exchange, routing_key=routing_key,
                                              body=encode_str(payload))
                    log.info("published amqp message", key=key, exchange=exchange,
                             routing_key=routing_key, payload=payload)
                    return True
                except Exception as e:
                    err = e
                    self._close_pub()
            time.sleep(0.3 * (attempt + 1))
        log.error("failed to publish amqp message", key=key, exchange=exchange,
                  routing_key=routing_key, error=str(err))
        return False

    def _close_pub(self):
        try:
            if self.pub_conn is not None and self.pub_conn.is_open:
                self.pub_conn.close()
        except Exception:
            pass
        self.pub_conn = None
        self.pub_ch = None

    # -- consuming ----------------------------------------------------------
    def dispatch(self, exchange, routing_key, queue, payload):
        log.debug("amqp message consumed", exchange=exchange, routing_key=routing_key,
                  queue=queue, payload=payload)
        candidates = [m for m in list(MOCKS) if m.amqp is not None and m.amqp[2] == queue]
        precise = [m for m in candidates
                   if (exchange == "" or m.amqp[0] == exchange)
                   and (m.amqp[1] == routing_key or _amqp_topic_match(m.amqp[1], routing_key))]
        for mock in (precise or candidates):
            ctx = _http_ctx_zero()
            ctx.update(_MSG_CTX_ZERO)
            ctx["AMQPExchange"] = exchange
            ctx["AMQPRoutingKey"] = routing_key
            ctx["AMQPQueue"] = queue
            ctx["AMQPPayload"] = payload
            ctx["Values"] = mock.values
            if not _check_condition(mock, ctx):
                continue
            log.debug("mock matched", key=mock.key, queue=queue)
            run_message_actions(mock, ctx)

    def _setup(self, conn, spec):
        """Declare exchange, queue and binding; tolerate pre-existing resources."""
        import pika.exceptions as pe
        exchange, rk, queue = spec

        def attempt(fn):
            ch = conn.channel()
            try:
                fn(ch)
                return True
            except (pe.ChannelClosedByBroker, pe.ChannelClosed) as e:
                log.debug("amqp declare refused", error=str(e))
                return False
            finally:
                try:
                    if ch.is_open:
                        ch.close()
                except Exception:
                    pass

        if exchange:
            if not attempt(lambda ch: ch.exchange_declare(exchange=exchange, exchange_type="topic",
                                                          durable=True)):
                if not attempt(lambda ch: ch.exchange_declare(exchange=exchange, passive=True)):
                    raise RuntimeError("cannot declare exchange %s" % exchange)
        if not attempt(lambda ch: ch.queue_declare(queue=queue, durable=True)):
            if not attempt(lambda ch: ch.queue_declare(queue=queue, passive=True)):
                raise RuntimeError("cannot declare queue %s" % queue)
        if exchange:
            if not attempt(lambda ch: ch.queue_bind(queue=queue, exchange=exchange, routing_key=rk)):
                raise RuntimeError("cannot bind queue %s to exchange %s" % (queue, exchange))

    def _consume_loop(self):
        import pika
        while True:
            conn = None
            try:
                conn = pika.BlockingConnection(self._params())
                ch = conn.channel()
                ch.basic_qos(prefetch_count=100)
                declared = set()
                consuming = {}
                self.failures = 0
                log.info("amqp connected")
                while True:
                    gen, wanted = self._snapshot()
                    wanted = set(wanted or ())
                    for spec in sorted(wanted - declared):
                        try:
                            self._setup(conn, spec)
                            declared.add(spec)
                        except (pika.exceptions.AMQPConnectionError, pika.exceptions.StreamLostError):
                            raise
                        except Exception as e:
                            log.error("amqp setup failed", exchange=spec[0], routing_key=spec[1],
                                      queue=spec[2], error=str(e))
                    declared &= wanted
                    queues = {s[2] for s in declared}
                    for q in sorted(queues - set(consuming)):
                        def on_msg(_ch, method, _props, body, q=q):
                            self.worker.put((method.exchange or "", method.routing_key or "", q,
                                             decode_bytes(body or b"")))
                        consuming[q] = ch.basic_consume(queue=q, on_message_callback=on_msg,
                                                        auto_ack=True)
                    for q in sorted(set(consuming) - queues):
                        try:
                            ch.basic_cancel(consuming.pop(q))
                        except Exception:
                            consuming.pop(q, None)
                    if not (wanted - declared):
                        self._mark_done(gen)
                    conn.process_data_events(time_limit=0.2)
                    if wanted - declared:
                        time.sleep(0.5)
            except Exception as e:
                self._report_error("amqp consumer error, reconnecting", error=str(e) or type(e).__name__)
                time.sleep(1.0)
            finally:
                if conn is not None:
                    try:
                        if conn.is_open:
                            conn.close()
                    except Exception:
                        pass


KAFKA = None
AMQP = None


# ---------------------------------------------------------------------------
# gRPC
# ---------------------------------------------------------------------------

GRPC_SERVER = None
GRPC_DESCRIPTORS = None
GRPC_DESC_LOCK = threading.Lock()


class GRPCDescriptorError(Exception):
    pass


def grpc_descriptor_paths():
    raw = os.environ.get("HM_GRPC_DESCRIPTOR_SET_PATHS", "") or ""
    base = TEMPLATES_ROOT or os.environ.get("HM_TEMPLATES_DIR", "./templates")
    out = []
    for p in raw.split(","):
        p = p.strip()
        if not p:
            continue
        if not os.path.isabs(p):
            p = os.path.join(base, p)
        out.append(p)
    return out


class GRPCDescriptors:
    """Protobuf descriptors loaded from descriptor-set files."""

    def __init__(self, paths):
        from google.protobuf import descriptor_pb2, descriptor_pool
        from google.protobuf.message import DecodeError
        if not paths:
            raise GRPCDescriptorError("HM_GRPC_DESCRIPTOR_SET_PATHS is not configured")
        files = {}
        order = []
        for p in paths:
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError as e:
                raise GRPCDescriptorError("failed to read descriptor set %s: %s" % (p, e))
            fds = descriptor_pb2.FileDescriptorSet()
            try:
                fds.ParseFromString(data)
            except (DecodeError, Exception) as e:
                raise GRPCDescriptorError("invalid descriptor set %s: %s" % (p, e))
            if not fds.file:
                raise GRPCDescriptorError("descriptor set %s contains no files" % p)
            for f in fds.file:
                if not f.name:
                    raise GRPCDescriptorError("invalid descriptor set %s: unnamed file" % p)
                if f.name not in files:
                    files[f.name] = f
                    order.append(f.name)
        self.pool = descriptor_pool.DescriptorPool()
        added = set()

        def add(name, stack=()):
            if name in added:
                return
            if name in stack:
                raise GRPCDescriptorError("import cycle in descriptor set at %s" % name)
            fdp = files.get(name)
            if fdp is None:
                fdp = _well_known_file(name)
                if fdp is None:
                    raise GRPCDescriptorError("descriptor set is missing dependency %s" % name)
            for dep in fdp.dependency:
                add(dep, stack + (name,))
            try:
                self.pool.Add(fdp)
            except Exception as e:
                raise GRPCDescriptorError("invalid descriptor %s: %s" % (name, e))
            added.add(name)

        for name in order:
            add(name)
        for name in order:
            try:
                self.pool.FindFileByName(name)
            except Exception as e:
                raise GRPCDescriptorError("invalid descriptor %s: %s" % (name, e))
        self._classes = {}

    def method(self, service, method):
        try:
            sd = self.pool.FindServiceByName(service)
        except KeyError:
            return None
        except Exception:
            return None
        md = sd.methods_by_name.get(method)
        return md

    def message_class(self, desc):
        cls = self._classes.get(desc.full_name)
        if cls is None:
            from google.protobuf import message_factory
            try:
                cls = message_factory.GetMessageClass(desc)
            except AttributeError:  # older protobuf
                cls = message_factory.MessageFactory(self.pool).GetPrototype(desc)
            self._classes[desc.full_name] = cls
        return cls


def _well_known_file(name):
    if not name.startswith("google/protobuf/"):
        return None
    try:
        import importlib
        mod = name[len("google/protobuf/"):-len(".proto")].replace("/", ".")
        importlib.import_module("google.protobuf." + mod + "_pb2")
    except Exception:
        pass
    try:
        from google.protobuf import descriptor_pb2, descriptor_pool
        fd = descriptor_pool.Default().FindFileByName(name)
        fdp = descriptor_pb2.FileDescriptorProto()
        fd.CopyToProto(fdp)
        return fdp
    except Exception:
        return None


def mocks_need_grpc(mocks):
    for m in mocks:
        if m.grpc is not None or any(a[0] == "reply_grpc" for a in m.actions):
            return True
    return False


def get_grpc_descriptors():
    """Return the loaded descriptors, loading them on first use."""
    global GRPC_DESCRIPTORS
    if GRPC_DESCRIPTORS is not None:
        return GRPC_DESCRIPTORS
    with GRPC_DESC_LOCK:
        if GRPC_DESCRIPTORS is None:
            GRPC_DESCRIPTORS = GRPCDescriptors(grpc_descriptor_paths())
        return GRPC_DESCRIPTORS


def _proto_to_json(msg):
    from google.protobuf import json_format
    d = json_format.MessageToDict(msg)
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False)


def _grpc_metadata_value(v):
    if isinstance(v, bytes):
        return base64.b64encode(v).decode("ascii")
    return str(v)


def _grpc_header_map(service, method, metadata):
    headers = HeaderMap()
    headers.setdefault(":method", []).append("POST")
    headers.setdefault(":scheme", []).append("http")
    headers.setdefault(":path", []).append("/%s/%s" % (service, method))
    headers.setdefault("Content-Type", []).append("application/grpc")
    headers.setdefault("Te", []).append("trailers")
    for k, v in metadata or ():
        ck = canonical_key(k)
        if ck in ("Content-Type", "Te"):
            headers[ck] = []
        headers.setdefault(ck, []).append(_grpc_metadata_value(v))
    return headers


_GRPC_RESERVED_HEADERS = {"content-type", "grpc-status", "grpc-message", "te", "content-length",
                          "user-agent", "grpc-encoding", "grpc-accept-encoding", "grpc-timeout"}


def handle_grpc(service, method, request_bytes, context):
    """Handle a single unary gRPC call; returns response bytes."""
    import grpc
    metadata = list(context.invocation_metadata() or ())
    headers = _grpc_header_map(service, method, metadata)
    candidates = [m for m in list(MOCKS) if m.grpc is not None and m.grpc == (service, method)]
    if not candidates:
        log.debug("no grpc mock matched", grpc_service=service, grpc_method=method)
        context.abort(grpc.StatusCode.UNIMPLEMENTED,
                      "unknown method %s for service %s" % (method, service))
    try:
        desc = get_grpc_descriptors()
    except GRPCDescriptorError as e:
        log.error("failed to load grpc descriptors", error=str(e))
        context.abort(grpc.StatusCode.INTERNAL, str(e))
    md = desc.method(service, method)
    if md is None:
        log.error("grpc method not found in descriptors", grpc_service=service, grpc_method=method)
        context.abort(grpc.StatusCode.UNIMPLEMENTED,
                      "unknown method %s for service %s" % (method, service))
    req_cls = desc.message_class(md.input_type)
    resp_cls = desc.message_class(md.output_type)
    try:
        req = req_cls.FromString(request_bytes or b"")
        payload = _proto_to_json(req)
    except Exception as e:
        log.error("failed to decode grpc request", grpc_service=service, grpc_method=method,
                  error=str(e))
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "failed to decode request: %s" % e)
    for mock in candidates:
        ctx = _http_ctx_zero()
        ctx.update(_MSG_CTX_ZERO)
        ctx["GRPCService"] = service
        ctx["GRPCMethod"] = method
        ctx["GRPCPayload"] = payload
        ctx["GRPCHeader"] = headers
        ctx["Values"] = mock.values
        if not _check_condition(mock, ctx):
            continue
        log.debug("mock matched", key=mock.key, grpc_service=service, grpc_method=method)
        return _run_grpc_actions(mock, ctx, context, resp_cls, service, method, payload)
    context.abort(grpc.StatusCode.UNIMPLEMENTED,
                  "no mock matched method %s for service %s" % (method, service))


def _run_grpc_actions(mock, ctx, context, resp_cls, service, method, req_payload):
    import grpc
    from google.protobuf import json_format
    response = None
    res_json = ""
    for act in mock.actions:
        kind = act[0]
        if kind == "reply_grpc":
            if response is not None:
                continue
            _, payload_tpl, hdrs = act
            try:
                rendered = render(payload_tpl, ctx)
                out_md = []
                for k, v in hdrs:
                    lk = k.strip().lower()
                    if lk in _GRPC_RESERVED_HEADERS or lk.startswith(":"):
                        continue
                    out_md.append((lk, render(v, ctx).strip()))
            except Exception as e:
                log.error("failed to render reply_grpc", key=mock.key, error=str(e))
                context.abort(grpc.StatusCode.INTERNAL, "failed to render reply_grpc: %s" % e)
            try:
                msg = resp_cls()
                if rendered.strip():
                    json_format.Parse(rendered, msg, ignore_unknown_fields=True)
                response = msg.SerializeToString()
                res_json = rendered
            except Exception as e:
                log.error("failed to encode grpc response", key=mock.key, error=str(e))
                context.abort(grpc.StatusCode.INTERNAL, "failed to encode response: %s" % e)
            if out_md:
                try:
                    context.send_initial_metadata(tuple(out_md))
                except Exception as e:
                    log.error("failed to send grpc metadata", key=mock.key, error=str(e))
        elif kind == "reply_http":
            continue
        else:
            run_message_actions(mock_with_actions(mock, [act]), ctx)
    if response is None:
        response = resp_cls().SerializeToString()
    log.info("grpc request", grpc_service=service, grpc_method=method, grpc_req=req_payload,
             grpc_res=res_json, key=mock.key)
    context.set_code(grpc.StatusCode.OK)
    context.set_details("OK")
    return response


class _ActionView:
    def __init__(self, mock, actions):
        self.key = mock.key
        self.actions = actions


def mock_with_actions(mock, actions):
    return _ActionView(mock, actions)


def _make_grpc_handler():
    import grpc

    class Handler(grpc.GenericRpcHandler):
        def service(self, hcd):
            path = hcd.method or ""
            parts = path.lstrip("/").split("/")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                return None
            service, method = parts
            streaming = (False, False)
            try:
                desc = GRPC_DESCRIPTORS
                if desc is None and grpc_descriptor_paths():
                    desc = get_grpc_descriptors()
                if desc is not None:
                    md = desc.method(service, method)
                    if md is not None:
                        streaming = (md.client_streaming, md.server_streaming)
            except Exception:
                pass

            def unary(req, context):
                return handle_grpc(service, method, req, context)

            if streaming == (False, False):
                return grpc.unary_unary_rpc_method_handler(unary)
            if streaming == (False, True):
                def unary_stream(req, context):
                    yield handle_grpc(service, method, req, context)
                return grpc.unary_stream_rpc_method_handler(unary_stream)

            def last(it):
                out = b""
                for r in it:
                    out = r
                return out

            if streaming == (True, False):
                return grpc.stream_unary_rpc_method_handler(
                    lambda it, context: handle_grpc(service, method, last(it), context))

            def stream_stream(it, context):
                yield handle_grpc(service, method, last(it), context)
            return grpc.stream_stream_rpc_method_handler(stream_stream)

    return Handler()


def start_grpc(mocks):
    """Start the gRPC server if enabled. Returns False on a fatal startup error."""
    global GRPC_SERVER, GRPC_DESCRIPTORS
    if not _env_bool("HM_GRPC_ENABLED", False):
        return True
    host = os.environ.get("HM_GRPC_HOST", "") or "0.0.0.0"
    try:
        port = int(os.environ.get("HM_GRPC_PORT", "") or "50051")
    except ValueError:
        log.fatal("invalid HM_GRPC_PORT")
        return False
    if mocks_need_grpc(mocks):
        try:
            GRPC_DESCRIPTORS = GRPCDescriptors(grpc_descriptor_paths())
        except GRPCDescriptorError as e:
            log.fatal("failed to load grpc descriptor sets", error=str(e))
            return False
        for m in mocks:
            if m.grpc is not None and GRPC_DESCRIPTORS.method(*m.grpc) is None:
                log.warn("grpc method not found in descriptor sets", key=m.key,
                         grpc_service=m.grpc[0], grpc_method=m.grpc[1])
    elif grpc_descriptor_paths():
        try:
            GRPC_DESCRIPTORS = GRPCDescriptors(grpc_descriptor_paths())
        except GRPCDescriptorError as e:
            log.error("failed to load grpc descriptor sets", error=str(e))
    try:
        import grpc
        from concurrent import futures
    except ImportError as e:
        log.fatal("grpc support is not available", error=str(e))
        return False
    try:
        srv = grpc.server(futures.ThreadPoolExecutor(max_workers=32),
                          options=[("grpc.so_reuseport", 0)])
        srv.add_generic_rpc_handlers((_make_grpc_handler(),))
        addr = "%s:%d" % ("[%s]" % host if ":" in host else host, port)
        bound = srv.add_insecure_port(addr)
        if not bound:
            raise OSError("failed to bind %s" % addr)
        srv.start()
    except Exception as e:
        log.fatal("failed to start grpc server", error=str(e))
        return False
    GRPC_SERVER = srv
    log.info("grpc server started", host=host, port=port)
    return True


# ---------------------------------------------------------------------------
# Dry-run evaluation
# ---------------------------------------------------------------------------

class EvaluateError(Exception):
    pass


def _ev_str(v, where):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        if where.endswith("payload") or where.endswith("body"):
            return json.dumps(v, separators=(",", ":"), ensure_ascii=False)
        raise EvaluateError("%s must be a string" % where)
    return yaml_str(v)


def _ev_obj(ctx, name):
    v = ctx.get(name)
    if v is None:
        return None
    if not isinstance(v, dict):
        raise EvaluateError("context.%s must be an object" % name)
    return v


def _ev_headers(v, where):
    headers = HeaderMap()
    if v is None:
        return headers
    if not isinstance(v, dict):
        raise EvaluateError("%s must be an object" % where)
    for k, val in v.items():
        vals = val if isinstance(val, list) else [val]
        for item in vals:
            headers.setdefault(canonical_key(str(k)), []).append(_ev_str(item, where))
    return headers


def evaluate_request(data):
    """Validate and dry-run evaluate a mock against a simulated context."""
    if not isinstance(data, dict):
        raise EvaluateError("request body must be a JSON object")
    raw = data.get("mock")
    if not isinstance(raw, dict):
        raise EvaluateError("mock is required and must be an object")
    key = raw.get("key")
    if not isinstance(key, str) or key.strip() == "":
        raise EvaluateError("mock.key is required")
    expect = raw.get("expect")
    if not isinstance(expect, dict):
        raise EvaluateError("mock.expect is required and must be an object")
    required = {
        "http": ("method", "path"),
        "kafka": ("topic",),
        "amqp": ("exchange", "routing_key"),
        "grpc": ("service", "method"),
    }
    declared = []
    for name, fields in required.items():
        spec = expect.get(name)
        if spec is None:
            continue
        if not isinstance(spec, dict):
            raise EvaluateError("mock.expect.%s must be an object" % name)
        if _is_zero(spec):
            continue
        for f in fields:
            if _is_zero(spec.get(f)):
                raise EvaluateError("mock.expect.%s.%s is required" % (name, f))
        declared.append(name)
    if not declared:
        raise EvaluateError("mock.expect must include at least one of http, kafka, amqp, grpc")
    ctx_in = data.get("context")
    if not isinstance(ctx_in, dict):
        raise EvaluateError("context is required and must be an object")
    http_c = _ev_obj(ctx_in, "http_context")
    kafka_c = _ev_obj(ctx_in, "kafka_context")
    amqp_c = _ev_obj(ctx_in, "amqp_context")
    grpc_c = _ev_obj(ctx_in, "grpc_context")
    present = {"http": http_c, "kafka": kafka_c, "amqp": amqp_c, "grpc": grpc_c}
    evaluable = [n for n in declared if present[n] is not None]
    if not evaluable:
        raise EvaluateError("context must include %s" % " or ".join(
            "%s_context" % n for n in declared))
    try:
        mock = Mock(dict(raw, kind="Behavior"), "api:evaluate")
    except LoadError as e:
        raise EvaluateError(str(e))
    except Exception as e:
        raise EvaluateError("invalid mock: %s" % e)

    # build the merged template context
    ctx = _http_ctx_zero()
    ctx.update(_MSG_CTX_ZERO)
    ctx["Values"] = mock.values
    http_params = {}
    http_query = ""
    if http_c is not None:
        path = _ev_str(http_c.get("path"), "context.http_context.path") or "/"
        query = _ev_str(http_c.get("query_string"), "context.http_context.query_string")
        if "?" in path:
            path, _, q2 = path.partition("?")
            if not query:
                query = q2
        query = query.lstrip("?")
        http_query = query
        raw_path = path + ("?" + query if query else "")
        ctx["HTTPHeader"] = _ev_headers(http_c.get("headers"), "context.http_context.headers")
        ctx["HTTPBody"] = _ev_str(http_c.get("body"), "context.http_context.body")
        ctx["HTTPPath"] = raw_path
        ctx["HTTPQueryString"] = query
        http_method = _ev_str(http_c.get("method"), "context.http_context.method").strip().upper()
        http_path = urllib.parse.unquote(path)
    if kafka_c is not None:
        ctx["KafkaTopic"] = _ev_str(kafka_c.get("topic"), "context.kafka_context.topic")
        ctx["KafkaPayload"] = _ev_str(kafka_c.get("payload"), "context.kafka_context.payload")
    if amqp_c is not None:
        ctx["AMQPExchange"] = _ev_str(amqp_c.get("exchange"), "context.amqp_context.exchange")
        ctx["AMQPRoutingKey"] = _ev_str(amqp_c.get("routing_key"), "context.amqp_context.routing_key")
        ctx["AMQPQueue"] = _ev_str(amqp_c.get("queue"), "context.amqp_context.queue")
        ctx["AMQPPayload"] = _ev_str(amqp_c.get("payload"), "context.amqp_context.payload")
    if grpc_c is not None:
        ctx["GRPCService"] = _ev_str(grpc_c.get("service"), "context.grpc_context.service").strip().lstrip(".")
        ctx["GRPCMethod"] = _ev_str(grpc_c.get("method"), "context.grpc_context.method").strip()
        ctx["GRPCPayload"] = _ev_str(grpc_c.get("payload"), "context.grpc_context.payload")
        ctx["GRPCHeader"] = _ev_headers(grpc_c.get("headers"), "context.grpc_context.headers")

    # channel matching
    passed = False
    for name in evaluable:
        if name == "http" and mock.http is not None:
            m_method, m_path, rx, names = mock.http
            if m_method == http_method:
                mt = rx.match(http_path)
                if mt:
                    http_params = dict(zip(names, mt.groups()))
                    ctx["HTTPContext"] = EchoContext(
                        m_path, http_params, urllib.parse.parse_qs(http_query, keep_blank_values=True))
                    ctx["HTTPPathParams"] = dict(http_params)
                    passed = True
        elif name == "kafka" and mock.kafka is not None:
            if mock.kafka == ctx["KafkaTopic"]:
                passed = True
        elif name == "amqp" and mock.amqp is not None:
            exch, rk, queue = mock.amqp
            c_exch, c_rk, c_q = ctx["AMQPExchange"], ctx["AMQPRoutingKey"], ctx["AMQPQueue"]
            if (exch == c_exch
                    and (rk == c_rk or _amqp_topic_match(rk, c_rk))
                    and (c_q == "" or c_q == queue)):
                passed = True
        elif name == "grpc" and mock.grpc is not None:
            if mock.grpc == (ctx["GRPCService"], ctx["GRPCMethod"]):
                passed = True
        if passed:
            break
    if not passed:
        return {"expect_passed": False, "actions_performed": []}

    rendered = ""
    cond_ok = True
    if mock.condition:
        try:
            rendered = render(mock.condition, ctx)
        except Exception as e:
            rendered = ""
            log.debug("condition render failed", key=mock.key, error=str(e))
            cond_ok = False
        else:
            cond_ok = rendered.strip() == "true"
    if not cond_ok:
        return {"expect_passed": True, "condition_passed": False,
                "condition_rendered": rendered, "actions_performed": []}

    performed = []
    for act in mock.actions:  # already sorted by order
        if act[0] == "reply_http":
            _, status, hdrs, body_tpl, binary, bin_name = act
            try:
                out_headers = {}
                content_type = None
                for k, v in hdrs:
                    ck = canonical_key(k)
                    if ck.lower() == "content-length":
                        continue
                    val = render(v, ctx)
                    if ck.lower() == "content-type":
                        content_type = val
                        ck = "Content-Type"
                    out_headers[ck] = val
                body = render(body_tpl, ctx) if binary is None else ""
            except Exception as e:
                raise EvaluateError("failed to render reply_http: %s" % e)
            if binary is not None:
                data = binary
                body = decode_bytes(binary)
                if bin_name:
                    out_headers.pop("Content-Disposition", None)
                    out_headers["Content-Disposition"] = 'inline; filename="%s"' % bin_name
            else:
                data = encode_str(body)
            if content_type is None:
                content_type = "application/octet-stream" if binary is not None else "application/json"
                out_headers["Content-Type"] = content_type
            out_headers["Content-Length"] = str(len(data))
            performed.append({"reply_http_action_performed": {
                "status_code": str(status),
                "content_type": content_type,
                "body": body,
                "headers": out_headers,
            }})
        elif act[0] == "publish_kafka":
            _, topic, payload_tpl = act
            try:
                payload = render(payload_tpl, ctx)
                topic = _render_name(topic, ctx)
            except Exception as e:
                raise EvaluateError("failed to render publish_kafka: %s" % e)
            performed.append({"publish_kafka_action_performed": {
                "topic": topic,
                "payload": payload,
            }})
        # every other action type is a dry-run no-op
    return {"expect_passed": True, "condition_passed": True,
            "condition_rendered": rendered, "actions_performed": performed}


def notify_brokers(mocks, wait=5.0, startup=False):
    deadline = time.time() + wait
    if KAFKA is not None:
        topics = frozenset(m.kafka for m in mocks if m.kafka)
        KAFKA.set_wanted(topics, 0)
    if AMQP is not None:
        specs = frozenset(m.amqp for m in mocks if m.amqp)
        AMQP.set_wanted(specs, 0)
    # Kafka topics are consumed from the moment they became wanted, so only
    # AMQP (whose queue bindings must exist before publishing) is awaited.
    for b in (AMQP,):
        if b is not None and wait > 0:
            b.set_wanted(b.wanted, max(0.0, deadline - time.time()), force_wait=True)


def _brokers_changed(mocks):
    if KAFKA is not None and frozenset(m.kafka for m in mocks if m.kafka) != KAFKA.wanted:
        return True
    if AMQP is not None and frozenset(m.amqp for m in mocks if m.amqp) != AMQP.wanted:
        return True
    return False


def start_brokers(mocks):
    global KAFKA, AMQP
    if _env_bool("HM_KAFKA_ENABLED", False):
        try:
            KAFKA = KafkaBridge()
        except ImportError:
            try:
                KAFKA = _KafkaPythonBridge()
            except Exception as e:
                log.error("failed to start kafka", error=str(e))
        except Exception as e:
            log.error("failed to start kafka", error=str(e))
    if _env_bool("HM_AMQP_ENABLED", False):
        try:
            AMQP = AMQPBridge()
        except Exception as e:
            log.error("failed to start amqp", error=str(e))
    if KAFKA is not None or AMQP is not None:
        notify_brokers(mocks, wait=6.0, startup=True)


def _env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "t", "true", "yes", "y", "on")


def _drain_stderr(timeout=0.5):
    q = _STDERR_Q
    if not q:
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            line = q.get_nowait()
        except Exception:
            break
        if not _write_until(2, (line + "\n").encode("utf-8", "replace"), deadline):
            break


def _install_signal_handlers():
    import signal

    def handler(signum, frame):
        _hard_exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, handler)
        except Exception:
            pass


def main():
    global MOCKS
    _install_signal_handlers()
    templates_dir = os.environ.get("HM_TEMPLATES_DIR", "./templates")
    host = os.environ.get("HM_HTTP_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("HM_HTTP_PORT", "9999"))
    except ValueError:
        log.fatal("invalid HM_HTTP_PORT")
        _hard_exit(1)
    global REGISTRY, TEMPLATES_ROOT
    TEMPLATES_ROOT = templates_dir
    hot_reload = _env_bool("HM_TEMPLATES_DIR_HOT_RELOAD", True)
    initial_sig = _fs_signature(templates_dir) if hot_reload else None
    fs_parsed = scan_fs(templates_dir)
    try:
        MOCKS, named, active = build_mocks(fs_parsed)
    except LoadError as e:
        log.fatal("failed to load mocks", error=str(e))
        _hard_exit(1)
    NAMED_TEMPLATES.clear()
    NAMED_TEMPLATES.update(named)
    REGISTRY = Registry(fs_parsed, make_store(templates_dir))
    REGISTRY.active = active
    for _ in range(20):
        if REGISTRY.load_persisted(quiet=_ > 0):
            break
        try:
            REGISTRY.store.get_templates()
            REGISTRY.store.get_sets()
            break  # store reachable and nothing to apply
        except Exception:
            time.sleep(0.1)
    try:
        reload_interval = parse_duration(os.environ.get("HM_TEMPLATES_RELOAD_INTERVAL", "") or "1s")
    except Exception:
        reload_interval = 1.0
    if not reload_interval or reload_interval <= 0:
        reload_interval = 1.0
    threading.Thread(target=REGISTRY.reload_loop, args=(reload_interval,), daemon=True).start()
    if hot_reload:
        threading.Thread(target=REGISTRY.watch_fs,
                         args=(templates_dir, min(reload_interval, 0.25), initial_sig),
                         daemon=True).start()
    global CORS_ENABLED
    CORS_ENABLED = _env_bool("HM_CORS_ENABLED", False)
    log.info("mocks loaded", count=len(MOCKS), templates_dir=templates_dir)
    start_brokers(MOCKS)
    if not start_grpc(MOCKS):
        _hard_exit(1)
    admin_enabled = _env_bool("HM_ADMIN_HTTP_ENABLED", True)
    admin_srv = None
    if admin_enabled:
        admin_host = os.environ.get("HM_ADMIN_HTTP_HOST", "0.0.0.0")
        try:
            admin_port = int(os.environ.get("HM_ADMIN_HTTP_PORT", "9998"))
        except ValueError:
            log.fatal("invalid HM_ADMIN_HTTP_PORT")
            _hard_exit(1)
    try:
        srv = Server((host, port), Handler)
    except OSError as e:
        log.fatal("failed to start http server", error=str(e))
        _hard_exit(1)
    if admin_enabled:
        try:
            admin_srv = Server((admin_host, admin_port), AdminHandler)
        except OSError as e:
            # the mock server keeps working even if the admin port is taken
            log.error("failed to start admin http server", error=str(e))
            admin_srv = None
        if admin_srv is not None:
            threading.Thread(target=admin_srv.serve_forever, daemon=True).start()
            log.info("admin http server started", host=admin_host, port=admin_port)
    log.info("http server started", host=host, port=port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _shutdown(srv, admin_srv)


def _hard_exit(code):
    """Exit immediately after flushing logs.  Library threads (gRPC executor,
    Kafka/AMQP clients) must never keep a failed process alive."""
    if GRPC_SERVER is not None:
        try:
            GRPC_SERVER.stop(0)
        except Exception:
            pass
    try:
        sys.stdout.flush()
    except Exception:
        pass
    got_out = _STDOUT_LOCK.acquire(timeout=0.2)
    try:
        _drain_stdout()
    finally:
        if got_out:
            _STDOUT_LOCK.release()
    got = _STDERR_LOCK.acquire(timeout=0.2)
    try:
        _drain_stderr()
    finally:
        if got:
            _STDERR_LOCK.release()
    try:
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code)


def _shutdown(srv, admin_srv=None):
    """Stop every server and exit promptly, even if library threads linger."""
    for s in (srv, admin_srv):
        if s is not None:
            try:
                s.server_close()
            except Exception:
                pass
    if GRPC_SERVER is not None:
        try:
            GRPC_SERVER.stop(0)
        except Exception:
            pass
    for b in (AMQP,):
        if b is not None:
            try:
                b._close_pub()
            except Exception:
                pass
    try:
        sys.stdout.flush()
    except Exception:
        pass
    got_out = _STDOUT_LOCK.acquire(timeout=0.2)
    try:
        _drain_stdout()
    finally:
        if got_out:
            _STDOUT_LOCK.release()
    got = _STDERR_LOCK.acquire(timeout=0.2)
    try:
        _drain_stderr()
    finally:
        if got:
            _STDERR_LOCK.release()
    try:
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "omctl":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import omctl
        sys.exit(omctl.main(sys.argv[2:]))
    main()
