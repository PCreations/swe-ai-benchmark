#!/usr/bin/env python3
"""Agent trajectories REST API (in-process storage, stdlib only)."""

import argparse
import base64
import binascii
import copy
import json
import math
import re
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX_PAYLOAD = 5 * 1024 * 1024
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
ROLES = ("user", "system", "assistant", "environment")
STRING_FIELDS = ("task", "environment", "model", "framework")
GROUP_BYS = ("task", "model", "environment", "none")
WINDOWS = ("day", "week", "month", "none")
TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?Z$")


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, field_path=None):
    return ApiError(400, "INVALID_INPUT", message, field_path)


def bad_query(message, field_path=None):
    return ApiError(400, "INVALID_QUERY", message, field_path)


# ---------------------------------------------------------------- helpers

def parse_ts(value):
    """Parse an ISO-8601 UTC 'Z' timestamp; return aware datetime or None."""
    if not isinstance(value, str):
        return None
    m = TS_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s, frac = m.groups()
    micro = int((frac or "0")[:6].ljust(6, "0"))
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), micro,
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, float) and math.isfinite(v)


def round3(x):
    return float(Decimal(repr(float(x))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


# ------------------------------------------------------------- validation

def validation_failed(message, field_path=None):
    return ApiError(422, "VALIDATION_FAILED", message, field_path)


STATUSES = ("in_progress", "finalized")
ASSISTANT_BEFORE_END = "at least one assistant step must appear before the end of the trajectory"


def validate_metrics(metrics, err):
    if not isinstance(metrics, dict):
        raise err("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise err("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        path = f"metrics.{k}"
        if not k:
            raise err("metrics keys must be non-empty strings", path)
        if len(k) > 64:
            raise err("metrics keys must be at most 64 characters", path)
        if not (isinstance(v, (str, bool)) or is_number(v)):
            raise err("metrics values must be string, number or boolean", path)


def last_totals(steps):
    """Return (output_tokens, cost) of the last assistant step, or (None, None)."""
    prev_out = prev_cost = None
    for st in steps:
        if st["role"] == "assistant":
            prev_out, prev_cost = st["output_tokens"], st["cost"]
    return prev_out, prev_cost


def validate_steps(steps, prefix, err, prev_out=None, prev_cost=None):
    for i, step in enumerate(steps):
        base = f"{prefix}[{i}]"
        if not isinstance(step, dict):
            raise err("step must be an object", base)
        role = step.get("role")
        if not isinstance(role, str) or role not in ROLES:
            raise err("role must be one of user, system, assistant, environment",
                      f"{base}.role")
        content = step.get("content")
        if not isinstance(content, str) or not content:
            raise err("content must be a non-empty string", f"{base}.content")
        if len(content) > 50000:
            raise err("content must be at most 50000 characters", f"{base}.content")
        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                v = step.get(f)
                if not is_int(v) or v < 0:
                    raise err(f"assistant.{f} must be an integer >= 0", f"{base}.{f}")
            c = step.get("cost")
            if not is_number(c) or c < 0:
                raise err("assistant.cost must be a number >= 0", f"{base}.cost")
            out = step["output_tokens"]
            if prev_out is not None and out < prev_out:
                raise err("assistant.output_tokens must be cumulative and non-decreasing "
                          "across assistant steps", f"{base}.output_tokens")
            if prev_cost is not None and c < prev_cost:
                raise err("assistant.cost must be cumulative and non-decreasing "
                          "across assistant steps", f"{base}.cost")
            prev_out, prev_cost = out, c
        else:
            for f in ("input_tokens", "output_tokens", "cost"):
                if step.get(f, None) is not None:
                    raise err(f"{f} must be null for non-assistant steps", f"{base}.{f}")


def assistant_before_end(traj):
    # Violated when the trajectory's only assistant step is its final step and
    # no user turn precedes it (e.g. [assistant], [system, assistant],
    # [environment, assistant]). [user, assistant], [assistant, environment]
    # and [assistant, assistant] are all valid.
    idx = [i for i, st in enumerate(traj) if st["role"] == "assistant"]
    if not idx:
        return True
    if idx != [len(traj) - 1]:
        return True
    return any(st["role"] == "user" for st in traj[:-1])


def validate_document(doc):
    if not isinstance(doc, dict):
        raise invalid("request body must be a JSON object", None)

    if "date" not in doc:
        raise invalid("date is required", "date")
    dt = parse_ts(doc["date"])
    if dt is None:
        raise invalid("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
    if dt > datetime.now(timezone.utc):
        raise invalid("date must not be in the future", "date")

    for f in STRING_FIELDS:
        if f not in doc:
            raise invalid(f"{f} is required", f)
        v = doc[f]
        if not isinstance(v, str) or not v:
            raise invalid(f"{f} must be a non-empty string", f)
        if len(v) > 200:
            raise invalid(f"{f} must be at most 200 characters", f)

    status = doc.get("status", "finalized")
    if not isinstance(status, str) or status not in STATUSES:
        raise invalid("status must be one of in_progress, finalized", "status")

    if "metrics" not in doc:
        raise invalid("metrics is required", "metrics")
    validate_metrics(doc["metrics"], invalid)

    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")
    validate_steps(traj, "trajectory", invalid)
    if status == "finalized" and not assistant_before_end(traj):
        raise invalid(ASSISTANT_BEFORE_END, "trajectory")
    return dt, status


def derive(doc):
    final_out, final_cost = 0, 0
    for step in doc["trajectory"]:
        if step["role"] == "assistant":
            final_out, final_cost = step["output_tokens"], step["cost"]
    return {"steps": len(doc["trajectory"]), "final_output_tokens": final_out,
            "final_cost": final_cost}


# ------------------------------------------------------------------ store

ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None,
                "branch": None}

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}

    @staticmethod
    def new_record(doc, dt, status, lineage=None):
        return {"id": str(uuid.uuid4()), "doc": doc, "dt": dt, "derived": derive(doc),
                "status": status, "rev": 1,
                "created_at": fmt_ts(datetime.now(timezone.utc)),
                "lineage": dict(lineage or ROOT_LINEAGE)}

    def add(self, doc, dt, status):
        rec = self.new_record(doc, dt, status)
        with self.lock:
            self.items[rec["id"]] = rec
        return rec

    def get(self, rid):
        with self.lock:
            return self.items.get(rid)

    def all(self):
        with self.lock:
            return list(self.items.values())


STORE = Store()


def summary(rec):
    d = rec["doc"]
    out = {"id": rec["id"], "date": d["date"]}
    for f in STRING_FIELDS:
        out[f] = d[f]
    out["metrics"] = d["metrics"]
    out.update(rec["derived"])
    out["status"] = rec["status"]
    out["rev"] = rec["rev"]
    out["lineage"] = dict(rec["lineage"])
    return out


# ------------------------------------------------------------------- fork

FORK_INVALID_POINT = "up_to_step must be within [0, parent.steps-1]"


def build_fork(parent, body):
    """Validate a fork request against `parent`; return (doc, dt, status, lineage)."""
    err = validation_failed
    if not isinstance(body, dict):
        raise err("request body must be a JSON object", None)
    pdoc = parent["doc"]
    ptraj = pdoc["trajectory"]

    if "up_to_step" not in body:
        raise err("up_to_step is required", "up_to_step")
    k = body["up_to_step"]
    if not is_int(k):
        raise err("up_to_step must be an integer", "up_to_step")
    if not 0 <= k < len(ptraj):
        raise ApiError(422, "INVALID_FORK_POINT", FORK_INVALID_POINT, "up_to_step")

    status = body.get("status", "in_progress")
    if not isinstance(status, str) or status not in STATUSES:
        raise err("status must be one of in_progress, finalized", "status")

    if "date" in body and body["date"] is not None:
        dt = parse_ts(body["date"])
        if dt is None:
            raise err("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
        if dt > datetime.now(timezone.utc):
            raise err("date must not be in the future", "date")
        date = body["date"]
    else:
        dt = datetime.now(timezone.utc).replace(microsecond=0)
        date = fmt_ts(dt)

    fields = {}
    for f in STRING_FIELDS:
        if f in body:
            v = body[f]
            if not isinstance(v, str) or not v:
                raise err(f"{f} must be a non-empty string", f)
            if len(v) > 200:
                raise err(f"{f} must be at most 200 characters", f)
            fields[f] = v
        else:
            fields[f] = pdoc[f]

    metrics = body.get("metrics", {})
    validate_metrics(metrics, err)

    branch = body.get("branch")
    if branch is not None:
        if not isinstance(branch, str):
            raise err("branch must be a string", "branch")
        branch = branch.strip()
        if len(branch) > 64:
            raise err("branch must be at most 64 characters", "branch")
        if not branch:
            branch = None

    append = body.get("append")
    if append is None:
        append = []
    if not isinstance(append, list):
        raise err("append must be an array", "append")
    if len(append) > 100:
        raise err("append must contain at most 100 steps", "append")
    if status == "finalized" and append:
        raise err("status finalized is only allowed when append is empty; "
                  "use the finalize endpoint", "status")

    prefix = copy.deepcopy(ptraj[:k + 1])
    prev_out, prev_cost = last_totals(prefix)
    validate_steps(append, "append", err, prev_out, prev_cost)
    traj = prefix + copy.deepcopy(append)
    if status == "finalized" and not assistant_before_end(traj):
        raise err(ASSISTANT_BEFORE_END, "trajectory")

    doc = {"date": date}
    doc.update(fields)
    doc["metrics"] = copy.deepcopy(metrics)
    doc["trajectory"] = traj
    lineage = {"parent_id": parent["id"], "parent_rev": parent["rev"],
               "forked_from_step": k, "branch": branch}
    return doc, dt, status, lineage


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
                raise bad_query(f"{name} must be an ISO-8601 UTC timestamp ending with 'Z'", name)
            f[name] = dt
    q = single(params, "q")
    if q is not None:
        f["q"] = q.lower()
    st = single(params, "status")
    if st is not None:
        if st not in STATUSES:
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = st
    pid = single(params, "parent_id")
    if pid is not None:
        if not UUID_RE.match(pid):
            raise bad_query("parent_id must be a UUID", "parent_id")
        f["parent_id"] = pid.lower()
    hp = single(params, "has_parent")
    if hp is not None:
        if hp.strip().lower() not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = hp.strip().lower() == "true"
    return f


def matches(rec, f):
    d = rec["doc"]
    for name in STRING_FIELDS:
        if name in f and d[name] != f[name]:
            return False
    if "status" in f and rec["status"] != f["status"]:
        return False
    parent = rec["lineage"]["parent_id"]
    if "parent_id" in f and parent != f["parent_id"]:
        return False
    if "has_parent" in f and (parent is not None) != f["has_parent"]:
        return False
    if "start" in f and rec["dt"] < f["start"]:
        return False
    if "end" in f and rec["dt"] >= f["end"]:
        return False
    if "q" in f:
        q = f["q"]
        if q not in d["task"].lower() and not any(
                q in s["content"].lower() for s in d["trajectory"]):
            return False
    return True


def filtered(f):
    recs = [r for r in STORE.all() if matches(r, f)]
    recs.sort(key=lambda r: r["id"])
    recs.sort(key=lambda r: r["dt"], reverse=True)
    return recs


def parse_limit(params):
    v = single(params, "limit")
    if v is None:
        return 50
    try:
        n = int(v.strip())
    except ValueError:
        raise bad_query("limit must be an integer between 1 and 100", "limit")
    if n < 1 or n > 100:
        raise bad_query("limit must be an integer between 1 and 100", "limit")
    return n


def encode_cursor(offset):
    return base64.b64encode(json.dumps({"offset": offset}, separators=(",", ":"))
                            .encode()).decode()


def parse_cursor(params):
    v = single(params, "cursor")
    if v is None or v == "":
        return 0
    try:
        raw = v.strip()
        raw += "=" * (-len(raw) % 4)
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            data = base64.urlsafe_b64decode(raw)
        obj = json.loads(data.decode("utf-8"))
        off = obj["offset"]
        if not is_int(off) or off < 0:
            raise ValueError
        return off
    except Exception:
        raise bad_query("cursor is invalid", "cursor")


def bucket_of(dt, window):
    if window == "day":
        start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    elif window == "week":
        start = (dt - timedelta(days=dt.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0)
    elif window == "month":
        start = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        return None
    return fmt_ts(start)


def build_report(params):
    group_by = single(params, "group_by") or "none"
    window = single(params, "window") or "none"
    if group_by not in GROUP_BYS:
        raise bad_query("group_by must be one of task, model, environment, none", "group_by")
    if window not in WINDOWS:
        raise bad_query("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    recs = filtered(f)

    groups = {}
    for r in recs:
        b = bucket_of(r["dt"], window)
        g = r["doc"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(r)

    if group_by == "none" and window == "none" and not groups:
        groups[(None, None)] = []

    rows = []
    for (b, g), items in groups.items():
        n = len(items)
        sum_cost = 0
        for r in items:
            sum_cost = sum_cost + r["derived"]["final_cost"]
        steps = sum(r["derived"]["steps"] for r in items)
        outs = sum(r["derived"]["final_output_tokens"] for r in items)
        rows.append({
            "bucket": b,
            "group": {group_by: g} if group_by != "none" else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": round3(steps / n) if n else 0.0,
            "avg_output_tokens": round3(outs / n) if n else 0.0,
            "_g": g,
        })
    rows.sort(key=lambda r: (r["bucket"] is None, r["bucket"] or "",
                             r["_g"] or "", r["count_runs"], r["sum_cost"]))
    for r in rows:
        del r["_g"]
    return {"rows": rows}


# ---------------------------------------------------------------- handler

class ResponseSent(Exception):
    """Raised when a response has already been written for the request."""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentTrajectoriesAPI/1.0"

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

    def dispatch(self, method):
        try:
            url = urlsplit(self.path)
            params = parse_qs(url.query, keep_blank_values=True)
            parts = [p for p in url.path.split("/") if p]
            self.route(method, parts, params)
        except ResponseSent:
            pass
        except ApiError as e:
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", str(e) or "internal error"))

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def discard_body(self, length, idle_timeout=2.0):
        """Drain (up to) `length` body bytes without blocking forever on a client
        that does not send them. The connection is closed afterwards."""
        self.close_connection = True
        remaining = length
        try:
            self.connection.settimeout(idle_timeout)
            while remaining > 0:
                chunk = self.rfile.read1(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, ValueError):
            pass

    def reject_body(self, length, err):
        """Send the error response first, then drain the unread body."""
        self.send_error_json(err)
        self.discard_body(length)
        raise ResponseSent()

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self.reject_body(length, ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                                              "Content-Type must be application/json"))
        if length > MAX_PAYLOAD:
            self.reject_body(length, ApiError(413, "PAYLOAD_TOO_LARGE",
                                              "payload exceeds 5 MB limit"))
        return self.rfile.read(length) if length else b""

    def route(self, method, parts, params):
        if parts and parts[0] == "trajectories":
            if len(parts) == 1:
                if method == "POST":
                    return self.create()
                if method == "GET":
                    return self.search(params)
            elif len(parts) == 2 and method == "GET":
                return self.get_one(parts[1])
            elif len(parts) == 3 and parts[2] == "totals" and method == "GET":
                return self.totals(parts[1])
            elif len(parts) == 3 and parts[2] == "steps" and method == "POST":
                return self.append_steps(parts[1])
            elif len(parts) == 3 and parts[2] == "finalize" and method == "POST":
                return self.finalize(parts[1])
            elif len(parts) == 3 and parts[2] == "fork" and method == "POST":
                return self.fork(parts[1])
            elif len(parts) == 3 and parts[2] in ("totals", "steps", "finalize", "fork"):
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            else:
                raise ApiError(404, "NOT_FOUND", "resource not found")
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if parts == ["reports"]:
            if method == "GET":
                return self.send_json(200, build_report(params))
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        raise ApiError(404, "NOT_FOUND", "resource not found")

    @staticmethod
    def parse_json(raw):
        def reject_constant(c):
            raise ValueError(f"invalid constant {c}")

        try:
            return json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
        except (ValueError, UnicodeDecodeError):
            raise invalid("request body must be valid JSON", None)

    def create(self):
        doc = self.parse_json(self.read_body())
        dt, status = validate_document(doc)
        doc.pop("status", None)
        rec = STORE.add(doc, dt, status)
        out = summary(rec)
        out["created_at"] = rec["created_at"]
        self.send_json(201, out)

    def check_if_match(self, rec):
        hdr = (self.headers.get("If-Match") or "").strip()
        m = re.fullmatch(r'(?:W/)?"(\d+)"', hdr)
        if not m or int(m.group(1)) != rec["rev"]:
            raise ApiError(409, "REV_CONFLICT",
                           "rev mismatch; fetch latest trajectory and retry")

    def check_rev(self, rec):
        self.check_if_match(rec)
        if rec["status"] != "in_progress":
            raise ApiError(409, "ALREADY_FINALIZED",
                           "trajectory is finalized and cannot be mutated")

    def append_steps(self, rid):
        body = self.parse_json(self.read_body())
        with STORE.lock:
            rec = STORE.items.get(rid)
            if rec is None:
                raise ApiError(404, "NOT_FOUND", f"trajectory {rid} not found")
            self.check_rev(rec)
            if not isinstance(body, dict):
                raise validation_failed("request body must be a JSON object", None)
            steps = body.get("steps")
            if not isinstance(steps, list):
                raise validation_failed("steps must be an array", "steps")
            if not 1 <= len(steps) <= 100:
                raise validation_failed("steps must contain between 1 and 100 steps", "steps")
            traj = rec["doc"]["trajectory"]
            prev_out, prev_cost = last_totals(traj)
            validate_steps(steps, "steps", validation_failed, prev_out, prev_cost)
            traj.extend(steps)
            rec["derived"] = derive(rec["doc"])
            rec["rev"] += 1
            out = {"id": rid, "status": rec["status"], "rev": rec["rev"],
                   "appended": len(steps)}
            out.update(rec["derived"])
            out["updated_at"] = fmt_ts(datetime.now(timezone.utc))
        self.send_json(200, out)

    def finalize(self, rid):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = {}
        if length > 0:
            raw = self.read_body()
            if raw.strip():
                body = self.parse_json(raw)
        with STORE.lock:
            rec = STORE.items.get(rid)
            if rec is None:
                raise ApiError(404, "NOT_FOUND", f"trajectory {rid} not found")
            self.check_rev(rec)
            if not isinstance(body, dict):
                raise validation_failed("request body must be a JSON object", None)
            metrics = rec["doc"]["metrics"]
            if "metrics" in body:
                metrics = body["metrics"]
                validate_metrics(metrics, validation_failed)
            if not assistant_before_end(rec["doc"]["trajectory"]):
                raise validation_failed(ASSISTANT_BEFORE_END, "trajectory")
            rec["doc"]["metrics"] = metrics
            rec["status"] = "finalized"
            rec["rev"] += 1
            out = {"id": rid, "status": "finalized", "rev": rec["rev"]}
            out.update(rec["derived"])
            out["metrics"] = metrics
            out["finalized_at"] = fmt_ts(datetime.now(timezone.utc))
        self.send_json(200, out)

    def fork(self, pid):
        body = self.parse_json(self.read_body())
        with STORE.lock:
            parent = STORE.items.get(pid)
            if parent is None:
                raise ApiError(404, "NOT_FOUND", f"trajectory {pid} not found")
            self.check_if_match(parent)
            doc, dt, status, lineage = build_fork(parent, body)
            rec = Store.new_record(doc, dt, status, lineage)
            STORE.items[rec["id"]] = rec
            out = summary(rec)
            out["created_at"] = rec["created_at"]
        self.send_json(201, out)

    def lookup(self, rid):
        rec = STORE.get(rid)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", f"trajectory {rid} not found")
        return rec

    def get_one(self, rid):
        rec = self.lookup(rid)
        with STORE.lock:
            out = {"id": rec["id"], "status": rec["status"], "rev": rec["rev"],
                   "lineage": dict(rec["lineage"]),
                   "record": json.loads(json.dumps(rec["doc"])),
                   "derived": dict(rec["derived"])}
        self.send_json(200, out)

    def totals(self, rid):
        rec = self.lookup(rid)
        out_tok, cost = 0, 0.0
        rows = []
        for i, s in enumerate(rec["doc"]["trajectory"]):
            if s["role"] == "assistant":
                out_tok, cost = s["output_tokens"], s["cost"]
            rows.append({"step_index": i, "role": s["role"],
                         "cumulative_output_tokens": out_tok, "cumulative_cost": cost})
        self.send_json(200, {"id": rec["id"], "running_totals": rows})

    def search(self, params):
        limit = parse_limit(params)
        offset = parse_cursor(params)
        recs = filtered(parse_filters(params))
        page = recs[offset:offset + limit]
        nxt = encode_cursor(offset + limit) if offset + limit < len(recs) else None
        self.send_json(200, {"items": [summary(r) for r in page], "next_cursor": nxt})


def main(argv=None):
    ap = argparse.ArgumentParser(description="Agent trajectories API")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    args = ap.parse_args(argv)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    print(f"READY agent_trajectories_api {args.address} {args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    sys.exit(main())
