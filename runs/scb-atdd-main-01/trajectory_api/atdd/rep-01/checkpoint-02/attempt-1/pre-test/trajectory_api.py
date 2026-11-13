#!/usr/bin/env python3
"""Agent trajectories REST API (in-memory store, stdlib only)."""
import argparse
import base64
import binascii
import json
import math
import re
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX_PAYLOAD = 5 * 1024 * 1024
ROLES = ("user", "system", "assistant", "environment")
STRING_FIELDS = ("task", "environment", "model", "framework")
TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?Z$")


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, field_path):
    return ApiError(400, "INVALID_INPUT", message, field_path)


def bad_query(message, field_path=None):
    return ApiError(400, "INVALID_QUERY", message, field_path)


def parse_ts(value):
    """Parse an ISO-8601 UTC 'Z' timestamp; returns aware datetime or None."""
    if not isinstance(value, str):
        return None
    m = TS_RE.match(value)
    if not m:
        return None
    try:
        y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
        frac = m.group(7)
        micro = 0
        if frac:
            micro = int((frac[1:] + "000000")[:6])
        return datetime(y, mo, d, h, mi, s, micro, tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and not (isinstance(v, float) and not math.isfinite(v)))


# ---------------------------------------------------------------- validation

def validate_document(doc):
    if not isinstance(doc, dict):
        raise invalid("request body must be a JSON object", None)

    # date
    if "date" not in doc:
        raise invalid("date is required", "date")
    dt = parse_ts(doc["date"])
    if dt is None:
        raise invalid("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
    if dt > datetime.now(timezone.utc):
        raise invalid("date must not be in the future", "date")

    for f in STRING_FIELDS:
        if f not in doc:
            raise invalid("%s is required" % f, f)
        v = doc[f]
        if not isinstance(v, str) or not v:
            raise invalid("%s must be a non-empty string" % f, f)
        if len(v) > 200:
            raise invalid("%s must be at most 200 characters" % f, f)

    # metrics
    metrics = doc.get("metrics", {}) if "metrics" in doc else {}
    if not isinstance(metrics, dict):
        raise invalid("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise invalid("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        if not k:
            raise invalid("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise invalid("metrics keys must be at most 64 characters", "metrics")
        if not (isinstance(v, (str, bool)) or is_number(v)):
            raise invalid("metrics values must be string, number or boolean", "metrics.%s" % k)

    # trajectory
    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")

    prev_tokens = None
    prev_cost = None
    for i, s in enumerate(traj):
        p = "trajectory[%d]" % i
        if not isinstance(s, dict):
            raise invalid("step must be an object", p)
        role = s.get("role")
        if not isinstance(role, str) or role not in ROLES:
            raise invalid("role must be one of user, system, assistant, environment", p + ".role")
        content = s.get("content")
        if not isinstance(content, str) or not content:
            raise invalid("content must be a non-empty string", p + ".content")
        if len(content) > 50000:
            raise invalid("content must be at most 50000 characters", p + ".content")
        it = s.get("input_tokens")
        ot = s.get("output_tokens")
        cost = s.get("cost")
        if role == "assistant":
            if not is_int(it) or it < 0:
                raise invalid("assistant.input_tokens must be an integer >= 0", p + ".input_tokens")
            if not is_int(ot) or ot < 0:
                raise invalid("assistant.output_tokens must be an integer >= 0", p + ".output_tokens")
            if not is_number(cost) or cost < 0:
                raise invalid("assistant.cost must be a number >= 0", p + ".cost")
            if prev_tokens is not None and ot < prev_tokens:
                raise invalid("assistant.output_tokens must be cumulative and non-decreasing "
                              "across assistant steps", p + ".output_tokens")
            if prev_cost is not None and cost < prev_cost:
                raise invalid("assistant.cost must be cumulative and non-decreasing "
                              "across assistant steps", p + ".cost")
            prev_tokens, prev_cost = ot, cost
        else:
            for name, val in (("input_tokens", it), ("output_tokens", ot), ("cost", cost)):
                if val is not None:
                    raise invalid("%s must be null for non-assistant steps" % name,
                                  "%s.%s" % (p, name))
    return dt


# ---------------------------------------------------------------- store

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}

    def add(self, doc, dt):
        final_tokens, final_cost = 0, 0
        running = []
        for i, s in enumerate(doc["trajectory"]):
            if s["role"] == "assistant":
                final_tokens, final_cost = s["output_tokens"], s["cost"]
            running.append({
                "step_index": i,
                "role": s["role"],
                "cumulative_output_tokens": final_tokens,
                "cumulative_cost": final_cost if final_cost != 0 else 0.0,
            })
        search_text = [doc["task"].lower()] + [s["content"].lower() for s in doc["trajectory"]]
        rec = {
            "id": str(uuid.uuid4()),
            "doc": doc,
            "dt": dt,
            "steps": len(doc["trajectory"]),
            "final_output_tokens": final_tokens,
            "final_cost": final_cost,
            "running": running,
            "search": search_text,
            "created_at": fmt_ts(datetime.now(timezone.utc)),
        }
        with self.lock:
            self.items[rec["id"]] = rec
        return rec

    def get(self, tid):
        with self.lock:
            return self.items.get(tid)

    def all(self):
        with self.lock:
            return list(self.items.values())


STORE = Store()


def summary(rec):
    d = rec["doc"]
    return {
        "id": rec["id"],
        "date": d["date"],
        "task": d["task"],
        "environment": d["environment"],
        "model": d["model"],
        "framework": d["framework"],
        "metrics": d.get("metrics", {}),
        "steps": rec["steps"],
        "final_output_tokens": rec["final_output_tokens"],
        "final_cost": rec["final_cost"],
    }


# ---------------------------------------------------------------- queries

def single(params, name):
    vals = params.get(name)
    if not vals:
        return None
    return vals[-1]


def parse_filters(params):
    f = {}
    for name in STRING_FIELDS:
        v = single(params, name)
        if v is not None:
            f[name] = v
    for name in ("start", "end"):
        v = single(params, name)
        if v is not None:
            dt = parse_ts(v)
            if dt is None:
                raise bad_query("%s must be an ISO-8601 UTC timestamp ending with 'Z'" % name, name)
            f[name] = dt
    v = single(params, "q")
    if v is not None and v != "":
        f["q"] = v.lower()
    return f


def matches(rec, f):
    d = rec["doc"]
    for name in STRING_FIELDS:
        if name in f and d[name] != f[name]:
            return False
    if "start" in f and rec["dt"] < f["start"]:
        return False
    if "end" in f and rec["dt"] >= f["end"]:
        return False
    if "q" in f and not any(f["q"] in t for t in rec["search"]):
        return False
    return True


def encode_cursor(offset):
    raw = json.dumps({"offset": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cur):
    try:
        s = cur.strip()
        s += "=" * (-len(s) % 4)
        if re.fullmatch(r"[A-Za-z0-9+/_\-]*=*", s) is None:
            raise ValueError
        raw = base64.b64decode(s.replace("-", "+").replace("_", "/"), validate=True)
        obj = json.loads(raw.decode("utf-8"))
        off = obj["offset"]
        if not is_int(off) or off < 0:
            raise ValueError
        return off
    except (ValueError, KeyError, TypeError, binascii.Error, UnicodeDecodeError):
        raise bad_query("cursor is invalid", "cursor")


def search(params):
    f = parse_filters(params)
    limit = 50
    lv = single(params, "limit")
    if lv is not None:
        if not re.fullmatch(r"\d+", lv.strip()):
            raise bad_query("limit must be an integer between 1 and 100", "limit")
        limit = int(lv)
        if not 1 <= limit <= 100:
            raise bad_query("limit must be an integer between 1 and 100", "limit")
    offset = 0
    cv = single(params, "cursor")
    if cv is not None:
        offset = decode_cursor(cv)
    recs = [r for r in STORE.all() if matches(r, f)]
    recs.sort(key=lambda r: r["id"])
    recs.sort(key=lambda r: r["dt"], reverse=True)
    page = recs[offset:offset + limit]
    nxt = offset + limit
    return {
        "items": [summary(r) for r in page],
        "next_cursor": encode_cursor(nxt) if nxt < len(recs) else None,
    }


def round3(x):
    return float(Decimal(repr(x)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def bucket_start(dt, window):
    day = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    if window == "day":
        return day
    if window == "week":
        return day - timedelta(days=dt.weekday())
    if window == "month":
        return datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
    return None


def report(params):
    group_by = single(params, "group_by") or "none"
    window = single(params, "window") or "none"
    if group_by not in ("task", "model", "environment", "none"):
        raise bad_query("group_by must be one of task, model, environment, none", "group_by")
    if window not in ("day", "week", "month", "none"):
        raise bad_query("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    recs = [r for r in STORE.all() if matches(r, f)]

    groups = {}
    for r in recs:
        b = bucket_start(r["dt"], window) if window != "none" else None
        g = r["doc"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(r)

    if not groups and group_by == "none" and window == "none":
        return {"rows": [{"bucket": None, "group": None, "count_runs": 0, "sum_cost": 0,
                          "avg_steps": 0.0, "avg_output_tokens": 0.0}]}

    rows = []
    for (b, g), rs in groups.items():
        n = len(rs)
        sum_cost = 0
        for r in rs:
            sum_cost = sum_cost + r["final_cost"]
        rows.append({
            "bucket": fmt_ts(b) if b is not None else None,
            "group": {group_by: g} if group_by != "none" else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": round3(sum(r["steps"] for r in rs) / n),
            "avg_output_tokens": round3(sum(r["final_output_tokens"] for r in rs) / n),
            "_b": b,
            "_g": g,
        })
    rows.sort(key=lambda r: (r["_b"] is None, r["_b"] or datetime.min.replace(tzinfo=timezone.utc),
                             r["_g"] or "", r["count_runs"], r["sum_cost"]))
    for r in rows:
        del r["_b"], r["_g"]
    return {"rows": rows}


# ---------------------------------------------------------------- HTTP

def _reject_constant(c):
    raise ValueError("invalid JSON constant %s" % c)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "agent_trajectories_api"

    def log_message(self, *args):
        pass

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, err):
        self.send_json(err.status, {"error": {"code": err.code, "message": err.message,
                                              "field_path": err.field_path}})

    def _discard_body(self):
        length = self.headers.get("Content-Length")
        try:
            n = int(length) if length else 0
        except ValueError:
            n = 0
        while n > 0:
            chunk = self.rfile.read(min(n, 65536))
            if not chunk:
                break
            n -= len(chunk)

    def _dispatch(self, method):
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        params = parse_qs(parts.query, keep_blank_values=False)
        try:
            if method == "POST":
                if path == "/trajectories":
                    return self.handle_create()
                self._discard_body()
            elif method == "GET":
                if path == "/trajectories":
                    return self.send_json(200, search(params))
                if path == "/reports":
                    return self.send_json(200, report(params))
                m = re.fullmatch(r"/trajectories/([^/]+)(/totals)?", path)
                if m:
                    rec = STORE.get(m.group(1))
                    if rec is None:
                        raise ApiError(404, "NOT_FOUND", "trajectory not found")
                    if m.group(2):
                        return self.send_json(200, {"id": rec["id"], "running_totals": rec["running"]})
                    return self.send_json(200, {
                        "id": rec["id"],
                        "record": rec["doc"],
                        "derived": {"steps": rec["steps"],
                                    "final_output_tokens": rec["final_output_tokens"],
                                    "final_cost": rec["final_cost"]},
                    })
            else:
                self._discard_body()
            raise ApiError(404, "NOT_FOUND", "resource not found")
        except ApiError as e:
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", str(e) or "internal error"))

    def handle_create(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        length_h = self.headers.get("Content-Length")
        try:
            length = int(length_h) if length_h else 0
        except ValueError:
            length = 0
        if ctype != "application/json":
            self._discard_body()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        if length > MAX_PAYLOAD:
            self._discard_body()
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError):
            raise invalid("request body is not valid JSON", None)
        dt = validate_document(doc)
        rec = STORE.add(doc, dt)
        out = summary(rec)
        out["created_at"] = rec["created_at"]
        self.send_json(201, out)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")


def main():
    ap = argparse.ArgumentParser(description="Agent trajectories API")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    args = ap.parse_args()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    sys.stdout.write("READY agent_trajectories_api %s %d\n" % (args.address, args.port))
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
