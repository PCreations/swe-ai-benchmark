#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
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
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

SCHEMES = ("greedy", "sample", "rejection", "agentic")
API_TYPES = ("chat", "completions")
CHAT_TEMPLATES = ("chatml", "llama3", "mistral", "zephyr")
HANDLER_TYPES = ("echo", "static_map", "script")
EVAL_TYPES = ("exact_match", "contains", "regex", "llm_judge", "script")
EXTRACTS = ("last_number", "last_line", "full", "letter", "first_number")
SCRIPT_TIMEOUT = 10
MAX_REQUEST_TRIES = 3
REQUEST_TIMEOUT = 600


class ConfigError(Exception):
    pass


class InputError(Exception):
    pass


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _deep_merge(base, over):
    if not isinstance(base, dict) or not isinstance(over, dict):
        return over
    out = dict(base)
    for k, v in over.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_yaml(path):
    if yaml is None:
        raise ConfigError("PyYAML is not installed")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config %s: %s" % (path, e))


def load_configs(path, args):
    """Return (multi, [task_cfg, ...]) in config order."""
    raw = _read_yaml(path)
    args._config_dir = os.path.dirname(os.path.abspath(path))
    if not isinstance(raw, dict):
        raise ConfigError("config must be a mapping with a top-level 'task' or 'tasks' key")
    if "task" in raw:
        task = raw["task"]
        if not isinstance(task, dict):
            raise ConfigError("'task' must be a mapping")
        name = task.get("name")
        if name is not None and not isinstance(name, str):
            name = str(name)
        cfg = build_task_config(task, args, "task")
        cfg["name"] = name if name else "task"
        return False, [cfg]
    if "tasks" not in raw:
        raise ConfigError("config must contain a top-level 'task' or 'tasks' mapping")
    tasks = raw["tasks"]
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("'tasks' must be a non-empty mapping of task name to task settings")
    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError("'defaults' must be a mapping")
    selected = getattr(args, "task", None)
    if selected:
        for s in selected:
            if s not in tasks:
                raise ConfigError("unknown task '%s' (available: %s)" % (s, ", ".join(str(k) for k in tasks)))
    cfgs = []
    for name, tdef in tasks.items():
        name = str(name)
        if selected and name not in selected:
            continue
        if tdef is None:
            tdef = {}
        if not isinstance(tdef, dict):
            raise ConfigError("tasks.%s must be a mapping" % name)
        merged = _deep_merge(defaults, tdef)
        cfg = build_task_config(merged, args, "tasks.%s" % name)
        cfg["name"] = name
        cfgs.append(cfg)
    return True, cfgs


def _check_prompt(p, where):
    if not isinstance(p, dict):
        raise ConfigError("%s is required and must be a mapping with 'user' (and optional 'system')" % where)
    user = p.get("user")
    if not isinstance(user, str):
        raise ConfigError("%s.user is required and must be a string" % where)
    system = p.get("system")
    if system is not None and not isinstance(system, str):
        raise ConfigError("%s.system must be a string" % where)
    return system, user


def build_task_config(task, args, px):
    cfg = {}

    # Connection settings
    api_url = args.api_url if args.api_url is not None else task.get("api_url")
    if not isinstance(api_url, str) or not api_url.strip():
        raise ConfigError("%s.api_url is required and must be a non-empty string" % px)
    cfg["api_url"] = api_url.strip().rstrip("/")

    model = args.model if args.model is not None else task.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ConfigError("%s.model is required and must be a non-empty string" % px)
    cfg["model"] = model

    rpm = args.rpm if args.rpm is not None else task.get("rpm", 60)
    if not _is_number(rpm) or rpm <= 0:
        raise ConfigError("%s.rpm must be a positive number (got %r)" % (px, rpm))
    cfg["rpm"] = float(rpm)

    # Prompt
    cfg["system"], cfg["user"] = _check_prompt(task.get("prompt"), px + ".prompt")

    # Generation
    gen = task.get("generation", {})
    if gen is None:
        gen = {}
    if not isinstance(gen, dict):
        raise ConfigError("%s.generation must be a mapping" % px)
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError("%s.generation.scheme must be one of %s (got %r)" % (px, ", ".join(SCHEMES), scheme))
    cfg["scheme"] = scheme

    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    if not _is_int(max_tokens) or max_tokens <= 0:
        raise ConfigError("%s.generation.max_tokens must be a positive integer (got %r)" % (px, max_tokens))
    cfg["max_tokens"] = max_tokens

    temperature = args.temperature if args.temperature is not None else gen.get("temperature")
    if temperature is not None and not _is_number(temperature):
        raise ConfigError("%s.generation.temperature must be a number (got %r)" % (px, temperature))
    if scheme == "greedy":
        temperature = 0.0
    elif scheme == "agentic":
        if temperature is None:
            temperature = 0.0
        if temperature < 0:
            raise ConfigError("temperature must be >= 0 for scheme 'agentic' (got %r)" % (temperature,))
    else:
        if temperature is None:
            temperature = 1.0
        if temperature <= 0:
            raise ConfigError("temperature must be > 0 for scheme '%s' (got %r)" % (scheme, temperature))
    cfg["temperature"] = float(temperature)

    n = args.n if args.n is not None else gen.get("n", 1)
    if scheme == "rejection":
        if not _is_int(n) or n < 1:
            raise ConfigError("%s.generation.n must be a positive integer for rejection (got %r)" % (px, n))
    else:
        n = 1
    cfg["n"] = n

    # Evaluation
    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection":
            raise ConfigError("%s.evaluation is required for scheme 'rejection'" % px)
        cfg["evaluation"] = None
    else:
        cfg["evaluation"] = _build_eval(ev, args, px + ".evaluation", model)

    out_field = task.get("output_field", "output")
    if not isinstance(out_field, str) or not out_field:
        raise ConfigError("%s.output_field must be a non-empty string" % px)
    cfg["output_field"] = out_field

    # Multiple solutions / ICL
    ns = getattr(args, "num_solutions", None)
    if ns is None:
        ns = task.get("num_solutions", 1)
    if not _is_int(ns) or ns < 1:
        raise ConfigError("%s.num_solutions must be a positive integer (got %r)" % (px, ns))
    cfg["num_solutions"] = ns
    cfg["icl"] = _build_icl(task.get("icl"), args, px + ".icl", cfg["user"])

    max_attempts = gen.get("max_attempts")
    if max_attempts is not None and (not _is_int(max_attempts) or max_attempts < 1):
        raise ConfigError("%s.generation.max_attempts must be a positive integer (got %r)" % (px, max_attempts))
    if max_attempts is None:
        max_attempts = 3 * ns
    cfg["max_attempts"] = max_attempts
    cfg["list_format"] = cfg["icl"] is not None or ns > 1

    # API type / chat template
    api_type = getattr(args, "api_type", None)
    if api_type is None:
        api_type = task.get("api_type", "chat")
    if api_type not in API_TYPES:
        raise ConfigError("%s.api_type must be one of %s (got %r)" % (px, ", ".join(API_TYPES), api_type))
    cfg["api_type"] = api_type
    tpl = getattr(args, "chat_template", None)
    if tpl is None:
        tpl = task.get("chat_template")
    if tpl is None:
        tpl = "chatml"
    if tpl not in CHAT_TEMPLATES:
        raise ConfigError("%s.chat_template must be one of %s (got %r)" % (px, ", ".join(CHAT_TEMPLATES), tpl))
    cfg["chat_template"] = tpl

    # Agentic settings
    mi = gen.get("max_iterations", 10)
    if not _is_int(mi) or mi < 1:
        raise ConfigError("%s.generation.max_iterations must be a positive integer (got %r)" % (px, mi))
    cfg["max_iterations"] = mi
    tools = task.get("tools")
    if tools is None:
        tools = []
    cfg["tools"] = _build_tools(tools, px + ".tools", getattr(args, "_config_dir", None) or ".")
    return cfg


def _build_tools(tools, px, base_dir):
    if not isinstance(tools, list):
        raise ConfigError("%s must be a list" % px)
    out = []
    seen = set()
    for i, t in enumerate(tools):
        w = "%s[%d]" % (px, i)
        if not isinstance(t, dict):
            raise ConfigError("%s must be a mapping" % w)
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("%s.name is required and must be a non-empty string" % w)
        if name in seen:
            raise ConfigError("%s: duplicate tool name '%s'" % (w, name))
        seen.add(name)
        desc = t.get("description", "")
        if desc is None:
            desc = ""
        if not isinstance(desc, str):
            raise ConfigError("%s.description must be a string" % w)
        params = t.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise ConfigError("%s.parameters must be a mapping" % w)
        h = t.get("handler")
        if not isinstance(h, dict):
            raise ConfigError("%s.handler is required and must be a mapping" % w)
        ht = h.get("type")
        if ht not in HANDLER_TYPES:
            raise ConfigError("%s.handler.type must be one of %s (got %r)" % (w, ", ".join(HANDLER_TYPES), ht))
        handler = {"type": ht}
        if ht == "static_map":
            mapping = h.get("mapping", {})
            if mapping is None:
                mapping = {}
            if not isinstance(mapping, dict):
                raise ConfigError("%s.handler.mapping must be a mapping" % w)
            handler["mapping"] = {str(k): v for k, v in mapping.items()}
            handler["default"] = h.get("default", "NOT_FOUND")
            req = params.get("required")
            key = None
            if isinstance(req, list) and req:
                key = req[0]
            elif isinstance(params.get("properties"), dict) and params["properties"]:
                key = next(iter(params["properties"]))
            handler["key"] = key
        elif ht == "script":
            cmd = h.get("command")
            if isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd):
                argv = list(cmd)
            elif isinstance(cmd, str) and cmd.strip():
                argv = shlex.split(cmd)
            else:
                raise ConfigError("%s.handler.command is required for handler type 'script'" % w)
            af = h.get("arg_field")
            if af is None:
                req = params.get("required")
                if isinstance(req, list) and req:
                    af = req[0]
            if not isinstance(af, str) or not af:
                raise ConfigError("%s.handler.arg_field is required for handler type 'script'" % w)
            to = h.get("timeout", SCRIPT_TIMEOUT)
            if not _is_number(to) or to <= 0:
                raise ConfigError("%s.handler.timeout must be a positive number (got %r)" % (w, to))
            handler.update({"argv": argv, "arg_field": af, "timeout": float(to)})
        out.append({"name": name, "description": desc, "parameters": params, "handler": handler})
    return out


ICL_STRATEGIES = ("fixed", "random", "round_robin")


def _load_icl_file(path, where):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        raise ConfigError("%s: ICL file not found: %s" % (where, path))
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("%s: cannot read ICL file %s: %s" % (where, path, e))
    examples = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise ConfigError("%s: %s line %d: invalid JSON: %s" % (where, path, lineno, e))
        examples.append(_check_example(obj, "%s: %s line %d" % (where, path, lineno)))
    return examples


def _check_example(obj, where):
    if not isinstance(obj, dict):
        raise ConfigError("%s: example must be an object with 'input' and 'output'" % where)
    if "input" not in obj or "output" not in obj:
        raise ConfigError("%s: example must have 'input' and 'output' keys" % where)
    if not isinstance(obj["input"], dict):
        raise ConfigError("%s: example 'input' must be an object" % where)
    if not isinstance(obj["output"], str):
        raise ConfigError("%s: example 'output' must be a string" % where)
    return {"input": obj["input"], "output": obj["output"]}


def _build_icl(icl, args, px, user_tpl):
    if icl is None:
        return None
    if not isinstance(icl, dict):
        raise ConfigError("%s must be a mapping" % px)
    setups_raw = icl.get("setups")
    if not isinstance(setups_raw, list) or not setups_raw:
        raise ConfigError("%s.setups must be a non-empty list" % px)
    k = getattr(args, "icl_k", None)
    if k is None:
        k = icl.get("k")
    if k is not None and (not _is_int(k) or k < 1):
        raise ConfigError("%s.k must be a positive integer (got %r)" % (px, k))
    strategy = getattr(args, "icl_strategy", None)
    if strategy is None:
        strategy = icl.get("strategy", "fixed")
    if strategy not in ICL_STRATEGIES:
        raise ConfigError("%s.strategy must be one of %s (got %r)" % (px, ", ".join(ICL_STRATEGIES), strategy))
    base_dir = getattr(args, "_config_dir", None) or "."
    fields = [f for f in template_fields(user_tpl) if f != RESPONSE_KEY]
    setups = []
    for i, s in enumerate(setups_raw):
        w = "%s.setups[%d]" % (px, i)
        if not isinstance(s, dict):
            raise ConfigError("%s must be a mapping" % w)
        name = s.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("%s.name is required and must be a non-empty string" % w)
        has_ex, has_file = "examples" in s, "file" in s
        if has_ex == has_file:
            raise ConfigError("%s must define exactly one of 'examples' or 'file'" % w)
        if has_ex:
            exs = s["examples"]
            if not isinstance(exs, list):
                raise ConfigError("%s.examples must be a list" % w)
            examples = [_check_example(e, "%s.examples[%d]" % (w, j)) for j, e in enumerate(exs)]
        else:
            fp = s["file"]
            if not isinstance(fp, str) or not fp:
                raise ConfigError("%s.file must be a non-empty string" % w)
            if not os.path.isabs(fp):
                fp = os.path.join(base_dir, fp)
            examples = _load_icl_file(fp, w)
        if k is not None:
            examples = examples[:k]
        msgs = []
        for j, e in enumerate(examples):
            for fld in fields:
                if fld not in e["input"]:
                    raise ConfigError("%s example %d: missing field '%s' referenced by prompt.user" % (w, j, fld))
            msgs.append({"role": "user", "content": render(user_tpl, e["input"])})
            msgs.append({"role": "assistant", "content": e["output"]})
        setups.append({"name": name, "messages": msgs})
    return {"setups": setups, "strategy": strategy, "k": k}


def _build_eval(ev, args, px, task_model):
    if not isinstance(ev, dict):
        raise ConfigError("%s must be a mapping" % px)
    etype = ev.get("type")
    if etype not in EVAL_TYPES:
        raise ConfigError("%s.type must be one of %s (got %r)" % (px, ", ".join(EVAL_TYPES), etype))
    default_extract = "first_number" if etype == "llm_judge" else "full"
    extract = ev.get("extract", default_extract)
    if extract not in EXTRACTS:
        raise ConfigError("%s.extract must be one of %s (got %r)" % (px, ", ".join(EXTRACTS), extract))
    evc = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
    if etype in ("exact_match", "contains"):
        af = ev.get("answer_field")
        if not isinstance(af, str) or not af:
            raise ConfigError("%s.answer_field is required for evaluation type '%s'" % (px, etype))
        evc["answer_field"] = af
    elif etype == "regex":
        pat = ev.get("pattern")
        if not isinstance(pat, str) or not pat:
            raise ConfigError("%s.pattern is required for evaluation type 'regex'" % px)
        try:
            evc["pattern"] = re.compile(pat)
        except re.error as e:
            raise ConfigError("%s.pattern is not a valid regex: %s" % (px, e))
    elif etype == "script":
        tpl = ev.get("command_template")
        if not isinstance(tpl, str) or not tpl.strip():
            raise ConfigError("%s.command_template is required for evaluation type 'script'" % px)
        code = ev.get("success_exit_code", 0)
        if not _is_int(code):
            raise ConfigError("%s.success_exit_code must be an integer (got %r)" % (px, code))
        evc["command_template"] = tpl
        evc["success_exit_code"] = code
    else:  # llm_judge
        evc["judge_system"], evc["judge_user"] = _check_prompt(ev.get("judge_prompt"), px + ".judge_prompt")
        thr = ev.get("threshold")
        if not _is_number(thr):
            raise ConfigError("%s.threshold is required and must be a number (got %r)" % (px, thr))
        evc["threshold"] = thr
        jm = getattr(args, "eval_model", None)
        if jm is None:
            jm = ev.get("model")
            if jm is None:
                jm = task_model
        if not isinstance(jm, str) or not jm.strip():
            raise ConfigError("%s.model must be a non-empty string" % px)
        evc["model"] = jm
    return evc


# ---------------------------------------------------------------------------
# Templates and input
# ---------------------------------------------------------------------------

RESPONSE_KEY = "__response__"
_PLACEHOLDER = re.compile(r"\{\{|\}\}|\{([^{}]*)\}")


def template_fields(template):
    if template is None:
        return []
    return [m.group(1) for m in _PLACEHOLDER.finditer(template) if m.group(1) is not None]


def _stringify(v):
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def render(template, row):
    def sub(m):
        tok = m.group(0)
        if tok == "{{":
            return "{"
        if tok == "}}":
            return "}"
        return _stringify(row[m.group(1)])
    return _PLACEHOLDER.sub(sub, template)


def load_input(path, cfg):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        raise InputError("input file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as e:
        raise InputError("cannot read input file %s: %s" % (path, e))

    fields = []
    ev = cfg["evaluation"]
    templates = [cfg["system"], cfg["user"]]
    if ev is not None and ev["type"] == "llm_judge":
        templates += [ev["judge_system"], ev["judge_user"]]
    if ev is not None and ev["type"] == "script":
        templates.append(ev["command_template"])
    for t in templates:
        for fld in template_fields(t):
            if fld != RESPONSE_KEY and fld not in fields:
                fields.append(fld)
    answer_field = ev["answer_field"] if ev else None

    rows = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        idx = len(rows)
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise InputError("row %d (line %d): invalid JSON: %s" % (idx, lineno, e))
        if not isinstance(obj, dict):
            raise InputError("row %d (line %d): expected a JSON object" % (idx, lineno))
        for fld in fields:
            if fld not in obj:
                raise InputError("row %d: missing field '%s' referenced by template" % (idx, fld))
        if answer_field is not None and answer_field not in obj:
            raise InputError("row %d: missing field '%s' (evaluation answer_field)" % (idx, answer_field))
        rows.append(obj)
    return rows


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?|-?\.\d+")


_FIRST_NUMBER = re.compile(r"-?\d+(?:\.\d+)?|-?\.\d+")
_LETTER_PATTERNS = [
    re.compile(r"\banswer\s*(?:is|:)?\s*[:\-]?\s*\(?\s*([A-D])\b(?![\w'])", re.IGNORECASE),
    re.compile(r"\(([A-D])\)"),
    re.compile(r"(?<![\w'])([A-D])\)"),
    re.compile(r"(?<![\w'])([A-D])(?![\w'])"),
]


def _extract_letter(text):
    for pat in _LETTER_PATTERNS:
        m = pat.search(text)
        if m and m.group(1) in "ABCD":
            return m.group(1)
    return None


def extract_answer(text, method):
    if text is None:
        return None
    if method == "letter":
        return _extract_letter(text)
    if method == "first_number":
        m = _FIRST_NUMBER.search(text)
        return m.group(0) if m else None
    if method == "last_number":
        nums = _NUMBER.findall(text)
        if not nums:
            return None
        return nums[-1].replace(",", "")
    if method == "last_line":
        for line in reversed(text.splitlines()):
            if line.strip():
                return line.strip()
        return None
    return text


def _to_float(s):
    try:
        v = float(str(s).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def answers_equal(extracted, expected, method):
    if extracted is None or expected is None:
        return False
    exp = expected if isinstance(expected, str) else _stringify(expected)
    a, b = extracted.strip(), exp.strip()
    if a == b:
        return True
    if method == "letter":
        return a.upper() == b.upper().strip("()").strip()
    if method in ("last_number", "first_number"):
        fa, fb = _to_float(a), _to_float(b)
        if fa is not None and fb is not None:
            return fa == fb
    return False


def evaluate(ev, text, row, client=None):
    """Return (passed, extracted_answer, extra_result, extra_meta)."""
    if ev is None:
        return None, None, {}, {}
    if ev["type"] == "llm_judge":
        return judge_evaluate(ev, text, row, client)
    if ev["type"] == "script":
        return script_evaluate(ev, text, row) + ({}, {})
    p, x = _simple_evaluate(ev, text, row)
    return p, x, {}, {}


def _render_with_response(template, row, text):
    ctx = dict(row)
    ctx[RESPONSE_KEY] = text if text is not None else ""
    return render(template, ctx)


def script_evaluate(ev, text, row):
    resp = text if text is not None else ""
    ctx = dict(row)
    ctx[RESPONSE_KEY] = "{" + RESPONSE_KEY + "}"
    cmd = render(ev["command_template"], ctx).replace("{" + RESPONSE_KEY + "}", resp)
    extracted = extract_answer(text, ev["extract"])
    try:
        proc = subprocess.Popen(cmd, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError:
        return False, extracted
    try:
        proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        return False, extracted
    return proc.returncode == ev["success_exit_code"], extracted


def _num(s):
    v = _to_float(s)
    if v is None:
        return None
    if v == int(v) and "." not in str(s):
        return int(v)
    return v


def judge_evaluate(ev, text, row, client):
    msgs = []
    if ev["judge_system"] is not None:
        msgs.append({"role": "system", "content": _render_with_response(ev["judge_system"], row, text)})
    msgs.append({"role": "user", "content": _render_with_response(ev["judge_user"], row, text)})
    jtext, jmeta, ok = client.generate(msgs, ev["model"], 0.0, client.cfg["max_tokens"])
    score = None
    extracted = None
    if ok:
        extracted = extract_answer(jtext, ev["extract"])
        if ev["extract"] in ("first_number", "last_number"):
            score = _num(extracted)
        else:
            m = _FIRST_NUMBER.search(extracted or "")
            score = _num(m.group(0)) if m else None
    passed = score is not None and score >= ev["threshold"]
    return passed, extracted, {"judge_score": score}, {"judge_meta": jmeta}


def _simple_evaluate(ev, text, row):
    extracted = extract_answer(text, ev["extract"])
    if ev["type"] == "exact_match":
        return answers_equal(extracted, row.get(ev["answer_field"]), ev["extract"]), extracted
    if ev["type"] == "contains":
        exp = row.get(ev["answer_field"])
        if exp is None:
            return False, extracted
        exp = exp if isinstance(exp, str) else _stringify(exp)
        return (exp in (text or "")), extracted
    # regex
    return (ev["pattern"].search(text or "") is not None), extracted


# ---------------------------------------------------------------------------
# HTTP client with pacing
# ---------------------------------------------------------------------------

class RateLimiter:
    """Token bucket that paces request dispatch to approximately `rpm`."""

    def __init__(self, rpm, burst):
        self.rate = rpm / 60.0
        self.capacity = max(1.0, float(burst))
        self.tokens = self.capacity
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
                self.last = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait = (1.0 - self.tokens) / self.rate
            time.sleep(min(wait, 1.0))


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.api_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.first_request = None
        self.last_response = None

    def start(self):
        now = time.monotonic()
        with self.lock:
            self.api_calls += 1
            if self.first_request is None or now < self.first_request:
                self.first_request = now

    def finish(self, prompt_tokens, completion_tokens):
        now = time.monotonic()
        with self.lock:
            self.prompt_tokens += prompt_tokens or 0
            self.completion_tokens += completion_tokens or 0
            if self.last_response is None or now > self.last_response:
                self.last_response = now


def concurrency_for(rpm):
    return int(min(max(rpm, 4), 256))


class Connection:
    """Shared pacing / concurrency state for one API server."""

    def __init__(self, rpm):
        self.inflight = threading.BoundedSemaphore(concurrency_for(rpm))
        self.limiter = RateLimiter(rpm, max(1.0, rpm / 60.0 * 2))


class Client:
    def __init__(self, cfg, conn, stats, task_stats=None):
        self.cfg = cfg
        self.all_stats = [st for st in (stats, task_stats) if st is not None]
        self.inflight = conn.inflight
        self.limiter = conn.limiter

    def _post_once(self, body, url):
        """Perform one HTTP request. Returns (status, parsed_json_or_None, error, latency_ms)."""
        self.limiter.acquire()
        with self.inflight:
            for st in self.all_stats:
                st.start()
            t0 = time.monotonic()
            status, data, err = None, None, None
            try:
                req = urllib.request.Request(
                    url, data=body, method="POST",
                    headers={"Content-Type": "application/json", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                    status = resp.status
                    raw = resp.read()
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as e:
                    err = "invalid JSON response: %s" % e
            except urllib.error.HTTPError as e:
                status = e.code
                try:
                    e.read()
                except Exception:
                    pass
                err = "HTTP %d" % e.code
            except Exception as e:  # connection errors, timeouts
                err = "request error: %s" % e
            latency_ms = int(round((time.monotonic() - t0) * 1000))
            usage = (data or {}).get("usage") if isinstance(data, dict) else None
            usage = usage if isinstance(usage, dict) else {}
            for st in self.all_stats:
                st.finish(_int_or_zero(usage.get("prompt_tokens")),
                          _int_or_zero(usage.get("completion_tokens")))
            return status, data, err, latency_ms

    def generate(self, messages, model=None, temperature=None, max_tokens=None):
        """One logical attempt (with retries on 5xx / transport errors).

        Returns (text_or_None, meta, ok)."""
        text, _calls, meta, ok, _am = self.complete(messages, None, model, temperature, max_tokens)
        return text, meta, ok

    def complete(self, messages, tools=None, model=None, temperature=None, max_tokens=None):
        """Like generate() but tool-aware. Returns (text, tool_calls, meta, ok).

        tool_calls is a list of {"id", "name", "arguments" (raw), "raw"} or []."""
        model = model if model is not None else self.cfg["model"]
        completions = self.cfg.get("api_type") == "completions"
        payload = {"model": model}
        if completions:
            payload["prompt"] = render_chat_template(
                self.cfg.get("chat_template", "chatml"), add_tool_prompt(messages, tools))
        else:
            payload["messages"] = messages
            if tools:
                payload["tools"] = [tool_schema(t) for t in tools]
        payload["temperature"] = temperature if temperature is not None else self.cfg["temperature"]
        payload["max_tokens"] = max_tokens if max_tokens is not None else self.cfg["max_tokens"]
        body = json.dumps(payload).encode("utf-8")
        url = self.cfg["api_url"] + ("/v1/completions" if completions else "/v1/chat/completions")
        err = None
        latency_ms = 0
        for attempt in range(MAX_REQUEST_TRIES):
            status, data, err, latency_ms = self._post_once(body, url)
            retryable = status is None or status >= 500
            if err is None and status is not None and 200 <= status < 300:
                if completions:
                    parsed = _parse_text_completion(data, bool(tools))
                else:
                    parsed = _parse_completion(data)
                if parsed is not None:
                    text, finish_reason, usage, calls, assistant_msg = parsed
                    meta = {
                        "model": model,
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": usage.get("completion_tokens"),
                        "total_tokens": usage.get("total_tokens"),
                        "latency_ms": latency_ms,
                        "finish_reason": finish_reason,
                    }
                    if not tools:
                        calls = []
                    return text, calls, meta, True, assistant_msg
                err = "malformed completion response"
                retryable = False
            if not retryable:
                break
            if attempt < MAX_REQUEST_TRIES - 1:
                time.sleep(min(0.25 * (2 ** attempt), 2.0))
        meta = {
            "model": model,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "latency_ms": latency_ms,
            "finish_reason": None,
            "error": err,
        }
        return None, [], meta, False, None


def _int_or_zero(v):
    return v if _is_int(v) else 0


def _parse_completion(data):
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    msg = choices[0].get("message")
    if not isinstance(msg, dict):
        return None
    raw_content = msg.get("content")
    text = raw_content
    if text is None:
        text = ""
    if not isinstance(text, str):
        text = _stringify(text)
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    calls = []
    raw_calls = msg.get("tool_calls")
    norm_calls = []
    if isinstance(raw_calls, list):
        for i, tc in enumerate(raw_calls):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            cid = tc.get("id") if isinstance(tc.get("id"), str) and tc.get("id") else "call_%d" % i
            name = fn.get("name") if isinstance(fn.get("name"), str) else ""
            args = fn.get("arguments")
            calls.append({"id": cid, "name": name, "arguments": args})
            args_s = args if isinstance(args, str) else json.dumps(args if args is not None else {})
            norm_calls.append({"id": cid, "type": tc.get("type") or "function",
                               "function": {"name": name, "arguments": args_s}})
    assistant_msg = {"role": "assistant", "content": raw_content if isinstance(raw_content, str) else None}
    if norm_calls:
        assistant_msg["tool_calls"] = norm_calls
    return text, choices[0].get("finish_reason"), usage, calls, assistant_msg


_TOOL_CALL_BLOCK = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)


def parse_text_tool_calls(text):
    calls = []
    for i, m in enumerate(_TOOL_CALL_BLOCK.finditer(text or "")):
        inner = m.group(1).strip()
        name, args = "", None
        try:
            obj = json.loads(inner)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            name = obj.get("name") if isinstance(obj.get("name"), str) else ""
            args = obj.get("arguments", obj.get("parameters", {}))
        else:
            args = inner  # unparseable: surfaces as an argument error
            name = None
        calls.append({"id": "call_%d" % i, "name": name, "arguments": args})
    return calls


def _parse_text_completion(data, want_tools):
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    c0 = choices[0]
    text = c0.get("text")
    if text is None:
        msg = c0.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            text = msg["content"]
        elif "text" not in c0:
            return None
    if text is None:
        text = ""
    if not isinstance(text, str):
        text = _stringify(text)
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    calls = parse_text_tool_calls(text) if want_tools else []
    return text, c0.get("finish_reason"), usage, calls, {"role": "assistant", "content": text}


# ---------------------------------------------------------------------------
# Chat templates (completions mode)
# ---------------------------------------------------------------------------

def _msg_text(m):
    c = m.get("content")
    if c is None:
        c = ""
    if not isinstance(c, str):
        c = _stringify(c)
    if m.get("role") == "assistant" and m.get("tool_calls") and "<tool_call>" not in c:
        blocks = []
        for tc in m["tool_calls"]:
            fn = tc.get("function", {})
            a = fn.get("arguments")
            try:
                a = json.loads(a) if isinstance(a, str) else a
            except ValueError:
                pass
            blocks.append("<tool_call>\n%s\n</tool_call>" % json.dumps({"name": fn.get("name"), "arguments": a}))
        c = (c + "\n" if c else "") + "\n".join(blocks)
    return c


def _tool_response(c):
    return "<tool_response>\n%s\n</tool_response>" % c


def render_chat_template(name, messages):
    if name == "llama3":
        out = ["<|begin_of_text|>"]
        for m in messages:
            role = m.get("role")
            c = _msg_text(m)
            if role == "tool":
                role, c = "ipython", _tool_response(c)
            out.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>" % (role, c))
        out.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(out)
    if name == "mistral":
        out = []
        pending_sys = None
        for m in messages:
            role = m.get("role")
            c = _msg_text(m)
            if role == "system":
                pending_sys = c if pending_sys is None else pending_sys + "\n\n" + c
            elif role == "user":
                if pending_sys is not None:
                    c = pending_sys + "\n\n" + c
                    pending_sys = None
                out.append("[INST] %s [/INST]" % c)
            elif role == "assistant":
                if pending_sys is not None:
                    out.append("[INST] %s [/INST]" % pending_sys)
                    pending_sys = None
                out.append(" %s</s>" % c)
            else:  # tool
                out.append("[TOOL_RESULTS] %s [/TOOL_RESULTS]" % c)
        if pending_sys is not None:
            out.append("[INST] %s [/INST]" % pending_sys)
        return "".join(out)
    if name == "zephyr":
        out = []
        for m in messages:
            role = m.get("role")
            c = _msg_text(m)
            if role == "tool":
                c = _tool_response(c)
            out.append("<|%s|>\n%s</s>\n" % (role, c))
        out.append("<|assistant|>\n")
        return "".join(out)
    # chatml
    out = []
    for m in messages:
        role = m.get("role")
        c = _msg_text(m)
        if role == "tool":
            c = _tool_response(c)
        out.append("<|im_start|>%s\n%s<|im_end|>\n" % (role, c))
    out.append("<|im_start|>assistant\n")
    return "".join(out)


def add_tool_prompt(messages, tools):
    """Render tool definitions into the system message (completions mode)."""
    if not tools:
        return messages
    defs = "\n".join(json.dumps(tool_schema(t)) for t in tools)
    instr = ("You have access to the following tools:\n<tools>\n%s\n</tools>\n\n"
             "To call a tool, respond with one or more blocks of the form:\n"
             "<tool_call>\n{\"name\": \"<tool name>\", \"arguments\": {<JSON arguments>}}\n</tool_call>\n"
             "Tool results will be provided in <tool_response> blocks. "
             "When you have the final answer, respond with plain text and no tool calls." % defs)
    msgs = [dict(m) for m in messages]
    if msgs and msgs[0].get("role") == "system":
        base = msgs[0].get("content") or ""
        msgs[0]["content"] = (base + "\n\n" + instr) if base else instr
    else:
        msgs.insert(0, {"role": "system", "content": instr})
    return msgs


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def tool_schema(t):
    return {"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["parameters"]}}


def _parse_args(raw):
    """Return (args, error)."""
    if raw is None:
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    if isinstance(raw, str):
        if not raw.strip():
            return {}, None
        try:
            v = json.loads(raw)
        except ValueError as e:
            return raw, "invalid JSON arguments: %s" % e
        if isinstance(v, dict):
            return v, None
        return v, "arguments must be a JSON object"
    return raw, "arguments must be a JSON object"


def run_handler(handler, args):
    ht = handler["type"]
    if ht == "echo":
        return json.dumps(args, ensure_ascii=False)
    if ht == "static_map":
        key = handler.get("key")
        val = args.get(key) if isinstance(args, dict) and key is not None else None
        if val is not None:
            k = val if isinstance(val, str) else _stringify(val)
            if k in handler["mapping"]:
                return _stringify(handler["mapping"][k])
        return _stringify(handler["default"])
    # script
    val = args.get(handler["arg_field"]) if isinstance(args, dict) else None
    if val is None:
        return "ERROR: missing argument '%s'" % handler["arg_field"]
    val = val if isinstance(val, str) else _stringify(val)
    try:
        proc = subprocess.Popen(handler["argv"] + [val], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        return "ERROR: %s" % e
    try:
        out, err = proc.communicate(timeout=handler["timeout"])
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        return "ERROR: timeout: command timed out after %g seconds" % handler["timeout"]
    out_s = out.decode("utf-8", "replace")
    if proc.returncode != 0:
        err_s = err.decode("utf-8", "replace").strip()
        return "ERROR: %s" % (err_s or "command exited with status %d" % proc.returncode)
    return out_s.strip()


def execute_tool(tools_by_name, name, raw_args):
    """Return (parsed_args, result_string)."""
    args, perr = _parse_args(raw_args)
    if name is None:
        return args, "ERROR: invalid tool call (could not parse JSON)"
    tool = tools_by_name.get(name)
    if tool is None:
        return args, "ERROR: unknown tool '%s'" % name
    if perr is not None:
        return args, "ERROR: %s" % perr
    try:
        return args, run_handler(tool["handler"], args)
    except Exception as e:  # defensive
        return args, "ERROR: %s" % e


def run_agentic(cfg, client, messages):
    """Run one agentic loop. Returns dict(text, ok, iterations, tool_calls, meta)."""
    tools = cfg["tools"]
    by_name = {t["name"]: t for t in tools}
    conv = [dict(m) for m in messages]
    completions = cfg.get("api_type") == "completions"
    details, records = [], []
    t0 = time.monotonic()
    text_out, finish, error = None, "max_iterations", None
    iterations = 0
    while iterations < cfg["max_iterations"]:
        text, calls, meta, ok, amsg = client.complete(conv, tools)
        iterations += 1
        d = {k: meta.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                                      "latency_ms", "finish_reason")}
        if not ok:
            d["error"] = meta.get("error")
            details.append(d)
            finish, error = None, meta.get("error")
            break
        details.append(d)
        if not calls:
            text_out, finish = text, "stop"
            break
        conv.append(amsg)
        for c in calls:
            args, result = execute_tool(by_name, c["name"], c["arguments"])
            records.append({"iteration": iterations, "tool": c["name"], "args": args, "result": result})
            if completions:
                conv.append({"role": "tool", "name": c["name"], "content": result})
            else:
                conv.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": result})
    latency = int(round((time.monotonic() - t0) * 1000))
    agg = {
        "model": cfg["model"],
        "total_prompt_tokens": sum(_int_or_zero(d.get("prompt_tokens")) for d in details),
        "total_completion_tokens": sum(_int_or_zero(d.get("completion_tokens")) for d in details),
        "total_tokens": sum(_int_or_zero(d.get("total_tokens")) for d in details),
        "latency_ms": latency,
        "finish_reason": finish,
        "iterations_detail": details,
    }
    if error is not None:
        agg["error"] = error
    return {"text": text_out, "ok": text_out is not None, "iterations": iterations,
            "tool_calls": records, "meta": agg}


# ---------------------------------------------------------------------------
# Row processing
# ---------------------------------------------------------------------------

def build_messages(cfg, row):
    msgs = []
    if cfg["system"] is not None:
        msgs.append({"role": "system", "content": render(cfg["system"], row)})
    msgs.append({"role": "user", "content": render(cfg["user"], row)})
    return msgs


def build_icl_messages(cfg, row, setup):
    msgs = []
    if cfg["system"] is not None:
        msgs.append({"role": "system", "content": render(cfg["system"], row)})
    if setup is not None:
        msgs.extend(dict(m) for m in setup["messages"])
    msgs.append({"role": "user", "content": render(cfg["user"], row)})
    return msgs


_rng = random.SystemRandom()


def _plan_setups(cfg):
    """Return an iterator-like function attempt_index -> setup (or None), and
    the maximum number of attempts for this row."""
    icl = cfg["icl"]
    scheme = cfg["scheme"]
    ns = cfg["num_solutions"]
    if scheme == "greedy":
        if icl is not None and ns > 1:
            setups = icl["setups"]
            return (lambda i: setups[i]), min(ns, len(setups))
        limit = 1
    elif scheme in ("sample", "agentic"):
        limit = ns
    else:
        limit = cfg["max_attempts"]
    if icl is None:
        return (lambda i: None), limit
    setups = icl["setups"]
    strat = icl["strategy"]
    if strat == "fixed":
        return (lambda i: setups[0]), limit
    if strat == "round_robin":
        return (lambda i: setups[i % len(setups)]), limit
    return (lambda i: _rng.choice(setups)), limit


def process_row_multi(cfg, client, row):
    ev = cfg["evaluation"]
    out_field = cfg["output_field"]
    pick, limit = _plan_setups(cfg)
    ns = cfg["num_solutions"]
    gate = cfg["scheme"] == "rejection"
    outputs, metas = [], []
    passed = failed = 0
    for i in range(limit):
        if gate and passed >= ns:
            break
        setup = pick(i)
        sname = setup["name"] if setup is not None else None
        if cfg["scheme"] == "agentic":
            run = run_agentic(cfg, client, build_icl_messages(cfg, row, setup))
            text, meta, ok = run["text"], run["meta"], run["ok"]
            meta["iterations"] = run["iterations"]
            meta["tool_calls"] = run["tool_calls"]
        else:
            text, meta, ok = client.generate(build_icl_messages(cfg, row, setup))
        meta["icl_setup"] = sname
        metas.append(meta)
        if not ok:
            meta["evaluation_passed"] = False if ev is not None else None
            failed += 1
            continue
        p, _x, _extra_res, extra_meta = evaluate(ev, text, row, client)
        meta.update(extra_meta)
        meta["evaluation_passed"] = p
        item = {out_field: text, "icl_setup": sname}
        if ev is None:
            outputs.append(item)
            passed += 1
        elif p:
            outputs.append(item)
            passed += 1
        else:
            failed += 1
            if not gate:
                outputs.append(item)
    return {"input": row, "output": outputs,
            "result": {"passed": passed, "failed": failed, "attempts": len(metas)},
            "meta": metas}


def process_row(cfg, client, row):
    if cfg["list_format"]:
        return process_row_multi(cfg, client, row)
    messages = build_messages(cfg, row)
    ev = cfg["evaluation"]
    out_field = cfg["output_field"]

    if cfg["scheme"] == "agentic":
        run = run_agentic(cfg, client, messages)
        meta = run["meta"]
        result = {"passed": False if ev is not None else None, "extracted_answer": None, "attempts": 1,
                  "iterations": run["iterations"], "tool_calls": run["tool_calls"]}
        if not run["ok"]:
            if ev is not None and ev["type"] == "llm_judge":
                result["judge_score"] = None
            return {"input": row, "output": None, "result": result, "meta": meta}
        text = run["text"]
        passed, extracted, extra_res, extra_meta = evaluate(ev, text, row, client)
        result["passed"] = passed
        result["extracted_answer"] = extracted
        result.update(extra_res)
        meta.update(extra_meta)
        return {"input": row, "output": {out_field: text}, "result": result, "meta": meta}

    if cfg["scheme"] in ("greedy", "sample"):
        text, meta, ok = client.generate(messages)
        if not ok:
            passed = False if ev is not None else None
            result = {"passed": passed, "extracted_answer": None, "attempts": 1}
            if ev is not None and ev["type"] == "llm_judge":
                result["judge_score"] = None
            return {"input": row, "output": None, "result": result, "meta": meta}
        passed, extracted, extra_res, extra_meta = evaluate(ev, text, row, client)
        result = {"passed": passed, "extracted_answer": extracted, "attempts": 1}
        result.update(extra_res)
        meta.update(extra_meta)
        return {"input": row, "output": {out_field: text}, "result": result, "meta": meta}

    # rejection
    metas = []
    final_output = None
    final_passed = False
    final_extracted = None
    last_extra = {}
    for _ in range(cfg["n"]):
        text, meta, ok = client.generate(messages)
        metas.append(meta)
        if not ok:
            break
        passed, extracted, extra_res, extra_meta = evaluate(ev, text, row, client)
        meta.update(extra_meta)
        last_extra = extra_res
        if passed:
            final_output = {out_field: text}
            final_passed = True
            final_extracted = extracted
            break
    result = {"passed": final_passed, "extracted_answer": final_extracted, "attempts": len(metas)}
    if ev["type"] == "llm_judge":
        result["judge_score"] = last_extra.get("judge_score")
    return {"input": row, "output": final_output, "result": result,
            "meta": metas[0] if len(metas) == 1 else metas}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("error: %s\n" % message)
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py", description="Run LLM generation tasks with rejection sampling.")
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


def _err(msg):
    sys.stderr.write("error: %s\n" % msg)
    return 1


def resolve_inputs(args, multi, cfgs, all_names):
    """Return {task_name: input_path} for the selected tasks."""
    if args.input and args.input_dir:
        raise InputError("--input and --input-dir cannot be combined")
    if not args.input and not args.input_dir:
        raise InputError("one of --input or --input-dir is required")
    names = [c["name"] for c in cfgs]
    paths = {}
    if args.input_dir:
        if not os.path.isdir(args.input_dir):
            raise InputError("input directory not found: %s" % args.input_dir)
        for nm in names:
            paths[nm] = os.path.join(args.input_dir, nm + ".jsonl")
            if not os.path.isfile(paths[nm]):
                raise InputError("input file for task '%s' not found: %s" % (nm, paths[nm]))
        return paths
    if not multi:
        if len(args.input) != 1:
            raise InputError("single-task config accepts exactly one --input")
        spec = args.input[0]
        nm = names[0]
        if "=" in spec and not os.path.exists(spec):
            k, v = spec.split("=", 1)
            if k == nm:
                spec = v
        return {nm: spec}
    for spec in args.input:
        if "=" not in spec:
            raise InputError("multi-task config requires --input <task>=<path> (got %r)" % spec)
        k, v = spec.split("=", 1)
        if k not in all_names:
            raise InputError("unknown task '%s' in --input" % k)
        if k in paths and k in names:
            raise InputError("duplicate --input for task '%s'" % k)
        if not v:
            raise InputError("empty input path for task '%s'" % k)
        if k in names:
            paths[k] = v
    for nm in names:
        if nm not in paths:
            raise InputError("no input provided for task '%s'" % nm)
    return paths


def _task_names(config_path):
    try:
        raw = _read_yaml(config_path)
    except ConfigError:
        return set()
    if isinstance(raw, dict) and isinstance(raw.get("tasks"), dict):
        return set(str(k) for k in raw["tasks"])
    return set()


def _failed_row(cfg, row, e):
    ev = cfg["evaluation"]
    if cfg.get("list_format"):
        return {"input": row, "output": [], "result": {"passed": 0, "failed": 1, "attempts": 1},
                "meta": [{"model": cfg["model"], "prompt_tokens": None, "completion_tokens": None,
                          "total_tokens": None, "latency_ms": 0, "finish_reason": None,
                          "error": "internal error: %s" % e, "icl_setup": None,
                          "evaluation_passed": False if ev is not None else None}]}
    result = {"passed": False if ev or cfg["scheme"] == "rejection" else None,
              "extracted_answer": None, "attempts": 1}
    if ev is not None and ev["type"] == "llm_judge":
        result["judge_score"] = None
    return {"input": row, "output": None, "result": result,
            "meta": {"model": cfg["model"], "prompt_tokens": None, "completion_tokens": None,
                     "total_tokens": None, "latency_ms": 0, "finish_reason": None,
                     "error": "internal error: %s" % e}}


def _row_passed(r):
    p = r["result"]["passed"]
    if isinstance(r["output"], list):
        return _is_int(p) and p > 0
    return p is True or (p is None and r["output"] is not None)


def _count_passed(results):
    return sum(1 for r in results if _row_passed(r))


def _count_solutions(results):
    n = 0
    for r in results:
        out = r["output"]
        if isinstance(out, list):
            n += len(out)
        elif out is not None:
            n += 1
    return n


def cmd_run(args):
    try:
        multi, cfgs = load_configs(args.config, args)
        if not multi and args.task:
            for t in args.task:
                if t != cfgs[0]["name"]:
                    raise ConfigError("unknown task '%s' (available: %s)" % (t, cfgs[0]["name"]))
        all_names = _task_names(args.config) if multi else {cfgs[0]["name"]}
        paths = resolve_inputs(args, multi, cfgs, all_names)
        task_rows = {}
        for cfg in cfgs:
            task_rows[cfg["name"]] = load_input(paths[cfg["name"]], cfg)
    except (ConfigError, InputError) as e:
        return _err(e)

    # Output targets
    out_files = {}
    try:
        if multi:
            if os.path.exists(args.output) and not os.path.isdir(args.output):
                return _err("--output must be a directory for multi-task configs: %s" % args.output)
            os.makedirs(args.output, exist_ok=True)
            for cfg in cfgs:
                pth = os.path.join(args.output, cfg["name"] + ".jsonl")
                out_files[cfg["name"]] = open(pth, "w", encoding="utf-8")
        else:
            out_files[cfgs[0]["name"]] = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        for f in out_files.values():
            f.close()
        return _err("cannot open output %s: %s" % (args.output, e))

    stats = Stats()
    conns = {}
    for cfg in cfgs:
        url = cfg["api_url"]
        conns[url] = max(conns.get(url, 0), cfg["rpm"])
    conn_objs = {url: Connection(rpm) for url, rpm in conns.items()}

    task_stats = {}
    clients = {}
    results = {}
    for cfg in cfgs:
        nm = cfg["name"]
        task_stats[nm] = Stats()
        clients[nm] = Client(cfg, conn_objs[cfg["api_url"]], stats, task_stats[nm])
        results[nm] = [None] * len(task_rows[nm])

    # Interleave work across tasks so they progress concurrently.
    jobs = []
    max_len = max((len(r) for r in task_rows.values()), default=0)
    for i in range(max_len):
        for cfg in cfgs:
            if i < len(task_rows[cfg["name"]]):
                jobs.append((cfg, i))

    def work(job):
        cfg, i = job
        nm = cfg["name"]
        row = task_rows[nm][i]
        try:
            results[nm][i] = process_row(cfg, clients[nm], row)
        except Exception as e:  # defensive: never lose a row
            results[nm][i] = _failed_row(cfg, row, e)

    if jobs:
        workers = max(1, min(len(jobs), sum(concurrency_for(r) for r in conns.values())))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(work, jobs))

    for cfg in cfgs:
        nm = cfg["name"]
        with out_files[nm] as f:
            for res in results[nm]:
                f.write(json.dumps(res, ensure_ascii=False) + "\n")

    tasks_summary = {}
    total = 0
    passed = 0
    for cfg in cfgs:
        nm = cfg["name"]
        t_total = len(results[nm])
        t_passed = _count_passed(results[nm])
        ts = task_stats[nm]
        t_sol = _count_solutions(results[nm])
        tasks_summary[nm] = {
            "total": t_total,
            "passed": t_passed,
            "failed": t_total - t_passed,
            "total_solutions": t_sol,
            "avg_solutions_per_input": round(t_sol / t_total, 2) if t_total else 0.0,
            "total_prompt_tokens": ts.prompt_tokens,
            "total_completion_tokens": ts.completion_tokens,
            "total_api_calls": ts.api_calls,
        }
        total += t_total
        passed += t_passed

    if stats.first_request is not None and stats.last_response is not None:
        elapsed = max(0.0, stats.last_response - stats.first_request)
    else:
        elapsed = 0.0
    elapsed_r = round(elapsed, 1)
    denom = elapsed_r if elapsed_r > 0 else elapsed
    throughput = (stats.api_calls / denom * 60.0) if denom > 0 else 0.0
    summary = {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "total_prompt_tokens": stats.prompt_tokens,
        "total_completion_tokens": stats.completion_tokens,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": elapsed_r,
        "throughput_rpm": round(throughput, 1),
        "tasks": tasks_summary,
    }
    sys.stdout.write(json.dumps(summary) + "\n")
    sys.stdout.flush()
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
