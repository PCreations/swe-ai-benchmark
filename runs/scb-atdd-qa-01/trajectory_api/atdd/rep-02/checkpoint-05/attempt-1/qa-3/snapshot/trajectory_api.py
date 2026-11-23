#!/usr/bin/env python3
"""Agent trajectories REST API (in-process storage, stdlib only)."""

import argparse
import atexit
import io
import os
import shutil
import signal
import subprocess
import tempfile
import time
import zipfile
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
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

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
    # Only applies when assistant steps exist. Any trajectory with an
    # assistant step before the last step is valid (including ones ending
    # with a user turn, e.g. [user, assistant, user]). When the only
    # assistant step is the final step, it is violated when:
    # - no user turn precedes it ([assistant], [system, assistant]);
    # - it directly follows a user turn that is not the opening prompt
    #   ([user, user, assistant], [environment, user, assistant]).
    # [user, assistant], [system, user, assistant] and
    # [user, environment, assistant] are valid.
    idx = [i for i, st in enumerate(traj) if st["role"] == "assistant"]
    if not idx:
        return True
    users = [i for i, st in enumerate(traj) if st["role"] == "user"]
    last = len(traj) - 1
    if idx != [last]:
        # Some assistant step appears strictly before the last step.
        return True
    # The only assistant step is the final step.
    if not users:
        return False
    # It must answer the opening prompt: nothing but system steps may
    # precede the last user turn before it (e.g. [user, user, assistant],
    # [environment, user, assistant] and [user, user, environment, assistant]
    # are invalid; [user, environment, assistant] is valid).
    u = users[-1]
    if any(st["role"] != "system" for st in traj[:u]):
        return False
    return True


def appended_lone_assistant_at_end(traj, created_len):
    """True when the trajectory's only assistant step is its final step and
    that step was appended after creation: no assistant step appears before
    the end of the trajectory."""
    idx = [i for i, st in enumerate(traj) if st["role"] == "assistant"]
    last = len(traj) - 1
    return idx == [last] and last >= created_len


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


BASE_DERIVED = ("steps", "final_output_tokens", "final_cost")


def base_derived(rec):
    return {k: rec["derived"][k] for k in BASE_DERIVED}


# ------------------------------------------------------------------- EBNF
#
# ISO/IEC 14977-style EBNF: rules `name = expr ;` (or `.`), `,` concatenation,
# `|` (also `/`, `!`) alternation, `-` exception, `[ ]` option, `{ }`
# repetition, `( )` grouping, `n * x` fixed repetition, `? ... ?` special
# sequences, `(* ... *)` comments. Terminals in single or double quotes; the
# backslash escapes \n \t \r \\ \' \" are recognized inside terminals.

REQUIRED_RULES = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
CAPTURE_RULES = ("TOOL_NAME", "TOOL_ARGS")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0"}
ASCII_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
DIGITS = frozenset("0123456789")


class GrammarError(Exception):
    pass


class ParseBudgetExceeded(Exception):
    """Deterministic work limit for one step; the step yields zero tool calls."""


PARSE_BUDGET = 3_000_000


def ebnf_tokenize(src):
    toks = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if src.startswith("(*", i):
            j = src.find("*)", i + 2)
            if j < 0:
                raise GrammarError("unterminated comment")
            i = j + 2
            continue
        if c in "'\"":
            j = i + 1
            buf = []
            while j < n and src[j] != c:
                if src[j] == "\\" and j + 1 < n and src[j + 1] in ESCAPES:
                    buf.append(ESCAPES[src[j + 1]])
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise GrammarError("unterminated terminal string")
            if not buf:
                raise GrammarError("empty terminal string")
            toks.append(("T", "".join(buf)))
            i = j + 1
            continue
        if c == "?":
            j = src.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence")
            toks.append(("S", src[i + 1:j].strip()))
            i = j + 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in "_-"):
                j += 1
            toks.append(("I", src[i:j]))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and src[j].isdigit():
                j += 1
            toks.append(("N", int(src[i:j])))
            i = j
            continue
        two = src[i:i + 2]
        if two in ("(/", "/)", "(:", ":)"):
            toks.append(("O", {"(/": "[", "/)": "]", "(:": "{", ":)": "}"}[two]))
            i += 2
            continue
        if c in "=,|-;.()[]{}*/!":
            toks.append(("O", {"/": "|", "!": "|"}.get(c, c)))
            i += 1
            continue
        raise GrammarError(f"unexpected character {c!r}")
    return toks


class Node:
    __slots__ = ("kind", "a", "b", "id")

    def __init__(self, kind, a=None, b=None):
        self.kind, self.a, self.b = kind, a, b
        self.id = None


class EbnfParser:
    END_EMPTY = (",", "|", ";", ".", ")", "]", "}", "-")

    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, kind, val=None):
        t = self.peek()
        if t[0] != kind or (val is not None and t[1] != val):
            raise GrammarError(f"expected {val or kind}, got {t[1]!r}")
        self.i += 1
        return t[1]

    def is_op(self, val):
        t = self.peek()
        return t[0] == "O" and t[1] == val

    def grammar(self):
        rules = {}
        if not self.toks:
            raise GrammarError("empty grammar")
        while self.i < len(self.toks):
            name = self.take("I")
            self.take("O", "=")
            body = self.alt()
            t = self.peek()
            if not (t[0] == "O" and t[1] in (";", ".")):
                raise GrammarError(f"expected ';' after rule {name}, got {t[1]!r}")
            self.i += 1
            if name in rules:
                rules[name] = Node("alt", [rules[name], body])
            else:
                rules[name] = body
        return rules

    def alt(self):
        items = [self.seq()]
        while self.is_op("|"):
            self.i += 1
            items.append(self.seq())
        return items[0] if len(items) == 1 else Node("alt", items)

    def seq(self):
        items = [self.term()]
        while self.is_op(","):
            self.i += 1
            items.append(self.term())
        return items[0] if len(items) == 1 else Node("seq", items)

    def term(self):
        f = self.factor()
        if self.is_op("-"):
            self.i += 1
            f = Node("except", f, self.factor())
        return f

    def factor(self):
        t = self.peek()
        if t[0] == "N":
            self.i += 1
            self.take("O", "*")
            return Node("seq", [self.primary()] * t[1]) if t[1] else Node("empty")
        return self.primary()

    def primary(self):
        kind, val = self.peek()
        if kind == "T":
            self.i += 1
            return Node("term", val)
        if kind == "I":
            self.i += 1
            return Node("ref", val)
        if kind == "S":
            self.i += 1
            return Node("char", special_predicate(val))
        if kind == "O" and val in ("(", "[", "{"):
            self.i += 1
            inner = self.alt()
            close = {"(": ")", "[": "]", "{": "}"}[val]
            self.take("O", close)
            if val == "(":
                return inner
            return Node("opt" if val == "[" else "rep", inner)
        if kind is None or (kind == "O" and val in self.END_EMPTY):
            return Node("empty")
        raise GrammarError(f"unexpected token {val!r}")


WORD_CHARS = (
    ("backtick", "`"), ("newline", "\n"), ("line break", "\n"), ("tab", "\t"),
    ("double quote", '"'), ("double-quote", '"'), ("single quote", "'"),
    ("single-quote", "'"), ("apostrophe", "'"), ("quote", '"'), ("space", " "),
    ("comma", ","), ("semicolon", ";"), ("colon", ":"), ("pipe", "|"),
)


def special_predicate(text):
    t = text.strip()
    low = t.lower()
    m = re.match(r"^(?:any\s+)?(?:char(?:acter)?s?|symbol)\s+(?:except|but|other than|"
                 r"excluding|not)\s+(.*)$", low, re.S)
    if m:
        rest_raw = t[len(t) - len(m.group(1)):]
        excl = set()
        for q in re.findall(r"'([^']*)'|\"([^\"]*)\"", rest_raw):
            excl.update(q[0] or q[1])
        rest_unq = re.sub(r"'[^']*'|\"[^\"]*\"", " ", rest_raw).lower()
        for word, ch in WORD_CHARS:
            if word in rest_unq:
                excl.add(ch)
                rest_unq = rest_unq.replace(word, " ")
        if "whitespace" in rest_unq:
            excl.update(" \t\r\n\f\v")
            rest_unq = rest_unq.replace("whitespace", " ")
        if not excl:
            excl.update(ch for ch in rest_raw if not ch.isspace())
        frozen = frozenset(excl)
        return lambda ch: ch not in frozen
    if low in ("letter", "letters", "any letter", "alpha"):
        return lambda ch: ch in ASCII_LETTERS
    if low in ("digit", "digits", "any digit"):
        return lambda ch: ch in DIGITS
    if low in ("whitespace", "white space", "space"):
        return lambda ch: ch in " \t\r\n\f\v"
    if low in ("newline", "new line", "line break"):
        return lambda ch: ch == "\n"
    return lambda ch: True


BUILTINS = {
    "letter": lambda ch: ch in ASCII_LETTERS,
    "digit": lambda ch: ch in DIGITS,
    "decimal_digit": lambda ch: ch in DIGITS,
    "whitespace": lambda ch: ch in " \t\r\n\f\v",
    "space": lambda ch: ch == " ",
    "newline": lambda ch: ch == "\n",
    "character": lambda ch: True,
    "char": lambda ch: True,
    "any_char": lambda ch: True,
    "any": lambda ch: True,
}


class Grammar:
    def __init__(self, src):
        rules = EbnfParser(ebnf_tokenize(src)).grammar()
        for r in REQUIRED_RULES:
            if r not in rules:
                raise GrammarError(f"missing required rule {r}")
        self.rules = rules
        counter = [0]
        seen = set()
        refs = set()

        def walk(node):
            if id(node) in seen:
                return
            seen.add(id(node))
            node.id = counter[0]
            counter[0] += 1
            if node.kind in ("alt", "seq"):
                for x in node.a:
                    walk(x)
            elif node.kind in ("opt", "rep"):
                walk(node.a)
            elif node.kind == "except":
                walk(node.a)
                walk(node.b)
            elif node.kind == "ref":
                refs.add(node.a)

        for body in rules.values():
            walk(body)
        # Undefined references: well-known names become character classes,
        # anything else never matches.
        self.builtin = {}
        for name in refs:
            if name not in rules:
                n = Node("char", BUILTINS.get(name.lower(), lambda ch: False))
                n.id = counter[0]
                counter[0] += 1
                self.builtin[name] = n
        # TOOL_NAME / TOOL_ARGS must be reachable from TOOL_CALL.
        reach, stack = set(), ["TOOL_CALL"]
        while stack:
            name = stack.pop()
            if name in reach or name not in rules:
                continue
            reach.add(name)
            stack.extend(self._refs(rules[name]))
        for r in CAPTURE_RULES:
            if r not in reach:
                raise GrammarError(f"rule {r} is not used within TOOL_CALL")

    @staticmethod
    def _refs(node):
        out, stack, seen = [], [node], set()
        while stack:
            x = stack.pop()
            if id(x) in seen:
                continue
            seen.add(id(x))
            if x.kind == "ref":
                out.append(x.a)
            elif x.kind in ("alt", "seq"):
                stack.extend(x.a)
            elif x.kind in ("opt", "rep"):
                stack.append(x.a)
            elif x.kind == "except":
                stack.extend((x.a, x.b))
        return out

    def extract(self, text):
        """Return [(start_char, end_char, name, args_raw)] of non-overlapping
        TOOL_CALL matches, scanning left to right, longest match first."""
        m = Matcher(self, text)
        body = self.rules["TOOL_CALL"]
        out = []
        pos, n = 0, len(text)
        while pos < n:
            best = None
            for e, caps in m.match(body, pos):
                if e > pos and (best is None or e > best[0]):
                    best = (e, caps)
            if best is not None:
                e, caps = best
                name = next((c for c in caps if c[0] == "TOOL_NAME"), None)
                args = next((c for c in caps if c[0] == "TOOL_ARGS"), None)
                if name is not None and args is not None:
                    out.append((pos, e, text[name[1]:name[2]], text[args[1]:args[2]]))
                    pos = e
                    continue
            pos += 1
        return out


def _dedupe(items):
    seen = set()
    out = []
    for it in items:
        if it not in seen:
            seen.add(it)
            out.append(it)
    return out


class Matcher:
    def __init__(self, grammar, text):
        self.g = grammar
        self.text = text
        self.memo = {}
        self.active = set()
        self.work = 0

    def charge(self, n):
        self.work += n
        if self.work > PARSE_BUDGET:
            raise ParseBudgetExceeded()

    def match(self, node, pos):
        key = (node.id, pos)
        r = self.memo.get(key)
        if r is not None:
            return r
        if key in self.active:  # left recursion guard
            return []
        self.active.add(key)
        try:
            r = self._match(node, pos)
        finally:
            self.active.discard(key)
        self.memo[key] = r
        return r

    def _match(self, node, pos):
        k = node.kind
        text = self.text
        self.charge(1)
        if k == "term":
            s = node.a
            return [(pos + len(s), ())] if text.startswith(s, pos) else []
        if k == "char":
            return [(pos + 1, ())] if pos < len(text) and node.a(text[pos]) else []
        if k == "empty":
            return [(pos, ())]
        if k == "ref":
            name = node.a
            body = self.g.rules.get(name)
            if body is None:
                body = self.g.builtin[name]
            res = self.match(body, pos)
            if name in CAPTURE_RULES:
                return _dedupe([(e, ((name, pos, e),)) for e, _ in res])
            return res
        if k == "seq":
            states = [(pos, ())]
            for item in node.a:
                nxt = []
                for p, c in states:
                    for e, c2 in self.match(item, p):
                        nxt.append((e, c + c2))
                self.charge(len(nxt) + 1)
                states = _dedupe(nxt)
                if not states:
                    break
            return states
        if k == "alt":
            res = []
            for item in node.a:
                res.extend(self.match(item, pos))
            return _dedupe(res)
        if k == "opt":
            return _dedupe(self.match(node.a, pos) + [(pos, ())])
        if k == "rep":
            states = [(pos, ())]
            seen = {states[0]}
            i = 0
            while i < len(states):
                p, c = states[i]
                i += 1
                self.charge(1)
                for e, c2 in self.match(node.a, p):
                    if e > p:
                        st = (e, c + c2)
                        if st not in seen:
                            seen.add(st)
                            states.append(st)
            return states
        if k == "except":
            excl = {e for e, _ in self.match(node.b, pos)}
            return [(e, c) for e, c in self.match(node.a, pos) if e not in excl]
        raise RuntimeError(f"unknown node kind {k}")


def extract_tool_calls(grammar, traj):
    calls = []
    for idx, step in enumerate(traj):
        if step.get("role") != "assistant":
            continue
        content = step["content"]
        try:
            found = grammar.extract(content)
        except (RecursionError, MemoryError, ParseBudgetExceeded):
            found = []
        step_calls = []
        for s, e, name, args in found:
            bs = len(content[:s].encode("utf-8"))
            be = bs + len(content[s:e].encode("utf-8"))
            step_calls.append({"step_index": idx, "name": name, "args_raw": args,
                               "span": {"start": bs, "end": be}})
        step_calls.sort(key=lambda t: (t["span"]["start"], t["span"]["end"],
                                       t["name"], t["args_raw"]))
        calls.extend(step_calls)
    return calls


# ----------------------------------------------------------- environments

class Environments:
    def __init__(self):
        self.envs = {}  # name -> {"versions": [...], "active": int|None}

    def active(self, name):
        env = self.envs.get(name)
        if not env or env["active"] is None:
            return None
        return env["versions"][env["active"] - 1]

    def version(self, name, v):
        env = self.envs.get(name)
        if not env or v is None or not 1 <= v <= len(env["versions"]):
            return None
        return env["versions"][v - 1]


ENVS = Environments()


def apply_tools(rec, entry):
    """Parse `rec` with environment version `entry` (or clear when None)."""
    if entry is None:
        rec["env_version"] = None
        calls = []
    else:
        rec["env_version"] = entry["version"]
        calls = extract_tool_calls(entry["grammar"], rec["doc"]["trajectory"])
    rec["derived"]["tool_calls"] = calls
    rec["derived"]["tool_call_count"] = len(calls)


# -------------------------------------------------------------- toolpacks

MAX_ARCHIVE = 10 * 1024 * 1024
MAX_MANIFEST = 50 * 1024
MAX_EXTRACTED = 64 * 1024 * 1024
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
PY_FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MANIFEST_TOOL_KEYS = ("runtime", "entrypoint", "timeout_ms")
DEFAULT_TIMEOUT_MS = 5000
MEMORY_LIMIT = 256 * 1024 * 1024
MAX_CALL_CONTENT = 512 * 1024
MAX_WD_BYTES = 10 * 1024 * 1024
MAX_WD_FILES = 2000
MAX_PATH_LEN = 200
MAX_DEPTH = 12
MODE_RE = re.compile(r"^0?[0-7]{3}$")
BASH = shutil.which("bash") or "/bin/bash"
TOOLPACK_ROOT = tempfile.mkdtemp(prefix="trajapi-toolpacks-")
atexit.register(shutil.rmtree, TOOLPACK_ROOT, True)

PY_RUNNER = r'''
import importlib.util, json, os, signal, sys
root, rel, func, tmo = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
data = sys.stdin.buffer.read().decode("utf-8", "replace")
out = os.fdopen(os.dup(1), "w", encoding="utf-8")
os.dup2(2, 1)
sys.stdout = sys.stderr
signal.signal(signal.SIGPROF, signal.SIG_DFL)
signal.setitimer(signal.ITIMER_PROF, tmo)
path = os.path.join(root, rel)
sys.path.insert(0, root)
sys.path.insert(0, os.path.dirname(path))
try:
    spec = importlib.util.spec_from_file_location("toolpack_module", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, func)
    result = fn(data)
except BaseException as e:
    signal.setitimer(signal.ITIMER_PROF, 0)
    msg = str(e)
    sys.stderr.write(type(e).__name__ + (": " + msg if msg else "") + "\n")
    sys.stderr.flush()
    os._exit(1)
signal.setitimer(signal.ITIMER_PROF, 0)
try:
    text = json.dumps(result)
except Exception:
    text = ""
out.write(text)
out.flush()
os._exit(0)
'''


class Toolpacks:
    def __init__(self):
        self.envs = {}  # name -> {"versions": [...], "active": int|None}

    def active(self, name):
        env = self.envs.get(name)
        if not env or env["active"] is None:
            return None
        return env["versions"][env["active"] - 1]


TOOLPACKS = Toolpacks()


def bad_manifest(message, field_path=None):
    return ApiError(422, "INVALID_MANIFEST", message, field_path)


def check_zip_path(p):
    if (not isinstance(p, str) or not p or len(p) > 200 or "\\" in p or "\0" in p
            or p.startswith("/")):
        return False
    segs = p.split("/")
    return all(s and s not in (".", "..") for s in segs)


def parse_toolpack(raw):
    """Validate a toolpack archive; return (manifest, manifest_bytes, zipfile)."""
    if not raw:
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a ZIP archive")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
        infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError, OSError, EOFError):
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "body must be a ZIP archive")
    names = {}
    total = 0
    for info in infos:
        name = info.filename
        if info.is_dir():
            continue
        if not check_zip_path(name):
            raise invalid(f"archive entry has an invalid path: {name!r}", None)
        total += info.file_size
        names[name] = info
    if total > MAX_EXTRACTED:
        raise invalid("archive contents are too large", None)
    if "manifest.json" not in names:
        raise invalid("manifest.json is missing from the archive", None)
    if names["manifest.json"].file_size > MAX_MANIFEST:
        raise invalid("manifest.json must be at most 50 KB", "manifest.json")
    try:
        mraw = zf.read("manifest.json")
    except Exception:
        raise invalid("manifest.json could not be read", "manifest.json")
    if len(mraw) > MAX_MANIFEST:
        raise invalid("manifest.json must be at most 50 KB", "manifest.json")
    try:
        manifest = json.loads(mraw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise bad_manifest("manifest.json must be valid UTF-8 JSON")
    if not isinstance(manifest, dict):
        raise bad_manifest("manifest must be a JSON object")
    for k in manifest:
        if k != "tools":
            raise bad_manifest(f"unknown field {k}", k)
    tools = manifest.get("tools")
    if not isinstance(tools, dict):
        raise bad_manifest("tools must be an object", "tools")
    if not 1 <= len(tools) <= 100:
        raise bad_manifest("tools must contain between 1 and 100 entries", "tools")
    parsed = {}
    for tname, spec in tools.items():
        fp = f"tools.{tname}"
        if not TOOL_NAME_RE.match(tname):
            raise bad_manifest("tool names must match [A-Za-z0-9_]{1,64}", fp)
        if not isinstance(spec, dict):
            raise bad_manifest("tool spec must be an object", fp)
        for k in spec:
            if k not in MANIFEST_TOOL_KEYS:
                raise bad_manifest(f"unknown field {k}", f"{fp}.{k}")
        runtime = spec.get("runtime")
        if runtime not in ("python", "bash"):
            raise bad_manifest("runtime must be python or bash", f"{fp}.runtime")
        ep = spec.get("entrypoint")
        if not isinstance(ep, str) or not ep:
            raise bad_manifest("entrypoint must be a non-empty string", f"{fp}.entrypoint")
        func = None
        if runtime == "python":
            if ep.count("::") != 1:
                raise bad_manifest("python entrypoint must be <file>::<function>",
                                   f"{fp}.entrypoint")
            path, func = ep.split("::")
            if not PY_FUNC_RE.match(func):
                raise bad_manifest("invalid python function name", f"{fp}.entrypoint")
        else:
            if "::" in ep:
                raise bad_manifest("bash entrypoint must be a script path", f"{fp}.entrypoint")
            path = ep
        if not check_zip_path(path):
            raise bad_manifest("entrypoint path must be a relative path inside the archive",
                               f"{fp}.entrypoint")
        timeout = spec.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        if timeout is None:
            timeout = DEFAULT_TIMEOUT_MS
        if not is_int(timeout) or not 100 <= timeout <= 60000:
            raise bad_manifest("timeout_ms must be an integer in [100, 60000]",
                               f"{fp}.timeout_ms")
        if path not in names:
            raise invalid(f"entrypoint file {path} is missing from the archive",
                          f"{fp}.entrypoint")
        parsed[tname] = {"runtime": runtime, "path": path, "function": func,
                         "timeout_ms": timeout}
    return parsed, mraw, zf, names


def extract_toolpack(zf, names, dest):
    os.makedirs(dest, exist_ok=True)
    for name, info in names.items():
        target = os.path.join(dest, *name.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(zf.read(info))
        mode = (info.external_attr >> 16) & 0o777
        os.chmod(target, (mode | 0o600) if mode else 0o644)


# -------------------------------------------------------------- execution

class StepAbort(Exception):
    """An fs op failed: the current call's changes are discarded."""


def norm_wd_path(p, fp):
    if not isinstance(p, str) or not p:
        raise StepAbort("path must be a non-empty string")
    if p.startswith("/") or "\\" in p or "\0" in p:
        raise StepAbort(f"path {p!r} must be relative")
    segs = [s for s in p.split("/") if s not in ("", ".")]
    if not segs:
        raise StepAbort(f"path {p!r} is empty")
    if ".." in segs:
        raise StepAbort(f"path {p!r} must not escape the working directory")
    norm = "/".join(segs)
    if len(norm) > MAX_PATH_LEN:
        raise validation_failed(f"path must be at most {MAX_PATH_LEN} characters", fp)
    if len(segs) > MAX_DEPTH:
        raise validation_failed(f"directory depth must be at most {MAX_DEPTH}", fp)
    return norm


def parents_of(path):
    segs = path.split("/")
    return ["/".join(segs[:i]) for i in range(1, len(segs))]


def ensure_dirs(fs, path):
    for d in parents_of(path) + [path]:
        if d in fs["files"]:
            raise StepAbort(f"{d} is a file")
        fs["dirs"].add(d)


def apply_fs_ops(fs, ops, prefix):
    """Apply `ops` to a copy of `fs`; return the new state (raises StepAbort)."""
    new = {"files": dict(fs["files"]), "dirs": set(fs["dirs"])}
    files, dirs = new["files"], new["dirs"]
    content_total = 0
    for i, op in enumerate(ops):
        fp = f"{prefix}.fs_ops[{i}]"
        if not isinstance(op, dict):
            raise StepAbort(f"fs_ops[{i}] must be an object")
        kind = op.get("op")
        mode = op.get("mode")
        if mode is not None and (not isinstance(mode, str) or not MODE_RE.match(mode)):
            raise StepAbort(f"fs_ops[{i}].mode is invalid")
        if kind == "write":
            path = norm_wd_path(op.get("path"), fp + ".path")
            b64 = op.get("content_b64")
            if not isinstance(b64, str):
                raise StepAbort(f"fs_ops[{i}].content_b64 must be a string")
            try:
                data = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise StepAbort(f"fs_ops[{i}].content_b64 is not valid base64")
            content_total += len(data)
            if content_total > MAX_CALL_CONTENT:
                raise validation_failed("decoded content per tool call must be at most 512 KB",
                                        fp + ".content_b64")
            if path in dirs:
                raise StepAbort(f"{path} is a directory")
            for d in parents_of(path):
                if d in files:
                    raise StepAbort(f"{d} is a file")
                dirs.add(d)
            files[path] = data
            if sum(len(v) for v in files.values()) > MAX_WD_BYTES:
                raise validation_failed("working directory must be at most 10 MB",
                                        fp + ".content_b64")
            if len(files) > MAX_WD_FILES:
                raise validation_failed(f"working directory must contain at most "
                                        f"{MAX_WD_FILES} files", fp + ".path")
        elif kind == "mkdir":
            path = norm_wd_path(op.get("path"), fp + ".path")
            ensure_dirs(new, path)
        elif kind == "rm":
            path = norm_wd_path(op.get("path"), fp + ".path")
            if path in files:
                del files[path]
            elif path in dirs:
                pre = path + "/"
                for f in [f for f in files if f.startswith(pre)]:
                    del files[f]
                for d in [d for d in dirs if d == path or d.startswith(pre)]:
                    dirs.discard(d)
            else:
                raise StepAbort(f"{path} does not exist")
        elif kind == "mv":
            src = norm_wd_path(op.get("src"), fp + ".src")
            dst = norm_wd_path(op.get("dst"), fp + ".dst")
            if src == dst:
                if src not in files and src not in dirs:
                    raise StepAbort(f"{src} does not exist")
                continue
            if src in files:
                if dst in dirs:
                    raise StepAbort(f"{dst} is a directory")
                for d in parents_of(dst):
                    if d in files:
                        raise StepAbort(f"{d} is a file")
                    dirs.add(d)
                files[dst] = files.pop(src)
            elif src in dirs:
                if dst in files or dst in dirs:
                    raise StepAbort(f"{dst} already exists")
                if dst.startswith(src + "/"):
                    raise StepAbort("cannot move a directory into itself")
                ensure_dirs(new, dst)
                pre = src + "/"
                for f in [f for f in files if f.startswith(pre)]:
                    files[dst + f[len(src):]] = files.pop(f)
                for d in [d for d in dirs if d == src or d.startswith(pre)]:
                    dirs.discard(d)
                    dirs.add(dst + d[len(src):])
                for p in list(files) + list(dirs):
                    if len(p) > MAX_PATH_LEN or len(p.split("/")) > MAX_DEPTH:
                        raise validation_failed("path limits exceeded", fp + ".dst")
            else:
                raise StepAbort(f"{src} does not exist")
        else:
            raise StepAbort(f"fs_ops[{i}].op must be one of write, mkdir, rm, mv")
    return new


def wd_hash(files):
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode("utf-8") + b"\n"
                 + hashlib.sha256(files[path]).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def make_state(step_index, fs):
    files = fs["files"]
    return {"step_index": step_index, "fs": fs, "after_hash": wd_hash(files),
            "files": [{"path": p, "bytes": len(files[p])} for p in sorted(files)]}


def materialize(fs, dest):
    for d in sorted(fs["dirs"]):
        os.makedirs(os.path.join(dest, *d.split("/")), exist_ok=True)
    for p, data in fs["files"].items():
        target = os.path.join(dest, *p.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(data)


def _limits(cpu_seconds):
    def apply():
        try:
            import resource
            for lim in ("RLIMIT_AS", "RLIMIT_DATA"):
                if hasattr(resource, lim):
                    try:
                        resource.setrlimit(getattr(resource, lim), (MEMORY_LIMIT, MEMORY_LIMIT))
                    except (ValueError, OSError):
                        pass
            try:
                resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
            except (ValueError, OSError):
                pass
        except Exception:
            pass
    return apply


def run_tool(tp, tool, args_raw, fs):
    """Run one tool invocation; return (status, exit_code, runtime_ms, stderr, result)."""
    timeout_s = tool["timeout_ms"] / 1000.0
    script = os.path.join(tp["dir"], *tool["path"].split("/"))
    if tool["runtime"] == "python":
        cmd = [sys.executable, "-I", "-c", PY_RUNNER, tp["dir"], tool["path"],
               tool["function"], repr(timeout_s)]
    else:
        cmd = [BASH, script]
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
           "HOME": "/nonexistent", "http_proxy": "http://127.0.0.1:9",
           "https_proxy": "http://127.0.0.1:9", "no_proxy": ""}
    with tempfile.TemporaryDirectory(prefix="trajapi-wd-") as wd:
        materialize(fs, wd)
        env["TMPDIR"] = wd
        start = time.monotonic()
        try:
            proc = subprocess.Popen(cmd, cwd=wd, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=True,
                                    preexec_fn=_limits(int(math.ceil(timeout_s)) + 1))
        except OSError as e:
            return "error", None, 0, str(e)[:500], None
        timed_out = False
        try:
            out, err = proc.communicate(args_raw.encode("utf-8"), timeout=timeout_s * 2 + 2)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            out, err = proc.communicate()
        runtime_ms = int((time.monotonic() - start) * 1000)
    rc = proc.returncode
    stderr = err.decode("utf-8", "replace")[:500]
    timeout_signals = {-signal.SIGPROF, -signal.SIGXCPU}
    if timed_out or rc in timeout_signals:
        return "timeout", None, runtime_ms, stderr, None
    if rc != 0:
        return "error", rc, runtime_ms, stderr, None
    try:
        result = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return "invalid_output", rc, runtime_ms, stderr, None
    if (not isinstance(result, dict) or not isinstance(result.get("fs_ops"), list)
            or ("log" in result and result["log"] is not None
                and not isinstance(result["log"], str))):
        return "invalid_output", rc, runtime_ms, stderr, None
    return "ok", rc, runtime_ms, stderr, result


def execute_steps(tp, traj, tool_calls, start, fs):
    """Execute assistant steps with index >= start. Returns (states, logs)."""
    by_step = {}
    for c in tool_calls:
        by_step.setdefault(c["step_index"], []).append(c)
    states, logs = [], []
    for idx in range(start, len(traj)):
        if traj[idx]["role"] != "assistant":
            continue
        for ci, call in enumerate(by_step.get(idx, [])):
            entry = {"step_index": idx, "call_index": ci, "tool": call["name"],
                     "status": "not_found", "exit_code": None, "runtime_ms": None,
                     "stderr": "", "log": ""}
            logs.append(entry)
            tool = tp["tools"].get(call["name"])
            if tool is None:
                break
            status, rc, ms, stderr, result = run_tool(tp, tool, call["args_raw"], fs)
            entry.update(status=status, exit_code=rc, runtime_ms=ms, stderr=stderr)
            if status != "ok":
                break
            entry["log"] = (result.get("log") or "")[:500]
            try:
                fs = apply_fs_ops(fs, result["fs_ops"], f"exec[{idx}][{ci}]")
            except StepAbort as e:
                entry["status"] = "error"
                entry["stderr"] = str(e)[:500]
                break
        states.append(make_state(idx, fs))
    return states, logs


def empty_fs():
    return {"files": {}, "dirs": set()}


def new_exec():
    return {"version": None, "states": [], "log": []}


def run_execution(rec, start):
    """Execute rec's steps from `start` with the active toolpack (if any).
    Returns the new exec record without mutating `rec` (raises ApiError)."""
    tp = TOOLPACKS.active(rec["doc"]["environment"])
    ex = rec["exec"]
    if tp is None:
        return ex
    fs = ex["states"][-1]["fs"] if ex["states"] else empty_fs()
    states, logs = execute_steps(tp, rec["doc"]["trajectory"],
                                 rec["derived"]["tool_calls"], start, fs)
    return {"version": tp["version"], "states": ex["states"] + states,
            "log": ex["log"] + logs}


def reexecute_after_reparse(rec):
    """Re-parsing applies the execution model: when a toolpack is active for
    the environment, re-run the trajectory's tool calls (from the fork snapshot
    for forks, from an empty WD otherwise). On limit violations the previous
    execution state is kept."""
    if TOOLPACKS.active(rec["doc"]["environment"]) is None:
        return
    saved = rec["exec"]
    k = rec["lineage"].get("forked_from_step")
    parent = STORE.items.get(rec["lineage"].get("parent_id") or "")
    if parent is not None and k is not None:
        rec["exec"], start = fork_exec(parent, k), k + 1
    else:
        rec["exec"], start = new_exec(), 0
    try:
        rec["exec"] = run_execution(rec, start)
    except ApiError:
        rec["exec"] = saved


def fork_exec(parent, k):
    pex = parent["exec"]
    return {"version": pex["version"],
            "states": [s for s in pex["states"] if s["step_index"] <= k],
            "log": [e for e in pex["log"] if e["step_index"] <= k]}


def exec_view(rec):
    ex = rec["exec"]
    return ({"step_states": [{"step_index": s["step_index"], "after_hash": s["after_hash"],
                              "files": copy.deepcopy(s["files"])} for s in ex["states"]],
             "active_toolpack_version": ex["version"]},
            copy.deepcopy(ex["log"]))


# ------------------------------------------------------------------ store

ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None,
                "branch": None}

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}

    @staticmethod
    def new_record(doc, dt, status, lineage=None):
        derived = derive(doc)
        derived["tool_calls"] = []
        derived["tool_call_count"] = 0
        return {"id": str(uuid.uuid4()), "doc": doc, "dt": dt, "derived": derived,
                "status": status, "rev": 1, "env_version": None, "exec": new_exec(),
                "created_len": len(doc["trajectory"]),
                "created_at": fmt_ts(datetime.now(timezone.utc)),
                "lineage": dict(lineage or ROOT_LINEAGE)}

    def add(self, doc, dt, status):
        rec = self.new_record(doc, dt, status)
        with self.lock:
            apply_tools(rec, ENVS.active(doc["environment"]))
            rec["exec"] = run_execution(rec, 0)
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
    out.update(base_derived(rec))
    out["status"] = rec["status"]
    out["rev"] = rec["rev"]
    out["lineage"] = dict(rec["lineage"])
    out["environment_version"] = rec["env_version"]
    out["tool_call_count"] = rec["derived"]["tool_call_count"]
    out["toolpack_version"] = rec["exec"]["version"]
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
    ht = single(params, "has_tools")
    if ht is not None:
        if ht.strip().lower() not in ("true", "false"):
            raise bad_query("has_tools must be true or false", "has_tools")
        f["has_tools"] = ht.strip().lower() == "true"
    tn = single(params, "tool_name")
    if tn is not None:
        f["tool_name"] = tn
    ev = single(params, "env_version")
    if ev is not None:
        if not re.fullmatch(r"\s*[0-9]+\s*", ev):
            raise bad_query("env_version must be a non-negative integer", "env_version")
        f["env_version"] = int(ev)
    tv = single(params, "toolpack_version")
    if tv is not None:
        if not re.fullmatch(r"\s*[0-9]+\s*", tv):
            raise bad_query("toolpack_version must be a non-negative integer",
                            "toolpack_version")
        f["toolpack_version"] = int(tv)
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
    if "has_tools" in f and (rec["derived"]["tool_call_count"] > 0) != f["has_tools"]:
        return False
    if "tool_name" in f and not any(t["name"] == f["tool_name"]
                                    for t in rec["derived"]["tool_calls"]):
        return False
    if "env_version" in f and rec["env_version"] != f["env_version"]:
        return False
    if "toolpack_version" in f and rec["exec"]["version"] != f["toolpack_version"]:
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
            elif len(parts) == 3 and parts[2] == "files" and method == "GET":
                return self.get_file(parts[1], params)
            elif len(parts) == 3 and parts[2] == "files":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            elif len(parts) == 3 and parts[2] in ("totals", "steps", "finalize", "fork"):
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            else:
                raise ApiError(404, "NOT_FOUND", "resource not found")
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if len(parts) == 3 and parts[0] == "environments" and parts[2] == "versions":
            name = unquote(parts[1])
            if method == "POST":
                return self.upload_grammar(name)
            if method == "GET":
                return self.list_versions(name)
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if (len(parts) == 5 and parts[0] == "environments" and parts[2] == "versions"
                and parts[4] == "activate"):
            if method == "POST":
                return self.activate_grammar(unquote(parts[1]), parts[3])
            raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if len(parts) >= 3 and parts[0] == "environments" and parts[2] == "toolpacks":
            name = unquote(parts[1])
            if len(parts) == 3:
                if method == "POST":
                    return self.upload_toolpack(name, params)
                if method == "GET":
                    return self.list_toolpacks(name)
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if len(parts) == 5 and parts[4] == "activate":
                if method == "POST":
                    return self.activate_toolpack(name, parts[3])
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            raise ApiError(404, "NOT_FOUND", "resource not found")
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
            old_len = len(traj)
            saved = (rec["derived"], rec["env_version"])
            traj.extend(steps)
            try:
                rec["derived"] = derive(rec["doc"])
                env = rec["doc"]["environment"]
                entry = ENVS.version(env, rec["env_version"]) or ENVS.active(env)
                apply_tools(rec, entry)
                new_ex = run_execution(rec, old_len)
            except BaseException:
                del traj[old_len:]
                rec["derived"], rec["env_version"] = saved
                raise
            rec["exec"] = new_ex
            rec["rev"] += 1
            out = {"id": rid, "status": rec["status"], "rev": rec["rev"],
                   "appended": len(steps)}
            out.update(base_derived(rec))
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
            traj = rec["doc"]["trajectory"]
            if not assistant_before_end(traj) or appended_lone_assistant_at_end(
                    traj, rec.get("created_len", len(traj))):
                raise validation_failed(ASSISTANT_BEFORE_END, "trajectory")
            rec["doc"]["metrics"] = metrics
            rec["status"] = "finalized"
            rec["rev"] += 1
            out = {"id": rid, "status": "finalized", "rev": rec["rev"]}
            out.update(base_derived(rec))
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
            apply_tools(rec, ENVS.active(doc["environment"]))
            k = lineage["forked_from_step"]
            rec["exec"] = fork_exec(parent, k)
            rec["exec"] = run_execution(rec, k + 1)
            STORE.items[rec["id"]] = rec
            out = summary(rec)
            out["created_at"] = rec["created_at"]
        self.send_json(201, out)

    def upload_grammar(self, name):
        body = self.parse_json(self.read_body())
        if not isinstance(body, dict):
            raise invalid("request body must be a JSON object", None)
        grammar = body.get("grammar")
        if "grammar" not in body or grammar is None:
            raise invalid("grammar is required", "grammar")
        if not isinstance(grammar, str) or not grammar:
            raise invalid("grammar must be a non-empty string", "grammar")
        graw = grammar.encode("utf-8", "surrogatepass")
        if len(graw) > 200_000:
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
            if len(notes) > 500:
                raise invalid("notes must be at most 500 characters", "notes")
        try:
            compiled = Grammar(grammar)
        except (GrammarError, RecursionError) as e:
            raise ApiError(422, "INVALID_GRAMMAR", f"invalid grammar: {e}", None)
        with STORE.lock:
            env = ENVS.envs.get(name) or {"versions": [], "active": None}
            entry = {"version": len(env["versions"]) + 1, "grammar": compiled,
                     "created_at": fmt_ts(datetime.now(timezone.utc)), "notes": notes,
                     "sha256": hashlib.sha256(graw).hexdigest(), "len": len(graw)}
            if activate:
                # Compute everything first; commit only if all succeeded.
                try:
                    staged = []
                    for rec in STORE.items.values():
                        if rec["doc"]["environment"] == name:
                            calls = extract_tool_calls(compiled, rec["doc"]["trajectory"])
                            staged.append((rec, calls))
                except Exception:
                    raise ApiError(500, "INTERNAL", "reparse failed")
                for rec, calls in staged:
                    rec["env_version"] = entry["version"]
                    rec["derived"]["tool_calls"] = calls
                    rec["derived"]["tool_call_count"] = len(calls)
                    reexecute_after_reparse(rec)
            env["versions"].append(entry)
            if activate:
                env["active"] = entry["version"]
            ENVS.envs[name] = env
            out = {"environment": name, "version": entry["version"], "active": activate,
                   "created_at": entry["created_at"], "grammar_sha256": entry["sha256"],
                   "grammar_len": entry["len"]}
        self.send_json(201, out)

    def upload_toolpack(self, name, params=None):
        flag = (single(params or {}, "activate") or "").strip().lower()
        activate = flag in ("1", "true", "yes")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/zip", "application/x-zip-compressed"):
            self.reject_body(length, ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                                              "Content-Type must be application/zip"))
        if length > MAX_ARCHIVE:
            self.reject_body(length, ApiError(413, "PAYLOAD_TOO_LARGE",
                                              "archive must be at most 10 MB"))
        raw = self.rfile.read(length) if length > 0 else b""
        tools, mraw, zf, names = parse_toolpack(raw)
        with STORE.lock:
            env = TOOLPACKS.envs.get(name) or {"versions": [], "active": None}
            version = len(env["versions"]) + 1
            dest = tempfile.mkdtemp(prefix=f"v{version}-", dir=TOOLPACK_ROOT)
            try:
                extract_toolpack(zf, names, dest)
            except (OSError, zipfile.BadZipFile, ValueError) as e:
                shutil.rmtree(dest, True)
                raise invalid(f"archive could not be extracted: {e}", None)
            entry = {"version": version, "tools": tools, "dir": dest,
                     "created_at": fmt_ts(datetime.now(timezone.utc)),
                     "manifest_sha256": hashlib.sha256(mraw).hexdigest(),
                     "archive_len": len(raw)}
            env["versions"].append(entry)
            if activate:
                env["active"] = version
            TOOLPACKS.envs[name] = env
            out = {"environment": name, "version": version, "active": activate,
                   "created_at": entry["created_at"],
                   "manifest_sha256": entry["manifest_sha256"],
                   "archive_len": entry["archive_len"]}
        self.send_json(201, out)

    def activate_grammar(self, name, vstr):
        with STORE.lock:
            env = ENVS.envs.get(name)
            v = int(vstr) if re.fullmatch(r"[0-9]{1,9}", vstr) else None
            if not env or v is None or not 1 <= v <= len(env["versions"]):
                raise ApiError(404, "NOT_FOUND", f"grammar {name} v{vstr} not found")
            if env["active"] == v:
                raise ApiError(409, "CONFLICT", f"grammar version {v} is already active")
            entry = env["versions"][v - 1]
            staged = [(rec, extract_tool_calls(entry["grammar"], rec["doc"]["trajectory"]))
                      for rec in STORE.items.values() if rec["doc"]["environment"] == name]
            for rec, calls in staged:
                rec["env_version"] = v
                rec["derived"]["tool_calls"] = calls
                rec["derived"]["tool_call_count"] = len(calls)
                reexecute_after_reparse(rec)
            env["active"] = v
            out = {"environment": name, "active_version": v,
                   "activated_at": fmt_ts(datetime.now(timezone.utc))}
        self.send_json(200, out)

    def activate_toolpack(self, name, vstr):
        with STORE.lock:
            env = TOOLPACKS.envs.get(name)
            v = int(vstr) if re.fullmatch(r"[0-9]{1,9}", vstr) else None
            if not env or v is None or not 1 <= v <= len(env["versions"]):
                raise ApiError(404, "NOT_FOUND", f"toolpack {name} v{vstr} not found")
            if env["active"] == v:
                raise ApiError(409, "CONFLICT", f"toolpack version {v} is already active")
            env["active"] = v
            out = {"environment": name, "active_version": v,
                   "activated_at": fmt_ts(datetime.now(timezone.utc))}
        self.send_json(200, out)

    def list_toolpacks(self, name):
        with STORE.lock:
            env = TOOLPACKS.envs.get(name)
            if not env or not env["versions"]:
                raise ApiError(404, "NOT_FOUND", f"environment {name} has no toolpacks")
            items = [{"version": e["version"], "active": e["version"] == env["active"],
                      "created_at": e["created_at"]} for e in reversed(env["versions"])]
            out = {"environment": name, "active_version": env["active"], "items": items}
        self.send_json(200, out)

    def get_file(self, rid, params):
        rec = self.lookup(rid)
        si = single(params, "step_index")
        path = single(params, "path")
        if si is None or si.strip() == "":
            raise bad_query("step_index is required", "step_index")
        if path is None or path == "":
            raise bad_query("path is required", "path")
        if not re.fullmatch(r"\s*[0-9]+\s*", si):
            raise bad_query("step_index must be a non-negative integer", "step_index")
        idx = int(si)
        with STORE.lock:
            ex = rec["exec"]
            traj = rec["doc"]["trajectory"]
            if idx >= len(traj) or traj[idx]["role"] != "assistant":
                raise ApiError(404, "NOT_FOUND", f"no assistant step {idx}")
            if ex["version"] is None and not ex["states"]:
                raise ApiError(409, "NOT_EXECUTED", "no toolpack was executed for this trajectory")
            state = next((s for s in ex["states"] if s["step_index"] == idx), None)
            if state is None:
                raise ApiError(404, "NOT_FOUND", f"no working-directory state for step {idx}")
            try:
                norm = norm_wd_path(path, "path")
            except (StepAbort, ApiError):
                raise ApiError(404, "NOT_FOUND", f"file {path} not found")
            data = state["fs"]["files"].get(norm)
            if data is None:
                raise ApiError(404, "NOT_FOUND", f"file {path} not found")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def list_versions(self, name):
        with STORE.lock:
            env = ENVS.envs.get(name)
            if not env or not env["versions"]:
                raise ApiError(404, "NOT_FOUND", f"environment {name} has no versions")
            items = [{"version": e["version"], "active": e["version"] == env["active"],
                      "created_at": e["created_at"], "notes": e["notes"]}
                     for e in reversed(env["versions"])]
            out = {"environment": name, "active_version": env["active"], "items": items}
        self.send_json(200, out)

    def lookup(self, rid):
        rec = STORE.get(rid)
        if rec is None:
            raise ApiError(404, "NOT_FOUND", f"trajectory {rid} not found")
        return rec

    def get_one(self, rid):
        rec = self.lookup(rid)
        with STORE.lock:
            out = {"id": rec["id"], "status": rec["status"], "rev": rec["rev"],
                   "environment": rec["doc"]["environment"],
                   "lineage": dict(rec["lineage"]),
                   "record": json.loads(json.dumps(rec["doc"])),
                   "derived": json.loads(json.dumps(rec["derived"])),
                   "environment_version": rec["env_version"]}
            out["derived"]["wd"], out["derived"]["exec_log"] = exec_view(rec)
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
    sys.setrecursionlimit(20000)
    threading.stack_size(64 * 1024 * 1024)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)

    def on_term(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, on_term)
    print(f"READY agent_trajectories_api {args.address} {args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    sys.exit(main())
