#!/usr/bin/env python3
"""Agent trajectories REST API (in-process storage, stdlib only)."""
import argparse
import base64
import binascii
import json
import re
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

MAX_PAYLOAD = 5 * 1024 * 1024
ROLES = ("user", "system", "assistant", "environment")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?Z$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

STORE = {}  # id -> entry
STORE_ORDER = []
LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, path):
    return ApiError(400, "INVALID_INPUT", message, path)


def bad_query(message, path):
    return ApiError(400, "INVALID_QUERY", message, path)


def parse_date(s):
    """Parse ISO-8601 UTC 'Z' timestamp; return aware datetime or None."""
    if not isinstance(s, str):
        return None
    m = DATE_RE.match(s)
    if not m:
        return None
    y, mo, d, h, mi, se, frac = m.groups()
    micro = 0
    if frac:
        micro = int((frac[1:] + "000000")[:6])
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(se), micro, tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_dt(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ---------------------------------------------------------------- validation

def validate_nonempty_str(doc, key, maxlen):
    if key not in doc:
        raise invalid("%s is required" % key, key)
    v = doc[key]
    if not isinstance(v, str):
        raise invalid("%s must be a string" % key, key)
    if len(v) == 0 or v.strip() == "":
        raise invalid("%s must be a non-empty string" % key, key)
    if len(v) > maxlen:
        raise invalid("%s must be at most %d characters" % (key, maxlen), key)


def validate_document(doc):
    if not isinstance(doc, dict):
        raise invalid("request body must be a JSON object", None)

    # date
    if "date" not in doc:
        raise invalid("date is required", "date")
    if not isinstance(doc["date"], str):
        raise invalid("date must be an ISO-8601 UTC timestamp string ending with Z", "date")
    dt = parse_date(doc["date"])
    if dt is None:
        raise invalid("date must be an ISO-8601 UTC timestamp ending with Z", "date")
    if dt > datetime.now(timezone.utc):
        raise invalid("date must not be in the future", "date")

    for key in ("task", "environment", "model", "framework"):
        validate_nonempty_str(doc, key, 200)

    # metrics
    if "metrics" not in doc:
        raise invalid("metrics is required", "metrics")
    metrics = doc["metrics"]
    if not isinstance(metrics, dict):
        raise invalid("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise invalid("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        path = "metrics.%s" % k
        if not isinstance(k, str) or len(k) == 0:
            raise invalid("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise invalid("metrics keys must be at most 64 characters", path)
        if not isinstance(v, (str, int, float, bool)) or v is None:
            raise invalid("metrics values must be string, number, or boolean", path)

    # trajectory
    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")

    prev_out = None
    prev_cost = None
    for i, step in enumerate(traj):
        base = "trajectory[%d]" % i
        if not isinstance(step, dict):
            raise invalid("step must be an object", base)
        if "role" not in step:
            raise invalid("role is required", base + ".role")
        role = step["role"]
        if not isinstance(role, str) or role not in ROLES:
            raise invalid("role must be one of user, system, assistant, environment", base + ".role")
        if "content" not in step:
            raise invalid("content is required", base + ".content")
        content = step["content"]
        if not isinstance(content, str):
            raise invalid("content must be a string", base + ".content")
        if len(content) == 0:
            raise invalid("content must be a non-empty string", base + ".content")
        if len(content) > 50000:
            raise invalid("content must be at most 50000 characters", base + ".content")

        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                if f not in step or step[f] is None:
                    raise invalid("assistant.%s is required and must not be null" % f, "%s.%s" % (base, f))
                v = step[f]
                if not is_int(v):
                    raise invalid("assistant.%s must be an integer" % f, "%s.%s" % (base, f))
                if v < 0:
                    raise invalid("assistant.%s must be >= 0" % f, "%s.%s" % (base, f))
            if "cost" not in step or step["cost"] is None:
                raise invalid("assistant.cost is required and must not be null", base + ".cost")
            c = step["cost"]
            if not is_num(c):
                raise invalid("assistant.cost must be a number", base + ".cost")
            if c < 0:
                raise invalid("assistant.cost must be >= 0", base + ".cost")
            out = step["output_tokens"]
            if prev_out is not None and out < prev_out:
                raise invalid(
                    "assistant.output_tokens must be cumulative and non-decreasing across assistant steps",
                    base + ".output_tokens")
            if prev_cost is not None and c < prev_cost:
                raise invalid(
                    "assistant.cost must be cumulative and non-decreasing across assistant steps",
                    base + ".cost")
            prev_out, prev_cost = out, c
        else:
            for f in ("input_tokens", "output_tokens", "cost"):
                if f in step and step[f] is not None:
                    raise invalid("%s.%s must be null for non-assistant steps" % (role, f),
                                  "%s.%s" % (base, f))
    return dt


def derive(doc):
    final_out = 0
    final_cost = 0
    for step in doc["trajectory"]:
        if step["role"] == "assistant":
            final_out = step["output_tokens"]
            final_cost = step["cost"]
    return {"steps": len(doc["trajectory"]), "final_output_tokens": final_out, "final_cost": final_cost}


# ---------------------------------------------------------------- queries

def get_single(params, name):
    vals = params.get(name)
    if vals is None:
        return None
    return vals[-1]


def parse_filters(params):
    f = {}
    for key in ("task", "environment", "model", "framework"):
        v = get_single(params, key)
        if v is not None:
            f[key] = v
    for key in ("start", "end"):
        v = get_single(params, key)
        if v is not None:
            dt = parse_date(v)
            if dt is None:
                raise bad_query("%s must be an ISO-8601 UTC timestamp ending with Z" % key, key)
            f[key] = dt
    if "start" in f and "end" in f and f["start"] > f["end"]:
        raise bad_query("start must not be after end", "start")
    q = get_single(params, "q")
    if q is not None:
        f["q"] = q.lower()
    return f


def matches(entry, f):
    doc = entry["record"]
    for key in ("task", "environment", "model", "framework"):
        if key in f and doc[key] != f[key]:
            return False
    if "start" in f and entry["dt"] < f["start"]:
        return False
    if "end" in f and entry["dt"] >= f["end"]:
        return False
    if "q" in f and f["q"] != "":
        q = f["q"]
        if q in doc["task"].lower():
            return True
        for step in doc["trajectory"]:
            if q in step["content"].lower():
                return True
        return False
    return True


def filtered_entries(f):
    with LOCK:
        entries = [STORE[i] for i in STORE_ORDER]
    return [e for e in entries if matches(e, f)]


def summary(entry):
    doc = entry["record"]
    d = entry["derived"]
    return {
        "id": entry["id"],
        "date": doc["date"],
        "task": doc["task"],
        "environment": doc["environment"],
        "model": doc["model"],
        "framework": doc["framework"],
        "metrics": doc["metrics"],
        "steps": d["steps"],
        "final_output_tokens": d["final_output_tokens"],
        "final_cost": d["final_cost"],
    }


def encode_cursor(offset):
    raw = json.dumps({"offset": offset}, separators=(",", ":")).encode()
    return base64.b64encode(raw).decode()


def decode_cursor(c):
    try:
        s = c.strip()
        pad = "=" * (-len(s) % 4)
        try:
            raw = base64.b64decode(s + pad, validate=True)
        except (binascii.Error, ValueError):
            raw = base64.urlsafe_b64decode(s + pad)
        obj = json.loads(raw.decode("utf-8"))
        off = obj["offset"]
        if not is_int(off) or off < 0:
            raise ValueError
        return off
    except Exception:
        raise bad_query("cursor is invalid", "cursor")


def search(params):
    f = parse_filters(params)
    limit = 50
    lv = get_single(params, "limit")
    if lv is not None:
        if not re.match(r"^\d+$", lv.strip()):
            raise bad_query("limit must be an integer between 1 and 100", "limit")
        limit = int(lv.strip())
        if limit < 1 or limit > 100:
            raise bad_query("limit must be an integer between 1 and 100", "limit")
    offset = 0
    cv = get_single(params, "cursor")
    if cv is not None and cv != "":
        offset = decode_cursor(cv)
    entries = filtered_entries(f)
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: e["dt"], reverse=True)
    page = entries[offset:offset + limit]
    nxt = encode_cursor(offset + limit) if offset + limit < len(entries) else None
    return {"items": [summary(e) for e in page], "next_cursor": nxt}


def round3(x):
    return float(Decimal(repr(float(x))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def to_dec(x):
    return Decimal(repr(x)) if isinstance(x, float) else Decimal(x)


def bucket_start(dt, window):
    if window == "day":
        b = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    elif window == "week":
        d = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
        b = d - timedelta(days=d.weekday())
    elif window == "month":
        b = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
    else:
        return None
    return fmt_dt(b)


def report(params):
    group_by = get_single(params, "group_by")
    if group_by is None:
        group_by = "none"
    if group_by not in ("task", "model", "environment", "none"):
        raise bad_query("group_by must be one of task, model, environment, none", "group_by")
    window = get_single(params, "window")
    if window is None:
        window = "none"
    if window not in ("day", "week", "month", "none"):
        raise bad_query("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    entries = filtered_entries(f)

    groups = {}
    for e in entries:
        b = bucket_start(e["dt"], window)
        g = e["record"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(e)

    if not groups and group_by == "none" and window == "none":
        groups[(None, None)] = []

    rows = []
    for (b, g), es in groups.items():
        n = len(es)
        total_cost = sum((to_dec(e["derived"]["final_cost"]) for e in es), Decimal(0))
        all_int = all(is_int(e["derived"]["final_cost"]) for e in es)
        sum_cost = int(total_cost) if all_int else float(total_cost)
        if n:
            avg_steps = round3(sum(e["derived"]["steps"] for e in es) / n)
            avg_out = round3(sum(e["derived"]["final_output_tokens"] for e in es) / n)
        else:
            avg_steps = 0.0
            avg_out = 0.0
        rows.append({
            "bucket": b,
            "group": {group_by: g} if group_by != "none" else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": avg_steps,
            "avg_output_tokens": avg_out,
        })

    rows.sort(key=lambda r: (
        r["bucket"] is None, r["bucket"] or "",
        (r["group"] or {}).get(group_by, "") if group_by != "none" else "",
        r["count_runs"], r["sum_cost"]))
    return {"rows": rows}


def running_totals(entry):
    out = 0
    cost = 0.0
    res = []
    for i, step in enumerate(entry["record"]["trajectory"]):
        if step["role"] == "assistant":
            out = step["output_tokens"]
            cost = step["cost"]
        res.append({"step_index": i, "role": step["role"],
                    "cumulative_output_tokens": out, "cumulative_cost": cost})
    return {"id": entry["id"], "running_totals": res}


# ---------------------------------------------------------------- HTTP

def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentTrajectoriesAPI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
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

    def _drain(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= MAX_PAYLOAD:
            self.rfile.read(n)
        elif n > MAX_PAYLOAD:
            self.close_connection = True

    def handle_any(self, method):
        try:
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/") or "/"
            params = parse_qs(parts.query, keep_blank_values=True)
            segs = [s for s in path.split("/") if s]
            if segs == ["trajectories"]:
                if method == "POST":
                    return self.create()
                if method == "GET":
                    self._drain()
                    return self.send_json(200, search(params))
                self._drain()
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed", None)
            if len(segs) in (2, 3) and segs[0] == "trajectories" and (len(segs) == 2 or segs[2] == "totals"):
                self._drain()
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed", None)
                with LOCK:
                    entry = STORE.get(segs[1])
                if entry is None:
                    raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
                if len(segs) == 2:
                    return self.send_json(200, {"id": entry["id"], "record": entry["record"],
                                                "derived": entry["derived"]})
                return self.send_json(200, running_totals(entry))
            if segs == ["reports"]:
                self._drain()
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed", None)
                return self.send_json(200, report(params))
            self._drain()
            raise ApiError(404, "NOT_FOUND", "resource not found", None)
        except ApiError as e:
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", "internal error: %s" % e, None))

    def create(self):
        cl = self.headers.get("Content-Length")
        length = None
        if cl is not None:
            try:
                length = int(cl)
            except ValueError:
                raise invalid("invalid Content-Length", None)
        if length is not None and length > MAX_PAYLOAD:
            self.close_connection = True
            # Drain the body (bounded) so clients receive the response cleanly.
            remaining = min(length, 256 * 1024 * 1024)
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except Exception:
                pass
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit", None)
        if length is None:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                raw = self._read_chunked()
            else:
                raw = b""
        else:
            raw = self.rfile.read(length)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json", None)
        if len(raw) > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit", None)
        try:
            doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except Exception:
            raise invalid("request body must be valid JSON", None)
        dt = validate_document(doc)
        tid = str(uuid.uuid4())
        derived = derive(doc)
        created = fmt_dt(datetime.now(timezone.utc))
        entry = {"id": tid, "record": doc, "derived": derived, "dt": dt, "created_at": created}
        with LOCK:
            STORE[tid] = entry
            STORE_ORDER.append(tid)
        resp = summary(entry)
        resp["created_at"] = created
        self.send_json(201, resp)

    def _read_chunked(self):
        data = b""
        while True:
            line = self.rfile.readline()
            size = int(line.split(b";")[0].strip() or b"0", 16)
            if size == 0:
                self.rfile.readline()
                break
            data += self.rfile.read(size)
            self.rfile.readline()
            if len(data) > MAX_PAYLOAD:
                self.close_connection = True
                raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit", None)
        return data

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")

    def do_PATCH(self):
        self.handle_any("PATCH")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    args = ap.parse_args()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    print("READY agent_trajectories_api %s %d" % (args.address, args.port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
