#!/usr/bin/env python3
"""Agent trajectories REST API (in-memory store, stdlib only)."""
import argparse
import base64
import binascii
import hashlib
import json
import math
import re
import signal
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from tool_grammar import GrammarError, compile_grammar, extract_tool_calls
import toolpacks as tp

MAX_PAYLOAD = 5 * 1024 * 1024
MAX_GRAMMAR_BYTES = 200000
MAX_NOTES = 500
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

def validation_failed(message, field_path):
    return ApiError(422, "VALIDATION_FAILED", message, field_path)


def validate_metrics(metrics, err):
    if not isinstance(metrics, dict):
        raise err("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise err("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        if not k:
            raise err("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise err("metrics keys must be at most 64 characters", "metrics")
        if not (isinstance(v, (str, bool)) or is_number(v)):
            raise err("metrics values must be string, number or boolean", "metrics.%s" % k)


def validate_steps(steps, prefix, err, prev_tokens=None, prev_cost=None):
    for i, s in enumerate(steps):
        p = "%s[%d]" % (prefix, i)
        if not isinstance(s, dict):
            raise err("step must be an object", p)
        role = s.get("role")
        if not isinstance(role, str) or role not in ROLES:
            raise err("role must be one of user, system, assistant, environment", p + ".role")
        content = s.get("content")
        if not isinstance(content, str) or not content:
            raise err("content must be a non-empty string", p + ".content")
        if len(content) > 50000:
            raise err("content must be at most 50000 characters", p + ".content")
        it = s.get("input_tokens")
        ot = s.get("output_tokens")
        cost = s.get("cost")
        if role == "assistant":
            if not is_int(it) or it < 0:
                raise err("assistant.input_tokens must be an integer >= 0", p + ".input_tokens")
            if not is_int(ot) or ot < 0:
                raise err("assistant.output_tokens must be an integer >= 0", p + ".output_tokens")
            if not is_number(cost) or cost < 0:
                raise err("assistant.cost must be a number >= 0", p + ".cost")
            if prev_tokens is not None and ot < prev_tokens:
                raise err("assistant.output_tokens must be cumulative and non-decreasing "
                          "across assistant steps", p + ".output_tokens")
            if prev_cost is not None and cost < prev_cost:
                raise err("assistant.cost must be cumulative and non-decreasing "
                          "across assistant steps", p + ".cost")
            prev_tokens, prev_cost = ot, cost
        else:
            for name, val in (("input_tokens", it), ("output_tokens", ot), ("cost", cost)):
                if val is not None:
                    raise err("%s must be null for non-assistant steps" % name,
                              "%s.%s" % (p, name))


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

    validate_metrics(doc.get("metrics", {}), invalid)

    status = doc.get("status", "finalized")
    if status not in ("in_progress", "finalized"):
        raise invalid("status must be one of in_progress, finalized", "status")

    # trajectory
    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")

    validate_steps(traj, "trajectory", invalid)
    return dt


# ---------------------------------------------------------------- store

def _running_entry(i, role, tokens, cost):
    return {
        "step_index": i,
        "role": role,
        "cumulative_output_tokens": tokens,
        "cumulative_cost": cost if cost != 0 else 0.0,
    }


ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}

    def add(self, doc, dt, status=None, lineage=None, wd_base=None):
        """Insert a new record. Caller must hold self.lock."""
        if status is None:
            status = doc.pop("status", "finalized")
        rec = {
            "id": str(uuid.uuid4()),
            "doc": doc,
            "dt": dt,
            "status": status,
            "rev": 1,
            "steps": 0,
            "final_output_tokens": 0,
            "final_cost": 0,
            "running": [],
            "search": [doc["task"].lower()],
            "created_at": fmt_ts(datetime.now(timezone.utc)),
            "lineage": lineage or dict(ROOT_LINEAGE),
        }
        self._extend(rec, doc["trajectory"])
        env = ENVIRONMENTS.get(doc["environment"])
        version = env["active"] if env else None
        rec["env_version"] = None
        rec["step_calls"] = []
        rec["tool_calls"] = []
        if version is not None:
            apply_parse(rec, version, compute_parse(rec, env["versions"][version - 1]["grammar"]))
        if wd_base is None:
            wd_base = {"states": [], "logs": [], "state": tp.new_state(), "version": None,
                       "start": 0}
        rec["wd_states"] = list(wd_base["states"])
        rec["exec_log"] = list(wd_base["logs"])
        rec["wd_state"] = wd_base["state"]
        rec["tp_version"] = wd_base["version"]
        run_execution(rec, wd_base["start"])
        self.items[rec["id"]] = rec
        return rec

    @staticmethod
    def _extend(rec, steps):
        """Update derived fields of rec for newly added steps (already in doc)."""
        tokens, cost = rec["final_output_tokens"], rec["final_cost"]
        base = rec["steps"]
        for j, st in enumerate(steps):
            if st["role"] == "assistant":
                tokens, cost = st["output_tokens"], st["cost"]
            rec["running"].append(_running_entry(base + j, st["role"], tokens, cost))
            rec["search"].append(st["content"].lower())
        rec["steps"] = base + len(steps)
        rec["final_output_tokens"], rec["final_cost"] = tokens, cost

    def get(self, tid):
        with self.lock:
            return self.items.get(tid)

    def all(self):
        with self.lock:
            return list(self.items.values())


def rev_conflict():
    return ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry")


def already_finalized():
    return ApiError(409, "ALREADY_FINALIZED", "trajectory is finalized and cannot be mutated")


IF_MATCH_RE = re.compile(r'^\s*(?:W/)?"(\d+)"\s*$')


def parse_if_match(value):
    if value is None:
        return None
    m = IF_MATCH_RE.match(value)
    return int(m.group(1)) if m else None


def last_assistant_totals(rec):
    """Cumulative totals of the last assistant step, or (None, None) if none."""
    for st in reversed(rec["doc"]["trajectory"]):
        if st["role"] == "assistant":
            return st["output_tokens"], st["cost"]
    return None, None


def append_steps(tid, if_match, body):
    with STORE.lock:
        rec = STORE.items.get(tid)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        if rec["status"] == "finalized":
            raise already_finalized()
        if if_match is None or if_match != rec["rev"]:
            raise rev_conflict()
        if not isinstance(body, dict):
            raise validation_failed("request body must be a JSON object", None)
        if "steps" not in body:
            raise validation_failed("steps is required", "steps")
        steps = body["steps"]
        if not isinstance(steps, list):
            raise validation_failed("steps must be an array", "steps")
        if not 1 <= len(steps) <= 100:
            raise validation_failed("steps must contain between 1 and 100 steps", "steps")
        pt, pc = last_assistant_totals(rec)
        validate_steps(steps, "steps", validation_failed, pt, pc)
        backup = {k: rec[k] for k in ("steps", "final_output_tokens", "final_cost",
                                      "env_version", "step_calls", "tool_calls")}
        backup["running"] = list(rec["running"])
        backup["search"] = list(rec["search"])
        old_len = len(rec["doc"]["trajectory"])
        rec["doc"]["trajectory"].extend(steps)
        try:
            Store._extend(rec, steps)
            reparse_after_append(rec)
            run_execution(rec, old_len)
        except BaseException:
            del rec["doc"]["trajectory"][old_len:]
            rec.update(backup)
            raise
        rec["rev"] += 1
        return {
            "id": rec["id"],
            "status": rec["status"],
            "rev": rec["rev"],
            "appended": len(steps),
            "steps": rec["steps"],
            "final_output_tokens": rec["final_output_tokens"],
            "final_cost": rec["final_cost"],
            "updated_at": fmt_ts(datetime.now(timezone.utc)),
        }


def finalize_trajectory(tid, if_match, body):
    with STORE.lock:
        rec = STORE.items.get(tid)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        if rec["status"] == "finalized":
            raise already_finalized()
        if if_match is None or if_match != rec["rev"]:
            raise rev_conflict()
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise validation_failed("request body must be a JSON object", None)
        metrics = None
        if "metrics" in body:
            metrics = body["metrics"]
            validate_metrics(metrics, validation_failed)
        traj = rec["doc"]["trajectory"]
        if not any(st["role"] == "assistant" for st in traj[:-1]):
            raise validation_failed("at least one assistant step must appear before the end "
                                    "of the trajectory", "trajectory")
        if metrics is not None:
            rec["doc"]["metrics"] = metrics
        rec["status"] = "finalized"
        rec["rev"] += 1
        return {
            "id": rec["id"],
            "status": rec["status"],
            "rev": rec["rev"],
            "steps": rec["steps"],
            "final_output_tokens": rec["final_output_tokens"],
            "final_cost": rec["final_cost"],
            "metrics": rec["doc"].get("metrics", {}),
            "finalized_at": fmt_ts(datetime.now(timezone.utc)),
        }


def fork_trajectory(tid, if_match, body):
    err = validation_failed
    with STORE.lock:
        parent = STORE.items.get(tid)
        if parent is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        if if_match is None or if_match != parent["rev"]:
            raise rev_conflict()
        if not isinstance(body, dict):
            raise err("request body must be a JSON object", None)
        pdoc = parent["doc"]
        if "up_to_step" not in body:
            raise err("up_to_step is required", "up_to_step")
        up_to = body["up_to_step"]
        if not is_int(up_to):
            raise err("up_to_step must be an integer", "up_to_step")
        if not 0 <= up_to < parent["steps"]:
            raise ApiError(422, "INVALID_FORK_POINT",
                           "up_to_step must be within [0, parent.steps-1]", "up_to_step")

        status = body.get("status", "in_progress")
        if status not in ("in_progress", "finalized"):
            raise err("status must be one of in_progress, finalized", "status")

        if "date" in body:
            date = body["date"]
            dt = parse_ts(date)
            if dt is None:
                raise err("date must be an ISO-8601 UTC timestamp ending with 'Z'", "date")
            if dt > datetime.now(timezone.utc):
                raise err("date must not be in the future", "date")
        else:
            dt = datetime.now(timezone.utc).replace(microsecond=0)
            date = fmt_ts(dt)

        doc = {"date": date}
        for f in STRING_FIELDS:
            v = body.get(f, pdoc[f])
            if not isinstance(v, str) or not v:
                raise err("%s must be a non-empty string" % f, f)
            if len(v) > 200:
                raise err("%s must be at most 200 characters" % f, f)
            doc[f] = v

        metrics = body.get("metrics", {})
        validate_metrics(metrics, err)
        doc["metrics"] = metrics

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
            raise err("status finalized is only allowed when append is empty", "status")

        # Deep copy of the parent's prefix so later parent mutations can't leak in.
        prefix = json.loads(json.dumps(pdoc["trajectory"][:up_to + 1]))
        pt, pc = None, None
        for st in reversed(prefix):
            if st["role"] == "assistant":
                pt, pc = st["output_tokens"], st["cost"]
                break
        validate_steps(append, "append", err, pt, pc)

        doc["trajectory"] = prefix + append
        lineage = {"parent_id": parent["id"], "parent_rev": parent["rev"],
                   "forked_from_step": up_to, "branch": branch}
        base_state = tp.new_state()
        states, logs = [], []
        for s in parent["wd_states"]:
            if s["step_index"] <= up_to:
                states.append(s)
                base_state = s["_state"]
        logs = [e for e in parent["exec_log"] if e["step_index"] <= up_to]
        wd_base = {"states": states, "logs": logs, "state": base_state,
                   "version": parent["tp_version"] if states else None, "start": up_to + 1}
        return STORE.add(doc, dt, status=status, lineage=lineage, wd_base=wd_base)


STORE = Store()

# ---------------------------------------------------------------- environments

# name -> {"versions": [ {version, grammar, created_at, notes, sha, len} ], "active": int|None}
ENVIRONMENTS = {}


def compute_parse(rec, grammar, start=0, prev=None):
    """Per-step tool-call lists for rec's trajectory parsed with grammar.

    Steps before `start` are taken from `prev` (already parsed with the same grammar).
    """
    out = list(prev[:start]) if prev else []
    for st in rec["doc"]["trajectory"][len(out):]:
        if st["role"] == "assistant":
            out.append(extract_tool_calls(grammar, st["content"]))
        else:
            out.append([])
    return out


def apply_parse(rec, version, step_calls):
    rec["env_version"] = version
    rec["step_calls"] = step_calls
    flat = []
    for i, calls in enumerate(step_calls):
        for c in calls:
            flat.append({"step_index": i, "name": c["name"], "args_raw": c["args_raw"],
                         "span": dict(c["span"])})
    rec["tool_calls"] = flat


def reparse_after_append(rec):
    env = ENVIRONMENTS.get(rec["doc"]["environment"])
    if env is None:
        return
    version = rec["env_version"]
    if version is not None:
        grammar = env["versions"][version - 1]["grammar"]
        rec_prev = rec["step_calls"]
        apply_parse(rec, version, compute_parse(rec, grammar, len(rec_prev), rec_prev))
    elif env["active"] is not None:
        version = env["active"]
        apply_parse(rec, version, compute_parse(rec, env["versions"][version - 1]["grammar"]))


# ---------------------------------------------------------------- toolpacks

# name -> {"versions": [ {version, created_at, dir, tools, sha, len} ], "active": int|None}
TOOLPACKS = {}


def run_execution(rec, start):
    """Execute assistant steps from `start` with the active toolpack (if any)."""
    env = TOOLPACKS.get(rec["doc"]["environment"])
    if env is None or env["active"] is None:
        return
    pack = env["versions"][env["active"] - 1]
    try:
        states, logs, state = tp.execute(pack, rec["wd_state"], rec["doc"]["trajectory"],
                                         rec["step_calls"], start)
    except tp.LimitExceeded as e:
        raise validation_failed(e.message, e.suffix)
    rec["wd_states"] = rec["wd_states"] + states
    rec["exec_log"] = rec["exec_log"] + logs
    rec["wd_state"] = state
    rec["tp_version"] = pack["version"]


def upload_toolpack(name, data):
    try:
        raw, tools, members = tp.parse_toolpack(data)
    except tp.PackError as e:
        raise ApiError(e.status, e.code, e.message, e.field_path)
    with STORE.lock:
        env = TOOLPACKS.setdefault(name, {"versions": [], "active": None})
        version = len(env["versions"]) + 1
        entry = {
            "version": version,
            "created_at": fmt_ts(datetime.now(timezone.utc)),
            "dir": tp.extract_pack(name, version, members),
            "tools": tools,
            "sha": hashlib.sha256(raw).hexdigest(),
            "len": len(data),
        }
        env["versions"].append(entry)
        return {"environment": name, "version": version, "active": False,
                "created_at": entry["created_at"], "manifest_sha256": entry["sha"],
                "archive_len": entry["len"]}


def activate_toolpack(name, version_s):
    with STORE.lock:
        env = TOOLPACKS.get(name)
        if env is None or not re.fullmatch(r"\d+", version_s):
            raise ApiError(404, "NOT_FOUND", "toolpack not found")
        version = int(version_s)
        if not 1 <= version <= len(env["versions"]):
            raise ApiError(404, "NOT_FOUND", "toolpack not found")
        if env["active"] == version:
            raise ApiError(409, "CONFLICT", "toolpack version is already active")
        env["active"] = version
        return {"environment": name, "active_version": version,
                "activated_at": fmt_ts(datetime.now(timezone.utc))}


def list_toolpacks(name):
    with STORE.lock:
        env = TOOLPACKS.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment has no toolpacks")
        return {"environment": name, "active_version": env["active"],
                "items": [{"version": v["version"], "active": v["version"] == env["active"],
                           "created_at": v["created_at"]} for v in reversed(env["versions"])]}


def fetch_file(tid, params):
    si = single(params, "step_index")
    path = single(params, "path")
    if si is None or path is None or path == "":
        raise bad_query("step_index and path are required")
    if not re.fullmatch(r"\s*-?\d+\s*", si):
        raise bad_query("step_index must be an integer", "step_index")
    si = int(si)
    with STORE.lock:
        rec = STORE.items.get(tid)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found")
        if rec["tp_version"] is None and not rec["wd_states"]:
            raise ApiError(409, "NOT_EXECUTED", "no toolpack was executed for this trajectory")
        st = next((s for s in rec["wd_states"] if s["step_index"] == si), None)
        if st is None:
            raise ApiError(404, "NOT_FOUND", "no working directory state for step")
        parts = [x for x in path.split("/") if x not in ("", ".")]
        data = st["_state"]["files"].get("/".join(parts)) if ".." not in parts else None
        if data is None:
            raise ApiError(404, "NOT_FOUND", "file not found")
        return data


def upload_grammar(name, body):
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object", None)
    if "grammar" not in body:
        raise invalid("grammar is required", "grammar")
    text = body["grammar"]
    if not isinstance(text, str) or not text:
        raise invalid("grammar must be a non-empty string", "grammar")
    raw = text.encode("utf-8", "surrogatepass")
    if len(raw) > MAX_GRAMMAR_BYTES:
        raise invalid("grammar must be at most %d bytes" % MAX_GRAMMAR_BYTES, "grammar")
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
            raise invalid("notes must be at most %d characters" % MAX_NOTES, "notes")
    try:
        grammar = compile_grammar(text)
    except GrammarError as e:
        raise ApiError(422, "INVALID_GRAMMAR", "invalid grammar: %s" % e, "grammar")

    with STORE.lock:
        env = ENVIRONMENTS.get(name)
        versions = env["versions"] if env else []
        version = len(versions) + 1
        entry = {
            "version": version,
            "grammar": grammar,
            "created_at": fmt_ts(datetime.now(timezone.utc)),
            "notes": notes,
            "sha": hashlib.sha256(raw).hexdigest(),
            "len": len(raw),
        }
        updates = []
        if activate:
            # Compute everything first; commit only if all parses succeed.
            try:
                for rec in STORE.items.values():
                    if rec["doc"]["environment"] == name:
                        updates.append((rec, compute_parse(rec, grammar)))
            except Exception:
                raise ApiError(500, "INTERNAL", "reparse failed")
        if env is None:
            env = {"versions": [], "active": None}
            ENVIRONMENTS[name] = env
        env["versions"].append(entry)
        if activate:
            env["active"] = version
            for rec, step_calls in updates:
                apply_parse(rec, version, step_calls)
        return {
            "environment": name,
            "version": version,
            "active": env["active"] == version,
            "created_at": entry["created_at"],
            "grammar_sha256": entry["sha"],
            "grammar_len": entry["len"],
        }


def list_versions(name):
    with STORE.lock:
        env = ENVIRONMENTS.get(name)
        if env is None or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment not found")
        return {
            "environment": name,
            "active_version": env["active"],
            "items": [{"version": v["version"], "active": v["version"] == env["active"],
                       "created_at": v["created_at"], "notes": v["notes"]}
                      for v in reversed(env["versions"])],
        }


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
        "status": rec["status"],
        "rev": rec["rev"],
        "lineage": dict(rec["lineage"]),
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
    v = single(params, "status")
    if v is not None:
        if v not in ("in_progress", "finalized"):
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = v
    v = single(params, "parent_id")
    if v is not None:
        f["parent_id"] = v
    v = single(params, "has_parent")
    if v is not None:
        if v.lower() not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = v.lower() == "true"
    v = single(params, "q")
    if v is not None and v != "":
        f["q"] = v.lower()
    v = single(params, "has_tools")
    if v is not None:
        if v.lower() not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = v.lower() == "true"
    v = single(params, "tool_name")
    if v is not None:
        f["tool_name"] = v
    v = single(params, "env_version")
    if v is not None:
        if not re.fullmatch(r"\s*-?\d+\s*", v):
            raise bad_query("env_version must be an integer", "env_version")
        f["env_version"] = int(v)
    v = single(params, "toolpack_version")
    if v is not None:
        if not re.fullmatch(r"\s*-?\d+\s*", v):
            raise bad_query("toolpack_version must be an integer", "toolpack_version")
        f["toolpack_version"] = int(v)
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
    if "status" in f and rec["status"] != f["status"]:
        return False
    if "parent_id" in f and rec["lineage"]["parent_id"] != f["parent_id"]:
        return False
    if "has_parent" in f and (rec["lineage"]["parent_id"] is not None) != f["has_parent"]:
        return False
    if "q" in f and not any(f["q"] in t for t in rec["search"]):
        return False
    if "has_tools" in f and bool(rec["tool_calls"]) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(c["name"] == f["tool_name"] for c in rec["tool_calls"]):
        return False
    if "env_version" in f and rec["env_version"] != f["env_version"]:
        return False
    if "toolpack_version" in f and rec["tp_version"] != f["toolpack_version"]:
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
    with STORE.lock:
        recs = [r for r in STORE.items.values() if matches(r, f)]
        recs.sort(key=lambda r: r["id"])
        recs.sort(key=lambda r: r["dt"], reverse=True)
        page = recs[offset:offset + limit]
        items = []
        for r in page:
            it = summary(r)
            it["environment_version"] = r["env_version"]
            it["tool_call_count"] = len(r["tool_calls"])
            it["toolpack_version"] = r["tp_version"]
            items.append(it)
    nxt = offset + limit
    return {
        "items": items,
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
    with STORE.lock:
        recs = [r for r in STORE.items.values() if matches(r, f)]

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
        self.send_raw_json(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def send_raw_json(self, status, body):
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
                m = re.fullmatch(r"/trajectories/([^/]+)/fork", path)
                if m:
                    return self.handle_fork(m.group(1))
                m = re.fullmatch(r"/trajectories/([^/]+)/(steps|finalize)", path)
                if m:
                    return self.handle_mutation(m.group(1), m.group(2))
                m = re.fullmatch(r"/environments/([^/]+)/versions", path)
                if m:
                    body = self._read_json_body(invalid)
                    return self.send_json(201, upload_grammar(unquote(m.group(1)), body))
                m = re.fullmatch(r"/environments/([^/]+)/toolpacks", path)
                if m:
                    return self.handle_toolpack_upload(unquote(m.group(1)))
                m = re.fullmatch(r"/environments/([^/]+)/toolpacks/([^/]+)/activate", path)
                if m:
                    self._discard_body()
                    return self.send_json(200, activate_toolpack(unquote(m.group(1)),
                                                                 unquote(m.group(2))))
                self._discard_body()
            elif method == "GET":
                if path == "/trajectories":
                    return self.send_json(200, search(params))
                if path == "/reports":
                    return self.send_json(200, report(params))
                m = re.fullmatch(r"/environments/([^/]+)/versions", path)
                if m:
                    return self.send_json(200, list_versions(unquote(m.group(1))))
                m = re.fullmatch(r"/environments/([^/]+)/toolpacks", path)
                if m:
                    return self.send_json(200, list_toolpacks(unquote(m.group(1))))
                m = re.fullmatch(r"/trajectories/([^/]+)/files", path)
                if m:
                    data = fetch_file(m.group(1), params)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                m = re.fullmatch(r"/trajectories/([^/]+)(/totals)?", path)
                if m:
                    with STORE.lock:
                        rec = STORE.items.get(m.group(1))
                        if rec is None:
                            raise ApiError(404, "NOT_FOUND", "trajectory not found")
                        if m.group(2):
                            body = json.dumps({"id": rec["id"], "running_totals": rec["running"]},
                                              ensure_ascii=False)
                        else:
                            body = json.dumps({
                                "id": rec["id"],
                                "status": rec["status"],
                                "rev": rec["rev"],
                                "lineage": rec["lineage"],
                                "record": rec["doc"],
                                "derived": {"steps": rec["steps"],
                                            "final_output_tokens": rec["final_output_tokens"],
                                            "final_cost": rec["final_cost"],
                                            "tool_calls": rec["tool_calls"],
                                            "tool_call_count": len(rec["tool_calls"]),
                                            "wd": {"step_states": [
                                                {k: s[k] for k in ("step_index", "after_hash",
                                                                   "files")}
                                                for s in rec["wd_states"]],
                                                "active_toolpack_version": rec["tp_version"]},
                                            "exec_log": rec["exec_log"]},
                                "environment_version": rec["env_version"],
                            }, ensure_ascii=False)
                    return self.send_raw_json(200, body.encode("utf-8"))
            else:
                self._discard_body()
            raise ApiError(404, "NOT_FOUND", "resource not found")
        except ApiError as e:
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", str(e) or "internal error"))

    def _content_length(self):
        length_h = self.headers.get("Content-Length")
        try:
            return max(int(length_h), 0) if length_h else 0
        except ValueError:
            return 0

    def _read_json_body(self, invalid_err, optional=False):
        """Read and parse the JSON request body.

        With optional=True an empty body yields None and needs no Content-Type.
        """
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        length = self._content_length()
        if optional and length == 0:
            return None
        if ctype != "application/json":
            self._discard_body()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json")
        if length > MAX_PAYLOAD:
            self._discard_body()
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError):
            raise invalid_err("request body is not valid JSON", None)

    def handle_toolpack_upload(self, name):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        length = self._content_length()
        if ctype not in ("application/zip", "application/x-zip-compressed"):
            self._discard_body()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/zip")
        if length > tp.MAX_ARCHIVE:
            self._discard_body()
            raise invalid("archive must be at most 10 MB", None)
        data = self.rfile.read(length) if length > 0 else b""
        self.send_json(201, upload_toolpack(name, data))

    def handle_mutation(self, tid, action):
        if action == "steps":
            body = self._read_json_body(validation_failed)
        else:
            body = self._read_json_body(validation_failed, optional=True)
        if_match = parse_if_match(self.headers.get("If-Match"))
        if action == "steps":
            out = append_steps(tid, if_match, body)
        else:
            out = finalize_trajectory(tid, if_match, body)
        self.send_json(200, out)

    def handle_fork(self, tid):
        body = self._read_json_body(validation_failed)
        if_match = parse_if_match(self.headers.get("If-Match"))
        rec = fork_trajectory(tid, if_match, body)
        out = summary(rec)
        out["created_at"] = rec["created_at"]
        self.send_json(201, out)

    def handle_create(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        length = self._content_length()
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
        with STORE.lock:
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
    sys.setrecursionlimit(20000)
    try:  # deep (recursive) grammars need a larger thread stack
        threading.stack_size(64 * 1024 * 1024)
    except (ValueError, RuntimeError):
        pass
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    tp.base_dir()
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
