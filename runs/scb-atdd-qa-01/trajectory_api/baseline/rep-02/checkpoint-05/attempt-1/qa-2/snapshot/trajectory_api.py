#!/usr/bin/env python3
"""Agent trajectories REST API (in-memory)."""
import argparse
import base64
import binascii
import copy
import hashlib
import json
import time
import re
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote

from ebnf_grammar import GrammarError, compile_grammar
import toolpacks as tp

MAX_PAYLOAD = 5 * 1024 * 1024
ROLES = ("user", "system", "assistant", "environment")
TOP_STR_FIELDS = ("task", "environment", "model", "framework")
TOP_FIELDS = ("date", "trajectory") + TOP_STR_FIELDS + ("metrics",)
OPTIONAL_TOP_FIELDS = ("status", "branch")
STATUSES = ("in_progress", "finalized")
STEP_FIELDS = ("role", "content", "input_tokens", "output_tokens", "cost")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?Z$")

STORE = {}
STORE_LOCK = threading.RLock()
# environment name -> {"versions": [ {version, grammar, compiled, created_at,
#                                     notes, sha256, len} ], "active": int|None}
ENVIRONMENTS = {}
MAX_GRAMMAR_BYTES = 200000
# environment name -> {"versions": [ {version, created_at, tools, dir, sha256, len} ],
#                      "active": int|None}
TOOLPACKS = {}


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, path=None):
    return ApiError(400, "INVALID_INPUT", message, path)


def failed(message, path=None):
    return ApiError(422, "VALIDATION_FAILED", message, path)


def bad_query(message, path=None):
    return ApiError(400, "INVALID_QUERY", message, path)


# ---------------------------------------------------------------- helpers

def parse_utc(value):
    """Parse an ISO-8601 UTC 'Z' timestamp; return aware datetime or None."""
    if not isinstance(value, str):
        return None
    m = DATE_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s, frac = m.groups()
    try:
        micro = 0
        if frac:
            micro = int((frac[1:] + "000000")[:6])
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), micro,
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def round3(x):
    return float(Decimal(repr(float(x))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


# ---------------------------------------------------------------- validation

def validate_trajectory(doc):
    if not isinstance(doc, dict):
        raise invalid("request body must be a JSON object", None)

    for key in doc:
        if key not in TOP_FIELDS and key not in OPTIONAL_TOP_FIELDS:
            raise invalid("unknown field '%s'" % key, key)

    for key in TOP_FIELDS:
        if key not in doc:
            raise invalid("%s is required" % key, key)

    # date
    date = doc["date"]
    if not isinstance(date, str):
        raise invalid("date must be an ISO-8601 UTC timestamp string ending with 'Z'", "date")
    dt = parse_utc(date)
    if dt is None:
        raise invalid("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
    if dt > datetime.now(timezone.utc):
        raise invalid("date must not be in the future", "date")

    # string fields
    for key in TOP_STR_FIELDS:
        v = doc[key]
        if not isinstance(v, str):
            raise invalid("%s must be a string" % key, key)
        if len(v) == 0:
            raise invalid("%s must be a non-empty string" % key, key)
        if len(v) > 200:
            raise invalid("%s must be at most 200 characters" % key, key)

    validate_metrics(doc["metrics"], invalid)

    if "branch" in doc:
        doc["branch"] = normalize_branch(doc["branch"], invalid)

    status = doc.get("status", "finalized")
    if not isinstance(status, str) or status not in STATUSES:
        raise invalid("status must be one of in_progress, finalized", "status")

    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")
    validate_steps(traj, "trajectory", invalid, None, None)
    if status == "finalized":
        validate_complete(traj, "trajectory", invalid)
    return dt


def normalize_branch(v, err, path="branch"):
    if v is None:
        return None
    if not isinstance(v, str):
        raise err("branch must be a string", path)
    v = v.strip()
    if len(v) > 64:
        raise err("branch must be at most 64 characters", path)
    return v or None


def validate_metrics(metrics, err):
    if not isinstance(metrics, dict):
        raise err("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise err("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        path = "metrics.%s" % k
        if len(k) == 0:
            raise err("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise err("metrics keys must be at most 64 characters", path)
        if not isinstance(v, (str, int, float, bool)) or v is None:
            raise err("metrics values must be string, number, or boolean", path)


def last_totals(traj):
    prev_out = prev_cost = None
    for step in traj:
        if step["role"] == "assistant":
            prev_out, prev_cost = step["output_tokens"], step["cost"]
    return prev_out, prev_cost


def validate_steps(traj, name, err, prev_out, prev_cost):
    for i, step in enumerate(traj):
        base = "%s[%d]" % (name, i)
        if not isinstance(step, dict):
            raise err("step must be an object", base)
        for key in step:
            if key not in STEP_FIELDS:
                raise err("unknown step field '%s'" % key, "%s.%s" % (base, key))
        for key in ("role", "content"):
            if key not in step:
                raise err("%s is required" % key, "%s.%s" % (base, key))
        role = step["role"]
        if not isinstance(role, str) or role not in ROLES:
            raise err("role must be one of user, system, assistant, environment",
                      base + ".role")
        for key in ("input_tokens", "output_tokens", "cost"):
            if key not in step:
                if role == "assistant":
                    raise err("%s is required" % key, "%s.%s" % (base, key))
                step[key] = None
        content = step["content"]
        if not isinstance(content, str):
            raise err("content must be a string", base + ".content")
        if len(content) == 0:
            raise err("content must be a non-empty string", base + ".content")
        if len(content) > 50000:
            raise err("content must be at most 50000 characters", base + ".content")

        if role == "assistant":
            for key in ("input_tokens", "output_tokens"):
                v = step[key]
                if v is None:
                    raise err("assistant.%s must not be null" % key, "%s.%s" % (base, key))
                if not is_int(v):
                    raise err("assistant.%s must be an integer" % key, "%s.%s" % (base, key))
                if v < 0:
                    raise err("assistant.%s must be >= 0" % key, "%s.%s" % (base, key))
            c = step["cost"]
            if c is None:
                raise err("assistant.cost must not be null", base + ".cost")
            if not is_number(c):
                raise err("assistant.cost must be a number", base + ".cost")
            if c < 0:
                raise err("assistant.cost must be >= 0", base + ".cost")
            out = step["output_tokens"]
            if prev_out is not None and out < prev_out:
                raise err("assistant.output_tokens must be cumulative and non-decreasing "
                          "across assistant steps", base + ".output_tokens")
            if prev_cost is not None and c < prev_cost:
                raise err("assistant.cost must be cumulative and non-decreasing "
                          "across assistant steps", base + ".cost")
            prev_out, prev_cost = out, c
        else:
            for key in ("input_tokens", "output_tokens", "cost"):
                if step[key] is not None:
                    raise err("%s must be null for non-assistant steps" % key,
                              "%s.%s" % (base, key))


def validate_complete(traj, name, err):
    """A finalized trajectory must not end with an assistant step."""
    if not traj:
        raise err("%s must contain at least one step" % name, name)
    if traj[-1].get("role") == "assistant":
        raise err("a finalized trajectory must not end with an assistant step",
                  "%s[%d].role" % (name, len(traj) - 1))


def env_active_version(name):
    env = ENVIRONMENTS.get(name)
    return env["active"] if env else None


def env_grammar(name, version):
    env = ENVIRONMENTS.get(name)
    if env is None or version is None or not 1 <= version <= len(env["versions"]):
        return None
    return env["versions"][version - 1]["compiled"]


def parse_tool_calls(traj, compiled):
    calls = []
    if compiled is None:
        return calls
    for i, step in enumerate(traj):
        if step.get("role") != "assistant":
            continue
        content = step.get("content")
        if not isinstance(content, str):
            continue
        try:
            found = compiled.extract(content)
        except Exception:
            found = []
        for start, end, name, args in found:
            calls.append({"step_index": i, "name": name, "args_raw": args,
                          "span": {"start": start, "end": end}})
    return calls


def apply_parse(rec, version):
    """Set environment_version and derived tool calls on a record (caller
    holds STORE_LOCK or owns the record exclusively)."""
    compiled = env_grammar(rec["record"]["environment"], version)
    if compiled is None:
        version = None
    calls = parse_tool_calls(rec["record"]["trajectory"], compiled)
    rec["environment_version"] = version
    rec["derived"]["tool_calls"] = calls
    rec["derived"]["tool_call_count"] = len(calls)


def new_wd_info():
    return {"states": {}, "logs": [], "current": tp.WD(), "version": None}


def active_toolpack(name):
    env = TOOLPACKS.get(name)
    if env is None or env["active"] is None:
        return None, None
    return env["active"], env["versions"][env["active"] - 1]


def run_execution(rec, wd_info, start_index):
    """Execute assistant steps with index >= start_index using the active
    toolpack (if any). Returns an updated wd_info (new object) or the
    original one when nothing executes. Raises 422 on limit violations."""
    traj = rec["record"]["trajectory"]
    steps = [i for i in range(start_index, len(traj)) if traj[i]["role"] == "assistant"]
    with STORE_LOCK:
        version, pack = active_toolpack(rec["record"]["environment"])
    if pack is None or not steps:
        return wd_info
    try:
        states, logs, cur = tp.execute_steps(traj, rec["derived"].get("tool_calls", []),
                                             steps, wd_info["current"], pack)
    except tp.LimitExceeded as e:
        raise failed(str(e), e.field)
    new_states = dict(wd_info["states"])
    new_states.update(states)
    return {"states": new_states, "logs": wd_info["logs"] + logs, "current": cur,
            "version": version}


def fork_base_wd(parent, up):
    pwd = parent.get("wd") or new_wd_info()
    pstates = {si: w for si, w in pwd["states"].items() if si <= up}
    return {"states": pstates,
            "logs": [copy.deepcopy(e) for e in pwd["logs"] if e["step_index"] <= up],
            "current": pstates[max(pstates)] if pstates else tp.WD(),
            "version": pwd["version"] if pstates else None}


def reexecute(rec):
    """Re-run execution for a re-parsed trajectory (only when a toolpack is
    active). Forks restart from their parent's snapshot. Caller holds
    STORE_LOCK; records are processed in creation order so parents are
    refreshed before their forks."""
    version, pack = active_toolpack(rec["record"]["environment"])
    if pack is None:
        return
    lin = rec["lineage"]
    parent = STORE.get(lin["parent_id"]) if lin.get("parent_id") else None
    if parent is not None and lin.get("forked_from_step") is not None:
        up = lin["forked_from_step"]
        base, start = fork_base_wd(parent, up), up + 1
    else:
        base, start = new_wd_info(), 0
    try:
        rec["wd"] = run_execution(rec, base, start)
    except ApiError:
        pass


def wd_view(rec):
    info = rec.get("wd") or new_wd_info()
    states = [{"step_index": si, "after_hash": w.after_hash(), "files": w.listing()}
              for si, w in sorted(info["states"].items())]
    return ({"step_states": states, "active_toolpack_version": info["version"]},
            copy.deepcopy(info["logs"]))


def derive(doc):
    final_out = 0
    final_cost = 0
    for step in doc["trajectory"]:
        if step["role"] == "assistant":
            final_out = step["output_tokens"]
            final_cost = step["cost"]
    return {"steps": len(doc["trajectory"]), "final_output_tokens": final_out,
            "final_cost": final_cost}


# ---------------------------------------------------------------- queries

def single_param(params, name):
    vals = params.get(name)
    if vals is None:
        return None
    if len(vals) > 1:
        raise bad_query("%s must be specified at most once" % name, name)
    return vals[0]


def parse_filters(params):
    f = {}
    for key in TOP_STR_FIELDS:
        v = single_param(params, key)
        if v is not None:
            f[key] = v
    for key in ("start", "end"):
        v = single_param(params, key)
        if v is not None:
            dt = parse_utc(v)
            if dt is None:
                raise bad_query("%s must be an ISO-8601 UTC timestamp ending with 'Z'" % key, key)
            f[key] = dt
    if "start" in f and "end" in f and f["start"] > f["end"]:
        raise bad_query("start must not be after end", "start")
    q = single_param(params, "q")
    if q is not None:
        f["q"] = q.lower()
    st = single_param(params, "status")
    if st is not None:
        if st not in STATUSES:
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = st
    pid = single_param(params, "parent_id")
    if pid is not None:
        try:
            if len(pid) != 36 or str(uuid.UUID(pid)) != pid.lower():
                raise ValueError
        except ValueError:
            raise bad_query("parent_id must be a UUID", "parent_id")
        f["parent_id"] = pid.lower()
    hp = single_param(params, "has_parent")
    if hp is not None:
        hl = hp.strip().lower()
        if hl not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = hl == "true"
    ht = single_param(params, "has_tools")
    if ht is not None:
        hl = ht.strip().lower()
        if hl not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = hl == "true"
    tn = single_param(params, "tool_name")
    if tn is not None:
        f["tool_name"] = tn
    ev = single_param(params, "env_version")
    if ev is not None:
        if not re.fullmatch(r"\s*[+-]?\d+\s*", ev):
            raise bad_query("env_version must be an integer", "env_version")
        f["env_version"] = int(ev)
    tv = single_param(params, "toolpack_version")
    if tv is not None:
        if not re.fullmatch(r"\s*[+-]?\d+\s*", tv):
            raise bad_query("toolpack_version must be an integer", "toolpack_version")
        f["toolpack_version"] = int(tv)
    return f


def matches(rec, f):
    doc = rec["record"]
    for key in TOP_STR_FIELDS:
        if key in f and doc[key] != f[key]:
            return False
    if "start" in f and rec["dt"] < f["start"]:
        return False
    if "end" in f and rec["dt"] >= f["end"]:
        return False
    if "status" in f and rec["status"] != f["status"]:
        return False
    lin = rec.get("lineage") or {}
    if "parent_id" in f and lin.get("parent_id") != f["parent_id"]:
        return False
    if "has_parent" in f and (lin.get("parent_id") is not None) != f["has_parent"]:
        return False
    d = rec["derived"]
    if "has_tools" in f and (d.get("tool_call_count", 0) > 0) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(c["name"] == f["tool_name"]
                                    for c in d.get("tool_calls", ())):
        return False
    if "env_version" in f and rec.get("environment_version") != f["env_version"]:
        return False
    if "toolpack_version" in f and \
            (rec.get("wd") or {}).get("version") != f["toolpack_version"]:
        return False
    if "q" in f:
        q = f["q"]
        if q not in doc["task"].lower() and not any(
                q in s["content"].lower() for s in doc["trajectory"]):
            return False
    return True


def filtered_records(f):
    with STORE_LOCK:
        recs = list(STORE.values())
    return [r for r in recs if matches(r, f)]


def summary(rec):
    doc = rec["record"]
    d = rec["derived"]
    return {
        "id": rec["id"], "date": doc["date"], "task": doc["task"],
        "environment": doc["environment"], "model": doc["model"],
        "framework": doc["framework"], "metrics": doc["metrics"],
        "steps": d["steps"], "final_output_tokens": d["final_output_tokens"],
        "final_cost": d["final_cost"],
        "status": rec["status"], "rev": rec["rev"],
        "lineage": dict(rec["lineage"]),
        "environment_version": rec.get("environment_version"),
        "tool_call_count": d.get("tool_call_count", 0),
        "toolpack_version": (rec.get("wd") or {}).get("version"),
    }


def encode_cursor(offset):
    raw = json.dumps({"offset": offset}, separators=(",", ":")).encode()
    return base64.b64encode(raw).decode()


def decode_cursor(cur):
    try:
        padded = cur + "=" * (-len(cur) % 4)
        try:
            raw = base64.b64decode(padded, validate=True)
        except binascii.Error:
            raw = base64.urlsafe_b64decode(padded)
        obj = json.loads(raw.decode("utf-8"))
        off = obj["offset"]
        if not is_int(off) or off < 0:
            raise ValueError
        return off
    except Exception:
        raise bad_query("cursor is invalid", "cursor")


def search(params):
    f = parse_filters(params)
    limit_s = single_param(params, "limit")
    limit = 50
    if limit_s is not None:
        if not re.fullmatch(r"\d+", limit_s.strip() if limit_s else ""):
            raise bad_query("limit must be an integer between 1 and 100", "limit")
        limit = int(limit_s)
        if limit < 1 or limit > 100:
            raise bad_query("limit must be an integer between 1 and 100", "limit")
    offset = 0
    cur = single_param(params, "cursor")
    if cur is not None and cur != "":
        offset = decode_cursor(cur)
    recs = filtered_records(f)
    recs.sort(key=lambda r: r["id"])
    recs.sort(key=lambda r: r["dt"], reverse=True)
    page = recs[offset:offset + limit]
    nxt = encode_cursor(offset + limit) if offset + limit < len(recs) else None
    return {"items": [summary(r) for r in page], "next_cursor": nxt}


def bucket_start(dt, window):
    if window == "day":
        b = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    elif window == "week":
        b = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc) - timedelta(days=dt.weekday())
    elif window == "month":
        b = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
    else:
        return None
    return fmt_utc(b)


def report(params):
    group_by = single_param(params, "group_by")
    if group_by is None or group_by == "":
        group_by = "none"
    if group_by not in ("task", "model", "environment", "none"):
        raise bad_query("group_by must be one of task, model, environment, none", "group_by")
    window = single_param(params, "window")
    if window is None or window == "":
        window = "none"
    if window not in ("day", "week", "month", "none"):
        raise bad_query("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    recs = filtered_records(f)

    groups = {}
    for r in recs:
        b = bucket_start(r["dt"], window) if window != "none" else None
        g = r["record"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(r)

    if group_by == "none" and window == "none" and not groups:
        groups[(None, None)] = []

    rows = []
    for (b, g), rs in groups.items():
        n = len(rs)
        costs = [r["derived"]["final_cost"] for r in rs]
        if all(is_int(c) for c in costs):
            sum_cost = sum(costs)
        else:
            sum_cost = float(sum((Decimal(repr(c)) for c in costs), Decimal(0)))
        avg_steps = round3(sum(r["derived"]["steps"] for r in rs) / n) if n else 0.0
        avg_out = round3(sum(r["derived"]["final_output_tokens"] for r in rs) / n) if n else 0.0
        rows.append({
            "bucket": b,
            "group": {group_by: g} if group_by != "none" else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": avg_steps,
            "avg_output_tokens": avg_out,
        })

    rows.sort(key=lambda row: (
        row["bucket"] is None, row["bucket"] or "",
        "" if row["group"] is None else row["group"][group_by],
        row["count_runs"], row["sum_cost"]))
    return {"rows": rows}


# ---------------------------------------------------------------- HTTP

UUID_RE = re.compile(r"^[0-9a-fA-F-]{1,64}$")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentTrajectoriesAPI/1.0"

    def log_message(self, fmt, *args):  # silence
        pass

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error_json(self, err):
        self.send_json(err.status, {"error": {"code": err.code, "message": err.message,
                                              "field_path": err.field_path}})
        pending = getattr(self, "_pending_drain", None)
        if pending:
            self._pending_drain = None
            self._linger_drain(pending)

    def _dispatch(self, method):
        try:
            parts = urlsplit(self.path)
            path = parts.path
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/")
            params = parse_qs(parts.query, keep_blank_values=True)
            segs = [s for s in path.split("/") if s]
            self.route(method, segs, params)
        except ApiError as e:
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", "internal error: %s" % e))

    def route(self, method, segs, params):
        if len(segs) in (3, 5) and segs[0] == "environments" and segs[2] == "toolpacks" and \
                (len(segs) == 3 or segs[4] == "activate"):
            name = unquote(segs[1])
            if len(segs) == 5:
                if method != "POST":
                    self._drain()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                self._drain()
                return self.send_json(200, activate_toolpack(name, segs[3]))
            if method == "POST":
                return self.upload_toolpack(name, params)
            if method == "GET":
                return self.send_json(200, list_toolpacks(name))
            self._drain()
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if len(segs) == 3 and segs[0] == "trajectories" and segs[2] == "files":
            if method != "GET":
                self._drain()
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            return self.get_file(segs[1], params)
        if len(segs) == 3 and segs[0] == "environments" and segs[2] == "versions":
            name = unquote(segs[1])
            if method == "POST":
                return self.upload_grammar(name)
            if method == "GET":
                return self.send_json(200, list_versions(name))
            self._drain()
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if segs == ["trajectories"]:
            if method == "POST":
                return self.create()
            if method == "GET":
                return self.send_json(200, search(params))
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if len(segs) == 3 and segs[0] == "trajectories" and segs[2] in ("steps", "finalize", "fork"):
            if method != "POST":
                self._drain()
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if segs[2] == "steps":
                return self.append_steps(segs[1])
            if segs[2] == "fork":
                return self.fork(segs[1])
            return self.finalize(segs[1])
        if len(segs) in (2, 3) and segs[0] == "trajectories" and \
                (len(segs) == 2 or segs[2] == "totals"):
            if method != "GET":
                self._drain()
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            with STORE_LOCK:
                rec = STORE.get(segs[1])
            if rec is None:
                raise ApiError(404, "NOT_FOUND", "trajectory not found")
            if len(segs) == 2:
                with STORE_LOCK:
                    snap = dict(rec["record"])
                    snap["trajectory"] = list(snap["trajectory"])
                    der = dict(rec["derived"])
                    der["tool_calls"] = copy.deepcopy(der.get("tool_calls", []))
                    der.setdefault("tool_call_count", 0)
                    der["wd"], der["exec_log"] = wd_view(rec)
                    resp = {"id": rec["id"], "record": snap,
                            "derived": der,
                            "environment": rec["record"]["environment"],
                            "environment_version": rec.get("environment_version"),
                            "status": rec["status"], "rev": rec["rev"],
                            "lineage": dict(rec["lineage"]),
                            "created_at": rec["created_at"]}
                return self.send_json(200, resp)
            return self.send_json(200, {"id": rec["id"], "running_totals": totals(rec)})
        if segs == ["reports"]:
            if method != "GET":
                self._drain()
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            return self.send_json(200, report(params))
        self._drain()
        raise ApiError(404, "NOT_FOUND", "resource not found")

    def _drain(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= MAX_PAYLOAD:
            self.rfile.read(n)
        elif n > MAX_PAYLOAD:
            self.close_connection = True
            self._pending_drain = n

    def read_body(self, limit=MAX_PAYLOAD, too_large=None):
        """Read the request body; returns bytes, or None if a response was sent."""
        cl = self.headers.get("Content-Length")
        length = None
        if cl is not None:
            try:
                length = int(cl)
                if length < 0:
                    raise ValueError
            except ValueError:
                self.close_connection = True
                raise invalid("invalid Content-Length header")
        if length is not None and length > limit:
            self._reject_too_large(length, too_large)
            return

        if length is not None:
            body = self.rfile.read(length) if length else b""
        elif (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            body = self._read_chunked(limit, too_large)
            if body is None:
                return
        else:
            body = b""
        if len(body) > limit:
            raise too_large or ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        return body

    def check_json_ctype(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")

    @staticmethod
    def parse_json(body):
        try:
            return json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise invalid("request body must be valid JSON")

    def create(self):
        body = self.read_body()
        if body is None:
            return
        self.check_json_ctype()
        doc = self.parse_json(body)

        dt = validate_trajectory(doc)
        status = doc.get("status", "finalized")
        d = derive(doc)
        rid = str(uuid.uuid4())
        created = fmt_utc(datetime.now(timezone.utc))
        rec = {"id": rid, "record": doc, "derived": d, "dt": dt, "created_at": created,
               "status": status, "rev": 1, "updated_at": created,
               "lineage": {"parent_id": None, "parent_rev": None,
                           "forked_from_step": None, "branch": doc.get("branch")}}
        with STORE_LOCK:
            apply_parse(rec, env_active_version(doc["environment"]))
        rec["wd"] = run_execution(rec, new_wd_info(), 0)
        with STORE_LOCK:
            STORE[rid] = rec
        resp = summary(rec)
        resp["created_at"] = created
        self.send_json(201, resp)

    def check_rev(self, rec):
        raw = self.headers.get("If-Match")
        ok = False
        if raw is not None:
            v = raw.strip()
            m = re.fullmatch(r'(?:W/)?"(\d+)"', v)
            ok = m is not None and int(m.group(1)) == rec["rev"]
        if not ok:
            raise ApiError(409, "REV_CONFLICT",
                           "rev mismatch; fetch latest trajectory and retry")

    @staticmethod
    def check_mutable(rec):
        if rec["status"] != "in_progress":
            raise ApiError(409, "ALREADY_FINALIZED",
                           "trajectory is finalized and cannot be mutated")

    def lookup(self, rid):
        with STORE_LOCK:
            rec = STORE.get(rid)
        if rec is None:
            self._drain()
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        return rec

    def append_steps(self, rid):
        rec = self.lookup(rid)
        body = self.read_body()
        if body is None:
            return
        self.check_json_ctype()
        self.check_rev(rec)
        self.check_mutable(rec)
        doc = self.parse_json(body)
        if not isinstance(doc, dict):
            raise failed("request body must be a JSON object")
        for key in doc:
            if key != "steps":
                raise failed("unknown field '%s'" % key, key)
        steps = doc.get("steps")
        if steps is None and "steps" not in doc:
            raise failed("steps is required", "steps")
        if not isinstance(steps, list):
            raise failed("steps must be an array", "steps")
        if not 1 <= len(steps) <= 100:
            raise failed("steps must contain between 1 and 100 steps", "steps")
        with STORE_LOCK:
            self.check_rev(rec)
            self.check_mutable(rec)
            traj = rec["record"]["trajectory"]
            prev_out, prev_cost = last_totals(traj)
            validate_steps(steps, "steps", failed, prev_out, prev_cost)
            old_len = len(traj)
            new_doc = dict(rec["record"])
            new_doc["trajectory"] = traj + steps
            tmp = {"record": new_doc, "derived": derive(new_doc)}
            ver = rec.get("environment_version")
            if ver is None:
                ver = env_active_version(rec["record"]["environment"])
            apply_parse(tmp, ver)
            new_wd = run_execution(tmp, rec.get("wd") or new_wd_info(), old_len)
            traj.extend(steps)
            rec["derived"] = tmp["derived"]
            rec["environment_version"] = tmp["environment_version"]
            rec["wd"] = new_wd
            rec["rev"] += 1
            now = fmt_utc(datetime.now(timezone.utc))
            rec["updated_at"] = now
            d = rec["derived"]
            resp = {"id": rec["id"], "status": rec["status"], "rev": rec["rev"],
                    "appended": len(steps), "steps": d["steps"],
                    "final_output_tokens": d["final_output_tokens"],
                    "final_cost": d["final_cost"], "updated_at": now}
        self.send_json(200, resp)

    def finalize(self, rid):
        rec = self.lookup(rid)
        body = self.read_body()
        if body is None:
            return
        has_body = len(body.strip()) > 0
        if has_body:
            self.check_json_ctype()
        self.check_rev(rec)
        self.check_mutable(rec)
        metrics = None
        if has_body:
            doc = self.parse_json(body)
            if not isinstance(doc, dict):
                raise failed("request body must be a JSON object")
            for key in doc:
                if key != "metrics":
                    raise failed("unknown field '%s'" % key, key)
            if doc.get("metrics") is not None:
                metrics = doc["metrics"]
                validate_metrics(metrics, failed)
        with STORE_LOCK:
            self.check_rev(rec)
            self.check_mutable(rec)
            validate_complete(rec["record"]["trajectory"], "trajectory", failed)
            if metrics is not None:
                rec["record"]["metrics"] = metrics
            rec["status"] = "finalized"
            if "status" in rec["record"]:
                rec["record"]["status"] = "finalized"
            rec["rev"] += 1
            now = fmt_utc(datetime.now(timezone.utc))
            rec["updated_at"] = now
            rec["finalized_at"] = now
            d = rec["derived"]
            resp = {"id": rec["id"], "status": "finalized", "rev": rec["rev"],
                    "steps": d["steps"], "final_output_tokens": d["final_output_tokens"],
                    "final_cost": d["final_cost"], "metrics": rec["record"]["metrics"],
                    "finalized_at": now}
        self.send_json(200, resp)

    def fork(self, rid):
        parent = self.lookup(rid)
        body = self.read_body()
        if body is None:
            return
        self.check_json_ctype()
        self.check_rev(parent)
        doc = self.parse_json(body)
        if not isinstance(doc, dict):
            raise failed("request body must be a JSON object")
        allowed = ("up_to_step", "status", "date", "metrics", "branch", "append") + TOP_STR_FIELDS
        for key in doc:
            if key not in allowed:
                raise failed("unknown field '%s'" % key, key)
        if "up_to_step" not in doc:
            raise failed("up_to_step is required", "up_to_step")
        up = doc["up_to_step"]
        if isinstance(up, float) and up.is_integer():
            up = int(up)
        if not is_int(up):
            raise failed("up_to_step must be an integer", "up_to_step")

        status = doc.get("status")
        if status is None:
            status = "in_progress"
        if not isinstance(status, str) or status not in STATUSES:
            raise failed("status must be one of in_progress, finalized", "status")

        date = doc.get("date")
        if date is None:
            date = fmt_utc(datetime.now(timezone.utc))
            dt = parse_utc(date)
        else:
            if not isinstance(date, str):
                raise failed("date must be an ISO-8601 UTC timestamp string ending with 'Z'",
                             "date")
            dt = parse_utc(date)
            if dt is None:
                raise failed("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
            if dt > datetime.now(timezone.utc):
                raise failed("date must not be in the future", "date")

        overrides = {}
        for key in TOP_STR_FIELDS:
            if key in doc and doc[key] is not None:
                v = doc[key]
                if not isinstance(v, str):
                    raise failed("%s must be a string" % key, key)
                if len(v) == 0:
                    raise failed("%s must be a non-empty string" % key, key)
                if len(v) > 200:
                    raise failed("%s must be at most 200 characters" % key, key)
                overrides[key] = v

        metrics = doc.get("metrics")
        if metrics is None:
            metrics = {}
        validate_metrics(metrics, failed)

        branch = normalize_branch(doc.get("branch"), failed)

        append = doc.get("append")
        if append is None:
            append = []
        if not isinstance(append, list):
            raise failed("append must be an array", "append")
        if len(append) > 100:
            raise failed("append must contain at most 100 steps", "append")
        if status == "finalized" and append:
            raise failed("status 'finalized' is only allowed when append is empty or omitted",
                         "status")

        with STORE_LOCK:
            self.check_rev(parent)
            ptraj = parent["record"]["trajectory"]
            n = len(ptraj)
            if up < 0 or up >= n:
                raise ApiError(422, "INVALID_FORK_POINT",
                               "up_to_step must be within [0, parent.steps-1]", "up_to_step")
            prefix = copy.deepcopy(ptraj[:up + 1])
            pdoc = parent["record"]
            parent_fields = {k: pdoc[k] for k in TOP_STR_FIELDS}
            parent_rev = parent["rev"]
            pwd = parent.get("wd") or new_wd_info()
            pstates = {si: w for si, w in pwd["states"].items() if si <= up}
            fork_wd = {"states": pstates,
                       "logs": [copy.deepcopy(e) for e in pwd["logs"] if e["step_index"] <= up],
                       "current": pstates[max(pstates)] if pstates else tp.WD(),
                       "version": pwd["version"] if pstates else None}

        prev_out, prev_cost = last_totals(prefix)
        validate_steps(append, "append", failed, prev_out, prev_cost)
        traj = prefix + copy.deepcopy(append)

        rec_doc = {"date": date}
        for key in TOP_STR_FIELDS:
            rec_doc[key] = overrides.get(key, parent_fields[key])
        rec_doc["metrics"] = metrics
        rec_doc["status"] = status
        rec_doc["trajectory"] = traj

        new_id = str(uuid.uuid4())
        created = fmt_utc(datetime.now(timezone.utc))
        rec = {"id": new_id, "record": rec_doc, "derived": derive(rec_doc), "dt": dt,
               "created_at": created, "status": status, "rev": 1, "updated_at": created,
               "lineage": {"parent_id": parent["id"], "parent_rev": parent_rev,
                           "forked_from_step": up, "branch": branch}}
        if status == "finalized":
            rec["finalized_at"] = created
        with STORE_LOCK:
            apply_parse(rec, env_active_version(rec_doc["environment"]))
        rec["wd"] = run_execution(rec, fork_wd, len(prefix))
        with STORE_LOCK:
            STORE[new_id] = rec
        resp = summary(rec)
        resp["created_at"] = created
        self.send_json(201, resp)

    def upload_toolpack(self, name, params=None):
        activate = False
        for v in (params or {}).get("activate", []):
            activate = v.strip().lower() in ("", "1", "true", "yes")
        body = self.read_body(tp.MAX_ARCHIVE,
                              ApiError(413, "PAYLOAD_TOO_LARGE", "archive must be at most 10 MB"))
        if body is None:
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/zip", "application/x-zip-compressed",
                         "application/x-zip"):
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/zip")
        try:
            pack = tp.load_toolpack(body)
        except tp.PackError as e:
            raise ApiError(e.status, e.code, e.message, e.field_path)
        created = fmt_utc(datetime.now(timezone.utc))
        with STORE_LOCK:
            env = TOOLPACKS.setdefault(name, {"versions": [], "active": None})
            version = len(env["versions"]) + 1
            d = tp.store_toolpack(pack, name, version)
            env["versions"].append({"version": version, "created_at": created,
                                    "tools": pack["tools"], "dir": d,
                                    "sha256": pack["manifest_sha256"], "len": len(body)})
            if activate:
                env["active"] = version
        resp = {"environment": name, "version": version, "active": bool(activate),
                "created_at": created,
                "manifest_sha256": pack["manifest_sha256"],
                "archive_len": len(body)}
        if activate:
            resp["active_version"] = version
            resp["activated_at"] = created
            return self.send_json(200, resp)
        self.send_json(201, resp)

    def get_file(self, rid, params):
        with STORE_LOCK:
            rec = STORE.get(rid)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        si = single_param(params, "step_index")
        path = single_param(params, "path")
        if si is None or si.strip() == "":
            raise bad_query("step_index is required", "step_index")
        if path is None or path == "":
            raise bad_query("path is required", "path")
        if not re.fullmatch(r"\s*[+-]?\d+\s*", si):
            raise bad_query("step_index must be an integer", "step_index")
        si = int(si)
        with STORE_LOCK:
            traj = rec["record"]["trajectory"]
            if not 0 <= si < len(traj) or traj[si].get("role") != "assistant":
                raise ApiError(404, "NOT_FOUND", "step_index does not reference an assistant step")
            info = rec.get("wd") or new_wd_info()
            if info["version"] is None and not info["states"]:
                raise ApiError(409, "NOT_EXECUTED", "no toolpack executed for this trajectory")
            state = info["states"].get(si)
        if state is None:
            raise ApiError(404, "NOT_FOUND", "no working directory state for that step")
        np = tp.norm_path(path)
        if np is None or np not in state.files:
            raise ApiError(404, "NOT_FOUND", "file not found")
        data = state.files[np]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def upload_grammar(self, name):
        body = self.read_body()
        if body is None:
            return
        self.check_json_ctype()
        doc = self.parse_json(body)
        if not isinstance(doc, dict):
            raise invalid("request body must be a JSON object")
        if "grammar" not in doc or doc["grammar"] is None:
            raise invalid("grammar is required", "grammar")
        grammar = doc["grammar"]
        if not isinstance(grammar, str):
            raise invalid("grammar must be a string", "grammar")
        if len(grammar) == 0:
            raise invalid("grammar must be a non-empty string", "grammar")
        try:
            gbytes = grammar.encode("utf-8")
        except UnicodeEncodeError:
            raise invalid("grammar must be valid UTF-8", "grammar")
        if len(gbytes) > MAX_GRAMMAR_BYTES:
            raise invalid("grammar must be at most 200000 bytes", "grammar")
        activate = doc.get("activate", False)
        if activate is None:
            activate = False
        if not isinstance(activate, bool):
            raise invalid("activate must be a boolean", "activate")
        notes = doc.get("notes")
        if notes is not None:
            if not isinstance(notes, str):
                raise invalid("notes must be a string", "notes")
            if len(notes) > 500:
                raise invalid("notes must be at most 500 characters", "notes")
        try:
            compiled = compile_grammar(grammar)
        except GrammarError as e:
            raise ApiError(422, "INVALID_GRAMMAR", str(e), None)
        except (RecursionError, re.error) as e:
            raise ApiError(422, "INVALID_GRAMMAR", "grammar could not be parsed: %s" % e,
                           None)
        created = fmt_utc(datetime.now(timezone.utc))
        with STORE_LOCK:
            env = ENVIRONMENTS.setdefault(name, {"versions": [], "active": None})
            version = len(env["versions"]) + 1
            entry = {"version": version, "grammar": grammar, "compiled": compiled,
                     "created_at": created, "notes": notes,
                     "sha256": hashlib.sha256(gbytes).hexdigest(), "len": len(gbytes)}
            env["versions"].append(entry)
            if activate:
                prev_active = env["active"]
                try:
                    env["active"] = version
                    staged = []
                    for rec in STORE.values():
                        if rec["record"]["environment"] != name:
                            continue
                        calls = parse_tool_calls(rec["record"]["trajectory"], compiled)
                        staged.append((rec, calls))
                except Exception:
                    env["active"] = prev_active
                    env["versions"].pop()
                    if not env["versions"]:
                        ENVIRONMENTS.pop(name, None)
                    raise ApiError(500, "INTERNAL", "reparse failed")
                for rec, calls in staged:
                    rec["environment_version"] = version
                    rec["derived"]["tool_calls"] = calls
                    rec["derived"]["tool_call_count"] = len(calls)
                for rec, _ in staged:
                    reexecute(rec)
        self.send_json(201, {"environment": name, "version": version,
                             "active": bool(activate), "created_at": created,
                             "grammar_sha256": entry["sha256"],
                             "grammar_len": entry["len"]})

    def _read_chunked(self, limit=MAX_PAYLOAD, too_large=None):
        data = bytearray()
        while True:
            line = self.rfile.readline()
            size = int(line.split(b";")[0].strip() or b"0", 16)
            if size == 0:
                while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                    pass
                break
            data += self.rfile.read(size)
            self.rfile.readline()
            if len(data) > limit:
                self._reject_too_large(None, too_large)
                return None
        return bytes(data)

    def _reject_too_large(self, remaining, err=None):
        """Respond 413 immediately, then discard (bounded in time) any body the
        client may still be sending so it can read the response."""
        self.close_connection = True
        self.send_error_json(err or ApiError(413, "PAYLOAD_TOO_LARGE",
                                             "payload exceeds 5 MB limit"))
        self._linger_drain(remaining)

    def _linger_drain(self, remaining):
        try:
            self.wfile.flush()
        except Exception:
            pass
        cap = 64 * 1024 * 1024 if remaining is None else min(remaining, 64 * 1024 * 1024)
        deadline = time.monotonic() + 5.0
        try:
            self.connection.settimeout(0.5)
            while cap > 0 and time.monotonic() < deadline:
                chunk = self.rfile.read1(min(65536, cap))
                if not chunk:
                    break
                cap -= len(chunk)
        except Exception:
            pass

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


def list_versions(name):
    with STORE_LOCK:
        env = ENVIRONMENTS.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment has no grammar versions")
        items = [{"version": v["version"], "active": v["version"] == env["active"],
                  "created_at": v["created_at"], "notes": v["notes"]}
                 for v in reversed(env["versions"])]
        return {"environment": name, "active_version": env["active"], "items": items}


def list_toolpacks(name):
    with STORE_LOCK:
        env = TOOLPACKS.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment has no toolpacks")
        items = [{"version": v["version"], "active": v["version"] == env["active"],
                  "created_at": v["created_at"]}
                 for v in reversed(env["versions"])]
        return {"environment": name, "active_version": env["active"], "items": items}


def activate_toolpack(name, version_s):
    with STORE_LOCK:
        env = TOOLPACKS.get(name)
        if not re.fullmatch(r"\d+", version_s or ""):
            raise ApiError(404, "NOT_FOUND", "toolpack version not found")
        version = int(version_s)
        if env is None or not 1 <= version <= len(env["versions"]):
            raise ApiError(404, "NOT_FOUND", "toolpack version not found")
        if env["active"] == version:
            raise ApiError(409, "CONFLICT", "toolpack version is already active")
        env["active"] = version
        return {"environment": name, "active_version": version,
                "activated_at": fmt_utc(datetime.now(timezone.utc))}


def totals(rec):
    out = []
    cum_out = 0
    cum_cost = 0.0
    for i, step in enumerate(rec["record"]["trajectory"]):
        if step["role"] == "assistant":
            cum_out = step["output_tokens"]
            cum_cost = step["cost"]
        out.append({"step_index": i, "role": step["role"],
                    "cumulative_output_tokens": cum_out, "cumulative_cost": cum_cost})
    return out


def main():
    ap = argparse.ArgumentParser(description="Agent trajectories API")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    args = ap.parse_args()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    print("READY agent_trajectories_api %s %d" % (args.address, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
