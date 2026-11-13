#!/usr/bin/env python3
"""Agent trajectories REST API (in-memory store)."""
import argparse
import base64
import binascii
import copy
import hashlib
import json
import re
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote

from tool_grammar import compile_grammar, GrammarError
import toolpacks as tp

MAX_PAYLOAD = 5 * 1024 * 1024
ROLES = ("user", "system", "assistant", "environment")
STR_FIELDS = ("task", "environment", "model", "framework")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?Z$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

STORE = {}  # id -> entry
STORE_LOCK = threading.RLock()
ENVS = {}  # environment name -> {"versions": [...], "active": int|None}
MAX_GRAMMAR = 200000
TOOLPACKS = {}  # environment name -> {"versions": [...], "active": int|None}


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(msg, path):
    return ApiError(400, "INVALID_INPUT", msg, path)


def bad_query(msg, path=None):
    return ApiError(400, "INVALID_QUERY", msg, path)


def parse_date(s):
    """Parse ISO-8601 UTC 'Z' timestamp; returns aware datetime or None."""
    if not isinstance(s, str):
        return None
    m = DATE_RE.match(s)
    if not m:
        return None
    y, mo, d, h, mi, se = (int(x) for x in m.groups()[:6])
    frac = m.group(7)
    us = 0
    if frac:
        us = int((frac[1:] + "000000")[:6])
    try:
        return datetime(y, mo, d, h, mi, se, us, tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_dt(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    if isinstance(v, float):
        return v == v and v not in (float("inf"), float("-inf"))
    return False


def check_str(doc, key, maxlen, path):
    if key not in doc:
        raise invalid("%s is required" % key, path)
    v = doc[key]
    if not isinstance(v, str):
        raise invalid("%s must be a string" % key, path)
    if v.strip() == "":
        raise invalid("%s must be a non-empty string" % key, path)
    if len(v) > maxlen:
        raise invalid("%s must be at most %d characters" % (key, maxlen), path)
    return v


def validate(doc):
    if not isinstance(doc, dict):
        raise invalid("request body must be a JSON object", None)

    # date
    if "date" not in doc:
        raise invalid("date is required", "date")
    dt = parse_date(doc["date"])
    if dt is None:
        raise invalid("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
    if dt > datetime.now(timezone.utc):
        raise invalid("date must not be in the future", "date")

    for k in STR_FIELDS:
        check_str(doc, k, 200, k)

    # metrics
    if "metrics" not in doc:
        raise invalid("metrics is required", "metrics")
    validate_metrics(doc["metrics"], invalid)

    # trajectory
    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")
    validate_steps(traj, "trajectory", invalid)
    if "status" in doc and doc["status"] not in ("in_progress", "finalized"):
        raise invalid("status must be one of in_progress, finalized", "status")
    return dt


def validate_metrics(metrics, err):
    if not isinstance(metrics, dict):
        raise err("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise err("metrics must have at most 50 entries", "metrics")
    for mk, mv in metrics.items():
        p = "metrics.%s" % mk
        if mk == "":
            raise err("metrics keys must be non-empty strings", "metrics")
        if len(mk) > 64:
            raise err("metrics keys must be at most 64 characters", p)
        if not (isinstance(mv, (str, bool)) or is_num(mv)):
            raise err("metrics values must be string, number, or boolean", p)


def unprocessable(msg, path):
    return ApiError(422, "VALIDATION_FAILED", msg, path)


def last_totals(steps):
    prev_out = prev_cost = None
    for s in steps:
        if s["role"] == "assistant":
            prev_out, prev_cost = s["output_tokens"], s["cost"]
    return prev_out, prev_cost


def validate_steps(traj, prefix, invalid, prev_out=None, prev_cost=None):
    for i, step in enumerate(traj):
        base = "%s[%d]" % (prefix, i)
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
        if content == "":
            raise invalid("content must be a non-empty string", base + ".content")
        if len(content) > 50000:
            raise invalid("content must be at most 50000 characters", base + ".content")

        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                v = step.get(f)
                if v is None:
                    raise invalid("assistant.%s must be an integer (not null)" % f, "%s.%s" % (base, f))
                if not is_int(v):
                    raise invalid("assistant.%s must be an integer" % f, "%s.%s" % (base, f))
                if v < 0:
                    raise invalid("assistant.%s must be >= 0" % f, "%s.%s" % (base, f))
            c = step.get("cost")
            if c is None:
                raise invalid("assistant.cost must be a number (not null)", base + ".cost")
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
                if step.get(f) is not None:
                    raise invalid("%s.%s must be null for non-assistant steps" % (role, f),
                                  "%s.%s" % (base, f))


def derive(doc):
    out, cost = 0, 0.0
    for s in doc["trajectory"]:
        if s["role"] == "assistant":
            out, cost = s["output_tokens"], s["cost"]
    return {"steps": len(doc["trajectory"]), "final_output_tokens": out, "final_cost": cost,
            "tool_calls": [], "tool_call_count": 0}


def env_grammar(env, version):
    """Must be called with STORE_LOCK held."""
    e = ENVS.get(env)
    if e is None or version is None:
        return None
    for v in e["versions"]:
        if v["version"] == version:
            return v["compiled"]
    return None


def parse_tool_calls(record, compiled):
    calls = []
    if compiled is None:
        return calls
    for i, s in enumerate(record["trajectory"]):
        if s.get("role") != "assistant":
            continue
        try:
            found = compiled.extract(s["content"])
        except Exception:
            found = []
        for bs, be, name, args in found:
            calls.append({"step_index": i, "name": name, "args_raw": args,
                          "span": {"start": bs, "end": be}})
    return calls


def set_tool_calls(derived, calls):
    derived["tool_calls"] = calls
    derived["tool_call_count"] = len(calls)


def parse_entry(entry, mode):
    """Must be called with STORE_LOCK held. mode: 'new' or 'append'."""
    env = entry["record"]["environment"]
    e = ENVS.get(env)
    active = e["active"] if e else None
    if mode == "new":
        entry["environment_version"] = active
    elif entry.get("environment_version") is None:
        entry["environment_version"] = active
    compiled = env_grammar(env, entry["environment_version"])
    set_tool_calls(entry["derived"], parse_tool_calls(entry["record"], compiled))


def wd_empty():
    return {"snaps": {}, "step_states": [], "exec_log": [], "version": None, "last": None}


def attach_wd(entry):
    w = entry.setdefault("wd", wd_empty())
    d = entry["derived"]
    d["wd"] = {"step_states": w["step_states"], "active_toolpack_version": w["version"]}
    d["exec_log"] = w["exec_log"]


def active_toolpack(env):
    """Must be called with STORE_LOCK held."""
    e = TOOLPACKS.get(env)
    if e is None or e["active"] is None:
        return None
    for v in e["versions"]:
        if v["version"] == e["active"]:
            return v
    return None


def fork_base(parent, ups):
    """Must be called with STORE_LOCK held. WD inherited by a fork at step ups."""
    pw = parent.get("wd") or wd_empty()
    snaps = {k: v for k, v in pw["snaps"].items() if k <= ups}
    return {"snaps": snaps,
            "step_states": copy.deepcopy([s for s in pw["step_states"] if s["step_index"] <= ups]),
            "exec_log": copy.deepcopy([l for l in pw["exec_log"] if l["step_index"] <= ups]),
            "version": pw["version"] if snaps else None,
            "last": snaps[max(snaps)] if snaps else None}


def run_execution(record, calls, start_step, base, toolpack):
    """Execute steps >= start_step on top of base wd. Returns new wd dict (base untouched).

    Raises ApiError(422) on resource limit violations."""
    if toolpack is None:
        return base
    base_state = base["last"] or tp.empty_state()
    try:
        snaps, states, logs, last = tp.execute_steps(record, calls, start_step, base_state, toolpack)
    except tp.LimitError as e:
        raise unprocessable(e.message, e.field_path)
    if not snaps and not logs:
        return base
    new_snaps = dict(base["snaps"])
    new_snaps.update(snaps)
    return {"snaps": new_snaps,
            "step_states": [s for s in base["step_states"] if s["step_index"] < start_step] + states,
            "exec_log": [l for l in base["exec_log"] if l["step_index"] < start_step] + logs,
            "version": toolpack["version"],
            "last": last}


def summary(entry, with_created=False):
    doc = entry["record"]
    d = entry["derived"]
    res = {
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
        "status": entry["status"],
        "rev": entry["rev"],
        "environment_version": entry.get("environment_version"),
        "tool_call_count": d.get("tool_call_count", 0),
        "toolpack_version": (entry.get("wd") or {}).get("version"),
    }
    if with_created:
        res["created_at"] = entry["created_at"]
    res["lineage"] = dict(entry.get("lineage") or ROOT_LINEAGE)
    return res


ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}


# ---------------- query handling ----------------

def single(params, name):
    vals = params.get(name)
    if vals is None:
        return None
    return vals[-1]


def parse_filters(params):
    f = {}
    for k in ("task", "environment", "model", "framework", "q"):
        v = single(params, k)
        if v is not None:
            f[k] = v
    for k in ("start", "end"):
        v = single(params, k)
        if v is not None:
            dt = parse_date(v)
            if dt is None:
                raise bad_query("%s must be an ISO-8601 UTC timestamp ending with 'Z'" % k, k)
            f[k] = dt
    st = single(params, "status")
    if st is not None and st != "":
        if st not in ("in_progress", "finalized"):
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = st
    pid = single(params, "parent_id")
    if pid is not None and pid != "":
        f["parent_id"] = pid
    hp = single(params, "has_parent")
    if hp is not None and hp != "":
        hl = hp.strip().lower()
        if hl not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = hl == "true"
    ht = single(params, "has_tools")
    if ht is not None and ht != "":
        hl = ht.strip().lower()
        if hl not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = hl == "true"
    tn = single(params, "tool_name")
    if tn is not None and tn != "":
        f["tool_name"] = tn
    ev = single(params, "env_version")
    if ev is not None and ev != "":
        if not re.match(r"^\d+$", ev.strip()):
            raise bad_query("env_version must be an integer", "env_version")
        f["env_version"] = int(ev.strip())
    tv = single(params, "toolpack_version")
    if tv is not None and tv != "":
        if not re.match(r"^\d+$", tv.strip()):
            raise bad_query("toolpack_version must be an integer", "toolpack_version")
        f["toolpack_version"] = int(tv.strip())
    if "start" in f and "end" in f and f["start"] > f["end"]:
        raise bad_query("start must be <= end", "start")
    return f


def matches(entry, f):
    doc = entry["record"]
    for k in ("task", "environment", "model", "framework"):
        if k in f and doc[k] != f[k]:
            return False
    if "status" in f and entry["status"] != f["status"]:
        return False
    lin = entry.get("lineage") or ROOT_LINEAGE
    if "parent_id" in f and lin["parent_id"] != f["parent_id"]:
        return False
    if "has_parent" in f and (lin["parent_id"] is not None) != f["has_parent"]:
        return False
    d = entry["derived"]
    if "has_tools" in f and (d.get("tool_call_count", 0) > 0) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(c["name"] == f["tool_name"] for c in d.get("tool_calls", ())):
        return False
    if "env_version" in f and entry.get("environment_version") != f["env_version"]:
        return False
    if "toolpack_version" in f and (entry.get("wd") or {}).get("version") != f["toolpack_version"]:
        return False
    if "start" in f and entry["dt"] < f["start"]:
        return False
    if "end" in f and entry["dt"] >= f["end"]:
        return False
    if "q" in f and f["q"] != "":
        q = f["q"].lower()
        if q not in doc["task"].lower() and not any(
                q in s["content"].lower() for s in doc["trajectory"]):
            return False
    return True


def filtered(f):
    with STORE_LOCK:
        entries = list(STORE.values())
    return [e for e in entries if matches(e, f)]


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
    lv = single(params, "limit")
    if lv is not None:
        if not re.match(r"^\d+$", lv.strip()):
            raise bad_query("limit must be an integer between 1 and 100", "limit")
        limit = int(lv.strip())
        if limit < 1 or limit > 100:
            raise bad_query("limit must be an integer between 1 and 100", "limit")
    offset = 0
    cv = single(params, "cursor")
    if cv is not None and cv != "":
        offset = decode_cursor(cv)
    items = filtered(f)
    items.sort(key=lambda e: e["id"])
    items.sort(key=lambda e: e["dt"], reverse=True)
    page = items[offset:offset + limit]
    nxt = encode_cursor(offset + limit) if offset + limit < len(items) else None
    return {"items": [summary(e) for e in page], "next_cursor": nxt}


def bucket_start(dt, window):
    d = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    if window == "day":
        return d
    if window == "week":
        return d - timedelta(days=d.weekday())
    if window == "month":
        return d.replace(day=1)
    return None


def round3(x):
    return float(Decimal(repr(x) if isinstance(x, float) else str(x)).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP))


def to_dec(x):
    return Decimal(repr(x)) if isinstance(x, float) else Decimal(x)


def dec_to_num(d, all_int):
    if all_int:
        return int(d)
    return float(d)


def aggregate(entries):
    n = len(entries)
    costs = [e["derived"]["final_cost"] for e in entries]
    total = sum((to_dec(c) for c in costs), Decimal(0))
    all_int = all(is_int(c) for c in costs) and n > 0
    sum_cost = dec_to_num(total, all_int)
    if n == 0:
        return {"count_runs": 0, "sum_cost": 0, "avg_steps": 0.0, "avg_output_tokens": 0.0}
    steps = sum(e["derived"]["steps"] for e in entries)
    outs = sum(e["derived"]["final_output_tokens"] for e in entries)
    avg_steps = float((Decimal(steps) / Decimal(n)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
    avg_out = float((Decimal(outs) / Decimal(n)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
    return {"count_runs": n, "sum_cost": sum_cost, "avg_steps": avg_steps, "avg_output_tokens": avg_out}


def report(params):
    group_by = single(params, "group_by")
    if group_by is None or group_by == "":
        group_by = "none"
    if group_by not in ("task", "model", "environment", "none"):
        raise bad_query("group_by must be one of task, model, environment, none", "group_by")
    window = single(params, "window")
    if window is None or window == "":
        window = "none"
    if window not in ("day", "week", "month", "none"):
        raise bad_query("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    entries = filtered(f)

    if group_by == "none" and window == "none":
        row = {"bucket": None, "group": None}
        row.update(aggregate(entries))
        return {"rows": [row]}

    groups = {}
    for e in entries:
        b = bucket_start(e["dt"], window) if window != "none" else None
        g = e["record"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(e)
    rows = []
    for (b, g), es in groups.items():
        row = {"bucket": fmt_dt(b) if b is not None else None,
               "group": {group_by: g} if g is not None else None}
        row.update(aggregate(es))
        rows.append((b, g, row))

    def key(t):
        b, g, row = t
        return (b is None, b or datetime.min.replace(tzinfo=timezone.utc), g or "",
                row["count_runs"], row["sum_cost"])
    rows.sort(key=key)
    return {"rows": [r for _, _, r in rows]}


# ---------------- HTTP layer ----------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentTrajectoriesAPI/1.0"

    def log_message(self, fmt, *args):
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

    def dispatch(self, method):
        try:
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/") or "/"
            params = parse_qs(parts.query, keep_blank_values=True)
            segs = [unquote(s) for s in path.strip("/").split("/")] if path != "/" else []
            if segs == ["trajectories"]:
                if method == "POST":
                    return self.create()
                if method == "GET":
                    return self.send_json(200, search(params))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if len(segs) == 3 and segs[0] == "trajectories" and segs[2] in ("steps", "finalize", "fork"):
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                if segs[2] == "steps":
                    return self.append_steps(segs[1])
                if segs[2] == "fork":
                    return self.fork(segs[1])
                return self.finalize(segs[1])
            if len(segs) == 3 and segs[0] == "trajectories" and segs[2] == "files":
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.get_file(segs[1], params)
            if len(segs) == 3 and segs[0] == "environments" and segs[2] == "toolpacks" and segs[1] != "":
                if method == "POST":
                    return self.upload_toolpack(segs[1])
                if method == "GET":
                    return self.send_json(200, list_toolpacks(segs[1]))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if (len(segs) == 5 and segs[0] == "environments" and segs[2] == "toolpacks"
                    and segs[4] == "activate"):
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.send_json(200, activate_toolpack(segs[1], segs[3]))
            if len(segs) in (2, 3) and segs[0] == "trajectories" and (len(segs) == 2 or segs[2] == "totals"):
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                with STORE_LOCK:
                    entry = STORE.get(segs[1])
                if entry is None:
                    raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
                with STORE_LOCK:
                    if len(segs) == 2:
                        out = copy.deepcopy({"id": entry["id"], "record": entry["record"],
                                             "derived": entry["derived"],
                                             "status": entry["status"], "rev": entry["rev"],
                                             "created_at": entry["created_at"],
                                             "updated_at": entry["updated_at"],
                                             "lineage": entry.get("lineage") or ROOT_LINEAGE,
                                             "environment_version": entry.get("environment_version")})
                    else:
                        out = totals(entry)
                return self.send_json(200, out)
            if len(segs) == 3 and segs[0] == "environments" and segs[2] == "versions" and segs[1] != "":
                if method == "POST":
                    return self.upload_grammar(segs[1])
                if method == "GET":
                    return self.send_json(200, list_versions(segs[1]))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if segs == ["reports"]:
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.send_json(200, report(params))
            raise ApiError(404, "NOT_FOUND", "resource not found")
        except ApiError as e:
            self.drain()
            self.send_error_json(e)
        except ReparseError:
            self.drain()
            self.send_error_json(ApiError(500, "INTERNAL", "reparse failed"))
        except Exception as e:  # pragma: no cover
            self.drain()
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", "internal error: %s" % e))

    def drain(self):
        if getattr(self, "_body_read", True):
            return
        self._body_read = True
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > 64 * 1024 * 1024:
            self.close_connection = True
            return
        try:
            while n > 0:
                chunk = self.rfile.read(min(n, 1 << 20))
                if not chunk:
                    break
                n -= len(chunk)
        except Exception:
            self.close_connection = True

    def create(self):
        self._body_read = False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        cl = self.headers.get("Content-Length")
        if cl is None:
            raise invalid("Content-Length header is required", None)
        try:
            n = int(cl)
        except ValueError:
            raise invalid("invalid Content-Length", None)
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(n) if n > 0 else b""
        self._body_read = True
        try:
            doc = json.loads(raw.decode("utf-8"))
        except Exception:
            raise invalid("request body must be valid JSON", None)
        dt = validate(doc)
        record = copy.deepcopy(doc)
        status = record.get("status", "finalized")
        record["status"] = status
        tid = str(uuid.uuid4())
        now = fmt_dt(datetime.now(timezone.utc))
        entry = {
            "id": tid,
            "record": record,
            "dt": dt,
            "derived": derive(record),
            "created_at": now,
            "updated_at": now,
            "status": status,
            "rev": 1,
            "lineage": dict(ROOT_LINEAGE),
        }
        with STORE_LOCK:
            parse_entry(entry, "new")
            toolpack = active_toolpack(record["environment"])
            calls = list(entry["derived"]["tool_calls"])
        entry["wd"] = run_execution(record, calls, 0, wd_empty(), toolpack)
        attach_wd(entry)
        with STORE_LOCK:
            STORE[tid] = entry
            res = summary(entry, with_created=True)
        self.send_json(201, res)

    def fork(self, pid):
        parent = self.get_entry(pid)
        _, body = self.read_body(required=True)
        with STORE_LOCK:
            rev = self.if_match_rev()
            if rev is None or rev != parent["rev"]:
                raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")
            if not isinstance(body, dict):
                raise unprocessable("request body must be a JSON object", None)
            ptraj = parent["record"]["trajectory"]
            parent_rev = parent["rev"]
            if "up_to_step" not in body:
                raise unprocessable("up_to_step is required", "up_to_step")
            ups = body["up_to_step"]
            if not is_int(ups):
                raise unprocessable("up_to_step must be an integer", "up_to_step")
            if ups < 0 or ups >= len(ptraj):
                raise ApiError(422, "INVALID_FORK_POINT",
                               "up_to_step must be within [0, parent.steps-1]", "up_to_step")
            prefix = copy.deepcopy(ptraj[:ups + 1])
            pdoc = copy.deepcopy(parent["record"])
            fbase = fork_base(parent, ups)

        status = body.get("status", "in_progress")
        if "status" in body and status not in ("in_progress", "finalized"):
            raise unprocessable("status must be one of in_progress, finalized", "status")
        if "date" in body:
            dt = parse_date(body["date"])
            if dt is None:
                raise unprocessable("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
            if dt > datetime.now(timezone.utc):
                raise unprocessable("date must not be in the future", "date")
            date_str = body["date"]
        else:
            dt = datetime.now(timezone.utc).replace(microsecond=0)
            date_str = fmt_dt(dt)
        fields = {}
        for k in STR_FIELDS:
            if k in body:
                v = body[k]
                if not isinstance(v, str):
                    raise unprocessable("%s must be a string" % k, k)
                if v.strip() == "":
                    raise unprocessable("%s must be a non-empty string" % k, k)
                if len(v) > 200:
                    raise unprocessable("%s must be at most 200 characters" % k, k)
                fields[k] = v
            else:
                fields[k] = pdoc[k]
        metrics = {}
        if "metrics" in body:
            metrics = body["metrics"]
            validate_metrics(metrics, unprocessable)
            metrics = copy.deepcopy(metrics)
        branch = None
        if "branch" in body and body["branch"] is not None:
            b = body["branch"]
            if not isinstance(b, str):
                raise unprocessable("branch must be a string", "branch")
            b = b.strip()
            if len(b) > 64:
                raise unprocessable("branch must be at most 64 characters", "branch")
            branch = b or None
        append = []
        if "append" in body and body["append"] is not None:
            append = body["append"]
            if not isinstance(append, list):
                raise unprocessable("append must be an array", "append")
            if len(append) > 100:
                raise unprocessable("append must contain at most 100 steps", "append")
        if status == "finalized" and append:
            raise unprocessable("status 'finalized' is only allowed when append is empty", "status")
        po, pc = last_totals(prefix)
        validate_steps(append, "append", unprocessable, po, pc)

        record = {"date": date_str}
        record.update(fields)
        record["metrics"] = metrics
        record["trajectory"] = prefix + copy.deepcopy(append)
        record["status"] = status
        lineage = {"parent_id": pid, "parent_rev": parent_rev,
                   "forked_from_step": ups, "branch": branch}
        tid = str(uuid.uuid4())
        now = fmt_dt(datetime.now(timezone.utc))
        entry = {
            "id": tid,
            "record": record,
            "dt": dt,
            "derived": derive(record),
            "created_at": now,
            "updated_at": now,
            "status": status,
            "rev": 1,
            "lineage": lineage,
        }
        if status == "finalized":
            entry["finalized_at"] = now
        with STORE_LOCK:
            parse_entry(entry, "new")
            toolpack = active_toolpack(record["environment"])
            calls = list(entry["derived"]["tool_calls"])
        entry["wd"] = run_execution(record, calls, ups + 1, fbase, toolpack)
        attach_wd(entry)
        with STORE_LOCK:
            STORE[tid] = entry
            res = summary(entry, with_created=True)
        self.send_json(201, res)

    # ---- mutation helpers ----

    def read_body(self, required):
        """Read request body. Returns (present, parsed_json_or_None)."""
        self._body_read = False
        cl = self.headers.get("Content-Length")
        try:
            n = int(cl) if cl is not None else 0
        except ValueError:
            raise unprocessable("invalid Content-Length", None)
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if n <= 0:
            self._body_read = True
            if required:
                if ctype != "application/json":
                    raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                                   "Content-Type must be application/json")
                raise unprocessable("request body is required", None)
            return False, None
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        raw = self.rfile.read(n)
        self._body_read = True
        if not required and raw.strip() == b"":
            return False, None
        try:
            return True, json.loads(raw.decode("utf-8"))
        except Exception:
            raise unprocessable("request body must be valid JSON", None)

    def if_match_rev(self):
        v = self.headers.get("If-Match")
        if v is None:
            return None
        v = v.strip()
        if v.startswith("W/") or v.startswith("w/"):
            v = v[2:].strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1].strip()
        if not re.match(r"^\d+$", v):
            return None
        return int(v)

    def check_mutable(self, entry):
        """Must be called with STORE_LOCK held."""
        if entry["status"] == "finalized":
            raise ApiError(409, "ALREADY_FINALIZED", "trajectory is finalized and cannot be mutated")
        rev = self.if_match_rev()
        if rev is None or rev != entry["rev"]:
            raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")

    def get_entry(self, tid):
        with STORE_LOCK:
            entry = STORE.get(tid)
        if entry is None:
            self._body_read = False
            raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        return entry

    def append_steps(self, tid):
        entry = self.get_entry(tid)
        _, body = self.read_body(required=True)
        if not isinstance(body, dict):
            raise unprocessable("request body must be a JSON object", None)
        with STORE_LOCK:
            self.check_mutable(entry)
            if "steps" not in body:
                raise unprocessable("steps is required", "steps")
            steps = body["steps"]
            if not isinstance(steps, list):
                raise unprocessable("steps must be an array", "steps")
            if len(steps) < 1 or len(steps) > 100:
                raise unprocessable("steps must contain between 1 and 100 steps", "steps")
            traj = entry["record"]["trajectory"]
            po, pc = last_totals(traj)
            validate_steps(steps, "steps", unprocessable, po, pc)
            start = len(traj)
            old_traj_len = len(traj)
            old_derived = entry["derived"]
            old_ev = entry.get("environment_version")
            traj.extend(copy.deepcopy(steps))
            try:
                entry["derived"] = derive(entry["record"])
                parse_entry(entry, "append")
                entry["wd"] = run_execution(entry["record"], entry["derived"]["tool_calls"], start,
                                            entry.get("wd") or wd_empty(),
                                            active_toolpack(entry["record"]["environment"]))
            except Exception:
                del traj[old_traj_len:]
                entry["derived"] = old_derived
                entry["environment_version"] = old_ev
                raise
            attach_wd(entry)
            entry["rev"] += 1
            now = fmt_dt(datetime.now(timezone.utc))
            entry["updated_at"] = now
            d = entry["derived"]
            res = {"id": entry["id"], "status": entry["status"], "rev": entry["rev"],
                   "appended": len(steps), "steps": d["steps"],
                   "final_output_tokens": d["final_output_tokens"],
                   "final_cost": d["final_cost"], "updated_at": now}
        self.send_json(200, res)

    def finalize(self, tid):
        entry = self.get_entry(tid)
        present, body = self.read_body(required=False)
        if present and not isinstance(body, dict):
            raise unprocessable("request body must be a JSON object", None)
        with STORE_LOCK:
            self.check_mutable(entry)
            metrics = None
            if present and "metrics" in body:
                metrics = body["metrics"]
                validate_metrics(metrics, unprocessable)
            traj = entry["record"]["trajectory"]
            if not any(s["role"] == "assistant" for s in traj[:-1]):
                raise unprocessable("at least one assistant step must appear before the end of the trajectory",
                                    "trajectory")
            if metrics is not None:
                entry["record"]["metrics"] = copy.deepcopy(metrics)
            entry["status"] = "finalized"
            entry["record"]["status"] = "finalized"
            entry["rev"] += 1
            now = fmt_dt(datetime.now(timezone.utc))
            entry["updated_at"] = now
            entry["finalized_at"] = now
            d = entry["derived"]
            res = {"id": entry["id"], "status": "finalized", "rev": entry["rev"],
                   "steps": d["steps"], "final_output_tokens": d["final_output_tokens"],
                   "final_cost": d["final_cost"],
                   "metrics": copy.deepcopy(entry["record"]["metrics"]),
                   "finalized_at": now}
        self.send_json(200, res)

    def upload_grammar(self, name):
        self._body_read = False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        cl = self.headers.get("Content-Length")
        try:
            n = int(cl) if cl is not None else 0
        except ValueError:
            raise invalid("invalid Content-Length", None)
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(n) if n > 0 else b""
        self._body_read = True
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            raise invalid("request body must be valid JSON", None)
        if not isinstance(body, dict):
            raise invalid("request body must be a JSON object", None)
        if "grammar" not in body or body["grammar"] is None:
            raise invalid("grammar is required", "grammar")
        grammar = body["grammar"]
        if not isinstance(grammar, str):
            raise invalid("grammar must be a string", "grammar")
        if grammar.strip() == "":
            raise invalid("grammar must be a non-empty string", "grammar")
        gbytes = grammar.encode("utf-8")
        if len(gbytes) > MAX_GRAMMAR:
            raise invalid("grammar must be at most %d bytes" % MAX_GRAMMAR, "grammar")
        activate = body.get("activate", False)
        if activate is None:
            activate = False
        if not isinstance(activate, bool):
            raise invalid("activate must be a boolean", "activate")
        notes = body.get("notes")
        if notes is not None:
            if not isinstance(notes, str):
                raise invalid("notes must be a string", "notes")
            if len(notes) > 500:
                raise invalid("notes must be at most 500 characters", "notes")
        try:
            compiled = compile_grammar(grammar)
        except GrammarError as e:
            raise ApiError(422, "INVALID_GRAMMAR", str(e), "grammar")
        except Exception:
            raise ApiError(422, "INVALID_GRAMMAR", "grammar could not be parsed", "grammar")
        now = fmt_dt(datetime.now(timezone.utc))
        with STORE_LOCK:
            env = ENVS.setdefault(name, {"versions": [], "active": None})
            version = len(env["versions"]) + 1
            ver = {"version": version, "grammar": grammar, "compiled": compiled,
                   "created_at": now, "notes": notes,
                   "grammar_sha256": hashlib.sha256(gbytes).hexdigest(),
                   "grammar_len": len(gbytes)}
            if activate:
                # compute all results first, then commit atomically
                try:
                    updates = []
                    for entry in STORE.values():
                        if entry["record"]["environment"] == name:
                            updates.append((entry, parse_tool_calls(entry["record"], compiled)))
                except Exception:
                    if not env["versions"]:
                        ENVS.pop(name, None)
                    raise ReparseError()
                env["versions"].append(ver)
                env["active"] = version
                for entry, calls in updates:
                    entry["environment_version"] = version
                    set_tool_calls(entry["derived"], calls)
                reexecute(name)
            else:
                env["versions"].append(ver)
            res = {"environment": name, "version": version, "active": bool(activate),
                   "created_at": now, "grammar_sha256": ver["grammar_sha256"],
                   "grammar_len": ver["grammar_len"]}
        self.send_json(201, res)

    def get_file(self, tid, params):
        with STORE_LOCK:
            entry = STORE.get(tid)
        if entry is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        si = single(params, "step_index")
        path = single(params, "path")
        if si is None or si.strip() == "":
            raise bad_query("step_index is required", "step_index")
        if not re.match(r"^\d+$", si.strip()):
            raise bad_query("step_index must be a non-negative integer", "step_index")
        if path is None or path == "":
            raise bad_query("path is required", "path")
        si = int(si.strip())
        with STORE_LOCK:
            w = entry.get("wd") or wd_empty()
            if not w["snaps"]:
                raise ApiError(409, "NOT_EXECUTED", "no toolpack executed for this trajectory")
            snap = w["snaps"].get(si)
            if snap is None:
                raise ApiError(404, "NOT_FOUND", "step not found", "step_index")
            norm = path
            while norm.startswith("./"):
                norm = norm[2:]
            data = snap["files"].get(norm)
            if data is None and ".." not in norm.split("/"):
                import posixpath
                data = snap["files"].get(posixpath.normpath(norm))
        if data is None:
            raise ApiError(404, "NOT_FOUND", "file not found", "path")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def upload_toolpack(self, name):
        self._body_read = False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/zip", "application/x-zip-compressed", "application/x-zip"):
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/zip")
        cl = self.headers.get("Content-Length")
        try:
            n = int(cl) if cl is not None else 0
        except ValueError:
            raise invalid("invalid Content-Length", None)
        if n > tp.MAX_ARCHIVE:
            raise invalid("archive must be at most 10 MB", None)
        raw = self.rfile.read(n) if n > 0 else b""
        self._body_read = True
        try:
            parsed = tp.parse_toolpack(raw)
        except tp.ToolpackError as e:
            raise ApiError(e.status, e.code, e.message, e.field_path)
        now = fmt_dt(datetime.now(timezone.utc))
        with STORE_LOCK:
            env = TOOLPACKS.setdefault(name, {"versions": [], "active": None})
            version = len(env["versions"]) + 1
            d = tp.install_toolpack(name, version, parsed)
            env["versions"].append({"version": version, "tools": parsed["tools"], "dir": d,
                                    "created_at": now, "manifest_sha256": parsed["manifest_sha256"],
                                    "archive_len": parsed["archive_len"]})
        self.send_json(201, {"environment": name, "version": version, "active": False,
                             "created_at": now, "manifest_sha256": parsed["manifest_sha256"],
                             "archive_len": parsed["archive_len"]})

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self._body_read = False
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self._body_read = False
        self.dispatch("PATCH")


class ReparseError(Exception):
    pass


def reexecute(env_name):
    """Re-run tool execution for trajectories of env after a re-parse. STORE_LOCK held."""
    toolpack = active_toolpack(env_name)
    if toolpack is None:
        return
    for entry in list(STORE.values()):
        if entry["record"]["environment"] != env_name:
            continue
        lin = entry.get("lineage") or ROOT_LINEAGE
        parent = STORE.get(lin["parent_id"]) if lin["parent_id"] else None
        if parent is not None and lin["forked_from_step"] is not None:
            ups = lin["forked_from_step"]
            base, start = fork_base(parent, ups), ups + 1
        else:
            base, start = wd_empty(), 0
        try:
            entry["wd"] = run_execution(entry["record"], entry["derived"]["tool_calls"], start,
                                        base, toolpack)
        except ApiError:
            continue
        attach_wd(entry)


def list_versions(name):
    with STORE_LOCK:
        env = ENVS.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment not found", None)
        items = [{"version": v["version"], "active": v["version"] == env["active"],
                  "created_at": v["created_at"], "notes": v["notes"]}
                 for v in sorted(env["versions"], key=lambda v: -v["version"])]
        return {"environment": name, "active_version": env["active"], "items": items}


def list_toolpacks(name):
    with STORE_LOCK:
        env = TOOLPACKS.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment has no toolpacks", None)
        items = [{"version": v["version"], "active": v["version"] == env["active"],
                  "created_at": v["created_at"]}
                 for v in sorted(env["versions"], key=lambda v: -v["version"])]
        return {"environment": name, "active_version": env["active"], "items": items}


def activate_toolpack(name, ver):
    with STORE_LOCK:
        env = TOOLPACKS.get(name)
        if env is None or not re.match(r"^\d+$", ver or ""):
            raise ApiError(404, "NOT_FOUND", "toolpack version not found", None)
        version = int(ver)
        if not any(v["version"] == version for v in env["versions"]):
            raise ApiError(404, "NOT_FOUND", "toolpack version not found", None)
        if env["active"] == version:
            raise ApiError(409, "CONFLICT", "toolpack version is already active", None)
        env["active"] = version
        now = fmt_dt(datetime.now(timezone.utc))
        return {"environment": name, "active_version": version, "activated_at": now}


def totals(entry):
    out, cost = 0, 0.0
    rows = []
    for i, s in enumerate(entry["record"]["trajectory"]):
        if s["role"] == "assistant":
            out, cost = s["output_tokens"], s["cost"]
        rows.append({"step_index": i, "role": s["role"],
                     "cumulative_output_tokens": out, "cumulative_cost": cost})
    return {"id": entry["id"], "running_totals": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    print("READY agent_trajectories_api %s %d" % (args.address, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
