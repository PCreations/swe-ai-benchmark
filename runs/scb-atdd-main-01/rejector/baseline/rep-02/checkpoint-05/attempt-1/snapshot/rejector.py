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
TOOL_TIMEOUT = 10
EVAL_TYPES = ("exact_match", "contains", "regex", "llm_judge", "script")
EXTRACTS = ("last_number", "last_line", "full", "letter", "first_number")
ICL_STRATEGIES = ("fixed", "random", "round_robin")
SCRIPT_TIMEOUT = 10
MAX_REQUEST_TRIES = 3
REQUEST_TIMEOUT = 600
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+")


class UserError(Exception):
    """Configuration or input error (exit code 1)."""


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("error: %s\n" % message)
        sys.exit(1)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _deep_merge(base, override):
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    out = dict(base)
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path, args):
    """Return (multi, [(name, cfg), ...])."""
    if yaml is None:
        raise UserError("PyYAML is required (pip install -r requirements.txt)")
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except FileNotFoundError:
        raise UserError("config file not found: %s" % path)
    except OSError as e:
        raise UserError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise UserError("invalid YAML in config %s: %s" % (path, e))

    base_dir = os.path.dirname(os.path.abspath(path))
    if not isinstance(raw, dict):
        raise UserError("config must be a mapping with a 'task' or 'tasks' section")
    if "task" in raw:
        if not isinstance(raw.get("task"), dict):
            raise UserError("config must contain a top-level 'task' mapping")
        task = raw["task"]
        name = task.get("name")
        if name is None:
            name = "task"
        name = str(name)
        defaults = raw.get("defaults")
        if isinstance(defaults, dict):
            extra = {k: defaults[k] for k in ("rate_limits", "cost") if k in defaults}
            if extra:
                task = _deep_merge(extra, task)
        return False, [(name, parse_task(task, args, "task", base_dir))]

    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise UserError("config must contain a top-level 'task' mapping or a non-empty 'tasks' mapping")
    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise UserError("'defaults' must be a mapping")
    selected = getattr(args, "task", None)
    if selected:
        for s in selected:
            if str(s) not in {str(k) for k in tasks}:
                raise UserError("unknown task '%s' (available: %s)" % (s, ", ".join(str(k) for k in tasks)))
    out = []
    for name, body in tasks.items():
        name = str(name)
        if selected and name not in selected:
            continue
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise UserError("tasks.%s must be a mapping" % name)
        merged = _deep_merge(defaults, body)
        out.append((name, parse_task(merged, args, "tasks.%s" % name, base_dir)))
    return True, out


def parse_task(task, args, where, base_dir="."):
    gen = task.get("generation") or {}
    if not isinstance(gen, dict):
        raise UserError("%s.generation must be a mapping" % where)
    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise UserError("%s.prompt must be a mapping with 'user' (and optional 'system')" % where)

    cfg = {
        "name": task.get("name"),
        "api_url": task.get("api_url"),
        "model": task.get("model"),
        "rpm": task.get("rpm"),
        "system": prompt.get("system"),
        "user": prompt.get("user"),
        "scheme": gen.get("scheme", "greedy"),
        "temperature": gen.get("temperature"),
        "max_tokens": gen.get("max_tokens", 512),
        "n": gen.get("n", 1),
        "max_attempts": gen.get("max_attempts"),
        "num_solutions": task.get("num_solutions", 1),
        "evaluation": task.get("evaluation"),
        "output_field": task.get("output_field", "output"),
        "api_type": task.get("api_type", "chat"),
        "chat_template": task.get("chat_template"),
        "max_iterations": gen.get("max_iterations", 10),
    }

    rl = task.get("rate_limits")
    if rl is None:
        rl = {}
    if not isinstance(rl, dict):
        raise UserError("%s.rate_limits must be a mapping" % where)
    if rl.get("rpm") is not None:
        cfg["rpm"] = rl.get("rpm")
    cfg["tpm"] = rl.get("tpm")
    cfg["max_concurrent"] = rl.get("max_concurrent")

    # CLI overrides
    for key in ("api_url", "model", "rpm", "tpm", "max_concurrent", "max_tokens", "scheme", "temperature", "n",
                "num_solutions", "api_type", "chat_template"):
        val = getattr(args, key, None)
        if val is not None:
            cfg[key] = val

    # Validation
    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise UserError("%s.api_url is required and must be a non-empty string" % where)
    cfg["api_url"] = cfg["api_url"].strip().rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise UserError("%s.model is required and must be a non-empty string" % where)
    for key, label in (("rpm", "rate_limits.rpm"), ("tpm", "rate_limits.tpm"),
                       ("max_concurrent", "rate_limits.max_concurrent")):
        v = cfg[key]
        if v is not None and (not _is_int(v) or v <= 0):
            raise UserError("%s.%s must be a positive integer (got %r)" % (where, label, v))

    cost = task.get("cost")
    if cost is not None:
        if not isinstance(cost, dict):
            raise UserError("%s.cost must be a mapping" % where)
        parsed_cost = {}
        for key in ("prompt_cost_per_1k", "completion_cost_per_1k"):
            v = cost.get(key, 0.0)
            if v is None:
                v = 0.0
            if not _is_num(v) or v < 0 or not math.isfinite(v):
                raise UserError("%s.cost.%s must be a non-negative number (got %r)" % (where, key, v))
            parsed_cost[key] = float(v)
        b = cost.get("budget")
        if b is not None and (not _is_num(b) or b < 0):
            raise UserError("%s.cost.budget must be a non-negative number (got %r)" % (where, b))
        parsed_cost["budget"] = float(b) if b is not None else None
        cost = parsed_cost
    cfg["cost"] = cost

    schema = task.get("output_schema")
    if schema is not None:
        if not isinstance(schema, dict):
            raise UserError("%s.output_schema must be a mapping" % where)
        _check_schema_def(schema, where + ".output_schema")
    cfg["output_schema"] = schema
    if not isinstance(cfg["user"], str):
        raise UserError("%s.prompt.user is required and must be a string" % where)
    if cfg["system"] is not None and not isinstance(cfg["system"], str):
        raise UserError("%s.prompt.system must be a string" % where)
    if not isinstance(cfg["output_field"], str) or not cfg["output_field"]:
        raise UserError("%s.output_field must be a non-empty string" % where)

    if cfg["api_type"] is None:
        cfg["api_type"] = "chat"
    if cfg["api_type"] not in API_TYPES:
        raise UserError("%s.api_type must be one of %s (got %r)" % (where, ", ".join(API_TYPES), cfg["api_type"]))
    if cfg["chat_template"] is not None and cfg["chat_template"] not in CHAT_TEMPLATES:
        raise UserError("%s.chat_template must be one of %s (got %r)"
                        % (where, ", ".join(CHAT_TEMPLATES), cfg["chat_template"]))
    if cfg["api_type"] == "completions" and cfg["chat_template"] is None:
        cfg["chat_template"] = "chatml"

    scheme = cfg["scheme"]
    if scheme not in SCHEMES:
        raise UserError("%s.generation.scheme must be one of %s (got %r)" % (where, ", ".join(SCHEMES), scheme))
    if not _is_int(cfg["max_tokens"]) or cfg["max_tokens"] <= 0:
        raise UserError("%s.generation.max_tokens must be a positive integer (got %r)" % (where, cfg["max_tokens"]))

    temp = cfg["temperature"]
    if temp is not None and not _is_num(temp):
        raise UserError("%s.generation.temperature must be a number (got %r)" % (where, temp))
    if scheme == "greedy":
        cfg["temperature"] = 0.0
        cfg["n"] = 1
    elif scheme == "agentic":
        temp = 0.0 if temp is None else float(temp)
        if not math.isfinite(temp) or temp < 0:
            raise UserError("%s.generation.temperature must be >= 0 (got %r)" % (where, temp))
        cfg["temperature"] = temp
        cfg["n"] = 1
        mi = cfg["max_iterations"]
        if mi is None:
            mi = 10
        if not _is_int(mi) or mi < 1:
            raise UserError("%s.generation.max_iterations must be a positive integer (got %r)" % (where, mi))
        cfg["max_iterations"] = mi
    else:
        if temp is None:
            temp = 1.0
        temp = float(temp)
        if not math.isfinite(temp) or temp <= 0:
            raise UserError("%s.generation.temperature must be > 0 for scheme '%s' (got %r)" % (where, scheme, temp))
        cfg["temperature"] = temp
        if scheme == "sample":
            cfg["n"] = 1
        else:
            if not _is_int(cfg["n"]) or cfg["n"] < 1:
                raise UserError("%s.generation.n must be a positive integer for rejection (got %r)" % (where, cfg["n"]))

    ns = cfg["num_solutions"]
    if ns is None:
        ns = 1
    if not _is_int(ns) or ns < 1:
        raise UserError("%s.num_solutions must be a positive integer (got %r)" % (where, ns))
    cfg["num_solutions"] = ns

    cfg["tools"] = parse_tools(task.get("tools"), where) if scheme == "agentic" else []
    cfg["icl"] = parse_icl(task.get("icl"), args, where, base_dir)
    cfg["list_mode"] = cfg["icl"] is not None or ns > 1

    ma = cfg["max_attempts"]
    if ma is not None and (not _is_int(ma) or ma < 1):
        raise UserError("%s.generation.max_attempts must be a positive integer (got %r)" % (where, ma))
    if ma is None:
        ma = 3 * ns
    cfg["max_attempts"] = ma

    ev = cfg["evaluation"]
    if ev is None:
        if scheme == "rejection" and cfg["output_schema"] is None:
            raise UserError("%s.evaluation (or output_schema) is required for scheme 'rejection'" % where)
    else:
        cfg["evaluation"] = parse_evaluation(ev, cfg, args, where)
    return cfg


def parse_tools(tools, where):
    w = where + ".tools"
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise UserError("%s must be a list" % w)
    out = []
    seen = set()
    for i, t in enumerate(tools):
        tw = "%s[%d]" % (w, i)
        if not isinstance(t, dict):
            raise UserError("%s must be a mapping" % tw)
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise UserError("%s.name is required and must be a non-empty string" % tw)
        if name in seen:
            raise UserError("%s: duplicate tool name '%s'" % (tw, name))
        seen.add(name)
        desc = t.get("description", "")
        if desc is None:
            desc = ""
        if not isinstance(desc, str):
            raise UserError("%s.description must be a string" % tw)
        params = t.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise UserError("%s.parameters must be a mapping" % tw)
        h = t.get("handler")
        if not isinstance(h, dict):
            raise UserError("%s.handler is required and must be a mapping" % tw)
        ht = h.get("type")
        if ht not in HANDLER_TYPES:
            raise UserError("%s.handler.type must be one of %s (got %r)" % (tw, ", ".join(HANDLER_TYPES), ht))
        handler = {"type": ht}
        if ht == "static_map":
            mp = h.get("mapping")
            if mp is None:
                mp = {}
            if not isinstance(mp, dict):
                raise UserError("%s.handler.mapping must be a mapping" % tw)
            handler["mapping"] = {str(k): v for k, v in mp.items()}
            handler["default"] = h.get("default", "NOT_FOUND")
            req = params.get("required") or []
            key = None
            if isinstance(req, list) and req:
                key = str(req[0])
            elif isinstance(params.get("properties"), dict) and params["properties"]:
                key = str(next(iter(params["properties"])))
            handler["key"] = key
        elif ht == "script":
            cmd = h.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise UserError("%s.handler.command is required for type 'script'" % tw)
            try:
                argv = shlex.split(cmd)
            except ValueError as e:
                raise UserError("%s.handler.command is invalid: %s" % (tw, e))
            af = h.get("arg_field")
            if not isinstance(af, str) or not af:
                raise UserError("%s.handler.arg_field is required for type 'script'" % tw)
            to = h.get("timeout", TOOL_TIMEOUT)
            if not _is_num(to) or to <= 0:
                raise UserError("%s.handler.timeout must be a positive number" % tw)
            handler.update({"argv": argv, "arg_field": af, "timeout": to})
        out.append({"name": name, "description": desc, "parameters": params, "handler": handler})
    return out


def _check_example(ex, w):
    if not isinstance(ex, dict):
        raise UserError("%s must be an object with 'input' and 'output'" % w)
    if "input" not in ex or "output" not in ex:
        raise UserError("%s must have both 'input' and 'output' keys" % w)
    if not isinstance(ex["input"], dict):
        raise UserError("%s.input must be an object" % w)
    if not isinstance(ex["output"], str):
        raise UserError("%s.output must be a string" % w)
    return {"input": ex["input"], "output": ex["output"]}


def _load_icl_file(path, w):
    examples = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                lw = "%s line %d" % (w, lineno)
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as e:
                    raise UserError("%s: invalid JSON: %s" % (lw, e))
                examples.append(_check_example(obj, lw))
    except FileNotFoundError:
        raise UserError("%s: ICL file not found: %s" % (w, path))
    except UnicodeDecodeError as e:
        raise UserError("%s: cannot decode ICL file %s: %s" % (w, path, e))
    except OSError as e:
        raise UserError("%s: cannot read ICL file %s: %s" % (w, path, e))
    return examples


def parse_icl(icl, args, where, base_dir):
    if icl is None:
        return None
    w = where + ".icl"
    if not isinstance(icl, dict):
        raise UserError("%s must be a mapping" % w)
    setups_raw = icl.get("setups")
    if not isinstance(setups_raw, list) or not setups_raw:
        raise UserError("%s.setups must be a non-empty list" % w)
    k = icl.get("k")
    if getattr(args, "icl_k", None) is not None:
        k = args.icl_k
    if k is not None and (not _is_int(k) or k < 1):
        raise UserError("%s.k must be a positive integer (got %r)" % (w, k))
    strategy = icl.get("strategy", "fixed")
    if getattr(args, "icl_strategy", None) is not None:
        strategy = args.icl_strategy
    if strategy is None:
        strategy = "fixed"
    if strategy not in ICL_STRATEGIES:
        raise UserError("%s.strategy must be one of %s (got %r)" % (w, ", ".join(ICL_STRATEGIES), strategy))
    setups = []
    seen = set()
    for i, st in enumerate(setups_raw):
        sw = "%s.setups[%d]" % (w, i)
        if not isinstance(st, dict):
            raise UserError("%s must be a mapping" % sw)
        name = st.get("name")
        if not isinstance(name, str) or not name:
            raise UserError("%s.name is required and must be a non-empty string" % sw)
        if name in seen:
            raise UserError("%s: duplicate setup name '%s'" % (sw, name))
        seen.add(name)
        has_ex = "examples" in st and st["examples"] is not None
        has_file = "file" in st and st["file"] is not None
        if has_ex == has_file:
            raise UserError("%s must have exactly one of 'examples' or 'file'" % sw)
        if has_ex:
            if not isinstance(st["examples"], list):
                raise UserError("%s.examples must be a list" % sw)
            examples = [_check_example(ex, "%s.examples[%d]" % (sw, j))
                        for j, ex in enumerate(st["examples"])]
        else:
            fp = st["file"]
            if not isinstance(fp, str) or not fp:
                raise UserError("%s.file must be a non-empty string" % sw)
            if not os.path.isabs(fp):
                fp = os.path.join(base_dir, fp)
            examples = _load_icl_file(fp, sw)
        if not examples:
            raise UserError("%s has no examples" % sw)
        if k is not None:
            examples = examples[:k]
        setups.append({"name": name, "examples": examples})
    return {"setups": setups, "k": k, "strategy": strategy}


def parse_evaluation(ev, cfg, args, where):
    w = where + ".evaluation"
    if not isinstance(ev, dict):
        raise UserError("%s must be a mapping" % w)
    etype = ev.get("type")
    if etype not in EVAL_TYPES:
        raise UserError("%s.type must be one of %s (got %r)" % (w, ", ".join(EVAL_TYPES), etype))
    default_extract = "first_number" if etype == "llm_judge" else "full"
    extract = ev.get("extract", default_extract)
    if extract is None:
        extract = default_extract
    if extract not in EXTRACTS:
        raise UserError("%s.extract must be one of %s (got %r)" % (w, ", ".join(EXTRACTS), extract))
    parsed = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
    if etype in ("exact_match", "contains"):
        af = ev.get("answer_field")
        if not isinstance(af, str) or not af:
            raise UserError("%s.answer_field is required for type '%s'" % (w, etype))
        parsed["answer_field"] = af
    elif etype == "regex":
        pat = ev.get("pattern")
        if not isinstance(pat, str) or not pat:
            raise UserError("%s.pattern is required for type 'regex'" % w)
        try:
            parsed["pattern"] = re.compile(pat)
        except re.error as e:
            raise UserError("%s.pattern is not a valid regex: %s" % (w, e))
        af = ev.get("answer_field")
        if isinstance(af, str) and af:
            parsed["answer_field"] = af
    elif etype == "script":
        tmpl = ev.get("command_template")
        if not isinstance(tmpl, str) or not tmpl.strip():
            raise UserError("%s.command_template is required for type 'script'" % w)
        code = ev.get("success_exit_code", 0)
        if code is None:
            code = 0
        if not _is_int(code):
            raise UserError("%s.success_exit_code must be an integer (got %r)" % (w, code))
        parsed["command_template"] = tmpl
        parsed["success_exit_code"] = code
    else:  # llm_judge
        jp = ev.get("judge_prompt")
        if not isinstance(jp, dict) or not isinstance(jp.get("user"), str):
            raise UserError("%s.judge_prompt must be a mapping with 'user' (and optional 'system')" % w)
        if jp.get("system") is not None and not isinstance(jp.get("system"), str):
            raise UserError("%s.judge_prompt.system must be a string" % w)
        th = ev.get("threshold")
        if not _is_num(th):
            raise UserError("%s.threshold is required for type 'llm_judge' and must be a number (got %r)" % (w, th))
        model = getattr(args, "eval_model", None) or ev.get("model") or cfg["model"]
        if not isinstance(model, str) or not model.strip():
            raise UserError("%s.model must be a non-empty string" % w)
        parsed["judge_system"] = jp.get("system")
        parsed["judge_user"] = jp["user"]
        parsed["threshold"] = th
        parsed["model"] = model
    return parsed


# --------------------------------------------------------------------------
# Structured output (JSON Schema subset, draft 7)
# --------------------------------------------------------------------------

SCHEMA_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def _check_schema_def(schema, w):
    if not isinstance(schema, dict):
        raise UserError("%s must be a mapping" % w)
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        for x in ts:
            if x not in SCHEMA_TYPES:
                raise UserError("%s.type must be one of %s (got %r)" % (w, ", ".join(SCHEMA_TYPES), x))
    req = schema.get("required")
    if req is not None and (not isinstance(req, list) or not all(isinstance(r, str) for r in req)):
        raise UserError("%s.required must be a list of strings" % w)
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            raise UserError("%s.properties must be a mapping" % w)
        for k, v in props.items():
            _check_schema_def(v, "%s.properties.%s" % (w, k))
    items = schema.get("items")
    if items is not None:
        if isinstance(items, list):
            for i, it in enumerate(items):
                _check_schema_def(it, "%s.items[%d]" % (w, i))
        else:
            _check_schema_def(items, w + ".items")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise UserError("%s.enum must be a list" % w)
    for k in ("minimum", "maximum"):
        if k in schema and not _is_num(schema[k]):
            raise UserError("%s.%s must be a number" % (w, k))
    for k in ("minLength", "maxLength"):
        if k in schema and (not _is_int(schema[k]) or schema[k] < 0):
            raise UserError("%s.%s must be a non-negative integer" % (w, k))
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise UserError("%s.pattern must be a string" % w)
        try:
            re.compile(schema["pattern"])
        except re.error as e:
            raise UserError("%s.pattern is not a valid regex: %s" % (w, e))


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
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


def _type_ok(v, t):
    jt = _json_type(v)
    if t == "number":
        return jt in ("integer", "number")
    if t == "integer":
        return jt == "integer" or (jt == "number" and math.isfinite(v) and float(v).is_integer())
    return jt == t


def _json_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _is_num(a) and _is_num(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def validate_schema(value, schema, path=""):
    """Return None when valid, else a human-readable error message."""
    def where(p):
        return p if p else "root"

    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        if not any(_type_ok(value, x) for x in ts):
            if path:
                return "Field '%s': expected type %s, got %s" % (path, " or ".join(ts), _json_type(value))
            return "Expected type %s, got %s" % (" or ".join(ts), _json_type(value))
    if "enum" in schema:
        if not any(_json_eq(value, e) for e in schema["enum"]):
            return "%s: value %s is not one of %s" % (
                "Field '%s'" % path if path else "Value", json.dumps(value, ensure_ascii=False),
                json.dumps(schema["enum"], ensure_ascii=False))
    label = ("Field '%s'" % path) if path else "Value"
    if _is_num(value):
        if "minimum" in schema and value < schema["minimum"]:
            return "%s: %s is less than minimum %s" % (label, value, schema["minimum"])
        if "maximum" in schema and value > schema["maximum"]:
            return "%s: %s is greater than maximum %s" % (label, value, schema["maximum"])
    if isinstance(value, str):
        n = len(value)
        if "minLength" in schema and n < schema["minLength"]:
            return "%s: length %d is less than minLength %d" % (label, n, schema["minLength"])
        if "maxLength" in schema and n > schema["maxLength"]:
            return "%s: length %d is greater than maxLength %d" % (label, n, schema["maxLength"])
        if "pattern" in schema and not re.search(schema["pattern"], value):
            return "%s: value does not match pattern %s" % (label, schema["pattern"])
    if isinstance(value, dict):
        for r in schema.get("required") or []:
            if r not in value:
                return "Missing required field: %s" % (path + "." + r if path else r)
        for k, sub in (schema.get("properties") or {}).items():
            if k in value:
                err = validate_schema(value[k], sub, path + "." + k if path else k)
                if err:
                    return err
    if isinstance(value, list) and schema.get("items") is not None:
        items = schema["items"]
        for i, v in enumerate(value):
            sub = items if isinstance(items, dict) else (items[i] if i < len(items) else None)
            if sub is None:
                continue
            err = validate_schema(v, sub, "%s[%d]" % (path, i))
            if err:
                return err
    return None


FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*\n(.*?)\n?\s*```\s*$", re.S)


def check_output_schema(schema, text):
    """Return (ok, parsed_value, error_message)."""
    raw = text if isinstance(text, str) else ""
    try:
        value = json.loads(raw)
    except ValueError as e:
        m = FENCE_RE.match(raw)
        if not m:
            return False, None, "Invalid JSON: %s" % e
        try:
            value = json.loads(m.group(1))
        except ValueError as e2:
            return False, None, "Invalid JSON: %s" % e2
    err = validate_schema(value, schema)
    if err:
        return False, None, err
    return True, value, None


# --------------------------------------------------------------------------
# Input / templating
# --------------------------------------------------------------------------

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
                    raise UserError("invalid JSON on input line %d: %s" % (lineno, e))
                if not isinstance(obj, dict):
                    raise UserError("input line %d is not a JSON object" % lineno)
                rows.append(obj)
    except FileNotFoundError:
        raise UserError("input file not found: %s" % path)
    except OSError as e:
        raise UserError("cannot read input file %s: %s" % (path, e))
    return rows


def _stringify(v):
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def render(template, row, idx, response=None, what="prompt template"):
    """Substitute {field} placeholders from row; {__response__} from response.

    If response is given and a substituted row field itself contains
    {__response__}, that is replaced too (not anything else inside it).
    """
    def repl(m):
        key = m.group(1)
        if key == "__response__" and response is not None:
            return response
        if key not in row:
            raise UserError("row %d: missing field '%s' referenced by %s" % (idx, key, what))
        val = _stringify(row[key])
        if response is not None:
            val = val.replace("{__response__}", response)
        return val
    return PLACEHOLDER_RE.sub(repl, template)


def check_template(template, row, idx, what):
    for m in PLACEHOLDER_RE.finditer(template or ""):
        key = m.group(1)
        if key != "__response__" and key not in row:
            raise UserError("row %d: missing field '%s' referenced by %s" % (idx, key, what))


def check_icl_templates(cfg, task_name=None):
    icl = cfg.get("icl")
    if icl is None:
        return
    prefix = ("task '%s' " % task_name) if task_name else ""
    for st in icl["setups"]:
        for j, ex in enumerate(st["examples"]):
            for m in PLACEHOLDER_RE.finditer(cfg["user"]):
                key = m.group(1)
                if key not in ex["input"]:
                    raise UserError("%sICL setup '%s' example %d: missing field '%s' referenced by prompt.user"
                                    % (prefix, st["name"], j + 1, key))


def build_messages(cfg, rows, task_name=None):
    all_msgs = []
    ev = cfg["evaluation"]
    prefix = ("task '%s' " % task_name) if task_name else ""
    icl = cfg.get("icl")
    for idx, row in enumerate(rows):
        try:
            head = []
            if cfg["system"] is not None:
                head.append({"role": "system", "content": render(cfg["system"], row, idx)})
            final = {"role": "user", "content": render(cfg["user"], row, idx)}
            if icl is None:
                msgs = head + [final]
            else:
                msgs = {}
                for st in icl["setups"]:
                    turns = []
                    for ex in st["examples"]:
                        turns.append({"role": "user", "content": render(cfg["user"], ex["input"], idx)})
                        turns.append({"role": "assistant", "content": ex["output"]})
                    msgs[st["name"]] = head + turns + [final]
            if ev and ev["answer_field"] and ev["type"] in ("exact_match", "contains") \
                    and ev["answer_field"] not in row:
                raise UserError("row %d: missing field '%s' (evaluation.answer_field)" % (idx, ev["answer_field"]))
            if ev and ev["type"] == "script":
                check_template(ev["command_template"], row, idx, "evaluation.command_template")
            if ev and ev["type"] == "llm_judge":
                check_template(ev["judge_system"], row, idx, "evaluation.judge_prompt.system")
                check_template(ev["judge_user"], row, idx, "evaluation.judge_prompt.user")
        except UserError as e:
            raise UserError(prefix + str(e))
        all_msgs.append(msgs)
    return all_msgs


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

LETTER_PATTERNS = [
    # "Answer: B", "answer is (C)", "The correct answer is D"
    re.compile(r"(?i:\banswer)\s*(?:(?i:is)|:|=)?\s*(?:(?i:option)\s*)?[\(\[]?\s*([A-D])(?![A-Za-z0-9'])"),
    # whole response is a letter: "A", "(B)", "C)", "D."
    re.compile(r"^\s*[\(\[]?([A-D])\s*[\)\]\.:]?\s*$"),
    # "(A)" / "[A]"
    re.compile(r"[\(\[]([A-D])[\)\]]"),
    # "B) Paris"
    re.compile(r"(?<![A-Za-z0-9'])([A-D])\)"),
    # standalone uppercase letter
    re.compile(r"(?<![A-Za-z0-9'])([A-D])(?![A-Za-z0-9'])"),
]


def _extract_letter(text):
    for pat in LETTER_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1)
    return None


def extract_answer(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        if not nums:
            return None
        return nums[-1].replace(",", "")
    if method == "first_number":
        nums = NUMBER_RE.findall(text)
        if not nums:
            return None
        return nums[0].replace(",", "")
    if method == "letter":
        return _extract_letter(text)
    if method == "last_line":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else None
    return text


def _to_number(s):
    try:
        return float(str(s).strip().replace(",", ""))
    except (ValueError, TypeError):
        return None


def run_script(command, timeout=SCRIPT_TIMEOUT):
    """Run command in a shell. Returns (exit_code or None on timeout, stdout, stderr)."""
    try:
        proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as e:
        return None, b"", str(e).encode()
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = b"", b""
        return None, out, err


def _score_value(s):
    v = _to_number(s)
    if v is None:
        return None
    if v.is_integer():
        return int(v)
    return v


def evaluate(ev, text, row, ctx=None, idx=0):
    """Return (passed, extracted_answer, extras).

    extras may contain 'judge_score' and 'judge_meta' for llm_judge.
    """
    extras = {}
    if ev is None:
        return None, None, extras
    if ev["type"] == "regex":
        m = ev["pattern"].search(text)
        if not m:
            return False, None, extras
        extracted = m.group(1) if m.re.groups and m.group(1) is not None else m.group(0)
        return True, extracted, extras

    if ev["type"] == "script":
        cmd = render(ev["command_template"], row, idx, response=text,
                     what="evaluation.command_template")
        code, _out, _err = run_script(cmd)
        return (code is not None and code == ev["success_exit_code"]), None, extras

    if ev["type"] == "llm_judge":
        msgs = []
        if ev["judge_system"] is not None:
            msgs.append({"role": "system",
                         "content": render(ev["judge_system"], row, idx, response=text)})
        msgs.append({"role": "user", "content": render(ev["judge_user"], row, idx, response=text)})
        cfg = ctx["cfg"]
        res = call_api(cfg, msgs, ctx["stats"], model=ev["model"], temperature=0.0)
        extras["judge_meta"] = res["meta"]
        extras["judge_score"] = None
        if not res["ok"]:
            return False, None, extras
        raw = extract_answer(res["text"], ev["extract"])
        score = _score_value(raw) if raw is not None else None
        extras["judge_score"] = score
        if score is None:
            return False, raw, extras
        return score >= ev["threshold"], raw, extras

    expected = row.get(ev["answer_field"])
    exp_str = _stringify(expected).strip() if expected is not None else ""
    extracted = extract_answer(text, ev["extract"])

    if ev["type"] == "contains":
        target = extracted if extracted is not None else ""
        return (exp_str in target), extracted, extras

    # exact_match
    if extracted is None:
        return False, None, extras
    if ev["extract"] in ("last_number", "first_number"):
        got = _to_number(extracted)
        want = _to_number(exp_str)
        if want is None:
            exp_num = extract_answer(exp_str, ev["extract"])
            want = _to_number(exp_num) if exp_num is not None else None
        if got is not None and want is not None:
            return math.isclose(got, want, rel_tol=1e-9, abs_tol=1e-9), extracted, extras
        return extracted.strip() == exp_str, extracted, extras
    if ev["extract"] == "letter":
        want = exp_str.strip().upper()
        if len(want) != 1:
            w2 = _extract_letter(exp_str)
            want = w2 if w2 else want
        return extracted == want, extracted, extras
    return extracted.strip() == exp_str, extracted, extras


# --------------------------------------------------------------------------
# API client
# --------------------------------------------------------------------------

class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.api_calls = 0
        self.first_start = None
        self.last_end = None

    def start(self):
        now = time.monotonic()
        with self.lock:
            self.api_calls += 1
            if self.first_start is None or now < self.first_start:
                self.first_start = now
        return now

    def end(self):
        now = time.monotonic()
        with self.lock:
            if self.last_end is None or now > self.last_end:
                self.last_end = now
        return now


class BudgetExceeded(Exception):
    """Raised when a new request would be sent after the budget ran out."""


class CostTracker:
    def __init__(self, budget=None, enabled=False):
        self.lock = threading.Lock()
        self.budget = budget
        self.enabled = enabled or budget is not None
        self.prompt = 0.0
        self.completion = 0.0
        self.exceeded = False

    @property
    def total(self):
        return self.prompt + self.completion

    def add(self, rates, prompt_tokens, completion_tokens):
        if not rates:
            return
        pc = (prompt_tokens or 0) / 1000.0 * rates.get("prompt_cost_per_1k", 0.0)
        cc = (completion_tokens or 0) / 1000.0 * rates.get("completion_cost_per_1k", 0.0)
        with self.lock:
            self.prompt += pc
            self.completion += cc
            if self.budget is not None and self.prompt + self.completion >= self.budget:
                self.exceeded = True

    def check(self):
        if self.exceeded:
            raise BudgetExceeded()

    def summary(self):
        total = self.total
        out = {
            "total": round(total, 6),
            "prompt": round(self.prompt, 6),
            "completion": round(self.completion, 6),
            "budget": self.budget,
            "budget_remaining": (round(max(0.0, self.budget - total), 6)
                                 if self.budget is not None else None),
            "budget_exceeded": bool(self.exceeded),
        }
        return out


WINDOW = 60.0


class Limiter:
    """Sliding-window RPM/TPM limiter with a hard in-flight concurrency cap."""

    def __init__(self, rpm=None, tpm=None, max_concurrent=None, cost=None):
        self.rpm = rpm
        self.tpm = tpm
        self.cost = cost
        self.cond = threading.Condition()
        self.req_times = []      # dispatch timestamps
        self.tok_entries = []    # [timestamp, tokens]
        self.sem = threading.Semaphore(max_concurrent) if max_concurrent else None
        self.local = threading.local()

    def _check_budget(self):
        if self.cost is not None:
            self.cost.check()

    class _Slot:
        def __init__(self, lim):
            self.lim = lim
            self.acquired = False

        def __enter__(self):
            lim = self.lim
            depth = getattr(lim.local, "depth", 0)
            if depth == 0 and lim.sem is not None:
                while not lim.sem.acquire(timeout=0.2):
                    lim._check_budget()
                self.acquired = True
            lim.local.depth = depth + 1
            return self

        def __exit__(self, *exc):
            self.lim.local.depth -= 1
            if self.acquired:
                self.lim.sem.release()
            return False

    def slot(self):
        """Hold one concurrency slot (re-entrant within a thread)."""
        return Limiter._Slot(self)

    def _prune(self, now):
        cutoff = now - WINDOW
        while self.req_times and self.req_times[0] <= cutoff:
            self.req_times.pop(0)
        while self.tok_entries and self.tok_entries[0][0] <= cutoff:
            self.tok_entries.pop(0)

    def acquire(self, est_tokens):
        """Block until RPM and TPM budgets have capacity. Returns a reservation."""
        with self.cond:
            while True:
                self._check_budget()
                now = time.monotonic()
                self._prune(now)
                wait = None
                if self.rpm is not None and len(self.req_times) >= self.rpm:
                    wait = self.req_times[0] + WINDOW - now
                if self.tpm is not None:
                    used = sum(e[1] for e in self.tok_entries)
                    if self.tok_entries and used + est_tokens > self.tpm:
                        # Wait until enough tokens fall out of the window.
                        need = used + est_tokens - self.tpm
                        acc = 0
                        t_w = self.tok_entries[-1][0] + WINDOW - now
                        for e in self.tok_entries:
                            acc += e[1]
                            if acc >= need:
                                t_w = e[0] + WINDOW - now
                                break
                        wait = t_w if wait is None else max(wait, t_w)
                if wait is None:
                    if self.rpm is not None:
                        self.req_times.append(now)
                    entry = None
                    if self.tpm is not None:
                        entry = [now, est_tokens]
                        self.tok_entries.append(entry)
                    return entry
                self.cond.wait(timeout=max(0.005, min(wait, 0.25)))

    def record(self, entry, actual_tokens):
        if entry is None:
            return
        with self.cond:
            entry[1] = max(0, int(actual_tokens or 0))
            self.cond.notify_all()


def count_words(messages):
    n = 0
    for m in messages:
        n += len(_msg_text(m).split())
    return n


def estimate_prompt_tokens(messages):
    return int(math.ceil(count_words(messages) / 0.75))


class TaskStats:
    """Per-task API call counter that also feeds the global Stats."""

    def __init__(self, parent, limiter=None, cost=None, rates=None):
        self.parent = parent
        self.lock = threading.Lock()
        self.api_calls = 0
        self.limiter = limiter
        self.cost = cost
        self.rates = rates

    def start(self):
        with self.lock:
            self.api_calls += 1
        return self.parent.start()

    def end(self):
        return self.parent.end()


# --------------------------------------------------------------------------
# Chat templates (completions mode)
# --------------------------------------------------------------------------

def _tools_prompt(tools):
    lines = ["You have access to the following tools:", "<tools>"]
    for t in tools:
        lines.append(json.dumps({"name": t["name"], "description": t["description"],
                                 "parameters": t["parameters"]}, ensure_ascii=False))
    lines.append("</tools>")
    lines.append("")
    lines.append("To call a tool, respond with one or more blocks of the form:")
    lines.append("<tool_call>")
    lines.append('{"name": "<tool name>", "arguments": {<JSON arguments>}}')
    lines.append("</tool_call>")
    lines.append("Tool results will be provided in <tool_response> blocks. "
                 "When you have the final answer, respond with plain text and no tool calls.")
    return "\n".join(lines)


def _msg_text(m):
    """Content of a message as plain text for prompt rendering."""
    content = m.get("content")
    if content is None:
        content = ""
    if not isinstance(content, str):
        content = _stringify(content)
    role = m.get("role")
    if role == "tool":
        return "<tool_response>\n%s\n</tool_response>" % content
    if role == "assistant" and m.get("tool_calls") and "<tool_call>" not in content:
        blocks = []
        for tc in m["tool_calls"]:
            fn = tc.get("function") or {}
            a = fn.get("arguments")
            try:
                a = json.loads(a) if isinstance(a, str) else a
            except ValueError:
                pass
            blocks.append("<tool_call>\n%s\n</tool_call>" % json.dumps(
                {"name": fn.get("name"), "arguments": a}, ensure_ascii=False))
        content = (content + "\n" if content else "") + "\n".join(blocks)
    return content


def _merge_tool_msgs(messages):
    """Collapse consecutive tool messages into one (for templates that need it)."""
    out = []
    for m in messages:
        if m.get("role") == "tool" and out and out[-1].get("role") == "tool":
            out[-1] = {"role": "tool", "content": out[-1]["content"] + "\n" + _msg_text(m)}
        elif m.get("role") == "tool":
            out.append({"role": "tool", "content": _msg_text(m)})
        else:
            out.append({"role": m.get("role"), "content": _msg_text(m)})
    return out


def render_chat_template(template, messages, tools=None):
    msgs = [dict(m) for m in messages]
    if tools:
        tp = _tools_prompt(tools)
        if msgs and msgs[0].get("role") == "system":
            sys_c = msgs[0].get("content") or ""
            msgs[0] = {"role": "system", "content": (sys_c + "\n\n" + tp) if sys_c else tp}
        else:
            msgs.insert(0, {"role": "system", "content": tp})

    if template == "chatml":
        parts = []
        for m in msgs:
            parts.append("<|im_start|>%s\n%s<|im_end|>\n" % (m.get("role"), _msg_text(m)))
        parts.append("<|im_start|>assistant\n")
        return "".join(parts)

    if template == "llama3":
        parts = ["<|begin_of_text|>"]
        for m in msgs:
            role = m.get("role")
            if role == "tool":
                role = "ipython"
            parts.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>" % (role, _msg_text(m)))
        parts.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(parts)

    if template == "zephyr":
        parts = []
        for m in msgs:
            parts.append("<|%s|>\n%s</s>\n" % (m.get("role"), _msg_text(m)))
        parts.append("<|assistant|>\n")
        return "".join(parts)

    if template == "mistral":
        msgs = _merge_tool_msgs(msgs)
        system = None
        if msgs and msgs[0]["role"] == "system":
            system = msgs[0]["content"]
            msgs = msgs[1:]
        out = ""
        first_user = True
        for m in msgs:
            role = m["role"]
            c = m["content"]
            if role in ("user", "system"):
                if first_user and system is not None:
                    c = system + "\n\n" + c
                first_user = False
                out += "[INST] %s [/INST]" % c
            elif role == "tool":
                out += "[TOOL_RESULTS] %s [/TOOL_RESULTS]" % c
            else:  # assistant
                out += " %s</s>" % c
        if first_user and system is not None:
            out = "[INST] %s [/INST]" % system + out
        return out

    raise UserError("unknown chat template %r" % template)


TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def parse_text_tool_calls(text):
    calls = []
    for i, m in enumerate(TOOL_CALL_RE.finditer(text or "")):
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("name"), str):
            continue
        a = obj.get("arguments", obj.get("parameters", {}))
        if a is None:
            a = {}
        calls.append({
            "id": "call_%d" % i,
            "type": "function",
            "function": {"name": obj["name"],
                         "arguments": a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)},
        })
    return calls


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------

def call_api(cfg, messages, stats, model=None, temperature=None, tools=None):
    """Perform one logical generation with retries.

    Returns dict with keys: ok, text, meta, tool_calls.
    """
    model = model or cfg["model"]
    if temperature is None:
        temperature = cfg["temperature"]
    completions = cfg.get("api_type") == "completions"
    if completions:
        url = cfg["api_url"] + "/v1/completions"
        payload_obj = {
            "model": model,
            "prompt": render_chat_template(cfg.get("chat_template") or "chatml", messages, tools),
            "temperature": temperature,
            "max_tokens": cfg["max_tokens"],
        }
    else:
        url = cfg["api_url"] + "/v1/chat/completions"
        payload_obj = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": cfg["max_tokens"],
        }
        if tools:
            payload_obj["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"],
                "parameters": t["parameters"]}} for t in tools]
    body = json.dumps(payload_obj).encode("utf-8")
    limiter = getattr(stats, "limiter", None)
    if limiter is None:
        return _call_api_inner(stats, url, body, model, completions, tools, None, 0)
    if completions:
        est = int(math.ceil(len(payload_obj["prompt"].split()) / 0.75))
    else:
        est = estimate_prompt_tokens(messages)
    est += cfg["max_tokens"]
    with limiter.slot():
        return _call_api_inner(stats, url, body, model, completions, tools, limiter, est)


def _call_api_inner(stats, url, body, model, completions, tools, limiter, est):
    last_meta = None
    cost = getattr(stats, "cost", None)
    for attempt in range(MAX_REQUEST_TRIES):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json"})
        entry = None
        if limiter is not None:
            entry = limiter.acquire(est)
        elif cost is not None:
            cost.check()
        t0 = stats.start()
        actual = 0
        retryable = False
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                payload = resp.read()
            t1 = stats.end()
            data = json.loads(payload.decode("utf-8"))
            choice = (data.get("choices") or [{}])[0]
            tool_calls = []
            if completions:
                text = choice.get("text")
                if text is None:
                    text = ""
                if tools:
                    tool_calls = parse_text_tool_calls(text)
            else:
                msg = choice.get("message") or {}
                text = msg.get("content")
                if tools and isinstance(msg.get("tool_calls"), list):
                    tool_calls = [tc for tc in msg["tool_calls"] if isinstance(tc, dict)]
                if text is None:
                    text = ""
            usage = data.get("usage") or {}
            meta = {
                "model": data.get("model") or model,
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "latency_ms": int(round((t1 - t0) * 1000)),
                "finish_reason": choice.get("finish_reason"),
            }
            actual = meta["prompt_tokens"] + meta["completion_tokens"]
            if limiter is not None:
                limiter.record(entry, actual)
            if cost is not None:
                cost.add(stats.rates, meta["prompt_tokens"], meta["completion_tokens"])
            return {"ok": True, "text": text, "meta": meta, "tool_calls": tool_calls}
        except urllib.error.HTTPError as e:
            t1 = stats.end()
            try:
                e.read()
            except Exception:
                pass
            retryable = 500 <= e.code < 600
            err = "HTTP %d" % e.code
        except (urllib.error.URLError, OSError, ValueError, AttributeError, TypeError) as e:
            t1 = stats.end()
            retryable = True
            err = str(e) or e.__class__.__name__
        last_meta = {
            "model": model,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": int(round((t1 - t0) * 1000)),
            "finish_reason": None,
            "error": err,
        }
        if limiter is not None:
            limiter.record(entry, 0)
        if not retryable:
            break
        if attempt < MAX_REQUEST_TRIES - 1:
            time.sleep(min(0.25 * (2 ** attempt), 2.0))
    return {"ok": False, "text": None, "meta": last_meta, "tool_calls": []}


# --------------------------------------------------------------------------
# Tools / agentic loop
# --------------------------------------------------------------------------

def _decode(b):
    if isinstance(b, bytes):
        return b.decode("utf-8", errors="replace")
    return b or ""


def run_tool(tool, args):
    h = tool["handler"]
    if h["type"] == "echo":
        return json.dumps(args, ensure_ascii=False)
    if h["type"] == "static_map":
        key = h.get("key")
        val = None
        if isinstance(args, dict):
            if key is not None and key in args:
                val = args[key]
            elif key is None and args:
                val = next(iter(args.values()))
        if val is None:
            return _stringify(h["default"])
        k = val if isinstance(val, str) else _stringify(val)
        if k in h["mapping"]:
            return _stringify(h["mapping"][k])
        return _stringify(h["default"])
    # script
    val = args.get(h["arg_field"]) if isinstance(args, dict) else None
    if val is None:
        val = ""
    arg = val if isinstance(val, str) else _stringify(val)
    try:
        proc = subprocess.Popen(h["argv"] + [arg], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as e:
        return "ERROR: %s" % e
    try:
        out, err = proc.communicate(timeout=h["timeout"])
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
        return "ERROR: timeout after %s seconds" % h["timeout"]
    if proc.returncode != 0:
        msg = _decode(err).strip() or ("exit code %d" % proc.returncode)
        return "ERROR: %s" % msg
    return _decode(out)


def run_agentic(cfg, messages, stats):
    """Run one agentic loop. Returns dict: text (or None), iterations, tool_calls, meta, ok."""
    limiter = getattr(stats, "limiter", None)
    if limiter is None:
        return _run_agentic(cfg, messages, stats)
    with limiter.slot():
        return _run_agentic(cfg, messages, stats)


def _run_agentic(cfg, messages, stats):
    tools = cfg["tools"]
    by_name = {t["name"]: t for t in tools}
    conv = [dict(m) for m in messages]
    completions = cfg.get("api_type") == "completions"
    details = []
    records = []
    text = None
    finish = "max_iterations"
    error = None
    model = cfg["model"]
    t_start = time.monotonic()
    iteration = 0
    while iteration < cfg["max_iterations"]:
        res = call_api(cfg, conv, stats, tools=tools or None)
        iteration += 1
        m = res["meta"] or {}
        if m.get("model"):
            model = m["model"]
        d = {
            "prompt_tokens": m.get("prompt_tokens", 0),
            "completion_tokens": m.get("completion_tokens", 0),
            "total_tokens": m.get("total_tokens", 0),
            "latency_ms": m.get("latency_ms", 0),
            "finish_reason": m.get("finish_reason"),
        }
        if not res["ok"]:
            d["error"] = m.get("error")
            details.append(d)
            finish = None
            error = m.get("error")
            break
        details.append(d)
        calls = res["tool_calls"]
        if not calls:
            text = res["text"]
            finish = "stop"
            break
        if completions:
            conv.append({"role": "assistant", "content": res["text"]})
        else:
            conv.append({"role": "assistant", "content": res["text"] or None, "tool_calls": calls})
        for j, tc in enumerate(calls):
            fn = tc.get("function") or {}
            name = fn.get("name")
            raw = fn.get("arguments")
            args_ok = True
            if isinstance(raw, str):
                try:
                    args = json.loads(raw) if raw.strip() else {}
                except ValueError:
                    args, args_ok = raw, False
            elif raw is None:
                args = {}
            else:
                args = raw
            tool = by_name.get(name)
            if tool is None:
                result = "ERROR: unknown tool '%s'" % name
            elif not args_ok:
                result = "ERROR: invalid JSON arguments"
            else:
                try:
                    result = run_tool(tool, args)
                except Exception as e:  # pragma: no cover
                    result = "ERROR: %s" % e
            records.append({"iteration": iteration, "tool": name, "args": args, "result": result})
            tm = {"role": "tool", "tool_call_id": tc.get("id") or ("call_%d_%d" % (iteration, j)),
                  "content": result}
            if not completions:
                tm["name"] = name
            conv.append(tm)
    latency = int(round((time.monotonic() - t_start) * 1000))
    meta = {
        "model": model,
        "total_prompt_tokens": sum(d["prompt_tokens"] for d in details),
        "total_completion_tokens": sum(d["completion_tokens"] for d in details),
        "total_tokens": sum(d["total_tokens"] for d in details),
        "latency_ms": latency,
        "finish_reason": finish,
        "iterations_detail": details,
    }
    if error is not None:
        meta["error"] = error
    return {"ok": text is not None, "text": text, "iterations": iteration,
            "tool_calls": records, "meta": meta}


def _attach(meta, extras):
    if "judge_meta" in extras and meta is not None:
        meta = dict(meta)
        meta["judge_meta"] = extras["judge_meta"]
    return meta


def _apply_schema(cfg, text):
    """Return (ok, value_for_output, error). Without a schema, value is the raw text."""
    schema = cfg.get("output_schema")
    if schema is None:
        return True, text, None
    return check_output_schema(schema, text)


def process_row(cfg, row, messages, stats, idx=0):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    is_judge = ev is not None and ev["type"] == "llm_judge"
    has_schema = cfg.get("output_schema") is not None
    ctx = {"cfg": cfg, "stats": stats}

    def make_result(passed, extracted, attempts, judge_score):
        r = {"passed": passed, "extracted_answer": extracted, "attempts": attempts}
        if is_judge:
            r["judge_score"] = judge_score
        return r

    if cfg["list_mode"]:
        return process_row_multi(cfg, row, messages, stats, idx)

    if cfg["scheme"] != "rejection":
        agentic = cfg["scheme"] == "agentic"
        res = run_agentic(cfg, messages, stats) if agentic else call_api(cfg, messages, stats)

        def finish(r):
            if agentic:
                r["iterations"] = res["iterations"]
                r["tool_calls"] = res["tool_calls"]
            return r

        if not res["ok"]:
            return {"input": row, "output": None,
                    "result": finish(make_result(False, None, 1, None)), "meta": res["meta"]}
        ok, value, err = _apply_schema(cfg, res["text"])
        if not ok:
            r = make_result(False, None, 1, None)
            r["schema_valid"] = False
            r["schema_error"] = err
            return {"input": row, "output": None, "result": finish(r), "meta": res["meta"]}
        passed, extracted, extras = evaluate(ev, res["text"], row, ctx, idx)
        if has_schema and passed is None:
            passed = True
        r = make_result(passed, extracted, 1, extras.get("judge_score"))
        if has_schema:
            r["schema_valid"] = True
        return {"input": row, "output": {of: value}, "result": finish(r),
                "meta": _attach(res["meta"], extras)}

    metas = []
    output = None
    passed = False
    extracted = None
    judge_score = None
    schema_valid = None
    schema_error = None
    for _ in range(cfg["n"]):
        try:
            res = call_api(cfg, messages, stats)
        except BudgetExceeded:
            if not metas:
                raise
            break
        if not res["ok"]:
            metas.append(res["meta"])
            # Request failed after all retries: the row is failed.
            break
        ok, value, err = _apply_schema(cfg, res["text"])
        if has_schema:
            schema_valid, schema_error = ok, err
        if not ok:
            metas.append(res["meta"])
            continue
        try:
            p, x, extras = evaluate(ev, res["text"], row, ctx, idx)
        except BudgetExceeded:
            metas.append(res["meta"])
            break
        if ev is None:
            p = True
        metas.append(_attach(res["meta"], extras))
        if "judge_score" in extras:
            judge_score = extras["judge_score"]
        if p:
            output = {of: value}
            passed = True
            extracted = x
            break
    r = make_result(passed, extracted, len(metas), judge_score)
    if has_schema and schema_valid is not None:
        r["schema_valid"] = schema_valid
        if not schema_valid:
            r["schema_error"] = schema_error
    return {
        "input": row, "output": output,
        "result": r,
        "meta": metas[0] if len(metas) == 1 else metas,
    }


def _select_setup(icl, attempt, rng):
    setups = icl["setups"]
    if icl["strategy"] == "random":
        return setups[rng.randrange(len(setups))]["name"]
    if icl["strategy"] == "round_robin":
        return setups[attempt % len(setups)]["name"]
    return setups[0]["name"]


def process_row_multi(cfg, row, messages, stats, idx=0):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    icl = cfg["icl"]
    ns = cfg["num_solutions"]
    scheme = cfg["scheme"]
    has_schema = cfg.get("output_schema") is not None
    ctx = {"cfg": cfg, "stats": stats}
    rng = random.Random()

    outputs = []
    metas = []
    n_passed = 0
    n_failed = 0

    if scheme == "greedy":
        if icl is not None and ns > 1:
            plan = [st["name"] for st in icl["setups"][:ns]]
        else:
            plan = [_select_setup(icl, 0, rng) if icl is not None else None]
        max_attempts = len(plan)
    elif scheme in ("sample", "agentic"):
        plan = None
        max_attempts = ns
    else:
        plan = None
        max_attempts = cfg["max_attempts"]

    attempt = 0
    while attempt < max_attempts:
        if scheme == "rejection" and n_passed >= ns:
            break
        if plan is not None:
            setup = plan[attempt]
        elif icl is not None:
            setup = _select_setup(icl, attempt, rng)
        else:
            setup = None
        attempt += 1
        msgs = messages[setup] if icl is not None else messages
        try:
            if scheme == "agentic":
                res = run_agentic(cfg, msgs, stats)
            else:
                res = call_api(cfg, msgs, stats)
        except BudgetExceeded:
            if not metas:
                raise
            break
        if not res["ok"]:
            meta = dict(res["meta"] or {})
            meta["icl_setup"] = setup
            meta["evaluation_passed"] = False if (ev is not None or has_schema) else None
            if scheme == "agentic":
                meta["iterations"] = res["iterations"]
                meta["tool_calls"] = res["tool_calls"]
            metas.append(meta)
            n_failed += 1
            continue
        ok, value, err = _apply_schema(cfg, res["text"])
        interrupted = False
        if not ok:
            p, extras = False, {}
        else:
            try:
                p, _x, extras = evaluate(ev, res["text"], row, ctx, idx)
            except BudgetExceeded:
                p, extras, interrupted = False, {}, True
            if has_schema and p is None:
                p = True
        meta = dict(_attach(res["meta"], extras))
        meta["icl_setup"] = setup
        meta["evaluation_passed"] = p
        if has_schema:
            meta["schema_valid"] = ok
            if not ok:
                meta["schema_error"] = err
        if scheme == "agentic":
            meta["iterations"] = res["iterations"]
            meta["tool_calls"] = res["tool_calls"]
        metas.append(meta)
        if interrupted:
            break
        item = {of: value if ok else None, "icl_setup": setup}
        if has_schema:
            item["schema_valid"] = ok
            if not ok:
                item["schema_error"] = err
        if ev is None and not has_schema:
            outputs.append(item)
            n_passed += 1
        elif scheme == "rejection":
            if p:
                outputs.append(item)
                n_passed += 1
            else:
                n_failed += 1
        else:
            outputs.append(item)
            if p:
                n_passed += 1
            else:
                n_failed += 1

    return {
        "input": row,
        "output": outputs,
        "result": {"passed": n_passed, "failed": n_failed, "attempts": len(metas)},
        "meta": metas,
    }


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def _row_passed(r):
    if isinstance(r["output"], list):
        return r["result"]["passed"] > 0
    return r["output"] is not None and r["result"]["passed"] is not False


def _row_solutions(r):
    if isinstance(r["output"], list):
        return len(r["output"])
    return 1 if r["output"] is not None else 0


def _resolve_inputs(args, multi, tasks):
    """Return {task_name: input_path}."""
    names = [n for n, _ in tasks]
    inputs = args.input or []
    if inputs and args.input_dir:
        raise UserError("--input and --input-dir cannot be combined")
    if not inputs and not args.input_dir:
        raise UserError("an input is required (--input or --input-dir)")
    if args.input_dir:
        if not os.path.isdir(args.input_dir):
            raise UserError("input directory not found: %s" % args.input_dir)
        return {n: os.path.join(args.input_dir, n + ".jsonl") for n in names}

    if not multi:
        name = names[0]
        if len(inputs) != 1:
            raise UserError("single-task configs take exactly one --input")
        spec = inputs[0]
        if "=" in spec and not os.path.exists(spec):
            k, v = spec.split("=", 1)
            if k == name:
                return {name: v}
        return {name: spec}

    mapping = {}
    for spec in inputs:
        if "=" not in spec:
            raise UserError("multi-task configs require --input <task>=<path> (got %r)" % spec)
        k, v = spec.split("=", 1)
        k = k.strip()
        if not k or not v:
            raise UserError("invalid --input mapping %r (expected <task>=<path>)" % spec)
        mapping[k] = v
    out = {}
    for n in names:
        if n not in mapping:
            raise UserError("no input provided for task '%s' (use --input %s=<path>)" % (n, n))
        out[n] = mapping[n]
    return out


def _row_complete(cfg, obj):
    """Whether a previously written output row can be skipped on resume."""
    if not isinstance(obj, dict) or not isinstance(obj.get("result"), dict):
        return False
    res = obj["result"]
    ns = cfg["num_solutions"]
    if isinstance(obj.get("output"), list) or cfg["list_mode"]:
        if cfg["scheme"] == "rejection" or ns > 1:
            want = ns
            if cfg["scheme"] == "greedy" and cfg.get("icl") is not None:
                want = min(ns, len(cfg["icl"]["setups"]))
            p = res.get("passed")
            return _is_int(p) and p >= want
        return True
    if cfg["scheme"] == "rejection":
        return obj.get("output") is not None and res.get("passed") is not False
    return True


def _prepare_resume(path, cfg):
    """Truncate the output file to its leading complete rows; return their count."""
    if not os.path.isfile(path):
        return 0
    keep = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    break
                if not _row_complete(cfg, obj):
                    break
                keep.append(line if line.endswith("\n") else line + "\n")
    except (OSError, UnicodeDecodeError) as e:
        raise UserError("cannot read existing output file %s: %s" % (path, e))
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(keep)
    except OSError as e:
        raise UserError("cannot rewrite output file %s: %s" % (path, e))
    return len(keep)


def _prompt_words(msgs):
    if isinstance(msgs, dict):
        if not msgs:
            return 0
        return sum(count_words(m) for m in msgs.values()) / float(len(msgs))
    return count_words(msgs)


def _avg_attempts(cfg):
    if cfg["scheme"] == "rejection":
        return cfg["n"] if not cfg["list_mode"] else cfg["max_attempts"]
    if cfg["list_mode"]:
        if cfg["scheme"] == "greedy":
            icl = cfg.get("icl")
            if icl is not None and cfg["num_solutions"] > 1:
                return min(cfg["num_solutions"], len(icl["setups"]))
            return 1
        return cfg["num_solutions"]
    return 1


def _num(x, nd):
    v = round(x, nd)
    if nd == 0:
        return int(v)
    return v


def dry_run(prepared, cost_enabled):
    tasks_out = {}
    total_inputs = 0
    total_tokens = 0
    total_cost = 0.0
    minutes = 0.0
    have_time = False
    for name, cfg, rows, msgs in prepared:
        n = len(rows)
        attempts = _avg_attempts(cfg)
        avg_words = (sum(_prompt_words(m) for m in msgs) / float(n)) if n else 0.0
        est_prompt = int(round(avg_words * 1.33 * n * attempts))
        est_completion = int(n * attempts * cfg["max_tokens"])
        est_total = est_prompt + est_completion
        entry = {
            "inputs": n,
            "est_prompt_tokens": est_prompt,
            "est_completion_tokens": est_completion,
            "est_total_tokens": est_total,
        }
        if cost_enabled:
            rates = cfg.get("cost") or {}
            c = (est_prompt / 1000.0 * rates.get("prompt_cost_per_1k", 0.0)
                 + est_completion / 1000.0 * rates.get("completion_cost_per_1k", 0.0))
            entry["est_cost"] = round(c, 4)
            total_cost += c
        if cfg["rpm"]:
            minutes += n * attempts / float(cfg["rpm"])
            have_time = True
        tasks_out[name] = entry
        total_inputs += n
        total_tokens += est_total
    out = {"tasks": tasks_out, "total_inputs": total_inputs, "est_total_tokens": total_tokens}
    if cost_enabled:
        out["est_total_cost"] = round(total_cost, 4)
    out["est_time_minutes"] = round(minutes, 1) if have_time else 0.0
    return out


class Progress:
    def __init__(self, total, show_eval, cost, stats, interval=5.0):
        self.total = total
        self.show_eval = show_eval
        self.cost = cost
        self.stats = stats
        self.interval = interval
        self.lock = threading.Lock()
        self.done = 0
        self.passed = 0
        self.failed = 0
        self.t0 = time.monotonic()
        self.last_print = self.t0
        self.last_bucket = 0
        self.stop_ev = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self.thread.start()

    def _line(self):
        now = time.monotonic()
        elapsed = now - self.t0
        pct = int(self.done * 100 / self.total) if self.total else 100
        parts = ["[%d/%d] %d%% complete" % (self.done, self.total, pct)]
        if self.show_eval:
            parts.append("%d passed, %d failed" % (self.passed, self.failed))
        rpm = (self.stats.api_calls / elapsed * 60.0) if elapsed > 0 else 0.0
        parts.append("%.1f rpm" % rpm)
        if self.cost is not None and self.cost.enabled:
            parts.append("$%.2f spent" % self.cost.total)
        if self.done > 0:
            eta = elapsed / self.done * (self.total - self.done)
            parts.append("ETA: %ds" % int(round(eta)))
        else:
            parts.append("ETA: --")
        return " | ".join(parts)

    def _emit(self):
        self.last_print = time.monotonic()
        try:
            sys.stderr.write(self._line() + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    def update(self, passed):
        with self.lock:
            self.done += 1
            if passed is True:
                self.passed += 1
            elif passed is False:
                self.failed += 1
            bucket = (self.done * 10) // self.total if self.total else 10
            if bucket > self.last_bucket:
                self.last_bucket = bucket
                self._emit()

    def _loop(self):
        while not self.stop_ev.wait(0.25):
            with self.lock:
                if time.monotonic() - self.last_print >= self.interval:
                    self._emit()

    def stop(self):
        self.stop_ev.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1.0)


def cmd_run(args):
    multi, tasks = load_config(args.config, args)
    if not multi and args.task:
        name = tasks[0][0]
        for t in args.task:
            if t != name:
                raise UserError("unknown task '%s' (available: %s)" % (t, name))
    if not tasks:
        raise UserError("no tasks selected")
    paths = _resolve_inputs(args, multi, tasks)

    prepared = []  # (name, cfg, rows, msgs)
    for name, cfg in tasks:
        try:
            rows = load_input(paths[name])
        except UserError as e:
            raise UserError(("task '%s': " % name if multi else "") + str(e))
        check_icl_templates(cfg, name if multi else None)
        msgs = build_messages(cfg, rows, name if multi else None)
        prepared.append((name, cfg, rows, msgs))

    if args.budget is not None and (not math.isfinite(args.budget) or args.budget < 0):
        raise UserError("--budget must be a non-negative number")
    cost_enabled = args.budget is not None or any(cfg.get("cost") is not None for _, cfg, _, _ in prepared)
    budget = args.budget
    if budget is None:
        budgets = [cfg["cost"]["budget"] for _, cfg, _, _ in prepared
                   if cfg.get("cost") and cfg["cost"].get("budget") is not None]
        budget = min(budgets) if budgets else None

    if args.dry_run:
        print(json.dumps(dry_run(prepared, cost_enabled)))
        return 0

    if not args.output:
        raise UserError("--output is required")

    # Resume / open outputs
    out_paths = {}
    if multi:
        out_dir = args.output
        if os.path.exists(out_dir) and not os.path.isdir(out_dir):
            raise UserError("--output must be a directory for multi-task configs: %s" % out_dir)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            raise UserError("cannot create output directory %s: %s" % (out_dir, e))
        for name, _, _, _ in prepared:
            out_paths[name] = os.path.join(out_dir, name + ".jsonl")
    else:
        if os.path.isdir(args.output):
            raise UserError("--output must be a file path for single-task configs: %s" % args.output)
        out_paths[prepared[0][0]] = args.output

    skip = {name: 0 for name, _, _, _ in prepared}
    if args.resume:
        for name, cfg, rows, _ in prepared:
            skip[name] = min(_prepare_resume(out_paths[name], cfg), len(rows))

    out_files = {}
    try:
        for name, _, _, _ in prepared:
            p = out_paths[name]
            try:
                out_files[name] = open(p, "a" if args.resume else "w", encoding="utf-8")
            except OSError as e:
                raise UserError("cannot open output file %s: %s" % (p, e))
    except UserError:
        for f in out_files.values():
            f.close()
        raise

    stats = Stats()
    cost = CostTracker(budget=budget, enabled=cost_enabled)
    task_stats = {}
    workers = {}
    for name, cfg, rows, _ in prepared:
        lim = Limiter(cfg["rpm"], cfg["tpm"], cfg["max_concurrent"], cost)
        task_stats[name] = TaskStats(stats, lim, cost, cfg.get("cost"))
        pending = max(1, len(rows) - skip[name])
        if cfg["max_concurrent"]:
            w = cfg["max_concurrent"]
        else:
            w = cfg["rpm"] or 256
        workers[name] = max(1, min(pending, w, 256))

    total_new = sum(len(rows) - skip[name] for name, _, rows, _ in prepared)
    show_eval = any(cfg["evaluation"] is not None or cfg.get("output_schema") is not None
                    for _, cfg, _, _ in prepared)
    progress = Progress(total_new, show_eval, cost, stats) if args.progress else None

    def work(name, cfg, row, msg, i):
        try:
            r = process_row(cfg, row, msg, task_stats[name], i)
        except BudgetExceeded:
            r = None
        if r is not None and progress is not None:
            progress.update(_row_passed(r) if show_eval else None)
        return r

    futures = {name: [] for name, _, _, _ in prepared}
    results = {name: [] for name, _, _, _ in prepared}
    pools = {name: ThreadPoolExecutor(max_workers=workers[name]) for name, _, _, _ in prepared}
    if progress is not None:
        progress.start()
    try:
        maxlen = max((len(p[2]) for p in prepared), default=0)
        for i in range(maxlen):
            for name, cfg, rows, msgs in prepared:
                if skip[name] <= i < len(rows):
                    futures[name].append(pools[name].submit(work, name, cfg, rows[i], msgs[i], i))
        for name, _, _, _ in prepared:
            f = out_files[name]
            stopped = False
            for fut in futures[name]:
                r = fut.result()
                if r is None:
                    stopped = True
                if stopped:
                    continue
                results[name].append(r)
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                f.flush()
    finally:
        for p in pools.values():
            p.shutdown(wait=True)
        if progress is not None:
            progress.stop()
        for f in out_files.values():
            f.close()

    all_results = [r for name, _, _, _ in prepared for r in results[name]]
    passed = sum(1 for r in all_results if _row_passed(r))
    failed = len(all_results) - passed
    pt = ct = 0
    for r in all_results:
        metas = r["meta"] if isinstance(r["meta"], list) else [r["meta"]]
        for m in metas:
            if m:
                pt += m.get("prompt_tokens") or m.get("total_prompt_tokens") or 0
                ct += m.get("completion_tokens") or m.get("total_completion_tokens") or 0
                jm = m.get("judge_meta")
                if jm:
                    pt += jm.get("prompt_tokens") or 0
                    ct += jm.get("completion_tokens") or 0
    if stats.first_start is not None and stats.last_end is not None:
        elapsed = max(0.0, stats.last_end - stats.first_start)
    else:
        elapsed = 0.0
    throughput = (stats.api_calls / elapsed * 60.0) if elapsed > 0 else 0.0
    per_task = {}
    for name, _, _, _ in prepared:
        rs = results[name]
        tp = sum(1 for r in rs if _row_passed(r))
        sols = sum(_row_solutions(r) for r in rs)
        per_task[name] = {
            "total": len(rs),
            "passed": tp,
            "failed": len(rs) - tp,
            "total_solutions": sols,
            "avg_solutions_per_input": round(sols / len(rs), 2) if rs else 0.0,
            "total_api_calls": task_stats[name].api_calls,
        }
        if args.resume:
            per_task[name]["resumed_from"] = skip[name]
    summary = {"total": len(all_results)}
    if args.resume:
        summary["resumed_from"] = sum(skip.values())
    summary.update({
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
        "tasks": per_task,
    })
    if cost_enabled:
        summary["cost"] = cost.summary()
    print(json.dumps(summary))
    return 0


def main(argv=None):
    parser = ArgParser(prog="rejector")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run a task")
    run.error = parser.error
    run.add_argument("--config", required=True)
    run.add_argument("--input", action="append")
    run.add_argument("--input-dir", dest="input_dir")
    run.add_argument("--output")
    run.add_argument("--task", action="append")
    run.add_argument("--api-url", dest="api_url")
    run.add_argument("--model")
    run.add_argument("--eval-model", dest="eval_model")
    run.add_argument("--rpm", type=int)
    run.add_argument("--tpm", type=int)
    run.add_argument("--max-concurrent", dest="max_concurrent", type=int)
    run.add_argument("--budget", type=float)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--dry-run", dest="dry_run", action="store_true")
    run.add_argument("--progress", action="store_true")
    run.add_argument("--max-tokens", dest="max_tokens", type=int)
    run.add_argument("--scheme", choices=SCHEMES)
    run.add_argument("--temperature", type=float)
    run.add_argument("--n", type=int)
    run.add_argument("--num-solutions", dest="num_solutions", type=int)
    run.add_argument("--icl-strategy", dest="icl_strategy", choices=ICL_STRATEGIES)
    run.add_argument("--icl-k", dest="icl_k", type=int)
    run.add_argument("--api-type", dest="api_type", choices=API_TYPES)
    run.add_argument("--chat-template", dest="chat_template", choices=CHAT_TEMPLATES)
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.error("a command is required (run)")
    try:
        return cmd_run(args)
    except UserError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
