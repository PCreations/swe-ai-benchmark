#!/usr/bin/env python3
"""Agent trajectories REST API (in-memory store)."""
import argparse
import hashlib
import base64
import binascii
import copy
import json
import math
import re
import sys
import threading
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from ebnf_grammar import GrammarError, compile_grammar
import toolpacks as tp

MAX_PAYLOAD = 5 * 1024 * 1024
MAX_GRAMMAR_BYTES = 200000
MAX_NOTES = 500
ROLES = ("user", "system", "assistant", "environment")
TOP_STRINGS = ("task", "environment", "model", "framework")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
STATUSES = ("in_progress", "finalized")
IF_MATCH_RE = re.compile(r'^\s*W/"(\d+)"\s*$')
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, field_path):
    return ApiError(400, "INVALID_INPUT", message, field_path)


def validation(message, field_path):
    return ApiError(422, "VALIDATION_FAILED", message, field_path)


def bad_query(message, field_path=None):
    return ApiError(400, "INVALID_QUERY", message, field_path)


def parse_ts(value):
    """Parse an ISO-8601 UTC 'Z' timestamp; return aware datetime or None."""
    if not isinstance(value, str) or not TS_RE.match(value):
        return None
    try:
        main = value[:-1]
        if "." in main:
            base, frac = main.split(".", 1)
            frac = (frac + "000000")[:6]
            main = base + "." + frac
            dt = datetime.strptime(main, "%Y-%m-%dT%H:%M:%S.%f")
        else:
            dt = datetime.strptime(main, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc)


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and (
        not isinstance(v, float) or math.isfinite(v))


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# ------------------------------------------------------------------ validation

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

    for f in TOP_STRINGS:
        if f not in doc:
            raise invalid("%s is required" % f, f)
        v = doc[f]
        if not isinstance(v, str):
            raise invalid("%s must be a string" % f, f)
        if not v:
            raise invalid("%s must be a non-empty string" % f, f)
        if len(v) > 200:
            raise invalid("%s must be at most 200 characters" % f, f)

    if "status" in doc and doc["status"] not in STATUSES:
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
    validate_steps(traj, "trajectory[%d]")
    return dt


def validate_metrics(metrics):
    if not isinstance(metrics, dict):
        raise invalid("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise invalid("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        if not k:
            raise invalid("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise invalid("metrics keys must be at most 64 characters", "metrics." + k)
        if not (isinstance(v, (str, bool)) or is_number(v)):
            raise invalid("metrics values must be string, number, or boolean", "metrics." + k)


def last_totals(steps):
    """Return (output_tokens, cost) of the last assistant step, or (None, None)."""
    for s in reversed(steps):
        if s["role"] == "assistant":
            return s["output_tokens"], s["cost"]
    return None, None


def validate_steps(traj, path_fmt, prev_out=None, prev_cost=None):
    for i, s in enumerate(traj):
        p = path_fmt % i
        if not isinstance(s, dict):
            raise invalid("step must be an object", p)
        role = s.get("role")
        if not isinstance(role, str) or role not in ROLES:
            raise invalid("role must be one of user, system, assistant, environment", p + ".role")
        content = s.get("content")
        if not isinstance(content, str):
            raise invalid("content must be a string", p + ".content")
        if not content:
            raise invalid("content must be a non-empty string", p + ".content")
        if len(content) > 50000:
            raise invalid("content must be at most 50000 characters", p + ".content")
        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                v = s.get(f)
                if v is None:
                    raise invalid("assistant.%s is required" % f, "%s.%s" % (p, f))
                if not is_int(v):
                    raise invalid("assistant.%s must be an integer" % f, "%s.%s" % (p, f))
                if v < 0:
                    raise invalid("assistant.%s must be >= 0" % f, "%s.%s" % (p, f))
            c = s.get("cost")
            if c is None:
                raise invalid("assistant.cost is required", p + ".cost")
            if not is_number(c):
                raise invalid("assistant.cost must be a number", p + ".cost")
            if c < 0:
                raise invalid("assistant.cost must be >= 0", p + ".cost")
            if prev_out is not None and s["output_tokens"] < prev_out:
                raise invalid("assistant.output_tokens must be cumulative and non-decreasing "
                              "across assistant steps", p + ".output_tokens")
            if prev_cost is not None and c < prev_cost:
                raise invalid("assistant.cost must be cumulative and non-decreasing "
                              "across assistant steps", p + ".cost")
            prev_out = s["output_tokens"]
            prev_cost = c
        else:
            for f in ("input_tokens", "output_tokens", "cost"):
                if s.get(f) is not None:
                    raise invalid("%s must be null for non-assistant steps" % f,
                                  "%s.%s" % (p, f))


def validate_fork_body(body, parent):
    """Validate a fork request body against parent; return (doc, dt, branch, up_to_step)."""
    if not isinstance(body, dict):
        raise validation("request body must be a JSON object", None)
    pdoc = parent["doc"]
    ptraj = pdoc["trajectory"]
    if "up_to_step" not in body:
        raise validation("up_to_step is required", "up_to_step")
    up = body["up_to_step"]
    if not is_int(up):
        raise validation("up_to_step must be an integer", "up_to_step")
    if not 0 <= up < len(ptraj):
        raise ApiError(422, "INVALID_FORK_POINT",
                       "up_to_step must be within [0, parent.steps-1]", "up_to_step")

    status = body.get("status", "in_progress")
    if status not in STATUSES:
        raise validation("status must be one of in_progress, finalized", "status")

    if "date" in body:
        dt = parse_ts(body["date"])
        if dt is None:
            raise validation("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
        if dt > datetime.now(timezone.utc):
            raise validation("date must not be in the future", "date")
        date = body["date"]
    else:
        dt = datetime.now(timezone.utc).replace(microsecond=0)
        date = fmt_ts(dt)

    doc = {"date": date}
    for f in TOP_STRINGS:
        if f in body:
            v = body[f]
            if not isinstance(v, str):
                raise validation("%s must be a string" % f, f)
            if not v:
                raise validation("%s must be a non-empty string" % f, f)
            if len(v) > 200:
                raise validation("%s must be at most 200 characters" % f, f)
            doc[f] = v
        else:
            doc[f] = pdoc[f]

    if "metrics" in body:
        try:
            validate_metrics(body["metrics"])
        except ApiError as e:
            raise validation(e.message, e.field_path)
        doc["metrics"] = copy.deepcopy(body["metrics"])
    else:
        doc["metrics"] = {}

    branch = body.get("branch")
    if branch is not None:
        if not isinstance(branch, str):
            raise validation("branch must be a string", "branch")
        branch = branch.strip()
        if len(branch) > 64:
            raise validation("branch must be at most 64 characters", "branch")
        if not branch:
            branch = None

    append = body.get("append")
    if append is None:
        append = []
    if not isinstance(append, list):
        raise validation("append must be an array", "append")
    if len(append) > 100:
        raise validation("append must contain at most 100 steps", "append")
    if status == "finalized" and append:
        raise validation("status finalized is only allowed when append is empty; "
                         "use the finalize endpoint instead", "status")

    prefix = copy.deepcopy(ptraj[:up + 1])
    prev_out, prev_cost = last_totals(prefix)
    try:
        validate_steps(append, "append[%d]", prev_out, prev_cost)
    except ApiError as e:
        raise validation(e.message, e.field_path)

    doc["trajectory"] = prefix + copy.deepcopy(append)
    doc["status"] = status
    return doc, dt, branch, up


# ------------------------------------------------------------------ store

NULL_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}
        self.envs = {}  # name -> {"versions": [...], "active": int|None}
        self.toolpacks = {}  # name -> {"versions": [...], "active": int|None}

    # -------------------------------------------------- toolpacks

    def add_toolpack(self, env, parsed, archive_len):
        with self.lock:
            e = self.toolpacks.setdefault(env, {"versions": [], "active": None})
            version = len(e["versions"]) + 1
            root = tp.extract_toolpack(parsed, env, version)
            ver = {"version": version, "created_at": fmt_ts(datetime.now(timezone.utc)),
                   "tools": parsed["tools"], "root": root,
                   "manifest_sha256": parsed["manifest_sha256"], "archive_len": archive_len}
            e["versions"].append(ver)
            return ver

    def activate_toolpack(self, env, version):
        with self.lock:
            e = self.toolpacks.get(env)
            if e is None or not 1 <= version <= len(e["versions"]):
                raise ApiError(404, "NOT_FOUND", "toolpack version not found")
            if e["active"] == version:
                raise ApiError(409, "CONFLICT", "toolpack version is already active")
            e["active"] = version
            return fmt_ts(datetime.now(timezone.utc))

    def list_toolpacks(self, env):
        with self.lock:
            e = self.toolpacks.get(env)
            if e is None:
                return None
            return {"environment": env, "active_version": e["active"],
                    "items": [{"version": v["version"], "active": v["version"] == e["active"],
                               "created_at": v["created_at"]} for v in reversed(e["versions"])]}

    def _active_toolpack(self, env):
        e = self.toolpacks.get(env)
        if e is None or e["active"] is None:
            return None
        return e["versions"][e["active"] - 1]

    def _execute(self, rec, base_wd, start):
        """Execute assistant steps from `start` with the active toolpack (if any)."""
        doc = rec["doc"]
        pack = self._active_toolpack(doc["environment"])
        steps = doc["trajectory"]
        if pack is None or (start > 0 and not any(
                s["role"] == "assistant" for s in steps[start:])):
            rec["wd"] = base_wd
            return
        try:
            rec["wd"] = tp.execute(base_wd, pack, steps, rec["tool_calls"], start)
        except tp.ExecLimitError as e:
            raise validation(str(e), e.field_path)

    # -------------------------------------------------- grammars / tool calls

    def _grammar(self, env, version):
        e = self.envs.get(env)
        if e is None or version is None:
            return None
        return e["versions"][version - 1]["compiled"]

    def _active(self, env):
        e = self.envs.get(env)
        return None if e is None else e["active"]

    @staticmethod
    def _tool_calls(compiled, steps):
        calls = []
        if compiled is None:
            return calls
        for i, s in enumerate(steps):
            if s["role"] != "assistant":
                continue
            try:
                found = compiled.extract(s["content"])
            except Exception:  # parse failure of a step yields zero calls
                found = []
            for name, args, start, end in found:
                calls.append({"step_index": i, "name": name, "args_raw": args,
                              "span": {"start": start, "end": end}})
        return calls

    def _parse(self, rec, version):
        rec["environment_version"] = version
        rec["tool_calls"] = self._tool_calls(self._grammar(rec["doc"]["environment"], version),
                                             rec["doc"]["trajectory"])
        rec["tool_call_count"] = len(rec["tool_calls"])

    def add_version(self, env, grammar, compiled, activate, notes):
        gb = grammar.encode("utf-8")
        with self.lock:
            e = self.envs.get(env)
            versions = e["versions"] if e else []
            ver = {
                "version": len(versions) + 1,
                "created_at": fmt_ts(datetime.now(timezone.utc)),
                "notes": notes,
                "compiled": compiled,
                "grammar_sha256": hashlib.sha256(gb).hexdigest(),
                "grammar_len": len(gb),
            }
            new_env = {"versions": versions + [ver],
                       "active": ver["version"] if activate else (e["active"] if e else None)}
            updates = {}
            if activate:
                try:
                    for id_, rec in self.items.items():
                        if rec["doc"]["environment"] != env:
                            continue
                        new = dict(rec)
                        new["environment_version"] = ver["version"]
                        new["tool_calls"] = self._tool_calls(compiled, rec["doc"]["trajectory"])
                        new["tool_call_count"] = len(new["tool_calls"])
                        updates[id_] = new
                except Exception:
                    raise ApiError(500, "INTERNAL", "reparse failed")
            # commit atomically (under lock)
            self.envs[env] = new_env
            self.items.update(updates)
            return ver, new_env["active"] == ver["version"]

    def list_versions(self, env):
        with self.lock:
            e = self.envs.get(env)
            if e is None:
                return None
            return {
                "environment": env,
                "active_version": e["active"],
                "items": [{"version": v["version"], "active": v["version"] == e["active"],
                           "created_at": v["created_at"], "notes": v["notes"]}
                          for v in reversed(e["versions"])],
            }

    @staticmethod
    def _derive(rec):
        doc = rec["doc"]
        out, cost = last_totals(doc["trajectory"])
        rec["steps"] = len(doc["trajectory"])
        rec["final_output_tokens"] = 0 if out is None else out
        rec["final_cost"] = 0 if cost is None else cost
        rec["search_text"] = "\n".join(
            [doc["task"]] + [s["content"] for s in doc["trajectory"]]).lower()

    def add(self, doc, dt):
        doc = copy.deepcopy(doc)
        doc["status"] = doc.get("status", "finalized")
        rec = {
            "id": str(uuid.uuid4()),
            "doc": doc,
            "dt": dt,
            "rev": 1,
            "created_at": fmt_ts(datetime.now(timezone.utc)),
            "lineage": dict(NULL_LINEAGE),
        }
        self._derive(rec)
        with self.lock:
            self._parse(rec, self._active(doc["environment"]))
            self._execute(rec, tp.new_wd(), 0)
            self.items[rec["id"]] = rec
        return rec

    def fork(self, id_, if_match, body_fn):
        with self.lock:
            parent = self.items.get(id_)
            if parent is None:
                raise ApiError(404, "NOT_FOUND", "trajectory not found")
            m = IF_MATCH_RE.match(if_match or "")
            if not m or int(m.group(1)) != parent["rev"]:
                raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")
            body = body_fn()
            doc, dt, branch, up = validate_fork_body(body, parent)
            rec = {
                "id": str(uuid.uuid4()),
                "doc": doc,
                "dt": dt,
                "rev": 1,
                "created_at": fmt_ts(datetime.now(timezone.utc)),
                "lineage": {"parent_id": parent["id"], "parent_rev": parent["rev"],
                            "forked_from_step": up, "branch": branch},
            }
            self._derive(rec)
            self._parse(rec, self._active(doc["environment"]))
            self._execute(rec, tp.wd_prefix(parent.get("wd") or tp.new_wd(), up), up + 1)
            self.items[rec["id"]] = rec
            return rec

    def _check_mutable(self, id_, if_match):
        rec = self.items.get(id_)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        if rec["doc"]["status"] != "in_progress":
            raise ApiError(409, "ALREADY_FINALIZED", "trajectory is finalized and cannot be mutated")
        m = IF_MATCH_RE.match(if_match or "")
        if not m or int(m.group(1)) != rec["rev"]:
            raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")
        return rec

    def append(self, id_, if_match, body_fn):
        """body_fn() parses the body lazily (after existence/rev checks)."""
        with self.lock:
            rec = self._check_mutable(id_, if_match)
            body = body_fn()
            if not isinstance(body, dict):
                raise validation("request body must be a JSON object", None)
            steps = body.get("steps")
            if "steps" not in body:
                raise validation("steps is required", "steps")
            if not isinstance(steps, list):
                raise validation("steps must be an array", "steps")
            if not 1 <= len(steps) <= 100:
                raise validation("steps must contain between 1 and 100 steps", "steps")
            prev_out, prev_cost = last_totals(rec["doc"]["trajectory"])
            try:
                validate_steps(steps, "steps[%d]", prev_out, prev_cost)
            except ApiError as e:
                raise validation(e.message, e.field_path)
            new_doc = copy.deepcopy(rec["doc"])
            new_doc["trajectory"].extend(copy.deepcopy(steps))
            new = dict(rec, doc=new_doc, rev=rec["rev"] + 1)
            self._derive(new)
            ver = rec.get("environment_version")
            if ver is None:
                ver = self._active(new_doc["environment"])
            self._parse(new, ver)
            self._execute(new, rec.get("wd") or tp.new_wd(), len(rec["doc"]["trajectory"]))
            new["updated_at"] = fmt_ts(datetime.now(timezone.utc))
            self.items[id_] = new
            return new, len(steps)

    def finalize(self, id_, if_match, body_fn):
        with self.lock:
            rec = self._check_mutable(id_, if_match)
            body = body_fn()
            if body is None:
                body = {}
            if not isinstance(body, dict):
                raise validation("request body must be a JSON object", None)
            new_doc = copy.deepcopy(rec["doc"])
            if "metrics" in body:
                try:
                    validate_metrics(body["metrics"])
                except ApiError as e:
                    raise validation(e.message, e.field_path)
                new_doc["metrics"] = copy.deepcopy(body["metrics"])
            if last_totals(new_doc["trajectory"])[0] is None:
                raise validation("at least one assistant step must appear before the end "
                                 "of the trajectory", "trajectory")
            new_doc["status"] = "finalized"
            new = dict(rec, doc=new_doc, rev=rec["rev"] + 1)
            self._derive(new)
            new["finalized_at"] = new["updated_at"] = fmt_ts(datetime.now(timezone.utc))
            self.items[id_] = new
            return new

    def get(self, id_):
        with self.lock:
            return self.items.get(id_)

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
        "metrics": d["metrics"],
        "steps": rec["steps"],
        "final_output_tokens": rec["final_output_tokens"],
        "final_cost": rec["final_cost"],
        "status": d["status"],
        "rev": rec["rev"],
        "lineage": dict(rec["lineage"]),
        "environment_version": rec["environment_version"],
        "tool_call_count": rec["tool_call_count"],
        "toolpack_version": rec["wd"]["version"],
    }


# ------------------------------------------------------------------ queries

def single(params, name):
    vals = params.get(name)
    if not vals:
        return None
    return vals[-1]


def parse_filters(params):
    f = {}
    for k in TOP_STRINGS:
        v = single(params, k)
        if v is not None:
            f[k] = v
    for k in ("start", "end"):
        v = single(params, k)
        if v is not None:
            dt = parse_ts(v)
            if dt is None:
                raise bad_query("%s must be an ISO-8601 UTC timestamp ending with 'Z'" % k, k)
            f[k] = dt
    q = single(params, "q")
    if q is not None and q != "":
        f["q"] = q.lower()
    st = single(params, "status")
    if st is not None and st != "":
        if st not in STATUSES:
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = st
    pid = single(params, "parent_id")
    if pid is not None and pid != "":
        f["parent_id"] = pid
    hp = single(params, "has_parent")
    if hp is not None and hp != "":
        if hp.lower() not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = hp.lower() == "true"
    ht = single(params, "has_tools")
    if ht is not None and ht != "":
        if ht.lower() not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = ht.lower() == "true"
    tn = single(params, "tool_name")
    if tn is not None and tn != "":
        f["tool_name"] = tn
    ev = single(params, "env_version")
    if ev is not None and ev != "":
        if not re.fullmatch(r"\d+", ev.strip()):
            raise bad_query("env_version must be an integer", "env_version")
        f["env_version"] = int(ev)
    tv = single(params, "toolpack_version")
    if tv is not None and tv != "":
        if not re.fullmatch(r"\d+", tv.strip()):
            raise bad_query("toolpack_version must be an integer", "toolpack_version")
        f["toolpack_version"] = int(tv)
    return f


def matches(rec, f):
    d = rec["doc"]
    for k in TOP_STRINGS:
        if k in f and d[k] != f[k]:
            return False
    if "start" in f and rec["dt"] < f["start"]:
        return False
    if "end" in f and rec["dt"] >= f["end"]:
        return False
    if "q" in f and f["q"] not in rec["search_text"]:
        return False
    if "status" in f and d["status"] != f["status"]:
        return False
    pid = rec["lineage"]["parent_id"]
    if "parent_id" in f and pid != f["parent_id"]:
        return False
    if "has_parent" in f and (pid is not None) != f["has_parent"]:
        return False
    if "has_tools" in f and (rec["tool_call_count"] > 0) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(c["name"] == f["tool_name"] for c in rec["tool_calls"]):
        return False
    if "env_version" in f and rec["environment_version"] != f["env_version"]:
        return False
    if "toolpack_version" in f and rec["wd"]["version"] != f["toolpack_version"]:
        return False
    return True


def parse_cursor(raw):
    try:
        s = raw.strip()
        s = s.replace("-", "+").replace("_", "/")
        s += "=" * (-len(s) % 4)
        data = base64.b64decode(s, validate=True)
        obj = json.loads(data.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise bad_query("cursor is invalid", "cursor")
    if not isinstance(obj, dict) or not is_int(obj.get("offset")) or obj["offset"] < 0:
        raise bad_query("cursor is invalid", "cursor")
    return obj["offset"]


def make_cursor(offset):
    return base64.b64encode(json.dumps({"offset": offset}, separators=(",", ":")).encode()).decode()


def search(params):
    f = parse_filters(params)
    limit = 50
    lv = single(params, "limit")
    if lv is not None:
        if not re.fullmatch(r"\d+", lv.strip() or "x"):
            raise bad_query("limit must be an integer between 1 and 100", "limit")
        limit = int(lv)
        if not 1 <= limit <= 100:
            raise bad_query("limit must be an integer between 1 and 100", "limit")
    offset = 0
    cv = single(params, "cursor")
    if cv is not None:
        offset = parse_cursor(cv)
    recs = [r for r in STORE.all() if matches(r, f)]
    recs.sort(key=lambda r: r["id"])
    recs.sort(key=lambda r: r["dt"], reverse=True)
    page = recs[offset:offset + limit]
    nxt = make_cursor(offset + limit) if offset + limit < len(recs) else None
    return {"items": [summary(r) for r in page], "next_cursor": nxt}


def bucket_start(dt, window):
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if window == "day":
        return day
    if window == "week":
        return day - timedelta(days=day.weekday())
    if window == "month":
        return day.replace(day=1)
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
        costs = [r["final_cost"] for r in rs]
        if all(is_int(c) for c in costs):
            sum_cost = sum(costs)
        else:
            sum_cost = math.fsum(costs)
        rows.append({
            "bucket": fmt_ts(b) if b is not None else None,
            "group": {group_by: g} if g is not None else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": round(sum(r["steps"] for r in rs) / n, 3),
            "avg_output_tokens": round(sum(r["final_output_tokens"] for r in rs) / n, 3),
            "_b": b,
            "_g": g,
        })
    rows.sort(key=lambda r: (r["_b"] is None, r["_b"] or datetime.min.replace(tzinfo=timezone.utc),
                             r["_g"] or "", r["count_runs"], r["sum_cost"]))
    for r in rows:
        del r["_b"], r["_g"]
    return {"rows": rows}


# ------------------------------------------------------------------ HTTP

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "agent_trajectories_api"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, err):
        self.send_json(err.status, {"error": {"code": err.code, "message": err.message,
                                              "field_path": err.field_path}})

    def _discard_body(self, length):
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def _dispatch(self, method):
        try:
            url = urlsplit(self.path)
            path = url.path.rstrip("/") or "/"
            params = parse_qs(url.query, keep_blank_values=True)
            parts = [p for p in path.split("/") if p]
            if method == "POST":
                if parts == ["trajectories"]:
                    return self.handle_create()
                if len(parts) == 3 and parts[0] == "trajectories" and parts[2] in ("steps", "finalize", "fork"):
                    return self.handle_mutation(parts[1], parts[2])
                if len(parts) == 3 and parts[0] == "environments" and parts[2] == "versions":
                    return self.handle_upload(unquote(parts[1]))
                if len(parts) == 3 and parts[0] == "environments" and parts[2] == "toolpacks":
                    return self.handle_toolpack_upload(unquote(parts[1]))
                if len(parts) == 5 and parts[0] == "environments" and parts[2] == "toolpacks" \
                        and parts[4] == "activate":
                    self._discard_body(self._content_length())
                    if not re.fullmatch(r"\d+", parts[3]):
                        raise ApiError(404, "NOT_FOUND", "toolpack version not found")
                    env = unquote(parts[1])
                    at = STORE.activate_toolpack(env, int(parts[3]))
                    return self.send_json(200, {"environment": env,
                                                "active_version": int(parts[3]),
                                                "activated_at": at})
                self._discard_body(self._content_length())
                if parts and parts[0] in ("trajectories", "reports"):
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                raise ApiError(404, "NOT_FOUND", "resource not found")
            if parts == ["trajectories"]:
                return self.send_json(200, search(params))
            if parts == ["reports"]:
                return self.send_json(200, report(params))
            if len(parts) == 3 and parts[0] == "environments" and parts[2] == "versions":
                res = STORE.list_versions(unquote(parts[1]))
                if res is None:
                    raise ApiError(404, "NOT_FOUND", "environment has no versions")
                return self.send_json(200, res)
            if len(parts) == 3 and parts[0] == "environments" and parts[2] == "toolpacks":
                res = STORE.list_toolpacks(unquote(parts[1]))
                if res is None:
                    raise ApiError(404, "NOT_FOUND", "environment has no toolpacks")
                return self.send_json(200, res)
            if len(parts) == 3 and parts[0] == "trajectories" and parts[2] == "files":
                return self.handle_files(parts[1], params)
            if len(parts) in (2, 3) and parts[0] == "trajectories" and (
                    len(parts) == 2 or parts[2] == "totals"):
                rec = STORE.get(parts[1]) if UUID_RE.match(parts[1]) else None
                if rec is None:
                    raise ApiError(404, "NOT_FOUND", "trajectory not found")
                if len(parts) == 2:
                    return self.send_json(200, {
                        "id": rec["id"],
                        "status": rec["doc"]["status"],
                        "rev": rec["rev"],
                        "record": rec["doc"],
                        "lineage": rec["lineage"],
                        "derived": {"steps": rec["steps"],
                                    "final_output_tokens": rec["final_output_tokens"],
                                    "final_cost": rec["final_cost"],
                                    "tool_calls": rec["tool_calls"],
                                    "tool_call_count": rec["tool_call_count"],
                                    "wd": {"step_states": rec["wd"]["step_states"],
                                           "active_toolpack_version": rec["wd"]["version"]},
                                    "exec_log": rec["wd"]["exec_log"]},
                        "environment_version": rec["environment_version"],
                    })
                totals = []
                out, cost = 0, 0.0
                for i, s in enumerate(rec["doc"]["trajectory"]):
                    if s["role"] == "assistant":
                        out, cost = s["output_tokens"], s["cost"]
                    totals.append({"step_index": i, "role": s["role"],
                                   "cumulative_output_tokens": out, "cumulative_cost": cost})
                return self.send_json(200, {"id": rec["id"], "running_totals": totals})
            raise ApiError(404, "NOT_FOUND", "resource not found")
        except ApiError as e:
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", "internal error: %s" % e))

    def _content_length(self):
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return 0

    def handle_create(self):
        length = self._content_length()
        if length > MAX_PAYLOAD:
            self._discard_body(length)
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        try:
            doc = json.loads(raw.decode("utf-8"),
                             parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
        except (ValueError, UnicodeDecodeError):
            raise invalid("request body is not valid JSON", None)
        dt = validate_document(doc)
        rec = STORE.add(doc, dt)
        resp = summary(rec)
        resp["created_at"] = rec["created_at"]
        self.send_json(201, resp)

    def handle_upload(self, env):
        length = self._content_length()
        if length > MAX_PAYLOAD:
            self._discard_body(length)
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        try:
            body = json.loads(raw.decode("utf-8"),
                              parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
        except (ValueError, UnicodeDecodeError):
            raise invalid("request body is not valid JSON", None)
        if not isinstance(body, dict):
            raise invalid("request body must be a JSON object", None)
        if not env or len(env) > 200:
            raise invalid("environment name must be 1-200 characters", "environment")
        g = body.get("grammar")
        if "grammar" not in body or g is None:
            raise invalid("grammar is required", "grammar")
        if not isinstance(g, str):
            raise invalid("grammar must be a string", "grammar")
        if not g:
            raise invalid("grammar must be a non-empty string", "grammar")
        if len(g.encode("utf-8")) > MAX_GRAMMAR_BYTES:
            raise invalid("grammar must be at most 200000 bytes", "grammar")
        activate = body.get("activate", False)
        if activate is None:
            activate = False
        if not isinstance(activate, bool):
            raise invalid("activate must be a boolean", "activate")
        notes = body.get("notes")
        if notes is not None:
            if not isinstance(notes, str):
                raise invalid("notes must be a string", "notes")
            if len(notes) > MAX_NOTES:
                raise invalid("notes must be at most 500 characters", "notes")
        try:
            compiled = compile_grammar(g)
        except GrammarError as e:
            raise ApiError(422, "INVALID_GRAMMAR", "invalid grammar: %s" % e, "grammar")
        except RecursionError:
            raise ApiError(422, "INVALID_GRAMMAR", "invalid grammar: nesting too deep", "grammar")
        ver, active = STORE.add_version(env, g, compiled, activate, notes)
        self.send_json(201, {
            "environment": env,
            "version": ver["version"],
            "active": active,
            "created_at": ver["created_at"],
            "grammar_sha256": ver["grammar_sha256"],
            "grammar_len": ver["grammar_len"],
        })

    def handle_toolpack_upload(self, env):
        length = self._content_length()
        if length > tp.MAX_ARCHIVE:
            self._discard_body(length)
            raise invalid("archive must be at most 10 MB", None)
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/zip", "application/x-zip-compressed"):
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/zip")
        if not env or len(env) > 200:
            raise invalid("environment name must be 1-200 characters", "environment")
        if not raw:
            raise invalid("request body must be a ZIP archive", None)
        try:
            parsed = tp.parse_toolpack(raw)
        except tp.UploadError as e:
            raise invalid(str(e), None)
        except tp.ManifestError as e:
            raise ApiError(422, "INVALID_MANIFEST", str(e), "manifest.json")
        except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError):
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "body is not a valid ZIP archive")
        except (NotImplementedError, RuntimeError, ValueError) as e:
            raise invalid("archive could not be read: %s" % e, None)
        ver = STORE.add_toolpack(env, parsed, len(raw))
        self.send_json(201, {"environment": env, "version": ver["version"], "active": False,
                             "created_at": ver["created_at"],
                             "manifest_sha256": ver["manifest_sha256"],
                             "archive_len": ver["archive_len"]})

    def handle_files(self, id_, params):
        rec = STORE.get(id_) if UUID_RE.match(id_) else None
        if rec is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        si = single(params, "step_index")
        path = single(params, "path")
        if si is None or si.strip() == "":
            raise bad_query("step_index is required", "step_index")
        if not re.fullmatch(r"\d+", si.strip()):
            raise bad_query("step_index must be a non-negative integer", "step_index")
        if path is None or path == "":
            raise bad_query("path is required", "path")
        wd = rec["wd"]
        if wd["version"] is None:
            raise ApiError(409, "NOT_EXECUTED", "no toolpack executed for this trajectory")
        state = wd["states"].get(int(si))
        if state is None:
            raise ApiError(404, "NOT_FOUND", "no working directory state for that step")
        norm = "/".join(p for p in path.split("/") if p not in ("", "."))
        data = state[0].get(norm)
        if data is None:
            raise ApiError(404, "NOT_FOUND", "file not found")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_mutation(self, id_, action):
        length = self._content_length()
        if length > MAX_PAYLOAD:
            self._discard_body(length)
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(length) if length else b""
        has_body = bool(raw.strip())
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if (action in ("steps", "fork") or has_body) and ctype != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        if not UUID_RE.match(id_) or STORE.get(id_) is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")

        def parse_body():
            if not has_body:
                if action == "finalize":
                    return None
                raise validation("request body is required", None)
            try:
                return json.loads(raw.decode("utf-8"),
                                  parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
            except (ValueError, UnicodeDecodeError):
                raise invalid("request body is not valid JSON", None)

        if_match = self.headers.get("If-Match")
        if action == "fork":
            rec = STORE.fork(id_, if_match, parse_body)
            resp = summary(rec)
            resp["created_at"] = rec["created_at"]
            return self.send_json(201, resp)
        if action == "steps":
            rec, n = STORE.append(id_, if_match, parse_body)
            return self.send_json(200, {
                "id": rec["id"], "status": rec["doc"]["status"], "rev": rec["rev"],
                "appended": n, "steps": rec["steps"],
                "final_output_tokens": rec["final_output_tokens"],
                "final_cost": rec["final_cost"], "updated_at": rec["updated_at"],
            })
        rec = STORE.finalize(id_, if_match, parse_body)
        return self.send_json(200, {
            "id": rec["id"], "status": rec["doc"]["status"], "rev": rec["rev"],
            "steps": rec["steps"], "final_output_tokens": rec["final_output_tokens"],
            "final_cost": rec["final_cost"], "metrics": rec["doc"]["metrics"],
            "finalized_at": rec["finalized_at"],
        })

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _not_allowed(self):
        self._discard_body(self._content_length())
        self.send_error_json(ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed"))

    do_PUT = do_DELETE = do_PATCH = _not_allowed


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
    sys.exit(main())
