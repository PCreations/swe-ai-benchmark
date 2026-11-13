#!/usr/bin/env python3
"""Agent trajectories REST API (in-process storage, stdlib only)."""
import argparse
import base64
import binascii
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

MAX_PAYLOAD = 5 * 1024 * 1024
ROLES = ("user", "system", "assistant", "environment")
STATUSES = ("in_progress", "finalized")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?Z$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

STORE = {}  # id -> entry
STORE_ORDER = []
LOCK = threading.RLock()


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def invalid(message, path):
    return ApiError(400, "INVALID_INPUT", message, path)


def unprocessable(message, path):
    return ApiError(422, "VALIDATION_FAILED", message, path)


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

def root_lineage():
    return {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}


def validate_nonempty_str(doc, key, maxlen, invalid=invalid):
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
    validate_metrics(doc["metrics"], invalid)

    # trajectory
    if "trajectory" not in doc:
        raise invalid("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise invalid("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise invalid("trajectory must contain at least one step", "trajectory")

    validate_steps(traj, "trajectory", None, None, invalid)

    if "status" in doc:
        st = doc["status"]
        if not isinstance(st, str) or st not in STATUSES:
            raise invalid("status must be one of in_progress, finalized", "status")
    return dt


def validate_metrics(metrics, err):
    if not isinstance(metrics, dict):
        raise err("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise err("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        path = "metrics.%s" % k
        if not isinstance(k, str) or len(k) == 0:
            raise err("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise err("metrics keys must be at most 64 characters", path)
        if not isinstance(v, (str, int, float, bool)) or v is None:
            raise err("metrics values must be string, number, or boolean", path)


def validate_steps(traj, prefix, prev_out, prev_cost, err):
    for i, step in enumerate(traj):
        base = "%s[%d]" % (prefix, i)
        if not isinstance(step, dict):
            raise err("step must be an object", base)
        if "role" not in step:
            raise err("role is required", base + ".role")
        role = step["role"]
        if not isinstance(role, str) or role not in ROLES:
            raise err("role must be one of user, system, assistant, environment", base + ".role")
        if "content" not in step:
            raise err("content is required", base + ".content")
        content = step["content"]
        if not isinstance(content, str):
            raise err("content must be a string", base + ".content")
        if len(content) == 0:
            raise err("content must be a non-empty string", base + ".content")
        if len(content) > 50000:
            raise err("content must be at most 50000 characters", base + ".content")

        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                if f not in step or step[f] is None:
                    raise err("assistant.%s is required and must not be null" % f, "%s.%s" % (base, f))
                v = step[f]
                if not is_int(v):
                    raise err("assistant.%s must be an integer" % f, "%s.%s" % (base, f))
                if v < 0:
                    raise err("assistant.%s must be >= 0" % f, "%s.%s" % (base, f))
            if "cost" not in step or step["cost"] is None:
                raise err("assistant.cost is required and must not be null", base + ".cost")
            c = step["cost"]
            if not is_num(c):
                raise err("assistant.cost must be a number", base + ".cost")
            if c < 0:
                raise err("assistant.cost must be >= 0", base + ".cost")
            out = step["output_tokens"]
            if prev_out is not None and out < prev_out:
                raise err(
                    "assistant.output_tokens must be cumulative and non-decreasing across assistant steps",
                    base + ".output_tokens")
            if prev_cost is not None and c < prev_cost:
                raise err(
                    "assistant.cost must be cumulative and non-decreasing across assistant steps",
                    base + ".cost")
            prev_out, prev_cost = out, c
        else:
            for f in ("input_tokens", "output_tokens", "cost"):
                if f in step and step[f] is not None:
                    raise err("%s.%s must be null for non-assistant steps" % (role, f),
                              "%s.%s" % (base, f))
    return prev_out, prev_cost


def last_assistant_totals(traj):
    out = cost = None
    for step in traj:
        if step["role"] == "assistant":
            out, cost = step["output_tokens"], step["cost"]
    return out, cost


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
    st = get_single(params, "status")
    if st is not None:
        if st not in STATUSES:
            raise bad_query("status must be one of in_progress, finalized", "status")
        f["status"] = st
    q = get_single(params, "q")
    if q is not None:
        f["q"] = q.lower()
    pid = get_single(params, "parent_id")
    if pid is not None:
        f["parent_id"] = pid.strip().lower()
    hp = get_single(params, "has_parent")
    if hp is not None:
        hv = hp.strip().lower()
        if hv not in ("true", "false"):
            raise bad_query("has_parent must be true or false", "has_parent")
        f["has_parent"] = hv == "true"
    ht = get_single(params, "has_tools")
    if ht is not None:
        hv = ht.strip().lower()
        if hv not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = hv == "true"
    tn = get_single(params, "tool_name")
    if tn is not None:
        f["tool_name"] = tn
    ev = get_single(params, "env_version")
    if ev is not None:
        if not re.match(r"^\s*-?\d+\s*$", ev):
            raise bad_query("env_version must be an integer", "env_version")
        f["env_version"] = int(ev.strip())
    return f


def matches(entry, f):
    doc = entry["record"]
    for key in ("task", "environment", "model", "framework"):
        if key in f and doc[key] != f[key]:
            return False
    if "status" in f and entry["status"] != f["status"]:
        return False
    lin = entry["lineage"]
    if "parent_id" in f and lin["parent_id"] != f["parent_id"]:
        return False
    if "has_parent" in f and (lin["parent_id"] is not None) != f["has_parent"]:
        return False
    d = entry["derived"]
    if "has_tools" in f and (d.get("tool_call_count", 0) > 0) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(t["name"] == f["tool_name"] for t in d.get("tool_calls", [])):
        return False
    if "env_version" in f and entry.get("environment_version") != f["env_version"]:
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
        "status": entry["status"],
        "rev": entry["rev"],
        "lineage": dict(entry["lineage"]),
        "environment_version": entry.get("environment_version"),
        "tool_call_count": d.get("tool_call_count", 0),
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
    with LOCK:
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


# ---------------------------------------------------------------- EBNF grammars

class GrammarError(Exception):
    pass


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0"}


def tokenize_ebnf(src):
    toks = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if src.startswith("(*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("(*", j):
                    depth += 1
                    j += 2
                elif src.startswith("*)", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                raise GrammarError("unterminated comment")
            i = j
            continue
        if c in "'\"`":
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise GrammarError("unterminated terminal string")
                ch = src[j]
                if ch == c:
                    break
                if ch == "\\" and j + 1 < n and src[j + 1] in _ESCAPES:
                    buf.append(_ESCAPES[src[j + 1]])
                    j += 2
                    continue
                buf.append(ch)
                j += 1
            toks.append(("STR", "".join(buf)))
            i = j + 1
            continue
        if c == "?":
            j = src.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence")
            toks.append(("SPECIAL", src[i + 1:j]))
            i = j + 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(("ID", src[i:j]))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and src[j].isdigit():
                j += 1
            toks.append(("INT", int(src[i:j])))
            i = j
            continue
        if src.startswith("::=", i):
            toks.append(("P", "="))
            i += 3
            continue
        two = src[i:i + 2]
        if two in ("(/", "/)", "(:", ":)"):
            toks.append(("P", {"(/": "[", "/)": "]", "(:": "{", ":)": "}"}[two]))
            i += 2
            continue
        if c in "=;.,|{}[]()-*":
            toks.append(("P", ";" if c == "." else c))
            i += 1
            continue
        raise GrammarError("unexpected character %r" % c)
    toks.append(("EOF", None))
    return toks


class _EbnfParser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, val):
        t = self.next()
        if t != ("P", val):
            raise GrammarError("expected %r" % val)

    def syntax(self):
        rules = {}
        while self.peek()[0] != "EOF":
            t = self.next()
            if t[0] != "ID":
                raise GrammarError("expected rule name")
            self.expect("=")
            body = self.definitions()
            self.expect(";")
            if t[1] in rules:
                raise GrammarError("duplicate rule %s" % t[1])
            rules[t[1]] = body
        if not rules:
            raise GrammarError("grammar defines no rules")
        return rules

    def definitions(self):
        alts = [self.single()]
        while self.peek() == ("P", "|"):
            self.next()
            alts.append(self.single())
        return alts[0] if len(alts) == 1 else ("alt", alts)

    def single(self):
        terms = [self.term()]
        while self.peek() == ("P", ","):
            self.next()
            terms.append(self.term())
        return terms[0] if len(terms) == 1 else ("seq", terms)

    def term(self):
        a = self.factor()
        if self.peek() == ("P", "-"):
            self.next()
            b = self.factor()
            return ("exc", a, b)
        return a

    def factor(self):
        t = self.peek()
        if t[0] == "INT":
            self.next()
            self.expect("*")
            return ("n", t[1], self.primary())
        return self.primary()

    def primary(self):
        t = self.peek()
        if t[0] == "P" and t[1] in "{[(":
            self.next()
            inner = self.definitions()
            close = {"{": "}", "[": "]", "(": ")"}[t[1]]
            self.expect(close)
            if t[1] == "{":
                return ("rep", inner)
            if t[1] == "[":
                return ("opt", inner)
            return inner
        if t[0] == "STR":
            self.next()
            return ("t", t[1])
        if t[0] == "SPECIAL":
            self.next()
            return ("sp", special_to_regex(t[1]))
        if t[0] == "ID":
            self.next()
            return ("ref", t[1])
        if t[0] == "P" and t[1] in "|,;)]}-":
            return ("empty",)
        raise GrammarError("unexpected token")


_ANY = r"[\s\S]"
_BUILTINS = {
    "letter": "[A-Za-z]", "letters": "[A-Za-z]", "digit": "[0-9]", "digits": "[0-9]",
    "decimal_digit": "[0-9]", "alnum": "[A-Za-z0-9]", "alphanumeric": "[A-Za-z0-9]",
    "hex_digit": "[0-9A-Fa-f]", "whitespace": r"\s", "white_space": r"\s", "space": " ",
    "newline": r"(?:\r\n|\n|\r)", "tab": r"\t", "character": _ANY, "char": _ANY,
    "any_char": _ANY, "any_character": _ANY, "anychar": _ANY, "any": _ANY,
    "upper": "[A-Z]", "lower": "[a-z]", "uppercase_letter": "[A-Z]",
    "lowercase_letter": "[a-z]",
}

_KEYWORD_CHARS = [
    ("double quotes", '"'), ("double quote", '"'), ("double-quote", '"'), ("dquote", '"'),
    ("single quotes", "'"), ("single quote", "'"), ("single-quote", "'"), ("apostrophe", "'"),
    ("backticks", "`"), ("backtick", "`"), ("back-tick", "`"), ("backquote", "`"),
    ("quotes", "\"'"), ("quote", '"'),
    ("newlines", "\n\r"), ("newline", "\n\r"), ("new line", "\n\r"), ("line break", "\n\r"),
    ("linefeed", "\n"), ("line feed", "\n"), ("carriage return", "\r"),
    ("tabs", "\t"), ("tab", "\t"), ("whitespace", " \t\n\r\f\v"), ("white space", " \t\n\r\f\v"),
    ("spaces", " "), ("space", " "), ("backslash", "\\"), ("slash", "/"),
    ("curly braces", "{}"), ("braces", "{}"), ("brace", "{}"),
    ("square brackets", "[]"), ("brackets", "[]"), ("bracket", "[]"),
    ("parentheses", "()"), ("parenthesis", "()"), ("parens", "()"), ("paren", "()"),
    ("angle brackets", "<>"), ("less than", "<"), ("greater than", ">"),
    ("commas", ","), ("comma", ","), ("semicolon", ";"), ("colon", ":"), ("pipe", "|"),
    ("hash", "#"), ("equals", "="), ("ampersand", "&"), ("asterisk", "*"), ("star", "*"),
    ("period", "."), ("dot", "."), ("question mark", "?"), ("percent", "%"), ("dollar", "$"),
    ("at sign", "@"), ("tilde", "~"), ("caret", "^"), ("underscore", "_"), ("hyphen", "-"),
    ("dash", "-"), ("plus", "+"),
]


def _base_class(low):
    for words, rx in (("letter or digit", "[A-Za-z0-9]"), ("alphanumeric", "[A-Za-z0-9]"),
                      ("letter", "[A-Za-z]"), ("digit", "[0-9]"), ("whitespace", r"\s"),
                      ("white space", r"\s"), ("newline", r"(?:\r\n|\n|\r)"),
                      ("printable", r"[^\x00-\x1f\x7f]")):
        if words in low:
            return rx
    return _ANY


def special_to_regex(text):
    low = " ".join(text.lower().split())
    m = re.search(r"\b(except|but not|other than|excluding|but)\b", low)
    if not m:
        stripped = text.strip()
        qm = re.fullmatch(r"'([^']*)'|\"([^\"]*)\"", stripped)
        if qm:
            return re.escape(qm.group(1) if qm.group(1) is not None else qm.group(2))
        return _base_class(low)
    base = _base_class(low[:m.start()])
    # locate the exclusion part in the original text (case-insensitive)
    om = re.search(r"\b(except|but not|other than|excluding|but)\b", text, re.I)
    rest = text[om.end():]
    chars = set()

    def take_quoted(mm):
        chars.update(mm.group(1) or mm.group(2) or mm.group(3) or "")
        return " "
    rest = re.sub(r"'([^']+)'|\"([^\"]+)\"|`([^`]+)`", take_quoted, rest)
    lrest = rest.lower()
    for word, cs in _KEYWORD_CHARS:
        if word in lrest:
            chars.update(cs)
            lrest = lrest.replace(word, " ")
    for ch in lrest:
        if not ch.isalnum() and not ch.isspace():
            chars.add(ch)
    if not chars:
        return base
    cls = "".join(re.escape(ch) for ch in sorted(chars))
    if base == _ANY:
        return "[^%s]" % cls
    return "(?:(?![%s])%s)" % (cls, base)


REQUIRED_RULES = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
MAX_PATTERN = 2000000


def _reachable(rules, start):
    seen, stack = set(), [start]
    while stack:
        r = stack.pop()
        if r in seen or r not in rules:
            continue
        seen.add(r)
        todo = [rules[r]]
        while todo:
            nd = todo.pop()
            k = nd[0]
            if k == "ref":
                stack.append(nd[1])
            elif k in ("seq", "alt"):
                todo.extend(nd[1])
            elif k in ("opt", "rep"):
                todo.append(nd[1])
            elif k == "n":
                todo.append(nd[2])
            elif k == "exc":
                todo.extend([nd[1], nd[2]])
    return seen


class _Compiler:
    def __init__(self, rules, max_depth):
        self.rules = rules
        self.max_depth = max_depth
        self.groups = {"TOOL_NAME": [], "TOOL_ARGS": []}
        self.counter = 0
        self.stack = []
        self.size = 0

    def emit(self, nd):
        s = self._emit(nd)
        self.size += len(s)
        if self.size > MAX_PATTERN * 4:
            raise GrammarError("grammar too large to compile")
        return s

    def _emit(self, nd):
        k = nd[0]
        if k == "t":
            return re.escape(nd[1])
        if k == "sp":
            return nd[1]
        if k == "empty":
            return ""
        if k == "seq":
            return "".join("(?:%s)" % self.emit(x) for x in nd[1])
        if k == "alt":
            return "(?:%s)" % "|".join(self.emit(x) for x in nd[1])
        if k == "opt":
            return "(?:%s)?" % self.emit(nd[1])
        if k == "rep":
            return "(?:%s)*" % self.emit(nd[1])
        if k == "n":
            return "(?:%s){%d}" % (self.emit(nd[2]), nd[1])
        if k == "exc":
            return "(?:(?!%s)(?:%s))" % (self.emit(nd[2]), self.emit(nd[1]))
        if k == "ref":
            name = nd[1]
            capture = name in self.groups and name not in self.stack
            if capture:
                g = "g%d" % self.counter
                self.counter += 1
                self.groups[name].append(g)
            if name not in self.rules:
                b = _BUILTINS.get(name.lower())
                if b is None:
                    raise GrammarError("undefined nonterminal %s" % name)
                inner = b
            else:
                if self.stack.count(name) >= self.max_depth:
                    return "(?!)"
                self.stack.append(name)
                try:
                    inner = self.emit(self.rules[name])
                finally:
                    self.stack.pop()
            if capture:
                return "(?P<%s>%s)" % (g, inner)
            return "(?:%s)" % inner
        raise GrammarError("unknown node")


class CompiledGrammar:
    def __init__(self, pattern, name_groups, args_groups):
        self.pattern = pattern
        self.name_groups = name_groups
        self.args_groups = args_groups

    def extract(self, content):
        res = []
        for m in self.pattern.finditer(content):
            s, e = m.span()
            if e <= s:
                continue
            name = args = None
            for g in self.name_groups:
                if m.group(g) is not None:
                    name = m.group(g)
                    break
            for g in self.args_groups:
                if m.group(g) is not None:
                    args = m.group(g)
                    break
            bs = len(content[:s].encode("utf-8"))
            be = bs + len(content[s:e].encode("utf-8"))
            res.append({"name": name if name is not None else "",
                        "args_raw": args if args is not None else "",
                        "span": {"start": bs, "end": be}})
        res.sort(key=lambda t: (t["span"]["start"], t["span"]["end"], t["name"], t["args_raw"]))
        return res


def compile_grammar(src):
    old = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old, 20000))
    try:
        rules = _EbnfParser(tokenize_ebnf(src)).syntax()
        for r in REQUIRED_RULES:
            if r not in rules:
                raise GrammarError("grammar must define %s" % r)
        reach = _reachable(rules, "TOOL_CALL")
        for r in ("TOOL_NAME", "TOOL_ARGS"):
            if r not in reach:
                raise GrammarError("%s must be referenced within TOOL_CALL" % r)
        last_err = None
        for depth in (12, 6, 3, 1):
            try:
                c = _Compiler(rules, depth)
                pat = c.emit(("ref", "TOOL_CALL"))
                if len(pat) > MAX_PATTERN:
                    raise GrammarError("grammar too large to compile")
                compiled = re.compile(pat)
                return CompiledGrammar(compiled, c.groups["TOOL_NAME"], c.groups["TOOL_ARGS"])
            except GrammarError as e:
                if "undefined" in str(e):
                    raise
                last_err = e
            except (re.error, OverflowError, RecursionError, MemoryError) as e:
                last_err = GrammarError(str(e))
        raise last_err or GrammarError("grammar could not be compiled")
    except RecursionError:
        raise GrammarError("grammar nesting too deep")
    finally:
        sys.setrecursionlimit(old)


# environment name -> {"versions": [..], "active": int|None}
ENVIRONMENTS = {}


def active_grammar(env_name):
    env = ENVIRONMENTS.get(env_name)
    if not env or env["active"] is None:
        return None
    return env["active"]


def grammar_for(env_name, version):
    env = ENVIRONMENTS.get(env_name)
    if not env or version is None:
        return None
    for v in env["versions"]:
        if v["version"] == version:
            return v["compiled"]
    return None


def parse_tool_calls(traj, compiled):
    calls = []
    if compiled is None:
        return calls
    for i, step in enumerate(traj):
        if step.get("role") != "assistant":
            continue
        try:
            found = compiled.extract(step["content"])
        except Exception:
            found = []
        for t in found:
            calls.append({"step_index": i, "name": t["name"], "args_raw": t["args_raw"],
                          "span": t["span"]})
    return calls


def compute_derived(doc, env_version):
    d = derive(doc)
    calls = parse_tool_calls(doc["trajectory"], grammar_for(doc["environment"], env_version))
    d["tool_calls"] = calls
    d["tool_call_count"] = len(calls)
    return d


def apply_parse(entry, env_version):
    """Recompute derived data for entry using the given grammar version (LOCK held)."""
    entry["derived"] = compute_derived(entry["record"], env_version)
    entry["environment_version"] = env_version


def utf8_len(s):
    return len(s.encode("utf-8"))


def create_env_version(name, body):
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object", None)
    if "grammar" not in body or body["grammar"] is None:
        raise invalid("grammar is required", "grammar")
    g = body["grammar"]
    if not isinstance(g, str):
        raise invalid("grammar must be a string", "grammar")
    if g.strip() == "":
        raise invalid("grammar must be a non-empty string", "grammar")
    glen = utf8_len(g)
    if glen > 200000:
        raise invalid("grammar must be at most 200000 bytes", "grammar")
    activate = body.get("activate")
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
        compiled = compile_grammar(g)
    except GrammarError as e:
        raise ApiError(422, "INVALID_GRAMMAR", "invalid grammar: %s" % e, "grammar")
    created = fmt_dt(datetime.now(timezone.utc))
    with LOCK:
        env = ENVIRONMENTS.setdefault(name, {"versions": [], "active": None})
        version = len(env["versions"]) + 1
        rec = {"version": version, "grammar": g, "compiled": compiled, "created_at": created,
               "notes": notes, "grammar_sha256": hashlib.sha256(g.encode("utf-8")).hexdigest(),
               "grammar_len": glen}
        if activate:
            try:
                updates = []
                for tid in STORE_ORDER:
                    e = STORE[tid]
                    if e["record"]["environment"] == name:
                        d = derive(e["record"])
                        calls = parse_tool_calls(e["record"]["trajectory"], compiled)
                        d["tool_calls"] = calls
                        d["tool_call_count"] = len(calls)
                        updates.append((e, d))
            except Exception:
                if not env["versions"]:
                    ENVIRONMENTS.pop(name, None)
                raise ApiError(500, "INTERNAL", "reparse failed", None)
            env["versions"].append(rec)
            env["active"] = version
            for e, d in updates:
                e["derived"] = d
                e["environment_version"] = version
        else:
            env["versions"].append(rec)
        return {"environment": name, "version": version, "active": env["active"] == version,
                "created_at": created, "grammar_sha256": rec["grammar_sha256"],
                "grammar_len": glen}


def list_env_versions(name):
    with LOCK:
        env = ENVIRONMENTS.get(name)
        if not env or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment not found", None)
        items = [{"version": v["version"], "active": v["version"] == env["active"],
                  "created_at": v["created_at"], "notes": v["notes"]}
                 for v in sorted(env["versions"], key=lambda v: -v["version"])]
        return {"environment": name, "active_version": env["active"], "items": items}


# ---------------------------------------------------------------- HTTP

def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentTrajectoriesAPI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, status, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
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
            if len(segs) == 3 and segs[0] == "trajectories" and segs[2] in ("steps", "finalize", "fork"):
                if method != "POST":
                    self._drain()
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed", None)
                if segs[2] == "steps":
                    return self.append_steps(segs[1])
                if segs[2] == "fork":
                    return self.fork(segs[1])
                return self.finalize(segs[1])
            if len(segs) in (2, 3) and segs[0] == "trajectories" and (len(segs) == 2 or segs[2] == "totals"):
                self._drain()
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed", None)
                with LOCK:
                    entry = STORE.get(segs[1])
                if entry is None:
                    raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
                if len(segs) == 2:
                    with LOCK:
                        body = {"id": entry["id"], "status": entry["status"], "rev": entry["rev"],
                                "record": entry["record"], "derived": dict(entry["derived"]),
                                "created_at": entry["created_at"],
                                "updated_at": entry["updated_at"],
                                "lineage": entry["lineage"],
                                "environment_version": entry.get("environment_version")}
                        if entry.get("finalized_at"):
                            body["finalized_at"] = entry["finalized_at"]
                        body = json.loads(json.dumps(body))
                    return self.send_json(200, body, {"ETag": 'W/"%d"' % body["rev"]})
                return self.send_json(200, running_totals(entry))
            if len(segs) == 3 and segs[0] == "environments" and segs[2] == "versions":
                name = unquote(segs[1])
                if method == "POST":
                    return self.post_env_version(name)
                self._drain()
                if method == "GET":
                    return self.send_json(200, list_env_versions(name))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed", None)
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

    def read_body(self):
        """Read request body; returns (raw_bytes, has_body). Raises 413."""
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
        if len(raw) > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit", None)
        return raw

    def is_json_ctype(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        return ctype == "application/json"

    def require_json(self):
        if not self.is_json_ctype():
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json", None)

    @staticmethod
    def parse_json(raw, err):
        try:
            return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except Exception:
            raise err("request body must be valid JSON", None)

    def if_match_rev(self):
        v = self.headers.get("If-Match")
        if v is None:
            return None
        m = re.match(r'^\s*(?:W/)?"?\s*(\d+)\s*"?\s*$', v)
        if not m:
            return None
        return int(m.group(1))

    def check_mutable(self, tid):
        """Must be called with LOCK held."""
        entry = STORE.get(tid)
        if entry is None:
            raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        if entry["status"] != "in_progress":
            raise ApiError(409, "ALREADY_FINALIZED", "trajectory is finalized and cannot be mutated", None)
        rev = self.if_match_rev()
        if rev is None or rev != entry["rev"]:
            raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry", None)
        return entry

    def append_steps(self, tid):
        raw = self.read_body()
        with LOCK:
            if tid not in STORE:
                raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        self.require_json()
        with LOCK:
            entry = self.check_mutable(tid)
            body = self.parse_json(raw, unprocessable)
            if not isinstance(body, dict):
                raise unprocessable("request body must be a JSON object", None)
            if "steps" not in body:
                raise unprocessable("steps is required", "steps")
            steps = body["steps"]
            if not isinstance(steps, list):
                raise unprocessable("steps must be an array", "steps")
            if len(steps) < 1 or len(steps) > 100:
                raise unprocessable("steps must contain between 1 and 100 items", "steps")
            traj = entry["record"]["trajectory"]
            prev_out, prev_cost = last_assistant_totals(traj)
            validate_steps(steps, "steps", prev_out, prev_cost, unprocessable)
            traj.extend(steps)
            ev = entry.get("environment_version")
            if ev is None:
                ev = active_grammar(entry["record"]["environment"])
            apply_parse(entry, ev)
            entry["rev"] += 1
            entry["record"]["rev"] = entry["rev"]
            now = fmt_dt(datetime.now(timezone.utc))
            entry["updated_at"] = now
            d = entry["derived"]
            resp = {"id": tid, "status": entry["status"], "rev": entry["rev"],
                    "appended": len(steps), "steps": d["steps"],
                    "final_output_tokens": d["final_output_tokens"],
                    "final_cost": d["final_cost"], "updated_at": now}
        self.send_json(200, resp, {"ETag": 'W/"%d"' % resp["rev"]})

    def finalize(self, tid):
        raw = self.read_body()
        with LOCK:
            if tid not in STORE:
                raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        has_body = len(raw.strip()) > 0
        if has_body:
            self.require_json()
        with LOCK:
            entry = self.check_mutable(tid)
            new_metrics = None
            if has_body:
                body = self.parse_json(raw, unprocessable)
                if not isinstance(body, dict):
                    raise unprocessable("request body must be a JSON object", None)
                if "metrics" in body and body["metrics"] is not None:
                    validate_metrics(body["metrics"], unprocessable)
                    new_metrics = body["metrics"]
            traj = entry["record"]["trajectory"]
            if not any(s["role"] == "assistant" for s in traj[:-1]):
                raise unprocessable(
                    "at least one assistant step must appear before the end of the trajectory",
                    "trajectory")
            if new_metrics is not None:
                entry["record"]["metrics"] = new_metrics
            entry["status"] = "finalized"
            entry["record"]["status"] = "finalized"
            entry["rev"] += 1
            entry["record"]["rev"] = entry["rev"]
            now = fmt_dt(datetime.now(timezone.utc))
            entry["updated_at"] = now
            entry["finalized_at"] = now
            d = entry["derived"]
            resp = {"id": tid, "status": "finalized", "rev": entry["rev"], "steps": d["steps"],
                    "final_output_tokens": d["final_output_tokens"],
                    "final_cost": d["final_cost"],
                    "metrics": json.loads(json.dumps(entry["record"]["metrics"])),
                    "finalized_at": now}
        self.send_json(200, resp, {"ETag": 'W/"%d"' % resp["rev"]})

    def create(self):
        raw = self.read_body()
        self.require_json()
        doc = self.parse_json(raw, invalid)
        dt = validate_document(doc)
        tid = str(uuid.uuid4())
        status = doc.get("status", "finalized")
        doc["status"] = status
        doc["rev"] = 1
        lineage = root_lineage()
        doc["lineage"] = dict(lineage)
        created = fmt_dt(datetime.now(timezone.utc))
        entry = {"id": tid, "record": doc, "derived": None, "dt": dt, "created_at": created,
                 "status": status, "rev": 1, "updated_at": created,
                 "finalized_at": created if status == "finalized" else None,
                 "lineage": lineage}
        with LOCK:
            apply_parse(entry, active_grammar(doc["environment"]))
            STORE[tid] = entry
            STORE_ORDER.append(tid)
            resp = summary(entry)
        resp["created_at"] = created
        self.send_json(201, resp)

    def post_env_version(self, name):
        raw = self.read_body()
        self.require_json()
        body = self.parse_json(raw, invalid)
        self.send_json(201, create_env_version(name, body))

    def fork(self, pid):
        raw = self.read_body()
        with LOCK:
            if pid not in STORE:
                raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        self.require_json()
        with LOCK:
            parent = STORE.get(pid)
            if parent is None:
                raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
            rev = self.if_match_rev()
            if rev is None or rev != parent["rev"]:
                raise ApiError(409, "REV_CONFLICT", "rev mismatch; fetch latest trajectory and retry", None)
            parent_rev = parent["rev"]
            ptraj = json.loads(json.dumps(parent["record"]["trajectory"]))
            precord = parent["record"]
            pfields = {k: precord[k] for k in ("task", "environment", "model", "framework")}
        body = self.parse_json(raw, unprocessable)
        if not isinstance(body, dict):
            raise unprocessable("request body must be a JSON object", None)

        if "up_to_step" not in body or body["up_to_step"] is None:
            raise unprocessable("up_to_step is required", "up_to_step")
        uts = body["up_to_step"]
        if isinstance(uts, float) and uts.is_integer():
            uts = int(uts)
        if not is_int(uts):
            raise unprocessable("up_to_step must be an integer", "up_to_step")
        if uts < 0 or uts >= len(ptraj):
            raise ApiError(422, "INVALID_FORK_POINT",
                           "up_to_step must be within [0, parent.steps-1]", "up_to_step")

        status = body.get("status")
        if status is None:
            status = "in_progress"
        if not isinstance(status, str) or status not in STATUSES:
            raise unprocessable("status must be one of in_progress, finalized", "status")

        if body.get("date") is None:
            now_dt = datetime.now(timezone.utc).replace(microsecond=0)
            date_str = fmt_dt(now_dt)
            dt = now_dt
        else:
            date_str = body["date"]
            dt = parse_date(date_str)
            if dt is None:
                raise unprocessable("date must be an ISO-8601 UTC timestamp ending with Z", "date")
            if dt > datetime.now(timezone.utc):
                raise unprocessable("date must not be in the future", "date")

        fields = {}
        for key in ("task", "environment", "model", "framework"):
            if body.get(key) is None:
                fields[key] = pfields[key]
            else:
                validate_nonempty_str(body, key, 200, unprocessable)
                fields[key] = body[key]

        metrics = body.get("metrics")
        if metrics is None:
            metrics = {}
        validate_metrics(metrics, unprocessable)

        branch = body.get("branch")
        if branch is not None:
            if not isinstance(branch, str):
                raise unprocessable("branch must be a string", "branch")
            branch = branch.strip()
            if branch == "":
                branch = None
            elif len(branch) > 64:
                raise unprocessable("branch must be at most 64 characters", "branch")

        append = body.get("append")
        if append is None:
            append = []
        if not isinstance(append, list):
            raise unprocessable("append must be an array", "append")
        if len(append) > 100:
            raise unprocessable("append must contain at most 100 items", "append")
        if status == "finalized" and len(append) > 0:
            raise unprocessable("status finalized is only allowed when append is empty", "status")

        prefix = ptraj[:uts + 1]
        prev_out, prev_cost = last_assistant_totals(prefix)
        validate_steps(append, "append", prev_out, prev_cost, unprocessable)

        lineage = {"parent_id": pid, "parent_rev": parent_rev,
                   "forked_from_step": uts, "branch": branch}
        doc = {"date": date_str}
        doc.update(fields)
        doc["metrics"] = metrics
        doc["trajectory"] = prefix + append
        doc["status"] = status
        doc["rev"] = 1
        doc["lineage"] = dict(lineage)
        tid = str(uuid.uuid4())
        created = fmt_dt(datetime.now(timezone.utc))
        entry = {"id": tid, "record": doc, "derived": None, "dt": dt, "created_at": created,
                 "status": status, "rev": 1, "updated_at": created,
                 "finalized_at": created if status == "finalized" else None,
                 "lineage": lineage}
        with LOCK:
            apply_parse(entry, active_grammar(doc["environment"]))
            STORE[tid] = entry
            STORE_ORDER.append(tid)
            resp = summary(entry)
        resp["created_at"] = created
        self.send_json(201, resp, {"ETag": 'W/"1"', "Location": "/trajectories/%s" % tid})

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
