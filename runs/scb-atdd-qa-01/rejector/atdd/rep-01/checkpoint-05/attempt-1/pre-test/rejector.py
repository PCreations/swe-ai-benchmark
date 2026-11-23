#!/usr/bin/env python3
"""rejector: run prompt tasks (greedy / sample / rejection sampling / agentic
tool loops) against an OpenAI-compatible chat completions or completions API
(the latter via built-in chat templates). Supports single-task and multi-task
configs, and exact_match / contains / regex / script / llm_judge evaluation."""

import argparse
import copy
import json
import math
import os
import random
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCHEMES = ("greedy", "sample", "rejection", "agentic")
API_TYPES = ("chat", "completions")
CHAT_TEMPLATES = ("chatml", "llama3", "mistral", "zephyr")
HANDLER_TYPES = ("echo", "static_map", "script")
EVAL_TYPES = ("exact_match", "contains", "regex", "script", "llm_judge")
EXTRACTS = ("last_number", "first_number", "last_line", "full", "letter")
MAX_HTTP_ATTEMPTS = 3          # initial try + retries; row fails after 3rd 5xx
REQUEST_TIMEOUT = 300.0
SCRIPT_TIMEOUT = 10.0
RESPONSE_KEY = "__response__"
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
LETTER_PATTERNS = (
    re.compile(r"answer\s*(?:is)?\s*[:\-]?\s*\(?([A-D])(?![A-Za-z])", re.IGNORECASE),
    re.compile(r"\(([A-D])\)"),
    re.compile(r"(?<![A-Za-z])([A-D])\)"),
    re.compile(r"(?<![A-Za-z])([A-D])(?![A-Za-z])"),
)


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------- config

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load_yaml(path):
    try:
        import yaml
    except ImportError as e:  # pragma: no cover
        raise ConfigError("PyYAML is required to read the config: %s" % e)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config %s: %s" % (path, e))


def deep_merge(base, override):
    out = copy.deepcopy(base) if isinstance(base, dict) else {}
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def parse_config(raw):
    """Return (is_multi, [(name, task_mapping), ...])."""
    if not isinstance(raw, dict):
        raise ConfigError("config must contain a 'task' mapping or a 'tasks' mapping")
    if "task" in raw:
        t = raw["task"]
        if not isinstance(t, dict):
            raise ConfigError("'task' must be a mapping")
        name = t.get("name")
        if name is None:
            name = "task"
        return False, [(str(name), t)]
    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("config must contain a 'task' mapping or a non-empty 'tasks' mapping")
    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError("'defaults' must be a mapping")
    out = []
    for name, t in tasks.items():
        if t is None:
            t = {}
        if not isinstance(t, dict):
            raise ConfigError("task %r must be a mapping" % name)
        out.append((str(name), deep_merge(defaults, t)))
    return True, out


def build_task(name, t, args, prefix):
    def section(key, required=True):
        v = t.get(key)
        if v is None:
            if required:
                raise ConfigError("config is missing '%s.%s'" % (prefix, key))
            return None
        if not isinstance(v, dict):
            raise ConfigError("'%s.%s' must be a mapping" % (prefix, key))
        return v

    prompt = section("prompt")
    gen = section("generation", required=False) or {}
    evaluation = section("evaluation", required=False)

    task = {
        "name": name,
        "api_url": t.get("api_url"),
        "model": t.get("model"),
        "rpm": t.get("rpm", 60),
        "system": prompt.get("system"),
        "user": prompt.get("user"),
        "scheme": gen.get("scheme", "greedy"),
        "temperature": gen.get("temperature"),
        "max_tokens": gen.get("max_tokens", 512),
        "n": gen.get("n", 1),
        "output_field": t.get("output_field", "output"),
        "api_type": t.get("api_type", "chat"),
        "chat_template": t.get("chat_template"),
        "max_iterations": gen.get("max_iterations", 10),
    }
    overrides = {
        "api_url": args.api_url, "model": args.model, "rpm": args.rpm,
        "max_tokens": args.max_tokens, "scheme": args.scheme,
        "temperature": args.temperature, "n": args.n,
        "api_type": getattr(args, "api_type", None),
        "chat_template": getattr(args, "chat_template", None),
    }
    for k, v in overrides.items():
        if v is not None:
            task[k] = v

    if not isinstance(task["api_url"], str) or not task["api_url"].strip():
        raise ConfigError("'%s.api_url' must be a non-empty string" % prefix)
    if not isinstance(task["model"], str) or not task["model"].strip():
        raise ConfigError("'%s.model' must be a non-empty string" % prefix)
    if not _is_number(task["rpm"]) or task["rpm"] <= 0:
        raise ConfigError("'%s.rpm' must be a positive number" % prefix)
    for k in ("system", "user"):
        v = task[k]
        if v is None and k == "system":
            continue
        if not isinstance(v, str):
            raise ConfigError("'%s.prompt.%s' must be a string" % (prefix, k))
    if not isinstance(task["output_field"], str) or not task["output_field"]:
        raise ConfigError("'%s.output_field' must be a non-empty string" % prefix)

    scheme = task["scheme"]
    if scheme not in SCHEMES:
        raise ConfigError("unknown generation scheme %r (expected one of %s)"
                          % (scheme, ", ".join(SCHEMES)))
    mt = task["max_tokens"]
    if not isinstance(mt, int) or isinstance(mt, bool) or mt <= 0:
        raise ConfigError("'generation.max_tokens' must be a positive integer")
    n = task["n"]
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ConfigError("'generation.n' must be a positive integer")

    if task["api_type"] not in API_TYPES:
        raise ConfigError("'%s.api_type' must be one of %s (got %r)"
                          % (prefix, ", ".join(API_TYPES), task["api_type"]))
    if task["api_type"] == "completions":
        if task["chat_template"] is None:
            task["chat_template"] = "chatml"
        if task["chat_template"] not in CHAT_TEMPLATES:
            raise ConfigError("'%s.chat_template' must be one of %s (got %r)"
                              % (prefix, ", ".join(CHAT_TEMPLATES), task["chat_template"]))

    temp = task["temperature"]
    if temp is not None and not _is_number(temp):
        raise ConfigError("'generation.temperature' must be a number")
    if scheme == "agentic":
        if temp is None:
            temp = 0.0
        if temp < 0:
            raise ConfigError("'generation.temperature' must be >= 0")
        task["temperature"] = float(temp)
        task["n"] = 1
        if not _is_pos_int(task["max_iterations"]):
            raise ConfigError("'generation.max_iterations' must be a positive integer")
        task["tools"] = build_tools(t.get("tools"), prefix)
    elif scheme == "greedy":
        task["temperature"] = 0.0
        task["n"] = 1
    else:
        if temp is None:
            temp = 1.0
        if temp <= 0:
            raise ConfigError("scheme %r requires 'generation.temperature' > 0 (got %s)"
                              % (scheme, temp))
        task["temperature"] = float(temp)
        if scheme == "sample":
            task["n"] = 1

    if evaluation is None:
        if scheme == "rejection":
            raise ConfigError("scheme 'rejection' requires an 'evaluation' section")
        task["evaluation"] = None
    else:
        task["evaluation"] = validate_evaluation(evaluation, task, args)

    ns = t.get("num_solutions", 1)
    if getattr(args, "num_solutions", None) is not None:
        ns = args.num_solutions
    if not _is_pos_int(ns):
        raise ConfigError("'%s.num_solutions' must be a positive integer" % prefix)
    task["num_solutions"] = ns
    ma = gen.get("max_attempts")
    if ma is None:
        ma = 3 * ns
    elif not _is_pos_int(ma):
        raise ConfigError("'generation.max_attempts' must be a positive integer")
    task["max_attempts"] = ma
    task["icl"] = build_icl(t.get("icl"), args, prefix)
    return task


def build_tools(tools, prefix):
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ConfigError("'%s.tools' must be a list" % prefix)
    out = []
    seen = set()
    for i, tool in enumerate(tools):
        where = "%s.tools[%d]" % (prefix, i)
        if not isinstance(tool, dict):
            raise ConfigError("'%s' must be a mapping" % where)
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("'%s.name' must be a non-empty string" % where)
        if name in seen:
            raise ConfigError("duplicate tool name %r" % name)
        seen.add(name)
        params = tool.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise ConfigError("'%s.parameters' must be a mapping" % where)
        handler = tool.get("handler")
        if not isinstance(handler, dict):
            raise ConfigError("'%s.handler' must be a mapping" % where)
        htype = handler.get("type")
        if htype not in HANDLER_TYPES:
            raise ConfigError("'%s.handler.type' must be one of %s (got %r)"
                              % (where, ", ".join(HANDLER_TYPES), htype))
        if htype == "static_map":
            mapping = handler.get("mapping") or {}
            if not isinstance(mapping, dict):
                raise ConfigError("'%s.handler.mapping' must be a mapping" % where)
        if htype == "script":
            for k in ("command", "arg_field"):
                if not isinstance(handler.get(k), str) or not handler.get(k):
                    raise ConfigError("'%s.handler.%s' must be a non-empty string"
                                      % (where, k))
        desc = tool.get("description")
        out.append({"name": name, "description": "" if desc is None else str(desc),
                    "parameters": params, "handler": handler})
    return out


def _is_pos_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


ICL_STRATEGIES = ("fixed", "random", "round_robin")


def load_icl_file(path, label):
    examples = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError as e:
        raise ConfigError("%s: cannot read ICL file %s: %s" % (label, path, e))
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise ConfigError("%s: line %d of %s is not valid JSON: %s"
                              % (label, lineno, path, e))
        if not isinstance(obj, dict) or "input" not in obj or "output" not in obj:
            raise ConfigError("%s: line %d of %s must be an object with 'input' and "
                              "'output'" % (label, lineno, path))
        examples.append(obj)
    return examples


def build_icl(icl, args, prefix):
    if icl is None:
        return None
    if not isinstance(icl, dict):
        raise ConfigError("'%s.icl' must be a mapping" % prefix)
    setups_raw = icl.get("setups")
    if not isinstance(setups_raw, list) or not setups_raw:
        raise ConfigError("'%s.icl.setups' must be a non-empty list" % prefix)
    base_dir = os.path.dirname(os.path.abspath(args.config))
    setups = []
    names = set()
    for i, s in enumerate(setups_raw):
        label = "%s.icl.setups[%d]" % (prefix, i)
        if not isinstance(s, dict):
            raise ConfigError("'%s' must be a mapping" % label)
        name = s.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("'%s.name' must be a non-empty string" % label)
        if name in names:
            raise ConfigError("duplicate ICL setup name %r" % name)
        names.add(name)
        has_ex, has_file = "examples" in s, "file" in s
        if has_ex == has_file:
            raise ConfigError("'%s' must have exactly one of 'examples' or 'file'" % label)
        if has_file:
            if not isinstance(s["file"], str) or not s["file"]:
                raise ConfigError("'%s.file' must be a non-empty string" % label)
            path = s["file"]
            if not os.path.isabs(path):
                path = os.path.join(base_dir, path)
            examples = load_icl_file(path, label)
        else:
            examples = s["examples"]
            if not isinstance(examples, list):
                raise ConfigError("'%s.examples' must be a list" % label)
        for j, ex in enumerate(examples):
            if not isinstance(ex, dict) or not isinstance(ex.get("input"), dict) \
                    or not isinstance(ex.get("output"), str):
                raise ConfigError("'%s' example %d must have an 'input' object and an "
                                  "'output' string" % (label, j + 1))
        setups.append({"name": name, "examples": examples})
    k = icl.get("k")
    if getattr(args, "icl_k", None) is not None:
        k = args.icl_k
    if k is not None and not _is_pos_int(k):
        raise ConfigError("'%s.icl.k' must be a positive integer" % prefix)
    strategy = icl.get("strategy", "fixed")
    if getattr(args, "icl_strategy", None) is not None:
        strategy = args.icl_strategy
    if strategy not in ICL_STRATEGIES:
        raise ConfigError("'%s.icl.strategy' must be one of %s"
                          % (prefix, ", ".join(ICL_STRATEGIES)))
    for s in setups:
        if k is not None:
            s["examples"] = s["examples"][:k]
    return {"setups": setups, "strategy": strategy}


def validate_evaluation(ev, task, args):
    etype = ev.get("type")
    if etype not in EVAL_TYPES:
        raise ConfigError("unknown evaluation type %r (expected one of %s)"
                          % (etype, ", ".join(EVAL_TYPES)))
    out = {"type": etype, "answer_field": ev.get("answer_field"),
           "pattern": None, "regex": None}
    if etype in ("exact_match", "contains"):
        af = out["answer_field"]
        if not isinstance(af, str) or not af:
            raise ConfigError("evaluation type %r requires 'answer_field'" % etype)
    else:
        out["answer_field"] = None
    if etype == "regex":
        pattern = ev.get("pattern")
        if not isinstance(pattern, str) or pattern == "":
            raise ConfigError("evaluation type 'regex' requires 'pattern'")
        try:
            out["regex"] = re.compile(pattern)
        except re.error as e:
            raise ConfigError("invalid regex pattern %r: %s" % (pattern, e))
        out["pattern"] = pattern
    elif etype == "script":
        tmpl = ev.get("command_template")
        if not isinstance(tmpl, str) or not tmpl.strip():
            raise ConfigError("evaluation type 'script' requires 'command_template'")
        code = ev.get("success_exit_code", 0)
        if not isinstance(code, int) or isinstance(code, bool):
            raise ConfigError("'evaluation.success_exit_code' must be an integer")
        out["command_template"] = tmpl
        out["success_exit_code"] = code
    elif etype == "llm_judge":
        jp = ev.get("judge_prompt")
        if not isinstance(jp, dict):
            raise ConfigError("evaluation type 'llm_judge' requires a 'judge_prompt' mapping")
        if not isinstance(jp.get("user"), str):
            raise ConfigError("'evaluation.judge_prompt.user' must be a string")
        if jp.get("system") is not None and not isinstance(jp.get("system"), str):
            raise ConfigError("'evaluation.judge_prompt.system' must be a string")
        thr = ev.get("threshold")
        if not _is_number(thr):
            raise ConfigError("evaluation type 'llm_judge' requires a numeric 'threshold'")
        model = ev.get("model") or task["model"]
        if getattr(args, "eval_model", None):
            model = args.eval_model
        if not isinstance(model, str) or not model.strip():
            raise ConfigError("'evaluation.model' must be a non-empty string")
        out["judge_system"] = jp.get("system")
        out["judge_user"] = jp["user"]
        out["threshold"] = thr
        out["model"] = model
    if etype == "exact_match":
        default_extract = "last_number"
    elif etype == "llm_judge":
        default_extract = "first_number"
    else:
        default_extract = "full"
    extract_m = ev.get("extract", default_extract)
    if extract_m not in EXTRACTS:
        raise ConfigError("unknown extract method %r (expected one of %s)"
                          % (extract_m, ", ".join(EXTRACTS)))
    out["extract"] = extract_m
    return out


# ---------------------------------------------------------------------- input

def load_input(path):
    rows = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as e:
                    raise ConfigError("line %d of %s is not valid JSON: %s" % (lineno, path, e))
                if not isinstance(obj, dict):
                    raise ConfigError("line %d of %s is not a JSON object" % (lineno, path))
                rows.append(obj)
    except FileNotFoundError:
        raise ConfigError("input file not found: %s" % path)
    except IsADirectoryError:
        raise ConfigError("input path is a directory: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    return rows


def _fmt(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def render(template, row, index, keep_response=False, what="prompt template"):
    """Substitute {field} placeholders from ``row``. With keep_response,
    ``{__response__}`` is left untouched (filled in later)."""
    if template is None:
        return None

    def sub(m):
        name = m.group(1)
        if keep_response and name == RESPONSE_KEY:
            return m.group(0)
        if name not in row:
            raise ConfigError("row %d: missing field '%s' referenced by %s"
                              % (index, name, what))
        return _fmt(row[name])

    return PLACEHOLDER_RE.sub(sub, template)


def prepare_rows(task, rows):
    prepared = []
    ev = task["evaluation"]
    if task.get("icl"):
        for s in task["icl"]["setups"]:
            turns = []
            for j, ex in enumerate(s["examples"]):
                try:
                    content = render(task["user"], ex["input"], j)
                except ConfigError as e:
                    raise ConfigError("ICL setup %r: %s" % (s["name"], e))
                turns.append({"role": "user", "content": content})
                turns.append({"role": "assistant", "content": ex["output"]})
            s["turns"] = turns
    for i, row in enumerate(rows):
        messages = []
        system = render(task["system"], row, i)
        if system is not None:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": render(task["user"], row, i)})
        if ev and ev["answer_field"] and ev["answer_field"] not in row:
            raise ConfigError("row %d: missing field '%s' required by evaluation"
                              % (i, ev["answer_field"]))
        extra = {}
        if ev and ev["type"] == "script":
            extra["command"] = render(ev["command_template"], row, i, keep_response=True,
                                      what="evaluation.command_template")
        elif ev and ev["type"] == "llm_judge":
            extra["judge_system"] = render(ev["judge_system"], row, i, keep_response=True,
                                           what="evaluation.judge_prompt")
            extra["judge_user"] = render(ev["judge_user"], row, i, keep_response=True,
                                         what="evaluation.judge_prompt")
        prepared.append((messages, extra))
    return prepared


# ----------------------------------------------------------------- evaluation

def _to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return json.dumps(v) if isinstance(v, (dict, list, bool)) or v is None else str(v)


def extract(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text.replace(",", ""))
        return nums[-1] if nums else None
    if method == "first_number":
        m = NUMBER_RE.search(text.replace(",", ""))
        return m.group(0) if m else None
    if method == "last_line":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else None
    if method == "letter":
        for pat in LETTER_PATTERNS:
            m = pat.search(text)
            if m:
                return m.group(1)
        return None
    return text.strip()


def _num(s):
    try:
        return float(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def fill_response(text, response):
    return text.replace("{%s}" % RESPONSE_KEY, response) if text is not None else None


def run_script(command, success_code):
    """Run ``command`` in a shell; stdout/stderr are captured and discarded."""
    try:
        proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError:
        return False
    try:
        proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return False
    return proc.returncode == success_code


def evaluate(ev, text, row):
    """Return (passed, extracted_answer) for non-judge evaluation types."""
    if ev is None:
        return None, None
    if ev["type"] == "script":
        return run_script(fill_response(ev["_command"], text), ev["success_exit_code"]), None
    extracted = extract(text, ev["extract"])
    if ev["type"] == "exact_match":
        expected = _to_str(row.get(ev["answer_field"])).strip()
        if extracted is None:
            return False, None
        if extracted.strip() == expected:
            return True, extracted
        if ev["extract"] in ("last_number", "first_number"):
            a, b = _num(extracted), _num(expected)
            if a is not None and b is not None and math.isclose(a, b, rel_tol=0, abs_tol=1e-9):
                return True, extracted
        return False, extracted
    if ev["type"] == "contains":
        expected = _to_str(row.get(ev["answer_field"]))
        return (extracted is not None and expected in extracted), extracted
    # regex
    if extracted is None:
        return False, None
    m = ev["regex"].search(extracted)
    return (m is not None), (m.group(0) if m else extracted)


# ------------------------------------------------------------------------ http

class RateLimiter:
    """Spaces request starts evenly at the configured requests-per-minute."""

    def __init__(self, rpm):
        self.interval = 60.0 / float(rpm)
        self.lock = threading.Lock()
        self.next_time = None

    def acquire(self):
        with self.lock:
            now = time.monotonic()
            if self.next_time is None or self.next_time < now:
                self.next_time = now
            wait = self.next_time - now
            self.next_time += self.interval
        if wait > 0:
            time.sleep(wait)


class Client:
    def __init__(self, api_url, rpm):
        self.url = api_url.rstrip("/") + "/v1/chat/completions"
        self.comp_url = api_url.rstrip("/") + "/v1/completions"
        host = (urllib.parse.urlparse(self.url).hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1"):
            self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        else:
            self.opener = urllib.request.build_opener()
        self.limiter = RateLimiter(rpm)
        self.lock = threading.Lock()
        self.calls = 0
        self.first_start = None
        self.last_end = None

    def _record(self, start, end):
        with self.lock:
            self.calls += 1
            if self.first_start is None or start < self.first_start:
                self.first_start = start
            if self.last_end is None or end > self.last_end:
                self.last_end = end

    def _post_once(self, payload):
        """Return (kind, data, latency_ms). kind: ok | retry | fatal."""
        self.limiter.acquire()
        is_comp = "prompt" in payload
        url = self.comp_url if is_comp else self.url
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        start = time.monotonic()
        try:
            with self.opener.open(req, timeout=REQUEST_TIMEOUT) as resp:
                body = resp.read()
            kind = "ok"
        except urllib.error.HTTPError as e:
            try:
                e.read()
            except Exception:
                pass
            body = None
            kind = "retry" if e.code >= 500 else "fatal"
        except Exception:
            body = None
            kind = "retry"
        end = time.monotonic()
        self._record(start, end)
        latency = int(round((end - start) * 1000))
        if kind != "ok":
            return kind, None, latency
        try:
            parsed = json.loads(body)
            choice = parsed["choices"][0]
            if is_comp:
                content = choice["text"]
            else:
                content = choice["message"].get("content")
            if content is None:
                content = ""
            if not isinstance(content, str):
                content = _fmt(content)
            return "ok", (parsed, choice, content), latency
        except Exception:
            return "retry", None, latency

    def complete_full(self, payload):
        """Return (success, content, meta, choice)."""
        latency = 0
        for attempt in range(MAX_HTTP_ATTEMPTS):
            kind, data, latency = self._post_once(payload)
            if kind == "ok":
                parsed, choice, content = data
                usage = parsed.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                ct = int(usage.get("completion_tokens") or 0)
                tt = usage.get("total_tokens")
                meta = {
                    "model": payload["model"],
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": int(tt) if tt is not None else pt + ct,
                    "latency_ms": latency,
                    "finish_reason": choice.get("finish_reason"),
                }
                return True, content, meta, choice
            if kind == "fatal":
                break
            if attempt + 1 < MAX_HTTP_ATTEMPTS:
                time.sleep(min(0.2 * (2 ** attempt), 2.0))
        meta = {"model": payload["model"], "prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "latency_ms": latency, "finish_reason": None}
        return False, None, meta, None

    def complete(self, payload):
        """Return (success, content, meta)."""
        ok, content, meta, _choice = self.complete_full(payload)
        return ok, content, meta


# ---------------------------------------------------------------------- runner

def _score_value(s):
    v = _num(s) if s is not None else None
    if v is None:
        return None
    return int(v) if v.is_integer() else v


def judge(task, client, ev, extra, response):
    """Return (passed, score, extracted, judge_meta)."""
    messages = []
    system = fill_response(extra["judge_system"], response)
    if system is not None:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": fill_response(extra["judge_user"], response)})
    payload = make_payload(task, messages, model=ev["model"], temperature=0.0)
    ok, content, meta = client.complete(payload)
    if not ok:
        return False, None, None, meta
    extracted = extract(content, ev["extract"])
    score = _score_value(extracted)
    passed = score is not None and score >= ev["threshold"]
    return passed, score, extracted, meta


# ------------------------------------------------------------------ templates

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)


def _render_chatml(messages):
    out = []
    for m in messages:
        out.append("<|im_start|>%s\n%s<|im_end|>\n" % (m["role"], m["content"]))
    out.append("<|im_start|>assistant\n")
    return "".join(out)


def _render_llama3(messages):
    out = ["<|begin_of_text|>"]
    for m in messages:
        role = "ipython" if m["role"] == "tool" else m["role"]
        out.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>"
                   % (role, m["content"]))
    out.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
    return "".join(out)


def _render_mistral(messages):
    out = []
    pending_system = None
    for m in messages:
        role, content = m["role"], m["content"]
        if role == "system":
            pending_system = content if pending_system is None else \
                pending_system + "\n\n" + content
        elif role == "user":
            if pending_system is not None:
                content = "%s\n\n%s" % (pending_system, content)
                pending_system = None
            out.append("[INST] %s [/INST]" % content)
        elif role == "assistant":
            out.append("%s</s>" % content)
        else:  # tool
            out.append("[TOOL_RESULTS] %s [/TOOL_RESULTS]" % content)
    if pending_system is not None:
        out.append("[INST] %s [/INST]" % pending_system)
    return "".join(out)


def _render_zephyr(messages):
    out = []
    for m in messages:
        out.append("<|%s|>\n%s</s>\n" % (m["role"], m["content"]))
    out.append("<|assistant|>\n")
    return "".join(out)


TEMPLATE_RENDERERS = {
    "chatml": _render_chatml,
    "llama3": _render_llama3,
    "mistral": _render_mistral,
    "zephyr": _render_zephyr,
}


def _tools_prompt(tools):
    lines = ["You have access to the following tools:", ""]
    for t in tools:
        lines.append(json.dumps({"name": t["name"], "description": t["description"],
                                 "parameters": t["parameters"]}))
    lines += ["",
              "To call a tool, respond with one or more blocks of the form:",
              "<tool_call>",
              '{"name": "<tool name>", "arguments": {<arguments as JSON>}}',
              "</tool_call>",
              "Tool results will be returned to you. When you have the final answer, "
              "respond with plain text and no tool calls."]
    return "\n".join(lines)


def render_prompt(task, messages, tools=None):
    msgs = []
    for m in messages:
        c = m.get("content")
        msgs.append({"role": m["role"], "content": "" if c is None else _fmt(c)})
    if tools:
        tp = _tools_prompt(tools)
        if msgs and msgs[0]["role"] == "system":
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n\n" + tp}
        else:
            msgs.insert(0, {"role": "system", "content": tp})
    return TEMPLATE_RENDERERS[task["chat_template"]](msgs)


def make_payload(task, messages, model=None, temperature=None, tools=None):
    payload = {"model": model or task["model"]}
    if task.get("api_type") == "completions":
        payload["prompt"] = render_prompt(task, messages, tools)
    else:
        payload["messages"] = messages
        if tools:
            payload["tools"] = [{"type": "function",
                                 "function": {"name": t["name"],
                                              "description": t["description"],
                                              "parameters": t["parameters"]}}
                                for t in tools]
    payload["temperature"] = task["temperature"] if temperature is None else temperature
    payload["max_tokens"] = task["max_tokens"]
    return payload


# ---------------------------------------------------------------------- tools

def _tool_handler_static_map(tool, args):
    h = tool["handler"]
    required = tool["parameters"].get("required") or []
    key_name = None
    if isinstance(required, list) and required:
        key_name = required[0]
    else:
        props = tool["parameters"].get("properties") or {}
        if isinstance(props, dict) and props:
            key_name = next(iter(props))
        elif isinstance(args, dict) and args:
            key_name = next(iter(args))
    default = h.get("default", "NOT_FOUND")
    mapping = h.get("mapping") or {}
    if not isinstance(args, dict) or key_name not in args:
        return _fmt(default)
    key = args[key_name]
    key = key if isinstance(key, str) else _to_str(key)
    if key in mapping:
        return _fmt(mapping[key])
    for k, v in mapping.items():
        if _to_str(k) == key:
            return _fmt(v)
    return _fmt(default)


def _tool_handler_script(tool, args):
    h = tool["handler"]
    try:
        cmd = shlex.split(h["command"])
    except ValueError as e:
        return "ERROR: invalid command: %s" % e
    val = args.get(h["arg_field"]) if isinstance(args, dict) else None
    if val is None:
        val = ""
    cmd.append(val if isinstance(val, str) else _to_str(val))
    timeout = h.get("timeout", SCRIPT_TIMEOUT)
    if not _is_number(timeout) or timeout <= 0:
        timeout = SCRIPT_TIMEOUT
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        return "ERROR: %s" % e
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return "ERROR: command timed out after %s seconds" % timeout
    out = out.decode("utf-8", errors="replace")
    err = err.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        msg = err.strip() or "command exited with code %d" % proc.returncode
        return "ERROR: %s" % msg
    return out


def execute_tool(task, name, args):
    tool = next((t for t in task.get("tools") or [] if t["name"] == name), None)
    if tool is None:
        return "ERROR: unknown tool %r" % name
    htype = tool["handler"]["type"]
    try:
        if htype == "echo":
            return json.dumps(args)
        if htype == "static_map":
            return _tool_handler_static_map(tool, args)
        return _tool_handler_script(tool, args)
    except Exception as e:  # pragma: no cover - defensive
        return "ERROR: %s" % e


def _parse_args(raw):
    if isinstance(raw, dict):
        return raw, None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, None
    try:
        v = json.loads(raw)
    except (TypeError, ValueError) as e:
        return raw, "ERROR: invalid tool arguments: %s" % e
    return v, None


def _chat_tool_calls(choice):
    msg = (choice or {}).get("message") or {}
    calls = msg.get("tool_calls") or []
    out = []
    for k, c in enumerate(calls):
        if not isinstance(c, dict):
            continue
        fn = c.get("function") or {}
        out.append({"id": c.get("id") or "call_%d" % k, "name": fn.get("name"),
                    "raw": fn.get("arguments")})
    return out


def _text_tool_calls(text):
    out = []
    for k, m in enumerate(TOOL_CALL_RE.finditer(text or "")):
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            out.append({"id": "call_%d" % k, "name": None, "raw": m.group(1)})
            continue
        args = obj.get("arguments", obj.get("parameters", {}))
        out.append({"id": "call_%d" % k, "name": obj.get("name"), "raw": args})
    return out


def run_agentic(task, client, messages):
    """Run one tool-calling loop. Returns (output_text_or_None, info, meta)."""
    completions = task.get("api_type") == "completions"
    tools = task.get("tools") or []
    conv = [dict(m) for m in messages]
    iterations = 0
    tool_log = []
    details = []
    output = None
    finish = "max_iterations"
    t0 = time.monotonic()
    while iterations < task["max_iterations"]:
        payload = make_payload(task, conv, tools=tools)
        ok, content, meta, choice = client.complete_full(payload)
        iterations += 1
        if not ok:
            details.append({k: meta[k] for k in ("prompt_tokens", "completion_tokens",
                                                 "total_tokens", "latency_ms",
                                                 "finish_reason")})
            finish = "error"
            break
        calls = _text_tool_calls(content) if completions else _chat_tool_calls(choice)
        fr = meta["finish_reason"]
        if calls and completions:
            fr = "tool_calls"
        details.append({"prompt_tokens": meta["prompt_tokens"],
                        "completion_tokens": meta["completion_tokens"],
                        "total_tokens": meta["total_tokens"],
                        "latency_ms": meta["latency_ms"], "finish_reason": fr})
        if not calls:
            output = content
            finish = "stop"
            break
        results = []
        for c in calls:
            args, err = _parse_args(c["raw"])
            if c["name"] is None:
                res = "ERROR: malformed tool call"
            else:
                res = err if err is not None else execute_tool(task, c["name"], args)
            tool_log.append({"iteration": iterations, "tool": c["name"],
                             "args": args, "result": res})
            results.append(res)
        if completions:
            conv.append({"role": "assistant", "content": content})
            for res in results:
                conv.append({"role": "tool", "content": res})
        else:
            msg = dict((choice or {}).get("message") or {})
            msg["role"] = "assistant"
            msg.setdefault("content", None)
            conv.append(msg)
            for c, res in zip(calls, results):
                conv.append({"role": "tool", "tool_call_id": c["id"], "content": res})
    latency = int(round((time.monotonic() - t0) * 1000))
    pt = sum(d["prompt_tokens"] for d in details)
    ct = sum(d["completion_tokens"] for d in details)
    tt = sum(d["total_tokens"] for d in details)
    meta = {
        "model": task["model"],
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_tokens": tt,
        "latency_ms": latency,
        "finish_reason": finish,
        "iterations_detail": details,
    }
    info = {"iterations": iterations, "tool_calls": tool_log}
    return output, info, meta


def is_list_mode(task):
    return bool(task.get("icl")) or task.get("num_solutions", 1) > 1


def _icl_plan(task, rng):
    """Return a function attempt_index -> setup (or None), and the attempt cap."""
    icl = task.get("icl")
    scheme = task["scheme"]
    ns = task["num_solutions"]
    if scheme == "greedy":
        if icl:
            setups = icl["setups"]
            return (lambda i: setups[i]), min(ns, len(setups))
        return (lambda i: None), 1
    cap = ns if scheme in ("sample", "agentic") else task["max_attempts"]
    if not icl:
        return (lambda i: None), cap
    setups = icl["setups"]
    strategy = icl["strategy"]
    if strategy == "fixed":
        return (lambda i: setups[0]), cap
    if strategy == "round_robin":
        return (lambda i: setups[i % len(setups)]), cap
    return (lambda i: rng.choice(setups)), cap


def process_row_multi(task, client, row, prepared):
    messages, extra = prepared
    ev = task["evaluation"]
    is_judge = bool(ev) and ev["type"] == "llm_judge"
    if ev and ev["type"] == "script":
        ev = dict(ev, _command=extra["command"])
    field = task["output_field"]
    pick, cap = _icl_plan(task, random.Random())
    rejection = task["scheme"] == "rejection"
    ns = task["num_solutions"]
    outputs, metas = [], []
    passed = 0
    for i in range(cap):
        if rejection and passed >= ns:
            break
        setup = pick(i)
        name = setup["name"] if setup else None
        msgs = list(messages)
        if setup:
            msgs = msgs[:-1] + setup["turns"] + msgs[-1:]
        if task["scheme"] == "agentic":
            content, info, meta = run_agentic(task, client, msgs)
            ok = content is not None
            meta["iterations"] = info["iterations"]
            meta["tool_calls"] = info["tool_calls"]
        else:
            ok, content, meta = client.complete(make_payload(task, msgs))
        meta["icl_setup"] = name
        meta["evaluation_passed"] = None
        metas.append(meta)
        if not ok:
            if ev:
                meta["evaluation_passed"] = False
            continue
        p = None
        if ev:
            if is_judge:
                p, _sc, _x, jmeta = judge(task, client, ev, extra, content)
                meta["judge_meta"] = jmeta
            else:
                p, _x = evaluate(ev, content, row)
            p = bool(p)
            meta["evaluation_passed"] = p
        if rejection and not p:
            continue
        outputs.append({field: content, "icl_setup": name})
        if p or not ev:
            passed += 1
    return {
        "input": row,
        "output": outputs,
        "result": {"passed": passed, "failed": len(metas) - passed,
                   "attempts": len(metas)},
        "meta": metas,
    }


def process_row(task, client, row, prepared):
    if is_list_mode(task):
        return process_row_multi(task, client, row, prepared)
    messages, extra = prepared
    if task["scheme"] == "agentic":
        return process_row_agentic(task, client, row, prepared)
    payload = make_payload(task, messages)
    ev = task["evaluation"]
    is_judge = bool(ev) and ev["type"] == "llm_judge"
    if ev and ev["type"] == "script":
        ev = dict(ev, _command=extra["command"])
    attempts = 1 if task["scheme"] != "rejection" else task["n"]
    metas = []
    output = None
    passed = False if ev else None
    extracted = None
    score = None
    for _ in range(attempts):
        ok, content, meta = client.complete(payload)
        metas.append(meta)
        if not ok:
            output, extracted, score = None, None, None
            passed = False if ev else None
            break
        if is_judge:
            p, sc, x, jmeta = judge(task, client, ev, extra, content)
            meta["judge_meta"] = jmeta
        else:
            p, x = evaluate(ev, content, row)
            sc = None
        if task["scheme"] != "rejection":
            output, passed, extracted, score = {task["output_field"]: content}, p, x, sc
            break
        if p:
            output, passed, extracted, score = {task["output_field"]: content}, True, x, sc
            break
        passed, extracted, score = False, None, sc
    result = {"passed": passed, "extracted_answer": extracted, "attempts": len(metas)}
    if is_judge:
        result["judge_score"] = score
    return {
        "input": row,
        "output": output,
        "result": result,
        "meta": metas[0] if len(metas) == 1 else metas,
    }


def process_row_agentic(task, client, row, prepared):
    messages, extra = prepared
    ev = task["evaluation"]
    is_judge = bool(ev) and ev["type"] == "llm_judge"
    if ev and ev["type"] == "script":
        ev = dict(ev, _command=extra["command"])
    content, info, meta = run_agentic(task, client, messages)
    passed = False if ev else None
    if content is None and meta.get("finish_reason") == "max_iterations":
        # Hitting the iteration limit is a failed evaluation (output is null),
        # even when no evaluation block is configured.
        passed = False
    extracted = score = None
    output = None
    if content is not None:
        output = {task["output_field"]: content}
        if is_judge:
            passed, score, extracted, jmeta = judge(task, client, ev, extra, content)
            meta["judge_meta"] = jmeta
        elif ev:
            passed, extracted = evaluate(ev, content, row)
            passed = bool(passed)
    result = {"passed": passed, "extracted_answer": extracted, "attempts": 1,
              "iterations": info["iterations"], "tool_calls": info["tool_calls"]}
    if is_judge:
        result["judge_score"] = score
    return {"input": row, "output": output, "result": result, "meta": meta}


def resolve_inputs(args, is_multi, names, all_names):
    """Return {task_name: input_path} for the selected tasks."""
    inputs = args.input or []
    if args.input_dir and inputs:
        raise ConfigError("--input and --input-dir cannot be combined")
    if not is_multi:
        name = names[0]
        if args.input_dir:
            return {name: os.path.join(args.input_dir, name + ".jsonl")}
        if len(inputs) != 1:
            raise ConfigError("exactly one --input is required for a single-task config")
        spec = inputs[0]
        if spec.startswith(name + "=") and not os.path.exists(spec):
            spec = spec[len(name) + 1:]
        return {name: spec}
    if args.input_dir:
        if not os.path.isdir(args.input_dir):
            raise ConfigError("input directory not found: %s" % args.input_dir)
        return {n: os.path.join(args.input_dir, n + ".jsonl") for n in names}
    if not inputs:
        raise ConfigError("multi-task configs require --input <task=path> or --input-dir")
    mapping = {}
    for spec in inputs:
        name, sep, path = spec.partition("=")
        if not sep or not name or not path:
            raise ConfigError("--input for a multi-task config must be <task=path> (got %r)"
                              % spec)
        if name not in all_names:
            raise ConfigError("--input refers to unknown task %r" % name)
        if name in mapping:
            raise ConfigError("duplicate --input for task %r" % name)
        mapping[name] = path
    out = {}
    for n in names:
        if n not in mapping:
            raise ConfigError("no input given for task %r" % n)
        out[n] = mapping[n]
    return out


def summarize(results):
    passed = failed = pt = ct = 0
    for r in results:
        metas = r["meta"] if isinstance(r["meta"], list) else [r["meta"]]
        for m in metas:
            pt += m.get("prompt_tokens") or m.get("total_prompt_tokens") or 0
            ct += m.get("completion_tokens") or m.get("total_completion_tokens") or 0
            jm = m.get("judge_meta")
            if isinstance(jm, dict):
                pt += jm.get("prompt_tokens") or 0
                ct += jm.get("completion_tokens") or 0
        rp = r["result"]["passed"]
        if isinstance(r["output"], list):
            if rp > 0:
                passed += 1
            else:
                failed += 1
        elif r["output"] is None or rp is False:
            failed += 1
        elif rp is True or rp is None:
            passed += 1
    return passed, failed, pt, ct


def run(args):
    raw = load_yaml(args.config)
    is_multi, all_tasks = parse_config(raw)
    all_names = [n for n, _ in all_tasks]
    selected = all_tasks
    if args.task:
        for n in args.task:
            if n not in all_names:
                raise ConfigError("unknown task %r (available: %s)"
                                  % (n, ", ".join(all_names)))
        wanted = set(args.task)
        selected = [(n, t) for n, t in all_tasks if n in wanted]

    tasks = []
    for name, t in selected:
        prefix = "task" if not is_multi else "tasks.%s" % name
        tasks.append(build_task(name, t, args, prefix))

    input_paths = resolve_inputs(args, is_multi, [t["name"] for t in tasks], all_names)
    jobs = []
    for task in tasks:
        rows = load_input(input_paths[task["name"]])
        try:
            prepared = prepare_rows(task, rows)
        except ConfigError as e:
            if is_multi:
                raise ConfigError("task %s: %s" % (task["name"], e))
            raise
        jobs.append((task, rows, prepared))

    if is_multi:
        out_dir = args.output
        if os.path.exists(out_dir) and not os.path.isdir(out_dir):
            raise ConfigError("--output must be a directory for multi-task configs: %s"
                              % out_dir)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            raise ConfigError("cannot create output directory %s: %s" % (out_dir, e))
        out_paths = {t["name"]: os.path.join(out_dir, t["name"] + ".jsonl") for t in tasks}
    else:
        out_paths = {tasks[0]["name"]: args.output}

    files = {}
    clients = {t["name"]: Client(t["api_url"], t["rpm"]) for t in tasks}
    all_results = {}
    try:
        for task in tasks:
            p = out_paths[task["name"]]
            try:
                files[task["name"]] = open(p, "w", encoding="utf-8")
            except OSError as e:
                raise ConfigError("cannot open output file %s: %s" % (p, e))

        total_rows = sum(len(rows) for _, rows, _ in jobs)
        workers = max(int(max(8, min(256, t["rpm"] // 4))) for t in tasks)
        workers = max(1, min(workers, total_rows)) if total_rows else 1
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            # interleave submissions across tasks so tasks progress together
            maxlen = max([len(rows) for _, rows, _ in jobs] + [0])
            for i in range(maxlen):
                for task, rows, prepared in jobs:
                    if i < len(rows):
                        futures[(task["name"], i)] = pool.submit(
                            process_row, task, clients[task["name"]], rows[i], prepared[i])
            for task, rows, _ in jobs:
                f = files[task["name"]]
                res = []
                for i in range(len(rows)):
                    r = futures[(task["name"], i)].result()
                    res.append(r)
                    f.write(json.dumps(r) + "\n")
                    f.flush()
                all_results[task["name"]] = res
    finally:
        for f in files.values():
            f.close()

    total = passed = failed = pt = ct = calls = 0
    first_start = last_end = None
    per_task = {}
    for task, rows, _ in jobs:
        name = task["name"]
        c = clients[name]
        p, fl, tpt, tct = summarize(all_results[name])
        sols = sum(len(r["output"]) if isinstance(r["output"], list)
                   else (1 if r["output"] is not None else 0)
                   for r in all_results[name])
        per_task[name] = {"total": len(rows), "passed": p, "failed": fl,
                          "total_solutions": sols,
                          "avg_solutions_per_input":
                              round(sols / len(rows), 4) if rows else 0.0,
                          "total_api_calls": c.calls}
        total += len(rows)
        passed += p
        failed += fl
        pt += tpt
        ct += tct
        calls += c.calls
        if c.first_start is not None and (first_start is None or c.first_start < first_start):
            first_start = c.first_start
        if c.last_end is not None and (last_end is None or c.last_end > last_end):
            last_end = c.last_end
    elapsed = 0.0
    if first_start is not None and last_end is not None:
        elapsed = max(0.0, last_end - first_start)
    throughput = (calls / elapsed * 60.0) if elapsed > 0 else 0.0
    summary = {
        "total": total,
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    }
    if is_multi:
        # Part 1 single-task configs keep the unchanged Part 1 summary shape.
        summary["tasks"] = per_task
    sys.stdout.write(json.dumps(summary) + "\n")
    sys.stdout.flush()
    return 0


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py")
    sub = p.add_subparsers(dest="command", parser_class=_Parser)
    r = sub.add_parser("run", help="run one or more tasks")
    r.add_argument("--config", required=True)
    r.add_argument("--input", action="append",
                   help="input JSONL path, or <task=path> for multi-task configs (repeatable)")
    r.add_argument("--input-dir", dest="input_dir",
                   help="directory containing <task_name>.jsonl files")
    r.add_argument("--output", required=True)
    r.add_argument("--task", action="append", help="run only this task (repeatable)")
    r.add_argument("--api-url", dest="api_url")
    r.add_argument("--model")
    r.add_argument("--eval-model", dest="eval_model")
    r.add_argument("--rpm", type=int)
    r.add_argument("--max-tokens", dest="max_tokens", type=int)
    r.add_argument("--scheme", choices=SCHEMES)
    r.add_argument("--temperature", type=float)
    r.add_argument("--n", type=int)
    r.add_argument("--num-solutions", dest="num_solutions", type=int)
    r.add_argument("--icl-strategy", dest="icl_strategy", choices=ICL_STRATEGIES)
    r.add_argument("--icl-k", dest="icl_k", type=int)
    r.add_argument("--api-type", dest="api_type", choices=API_TYPES)
    r.add_argument("--chat-template", dest="chat_template", choices=CHAT_TEMPLATES)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.print_usage(sys.stderr)
        sys.stderr.write("error: a command is required (run)\n")
        return 1
    if not args.input and not args.input_dir:
        sys.stderr.write("error: --input or --input-dir is required\n")
        return 1
    try:
        return run(args)
    except ConfigError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
