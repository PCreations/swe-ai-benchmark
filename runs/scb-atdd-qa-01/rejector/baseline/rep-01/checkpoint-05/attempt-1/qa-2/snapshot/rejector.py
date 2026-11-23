#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import collections
import json
import math
import os
import random
import re
import shlex
import signal
import string
import subprocess
import sys
import threading
import time
import http.client
import urllib.error
import urllib.parse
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
TOOL_TIMEOUT = 5
EVAL_TYPES = ("exact_match", "contains", "regex", "llm_judge", "script")
EXTRACTS = ("last_number", "last_line", "full", "letter", "first_number")
RESPONSE_KEY = "__response__"
SCRIPT_TIMEOUT = 10
MAX_HTTP_TRIES = 3
HTTP_TIMEOUT = 600


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def template_fields(template, where):
    fields = []
    try:
        for _, field, _, _ in string.Formatter().parse(template):
            if field is None:
                continue
            if field == "":
                raise ConfigError("%s: positional placeholder '{}' is not supported" % where)
            name = re.split(r"[.\[]", field, 1)[0]
            if name not in fields:
                fields.append(name)
    except ValueError as e:
        raise ConfigError("%s: invalid template: %s" % (where, e))
    return fields


def _read_yaml(path):
    if yaml is None:
        raise ConfigError("PyYAML is required (pip install -r requirements.txt)")
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config: %s" % e)

    return raw


def parse_task(task, args, name, P, base_dir="."):
    """Parse one (merged) task mapping. P is the error-message prefix."""
    cfg = {}
    cfg["name"] = name

    # Simple top-level fields with overrides
    api_url = args.api_url if args.api_url is not None else task.get("api_url")
    if not isinstance(api_url, str) or not api_url.strip():
        raise ConfigError(P + ".api_url is required and must be a non-empty string")
    cfg["api_url"] = api_url.strip().rstrip("/")

    model = args.model if args.model is not None else task.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ConfigError(P + ".model is required and must be a non-empty string")
    cfg["model"] = model

    rl = task.get("rate_limits")
    if rl is None:
        rl = {}
    if not isinstance(rl, dict):
        raise ConfigError(P + ".rate_limits must be a mapping")
    if args.rpm is not None:
        rpm = args.rpm
    elif rl.get("rpm") is not None:
        rpm = rl.get("rpm")
    else:
        rpm = task.get("rpm")
    if rpm is not None and (not _is_number(rpm) or rpm <= 0):
        raise ConfigError(P + ".rate_limits.rpm must be a positive number")
    cfg["rpm"] = rpm
    tpm = getattr(args, "tpm", None)
    if tpm is None:
        tpm = rl.get("tpm")
    if tpm is not None and (not _is_number(tpm) or tpm <= 0):
        raise ConfigError(P + ".rate_limits.tpm must be a positive number")
    cfg["tpm"] = tpm
    mc = getattr(args, "max_concurrent", None)
    if mc is None:
        mc = rl.get("max_concurrent")
    if mc is not None and (not _is_int(mc) or mc < 1):
        raise ConfigError(P + ".rate_limits.max_concurrent must be a positive integer")
    cfg["max_concurrent"] = mc

    # Cost
    cost = task.get("cost")
    cli_budget = getattr(args, "budget", None)
    if cost is not None and not isinstance(cost, dict):
        raise ConfigError(P + ".cost must be a mapping")
    if cost is None and cli_budget is None:
        cfg["cost"] = None
    else:
        cost = cost or {}
        cc = {}
        for key in ("prompt_cost_per_1k", "completion_cost_per_1k"):
            v = cost.get(key, 0.0)
            if v is None:
                v = 0.0
            if not _is_number(v) or v < 0:
                raise ConfigError(P + ".cost.%s must be a non-negative number" % key)
            cc[key] = float(v)
        budget = cli_budget if cli_budget is not None else cost.get("budget")
        if budget is not None and (not _is_number(budget) or budget < 0):
            raise ConfigError(P + ".cost.budget must be a non-negative number")
        cc["budget"] = float(budget) if budget is not None else None
        cfg["cost"] = cc

    # Structured output
    schema = task.get("output_schema")
    if schema is not None and not isinstance(schema, dict):
        raise ConfigError(P + ".output_schema must be a mapping")
    if schema is not None:
        _check_schema_def(schema, P + ".output_schema")
    cfg["output_schema"] = schema

    # Prompt
    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise ConfigError(P + ".prompt is required and must be a mapping")
    system = prompt.get("system")
    user = prompt.get("user")
    if system is not None and not isinstance(system, str):
        raise ConfigError(P + ".prompt.system must be a string")
    if not isinstance(user, str):
        raise ConfigError(P + ".prompt.user is required and must be a string")
    cfg["system"] = system
    cfg["user"] = user
    fields = []
    if system is not None:
        fields += template_fields(system, P + ".prompt.system")
    for f in template_fields(user, P + ".prompt.user"):
        if f not in fields:
            fields.append(f)
    cfg["template_fields"] = fields

    # Generation
    gen = task.get("generation")
    if gen is None:
        gen = {}
    if not isinstance(gen, dict):
        raise ConfigError(P + ".generation must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError(P + ".generation.scheme must be one of %s, got %r"
                          % (", ".join(SCHEMES), scheme))
    cfg["scheme"] = scheme

    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    if not _is_int(max_tokens) or max_tokens <= 0:
        raise ConfigError(P + ".generation.max_tokens must be a positive integer")
    cfg["max_tokens"] = max_tokens

    if args.temperature is not None:
        temperature = args.temperature
    else:
        temperature = gen.get("temperature")
    if temperature is not None and not _is_number(temperature):
        raise ConfigError(P + ".generation.temperature must be a number")
    if scheme == "greedy":
        temperature = 0.0
    elif scheme == "agentic":
        if temperature is None:
            temperature = 0.0
        if temperature < 0:
            raise ConfigError(P + ".generation.temperature must be >= 0")
    else:
        if temperature is None:
            temperature = 1.0
        if temperature <= 0:
            raise ConfigError(P + ".generation.temperature must be > 0 for scheme '%s'" % scheme)
    cfg["temperature"] = float(temperature)

    n = args.n if args.n is not None else gen.get("n", 1)
    if scheme == "rejection":
        if not _is_int(n) or n < 1:
            raise ConfigError(P + ".generation.n must be a positive integer for scheme 'rejection'")
    else:
        n = 1
    cfg["n"] = n

    # Evaluation
    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection" and cfg["output_schema"] is None:
            raise ConfigError(P + ".evaluation (or output_schema) is required for scheme 'rejection'")
        cfg["evaluation"] = None
    else:
        if not isinstance(ev, dict):
            raise ConfigError(P + ".evaluation must be a mapping")
        etype = ev.get("type")
        if etype not in EVAL_TYPES:
            raise ConfigError(P + ".evaluation.type must be one of %s, got %r"
                              % (", ".join(EVAL_TYPES), etype))
        extract = ev.get("extract", "first_number" if etype == "llm_judge" else "full")
        if extract not in EXTRACTS:
            raise ConfigError(P + ".evaluation.extract must be one of %s, got %r"
                              % (", ".join(EXTRACTS), extract))
        evc = {"type": etype, "extract": extract, "answer_field": None, "pattern": None,
               "fields": []}
        if etype == "llm_judge":
            jp = ev.get("judge_prompt")
            if not isinstance(jp, dict):
                raise ConfigError(P + ".evaluation.judge_prompt is required for type 'llm_judge'")
            jsys, juser = jp.get("system"), jp.get("user")
            if jsys is not None and not isinstance(jsys, str):
                raise ConfigError(P + ".evaluation.judge_prompt.system must be a string")
            if not isinstance(juser, str):
                raise ConfigError(P + ".evaluation.judge_prompt.user is required and must be a string")
            jfields = []
            if jsys is not None:
                jfields += template_fields(jsys, P + ".evaluation.judge_prompt.system")
            for f in template_fields(juser, P + ".evaluation.judge_prompt.user"):
                if f not in jfields:
                    jfields.append(f)
            evc["judge_system"], evc["judge_user"] = jsys, juser
            evc["fields"] = [f for f in jfields if f != RESPONSE_KEY]
            threshold = ev.get("threshold")
            if not _is_number(threshold):
                raise ConfigError(P + ".evaluation.threshold is required for type 'llm_judge' and must be a number")
            evc["threshold"] = threshold
            jmodel = getattr(args, "eval_model", None)
            if jmodel is None:
                jmodel = ev.get("model")
            if jmodel is None:
                jmodel = model
            if not isinstance(jmodel, str) or not jmodel.strip():
                raise ConfigError(P + ".evaluation.model must be a non-empty string")
            evc["model"] = jmodel
        elif etype == "script":
            ct = ev.get("command_template")
            if not isinstance(ct, str) or not ct.strip():
                raise ConfigError(P + ".evaluation.command_template is required for type 'script'")
            evc["fields"] = [f for f in template_fields(ct, P + ".evaluation.command_template")
                             if f != RESPONSE_KEY]
            evc["command_template"] = ct
            sec = ev.get("success_exit_code", 0)
            if not _is_int(sec):
                raise ConfigError(P + ".evaluation.success_exit_code must be an integer")
            evc["success_exit_code"] = sec
        elif etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not isinstance(af, str) or not af:
                raise ConfigError(P + ".evaluation.answer_field is required for type '%s'" % etype)
            evc["answer_field"] = af
        else:
            pattern = ev.get("pattern")
            if not isinstance(pattern, str) or pattern == "":
                raise ConfigError(P + ".evaluation.pattern is required for type 'regex'")
            try:
                evc["regex"] = re.compile(pattern)
            except re.error as e:
                raise ConfigError(P + ".evaluation.pattern is not a valid regex: %s" % e)
            evc["pattern"] = pattern
        cfg["evaluation"] = evc

    of = task.get("output_field")
    if not isinstance(of, str) or not of:
        raise ConfigError(P + ".output_field is required and must be a non-empty string")
    cfg["output_field"] = of

    # Number of solutions
    ns = getattr(args, "num_solutions", None)
    if ns is None:
        ns = task.get("num_solutions", 1)
    if not _is_int(ns) or ns < 1:
        raise ConfigError(P + ".num_solutions must be a positive integer")
    cfg["num_solutions"] = ns

    # ICL
    cfg["icl"] = parse_icl(task.get("icl"), args, user, P, base_dir)

    ma = gen.get("max_attempts")
    if ma is not None and (not _is_int(ma) or ma < 1):
        raise ConfigError(P + ".generation.max_attempts must be a positive integer")
    if ma is None:
        ma = 3 * ns
    cfg["max_attempts"] = ma
    cfg["list_format"] = cfg["icl"] is not None or ns > 1

    # Agentic settings
    mi = gen.get("max_iterations", 10)
    if not _is_int(mi) or mi < 1:
        raise ConfigError(P + ".generation.max_iterations must be a positive integer")
    cfg["max_iterations"] = mi
    cfg["tools"] = parse_tools(task.get("tools"), P)
    if scheme == "agentic" and not cfg["tools"]:
        cfg["tools"] = []

    # API type / chat template
    api_type = getattr(args, "api_type", None)
    if api_type is None:
        api_type = task.get("api_type", "chat")
    if api_type not in API_TYPES:
        raise ConfigError(P + ".api_type must be one of %s, got %r" % (", ".join(API_TYPES), api_type))
    cfg["api_type"] = api_type
    tpl = getattr(args, "chat_template", None)
    if tpl is None:
        tpl = task.get("chat_template")
    if tpl is None:
        tpl = "chatml"
    if tpl not in CHAT_TEMPLATES:
        raise ConfigError(P + ".chat_template must be one of %s, got %r"
                          % (", ".join(CHAT_TEMPLATES), tpl))
    cfg["chat_template"] = tpl
    return cfg


def parse_tools(tools, P):
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ConfigError(P + ".tools must be a list")
    out = []
    seen = set()
    for i, t in enumerate(tools):
        W = "%s.tools[%d]" % (P, i)
        if not isinstance(t, dict):
            raise ConfigError(W + " must be a mapping")
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(W + ".name is required and must be a non-empty string")
        if name in seen:
            raise ConfigError(W + ": duplicate tool name '%s'" % name)
        seen.add(name)
        desc = t.get("description", "")
        if desc is None:
            desc = ""
        if not isinstance(desc, str):
            raise ConfigError(W + ".description must be a string")
        params = t.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise ConfigError(W + ".parameters must be a mapping")
        h = t.get("handler")
        if not isinstance(h, dict):
            raise ConfigError(W + ".handler is required and must be a mapping")
        htype = h.get("type")
        if htype not in HANDLER_TYPES:
            raise ConfigError(W + ".handler.type must be one of %s, got %r"
                              % (", ".join(HANDLER_TYPES), htype))
        hc = {"type": htype}
        if htype == "static_map":
            mapping = h.get("mapping")
            if mapping is None:
                mapping = {}
            if not isinstance(mapping, dict):
                raise ConfigError(W + ".handler.mapping must be a mapping")
            hc["mapping"] = {str(k): v for k, v in mapping.items()}
            default = h.get("default", "NOT_FOUND")
            hc["default"] = default
        elif htype == "script":
            cmd = h.get("command")
            if isinstance(cmd, list):
                if not cmd or not all(isinstance(c, str) for c in cmd):
                    raise ConfigError(W + ".handler.command must be a non-empty string")
            elif not isinstance(cmd, str) or not cmd.strip():
                raise ConfigError(W + ".handler.command is required and must be a non-empty string")
            hc["command"] = cmd
            af = h.get("arg_field")
            if af is not None and (not isinstance(af, str) or not af):
                raise ConfigError(W + ".handler.arg_field must be a non-empty string")
            hc["arg_field"] = af
            to = h.get("timeout", h.get("timeout_seconds", TOOL_TIMEOUT))
            if not _is_number(to) or to <= 0:
                raise ConfigError(W + ".handler.timeout must be a positive number")
            hc["timeout"] = to
        out.append({"name": name, "description": desc, "parameters": params, "handler": hc})
    return out


ICL_STRATEGIES = ("fixed", "random", "round_robin")


def _check_example(ex, where):
    if not isinstance(ex, dict):
        raise ConfigError(where + ": example must be an object with 'input' and 'output'")
    if "input" not in ex or "output" not in ex:
        raise ConfigError(where + ": example must have 'input' and 'output' keys")
    if not isinstance(ex["input"], dict):
        raise ConfigError(where + ": example 'input' must be an object")
    if not isinstance(ex["output"], str):
        raise ConfigError(where + ": example 'output' must be a string")
    return {"input": ex["input"], "output": ex["output"]}


def _load_icl_file(path, where):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        raise ConfigError(where + ": ICL file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(where + ": cannot read ICL file %s: %s" % (path, e))
    examples = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise ConfigError("%s: %s line %d is not valid JSON (invalid JSON: %s)" % (where, path, lineno, e))
        examples.append(_check_example(obj, "%s: %s line %d" % (where, path, lineno)))
    return examples


def parse_icl(icl, args, user_tpl, P, base_dir):
    if icl is None:
        return None
    PI = P + ".icl"
    if not isinstance(icl, dict):
        raise ConfigError(PI + " must be a mapping")
    setups = icl.get("setups")
    if not isinstance(setups, list) or not setups:
        raise ConfigError(PI + ".setups must be a non-empty list")
    k = getattr(args, "icl_k", None)
    if k is None:
        k = icl.get("k")
    if k is not None and (not _is_int(k) or k < 1):
        raise ConfigError(PI + ".k must be a positive integer")
    strategy = getattr(args, "icl_strategy", None)
    if strategy is None:
        strategy = icl.get("strategy", "fixed")
    if strategy not in ICL_STRATEGIES:
        raise ConfigError(PI + ".strategy must be one of %s, got %r"
                          % (", ".join(ICL_STRATEGIES), strategy))
    parsed = []
    for i, st in enumerate(setups):
        W = "%s.setups[%d]" % (PI, i)
        if not isinstance(st, dict):
            raise ConfigError(W + " must be a mapping")
        sname = st.get("name")
        if not isinstance(sname, str) or not sname:
            raise ConfigError(W + ".name is required and must be a non-empty string")
        has_ex, has_file = "examples" in st, "file" in st
        if has_ex == has_file:
            raise ConfigError(W + " must define exactly one of 'examples' or 'file'")
        if has_ex:
            exs = st["examples"]
            if not isinstance(exs, list):
                raise ConfigError(W + ".examples must be a list")
            examples = [_check_example(e, "%s.examples[%d]" % (W, j)) for j, e in enumerate(exs)]
        else:
            fp = st["file"]
            if not isinstance(fp, str) or not fp:
                raise ConfigError(W + ".file must be a non-empty string")
            if not os.path.isabs(fp):
                fp = os.path.join(base_dir, fp)
            examples = _load_icl_file(fp, W)
        if k is not None:
            examples = examples[:k]
        msgs = []
        for j, ex in enumerate(examples):
            try:
                content = user_tpl.format_map(ex["input"])
            except (KeyError, IndexError, AttributeError, ValueError) as e:
                raise ConfigError("%s: example %d: cannot render prompt.user template: %s"
                                  % (W, j, e))
            msgs.append({"role": "user", "content": content})
            msgs.append({"role": "assistant", "content": ex["output"]})
        parsed.append({"name": sname, "messages": msgs})
    return {"setups": parsed, "strategy": strategy}


def _deep_merge(base, override):
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path, args):
    """Returns (is_multi, [task_cfg, ...]) restricted to the selected tasks."""
    raw = _read_yaml(path)
    base_dir = os.path.dirname(os.path.abspath(path))
    if not isinstance(raw, dict):
        raise ConfigError("config must be a mapping with a 'task' or 'tasks' key")
    selected = args.task or None

    if "task" in raw:
        task = raw["task"]
        if not isinstance(task, dict):
            raise ConfigError("config 'task' must be a mapping")
        name = task.get("name")
        if name is not None and not isinstance(name, str):
            name = str(name)
        if selected:
            for s in selected:
                if s != name:
                    raise ConfigError("unknown task '%s' (config defines task '%s')" % (s, name))
        return False, [parse_task(task, args, name, "task", base_dir)], [name]

    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("config must contain a top-level 'task' mapping or a non-empty 'tasks' mapping")
    defaults = raw.get("defaults")
    if defaults is None:
        defaults = {}
    if not isinstance(defaults, dict):
        raise ConfigError("config 'defaults' must be a mapping")
    names = [str(k) for k in tasks.keys()]
    if selected:
        for s in selected:
            if s not in names:
                raise ConfigError("unknown task '%s' (available: %s)" % (s, ", ".join(names)))
    cfgs = []
    for key, tdef in tasks.items():
        name = str(key)
        if selected and name not in selected:
            continue
        if tdef is None:
            tdef = {}
        if not isinstance(tdef, dict):
            raise ConfigError("tasks.%s must be a mapping" % name)
        merged = _deep_merge(defaults, tdef)
        cfgs.append(parse_task(merged, args, name, "tasks.%s" % name, base_dir))
    return True, cfgs, names


def load_input(path, cfg):
    rows = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        raise ConfigError("input file not found: %s" % path)
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            raise ConfigError("input line %d (row %d): invalid JSON: %s" % (lineno, len(rows), e))
        if not isinstance(row, dict):
            raise ConfigError("input line %d (row %d): expected a JSON object" % (lineno, len(rows)))
        rows.append(row)

    ev = cfg["evaluation"]
    for idx, row in enumerate(rows):
        for field in cfg["template_fields"]:
            if field not in row:
                raise ConfigError("row %d: missing field '%s' referenced by prompt template"
                                  % (idx, field))
        if ev is not None and ev.get("answer_field") and ev["answer_field"] not in row:
            raise ConfigError("row %d: missing answer field '%s'" % (idx, ev["answer_field"]))
        if ev is not None:
            for field in ev.get("fields") or []:
                if field not in row:
                    raise ConfigError("row %d: missing field '%s' referenced by evaluation template"
                                      % (idx, field))
        # Validate rendering
        try:
            render(cfg, row)
        except (KeyError, IndexError, AttributeError, ValueError) as e:
            raise ConfigError("row %d: cannot render prompt template: %s" % (idx, e))
    return rows


def render(cfg, row, setup=None):
    messages = []
    if cfg["system"] is not None:
        messages.append({"role": "system", "content": cfg["system"].format_map(row)})
    if setup is not None:
        messages.extend(dict(m) for m in setup["messages"])
    messages.append({"role": "user", "content": cfg["user"].format_map(row)})
    return messages


# --------------------------------------------------------------------------
# Structured output (JSON Schema draft 7 subset)
# --------------------------------------------------------------------------

JSON_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def _check_schema_def(schema, where):
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise ConfigError(where + " must be a mapping")
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        for x in ts:
            if x not in JSON_TYPES:
                raise ConfigError("%s.type: unknown type %r" % (where, x))
    req = schema.get("required")
    if req is not None and (not isinstance(req, list) or not all(isinstance(r, str) for r in req)):
        raise ConfigError(where + ".required must be a list of strings")
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            raise ConfigError(where + ".properties must be a mapping")
        for k, v in props.items():
            _check_schema_def(v, "%s.properties.%s" % (where, k))
    items = schema.get("items")
    if items is not None:
        if isinstance(items, list):
            for i, v in enumerate(items):
                _check_schema_def(v, "%s.items[%d]" % (where, i))
        else:
            _check_schema_def(items, where + ".items")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise ConfigError(where + ".enum must be a list")
    for k in ("minimum", "maximum"):
        if k in schema and not _is_number(schema[k]):
            raise ConfigError("%s.%s must be a number" % (where, k))
    for k in ("minLength", "maxLength"):
        if k in schema and (not _is_int(schema[k]) or schema[k] < 0):
            raise ConfigError("%s.%s must be a non-negative integer" % (where, k))
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise ConfigError(where + ".pattern must be a string")
        try:
            re.compile(schema["pattern"])
        except re.error as e:
            raise ConfigError("%s.pattern is not a valid regex: %s" % (where, e))


def _json_type_name(v):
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


def _type_matches(v, t):
    if t == "null":
        return v is None
    if t == "boolean":
        return isinstance(v, bool)
    if t == "integer":
        return _is_int(v) or (isinstance(v, float) and v.is_integer())
    if t == "number":
        return _is_number(v)
    if t == "string":
        return isinstance(v, str)
    if t == "array":
        return isinstance(v, list)
    if t == "object":
        return isinstance(v, dict)
    return False


def _json_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return type(a) == type(b) and a == b


def _loc(path):
    return ("at '%s': " % path) if path else ""


def validate_schema(schema, value, path=""):
    """Return None when valid, otherwise a human-readable error message."""
    if schema is True or schema is None:
        return None
    if schema is False:
        return "%svalue is not allowed" % _loc(path)
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        if not any(_type_matches(value, x) for x in ts):
            return "%sexpected type %s, got %s" % (
                _loc(path), " or ".join(ts), _json_type_name(value))
    if "enum" in schema:
        if not any(_json_equal(value, e) for e in schema["enum"]):
            return "%svalue %s is not one of %s" % (
                _loc(path), json.dumps(value), json.dumps(schema["enum"]))
    if _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            return "%svalue %s is less than minimum %s" % (_loc(path), value, schema["minimum"])
        if "maximum" in schema and value > schema["maximum"]:
            return "%svalue %s is greater than maximum %s" % (_loc(path), value, schema["maximum"])
    if isinstance(value, str):
        n = len(value)
        if "minLength" in schema and n < schema["minLength"]:
            return "%sstring length %d is less than minLength %d" % (_loc(path), n, schema["minLength"])
        if "maxLength" in schema and n > schema["maxLength"]:
            return "%sstring length %d is greater than maxLength %d" % (_loc(path), n, schema["maxLength"])
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            return "%sstring does not match pattern %r" % (_loc(path), schema["pattern"])
    if isinstance(value, dict):
        for r in schema.get("required") or []:
            if r not in value:
                if path:
                    return "Missing required field: %s.%s" % (path, r)
                return "Missing required field: %s" % r
        props = schema.get("properties") or {}
        for k, sub in props.items():
            if k in value:
                err = validate_schema(sub, value[k], "%s.%s" % (path, k) if path else k)
                if err:
                    return err
    if isinstance(value, list) and "items" in schema:
        items = schema["items"]
        for i, v in enumerate(value):
            if isinstance(items, list):
                if i >= len(items):
                    break
                sub = items[i]
            else:
                sub = items
            err = validate_schema(sub, v, "%s[%d]" % (path, i))
            if err:
                return err
    return None


FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*\n(.*?)\n?\s*```\s*$", re.S)


def check_output_schema(schema, text):
    """Return (valid, parsed_value, error_message)."""
    if text is None:
        return False, None, "Invalid JSON: empty response"
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, ValueError, TypeError) as e:
        m = FENCE_RE.match(text)
        if not m:
            return False, None, "Invalid JSON: %s" % e
        try:
            value = json.loads(m.group(1))
        except (json.JSONDecodeError, ValueError) as e2:
            return False, None, "Invalid JSON: %s" % e2
    err = validate_schema(schema, value)
    if err:
        return False, None, err
    return True, value, None


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?|-?\.\d+")
FIRST_NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?|-?\.\d+")
ANSWER_LETTER_RE = re.compile(
    r"\b(?i:answer|choice|option)(?i:\s+is)?\s*[:=\-]?\s*\(?([A-D])(?![A-Za-z0-9_])")
LETTER_RE = re.compile(r"(?<![A-Za-z0-9_])([A-D])(?![A-Za-z0-9_])")


def extract_answer(text, method):
    if text is None:
        return None
    if method == "last_number":
        matches = NUMBER_RE.findall(text)
        if not matches:
            return None
        return matches[-1].replace(",", "")
    if method == "last_line":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else None
    if method == "first_number":
        m = FIRST_NUMBER_RE.search(text)
        return m.group(0).replace(",", "") if m else None
    if method == "letter":
        m = ANSWER_LETTER_RE.search(text)
        if m:
            return m.group(1)
        first = None
        for m in LETTER_RE.finditer(text):
            letter = m.group(1)
            # Skip the English article "A" ("A good choice is ...") when possible.
            if letter == "A" and re.match(r"\s+[a-z]", text[m.end():]):
                if first is None:
                    first = letter
                continue
            return letter
        return first
    return text


def _to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    return str(v)


def _num(s):
    try:
        return float(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def _score_value(s):
    if s is None:
        return None
    try:
        v = float(s.replace(",", "").strip())
    except ValueError:
        m = FIRST_NUMBER_RE.search(s)
        if not m:
            return None
        v = float(m.group(0).replace(",", ""))
    if v != v:  # NaN
        return None
    if v.is_integer():
        return int(v)
    return v


def run_script(ev, row, text):
    """Render and run the evaluation command. Returns (passed, info)."""
    subst = {}
    for k, v in row.items():
        if isinstance(v, str):
            v = v.replace("{" + RESPONSE_KEY + "}", text)
        subst[k] = v
    subst[RESPONSE_KEY] = text
    try:
        command = ev["command_template"].format_map(subst)
    except (KeyError, IndexError, AttributeError, ValueError) as e:
        return False, {"error": "cannot render command: %s" % e}
    try:
        proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as e:
        return False, {"error": str(e)}
    try:
        out, err = proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = b"", b""
        return False, {"exit_code": None, "timed_out": True, "stdout": out, "stderr": err}
    return proc.returncode == ev["success_exit_code"], {
        "exit_code": proc.returncode, "timed_out": False, "stdout": out, "stderr": err}


def run_judge(ev, client, row, text):
    """Returns (passed, extracted, score, judge_meta)."""
    vals = dict(row)
    vals[RESPONSE_KEY] = text
    messages = []
    try:
        if ev["judge_system"] is not None:
            messages.append({"role": "system", "content": ev["judge_system"].format_map(vals)})
        messages.append({"role": "user", "content": ev["judge_user"].format_map(vals)})
    except (KeyError, IndexError, AttributeError, ValueError) as e:
        return False, None, None, {"model": ev["model"], "error": "cannot render judge prompt: %s" % e}
    ok, jtext, jmeta = client.complete(messages, model=ev["model"], temperature=0.0)
    if not ok:
        return False, None, None, jmeta
    extracted = extract_answer(jtext, ev["extract"])
    score = _score_value(extracted)
    if score is None:
        return False, extracted, None, jmeta
    return score >= ev["threshold"], extracted, score, jmeta


def evaluate_full(ev, client, row, text):
    """Return (passed, extracted_answer, extra_result, judge_meta)."""
    if ev["type"] == "llm_judge":
        passed, extracted, score, jmeta = run_judge(ev, client, row, text)
        return passed, extracted, {"judge_score": score}, jmeta
    if ev["type"] == "script":
        passed, _info = run_script(ev, row, text)  # stdout/stderr captured, not output
        return passed, None, {}, None
    passed, extracted = evaluate(ev, row, text)
    return passed, extracted, {}, None


def evaluate(ev, row, text):
    """Return (passed, extracted_answer)."""
    extracted = extract_answer(text, ev["extract"])
    if ev["type"] == "exact_match":
        if extracted is None:
            return False, None
        expected = _to_str(row[ev["answer_field"]]).strip()
        got = extracted.strip()
        if got == expected:
            return True, extracted
        a, b = _num(got), _num(expected)
        if a is not None and b is not None and a == b:
            return True, extracted
        return False, extracted
    if ev["type"] == "contains":
        if extracted is None:
            return False, None
        expected = _to_str(row[ev["answer_field"]])
        return (expected in extracted), extracted
    # regex
    if extracted is None:
        return False, None
    return (ev["regex"].search(extracted) is not None), extracted


# --------------------------------------------------------------------------
# HTTP / rate limiting
# --------------------------------------------------------------------------

WINDOW = 60.0


class BudgetExceeded(Exception):
    """Raised when a request would be sent after the cost budget is exhausted."""


def estimate_prompt_tokens(messages):
    words = 0
    for m in messages:
        words += len(_msg_text(m).split())
    return int(math.ceil(words / 0.75))


class RateLimiter:
    """Sliding 60-second window limiter for requests (RPM) and tokens (TPM)."""

    def __init__(self, rpm=None, tpm=None, max_concurrent=None):
        self.rpm = rpm
        self.tpm = tpm
        self.max_concurrent = max_concurrent
        self.req_times = collections.deque()
        self.tok_entries = []  # list of [timestamp, tokens]
        self.lock = threading.Lock()

    def _prune(self, now):
        cutoff = now - WINDOW
        while self.req_times and self.req_times[0] <= cutoff:
            self.req_times.popleft()
        if self.tok_entries:
            self.tok_entries = [e for e in self.tok_entries if e[0] > cutoff]

    def acquire(self, est_tokens=0, cancelled=None):
        """Block until both budgets have capacity. Returns a reservation handle."""
        while True:
            if cancelled is not None and cancelled():
                raise BudgetExceeded()
            with self.lock:
                now = time.monotonic()
                self._prune(now)
                ok_r = self.rpm is None or len(self.req_times) < self.rpm
                ok_t = True
                if self.tpm is not None:
                    used = sum(e[1] for e in self.tok_entries)
                    ok_t = used + est_tokens <= self.tpm or not self.tok_entries
                if ok_r and ok_t:
                    if self.rpm is not None:
                        self.req_times.append(now)
                    entry = [now, est_tokens]
                    if self.tpm is not None:
                        self.tok_entries.append(entry)
                    return entry
                waits = []
                if not ok_r and self.req_times:
                    waits.append(self.req_times[0] + WINDOW - now)
                if not ok_t and self.tok_entries:
                    waits.append(min(e[0] for e in self.tok_entries) + WINDOW - now)
                wait = max(0.01, min(waits) if waits else 0.05)
            time.sleep(min(wait, 0.25))

    def record(self, entry, actual_tokens):
        """Replace the reservation with the actual usage reported by the API."""
        if entry is None or self.tpm is None:
            return
        with self.lock:
            entry[0] = time.monotonic()
            entry[1] = actual_tokens


class CostTracker:
    def __init__(self, budget=None):
        self.lock = threading.Lock()
        self.budget = budget
        self.prompt = 0.0
        self.completion = 0.0
        self.exceeded = budget is not None and budget <= 0

    @property
    def total(self):
        return self.prompt + self.completion

    def add(self, prompt_tokens, completion_tokens, rates):
        if not rates:
            return
        pc = (prompt_tokens or 0) / 1000.0 * rates["prompt_cost_per_1k"]
        cc = (completion_tokens or 0) / 1000.0 * rates["completion_cost_per_1k"]
        with self.lock:
            self.prompt += pc
            self.completion += cc
            if self.budget is not None and self.prompt + self.completion >= self.budget:
                self.exceeded = True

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


class Sequencer:
    """Makes the first request of each job reach the server in job order.

    Only the moment a request is *sent* is ordered; responses are awaited
    concurrently, so throughput is unaffected.
    """

    _local = threading.local()

    def __init__(self):
        self.cond = threading.Condition()
        self.next = 0

    def begin(self, ticket):
        Sequencer._local.pending = (self, ticket)

    def wait_turn(self, ticket):
        with self.cond:
            while self.next < ticket:
                self.cond.wait()

    def advance(self, ticket):
        with self.cond:
            if self.next == ticket:
                self.next = ticket + 1
                self.cond.notify_all()

    @classmethod
    def take_pending(cls):
        p = getattr(cls._local, "pending", None)
        cls._local.pending = None
        return p

    def finish(self, ticket):
        """Called when a job ends; keeps the chain moving if it never sent."""
        p = Sequencer.take_pending()
        if p is not None:
            self.wait_turn(ticket)
            self.advance(ticket)


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.api_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.first_request = None
        self.last_response = None

    def request_started(self):
        now = time.monotonic()
        with self.lock:
            self.api_calls += 1
            if self.first_request is None or now < self.first_request:
                self.first_request = now

    def response_received(self, prompt_tokens, completion_tokens):
        now = time.monotonic()
        with self.lock:
            if self.last_response is None or now > self.last_response:
                self.last_response = now
            self.prompt_tokens += prompt_tokens or 0
            self.completion_tokens += completion_tokens or 0


class MultiStats:
    """Fan out stats updates to several Stats objects (global + per task)."""

    def __init__(self, *stats):
        self.all = stats

    def request_started(self):
        for s in self.all:
            s.request_started()

    def response_received(self, prompt_tokens, completion_tokens):
        for s in self.all:
            s.response_received(prompt_tokens, completion_tokens)


# --------------------------------------------------------------------------
# Chat templates (completions mode)
# --------------------------------------------------------------------------

def _msg_text(m):
    c = m.get("content")
    if c is None:
        c = ""
    if not isinstance(c, str):
        c = json.dumps(c)
    return c


def render_chat_template(name, messages):
    """Render a list of chat messages into a prompt string for a built-in template."""
    if name == "chatml":
        parts = []
        for m in messages:
            parts.append("<|im_start|>%s\n%s<|im_end|>\n" % (m["role"], _msg_text(m)))
        parts.append("<|im_start|>assistant\n")
        return "".join(parts)
    if name == "llama3":
        parts = ["<|begin_of_text|>"]
        for m in messages:
            parts.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>"
                         % (m["role"], _msg_text(m)))
        parts.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(parts)
    if name == "zephyr":
        parts = []
        for m in messages:
            parts.append("<|%s|>\n%s</s>\n" % (m["role"], _msg_text(m)))
        parts.append("<|assistant|>\n")
        return "".join(parts)
    if name == "mistral":
        system = None
        rest = []
        for m in messages:
            if m["role"] == "system" and system is None and not rest:
                system = _msg_text(m)
            else:
                rest.append(m)
        out = ""
        pending_system = system
        for m in rest:
            role, text = m["role"], _msg_text(m)
            if role in ("user", "system"):
                if pending_system is not None:
                    text = "%s\n\n%s" % (pending_system, text)
                    pending_system = None
                out += "[INST] %s [/INST]" % text
            elif role == "assistant":
                out += " %s</s>" % text
            else:  # tool
                out += "[TOOL_RESULTS] %s [/TOOL_RESULTS]" % text
        if pending_system is not None:
            out += "[INST] %s [/INST]" % pending_system
        return out
    raise ValueError("unknown chat template %r" % name)


def tools_prompt(tools):
    specs = [{"name": t["name"], "description": t["description"],
              "parameters": t["parameters"]} for t in tools]
    return ("You have access to the following tools:\n"
            + json.dumps(specs, ensure_ascii=False, indent=2)
            + "\n\nTo call a tool, respond with one or more blocks of the form:\n"
            "<tool_call>\n{\"name\": \"<tool name>\", \"arguments\": {<arguments as JSON>}}\n</tool_call>\n"
            "Tool results will be provided in the next message. "
            "When you have the final answer, respond with plain text and no tool calls.")


def chat_tools(tools):
    return [{"type": "function",
             "function": {"name": t["name"], "description": t["description"],
                          "parameters": t["parameters"]}} for t in tools]


class Client:
    def __init__(self, cfg, stats, limiter=None, cost=None):
        self.cfg = cfg
        self.api_type = cfg.get("api_type", "chat")
        self.template = cfg.get("chat_template", "chatml")
        self.chat_url = cfg["api_url"] + "/v1/chat/completions"
        self.completions_url = cfg["api_url"] + "/v1/completions"
        self.url = self.completions_url if self.api_type == "completions" else self.chat_url
        self.stats = stats
        self.limiter = limiter if limiter is not None else RateLimiter(
            cfg.get("rpm"), cfg.get("tpm"), cfg.get("max_concurrent"))
        self.cost = cost if cost is not None else CostTracker(None)
        self.rates = cfg.get("cost")

    def _budget_gone(self):
        return self.cost.exceeded

    def _post_once(self, body, url, est_tokens):
        """Returns (status, payload, err, latency_ms, reservation)."""
        pending = Sequencer.take_pending()
        try:
            if pending is not None:
                pending[0].wait_turn(pending[1])
            if self._budget_gone():
                raise BudgetExceeded()
            reservation = self.limiter.acquire(est_tokens, self._budget_gone)
            if self._budget_gone():
                self.limiter.record(reservation, 0)
                raise BudgetExceeded()
        except BaseException:
            if pending is not None:
                pending[0].advance(pending[1])
            raise
        self.stats.request_started()
        start = time.monotonic()
        status, payload, err = None, None, None
        conn = None
        try:
            try:
                u = urllib.parse.urlsplit(url)
                path = u.path or "/"
                if u.query:
                    path += "?" + u.query
                if u.scheme == "https":
                    conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=HTTP_TIMEOUT)
                else:
                    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=HTTP_TIMEOUT)
                host = u.hostname or ""
                if ":" in host:
                    host = "[%s]" % host
                if u.port:
                    host += ":%d" % u.port
                conn.request("POST", path, body=body, headers={
                    "Host": host,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                })
            finally:
                if pending is not None:
                    pending[0].advance(pending[1])
            resp = conn.getresponse()
            status = resp.status
            payload = resp.read()
            if not (200 <= status < 300):
                err = "HTTP %d" % status
        except Exception as e:  # connection errors, timeouts
            err = "%s: %s" % (type(e).__name__, e)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        latency_ms = int(round((time.monotonic() - start) * 1000))
        return status, payload, err, latency_ms, reservation

    def request(self, body_dict, url, model, est_tokens=0):
        """POST with retries. Returns (ok, choice_dict, meta)."""
        body = json.dumps(body_dict).encode("utf-8")
        last_latency = 0
        last_err = None
        for attempt in range(MAX_HTTP_TRIES):
            status, payload, err, latency_ms, resv = self._post_once(body, url, est_tokens)
            last_latency = latency_ms
            if err is None and status is not None and 200 <= status < 300:
                try:
                    data = json.loads(payload.decode("utf-8"))
                    choice = data["choices"][0]
                    if not isinstance(choice, dict):
                        raise ValueError("choice is not an object")
                    usage = data.get("usage") or {}
                    pt = usage.get("prompt_tokens", 0) or 0
                    ct = usage.get("completion_tokens", 0) or 0
                    tt = usage.get("total_tokens")
                    if tt is None:
                        tt = pt + ct
                    if not _is_number(pt):
                        pt = 0
                    if not _is_number(ct):
                        ct = 0
                    self.limiter.record(resv, pt + ct)
                    self.cost.add(pt, ct, self.rates)
                    self.stats.response_received(pt, ct)
                    meta = {
                        "model": model,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "total_tokens": tt,
                        "latency_ms": latency_ms,
                        "finish_reason": choice.get("finish_reason"),
                    }
                    return True, choice, meta
                except Exception as e:
                    self.limiter.record(resv, 0)
                    self.stats.response_received(0, 0)
                    last_err = "invalid response: %s" % e
                    break
            self.limiter.record(resv, 0)
            self.stats.response_received(0, 0)
            last_err = err or ("HTTP %s" % status)
            retryable = status is None or status >= 500
            if not retryable:
                break
            if attempt < MAX_HTTP_TRIES - 1:
                time.sleep(min(0.25 * (2 ** attempt), 2.0))
        meta = {
            "model": model,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": last_latency,
            "finish_reason": None,
            "error": last_err,
        }
        return False, None, meta

    def raw(self, messages, model=None, temperature=None, tools=None):
        """Send one request for the conversation. Returns (ok, choice, meta)."""
        if model is None:
            model = self.cfg["model"]
        if temperature is None:
            temperature = self.cfg["temperature"]
        est = estimate_prompt_tokens(messages) + self.cfg["max_tokens"]
        if self.api_type == "completions":
            body = {
                "model": model,
                "prompt": render_chat_template(self.template, messages),
                "temperature": temperature,
                "max_tokens": self.cfg["max_tokens"],
            }
            return self.request(body, self.completions_url, model, est)
        body = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": self.cfg["max_tokens"],
        }
        if tools:
            body["tools"] = chat_tools(tools)
        return self.request(body, self.chat_url, model, est)

    def choice_text(self, choice):
        if self.api_type == "completions":
            text = choice.get("text")
        else:
            msg = choice.get("message") or {}
            text = msg.get("content") if isinstance(msg, dict) else None
        if text is None:
            text = ""
        if not isinstance(text, str):
            text = json.dumps(text)
        return text

    def complete(self, messages, model=None, temperature=None):
        """Returns (ok, text, meta). Retries 5xx / connection errors."""
        ok, choice, meta = self.raw(messages, model=model, temperature=temperature)
        if not ok:
            return False, None, meta
        return True, self.choice_text(choice), meta


# --------------------------------------------------------------------------
# Agentic tools
# --------------------------------------------------------------------------

def _tool_str(v):
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def run_tool(tool, args):
    """Execute a tool handler. Returns the result string."""
    h = tool["handler"]
    if h["type"] == "echo":
        return json.dumps(args, ensure_ascii=False)
    if h["type"] == "static_map":
        key = None
        params = tool["parameters"] if isinstance(tool["parameters"], dict) else {}
        req = params.get("required")
        if isinstance(req, list) and req:
            key = req[0]
        else:
            props = params.get("properties")
            if isinstance(props, dict) and props:
                key = next(iter(props))
        if isinstance(args, dict):
            if key is None and args:
                key = next(iter(args))
            value = args.get(key) if key is not None else None
        else:
            value = args
        if value is None:
            return _tool_str(h["default"])
        lookup = value if isinstance(value, str) else _to_str(value)
        if lookup in h["mapping"]:
            return _tool_str(h["mapping"][lookup])
        return _tool_str(h["default"])
    # script
    af = h["arg_field"]
    if isinstance(args, dict):
        if af is not None:
            value = args.get(af)
        else:
            value = next(iter(args.values())) if args else None
    else:
        value = args
    if value is None:
        value = ""
    if not isinstance(value, str):
        value = _tool_str(value)
    cmd = h["command"]
    argv = list(cmd) if isinstance(cmd, list) else shlex.split(cmd)
    argv.append(value)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        return "ERROR: %s" % e
    try:
        out, err = proc.communicate(timeout=h["timeout"])
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return "ERROR: timeout after %s seconds" % h["timeout"]
    out = out.decode("utf-8", "replace")
    if proc.returncode != 0:
        err = err.decode("utf-8", "replace").strip()
        if not err:
            err = "command exited with code %d" % proc.returncode
        return "ERROR: %s" % err
    return out.strip()


TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def parse_text_tool_calls(text):
    """Parse <tool_call> blocks from completion text. Returns list of (name, args)."""
    calls = []
    for m in TOOL_CALL_RE.finditer(text or ""):
        try:
            obj = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        name = obj.get("name")
        if not isinstance(name, str):
            continue
        args = obj.get("arguments", obj.get("parameters", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                pass
        if args is None:
            args = {}
        calls.append((name, args))
    return calls


def run_agentic(cfg, client, messages):
    """Run the tool-calling loop. Returns dict with text, iterations, tool_calls, meta."""
    tools = cfg["tools"]
    by_name = {t["name"]: t for t in tools}
    completions = client.api_type == "completions"
    messages = [dict(m) for m in messages]
    if completions and tools:
        tp = tools_prompt(tools)
        if messages and messages[0]["role"] == "system":
            messages[0]["content"] = "%s\n\n%s" % (messages[0]["content"], tp)
        else:
            messages.insert(0, {"role": "system", "content": tp})

    start = time.monotonic()
    details = []
    tool_log = []
    text = None
    finish = "max_iterations"
    error = None
    iterations = 0
    call_counter = 0

    def execute(name, args):
        tool = by_name.get(name)
        if tool is None:
            return "ERROR: unknown tool '%s'" % name
        try:
            return run_tool(tool, args)
        except Exception as e:
            return "ERROR: %s" % e

    while iterations < cfg["max_iterations"]:
        ok, choice, meta = client.raw(messages, tools=None if completions else tools)
        iterations += 1
        details.append({
            "prompt_tokens": meta["prompt_tokens"],
            "completion_tokens": meta["completion_tokens"],
            "total_tokens": meta["total_tokens"],
            "latency_ms": meta["latency_ms"],
            "finish_reason": meta["finish_reason"],
        })
        if not ok:
            details[-1]["error"] = meta.get("error")
            error = meta.get("error")
            finish = "error"
            break
        if completions:
            out_text = client.choice_text(choice)
            calls = parse_text_tool_calls(out_text)
            if not calls:
                text = out_text
                finish = "stop"
                break
            messages.append({"role": "assistant", "content": out_text})
            for name, args in calls:
                result = execute(name, args)
                tool_log.append({"iteration": iterations, "tool": name, "args": args,
                                 "result": result})
                messages.append({"role": "tool", "content": result})
            continue
        msg = choice.get("message") or {}
        if not isinstance(msg, dict):
            msg = {}
        tcs = msg.get("tool_calls") or []
        if not isinstance(tcs, list):
            tcs = []
        if not tcs:
            text = msg.get("content")
            if text is None:
                text = ""
            if not isinstance(text, str):
                text = json.dumps(text)
            finish = "stop"
            break
        norm_calls = []
        results = []
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            name = fn.get("name") if isinstance(fn, dict) else None
            raw_args = fn.get("arguments") if isinstance(fn, dict) else None
            call_counter += 1
            cid = tc.get("id") or "call_%d" % call_counter
            norm_calls.append({"id": cid, "type": tc.get("type") or "function",
                               "function": {"name": name, "arguments": raw_args
                                            if isinstance(raw_args, str)
                                            else json.dumps(raw_args if raw_args is not None else {})}})
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                    bad = None
                except json.JSONDecodeError as e:
                    args, bad = raw_args, e
            else:
                args, bad = (raw_args if raw_args is not None else {}), None
            if bad is not None:
                result = "ERROR: invalid JSON arguments: %s" % bad
            else:
                result = execute(name, args)
            tool_log.append({"iteration": iterations, "tool": name, "args": args,
                             "result": result})
            results.append((cid, name, result))
        messages.append({"role": "assistant", "content": msg.get("content"),
                         "tool_calls": norm_calls})
        for cid, name, result in results:
            messages.append({"role": "tool", "tool_call_id": cid, "name": name,
                             "content": result})

    latency_ms = int(round((time.monotonic() - start) * 1000))
    pt = sum(d["prompt_tokens"] or 0 for d in details)
    ct = sum(d["completion_tokens"] or 0 for d in details)
    tt = sum(d["total_tokens"] or 0 for d in details)
    meta = {
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_tokens": tt,
        "latency_ms": latency_ms,
        "finish_reason": finish,
        "iterations_detail": details,
    }
    if error is not None:
        meta["error"] = error
    return {"text": text if finish == "stop" else None, "iterations": iterations,
            "tool_calls": tool_log, "meta": meta}


# --------------------------------------------------------------------------
# Row processing
# --------------------------------------------------------------------------

def _base_result(ev, passed, extracted, attempts):
    res = {"passed": passed, "extracted_answer": extracted, "attempts": attempts}
    if ev is not None and ev["type"] == "llm_judge":
        res["judge_score"] = None
    return res


def _pick_setup(icl, attempt_idx):
    """Choose an ICL setup for the attempt (0-based index within the row)."""
    if icl is None:
        return None
    setups = icl["setups"]
    strategy = icl["strategy"]
    if strategy == "random":
        return random.choice(setups)
    if strategy == "round_robin":
        return setups[attempt_idx % len(setups)]
    return setups[0]


def process_row_multi(cfg, client, row):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    icl = cfg["icl"]
    scheme = cfg["scheme"]
    ns = cfg["num_solutions"]
    schema = cfg.get("output_schema")

    outputs, metas = [], []
    n_passed = n_failed = 0

    def attempt(setup):
        nonlocal n_passed, n_failed
        name = setup["name"] if setup is not None else None
        messages = render(cfg, row, setup)
        if scheme == "agentic":
            res = run_agentic(cfg, client, messages)
            text = res["text"]
            ok = text is not None
            meta = {"model": cfg["model"]}
            meta.update(res["meta"])
            meta["iterations"] = res["iterations"]
            meta["tool_calls"] = res["tool_calls"]
        else:
            ok, text, meta = client.complete(messages)
        meta["icl_setup"] = name
        meta["evaluation_passed"] = None
        metas.append(meta)
        if not ok:
            n_failed += 1
            return None
        passed = None
        value = text
        if schema is not None:
            valid, parsed, serr = check_output_schema(schema, text)
            meta["schema_valid"] = valid
            if not valid:
                meta["schema_error"] = serr
                meta["evaluation_passed"] = False
                return False, {of: None, "icl_setup": name}
            value = parsed
            passed = True
        if ev is not None:
            passed, _extracted, extra, jmeta = evaluate_full(ev, client, row, text)
            passed = bool(passed)
            if jmeta is not None:
                meta["judge_meta"] = jmeta
            if "judge_score" in extra:
                meta["judge_score"] = extra["judge_score"]
            meta["evaluation_passed"] = passed
        elif passed is not None:
            meta["evaluation_passed"] = passed
        item = {of: value, "icl_setup": name}
        return passed, item

    if scheme == "greedy":
        if icl is not None and ns > 1:
            plan = icl["setups"][:ns]
        else:
            plan = [_pick_setup(icl, 0)]
        for setup in plan:
            r = attempt(setup)
            if r is None:
                continue
            passed, item = r
            outputs.append(item)
            if passed is False:
                n_failed += 1
            else:
                n_passed += 1
    elif scheme in ("sample", "agentic"):
        for i in range(ns):
            r = attempt(_pick_setup(icl, i))
            if r is None:
                continue
            passed, item = r
            outputs.append(item)
            if passed is False:
                n_failed += 1
            else:
                n_passed += 1
    else:  # rejection
        i = 0
        while n_passed < ns and i < cfg["max_attempts"]:
            r = attempt(_pick_setup(icl, i))
            i += 1
            if r is None:
                continue
            passed, item = r
            if passed:
                outputs.append(item)
                n_passed += 1
            else:
                n_failed += 1

    result = {"passed": n_passed, "failed": n_failed, "attempts": len(metas)}
    return {"input": row, "output": outputs, "result": result, "meta": metas}, n_passed > 0


def _apply_schema(cfg, text, result):
    """Validate text against output_schema. Returns (ok, value)."""
    schema = cfg.get("output_schema")
    if schema is None:
        return True, text
    valid, parsed, err = check_output_schema(schema, text)
    result["schema_valid"] = valid
    if not valid:
        result["passed"] = False
        result["schema_error"] = err
        return False, None
    result.pop("schema_error", None)
    return True, parsed


def process_row(cfg, client, row):
    if cfg.get("list_format"):
        return process_row_multi(cfg, client, row)
    messages = render(cfg, row)
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    has_schema = cfg.get("output_schema") is not None

    if cfg["scheme"] == "agentic":
        res = run_agentic(cfg, client, messages)
        text = res["text"]
        meta = res["meta"]
        result = _base_result(ev, None, None, 1)
        result["iterations"] = res["iterations"]
        result["tool_calls"] = res["tool_calls"]
        if text is None:
            # Hitting max_iterations means no final output: evaluation fails.
            result["passed"] = False
            return {"input": row, "output": None, "result": result, "meta": meta}, False
        ok, value = _apply_schema(cfg, text, result)
        if not ok:
            return {"input": row, "output": None, "result": result, "meta": meta}, False
        if has_schema:
            result["passed"] = True
        if ev is not None:
            passed, extracted, extra, jmeta = evaluate_full(ev, client, row, text)
            result["passed"], result["extracted_answer"] = passed, extracted
            result.update(extra)
            if jmeta is not None:
                meta["judge_meta"] = jmeta
        return {"input": row, "output": {of: value}, "result": result,
                "meta": meta}, (result["passed"] is not False)

    if cfg["scheme"] != "rejection":
        ok, text, meta = client.complete(messages)
        if not ok:
            failed = ev is not None or has_schema
            return {"input": row, "output": None,
                    "result": _base_result(ev, False if failed else None, None, 1),
                    "meta": meta}, False
        result = _base_result(ev, None, None, 1)
        ok, value = _apply_schema(cfg, text, result)
        if not ok:
            return {"input": row, "output": None, "result": result, "meta": meta}, False
        if has_schema:
            result["passed"] = True
        if ev is not None:
            passed, extracted, extra, jmeta = evaluate_full(ev, client, row, text)
            result["passed"], result["extracted_answer"] = passed, extracted
            result.update(extra)
            if jmeta is not None:
                meta["judge_meta"] = jmeta
        return {"input": row, "output": {of: value}, "result": result,
                "meta": meta}, (result["passed"] is not False)

    metas = []
    last_extra = {}
    schema_state = {}
    for _ in range(cfg["n"]):
        ok, text, meta = client.complete(messages)
        metas.append(meta)
        if not ok:
            break
        sres = {}
        sok, value = _apply_schema(cfg, text, sres)
        if has_schema:
            schema_state = sres
            meta["schema_valid"] = sres["schema_valid"]
            if not sok:
                meta["schema_error"] = sres["schema_error"]
                continue
        if ev is not None:
            passed, extracted, extra, jmeta = evaluate_full(ev, client, row, text)
            last_extra = extra
            if jmeta is not None:
                meta["judge_meta"] = jmeta
        else:
            passed, extracted, extra = True, None, {}
        if passed:
            result = _base_result(ev, True, extracted, len(metas))
            result.update(extra)
            if has_schema:
                result["schema_valid"] = True
            return {"input": row, "output": {of: value}, "result": result,
                    "meta": metas[0] if len(metas) == 1 else metas}, True
    result = _base_result(ev, False, None, len(metas))
    result.update(last_extra)
    if has_schema and schema_state:
        result["schema_valid"] = schema_state["schema_valid"]
        if "schema_error" in schema_state:
            result["schema_error"] = schema_state["schema_error"]
    return {"input": row, "output": None, "result": result,
            "meta": metas[0] if len(metas) == 1 else metas}, False


def _err(msg):
    print("error: %s" % msg, file=sys.stderr)
    return 1


def resolve_io(args, is_multi, cfgs, all_names):
    """Returns list of (input_path, output_path) aligned with cfgs."""
    inputs = args.input or []
    if inputs and args.input_dir is not None:
        raise ConfigError("--input and --input-dir cannot be combined")
    if not inputs and args.input_dir is None:
        raise ConfigError("an input is required (--input or --input-dir)")
    if args.input_dir is not None and not os.path.isdir(args.input_dir):
        raise ConfigError("input directory not found: %s" % args.input_dir)

    if not is_multi:
        cfg = cfgs[0]
        name = cfg["name"]
        if inputs:
            if len(inputs) != 1:
                raise ConfigError("single-task config accepts exactly one --input")
            path = inputs[0]
            if "=" in path and not os.path.exists(path):
                k, v = path.split("=", 1)
                if k == name:
                    path = v
        else:
            if not name:
                raise ConfigError("--input-dir requires task.name in a single-task config")
            path = os.path.join(args.input_dir, "%s.jsonl" % name)
            if not os.path.isfile(path):
                raise ConfigError("input file for task '%s' not found: %s" % (name, path))
        out = args.output
        if os.path.isdir(out):
            out = os.path.join(out, "%s.jsonl" % (name or "output"))
        return [(path, out)]

    selected = set(c["name"] for c in cfgs)
    mapping = {}
    if inputs:
        for item in inputs:
            if "=" not in item:
                raise ConfigError("multi-task config requires --input <task>=<path>, got %r" % item)
            k, v = item.split("=", 1)
            k = k.strip()
            if k not in all_names:
                raise ConfigError("--input references unknown task '%s'" % k)
            if not v:
                raise ConfigError("--input for task '%s' has an empty path" % k)
            if k in mapping:
                raise ConfigError("duplicate --input for task '%s'" % k)
            mapping[k] = v
        for c in cfgs:
            if c["name"] not in mapping:
                raise ConfigError("missing --input for task '%s'" % c["name"])
    else:
        for c in cfgs:
            p = os.path.join(args.input_dir, "%s.jsonl" % c["name"])
            if not os.path.isfile(p):
                raise ConfigError("input file for task '%s' not found: %s" % (c["name"], p))
            mapping[c["name"]] = p

    out_dir = args.output
    if os.path.exists(out_dir) and not os.path.isdir(out_dir):
        raise ConfigError("--output must be a directory for multi-task configs: %s" % out_dir)
    return [(mapping[c["name"]], os.path.join(out_dir, "%s.jsonl" % c["name"]))
            for c in cfgs if c["name"] in selected]


def _row_incomplete(rec, cfg):
    """True when a previously written row must be reprocessed on resume."""
    if not isinstance(rec, dict) or "output" not in rec:
        return True
    out = rec.get("output")
    res = rec.get("result")
    if not isinstance(res, dict):
        res = {}
    ns = cfg["num_solutions"]
    if isinstance(out, list):
        if cfg["scheme"] == "rejection" or ns > 1:
            npass = res.get("passed")
            if not _is_int(npass):
                npass = len(out)
            return npass < ns
        return False
    if cfg["scheme"] == "rejection":
        return out is None or res.get("passed") is False
    return False


def prepare_resume(path, cfg):
    """Count leading complete rows in an existing output; drop everything after.

    Returns the number of input rows to skip.
    """
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("cannot read existing output %s: %s" % (path, e))
    keep = []
    for line in lines:
        if not line.endswith("\n") or not line.strip():
            break
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            break
        if _row_incomplete(rec, cfg):
            break
        keep.append(line)
    if len(keep) != len(lines):
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(keep)
        except OSError as e:
            raise ConfigError("cannot rewrite output %s: %s" % (path, e))
    return len(keep)


def _round_money(x):
    return round(x + 0.0, 6)


def dry_run(cfgs, all_rows, is_multi):
    tasks = {}
    total_inputs = 0
    total_tokens = 0
    total_cost = 0.0
    minutes = 0.0
    for cfg, rows in zip(cfgs, all_rows):
        n = len(rows)
        words = 0
        for row in rows:
            setup = _pick_setup(cfg["icl"], 0) if cfg["icl"] is not None else None
            if setup is not None and cfg["icl"]["strategy"] == "random":
                setup = cfg["icl"]["setups"][0]
            for m in render(cfg, row, setup):
                words += len(_msg_text(m).split())
        avg_words = (words / n) if n else 0.0
        est_prompt_raw = avg_words * 1.33 * n
        est_prompt = int(round(est_prompt_raw))
        est_completion = cfg["max_tokens"] * n
        est_total = est_prompt + est_completion
        rates = cfg.get("cost")
        if rates:
            cost = (est_prompt_raw / 1000.0 * rates["prompt_cost_per_1k"]
                    + est_completion / 1000.0 * rates["completion_cost_per_1k"])
        else:
            cost = 0.0
        avg_attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
        if cfg["rpm"]:
            minutes += n * avg_attempts / float(cfg["rpm"])
        key = cfg["name"] if cfg["name"] is not None else "task"
        tasks[key] = {
            "inputs": n,
            "est_prompt_tokens": est_prompt,
            "est_completion_tokens": est_completion,
            "est_total_tokens": est_total,
            "est_cost": _round_money(cost),
        }
        total_inputs += n
        total_tokens += est_total
        total_cost += cost
    out = {
        "tasks": tasks,
        "total_inputs": total_inputs,
        "est_total_tokens": total_tokens,
        "est_total_cost": _round_money(total_cost),
        "est_time_minutes": round(minutes, 6),
    }
    print(json.dumps(out))
    sys.stdout.flush()
    return 0


class Progress:
    """Prints progress lines to stderr every 5s or every 10% of inputs."""

    def __init__(self, total, show_eval, cost, stats):
        self.total = total
        self.show_eval = show_eval
        self.cost = cost
        self.stats = stats
        self.done = 0
        self.passed = 0
        self.failed = 0
        self.start = time.monotonic()
        self.last_print = self.start
        self.next_pct = 10
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def begin(self):
        self.thread.start()

    def _line(self):
        now = time.monotonic()
        elapsed = now - self.start
        pct = int(self.done * 100 / self.total) if self.total else 100
        parts = ["[%d/%d] %d%% complete" % (self.done, self.total, pct)]
        if self.show_eval:
            parts.append("%d passed, %d failed" % (self.passed, self.failed))
        rpm = (self.stats.api_calls / elapsed * 60.0) if elapsed > 0 else 0.0
        parts.append("%.1f rpm" % rpm)
        if self.cost is not None:
            parts.append("$%.2f spent" % self.cost.total)
        if self.done > 0:
            eta = int(round(elapsed / self.done * (self.total - self.done)))
            parts.append("ETA: %ds" % eta)
        else:
            parts.append("ETA: --")
        return " | ".join(parts)

    def _emit(self):
        # caller holds the lock
        self.last_print = time.monotonic()
        try:
            sys.stderr.write(self._line() + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    def update(self, passed):
        with self.lock:
            self.done += 1
            if passed:
                self.passed += 1
            else:
                self.failed += 1
            pct = (self.done * 100.0 / self.total) if self.total else 100.0
            if pct >= self.next_pct:
                while self.next_pct <= pct:
                    self.next_pct += 10
                self._emit()

    def _loop(self):
        while not self.stop_ev.wait(0.2):
            with self.lock:
                if time.monotonic() - self.last_print >= 5.0:
                    self._emit()

    def finish(self):
        self.stop_ev.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1.0)


def _row_passed(rec, ok):
    return bool(ok and rec["output"] is not None and rec["result"]["passed"] is not False)


def run(args):
    dry = getattr(args, "dry_run", False)
    if args.output is None and not dry:
        return _err("--output is required")
    try:
        is_multi, cfgs, all_names = load_config(args.config, args)
        if args.output is None:
            args.output = os.curdir
        io = resolve_io(args, is_multi, cfgs, all_names)
        all_rows = []
        for cfg, (inp, _) in zip(cfgs, io):
            try:
                all_rows.append(load_input(inp, cfg))
            except ConfigError as e:
                if is_multi:
                    raise ConfigError("task '%s': %s" % (cfg["name"], e))
                raise
    except ConfigError as e:
        return _err(e)

    if dry:
        return dry_run(cfgs, all_rows, is_multi)

    if is_multi:
        try:
            os.makedirs(args.output, exist_ok=True)
        except OSError as e:
            return _err("cannot create output directory %s: %s" % (args.output, e))

    resume = getattr(args, "resume", False)
    skipped = [0] * len(cfgs)
    if resume:
        try:
            for t, (cfg, (_, outp)) in enumerate(zip(cfgs, io)):
                skipped[t] = min(prepare_resume(outp, cfg), len(all_rows[t]))
                all_rows[t] = all_rows[t][skipped[t]:]
        except ConfigError as e:
            return _err(e)

    out_files = []
    try:
        for _, outp in io:
            out_files.append(open(outp, "a" if resume else "w", encoding="utf-8"))
    except OSError as e:
        for f in out_files:
            f.close()
        return _err("cannot open output file: %s" % e)

    cost_configured = any(c.get("cost") is not None for c in cfgs) or \
        getattr(args, "budget", None) is not None
    budgets = [c["cost"]["budget"] for c in cfgs
               if c.get("cost") is not None and c["cost"].get("budget") is not None]
    cost = CostTracker(min(budgets) if budgets else None)

    stats = Stats()
    groups = {}
    group_of = []
    task_stats = []
    clients = []
    for cfg in cfgs:
        key = (cfg["api_url"], cfg["rpm"], cfg["tpm"], cfg["max_concurrent"])
        if key not in groups:
            groups[key] = {"limiter": RateLimiter(cfg["rpm"], cfg["tpm"], cfg["max_concurrent"]),
                           "jobs": 0}
        group_of.append(key)
        ts = Stats()
        task_stats.append(ts)
        clients.append(Client(cfg, MultiStats(stats, ts), groups[key]["limiter"], cost))

    # Interleave rows from all tasks (round-robin) so tasks progress together.
    jobs = []
    longest = max([len(r) for r in all_rows] or [0])
    for i in range(longest):
        for t, rows in enumerate(all_rows):
            if i < len(rows):
                jobs.append((t, i))
                groups[group_of[t]]["jobs"] += 1

    show_eval = any(c["evaluation"] is not None or c.get("output_schema") is not None
                    for c in cfgs)
    progress = None
    if getattr(args, "progress", False):
        progress = Progress(len(jobs), show_eval, cost if cost_configured else None, stats)
        progress.begin()

    written = [0] * len(cfgs)
    passed_counts = [0] * len(cfgs)
    solutions = [0] * len(cfgs)
    stopped = [False] * len(cfgs)

    def write_row(t, rec, ok):
        out_files[t].write(json.dumps(rec, ensure_ascii=False) + "\n")
        out_files[t].flush()
        written[t] += 1
        if isinstance(rec["output"], list):
            solutions[t] += len(rec["output"])
        elif rec["output"] is not None:
            solutions[t] += 1
        if _row_passed(rec, ok):
            passed_counts[t] += 1

    executors = []
    try:
        if jobs:
            seq = Sequencer()
            ticket_of = {ti: k for k, ti in enumerate(jobs)}

            def job(ti):
                t, i = ti
                cfg, row = cfgs[t], all_rows[t][i]
                ticket = ticket_of[ti]
                seq.begin(ticket)
                try:
                    if cost.exceeded:
                        return None
                    return process_row(cfg, clients[t], row)
                except BudgetExceeded:
                    return None
                except Exception as e:  # defensive: never lose a row
                    if cfg.get("list_format"):
                        return ({"input": row, "output": [],
                                 "result": {"passed": 0, "failed": 1, "attempts": 1},
                                 "meta": [{"model": cfg["model"], "error": str(e),
                                           "icl_setup": None,
                                           "evaluation_passed": None}]}, False)
                    return ({"input": row, "output": None,
                             "result": _base_result(cfg["evaluation"], False, None, 1),
                             "meta": {"model": cfg["model"], "error": str(e)}}, False)
                finally:
                    seq.finish(ticket)

            pools = {}
            for key, g in groups.items():
                if not g["jobs"]:
                    continue
                if key[3] is not None:
                    workers = key[3]
                else:
                    workers = int(max(16, key[1])) if key[1] is not None else 128
                workers = int(max(1, min(workers, g["jobs"], 512)))
                pools[key] = ThreadPoolExecutor(max_workers=workers)
                executors.append(pools[key])

            def on_done(fut):
                if progress is None:
                    return
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res is not None:
                    progress.update(_row_passed(res[0], res[1]))

            futures = []
            for ti in jobs:
                fut = pools[group_of[ti[0]]].submit(job, ti)
                fut.add_done_callback(on_done)
                futures.append((ti, fut))

            for (t, i), fut in futures:
                res = fut.result()
                if res is None:
                    stopped[t] = True
                    continue
                if stopped[t]:
                    continue
                write_row(t, res[0], res[1])
    finally:
        for ex in executors:
            ex.shutdown(wait=True)
        if progress is not None:
            progress.finish()
        for f in out_files:
            f.close()

    tasks_summary = {}
    total = passed_total = 0
    for t, cfg in enumerate(cfgs):
        n = written[t]
        passed = passed_counts[t]
        total += n
        passed_total += passed
        ts = {
            "total": n,
            "passed": passed,
            "failed": n - passed,
            "total_solutions": solutions[t],
            "avg_solutions_per_input": (solutions[t] / n) if n else 0.0,
            "total_prompt_tokens": task_stats[t].prompt_tokens,
            "total_completion_tokens": task_stats[t].completion_tokens,
            "total_api_calls": task_stats[t].api_calls,
        }
        if resume:
            ts["resumed_from"] = skipped[t]
        tasks_summary[cfg["name"] if cfg["name"] is not None else "task"] = ts

    if stats.first_request is not None and stats.last_response is not None:
        elapsed = max(0.0, stats.last_response - stats.first_request)
    else:
        elapsed = 0.0
    throughput = (stats.api_calls / elapsed * 60.0) if elapsed > 0 else 0.0
    summary = {"total": total}
    if resume:
        summary["resumed_from"] = sum(skipped)
    summary.update({
        "passed": passed_total,
        "failed": total - passed_total,
        "total_prompt_tokens": stats.prompt_tokens,
        "total_completion_tokens": stats.completion_tokens,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    })
    if cost_configured:
        summary["cost"] = cost.summary()
    if is_multi:
        summary["tasks"] = tasks_summary
    print(json.dumps(summary))
    sys.stdout.flush()
    return 0


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print("error: %s" % message, file=sys.stderr)
        sys.exit(1)


def main(argv=None):
    parser = _Parser(prog="rejector.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("run", help="run a task")
    p.error = parser.error
    p.add_argument("--config", required=True)
    p.add_argument("--input", action="append")
    p.add_argument("--input-dir", dest="input_dir")
    p.add_argument("--output")
    p.add_argument("--task", action="append")
    p.add_argument("--eval-model", dest="eval_model")
    p.add_argument("--api-url", dest="api_url")
    p.add_argument("--model")
    p.add_argument("--rpm", type=int)
    p.add_argument("--tpm", type=int)
    p.add_argument("--max-concurrent", dest="max_concurrent", type=int)
    p.add_argument("--budget", type=float)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    p.add_argument("--progress", action="store_true")
    p.add_argument("--max-tokens", dest="max_tokens", type=int)
    p.add_argument("--scheme", choices=SCHEMES)
    p.add_argument("--temperature", type=float)
    p.add_argument("--n", type=int)
    p.add_argument("--num-solutions", dest="num_solutions", type=int)
    p.add_argument("--icl-strategy", dest="icl_strategy", choices=ICL_STRATEGIES)
    p.add_argument("--icl-k", dest="icl_k", type=int)
    p.add_argument("--api-type", dest="api_type", choices=API_TYPES)
    p.add_argument("--chat-template", dest="chat_template", choices=CHAT_TEMPLATES)
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.print_usage(sys.stderr)
        print("error: a command is required (run)", file=sys.stderr)
        return 1
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
