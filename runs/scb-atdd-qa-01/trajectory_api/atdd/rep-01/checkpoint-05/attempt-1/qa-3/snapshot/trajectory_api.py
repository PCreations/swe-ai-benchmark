#!/usr/bin/env python3
"""Agent trajectories REST API (in-process storage)."""
import argparse
import hashlib
import base64
import binascii
import copy
import json
import re
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import os as _os

sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import tool_grammar  # noqa: E402
import toolpacks  # noqa: E402

MAX_PAYLOAD = 5 * 1024 * 1024
MAX_STR = 200
MAX_CONTENT = 50_000
MAX_METRIC_KEY = 64
MAX_METRICS = 50
ROLES = ("user", "system", "assistant", "environment")
TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?Z$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, path):
    return ApiError(400, "INVALID_INPUT", message, path)


def bad_query(message, path=None):
    return ApiError(400, "INVALID_QUERY", message, path)


def unprocessable(message, path):
    return ApiError(422, "VALIDATION_FAILED", message, path)


STATUSES = ("in_progress", "finalized")
IF_MATCH_RE = re.compile(r'^\s*(?:W/)?"(\d+)"\s*$')


# ---------------------------------------------------------------- helpers
def parse_ts(value):
    """Parse ISO-8601 UTC 'Z' timestamp; return aware datetime or None."""
    if not isinstance(value, str):
        return None
    m = TS_RE.match(value)
    if not m:
        return None
    frac = m.group(7)
    micro = 0
    if frac:
        micro = int((frac[1:] + "000000")[:6])
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        int(m.group(4)), int(m.group(5)), int(m.group(6)),
                        micro, tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def round3(x):
    return float(Decimal(repr(float(x))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


# ---------------------------------------------------------------- validation
def validate_metrics(metrics, err=invalid, path="metrics"):
    if not isinstance(metrics, dict):
        raise err("metrics must be a flat object", path)
    if len(metrics) > MAX_METRICS:
        raise err(f"metrics must have at most {MAX_METRICS} entries", path)
    for k, v in metrics.items():
        if k == "" or len(k) > MAX_METRIC_KEY:
            raise err(f"metrics keys must be non-empty strings of at most {MAX_METRIC_KEY} characters",
                      f"{path}.{k}" if k else path)
        if not (isinstance(v, (str, bool)) or is_number(v)):
            raise err("metrics values must be string, number or boolean", f"{path}.{k}")


def last_totals(steps):
    """(output_tokens, cost) of the last assistant step, or (None, None)."""
    out, cost = None, None
    for st in steps:
        if st["role"] == "assistant":
            out, cost = st["output_tokens"], st["cost"]
    return out, cost


def validate_steps(steps, prefix, err=invalid, prev_out=None, prev_cost=None):
    for i, st in enumerate(steps):
        p = f"{prefix}[{i}]"
        if not isinstance(st, dict):
            raise err("step must be an object", p)
        role = st.get("role")
        if not isinstance(role, str) or role not in ROLES:
            raise err("role must be one of user, system, assistant, environment", f"{p}.role")
        content = st.get("content")
        if not isinstance(content, str) or content == "":
            raise err("content must be a non-empty string", f"{p}.content")
        if len(content) > MAX_CONTENT:
            raise err(f"content must be at most {MAX_CONTENT} characters", f"{p}.content")
        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                v = st.get(f)
                if not is_int(v) or v < 0:
                    raise err(f"assistant.{f} must be an integer >= 0", f"{p}.{f}")
            c = st.get("cost")
            if not is_number(c) or c < 0:
                raise err("assistant.cost must be a number >= 0", f"{p}.cost")
            out = st["output_tokens"]
            if prev_out is not None and out < prev_out:
                raise err("assistant.output_tokens must be cumulative and non-decreasing "
                          "across assistant steps", f"{p}.output_tokens")
            if prev_cost is not None and c < prev_cost:
                raise err("assistant.cost must be cumulative and non-decreasing "
                          "across assistant steps", f"{p}.cost")
            prev_out, prev_cost = out, c
        else:
            for f in ("input_tokens", "output_tokens", "cost"):
                if f not in st or st[f] is not None:
                    raise err(f"{role}.{f} must be null for non-assistant steps", f"{p}.{f}")


def assistant_before_end_ok(traj):
    # A finalized trajectory is rejected when its first assistant step has no
    # user/environment input before it (only system steps, or nothing, precede
    # the first reply), e.g. [assistant, environment] or [system, assistant].
    # Trajectories without assistant steps are valid.
    roles = [st["role"] for st in traj]
    if "assistant" not in roles:
        return True
    first = roles.index("assistant")
    return any(r in ("user", "environment") for r in roles[:first])


ASSISTANT_END_MSG = "at least one assistant step must appear before the end of the trajectory"


def validate_doc(doc):
    if not isinstance(doc, dict):
        raise invalid("request body must be a JSON object", None)

    if "date" not in doc:
        raise invalid("date is required", "date")
    date = parse_ts(doc["date"])
    if date is None:
        raise invalid("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
    if date > datetime.now(timezone.utc):
        raise invalid("date must not be in the future", "date")

    for key in ("task", "environment", "model", "framework"):
        if key not in doc:
            raise invalid(f"{key} is required", key)
        v = doc[key]
        if not isinstance(v, str) or v == "":
            raise invalid(f"{key} must be a non-empty string", key)
        if len(v) > MAX_STR:
            raise invalid(f"{key} must be at most {MAX_STR} characters", key)

    status = doc.get("status", "finalized")
    if not isinstance(status, str) or status not in STATUSES:
        raise invalid("status must be one of in_progress, finalized", "status")

    if "metrics" not in doc:
        raise invalid("metrics is required", "metrics")
    validate_metrics(doc["metrics"])

    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")
    validate_steps(traj, "trajectory")
    if status == "finalized" and not assistant_before_end_ok(traj):
        raise invalid(ASSISTANT_END_MSG, "trajectory")
    return date, status


def validate_fork(body, parent):
    """Validate a fork request against `parent`; returns (doc, date, status, lineage)."""
    err = unprocessable
    if not isinstance(body, dict):
        raise err("request body must be a JSON object", None)
    pdoc = parent["doc"]
    ptraj = pdoc["trajectory"]
    if "up_to_step" not in body:
        raise err("up_to_step is required", "up_to_step")
    n = body["up_to_step"]
    if not is_int(n):
        raise err("up_to_step must be an integer", "up_to_step")
    if not 0 <= n < len(ptraj):
        raise ApiError(422, "INVALID_FORK_POINT",
                       "up_to_step must be within [0, parent.steps-1]", "up_to_step")

    status = body.get("status", "in_progress")
    if not isinstance(status, str) or status not in STATUSES:
        raise err("status must be one of in_progress, finalized", "status")

    if "date" in body:
        date_s = body["date"]
        date = parse_ts(date_s)
        if date is None:
            raise err("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
        if date > datetime.now(timezone.utc):
            raise err("date must not be in the future", "date")
    else:
        date = datetime.now(timezone.utc).replace(microsecond=0)
        date_s = fmt_ts(date)

    fields = {}
    for key in ("task", "environment", "model", "framework"):
        if key in body:
            v = body[key]
            if not isinstance(v, str) or v == "":
                raise err(f"{key} must be a non-empty string", key)
            if len(v) > MAX_STR:
                raise err(f"{key} must be at most {MAX_STR} characters", key)
            fields[key] = v
        else:
            fields[key] = pdoc[key]

    metrics = body.get("metrics", {})
    validate_metrics(metrics, err)

    branch = body.get("branch")
    if branch is not None:
        if not isinstance(branch, str):
            raise err("branch must be a string", "branch")
        branch = branch.strip()
        if len(branch) > MAX_BRANCH:
            raise err(f"branch must be at most {MAX_BRANCH} characters", "branch")
        if branch == "":
            branch = None

    append = body.get("append")
    if append is None:
        append = []
    if not isinstance(append, list):
        raise err("append must be an array", "append")
    if len(append) > MAX_FORK_APPEND:
        raise err(f"append must contain at most {MAX_FORK_APPEND} steps", "append")
    if status == "finalized" and append:
        raise err("status finalized is only allowed when append is empty; "
                  "use the finalize endpoint", "status")
    prefix = copy.deepcopy(ptraj[:n + 1])
    prev_out, prev_cost = last_totals(prefix)
    validate_steps(append, "append", err, prev_out, prev_cost)
    traj = prefix + copy.deepcopy(append)
    if status == "finalized" and not assistant_before_end_ok(traj):
        raise err(ASSISTANT_END_MSG, "trajectory")

    doc = {"date": date_s, **fields, "metrics": metrics, "trajectory": traj}
    lineage = {"parent_id": parent["id"], "parent_rev": parent["rev"],
               "forked_from_step": n, "branch": branch}
    return doc, date, status, lineage


# ---------------------------------------------------------------- storage
ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}
MAX_BRANCH = 64
MAX_FORK_APPEND = 100

class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.items = {}  # id -> entry
        self.order = []

    def add(self, doc, date, status, lineage=None, prepare=None):
        doc.pop("status", None)
        tid = str(uuid.uuid4())
        entry = {
            "id": tid,
            "doc": doc,
            "dt": date,
            "status": status,
            "rev": 1,
            "created_at": fmt_ts(datetime.now(timezone.utc)),
            "lineage": dict(lineage) if lineage else dict(ROOT_LINEAGE),
            "env_version": None,
            "tool_calls": [],
            "tp_version": None,
            "wd_states": [],
            "exec_log": [],
            "wd_last": None,
        }
        refresh_derived(entry)
        with self.lock:
            active = ENVS.active(doc["environment"])
            if active is not None:
                apply_parse(entry, active)
            if prepare is not None:
                prepare(entry)
            self.items[tid] = entry
            self.order.append(tid)
        return entry

    def get(self, tid):
        with self.lock:
            return self.items.get(tid)

    def all(self):
        with self.lock:
            return [self.items[t] for t in self.order]


STORE = Store()


# ---------------------------------------------------------------- environments
MAX_GRAMMAR = 200_000
MAX_NOTES = 500


class Environments:
    """name -> {"versions": [version dicts], "active": int|None}. Guarded by STORE.lock."""

    def __init__(self):
        self.envs = {}

    def get_version(self, name, version):
        env = self.envs.get(name)
        if env is None or version is None or not 1 <= version <= len(env["versions"]):
            return None
        return env["versions"][version - 1]

    def active(self, name):
        env = self.envs.get(name)
        if env is None or env["active"] is None:
            return None
        return env["versions"][env["active"] - 1]


ENVS = Environments()


class Toolpacks:
    """name -> {"versions": [pack dicts], "active": int|None}. Guarded by STORE.lock."""

    def __init__(self):
        self.envs = {}

    def env(self, name):
        return self.envs.get(name) or {"versions": [], "active": None}

    def active(self, name):
        env = self.envs.get(name)
        if env is None or env["active"] is None:
            return None
        return env["versions"][env["active"] - 1]


TOOLPACKS = Toolpacks()


def run_execution(entry, base_state, start_index, inherited=None):
    """Execute assistant steps from start_index with the active toolpack (if any).

    `inherited` = (states, logs, version) carried from a previous execution."""
    states, logs, version = inherited or ([], [], None)
    states, logs = list(states), list(logs)
    pack = TOOLPACKS.active(entry["doc"]["environment"])
    final = base_state
    if pack is not None:
        indices = range(start_index, len(entry["doc"]["trajectory"]))
        try:
            final, new_states, new_logs = toolpacks.execute_steps(
                pack, entry["doc"], entry["tool_calls"], base_state or toolpacks.new_state(),
                indices)
        except toolpacks.LimitError as exc:
            raise unprocessable(exc.message, exc.field_path)
        states += new_states
        logs += new_logs
        version = pack["version"]
    entry["wd_states"] = states
    entry["exec_log"] = logs
    entry["tp_version"] = version
    entry["wd_last"] = final


def wd_view(e):
    return {"step_states": [{"step_index": s["step_index"],
                             "after_hash": toolpacks.state_hash(s["state"]),
                             "files": toolpacks.state_listing(s["state"])}
                            for s in e["wd_states"]],
            "active_toolpack_version": e["tp_version"]}


def fork_execution(entry, parent, n):
    if parent["tp_version"] is None:
        base, inherited = None, None
    else:
        prior = [s for s in parent["wd_states"] if s["step_index"] <= n]
        base = prior[-1]["state"] if prior else toolpacks.new_state()
        inherited = (prior, [copy.deepcopy(x) for x in parent["exec_log"] if x["step_index"] <= n],
                     parent["tp_version"])
    run_execution(entry, base, n + 1, inherited)


def parse_tool_calls(doc, version):
    calls = []
    grammar = version["compiled"]
    for i, st in enumerate(doc["trajectory"]):
        if st.get("role") != "assistant" or not isinstance(st.get("content"), str):
            continue
        try:
            found = grammar.extract(st["content"])
        except Exception:  # parse failure of a step yields zero tool calls
            found = []
        for name, args, start, end in found:
            calls.append({"step_index": i, "name": name, "args_raw": args,
                          "span": {"start": start, "end": end}})
    return calls


def apply_parse(entry, version):
    entry["env_version"] = version["version"]
    entry["tool_calls"] = parse_tool_calls(entry["doc"], version)


def reparse_after_append(entry):
    with STORE.lock:
        name = entry["doc"]["environment"]
        version = ENVS.get_version(name, entry["env_version"])
        if version is None:
            version = ENVS.active(name)
        if version is not None:
            apply_parse(entry, version)


def refresh_derived(entry):
    doc = entry["doc"]
    out, cost = last_totals(doc["trajectory"])
    entry["steps"] = len(doc["trajectory"])
    entry["final_output_tokens"] = 0 if out is None else out
    entry["final_cost"] = 0 if cost is None else cost
    entry["search_text"] = [doc["task"].lower()] + [s["content"].lower() for s in doc["trajectory"]]


def summary(e, with_created=False, with_lineage=True, with_tools=False):
    d = e["doc"]
    out = {
        "id": e["id"],
        "date": d["date"],
        "task": d["task"],
        "environment": d["environment"],
        "model": d["model"],
        "framework": d["framework"],
        "metrics": d["metrics"],
        "steps": e["steps"],
        "final_output_tokens": e["final_output_tokens"],
        "final_cost": e["final_cost"],
        "status": e["status"],
        "rev": e["rev"],
    }
    if with_created:
        out["created_at"] = e["created_at"]
    if with_lineage:
        out["lineage"] = dict(e["lineage"])
    if with_tools:
        out["environment_version"] = e["env_version"]
        out["tool_call_count"] = len(e["tool_calls"])
    return out


def search_item(e):
    out = summary(e, with_tools=True)
    out["toolpack_version"] = e["tp_version"]
    return out


# ---------------------------------------------------------------- queries
def single(params, name):
    vals = params.get(name)
    if not vals:
        return None
    if len(vals) > 1:
        raise bad_query(f"{name} must be specified at most once", name)
    return vals[0]


def parse_filters(params):
    f = {}
    for k in ("task", "environment", "model", "framework"):
        v = single(params, k)
        if v is not None:
            f[k] = v
    for k in ("start", "end"):
        v = single(params, k)
        if v is not None:
            dt = parse_ts(v)
            if dt is None:
                raise bad_query(f"{k} must be an ISO-8601 UTC timestamp ending with 'Z'", k)
            f[k] = dt
    st = single(params, "status")
    if st is not None:
        if st not in STATUSES:
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = st
    pid = single(params, "parent_id")
    if pid is not None:
        if not UUID_RE.match(pid):
            raise bad_query("parent_id must be a UUID v4", "parent_id")
        f["parent_id"] = pid
    hp = single(params, "has_parent")
    if hp is not None:
        if hp not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = hp == "true"
    ht = single(params, "has_tools")
    if ht is not None:
        if ht not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = ht == "true"
    tn = single(params, "tool_name")
    if tn is not None:
        f["tool_name"] = tn
    ev = single(params, "env_version")
    if ev is not None:
        if not re.fullmatch(r"[0-9]+", ev):
            raise bad_query("env_version must be a non-negative integer", "env_version")
        f["env_version"] = int(ev)
    tv = single(params, "toolpack_version")
    if tv is not None:
        if not re.fullmatch(r"[0-9]+", tv):
            raise bad_query("toolpack_version must be a non-negative integer", "toolpack_version")
        f["toolpack_version"] = int(tv)
    q = single(params, "q")
    if q is not None and q != "":
        f["q"] = q.lower()
    return f


def matches(e, f):
    d = e["doc"]
    for k in ("task", "environment", "model", "framework"):
        if k in f and d[k] != f[k]:
            return False
    if "status" in f and e["status"] != f["status"]:
        return False
    if "start" in f and e["dt"] < f["start"]:
        return False
    if "end" in f and e["dt"] >= f["end"]:
        return False
    if "parent_id" in f and e["lineage"]["parent_id"] != f["parent_id"]:
        return False
    if "has_parent" in f and (e["lineage"]["parent_id"] is not None) != f["has_parent"]:
        return False
    if "has_tools" in f and bool(e["tool_calls"]) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(c["name"] == f["tool_name"] for c in e["tool_calls"]):
        return False
    if "toolpack_version" in f and e["tp_version"] != f["toolpack_version"]:
        return False
    if "env_version" in f and e["env_version"] != f["env_version"]:
        return False
    if "q" in f and not any(f["q"] in t for t in e["search_text"]):
        return False
    return True


def parse_cursor(raw):
    try:
        s = raw.strip()
        s += "=" * (-len(s) % 4)
        if "-" in s or "_" in s:
            data = base64.urlsafe_b64decode(s.encode("ascii"))
        else:
            data = base64.b64decode(s.encode("ascii"), validate=True)
        obj = json.loads(data.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeError):
        raise bad_query("cursor is invalid", "cursor")
    if not isinstance(obj, dict) or not is_int(obj.get("offset")) or obj["offset"] < 0:
        raise bad_query("cursor is invalid", "cursor")
    return obj["offset"]


def make_cursor(offset):
    return base64.b64encode(json.dumps({"offset": offset}, separators=(",", ":")).encode()).decode()


def search(params):
    f = parse_filters(params)
    limit = 50
    raw = single(params, "limit")
    if raw is not None:
        if not re.fullmatch(r"\d+", raw) or not (1 <= int(raw) <= 100):
            raise bad_query("limit must be an integer between 1 and 100", "limit")
        limit = int(raw)
    offset = 0
    rc = single(params, "cursor")
    if rc is not None:
        offset = parse_cursor(rc)
    items = [e for e in STORE.all() if matches(e, f)]
    items.sort(key=lambda e: e["id"])
    items.sort(key=lambda e: e["dt"], reverse=True)
    page = items[offset:offset + limit]
    nxt = make_cursor(offset + limit) if offset + limit < len(items) else None
    return {"items": [search_item(e) for e in page], "next_cursor": nxt}


def bucket_start(dt, window):
    if window == "day":
        b = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    elif window == "week":
        b = (dt - timedelta(days=dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    elif window == "month":
        b = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        return None
    return fmt_ts(b)


def report(params):
    group_by = single(params, "group_by") or "none"
    window = single(params, "window") or "none"
    if group_by not in ("task", "model", "environment", "none"):
        raise bad_query("group_by must be one of task, model, environment, none", "group_by")
    if window not in ("day", "week", "month", "none"):
        raise bad_query("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    items = [e for e in STORE.all() if matches(e, f)]

    groups = {}
    for e in items:
        b = bucket_start(e["dt"], window) if window != "none" else None
        g = e["doc"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(e)

    if not groups and group_by == "none" and window == "none":
        return {"rows": [{"bucket": None, "group": None, "count_runs": 0, "sum_cost": 0,
                          "avg_steps": 0.0, "avg_output_tokens": 0.0}]}

    rows = []
    for (b, g), es in groups.items():
        n = len(es)
        sum_cost = 0
        for e in es:
            sum_cost += e["final_cost"]
        rows.append({
            "bucket": b,
            "group": {group_by: g} if group_by != "none" else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": round3(sum(e["steps"] for e in es) / n),
            "avg_output_tokens": round3(sum(e["final_output_tokens"] for e in es) / n),
            "_g": g,
        })
    rows.sort(key=lambda r: (r["bucket"] is None, r["bucket"] or "", r["_g"] or "",
                             r["count_runs"], r["sum_cost"]))
    for r in rows:
        del r["_g"]
    return {"rows": rows}


# ---------------------------------------------------------------- HTTP
def _reject_constant(name):
    raise ValueError(f"invalid JSON constant {name}")


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentTrajectoriesAPI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error_json(self, err):
        self.send_json(err.status, {"error": {"code": err.code, "message": err.message,
                                              "field_path": err.field_path}})

    def _drain(self, length):
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def _drain_bounded(self, length, idle_timeout=2.0, total_timeout=10.0):
        deadline = time.monotonic() + total_timeout
        remaining = length
        try:
            self.connection.settimeout(idle_timeout)
            while remaining > 0 and time.monotonic() < deadline:
                chunk = self.rfile.read1(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, ValueError):
            pass

    def _dispatch(self, method):
        self._body_consumed = None  # None: handler never attempted to read the body
        try:
            self._dispatch_inner(method)
        finally:
            self._discard_unread_body()

    def _discard_unread_body(self):
        """Keep persistent connections in sync when a handler ignored the body."""
        if self._body_consumed is not None or self.close_connection:
            return
        if self._is_chunked():
            try:
                self._read_chunked(MAX_PAYLOAD)
            except (OSError, ValueError, ApiError):
                self.close_connection = True
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > MAX_PAYLOAD:
            self.close_connection = True
            return
        try:
            self.rfile.read(length)
        except OSError:
            self.close_connection = True

    def _dispatch_inner(self, method):
        try:
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/") or "/"
            params = parse_qs(parts.query, keep_blank_values=True)
            segs = [s for s in path.split("/") if s]
            if segs == ["trajectories"]:
                if method == "POST":
                    return self.handle_create()
                if method == "GET":
                    return self.send_json(200, search(params))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if len(segs) == 3 and segs[0] == "trajectories" and segs[2] == "files":
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.handle_file(segs[1], params)
            if len(segs) == 3 and segs[0] == "environments" and segs[2] == "toolpacks":
                name = unquote(segs[1])
                if method == "POST":
                    return self.handle_toolpack_upload(name)
                if method == "GET":
                    return self.send_json(200, list_toolpacks(name))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if len(segs) == 5 and segs[0] == "environments" and segs[2] == "toolpacks" \
                    and segs[4] == "activate":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.handle_toolpack_activate(unquote(segs[1]), segs[3])
            if len(segs) == 3 and segs[0] == "trajectories" and \
                    segs[2] in ("steps", "finalize", "fork"):
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                if segs[2] == "steps":
                    return self.handle_append(segs[1])
                if segs[2] == "fork":
                    return self.handle_fork(segs[1])
                return self.handle_finalize(segs[1])
            if len(segs) in (2, 3) and segs[0] == "trajectories" and (len(segs) == 2 or segs[2] == "totals"):
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                e = STORE.get(segs[1])
                if e is None:
                    raise ApiError(404, "NOT_FOUND", "trajectory not found")
                if len(segs) == 2:
                    return self.send_json(200, {
                        "id": e["id"], "environment": e["doc"]["environment"],
                        "status": e["status"], "rev": e["rev"],
                        "lineage": e["lineage"],
                        "record": e["doc"],
                        "derived": {"steps": e["steps"],
                                    "final_output_tokens": e["final_output_tokens"],
                                    "final_cost": e["final_cost"],
                                    "tool_calls": copy.deepcopy(e["tool_calls"]),
                                    "tool_call_count": len(e["tool_calls"]),
                                    "wd": wd_view(e),
                                    "exec_log": copy.deepcopy(e["exec_log"])},
                        "environment_version": e["env_version"]})
                return self.send_json(200, {"id": e["id"], "running_totals": running_totals(e)})
            if len(segs) == 3 and segs[0] == "environments" and segs[2] == "versions":
                name = unquote(segs[1])
                if method == "POST":
                    return self.handle_env_upload(name)
                if method == "GET":
                    return self.send_json(200, list_env_versions(name))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if segs == ["reports"]:
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.send_json(200, report(params))
            raise ApiError(404, "NOT_FOUND", "resource not found")
        except ApiError as err:
            if method == "POST" and self._body_consumed is False:
                self.close_connection = True
            self.send_error_json(err)
        except Exception as exc:  # pragma: no cover
            self.close_connection = True
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", f"internal error: {exc}"))

    def _is_chunked(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        return "chunked" in [t.strip() for t in te.split(",")]

    def _read_chunked(self, limit):
        """Read a chunked body. Returns bytes, or None if it exceeds `limit`
        (the rest of the body is still consumed when possible)."""
        out = bytearray()
        over = False
        while True:
            line = self.rfile.readline(65537)
            if not line:
                raise ValueError("unexpected end of chunked body")
            size_s = line.split(b";", 1)[0].strip()
            size = int(size_s, 16)
            if size < 0:
                raise ValueError("negative chunk size")
            if size == 0:
                # trailers until empty line
                while True:
                    t = self.rfile.readline(65537)
                    if not t or t in (b"\r\n", b"\n"):
                        break
                break
            if len(out) + size > limit:
                over = True
                if len(out) + size > 64 * 1024 * 1024:
                    raise ValueError("chunked body too large")
            remaining = size
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    raise ValueError("unexpected end of chunk")
                if not over:
                    out += chunk
                remaining -= len(chunk)
            if over:
                out = bytearray()
            self.rfile.readline(65537)  # CRLF after chunk data
        return None if over else bytes(out)

    def read_body(self, limit=MAX_PAYLOAD, too_large=None):
        """Read request body. Returns raw bytes, or None if a 413 was already sent."""
        self._body_consumed = False
        if self._is_chunked():
            try:
                raw = self._read_chunked(limit)
            except ValueError:
                self.close_connection = True
                raise ApiError(400, "INVALID_INPUT", "malformed chunked request body")
            if raw is None:
                self.close_connection = True
                self.send_error_json(too_large or ApiError(413, "PAYLOAD_TOO_LARGE",
                                                           f"payload exceeds {MAX_PAYLOAD} bytes"))
                return None
            self._body_consumed = True
            return raw
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "INVALID_INPUT", "invalid Content-Length")
        if length < 0:
            raise ApiError(400, "INVALID_INPUT", "invalid Content-Length")
        if length > limit:
            # Answer immediately (the client may not send the body, or may wait
            # for the response), then discard whatever arrives for a short while
            # so a client still uploading does not get a connection reset.
            self.close_connection = True
            self.send_error_json(too_large or ApiError(413, "PAYLOAD_TOO_LARGE",
                                                       f"payload exceeds {MAX_PAYLOAD} bytes"))
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            self._drain_bounded(min(length, 64 * 1024 * 1024))
            return None
        raw = self.rfile.read(length) if length else b""
        self._body_consumed = True
        return raw

    def parse_json(self, raw):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        try:
            return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError):
            raise invalid("request body must be valid JSON", None)

    def handle_create(self):
        raw = self.read_body()
        if raw is None:
            return
        doc = self.parse_json(raw)
        date, status = validate_doc(doc)
        e = STORE.add(doc, date, status,
                      prepare=lambda ent: run_execution(ent, None, 0))
        # Part 1 create response is unchanged (lineage is exposed via GET/search).
        self.send_json(201, summary(e, with_created=True, with_lineage=False, with_tools=True))

    def _load_mutable(self, tid):
        """Must be called with STORE.lock held."""
        e = STORE.items.get(tid)
        if e is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        m = IF_MATCH_RE.match(self.headers.get("If-Match") or "")
        if not m or int(m.group(1)) != e["rev"]:
            raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")
        if e["status"] != "in_progress":
            raise ApiError(409, "ALREADY_FINALIZED", "trajectory is finalized and cannot be mutated")
        return e

    def handle_append(self, tid):
        raw = self.read_body()
        if raw is None:
            return
        with STORE.lock:
            e = self._load_mutable(tid)
            body = self.parse_json(raw)
            if not isinstance(body, dict):
                raise unprocessable("request body must be a JSON object", None)
            if "steps" not in body:
                raise unprocessable("steps is required", "steps")
            steps = body["steps"]
            if not isinstance(steps, list):
                raise unprocessable("steps must be an array", "steps")
            if not 1 <= len(steps) <= 100:
                raise unprocessable("steps must contain between 1 and 100 steps", "steps")
            prev_out, prev_cost = last_totals(e["doc"]["trajectory"])
            validate_steps(steps, "steps", unprocessable, prev_out, prev_cost)
            old_len = len(e["doc"]["trajectory"])
            tmp = dict(e)
            tmp["doc"] = dict(e["doc"], trajectory=e["doc"]["trajectory"] + steps)
            tmp["rev"] = e["rev"] + 1
            refresh_derived(tmp)
            reparse_after_append(tmp)
            run_execution(tmp, e["wd_last"], old_len,
                          (e["wd_states"], e["exec_log"], e["tp_version"]))
            e.update(tmp)
            resp = {"id": e["id"], "status": e["status"], "rev": e["rev"],
                    "appended": len(steps), "steps": e["steps"],
                    "final_output_tokens": e["final_output_tokens"],
                    "final_cost": e["final_cost"],
                    "updated_at": fmt_ts(datetime.now(timezone.utc))}
        self.send_json(200, resp)

    def handle_fork(self, tid):
        raw = self.read_body()
        if raw is None:
            return
        with STORE.lock:
            parent = STORE.items.get(tid)
            if parent is None:
                raise ApiError(404, "NOT_FOUND", "trajectory not found")
            m = IF_MATCH_RE.match(self.headers.get("If-Match") or "")
            if not m or int(m.group(1)) != parent["rev"]:
                raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")
            body = self.parse_json(raw)
            new_doc, date, status, lineage = validate_fork(body, parent)
            e = STORE.add(new_doc, date, status, lineage,
                          prepare=lambda ent: fork_execution(ent, parent, lineage["forked_from_step"]))
            resp = summary(e, with_created=True, with_tools=True)
        self.send_json(201, resp)

    def handle_env_upload(self, name):
        raw = self.read_body()
        if raw is None:
            return
        body = self.parse_json(raw)
        if not isinstance(body, dict):
            raise invalid("request body must be a JSON object", None)
        grammar = body.get("grammar")
        if "grammar" not in body or grammar is None:
            raise invalid("grammar is required", "grammar")
        if not isinstance(grammar, str) or grammar == "":
            raise invalid("grammar must be a non-empty string", "grammar")
        gbytes = grammar.encode("utf-8", "surrogatepass")
        if len(gbytes) > MAX_GRAMMAR:
            raise invalid(f"grammar must be at most {MAX_GRAMMAR} bytes", "grammar")
        activate = body.get("activate")
        if activate is None:
            activate = False
        if not isinstance(activate, bool):
            raise invalid("activate must be a boolean", "activate")
        notes = body.get("notes")
        if notes is not None and (not isinstance(notes, str) or len(notes) > MAX_NOTES):
            raise invalid(f"notes must be a string of at most {MAX_NOTES} characters", "notes")
        try:
            compiled = tool_grammar.compile_grammar(grammar)
        except (tool_grammar.GrammarError, RecursionError, MemoryError) as exc:
            raise unprocessable_grammar(str(exc) or "invalid grammar")
        with STORE.lock:
            env = ENVS.envs.setdefault(name, {"versions": [], "active": None})
            version = {
                "version": len(env["versions"]) + 1,
                "compiled": compiled,
                "created_at": fmt_ts(datetime.now(timezone.utc)),
                "notes": notes,
                "sha256": hashlib.sha256(gbytes).hexdigest(),
                "len": len(gbytes),
            }
            if activate:
                # compute everything first; commit atomically only on success
                try:
                    targets = [e for e in STORE.all() if e["doc"]["environment"] == name]
                    results = [(e, parse_tool_calls(e["doc"], version)) for e in targets]
                except Exception:
                    raise ApiError(500, "INTERNAL", "reparse failed")
                # Re-parsed trajectories are re-executed with the environment's
                # active toolpack (execution model: create/fork/append/re-parse).
                # Store order is creation order, so parents run before forks.
                executed = {}
                for e, calls in results:
                    tmp = dict(e, tool_calls=calls, env_version=version["version"])
                    if TOOLPACKS.active(name) is not None:
                        try:
                            lin = e["lineage"]
                            parent = executed.get(lin.get("parent_id")) or \
                                STORE.items.get(lin.get("parent_id") or "")
                            if parent is not None and lin.get("forked_from_step") is not None:
                                fork_execution(tmp, parent, lin["forked_from_step"])
                            else:
                                run_execution(tmp, None, 0)
                        except ApiError:
                            tmp = dict(e, tool_calls=calls, env_version=version["version"])
                        except Exception:
                            tmp = dict(e, tool_calls=calls, env_version=version["version"])
                    executed[e["id"]] = tmp
                for e, calls in results:
                    e.update(executed[e["id"]])
                env["versions"].append(version)
                env["active"] = version["version"]
            else:
                env["versions"].append(version)
            resp = {"environment": name, "version": version["version"], "active": bool(activate),
                    "created_at": version["created_at"],
                    "grammar_sha256": version["sha256"], "grammar_len": version["len"]}
        self.send_json(201, resp)

    def handle_toolpack_upload(self, name):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        raw = self.read_body(toolpacks.MAX_ARCHIVE, ApiError(
            413, "PAYLOAD_TOO_LARGE", f"archive exceeds {toolpacks.MAX_ARCHIVE} bytes", None))
        if raw is None:
            return
        if ctype not in ("application/zip", "application/x-zip-compressed"):
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/zip")
        try:
            tools, mbytes, files = toolpacks.parse_archive(raw)
        except toolpacks.PackError as exc:
            raise ApiError(exc.status, exc.code, exc.message, None)
        with STORE.lock:
            env = TOOLPACKS.envs.setdefault(name, {"versions": [], "active": None})
            pack = {"version": len(env["versions"]) + 1, "tools": tools, "files": files,
                    "created_at": fmt_ts(datetime.now(timezone.utc)),
                    "manifest_sha256": hashlib.sha256(mbytes).hexdigest(),
                    "archive_len": len(raw)}
            env["versions"].append(pack)
            resp = {"environment": name, "version": pack["version"], "active": False,
                    "created_at": pack["created_at"],
                    "manifest_sha256": pack["manifest_sha256"],
                    "archive_len": pack["archive_len"]}
        self.send_json(201, resp)

    def handle_toolpack_activate(self, name, raw_version):
        with STORE.lock:
            env = TOOLPACKS.envs.get(name)
            if env is None or not re.fullmatch(r"[0-9]+", raw_version) or \
                    not 1 <= int(raw_version) <= len(env["versions"]):
                raise ApiError(404, "NOT_FOUND", "toolpack version not found")
            version = int(raw_version)
            if env["active"] == version:
                raise ApiError(409, "CONFLICT", "toolpack version is already active")
            env["active"] = version
            resp = {"environment": name, "active_version": version,
                    "activated_at": fmt_ts(datetime.now(timezone.utc))}
        self.send_json(200, resp)

    def handle_file(self, tid, params):
        e = STORE.get(tid)
        if e is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        raw_step = single(params, "step_index")
        raw_path = single(params, "path")
        if raw_step is None or raw_step == "":
            raise bad_query("step_index is required", "step_index")
        if raw_path is None or raw_path == "":
            raise bad_query("path is required", "path")
        if not re.fullmatch(r"[0-9]+", raw_step):
            raise bad_query("step_index must be a non-negative integer", "step_index")
        step_index = int(raw_step)
        with STORE.lock:
            if e["tp_version"] is None:
                raise ApiError(409, "NOT_EXECUTED", "no toolpack was executed for this trajectory")
            state = next((s["state"] for s in e["wd_states"] if s["step_index"] == step_index),
                         None)
        if state is None:
            raise ApiError(404, "NOT_FOUND", "no working directory state for that step")
        path = toolpacks.norm_wd_path(raw_path)
        if path is None or path not in state["files"]:
            raise ApiError(404, "NOT_FOUND", "file not found")
        body = state["files"][path]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_finalize(self, tid):
        raw = self.read_body()
        if raw is None:
            return
        with STORE.lock:
            e = self._load_mutable(tid)
            metrics = None
            if raw.strip():
                body = self.parse_json(raw)
                if not isinstance(body, dict):
                    raise unprocessable("request body must be a JSON object", None)
                if "metrics" in body:
                    metrics = body["metrics"]
                    validate_metrics(metrics, unprocessable)
            if not assistant_before_end_ok(e["doc"]["trajectory"]):
                raise unprocessable(ASSISTANT_END_MSG, "trajectory")
            if metrics is not None:
                e["doc"]["metrics"] = metrics
            e["status"] = "finalized"
            e["rev"] += 1
            resp = {"id": e["id"], "status": "finalized", "rev": e["rev"],
                    "steps": e["steps"], "final_output_tokens": e["final_output_tokens"],
                    "final_cost": e["final_cost"], "metrics": e["doc"]["metrics"],
                    "finalized_at": fmt_ts(datetime.now(timezone.utc))}
        self.send_json(200, resp)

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


def unprocessable_grammar(message):
    return ApiError(422, "INVALID_GRAMMAR", message, None)


def list_env_versions(name):
    with STORE.lock:
        env = ENVS.envs.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment has no versions")
        items = [{"version": v["version"], "active": v["version"] == env["active"],
                  "created_at": v["created_at"], "notes": v["notes"]}
                 for v in reversed(env["versions"])]
        return {"environment": name, "active_version": env["active"], "items": items}


def list_toolpacks(name):
    with STORE.lock:
        env = TOOLPACKS.env(name)
        items = [{"version": p["version"], "active": p["version"] == env["active"],
                  "created_at": p["created_at"]} for p in reversed(env["versions"])]
        return {"environment": name, "active_version": env["active"], "items": items}


def running_totals(e):
    out, cost = 0, 0.0
    rows = []
    for i, st in enumerate(e["doc"]["trajectory"]):
        if st["role"] == "assistant":
            out, cost = st["output_tokens"], st["cost"]
        rows.append({"step_index": i, "role": st["role"],
                     "cumulative_output_tokens": out, "cumulative_cost": cost})
    return rows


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
