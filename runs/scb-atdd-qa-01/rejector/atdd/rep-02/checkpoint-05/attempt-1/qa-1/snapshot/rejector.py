#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat/completions API,
including agentic (tool-calling) generation."""
import argparse
import json
import math
from collections import deque
import os
import shlex
import signal
import subprocess
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCHEMES = ("greedy", "sample", "rejection", "agentic")
API_TYPES = ("chat", "completions")
TEMPLATES = ("chatml", "llama3", "mistral", "zephyr")
HANDLER_TYPES = ("echo", "static_map", "script")
TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
EVAL_TYPES = ("exact_match", "contains", "regex", "script", "llm_judge")
EXTRACTS = ("last_number", "last_line", "full", "letter", "first_number")
SCRIPT_TIMEOUT = 10
MAX_RETRIES = 3
MAX_CONN_RETRIES = 8
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")
FIRST_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
LETTER_ANSWER_RE = re.compile(r"(?i:answer)\s*(?:(?i:is)\s*)?[:\-]?\s*\(?([A-D])(?![A-Za-z0-9])")
LETTER_RE = re.compile(r"(?<![A-Za-z0-9])\(?([A-D])(?![A-Za-z0-9])")


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------------- YAML


def _load_yaml(text):
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ConfigError("invalid YAML: %s" % e)
    try:
        return json.loads(text)
    except ValueError:
        pass
    return _mini_yaml(text)


def _scalar(v):
    v = v.strip()
    if v == "" or v in ("null", "~", "Null", "NULL"):
        return None
    if v[0] in "\"'":
        if v[0] == '"':
            try:
                return json.loads(v)
            except ValueError:
                raise ConfigError("invalid quoted string: %s" % v)
        if v.endswith("'") and len(v) >= 2:
            return v[1:-1].replace("''", "'")
        raise ConfigError("invalid quoted string: %s" % v)
    if v in ("true", "True", "TRUE"):
        return True
    if v in ("false", "False", "FALSE"):
        return False
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    if " #" in v:
        return _scalar(v.split(" #", 1)[0])
    return v


def _mini_yaml(text):
    """Minimal block-mapping YAML parser (fallback when PyYAML is absent)."""
    root = {}
    stack = [(-1, root)]
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if ":" not in stripped:
            raise ConfigError("cannot parse config line %d" % lineno)
        key, _, val = stripped.partition(":")
        key = key.strip().strip("\"'")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if not stack:
            raise ConfigError("bad indentation at line %d" % lineno)
        parent = stack[-1][1]
        if val.strip() == "" or val.strip().startswith("#"):
            child = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _scalar(val)
    # empty mappings become None (as in YAML)
    def fix(d):
        for k, v in list(d.items()):
            if isinstance(v, dict):
                d[k] = fix(v) if v else None
        return d
    return fix(root)


# --------------------------------------------------------------------------- config


def _num(value, name, kind):
    if isinstance(value, bool):
        raise ConfigError("%s must be a number" % name)
    try:
        return kind(value)
    except (TypeError, ValueError):
        raise ConfigError("%s must be a %s, got %r" % (name, kind.__name__, value))


MERGED_SECTIONS = ("prompt", "generation", "evaluation", "rate_limits", "cost")


def _merge(defaults, task):
    out = dict(defaults)
    for k, v in task.items():
        if k in MERGED_SECTIONS and isinstance(v, dict) and isinstance(out.get(k), dict):
            m = dict(out[k])
            m.update(v)
            out[k] = m
        else:
            out[k] = v
    return out


def load_config(path, args):
    """Return (multi, {name: raw_task_mapping}) preserving config order."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    data = _load_yaml(text)
    if not isinstance(data, dict):
        raise ConfigError("config must be a mapping")
    if "task" in data:
        task = data["task"]
        if not isinstance(task, dict):
            raise ConfigError("config 'task' must be a mapping")
        name = task.get("name")
        if name is None:
            name = "task"
        return False, {str(name): task}
    tasks = data.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("config must contain a 'task' mapping or a non-empty 'tasks' mapping")
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError("config 'defaults' must be a mapping")
    out = {}
    for name, t in tasks.items():
        if t is None:
            t = {}
        if not isinstance(t, dict):
            raise ConfigError("task %r must be a mapping" % name)
        merged = _merge(defaults, t)
        merged["name"] = str(name)
        out[str(name)] = merged
    return True, out


def build_task(task, args):
    cfg = {}
    cfg["name"] = task.get("name")
    cfg["api_url"] = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["model"] = args.model if args.model is not None else task.get("model")
    rl = task.get("rate_limits") or {}
    if not isinstance(rl, dict):
        raise ConfigError("task.rate_limits must be a mapping")
    rpm = args.rpm if args.rpm is not None else rl.get("rpm", task.get("rpm"))
    cfg["rpm"] = None if rpm is None else _num(rpm, "rpm", int)
    if cfg["rpm"] is not None and cfg["rpm"] <= 0:
        raise ConfigError("rpm must be > 0")
    tpm = getattr(args, "tpm", None)
    if tpm is None:
        tpm = rl.get("tpm")
    cfg["tpm"] = None if tpm is None else _num(tpm, "tpm", int)
    if cfg["tpm"] is not None and cfg["tpm"] <= 0:
        raise ConfigError("tpm must be > 0")
    mc = getattr(args, "max_concurrent", None)
    if mc is None:
        mc = rl.get("max_concurrent")
    cfg["max_concurrent"] = None if mc is None else _num(mc, "max_concurrent", int)
    if cfg["max_concurrent"] is not None and cfg["max_concurrent"] <= 0:
        raise ConfigError("max_concurrent must be > 0")
    cost = task.get("cost")
    if cost is not None and not isinstance(cost, dict):
        raise ConfigError("task.cost must be a mapping")
    if cost is not None or getattr(args, "budget", None) is not None:
        cost = cost or {}
        c = {}
        for key in ("prompt_cost_per_1k", "completion_cost_per_1k"):
            v = cost.get(key, 0.0)
            c[key] = _num(0.0 if v is None else v, key, float)
            if c[key] < 0:
                raise ConfigError("cost.%s must be >= 0" % key)
        b = getattr(args, "budget", None)
        if b is None:
            b = cost.get("budget")
        c["budget"] = None if b is None else _num(b, "budget", float)
        cfg["cost"] = c
    else:
        cfg["cost"] = None
    schema = task.get("output_schema")
    if schema is not None and not isinstance(schema, dict):
        raise ConfigError("task.output_schema must be a mapping")
    cfg["output_schema"] = schema
    if not cfg["api_url"] or not isinstance(cfg["api_url"], str):
        raise ConfigError("task.api_url is required")
    if not cfg["model"] or not isinstance(cfg["model"], str):
        raise ConfigError("task.model is required")

    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise ConfigError("task.prompt is required and must be a mapping")
    system = prompt.get("system")
    user = prompt.get("user")
    if user is None or not isinstance(user, str):
        raise ConfigError("task.prompt.user is required and must be a string")
    if system is not None and not isinstance(system, str):
        raise ConfigError("task.prompt.system must be a string")
    cfg["system"] = system
    cfg["user"] = user

    gen = task.get("generation") or {}
    if not isinstance(gen, dict):
        raise ConfigError("task.generation must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError(
            "generation.scheme must be one of %s, got %r" % (", ".join(SCHEMES), scheme)
        )
    cfg["scheme"] = scheme
    temp = args.temperature if args.temperature is not None else gen.get("temperature")
    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    cfg["max_tokens"] = _num(max_tokens, "max_tokens", int)
    if cfg["max_tokens"] <= 0:
        raise ConfigError("max_tokens must be > 0")
    n = args.n if args.n is not None else gen.get("n", 1)
    n = _num(n if n is not None else 1, "n", int)

    api_type = getattr(args, "api_type", None) or task.get("api_type") or "chat"
    if api_type not in API_TYPES:
        raise ConfigError("api_type must be one of %s, got %r" % (", ".join(API_TYPES), api_type))
    cfg["api_type"] = api_type
    tmpl = getattr(args, "chat_template", None) or task.get("chat_template") or "chatml"
    if tmpl not in TEMPLATES:
        raise ConfigError("chat_template must be one of %s, got %r" % (", ".join(TEMPLATES), tmpl))
    cfg["chat_template"] = tmpl

    cfg["tools"] = parse_tools(task.get("tools"))
    if scheme == "agentic":
        mi = gen.get("max_iterations", 10)
        mi = _num(10 if mi is None else mi, "max_iterations", int)
        if mi < 1:
            raise ConfigError("generation.max_iterations must be >= 1, got %d" % mi)
        cfg["max_iterations"] = mi
        t = 0.0 if temp is None else _num(temp, "temperature", float)
        if t < 0:
            raise ConfigError("generation.temperature must be >= 0, got %s" % t)
        cfg["temperature"] = t
        cfg["n"] = 1
    elif scheme == "greedy":
        cfg["temperature"] = 0.0
        cfg["n"] = 1
    else:
        if temp is None:
            raise ConfigError("generation.temperature is required and must be > 0 for scheme %r" % scheme)
        temp = _num(temp, "temperature", float)
        if not temp > 0:
            raise ConfigError("generation.temperature must be > 0 for scheme %r, got %s" % (scheme, temp))
        cfg["temperature"] = temp
        if scheme == "rejection":
            if n < 1:
                raise ConfigError("generation.n must be >= 1 for rejection, got %d" % n)
            cfg["n"] = n
        else:
            cfg["n"] = 1

    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection" and schema is None:
            raise ConfigError("evaluation is required for scheme 'rejection'")
        cfg["evaluation"] = None
    else:
        if not isinstance(ev, dict):
            raise ConfigError("task.evaluation must be a mapping")
        etype = ev.get("type")
        if etype not in EVAL_TYPES:
            raise ConfigError(
                "evaluation.type must be one of %s, got %r" % (", ".join(EVAL_TYPES), etype)
            )
        extract = ev.get("extract", "full")
        if extract is None:
            extract = "full"
        if extract not in EXTRACTS:
            raise ConfigError(
                "evaluation.extract must be one of %s, got %r" % (", ".join(EXTRACTS), extract)
            )
        e = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
        if etype == "script":
            ct = ev.get("command_template")
            if not ct or not isinstance(ct, str):
                raise ConfigError("evaluation.command_template is required for type 'script'")
            e["command_template"] = ct
            sc = ev.get("success_exit_code", 0)
            e["success_exit_code"] = _num(0 if sc is None else sc, "success_exit_code", int)
        elif etype == "llm_judge":
            jp = ev.get("judge_prompt")
            if not isinstance(jp, dict) or not isinstance(jp.get("user"), str):
                raise ConfigError("evaluation.judge_prompt.user is required for type 'llm_judge'")
            if jp.get("system") is not None and not isinstance(jp.get("system"), str):
                raise ConfigError("evaluation.judge_prompt.system must be a string")
            e["judge_system"] = jp.get("system")
            e["judge_user"] = jp["user"]
            if ev.get("threshold") is None:
                raise ConfigError("evaluation.threshold is required for type 'llm_judge'")
            e["threshold"] = _num(ev.get("threshold"), "threshold", float)
            if ev.get("extract") is None:
                e["extract"] = "first_number"
            jm = getattr(args, "eval_model", None) or ev.get("model") or cfg["model"]
            if not isinstance(jm, str):
                raise ConfigError("evaluation.model must be a string")
            e["model"] = jm
        elif etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not af or not isinstance(af, str):
                raise ConfigError("evaluation.answer_field is required for type %r" % etype)
            e["answer_field"] = af
        else:
            pat = ev.get("pattern")
            if not pat or not isinstance(pat, str):
                raise ConfigError("evaluation.pattern is required for type 'regex'")
            try:
                e["regex"] = re.compile(pat)
            except re.error as err:
                raise ConfigError("evaluation.pattern is not a valid regex: %s" % err)
            e["pattern"] = pat
        cfg["evaluation"] = e

    of = task.get("output_field", "output")
    if not of or not isinstance(of, str):
        raise ConfigError("task.output_field must be a non-empty string")
    cfg["output_field"] = of

    ns = getattr(args, "num_solutions", None)
    if ns is None:
        ns = task.get("num_solutions", 1)
    ns = _num(1 if ns is None else ns, "num_solutions", int)
    if ns < 1:
        raise ConfigError("num_solutions must be >= 1, got %d" % ns)
    cfg["num_solutions"] = ns
    cfg["icl"] = parse_icl(task.get("icl"), cfg["user"], args)
    ma = gen.get("max_attempts")
    if ma is None:
        ma = 3 * ns
    ma = _num(ma, "max_attempts", int)
    if ma < 1:
        raise ConfigError("generation.max_attempts must be >= 1, got %d" % ma)
    cfg["max_attempts"] = ma
    cfg["list_mode"] = cfg["icl"] is not None or ns > 1
    return cfg


ICL_STRATEGIES = ("fixed", "random", "round_robin")


def parse_tools(tools):
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ConfigError("task.tools must be a list")
    out = []
    for i, t in enumerate(tools):
        if not isinstance(t, dict):
            raise ConfigError("tools[%d] must be a mapping" % i)
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("tools[%d].name is required" % i)
        params = t.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise ConfigError("tool %r: parameters must be a mapping" % name)
        h = t.get("handler")
        if not isinstance(h, dict) or h.get("type") not in HANDLER_TYPES:
            raise ConfigError(
                "tool %r: handler.type must be one of %s" % (name, ", ".join(HANDLER_TYPES))
            )
        if h["type"] == "static_map" and not isinstance(h.get("mapping") or {}, dict):
            raise ConfigError("tool %r: handler.mapping must be a mapping" % name)
        if h["type"] == "script":
            if not isinstance(h.get("command"), str) or not h.get("command"):
                raise ConfigError("tool %r: handler.command is required" % name)
            if not isinstance(h.get("arg_field"), str) or not h.get("arg_field"):
                raise ConfigError("tool %r: handler.arg_field is required" % name)
        out.append({
            "name": name,
            "description": t.get("description") or "",
            "parameters": params,
            "handler": h,
        })
    return out


def _check_example(ex, where):
    if not isinstance(ex, dict) or "input" not in ex or "output" not in ex:
        raise ConfigError("%s: ICL example must have 'input' and 'output'" % where)
    if not isinstance(ex["input"], dict):
        raise ConfigError("%s: ICL example 'input' must be an object" % where)
    if not isinstance(ex["output"], str):
        raise ConfigError("%s: ICL example 'output' must be a string" % where)
    return {"input": ex["input"], "output": ex["output"]}


def _load_icl_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise ConfigError("cannot read ICL file %s: %s" % (path, e))
    out = []
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise ConfigError("%s line %d is not valid JSON: %s" % (path, i, e))
        out.append(_check_example(obj, "%s line %d" % (path, i)))
    return out


def parse_icl(icl, user_template, args):
    if icl is None:
        return None
    if not isinstance(icl, dict):
        raise ConfigError("task.icl must be a mapping")
    setups_raw = icl.get("setups")
    if not isinstance(setups_raw, list) or not setups_raw:
        raise ConfigError("icl.setups must be a non-empty list")
    base = getattr(args, "config_dir", None) or "."
    setups = []
    for j, s in enumerate(setups_raw):
        if not isinstance(s, dict):
            raise ConfigError("icl.setups[%d] must be a mapping" % j)
        name = s.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("icl.setups[%d].name is required" % j)
        has_ex = s.get("examples") is not None
        has_file = s.get("file") is not None
        if has_ex == has_file:
            raise ConfigError("icl setup %r must have exactly one of 'examples' or 'file'" % name)
        if has_ex:
            if not isinstance(s["examples"], list):
                raise ConfigError("icl setup %r: examples must be a list" % name)
            exs = [_check_example(e, "icl setup %r" % name) for e in s["examples"]]
        else:
            if not isinstance(s["file"], str):
                raise ConfigError("icl setup %r: file must be a string" % name)
            exs = _load_icl_file(os.path.join(base, s["file"]))
        setups.append({"name": name, "examples": exs})
    k = getattr(args, "icl_k", None)
    if k is None:
        k = icl.get("k")
    if k is not None:
        k = _num(k, "icl.k", int)
        if k < 0:
            raise ConfigError("icl.k must be >= 0, got %d" % k)
    strategy = getattr(args, "icl_strategy", None) or icl.get("strategy") or "fixed"
    if strategy not in ICL_STRATEGIES:
        raise ConfigError("icl.strategy must be one of %s, got %r" % (", ".join(ICL_STRATEGIES), strategy))
    for s in setups:
        if k is not None:
            s["examples"] = s["examples"][:k]
        turns = []
        for ex in s["examples"]:
            try:
                turns.append({"role": "user", "content": render(user_template, ex["input"])})
            except KeyError as e:
                raise ConfigError("icl setup %r: example input missing field %s" % (s["name"], e))
            turns.append({"role": "assistant", "content": ex["output"]})
        s["turns"] = turns
    return {"setups": setups, "strategy": strategy}


# --------------------------------------------------------------------------- input


def load_input(path, cfg):
    prefix = "task %r: " % cfg["name"] if cfg.get("name") else ""
    try:
        return _load_input(path, cfg)
    except ConfigError as e:
        raise ConfigError(prefix + str(e))


def _load_input(path, cfg):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    rows = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as e:
            raise ConfigError("input line %d is not valid JSON: %s" % (lineno, e))
        if not isinstance(row, dict):
            raise ConfigError("input line %d must be a JSON object" % lineno)
        rows.append(row)

    templates = [cfg["user"]] + ([cfg["system"]] if cfg["system"] else [])
    fields = []
    for t in templates:
        for name in PLACEHOLDER_RE.findall(t):
            if name not in fields:
                fields.append(name)
    ev = cfg["evaluation"]
    if ev and ev["type"] == "llm_judge":
        extra = [ev["judge_user"]] + ([ev["judge_system"]] if ev["judge_system"] else [])
    elif ev and ev["type"] == "script":
        extra = [ev["command_template"]]
    else:
        extra = []
    for t in extra:
        for name in PLACEHOLDER_RE.findall(t):
            if name != "__response__" and name not in fields:
                fields.append(name)
    for idx, row in enumerate(rows):
        for name in fields:
            if name not in row:
                raise ConfigError(
                    "row %d: missing field '%s' referenced by prompt template" % (idx, name)
                )
        if ev and ev["answer_field"] and ev["answer_field"] not in row:
            raise ConfigError(
                "row %d: missing answer field '%s'" % (idx, ev["answer_field"])
            )
    return rows


def render(template, row):
    def repl(m):
        v = row[m.group(1)]
        return v if isinstance(v, str) else json.dumps(v) if not isinstance(v, (int, float)) else str(v)
    return PLACEHOLDER_RE.sub(repl, template)


# --------------------------------------------------------------------------- evaluation


def extract(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        return nums[-1].replace(",", "") if nums else None
    if method == "first_number":
        m = FIRST_NUMBER_RE.search(text)
        return m.group(0) if m else None
    if method == "letter":
        m = LETTER_ANSWER_RE.search(text) or LETTER_RE.search(text)
        return m.group(1) if m else None
    if method == "last_line":
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        return lines[-1] if lines else None
    return text


def _as_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    return str(v)


def _numeq(a, b):
    try:
        return float(a.replace(",", "")) == float(b.replace(",", ""))
    except (ValueError, AttributeError):
        return False


def run_script(command):
    """Run command in a shell; return exit code or None on timeout/error."""
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        proc.communicate(timeout=SCRIPT_TIMEOUT)  # output captured, discarded
        return proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return None


def script_eval(text, row, ev):
    ctx = dict(row)
    ctx["__response__"] = text
    command = render(ev["command_template"], ctx).replace("{__response__}", text)
    code = run_script(command)
    return code is not None and code == ev["success_exit_code"]


def _parse_score(s):
    if s is None:
        return None
    try:
        v = float(s.replace(",", ""))
    except ValueError:
        return None
    return int(v) if v.is_integer() else v


def judge_eval(cfg, text, row, ev, stats):
    """Return (passed, extracted, judge_score, judge_meta)."""
    ctx = dict(row)
    ctx["__response__"] = text
    messages = []
    if ev["judge_system"] is not None:
        messages.append({"role": "system", "content": render(ev["judge_system"], ctx)})
    messages.append({"role": "user", "content": render(ev["judge_user"], ctx)})
    jcfg = dict(cfg)
    jcfg["model"] = ev["model"]
    jcfg["temperature"] = 0.0
    ok, content, meta = call_api(jcfg, messages, stats)
    if not ok:
        return False, None, None, meta
    extracted = extract(content, ev["extract"])
    score = _parse_score(extracted)
    passed = score is not None and score >= ev["threshold"]
    return passed, extracted, score, meta


def evaluate(text, row, ev):
    """Return (passed, extracted_answer)."""
    if ev["type"] == "script":
        return script_eval(text, row, ev), None
    extracted = extract(text, ev["extract"])
    if ev["type"] == "exact_match":
        expected = _as_str(row[ev["answer_field"]]).strip()
        if extracted is None:
            return False, None
        got = extracted.strip()
        passed = got == expected or (ev["extract"] == "last_number" and _numeq(got, expected))
        return passed, extracted
    if ev["type"] == "contains":
        expected = _as_str(row[ev["answer_field"]])
        return expected in text, extracted
    # regex
    target = extracted if extracted is not None else ""
    return ev["regex"].search(target) is not None, extracted


# --------------------------------------------------------------------------- client


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = 0
        self.first_start = None
        self.last_end = None

    def started(self, t):
        with self.lock:
            if self.first_start is None or t < self.first_start:
                self.first_start = t

    def pace(self, interval):
        """Space out request starts slightly (never slower than 2x rpm)."""
        with self.lock:
            now = time.monotonic()
            slot = max(now, getattr(self, "_next_slot", now))
            self._next_slot = slot + interval
        delay = slot - now
        if delay > 0:
            time.sleep(delay)

    def counted(self):
        with self.lock:
            self.calls += 1

    def ended(self, t):
        with self.lock:
            if self.last_end is None or t > self.last_end:
                self.last_end = t


class BudgetStop(Exception):
    """Raised when the cost budget is exhausted before a request is sent."""


class CostTracker:
    def __init__(self, budget=None, enabled=False):
        self.lock = threading.Lock()
        self.enabled = enabled
        self.budget = budget
        self.prompt = 0.0
        self.completion = 0.0

    @property
    def total(self):
        return self.prompt + self.completion

    def add(self, cost_cfg, pt, ct):
        if not cost_cfg:
            return
        with self.lock:
            self.prompt += pt / 1000.0 * cost_cfg["prompt_cost_per_1k"]
            self.completion += ct / 1000.0 * cost_cfg["completion_cost_per_1k"]

    def exceeded(self):
        if self.budget is None:
            return False
        with self.lock:
            return self.prompt + self.completion >= self.budget - 1e-12

    def summary(self):
        total = self.total
        out = {
            "total": round(total, 6),
            "prompt": round(self.prompt, 6),
            "completion": round(self.completion, 6),
        }
        if self.budget is not None:
            out["budget"] = self.budget
            out["budget_remaining"] = round(max(self.budget - total, 0.0), 6)
            out["budget_exceeded"] = total >= self.budget - 1e-12
        else:
            out["budget"] = None
            out["budget_remaining"] = None
            out["budget_exceeded"] = False
        return out


_TLS = threading.local()
WINDOW = 60.0


class Gate:
    """Global cap on in-flight requests shared by every task's limiter."""

    def __init__(self, max_concurrent):
        self.cond = threading.Condition()
        self.max_concurrent = max_concurrent
        self.inflight = 0


class Limiter:
    """Per-task RPM / TPM sliding windows plus a concurrency cap."""

    def __init__(self, rpm, tpm, gate, tracker):
        self.rpm = rpm
        self.tpm = tpm
        self.gate = gate  # shared concurrency state across tasks
        self.tracker = tracker
        self.cond = gate.cond
        self.req_times = deque()
        self.tok = deque()  # (time, tokens) of completed requests
        self.reserved = 0

    @property
    def max_concurrent(self):
        return self.gate.max_concurrent

    @property
    def inflight(self):
        return self.gate.inflight

    @inflight.setter
    def inflight(self, v):
        self.gate.inflight = v

    def _prune(self, now):
        while self.req_times and self.req_times[0] <= now - WINDOW:
            self.req_times.popleft()
        while self.tok and self.tok[0][0] <= now - WINDOW:
            self.tok.popleft()

    def _wait(self, timeout):
        self.cond.wait(timeout=max(0.001, min(timeout, 0.5)))

    def acquire_slot(self):
        with self.cond:
            while True:
                if self.tracker.exceeded():
                    raise BudgetStop()
                if not self.max_concurrent or self.inflight < self.max_concurrent:
                    self.inflight += 1
                    return
                self._wait(0.5)

    def release_slot(self):
        with self.cond:
            self.inflight -= 1
            self.cond.notify_all()

    def acquire(self, est, hold_slot):
        with self.cond:
            while True:
                if self.tracker.exceeded():
                    raise BudgetStop()
                now = time.monotonic()
                self._prune(now)
                wait = 0.5
                ok = True
                if hold_slot and self.max_concurrent and self.inflight >= self.max_concurrent:
                    ok = False
                if self.rpm and len(self.req_times) >= self.rpm:
                    ok = False
                    wait = min(wait, self.req_times[0] + WINDOW - now)
                if self.tpm:
                    used = self.reserved + sum(t for _, t in self.tok)
                    if used + est > self.tpm and (self.reserved or self.tok):
                        ok = False
                        if self.tok:
                            wait = min(wait, self.tok[0][0] + WINDOW - now)
                if ok:
                    break
                self._wait(wait)
            self.req_times.append(now)
            if self.tpm:
                self.reserved += est
            if hold_slot:
                self.inflight += 1

    def release(self, est, actual, hold_slot):
        with self.cond:
            if self.tpm:
                self.reserved -= est
                if actual:
                    self.tok.append((time.monotonic(), actual))
            if hold_slot:
                self.inflight -= 1
            self.cond.notify_all()


def estimate_tokens(payload):
    if "messages" in payload:
        text = " ".join(str(m.get("content") or "") for m in payload["messages"])
    else:
        text = str(payload.get("prompt") or "")
    words = len(text.split())
    return int(math.ceil(words / 0.75))


# ----------------------------------------------------------------- schema


def _type_ok(v, t):
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    if t == "integer":
        if isinstance(v, bool):
            return False
        return isinstance(v, int) or (isinstance(v, float) and v.is_integer())
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return True


def _json_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a) == set(b) and all(_json_eq(a[k], b[k]) for k in a)
    return a == b


def _at(path):
    return "" if not path else " at %s" % path


def validate_schema(v, s, path=""):
    """Return None when valid, else a human-readable error message."""
    if not isinstance(s, dict):
        return None
    t = s.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_type_ok(v, x) for x in types):
            return "Expected type %s%s, got %s" % (
                " or ".join(str(x) for x in types), _at(path), _json_type(v))
    if "enum" in s and isinstance(s["enum"], list):
        if not any(_json_eq(v, e) for e in s["enum"]):
            return "Value %s%s is not one of %s" % (
                json.dumps(v), _at(path), json.dumps(s["enum"]))
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if isinstance(s.get("minimum"), (int, float)) and v < s["minimum"]:
            return "Value %s%s is less than minimum %s" % (v, _at(path), s["minimum"])
        if isinstance(s.get("maximum"), (int, float)) and v > s["maximum"]:
            return "Value %s%s is greater than maximum %s" % (v, _at(path), s["maximum"])
    if isinstance(v, str):
        if isinstance(s.get("minLength"), int) and len(v) < s["minLength"]:
            return "String%s is shorter than minLength %d" % (_at(path), s["minLength"])
        if isinstance(s.get("maxLength"), int) and len(v) > s["maxLength"]:
            return "String%s is longer than maxLength %d" % (_at(path), s["maxLength"])
        pat = s.get("pattern")
        if isinstance(pat, str):
            try:
                if re.search(pat, v) is None:
                    return "String%s does not match pattern %s" % (_at(path), pat)
            except re.error:
                return "Invalid pattern %s" % pat
    if isinstance(v, dict):
        for key in s.get("required") or []:
            if key not in v:
                return "Missing required field: %s" % (path + "." + key if path else key)
        props = s.get("properties")
        if isinstance(props, dict):
            for key, sub in props.items():
                if key in v:
                    err = validate_schema(v[key], sub, path + "." + key if path else key)
                    if err:
                        return err
    if isinstance(v, list) and isinstance(s.get("items"), dict):
        for i, item in enumerate(v):
            err = validate_schema(item, s["items"], "%s[%d]" % (path, i))
            if err:
                return err
    return None


def _json_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def check_schema(text, schema):
    """Return (valid, parsed_value, error)."""
    try:
        value = json.loads(text)
    except (ValueError, TypeError) as e:
        return False, None, "Invalid JSON: %s" % e
    err = validate_schema(value, schema)
    if err:
        return False, None, err
    return True, value, None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ----------------------------------------------------------------- templates


def _tools_prompt(tools):
    lines = [
        "You have access to the following tools:",
    ]
    for t in tools:
        lines.append(json.dumps({
            "name": t["name"],
            "description": t["description"],
            "parameters": t["parameters"],
        }, ensure_ascii=False))
    lines.append(
        "To call a tool, respond with one or more blocks of the form:\n"
        "<tool_call>\n{\"name\": \"<tool name>\", \"arguments\": {<arguments>}}\n</tool_call>\n"
        "When you have the final answer, respond with plain text and no tool calls."
    )
    return "\n".join(lines)


def _tool_content(m):
    """Content of a tool-result message for text templates."""
    return m.get("content") or ""


def render_template(name, messages, tools=None):
    msgs = [dict(m) for m in messages]
    if tools:
        tp = _tools_prompt(tools)
        if msgs and msgs[0]["role"] == "system":
            msgs[0]["content"] = (msgs[0]["content"] or "") + "\n\n" + tp
        else:
            msgs.insert(0, {"role": "system", "content": tp})
    if name == "chatml":
        out = []
        for m in msgs:
            out.append("<|im_start|>%s\n%s<|im_end|>\n" % (m["role"], m.get("content") or ""))
        out.append("<|im_start|>assistant\n")
        return "".join(out)
    if name == "llama3":
        out = ["<|begin_of_text|>"]
        for m in msgs:
            role = "ipython" if m["role"] == "tool" else m["role"]
            out.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>"
                       % (role, m.get("content") or ""))
        out.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(out)
    if name == "zephyr":
        out = []
        for m in msgs:
            out.append("<|%s|>\n%s</s>\n" % (m["role"], m.get("content") or ""))
        out.append("<|assistant|>\n")
        return "".join(out)
    # mistral: system prompt is folded into the first user turn
    out = []
    pending_sys = None
    for m in msgs:
        role = m["role"]
        c = m.get("content") or ""
        if role == "system":
            pending_sys = c if pending_sys is None else pending_sys + "\n\n" + c
        elif role == "user":
            if pending_sys is not None:
                c = pending_sys + "\n\n" + c
                pending_sys = None
            out.append("[INST] %s [/INST]" % c)
        elif role == "assistant":
            out.append("%s</s>" % c)
        else:
            out.append("[TOOL_RESULTS] %s [/TOOL_RESULTS]" % c)
    if pending_sys is not None:
        out.append("[INST] %s [/INST]" % pending_sys)
    return "".join(out)


# ----------------------------------------------------------------- client


def _send(req, stats):
    t0 = time.monotonic()
    stats.started(t0)
    status = None
    payload = None
    try:
        with _OPENER.open(req, timeout=300) as resp:
            status = resp.status
            payload = resp.read()
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            e.read()
        except Exception:
            pass
    except Exception:
        status = None  # connection error: no HTTP response received
    t1 = time.monotonic()
    stats.ended(t1)
    return status, payload, t0, t1


def _post(cfg, path, payload_obj, stats):
    """POST with retries. Returns (ok, data, meta)."""
    url = cfg["api_url"].rstrip("/") + path
    body = json.dumps(payload_obj).encode("utf-8")
    meta = None
    attempt = 0  # HTTP-level (5xx) retries
    conn_failures = 0  # connection-level failures (no HTTP response received)
    while True:
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        limiter = cfg.get("_limiter")
        hold = getattr(_TLS, "slot", None) is not limiter
        est = estimate_tokens(payload_obj) + int(payload_obj.get("max_tokens") or 0)
        if limiter is not None:
            limiter.acquire(est, hold)
        if cfg.get("rpm"):
            stats.pace(min(30.0 / cfg["rpm"], 0.05))
        actual = 0
        try:
            status, payload, t0, t1 = _send(req, stats)
            if status is not None and 200 <= status < 300:
                try:
                    usage = json.loads(payload.decode("utf-8")).get("usage") or {}
                    upt = int(usage.get("prompt_tokens") or 0)
                    uct = int(usage.get("completion_tokens") or 0)
                    actual = upt + uct
                    tracker = cfg.get("_tracker")
                    if tracker is not None:
                        tracker.add(cfg.get("cost"), upt, uct)
                except Exception:
                    pass
        finally:
            if limiter is not None:
                limiter.release(est, actual, hold)

        if status is not None:
            stats.counted()
            counter = cfg.get("_counter")
            if counter is not None:
                counter.counted()
        latency = int(round((t1 - t0) * 1000))
        meta = {
            "model": cfg["model"],
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": latency,
            "finish_reason": None,
        }
        if status is not None and 200 <= status < 300:
            try:
                data = json.loads(payload.decode("utf-8"))
                choice = data["choices"][0]
                usage = data.get("usage") or {}
                meta["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
                meta["completion_tokens"] = int(usage.get("completion_tokens") or 0)
                meta["total_tokens"] = int(
                    usage.get("total_tokens") or meta["prompt_tokens"] + meta["completion_tokens"]
                )
                meta["finish_reason"] = choice.get("finish_reason")
                return True, choice, meta
            except Exception:
                return False, None, meta
        if status is None:
            # Connection refused/reset (e.g. server accept backlog full):
            # nothing reached the server, so retry without counting a call.
            if conn_failures >= MAX_CONN_RETRIES:
                return False, None, meta
            time.sleep(min(0.05 * (2 ** conn_failures), 1.0))
            conn_failures += 1
            continue
        attempt += 1  # number of 5xx (or other HTTP error) failures so far
        # "After the third failure, treat that row as failed": at most
        # MAX_RETRIES HTTP requests in total for a failing call.
        if status < 500 or attempt >= MAX_RETRIES:
            return False, None, meta
        time.sleep(min(0.1 * (2 ** (attempt - 1)), 1.0))


def _parse_args(raw):
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    return json.loads(raw)


def call_model(cfg, messages, stats, tools=None):
    """One logical model call. Returns (ok, content, tool_calls, meta).

    tool_calls is a list of {"id", "name", "args", "args_error", "raw"}.
    """
    if cfg.get("api_type") == "completions":
        prompt = render_template(cfg.get("chat_template") or "chatml", messages, tools)
        ok, choice, meta = _post(cfg, "/v1/completions", {
            "model": cfg["model"],
            "prompt": prompt,
            "temperature": cfg["temperature"],
            "max_tokens": cfg["max_tokens"],
        }, stats)
        if not ok:
            return False, None, [], meta
        text = choice.get("text")
        if not isinstance(text, str):
            text = "" if text is None else str(text)
        calls = []
        if tools:
            for i, block in enumerate(TOOL_CALL_RE.findall(text)):
                call = {"id": "call_%d" % i, "name": None, "args": {}, "args_error": None, "raw": None}
                try:
                    obj = json.loads(block)
                    call["name"] = obj.get("name")
                    call["args"] = _parse_args(obj.get("arguments", obj.get("parameters")))
                    if not isinstance(call["args"], dict):
                        raise ValueError("arguments must be an object")
                except Exception as e:
                    call["args_error"] = str(e)
                    call["args"] = block
                calls.append(call)
        return True, text, calls, meta
    body = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
    }
    if tools:
        body["tools"] = [
            {"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"],
            }}
            for t in tools
        ]
    ok, choice, meta = _post(cfg, "/v1/chat/completions", body, stats)
    if not ok:
        return False, None, [], meta
    try:
        msg = choice["message"]
        content = msg.get("content")
        raw_calls = msg.get("tool_calls") or [] if tools else []
    except Exception:
        return False, None, [], meta
    calls = []
    for i, tc in enumerate(raw_calls):
        fn = (tc or {}).get("function") or {}
        call = {"id": tc.get("id") or "call_%d" % i, "name": fn.get("name"),
                "args": {}, "args_error": None, "raw": tc}
        try:
            call["args"] = _parse_args(fn.get("arguments"))
        except Exception as e:
            call["args_error"] = str(e)
            call["args"] = fn.get("arguments")
        calls.append(call)
    return True, content, calls, meta


def call_api(cfg, messages, stats):
    """Perform one logical call with retries. Returns (ok, content, meta)."""
    ok, content, _calls, meta = call_model(cfg, messages, stats)
    if not ok:
        return False, None, meta
    return True, content or "", meta


# ----------------------------------------------------------------- tools


def run_tool(tool, args):
    h = tool["handler"]
    t = h["type"]
    if t == "echo":
        return json.dumps(args, ensure_ascii=False)
    if t == "static_map":
        required = tool["parameters"].get("required") or []
        key = required[0] if required else None
        default = h.get("default", "NOT_FOUND")
        if default is None:
            default = "NOT_FOUND"
        mapping = h.get("mapping") or {}
        if key is None or key not in args:
            return _as_str(default)
        v = args[key]
        k = v if isinstance(v, str) else _as_str(v)
        if k in mapping:
            return _as_str(mapping[k])
        return _as_str(default)
    # script
    try:
        cmd = shlex.split(h["command"])
    except ValueError as e:
        return "ERROR: %s" % e
    arg = args.get(h["arg_field"]) if isinstance(args, dict) else None
    if arg is None:
        return "ERROR: missing argument %r" % h["arg_field"]
    cmd.append(arg if isinstance(arg, str) else _as_str(arg))
    timeout = h.get("timeout", SCRIPT_TIMEOUT)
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
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return "ERROR: timeout after %s seconds" % timeout
    if proc.returncode != 0:
        msg = err.decode("utf-8", "replace").strip()
        return "ERROR: %s" % (msg or "exit code %d" % proc.returncode)
    return out.decode("utf-8", "replace")


def run_agentic(cfg, messages, stats):
    limiter = cfg.get("_limiter")
    if limiter is None:
        return _run_agentic(cfg, messages, stats)
    limiter.acquire_slot()
    prev = getattr(_TLS, "slot", None)
    _TLS.slot = limiter
    try:
        return _run_agentic(cfg, messages, stats)
    finally:
        _TLS.slot = prev
        limiter.release_slot()


def _run_agentic(cfg, messages, stats):
    """Run one agentic loop. Returns (output_text_or_None, info)."""
    tools = cfg["tools"]
    by_name = {t["name"]: t for t in tools}
    conv = list(messages)
    details = []
    records = []
    output = None
    finish = "max_iterations"
    t0 = time.monotonic()
    iterations = 0
    completions = cfg.get("api_type") == "completions"
    while iterations < cfg["max_iterations"]:
        ok, content, calls, meta = call_model(cfg, conv, stats, tools or None)
        iterations += 1
        details.append({
            "prompt_tokens": meta["prompt_tokens"],
            "completion_tokens": meta["completion_tokens"],
            "total_tokens": meta["total_tokens"],
            "latency_ms": meta["latency_ms"],
            "finish_reason": meta["finish_reason"],
        })
        if not ok:
            finish = "error"
            break
        if not calls:
            output = content or ""
            finish = "stop"
            break
        if completions:
            conv.append({"role": "assistant", "content": content or ""})
        else:
            conv.append({"role": "assistant", "content": content,
                         "tool_calls": [c["raw"] for c in calls]})
        for c in calls:
            tool = by_name.get(c["name"])
            if c["args_error"] is not None:
                result = "ERROR: invalid arguments: %s" % c["args_error"]
            elif tool is None:
                result = "ERROR: unknown tool %r" % c["name"]
            else:
                try:
                    result = run_tool(tool, c["args"])
                except Exception as e:  # never let a handler kill the run
                    result = "ERROR: %s" % e
            records.append({"iteration": iterations, "tool": c["name"],
                            "args": c["args"], "result": result})
            if completions:
                conv.append({"role": "tool", "content": json.dumps(
                    {"name": c["name"], "result": result}, ensure_ascii=False)})
            else:
                conv.append({"role": "tool", "tool_call_id": c["id"], "content": result})
    latency = int(round((time.monotonic() - t0) * 1000))
    pt = sum(d["prompt_tokens"] for d in details)
    ct = sum(d["completion_tokens"] for d in details)
    tt = sum(d["total_tokens"] for d in details)
    meta = {
        "model": cfg["model"],
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_tokens": tt,
        "latency_ms": latency,
        "finish_reason": finish,
        "iterations_detail": details,
    }
    return output, {"iterations": iterations, "tool_calls": records, "meta": meta,
                    "usage": (pt, ct)}



def _usage(metas):
    return (
        sum(m["prompt_tokens"] for m in metas),
        sum(m["completion_tokens"] for m in metas),
    )


def process_row_list(cfg, row, stats):
    """Multi-solution / ICL processing; returns list-format record."""
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    icl = cfg["icl"]
    ns = cfg["num_solutions"]
    scheme = cfg["scheme"]
    head = []
    if cfg["system"] is not None:
        head.append({"role": "system", "content": render(cfg["system"], row)})
    final_user = {"role": "user", "content": render(cfg["user"], row)}

    if scheme == "greedy":
        if icl is not None and ns > 1:
            max_att = min(ns, len(icl["setups"]))
        else:
            max_att = 1
    elif scheme in ("sample", "agentic"):
        max_att = ns
    else:
        max_att = cfg["max_attempts"]

    rng = random.Random()

    def pick(i):
        if icl is None:
            return None
        setups = icl["setups"]
        if scheme == "greedy" and ns > 1:
            return setups[i]
        st = icl["strategy"]
        if st == "fixed":
            return setups[0]
        if st == "round_robin":
            return setups[i % len(setups)]
        return rng.choice(setups)

    schema = cfg.get("output_schema")
    outputs = []
    metas = []
    usages = []
    judge_metas = []
    passed = 0
    attempts = 0
    for i in range(max_att):
        if scheme == "rejection" and passed >= ns:
            break
        setup = pick(i)
        messages = list(head)
        if setup is not None:
            messages.extend(setup["turns"])
        messages.append(final_user)
        attempts += 1
        if scheme == "agentic":
            content, info = run_agentic(cfg, messages, stats)
            ok = content is not None
            meta = info["meta"]
            usages.append(info["usage"])
        else:
            ok, content, meta = call_api(cfg, messages, stats)
            usages.append((meta["prompt_tokens"], meta["completion_tokens"]))
        sname = setup["name"] if setup is not None else None
        meta["icl_setup"] = sname
        meta["evaluation_passed"] = None
        metas.append(meta)
        if not ok:
            if ev is not None:
                meta["evaluation_passed"] = False
            continue
        value = content
        if schema is not None:
            sv, value, serr = check_schema(content, schema)
            meta["schema_valid"] = sv
            if not sv:
                meta["schema_error"] = serr
                meta["evaluation_passed"] = False
                continue
        if ev is None:
            outputs.append({of: value, "icl_setup": sname})
            passed += 1
            continue
        if ev["type"] == "llm_judge":
            p, _x, score, jmeta = judge_eval(cfg, content, row, ev, stats)
            meta["judge_meta"] = jmeta
            meta["judge_score"] = score
            judge_metas.append(jmeta)
        else:
            p, _x = evaluate(content, row, ev)
        p = bool(p)
        meta["evaluation_passed"] = p
        if p:
            passed += 1
        if scheme != "rejection" or p:
            outputs.append({of: value, "icl_setup": sname})
    rec = {
        "input": row,
        "output": outputs,
        "result": {"passed": passed, "failed": attempts - passed, "attempts": attempts},
        "meta": metas,
    }
    jp, jc = _usage(judge_metas)
    return rec, (sum(u[0] for u in usages) + jp, sum(u[1] for u in usages) + jc)


def process_row_agentic(cfg, row, stats):
    messages = []
    if cfg["system"] is not None:
        messages.append({"role": "system", "content": render(cfg["system"], row)})
    messages.append({"role": "user", "content": render(cfg["user"], row)})
    ev = cfg["evaluation"]
    content, info = run_agentic(cfg, messages, stats)
    passed = None
    extracted = None
    judge_score = None
    pt, ct = info["usage"]
    if content is None and info["meta"]["finish_reason"] == "max_iterations":
        # Hitting the iteration limit yields no output: the row fails even
        # when no evaluation is configured.
        passed = False
    if ev is not None:
        passed = False
        if content is not None:
            if ev["type"] == "llm_judge":
                passed, extracted, judge_score, jmeta = judge_eval(cfg, content, row, ev, stats)
                info["meta"]["judge_meta"] = jmeta
                pt += jmeta["prompt_tokens"]
                ct += jmeta["completion_tokens"]
            else:
                passed, extracted = evaluate(content, row, ev)
            passed = bool(passed)
    result = {
        "passed": passed,
        "extracted_answer": extracted,
        "attempts": 1,
        "iterations": info["iterations"],
        "tool_calls": info["tool_calls"],
    }
    if ev is not None and ev["type"] == "llm_judge":
        result["judge_score"] = judge_score
    rec = {
        "input": row,
        "output": {cfg["output_field"]: content} if content is not None else None,
        "result": result,
        "meta": info["meta"],
    }
    return rec, (pt, ct)


def process_row(cfg, row, stats):
    if cfg.get("list_mode"):
        return process_row_list(cfg, row, stats)
    if cfg["scheme"] == "agentic":
        return process_row_agentic(cfg, row, stats)
    messages = []
    if cfg["system"] is not None:
        messages.append({"role": "system", "content": render(cfg["system"], row)})
    messages.append({"role": "user", "content": render(cfg["user"], row)})
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    metas = []
    attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
    output = None
    passed = None if ev is None else False
    extracted = None
    judge_score = None
    judge_metas = []
    used = 0
    schema = cfg.get("output_schema")
    schema_valid = None
    schema_error = None
    if schema is not None and ev is None:
        passed = False
    for _ in range(attempts):
        used += 1
        ok, content, meta = call_api(cfg, messages, stats)
        metas.append(meta)
        if not ok:
            continue
        value = content
        if schema is not None:
            schema_valid, value, schema_error = check_schema(content, schema)
            if not schema_valid:
                if cfg["scheme"] == "rejection":
                    continue
                output = None
                passed = False
                break
        if ev is None:
            output = {of: value}
            passed = True if schema is not None else None
            break
        if ev["type"] == "llm_judge":
            p, x, score, jmeta = judge_eval(cfg, content, row, ev, stats)
            meta["judge_meta"] = jmeta
            judge_metas.append(jmeta)
            judge_score = score
        else:
            p, x = evaluate(content, row, ev)
        if cfg["scheme"] != "rejection" or p:
            output = {of: value}
            passed = p
            extracted = x
            break
    if output is None and ev is None and schema is None:
        passed = None
    rec = {
        "input": row,
        "output": output,
        "result": {"passed": passed, "extracted_answer": extracted, "attempts": used},
        "meta": metas[0] if len(metas) == 1 else metas,
    }
    if ev is not None and ev["type"] == "llm_judge":
        rec["result"]["judge_score"] = judge_score
    if schema is not None:
        rec["result"]["schema_valid"] = bool(schema_valid)
        if not schema_valid:
            rec["result"]["schema_error"] = schema_error or "No valid response received"
    all_metas = metas + judge_metas
    usage = (
        sum(m["prompt_tokens"] for m in all_metas),
        sum(m["completion_tokens"] for m in all_metas),
    )
    return rec, usage


# --------------------------------------------------------------------------- main


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("error: %s\n" % message)
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py")
    sub = p.add_subparsers(dest="command")
    sub.required = True
    r = sub.add_parser("run", help="run a task")
    r.error = p.error
    r.add_argument("--config", required=True)
    r.add_argument("--input", action="append")
    r.add_argument("--input-dir", dest="input_dir")
    r.add_argument("--output", required=True)
    r.add_argument("--task", action="append")
    r.add_argument("--eval-model", dest="eval_model")
    r.add_argument("--api-url", dest="api_url")
    r.add_argument("--model")
    r.add_argument("--rpm", type=int)
    r.add_argument("--tpm", type=int)
    r.add_argument("--max-concurrent", dest="max_concurrent", type=int)
    r.add_argument("--budget", type=float)
    r.add_argument("--resume", action="store_true")
    r.add_argument("--dry-run", dest="dry_run", action="store_true")
    r.add_argument("--progress", action="store_true")
    r.add_argument("--max-tokens", dest="max_tokens", type=int)
    r.add_argument("--scheme", choices=SCHEMES)
    r.add_argument("--temperature", type=float)
    r.add_argument("--n", type=int)
    r.add_argument("--num-solutions", dest="num_solutions", type=int)
    r.add_argument("--icl-strategy", dest="icl_strategy", choices=ICL_STRATEGIES)
    r.add_argument("--icl-k", dest="icl_k", type=int)
    r.add_argument("--api-type", dest="api_type", choices=API_TYPES)
    r.add_argument("--chat-template", dest="chat_template", choices=TEMPLATES)
    return p


class Counter:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = 0

    def counted(self):
        with self.lock:
            self.calls += 1


def _select(raw_tasks, selected):
    if not selected:
        return list(raw_tasks)
    names = []
    for name in selected:
        if name not in raw_tasks:
            raise ConfigError("unknown task %r (available: %s)" % (name, ", ".join(raw_tasks)))
        if name not in names:
            names.append(name)
    # keep config order
    return [n for n in raw_tasks if n in names]


def _resolve_inputs(multi, names, args):
    """Return {name: path}."""
    if not multi:
        name = names[0]
        if args.input_dir:
            if args.input:
                raise ConfigError("--input and --input-dir cannot be combined")
            return {name: os.path.join(args.input_dir, "%s.jsonl" % name)}
        if not args.input or len(args.input) != 1:
            raise ConfigError("exactly one --input is required for a single-task config")
        value = args.input[0]
        if not os.path.exists(value) and value.startswith(name + "="):
            value = value[len(name) + 1:]
        return {name: value}
    if args.input and args.input_dir:
        raise ConfigError("--input <task=path> and --input-dir cannot be combined")
    if not args.input and not args.input_dir:
        raise ConfigError("multi-task configs require --input <task=path> or --input-dir")
    paths = {}
    if args.input_dir:
        if not os.path.isdir(args.input_dir):
            raise ConfigError("input directory %s does not exist" % args.input_dir)
        for name in names:
            paths[name] = os.path.join(args.input_dir, "%s.jsonl" % name)
    else:
        mapping = {}
        for item in args.input:
            if "=" not in item:
                raise ConfigError("--input for multi-task configs must be <task>=<path>, got %r" % item)
            tname, _, path = item.partition("=")
            mapping[tname.strip()] = path
        for name in names:
            if name not in mapping:
                raise ConfigError("no --input given for task %r" % name)
            paths[name] = mapping[name]
    for name, path in paths.items():
        if not os.path.isfile(path):
            raise ConfigError("input file for task %r not found: %s" % (name, path))
    return paths


def _row_passed(rec):
    r = rec["result"]["passed"]
    out = rec["output"]
    if isinstance(out, list):
        return isinstance(r, int) and not isinstance(r, bool) and r > 0
    return r is True or (r is None and out is not None)


def _resume_prefix(path, cfg):
    """Return the raw lines of leading complete rows in an existing output."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    kept = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            res = rec["result"]
        except Exception:
            break
        p = res.get("passed") if isinstance(res, dict) else None
        if isinstance(rec.get("output"), list) or (isinstance(p, int) and not isinstance(p, bool)):
            if not isinstance(p, int) or isinstance(p, bool) or p < cfg["num_solutions"]:
                if cfg["scheme"] in ("rejection",) or cfg["num_solutions"] > 1:
                    break
        elif cfg["scheme"] == "rejection" and p is False:
            break
        kept.append(line)
    return kept


def _prompt_words(cfg, row):
    words = 0
    if cfg["system"] is not None:
        words += len(render(cfg["system"], row).split())
    words += len(render(cfg["user"], row).split())
    return words


def dry_run(names, cfgs, rows_by):
    tasks = {}
    total_inputs = 0
    total_tokens = 0
    total_cost = 0.0
    minutes = 0.0
    for name in names:
        cfg = cfgs[name]
        rows = rows_by[name]
        n = len(rows)
        avg_words = (sum(_prompt_words(cfg, r) for r in rows) / n) if n else 0.0
        pt = int(round(avg_words * 1.33 * n))
        ct = cfg["max_tokens"] * n
        cost = cfg.get("cost") or {"prompt_cost_per_1k": 0.0, "completion_cost_per_1k": 0.0}
        est_cost = pt / 1000.0 * cost["prompt_cost_per_1k"] + ct / 1000.0 * cost["completion_cost_per_1k"]
        tasks[name] = {
            "inputs": n,
            "est_prompt_tokens": pt,
            "est_completion_tokens": ct,
            "est_total_tokens": pt + ct,
            "est_cost": round(est_cost, 4),
        }
        avg_attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
        minutes += n * avg_attempts / float(cfg["rpm"] or 60)
        total_inputs += n
        total_tokens += pt + ct
        total_cost += est_cost
    return {
        "tasks": tasks,
        "total_inputs": total_inputs,
        "est_total_tokens": total_tokens,
        "est_total_cost": round(total_cost, 4),
        "est_time_minutes": round(minutes, 4),
    }


class Progress:
    def __init__(self, total, show_eval, tracker, stats):
        self.total = total
        self.show_eval = show_eval
        self.tracker = tracker
        self.stats = stats
        self.lock = threading.Lock()
        self.done = 0
        self.passed = 0
        self.t0 = time.monotonic()
        self.last_print = self.t0
        self.last_bucket = 0
        self.stop_evt = threading.Event()
        self.thread = threading.Thread(target=self._tick, daemon=True)

    def start(self):
        self.thread.start()

    def _tick(self):
        while not self.stop_evt.wait(0.25):
            with self.lock:
                if time.monotonic() - self.last_print >= 5.0 and self.done < self.total:
                    self._emit()

    def row_done(self, passed):
        with self.lock:
            self.done += 1
            if passed:
                self.passed += 1
            bucket = (self.done * 10) // self.total if self.total else 10
            if bucket > self.last_bucket or self.done == self.total:
                self.last_bucket = bucket
                self._emit()

    def _emit(self):
        now = time.monotonic()
        self.last_print = now
        elapsed = max(now - self.t0, 1e-9)
        pct = int(self.done * 100 / self.total) if self.total else 100
        parts = ["[%d/%d] %d%% complete" % (self.done, self.total, pct)]
        if self.show_eval:
            parts.append("%d passed, %d failed" % (self.passed, self.done - self.passed))
        parts.append("%.1f rpm" % (self.stats.calls / elapsed * 60))
        if self.tracker.enabled:
            parts.append("$%.2f spent" % self.tracker.total)
        if self.done:
            eta = (self.total - self.done) * elapsed / self.done
        else:
            eta = 0.0
        parts.append("ETA: %ds" % int(round(eta)))
        sys.stderr.write(" | ".join(parts) + "\n")
        sys.stderr.flush()

    def stop(self):
        self.stop_evt.set()


def run(args):
    multi, raw_tasks = load_config(args.config, args)
    args.config_dir = os.path.dirname(os.path.abspath(args.config))
    names = _select(raw_tasks, args.task)
    cfgs = {}
    for name in names:
        try:
            cfg = build_task(raw_tasks[name], args)
        except ConfigError as e:
            raise ConfigError("task %r: %s" % (name, e) if multi else str(e))
        cfg["name"] = name
        cfg["_counter"] = Counter()
        cfgs[name] = cfg
    paths = _resolve_inputs(multi, names, args)
    rows_by = {name: load_input(paths[name], cfgs[name]) for name in names}

    if args.dry_run:
        print(json.dumps(dry_run(names, cfgs, rows_by)))
        return 0

    out_files = {}
    if multi:
        if os.path.exists(args.output) and not os.path.isdir(args.output):
            raise ConfigError("--output must be a directory for multi-task configs: %s" % args.output)
        try:
            os.makedirs(args.output, exist_ok=True)
        except OSError as e:
            raise ConfigError("cannot create output directory %s: %s" % (args.output, e))
        for name in names:
            out_files[name] = os.path.join(args.output, "%s.jsonl" % name)
    else:
        out_files[names[0]] = args.output

    resumed = {}
    kept = {}
    for name in names:
        if args.resume and os.path.isfile(out_files[name]):
            kept[name] = _resume_prefix(out_files[name], cfgs[name])
        else:
            kept[name] = []
        resumed[name] = min(len(kept[name]), len(rows_by[name]))
        kept[name] = kept[name][:resumed[name]]
        rows_by[name] = rows_by[name][resumed[name]:]

    handles = {}
    try:
        for name in names:
            h = open(out_files[name], "w", encoding="utf-8")
            handles[name] = h
            for line in kept[name]:
                h.write(line + "\n")
            h.flush()
    except OSError as e:
        for h in handles.values():
            h.close()
        raise ConfigError("cannot open output file: %s" % e)

    budgets = [c["cost"]["budget"] for c in cfgs.values()
               if c.get("cost") and c["cost"].get("budget") is not None]
    tracker = CostTracker(
        budget=min(budgets) if budgets else None,
        enabled=any(c.get("cost") for c in cfgs.values()),
    )
    caps = [c["max_concurrent"] for c in cfgs.values() if c["max_concurrent"]]
    gate = Gate(min(caps) if caps else None)
    for name in names:
        cfg = cfgs[name]
        cfg["_tracker"] = tracker
        cfg["_limiter"] = Limiter(cfg["rpm"], cfg["tpm"], gate, tracker)

    stats = Stats()
    total_rows = sum(len(r) for r in rows_by.values())
    progress = None
    if args.progress and total_rows:
        show_eval = any(c["evaluation"] is not None or c.get("output_schema") is not None
                        for c in cfgs.values())
        progress = Progress(total_rows, show_eval, tracker, stats)
        progress.start()

    def task_runner(cfg, row):
        rec_usage = process_row(cfg, row, stats)
        if progress is not None:
            progress.row_done(_row_passed(rec_usage[0]))
        return rec_usage

    pools = {}
    futures = {}
    try:
        for name in names:
            cfg = cfgs[name]
            n = len(rows_by[name])
            if gate.max_concurrent:
                workers = gate.max_concurrent
            else:
                workers = max(8, min(256, (cfg["rpm"] or 600) // 2))
            workers = max(1, min(workers, n)) if n else 1
            pools[name] = ThreadPoolExecutor(max_workers=workers)
        maxlen = max([len(r) for r in rows_by.values()] + [0])
        for i in range(maxlen):
            for name in names:
                rows = rows_by[name]
                if i < len(rows):
                    futures[(name, i)] = pools[name].submit(task_runner, cfgs[name], rows[i])
        results = {}
        for name in names:
            res = []
            stopped = False
            for i in range(len(rows_by[name])):
                try:
                    r = futures[(name, i)].result()
                except BudgetStop:
                    stopped = True
                    continue
                if not stopped:
                    res.append(r)
            results[name] = res
    finally:
        for p in pools.values():
            p.shutdown(wait=True)
        if progress is not None:
            progress.stop()

    passed = 0
    pt = ct = 0
    total_done = 0
    per_task = {}
    for name in names:
        tp = 0
        sols = 0
        with handles[name] as out_f:
            for rec, (p, c) in results[name]:
                out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                pt += p
                ct += c
                out = rec["output"]
                if isinstance(out, list):
                    sols += len(out)
                elif out is not None:
                    sols += 1
                if _row_passed(rec):
                    tp += 1
        n = len(results[name])
        total_done += n
        passed += tp
        per_task[name] = {
            "total": n,
            "passed": tp,
            "failed": n - tp,
            "total_solutions": sols,
            "avg_solutions_per_input": round(sols / n, 2) if n else 0.0,
            "total_api_calls": cfgs[name]["_counter"].calls,
        }
        if args.resume:
            per_task[name]["resumed_from"] = resumed[name]

    if stats.first_start is not None and stats.last_end is not None:
        elapsed_raw = max(stats.last_end - stats.first_start, 0.0)
    else:
        elapsed_raw = 0.0
    elapsed = round(elapsed_raw, 1)
    throughput = round(stats.calls / elapsed * 60, 1) if elapsed > 0 else 0.0
    summary = {
        "total": total_done,
        "passed": passed,
        "failed": total_done - passed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": stats.calls,
        "elapsed_seconds": elapsed,
        "throughput_rpm": throughput,
    }
    if args.resume:
        summary["resumed_from"] = sum(resumed.values())
    if tracker.enabled:
        summary["cost"] = tracker.summary()
    if multi:
        summary["tasks"] = per_task
    print(json.dumps(summary))
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except ConfigError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
