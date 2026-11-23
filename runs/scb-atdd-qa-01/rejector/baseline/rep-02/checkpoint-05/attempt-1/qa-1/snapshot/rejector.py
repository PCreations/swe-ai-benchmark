#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import json
import os
import random
import shlex
import re
import signal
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
TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
ICL_STRATEGIES = ("fixed", "random", "round_robin")
EVAL_TYPES = ("exact_match", "contains", "regex", "script", "llm_judge")
EXTRACTS = ("last_number", "last_line", "full", "letter", "first_number")
MAX_HTTP_TRIES = 3
REQUEST_TIMEOUT = 600
SCRIPT_TIMEOUT = 10
RESPONSE_KEY = "__response__"
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+")
FIRST_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?|-?\.\d+")
LETTER_PATTERNS = (
    re.compile(r"answer\s*(?:is|:)?\s*[:\-]?\s*\(?([A-D])\b", re.IGNORECASE),
    re.compile(r"\(([A-D])\)"),
    re.compile(r"\b([A-D])\)"),
    re.compile(r"\b([A-D])\b"),
)


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("error: %s\n" % message)
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py")
    sub = p.add_subparsers(dest="command", parser_class=_Parser)
    r = sub.add_parser("run", help="run a task")
    r.add_argument("--config", required=True)
    r.add_argument("--input", action="append", default=None)
    r.add_argument("--input-dir", dest="input_dir")
    r.add_argument("--output", required=True)
    r.add_argument("--task", action="append", dest="task", default=None)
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
    r.add_argument("--tpm", type=int)
    r.add_argument("--max-concurrent", dest="max_concurrent", type=int)
    r.add_argument("--budget", type=float)
    r.add_argument("--resume", action="store_true")
    r.add_argument("--dry-run", dest="dry_run", action="store_true")
    r.add_argument("--progress", action="store_true")
    return p


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _read_yaml(path):
    if yaml is None:
        raise ConfigError("PyYAML is required (pip install -r requirements.txt)")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config %s: %s" % (path, e))


SECTION_KEYS = ("prompt", "generation", "evaluation", "icl", "rate_limits", "cost")


def merge_task(defaults, task, prefix):
    """Merge a task mapping over defaults (nested sections merged one level)."""
    merged = {}
    for k, v in defaults.items():
        merged[k] = dict(v) if isinstance(v, dict) else v
    for k, v in task.items():
        if k in SECTION_KEYS and isinstance(v, dict) and isinstance(merged.get(k), dict):
            base = merged[k]
            base.update(v)
            merged[k] = base
        elif k in SECTION_KEYS and v is None and k in merged:
            continue
        else:
            merged[k] = v
    return merged


def _template_pair(obj, where):
    if not isinstance(obj, dict):
        raise ConfigError("%s is required and must be a mapping" % where)
    system = obj.get("system")
    user = obj.get("user")
    if system is not None and not isinstance(system, str):
        raise ConfigError("%s.system must be a string" % where)
    if not isinstance(user, str):
        raise ConfigError("%s.user is required and must be a string" % where)
    return system, user


def parse_task(task, args, name, prefix):
    if not isinstance(task, dict):
        raise ConfigError("%s must be a mapping" % prefix)
    cfg = {"name": name}
    cfg["api_url"] = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["model"] = args.model if args.model is not None else task.get("model")
    rl = task.get("rate_limits")
    if rl is None:
        rl = {}
    if not isinstance(rl, dict):
        raise ConfigError("%s.rate_limits must be a mapping" % prefix)
    for key, attr in (("rpm", "rpm"), ("tpm", "tpm"), ("max_concurrent", "max_concurrent")):
        v = getattr(args, attr, None)
        if v is None:
            v = rl.get(key)
            if v is None and key == "rpm":
                v = task.get("rpm")  # legacy top-level rpm
        if v is not None and (not _is_int(v) or v <= 0):
            raise ConfigError("%s.rate_limits.%s must be a positive integer" % (prefix, key))
        cfg[key] = v

    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise ConfigError("%s.api_url is required and must be a non-empty string" % prefix)
    cfg["api_url"] = cfg["api_url"].strip().rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise ConfigError("%s.model is required and must be a non-empty string" % prefix)

    cost = task.get("cost")
    if cost is not None and not isinstance(cost, dict):
        raise ConfigError("%s.cost must be a mapping" % prefix)
    if cost is None and getattr(args, "budget", None) is None:
        cfg["cost"] = None
    else:
        cost = cost or {}
        c = {}
        for key in ("prompt_cost_per_1k", "completion_cost_per_1k"):
            v = cost.get(key, 0.0)
            if v is None:
                v = 0.0
            if not _is_num(v) or v < 0:
                raise ConfigError("%s.cost.%s must be a non-negative number" % (prefix, key))
            c[key] = float(v)
        b = args.budget if getattr(args, "budget", None) is not None else cost.get("budget")
        if b is not None and (not _is_num(b) or b < 0):
            raise ConfigError("%s.cost.budget must be a non-negative number" % prefix)
        c["budget"] = None if b is None else float(b)
        cfg["cost"] = c

    schema = task.get("output_schema")
    if schema is not None:
        if not isinstance(schema, dict):
            raise ConfigError("%s.output_schema must be a mapping" % prefix)
        try:
            _check_schema(schema)
        except (ValueError, re.error) as e:
            raise ConfigError("%s.output_schema is invalid: %s" % (prefix, e))
    cfg["output_schema"] = schema

    cfg["system"], cfg["user"] = _template_pair(task.get("prompt"), prefix + ".prompt")

    gen = task.get("generation")
    if gen is None:
        gen = {}
    if not isinstance(gen, dict):
        raise ConfigError("%s.generation must be a mapping" % prefix)
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError("%s.generation.scheme must be one of %s, got %r"
                          % (prefix, "/".join(SCHEMES), scheme))
    temperature = args.temperature if args.temperature is not None else gen.get("temperature")
    if args.max_tokens is not None:
        max_tokens = args.max_tokens
    else:
        max_tokens = gen.get("max_tokens", task.get("max_tokens", 512))
    n = args.n if args.n is not None else gen.get("n", 1)

    if not _is_int(max_tokens) or max_tokens <= 0:
        raise ConfigError("%s.generation.max_tokens must be a positive integer" % prefix)
    if temperature is not None and not _is_num(temperature):
        raise ConfigError("%s.generation.temperature must be a number" % prefix)

    if scheme == "greedy":
        temperature = 0.0
        n = 1
    elif scheme == "agentic":
        if temperature is None:
            temperature = 0.0
        if temperature < 0:
            raise ConfigError("%s.generation.temperature must be >= 0" % prefix)
        n = 1
        mi = gen.get("max_iterations", 10)
        if mi is None:
            mi = 10
        if not _is_int(mi) or mi < 1:
            raise ConfigError("%s.generation.max_iterations must be a positive integer"
                              % prefix)
        cfg["max_iterations"] = mi
    else:
        if temperature is None:
            temperature = 1.0
        if temperature <= 0:
            raise ConfigError("%s.generation.temperature must be > 0 for scheme %r "
                              "(got %r)" % (prefix, scheme, temperature))
        if scheme == "sample":
            n = 1
        else:
            if not _is_int(n) or n < 1:
                raise ConfigError("%s.generation.n must be a positive integer for "
                                  "rejection scheme" % prefix)
    cfg["scheme"] = scheme
    cfg["temperature"] = float(temperature)
    cfg["max_tokens"] = max_tokens
    cfg["n"] = n

    ns = args.num_solutions if args.num_solutions is not None else task.get("num_solutions", 1)
    if ns is None:
        ns = 1
    if not _is_int(ns) or ns < 1:
        raise ConfigError("%s.num_solutions must be a positive integer" % prefix)
    cfg["num_solutions"] = ns
    cfg["icl"] = parse_icl(task.get("icl"), cfg, args, prefix)
    cfg["list_format"] = cfg["icl"] is not None or ns > 1
    ma = gen.get("max_attempts")
    if ma is None:
        ma = 3 * ns
    if not _is_int(ma) or ma < 1:
        raise ConfigError("%s.generation.max_attempts must be a positive integer" % prefix)
    cfg["max_attempts"] = ma

    cfg["evaluation"] = parse_evaluation(task.get("evaluation"), scheme, cfg, args, prefix)

    of = task.get("output_field")
    if not isinstance(of, str) or not of:
        raise ConfigError("%s.output_field is required and must be a non-empty string"
                          % prefix)
    cfg["output_field"] = of

    api_type = args.api_type if args.api_type is not None else task.get("api_type", "chat")
    if api_type is None:
        api_type = "chat"
    if api_type not in API_TYPES:
        raise ConfigError("%s.api_type must be one of %s, got %r"
                          % (prefix, "/".join(API_TYPES), api_type))
    tmpl = args.chat_template if args.chat_template is not None \
        else task.get("chat_template")
    if tmpl is None:
        tmpl = "chatml"
    if tmpl not in CHAT_TEMPLATES:
        raise ConfigError("%s.chat_template must be one of %s, got %r"
                          % (prefix, "/".join(CHAT_TEMPLATES), tmpl))
    cfg["api_type"] = api_type
    cfg["chat_template"] = tmpl
    cfg["tools"] = parse_tools(task.get("tools"), prefix, args)
    return cfg


def parse_tools(tools, prefix, args):
    p = prefix + ".tools"
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ConfigError("%s must be a list" % p)
    out = []
    seen = set()
    for i, t in enumerate(tools):
        w = "%s[%d]" % (p, i)
        if not isinstance(t, dict):
            raise ConfigError("%s must be a mapping" % w)
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("%s.name is required and must be a non-empty string" % w)
        if name in seen:
            raise ConfigError("%s: duplicate tool name %r" % (w, name))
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
        htype = h.get("type")
        if htype not in HANDLER_TYPES:
            raise ConfigError("%s.handler.type must be one of %s, got %r"
                              % (w, "/".join(HANDLER_TYPES), htype))
        handler = {"type": htype}
        if htype == "static_map":
            mapping = h.get("mapping")
            if mapping is None:
                mapping = {}
            if not isinstance(mapping, dict):
                raise ConfigError("%s.handler.mapping must be a mapping" % w)
            handler["mapping"] = {str(k): _fmt(v) for k, v in mapping.items()}
            d = h.get("default", "NOT_FOUND")
            handler["default"] = "NOT_FOUND" if d is None else _fmt(d)
            req = params.get("required")
            key = None
            if isinstance(req, list) and req:
                key = req[0]
            elif isinstance(params.get("properties"), dict) and params["properties"]:
                key = next(iter(params["properties"]))
            handler["key"] = key
        elif htype == "script":
            cmd = h.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise ConfigError("%s.handler.command is required for script handlers" % w)
            af = h.get("arg_field")
            if not isinstance(af, str) or not af:
                raise ConfigError("%s.handler.arg_field is required for script handlers" % w)
            to = h.get("timeout", SCRIPT_TIMEOUT)
            if to is None:
                to = SCRIPT_TIMEOUT
            if not _is_num(to) or to <= 0:
                raise ConfigError("%s.handler.timeout must be a positive number" % w)
            try:
                handler["argv"] = shlex.split(cmd)
            except ValueError as e:
                raise ConfigError("%s.handler.command is invalid: %s" % (w, e))
            handler["arg_field"] = af
            handler["timeout"] = to
        out.append({"name": name, "description": desc, "parameters": params,
                    "handler": handler})
    return out


def _check_example(ex, where):
    if not isinstance(ex, dict):
        raise ConfigError("%s must be a mapping with 'input' and 'output'" % where)
    for key in ("input", "output"):
        if key not in ex:
            raise ConfigError("%s is missing required key '%s' (must contain both "
                              "'input' and 'output')" % (where, key))
    if not isinstance(ex["input"], dict):
        raise ConfigError("%s.input must be an object" % where)
    if not isinstance(ex["output"], str):
        raise ConfigError("%s.output must be a string" % where)
    return {"input": ex["input"], "output": ex["output"]}


def _load_icl_file(path, where):
    examples = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError as e:
                    raise ConfigError("%s: %s line %d is not valid JSON: %s"
                                      % (where, path, lineno, e))
                examples.append(_check_example(obj, "%s: %s line %d" % (where, path, lineno)))
    except OSError as e:
        raise ConfigError("%s: cannot read ICL file %s: %s" % (where, path, e))
    return examples


def parse_icl(icl, cfg, args, prefix):
    p = prefix + ".icl"
    if icl is None:
        return None
    if not isinstance(icl, dict):
        raise ConfigError("%s must be a mapping" % p)
    setups_raw = icl.get("setups")
    if not isinstance(setups_raw, list) or not setups_raw:
        raise ConfigError("%s.setups must be a non-empty list" % p)
    base_dir = getattr(args, "_config_dir", ".")
    setups = []
    for i, s in enumerate(setups_raw):
        w = "%s.setups[%d]" % (p, i)
        if not isinstance(s, dict):
            raise ConfigError("%s must be a mapping" % w)
        name = s.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("%s.name is required and must be a non-empty string" % w)
        has_ex = s.get("examples") is not None
        has_file = s.get("file") is not None
        if has_ex == has_file:
            raise ConfigError("%s must define exactly one of 'examples' or 'file'" % w)
        if has_ex:
            exs = s["examples"]
            if not isinstance(exs, list):
                raise ConfigError("%s.examples must be a list" % w)
            examples = [_check_example(e, "%s.examples[%d]" % (w, j))
                        for j, e in enumerate(exs)]
        else:
            fp = s["file"]
            if not isinstance(fp, str) or not fp:
                raise ConfigError("%s.file must be a non-empty string" % w)
            if not os.path.isabs(fp):
                fp = os.path.join(base_dir, fp)
            examples = _load_icl_file(fp, w)
        setups.append({"name": name, "examples": examples})
    k = args.icl_k if args.icl_k is not None else icl.get("k")
    if k is not None and (not _is_int(k) or k < 0):
        raise ConfigError("%s.k must be a non-negative integer" % p)
    strategy = args.icl_strategy if args.icl_strategy is not None \
        else icl.get("strategy", "fixed")
    if strategy is None:
        strategy = "fixed"
    if strategy not in ICL_STRATEGIES:
        raise ConfigError("%s.strategy must be one of %s, got %r"
                          % (p, "/".join(ICL_STRATEGIES), strategy))
    if k is not None:
        for s in setups:
            s["examples"] = s["examples"][:k]
    # Render example turns now so template errors surface before any request.
    for s in setups:
        turns = []
        for j, ex in enumerate(s["examples"]):
            try:
                u = render(cfg["user"], ex["input"], j, "prompt.user")
            except ConfigError as e:
                raise ConfigError("%s setup %r example: %s" % (p, s["name"], e))
            turns.append({"role": "user", "content": u})
            turns.append({"role": "assistant", "content": ex["output"]})
        s["turns"] = turns
    return {"setups": setups, "strategy": strategy, "k": k}


def parse_evaluation(ev, scheme, cfg, args, prefix):
    p = prefix + ".evaluation"
    if ev is None:
        if scheme == "rejection" and cfg.get("output_schema") is None:
            raise ConfigError("%s (or output_schema) is required for the rejection scheme"
                              % p)
        return None
    if not isinstance(ev, dict):
        raise ConfigError("%s must be a mapping" % p)
    etype = ev.get("type")
    if etype not in EVAL_TYPES:
        raise ConfigError("%s.type must be one of %s, got %r"
                          % (p, "/".join(EVAL_TYPES), etype))
    default_extract = "first_number" if etype == "llm_judge" else "full"
    extract = ev.get("extract", default_extract)
    if extract is None:
        extract = default_extract
    if extract not in EXTRACTS:
        raise ConfigError("%s.extract must be one of %s, got %r"
                          % (p, "/".join(EXTRACTS), extract))
    e = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
    if etype in ("exact_match", "contains"):
        af = ev.get("answer_field")
        if not isinstance(af, str) or not af:
            raise ConfigError("%s.answer_field is required for evaluation type %r"
                              % (p, etype))
        e["answer_field"] = af
    elif etype == "regex":
        pat = ev.get("pattern")
        if not isinstance(pat, str) or not pat:
            raise ConfigError("%s.pattern is required for evaluation type 'regex'" % p)
        try:
            e["regex"] = re.compile(pat)
        except re.error as ex:
            raise ConfigError("%s.pattern is not a valid regex: %s" % (p, ex))
        e["pattern"] = pat
    elif etype == "script":
        tmpl = ev.get("command_template")
        if not isinstance(tmpl, str) or not tmpl.strip():
            raise ConfigError("%s.command_template is required for evaluation type "
                              "'script'" % p)
        code = ev.get("success_exit_code", 0)
        if code is None:
            code = 0
        if not _is_int(code):
            raise ConfigError("%s.success_exit_code must be an integer" % p)
        e["command_template"] = tmpl
        e["success_exit_code"] = code
    else:  # llm_judge
        e["judge_system"], e["judge_user"] = _template_pair(ev.get("judge_prompt"),
                                                            p + ".judge_prompt")
        thr = ev.get("threshold")
        if not _is_num(thr):
            raise ConfigError("%s.threshold is required and must be a number" % p)
        e["threshold"] = thr
        model = args.eval_model if args.eval_model is not None else ev.get("model")
        if model is None:
            model = cfg["model"]
        if not isinstance(model, str) or not model.strip():
            raise ConfigError("%s.model must be a non-empty string" % p)
        e["model"] = model
    return e


def load_configs(path, args):
    """Return (is_multi, [task_cfg, ...]) for the selected tasks."""
    raw = _read_yaml(path)
    if not isinstance(raw, dict):
        raise ConfigError("config must be a mapping")
    selected = args.task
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
                    raise ConfigError("unknown task %r (config defines task %r)" % (s, name))
        return False, [parse_task(task, args, name, "task")]

    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("config must contain a 'task' mapping or a non-empty "
                          "'tasks' mapping")
    defaults = raw.get("defaults")
    if defaults is None:
        defaults = {}
    if not isinstance(defaults, dict):
        raise ConfigError("config 'defaults' must be a mapping")
    names = [str(k) for k in tasks.keys()]
    by_name = {str(k): v for k, v in tasks.items()}
    if selected:
        order = []
        for s in selected:
            if s not in by_name:
                raise ConfigError("unknown task %r; available: %s" % (s, ", ".join(names)))
            if s not in order:
                order.append(s)
        # preserve config order
        chosen = [nm for nm in names if nm in order]
    else:
        chosen = names
    cfgs = []
    for nm in chosen:
        t = by_name[nm]
        if t is None:
            t = {}
        if not isinstance(t, dict):
            raise ConfigError("tasks.%s must be a mapping" % nm)
        merged = merge_task(defaults, t, "tasks." + nm)
        cfgs.append(parse_task(merged, args, nm, "tasks." + nm))
    return True, cfgs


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
                except ValueError as e:
                    raise ConfigError("%s: invalid JSON on input line %d: %s"
                                      % (path, lineno, e))
                if not isinstance(obj, dict):
                    raise ConfigError("%s: input line %d is not a JSON object"
                                      % (path, lineno))
                rows.append(obj)
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    return rows


def _fmt(v):
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def render(template, row, idx, which, response=None, keep_response=False):
    def sub(m):
        key = m.group(1)
        if key == RESPONSE_KEY:
            if keep_response:
                return m.group(0)
            if response is not None:
                return response
        if key not in row:
            raise ConfigError("row %d: missing field '%s' referenced by %s"
                              % (idx, key, which))
        return _fmt(row[key])
    return PLACEHOLDER_RE.sub(sub, template)


def check_fields(template, row, idx, which):
    for key in PLACEHOLDER_RE.findall(template):
        if key != RESPONSE_KEY and key not in row:
            raise ConfigError("row %d: missing field '%s' referenced by %s"
                              % (idx, key, which))


def build_messages(cfg, rows):
    out = []
    ev = cfg["evaluation"]
    tag = "" if cfg["name"] is None else "task %s: " % cfg["name"]
    try:
        for i, row in enumerate(rows):
            head = []
            if cfg["system"] is not None:
                head.append({"role": "system",
                             "content": render(cfg["system"], row, i, "prompt.system")})
            final = {"role": "user", "content": render(cfg["user"], row, i, "prompt.user")}
            if cfg.get("icl") is not None:
                msgs = [head + s["turns"] + [final] for s in cfg["icl"]["setups"]]
            else:
                msgs = head + [final]
            if ev is not None:
                if ev["answer_field"] is not None and ev["answer_field"] not in row:
                    raise ConfigError("row %d: missing field '%s' (evaluation.answer_field)"
                                      % (i, ev["answer_field"]))
                if ev["type"] == "script":
                    check_fields(ev["command_template"], row, i,
                                 "evaluation.command_template")
                elif ev["type"] == "llm_judge":
                    if ev["judge_system"] is not None:
                        check_fields(ev["judge_system"], row, i,
                                     "evaluation.judge_prompt.system")
                    check_fields(ev["judge_user"], row, i, "evaluation.judge_prompt.user")
            out.append(msgs)
    except ConfigError as e:
        raise ConfigError(tag + str(e))
    return out


# --------------------------------------------------------------------------
# Structured output (JSON Schema draft 7 subset)
# --------------------------------------------------------------------------

SCHEMA_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def _check_schema(schema):
    """Light sanity check of a schema; raises ValueError / re.error."""
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise ValueError("schema must be a mapping")
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        for x in ts:
            if x not in SCHEMA_TYPES:
                raise ValueError("unknown type %r" % (x,))
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise ValueError("pattern must be a string")
        re.compile(schema["pattern"])
    req = schema.get("required")
    if req is not None and not isinstance(req, list):
        raise ValueError("required must be a list")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise ValueError("enum must be a list")
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            raise ValueError("properties must be a mapping")
        for v in props.values():
            _check_schema(v)
    items = schema.get("items")
    if items is not None:
        for v in (items if isinstance(items, list) else [items]):
            _check_schema(v)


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
    if t == "null":
        return v is None
    if t == "boolean":
        return isinstance(v, bool)
    if t == "integer":
        return _is_int(v) or (isinstance(v, float) and v.is_integer())
    if t == "number":
        return _is_num(v)
    if t == "string":
        return isinstance(v, str)
    if t == "array":
        return isinstance(v, list)
    if t == "object":
        return isinstance(v, dict)
    return False


def _json_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_num(a) and _is_num(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    return type(a) == type(b) and a == b


def _join(path, key):
    if isinstance(key, int):
        return "%s[%d]" % (path, key)
    return key if not path else "%s.%s" % (path, key)


def schema_errors(schema, v, path=""):
    """Return the first validation error message, or None if valid."""
    if schema is True or schema is None:
        return None
    if schema is False:
        return "Value at %s is not allowed" % (path or "root")
    where = ("Field '%s'" % path) if path else "Value"
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        if not any(_type_ok(v, x) for x in ts):
            return "%s must be of type %s, got %s" % (where, " or ".join(ts), _json_type(v))
    if "enum" in schema:
        if not any(_json_eq(v, e) for e in schema["enum"]):
            return "%s must be one of %s, got %s" % (
                where, json.dumps(schema["enum"], ensure_ascii=False),
                json.dumps(v, ensure_ascii=False))
    if _is_num(v):
        mn, mx = schema.get("minimum"), schema.get("maximum")
        if _is_num(mn) and v < mn:
            return "%s must be >= %s, got %s" % (where, mn, v)
        if _is_num(mx) and v > mx:
            return "%s must be <= %s, got %s" % (where, mx, v)
    if isinstance(v, str):
        mn, mx = schema.get("minLength"), schema.get("maxLength")
        if _is_int(mn) and len(v) < mn:
            return "%s must have length >= %d, got %d" % (where, mn, len(v))
        if _is_int(mx) and len(v) > mx:
            return "%s must have length <= %d, got %d" % (where, mx, len(v))
        pat = schema.get("pattern")
        if isinstance(pat, str) and not re.search(pat, v):
            return "%s does not match pattern %r" % (where, pat)
    if isinstance(v, dict):
        for k in schema.get("required") or []:
            if k not in v:
                return "Missing required field: %s" % _join(path, k)
        props = schema.get("properties")
        if isinstance(props, dict):
            for k, sub in props.items():
                if k in v:
                    err = schema_errors(sub, v[k], _join(path, k))
                    if err:
                        return err
    if isinstance(v, list):
        items = schema.get("items")
        if isinstance(items, list):
            for i, (x, sub) in enumerate(zip(v, items)):
                err = schema_errors(sub, x, _join(path, i))
                if err:
                    return err
        elif items is not None:
            for i, x in enumerate(v):
                err = schema_errors(items, x, _join(path, i))
                if err:
                    return err
    return None


_FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


def validate_output(schema, text):
    """Return (ok, parsed_value, error_message)."""
    s = (text or "").strip()
    err = None
    value = None
    try:
        value = json.loads(s)
    except ValueError as e:
        err = str(e)
    if err is not None:
        m = _FENCE_RE.match(s)
        if m:
            try:
                value = json.loads(m.group(1).strip())
                err = None
            except ValueError:
                pass
    if err is not None:
        return False, None, "Invalid JSON: %s" % err
    err = schema_errors(schema, value)
    if err:
        return False, None, err
    return True, value, None


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def extract_answer(text, method):
    if text is None:
        return None
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        if not nums:
            return None
        return nums[-1].replace(",", "")
    if method == "first_number":
        m = FIRST_NUMBER_RE.search(text)
        return m.group(0) if m else None
    if method == "letter":
        for pat in LETTER_PATTERNS:
            m = pat.search(text)
            if m:
                return m.group(1)
        return None
    if method == "last_line":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else None
    return text.strip()


def _num(s):
    try:
        return float(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def answers_equal(extracted, expected):
    if extracted is None:
        return False
    exp = _fmt(expected).strip()
    ext = extracted.strip()
    if ext == exp:
        return True
    a, b = _num(ext), _num(exp)
    if a is not None and b is not None:
        return abs(a - b) < 1e-9
    return False


def run_script(command, expected_code):
    """Run a shell command; return True iff it exits with expected_code."""
    try:
        proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except (OSError, ValueError) as e:
        sys.stderr.write("script evaluation failed to start: %s\n" % e)
        return False
    try:
        proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return False
    return proc.returncode == expected_code


def _score_value(s):
    v = _num(s) if s is not None else None
    if v is None:
        return None
    if v.is_integer():
        return int(v)
    return v


def check_output(cfg, text, row, idx, judge_client):
    """Schema validation (if configured) followed by evaluation.

    Returns (passed, extracted, extra, judge_meta, value, schema_info) where
    value is the parsed JSON (schema) or raw text, or None on schema failure."""
    schema = cfg.get("output_schema")
    info = {}
    value = text
    if schema is not None:
        ok, value, err = validate_output(schema, text)
        if not ok:
            return False, None, {}, None, None, {"schema_valid": False, "schema_error": err}
        info = {"schema_valid": True}
    p, ext, x, jm = evaluate(cfg["evaluation"], text, row, idx, judge_client)
    if cfg["evaluation"] is None and schema is not None:
        p = True
    return p, ext, x, jm, value, info


def evaluate(ev, text, row, idx, judge_client):
    """Return (passed, extracted_answer, extra_result, judge_meta)."""
    if ev is None:
        return None, None, {}, None
    t = ev["type"]
    if t == "exact_match":
        ext = extract_answer(text, ev["extract"])
        return answers_equal(ext, row[ev["answer_field"]]), ext, {}, None
    if t == "contains":
        ext = extract_answer(text, ev["extract"])
        needle = _fmt(row[ev["answer_field"]])
        return (needle in text), ext, {}, None
    if t == "regex":
        m = ev["regex"].search(text)
        if m:
            return True, m.group(0), {}, None
        return False, None, {}, None
    if t == "script":
        cmd = render(ev["command_template"], row, idx, "evaluation.command_template",
                     keep_response=True)
        cmd = cmd.replace("{" + RESPONSE_KEY + "}", text)
        return run_script(cmd, ev["success_exit_code"]), None, {}, None
    # llm_judge
    msgs = []
    if ev["judge_system"] is not None:
        msgs.append({"role": "system",
                     "content": render(ev["judge_system"], row, idx,
                                       "evaluation.judge_prompt.system", response=text)})
    msgs.append({"role": "user",
                 "content": render(ev["judge_user"], row, idx,
                                   "evaluation.judge_prompt.user", response=text)})
    jtext, jmeta = judge_client.complete(msgs)
    score = None
    jext = None
    if jtext is not None:
        jext = extract_answer(jtext, ev["extract"])
        score = _score_value(jext)
    passed = score is not None and score >= ev["threshold"]
    return passed, jext, {"judge_score": score}, jmeta


# --------------------------------------------------------------------------
# Chat templates (completions mode)
# --------------------------------------------------------------------------

def _tool_call_block(name, args):
    return "<tool_call>\n%s\n</tool_call>" % json.dumps(
        {"name": name, "arguments": args}, ensure_ascii=False)


def _message_text(m):
    """Plain text for a message, rendering native tool calls as text blocks."""
    content = m.get("content")
    content = "" if content is None else _fmt(content)
    tcs = m.get("tool_calls") or []
    if tcs and "<tool_call>" not in content:
        blocks = []
        for tc in tcs:
            fn = tc.get("function") or {}
            a = fn.get("arguments")
            if isinstance(a, str):
                try:
                    a = json.loads(a)
                except ValueError:
                    pass
            blocks.append(_tool_call_block(fn.get("name"), a))
        content = (content + "\n" if content else "") + "\n".join(blocks)
    return content


def tools_prompt(tools):
    specs = [{"name": t["name"], "description": t["description"],
              "parameters": t["parameters"]} for t in tools]
    return ("You have access to the following tools:\n"
            + json.dumps(specs, ensure_ascii=False, indent=2)
            + "\n\nTo call a tool, respond with one block per call in exactly this "
            "format:\n<tool_call>\n{\"name\": \"<tool name>\", \"arguments\": "
            "{<JSON arguments>}}\n</tool_call>\n"
            "Tool results will be provided in the following turn. When you have the "
            "final answer, respond with plain text and no tool calls.")


def render_chat_template(template, messages, tools=None):
    msgs = [dict(m) for m in messages]
    if tools:
        tp = tools_prompt(tools)
        if msgs and msgs[0].get("role") == "system":
            sc = msgs[0].get("content") or ""
            msgs[0]["content"] = (sc + "\n\n" + tp) if sc else tp
        else:
            msgs.insert(0, {"role": "system", "content": tp})
    if template == "chatml":
        out = []
        for m in msgs:
            out.append("<|im_start|>%s\n%s<|im_end|>\n" % (m["role"], _message_text(m)))
        out.append("<|im_start|>assistant\n")
        return "".join(out)
    if template == "llama3":
        out = ["<|begin_of_text|>"]
        for m in msgs:
            role = "ipython" if m["role"] == "tool" else m["role"]
            out.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>"
                       % (role, _message_text(m)))
        out.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(out)
    if template == "zephyr":
        out = []
        for m in msgs:
            out.append("<|%s|>\n%s</s>\n" % (m["role"], _message_text(m)))
        out.append("<|assistant|>\n")
        return "".join(out)
    # mistral
    out = []
    pending_system = None
    for m in msgs:
        role, text = m["role"], _message_text(m)
        if role == "system":
            pending_system = text if pending_system is None else pending_system + "\n\n" + text
        elif role == "user":
            if pending_system is not None:
                text = pending_system + "\n\n" + text
                pending_system = None
            out.append("[INST] %s [/INST]" % text)
        elif role == "assistant":
            out.append(" %s</s>" % text)
        else:  # tool
            out.append("[TOOL_RESULTS] %s [/TOOL_RESULTS]" % text)
    if pending_system is not None:
        out.append("[INST] %s [/INST]" % pending_system)
    return "".join(out)


def parse_text_tool_calls(text):
    calls = []
    for k, m in enumerate(TOOL_CALL_RE.finditer(text or "")):
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("name"), str):
            continue
        a = obj.get("arguments", obj.get("parameters", {}))
        if a is None:
            a = {}
        calls.append({"id": "call_%d" % k, "type": "function",
                      "function": {"name": obj["name"],
                                   "arguments": a if isinstance(a, str)
                                   else json.dumps(a, ensure_ascii=False)}})
    return calls


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

def _run_tool_script(h, args):
    val = args.get(h["arg_field"]) if isinstance(args, dict) else None
    val = "" if val is None else _fmt(val)
    try:
        proc = subprocess.Popen(h["argv"] + [val], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except (OSError, ValueError) as e:
        return "ERROR: %s" % e
    try:
        out, err = proc.communicate(timeout=h["timeout"])
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return "ERROR: timeout after %s seconds" % h["timeout"]
    out = out.decode("utf-8", "replace")
    err = err.decode("utf-8", "replace")
    if proc.returncode != 0:
        msg = err.strip() or ("process exited with code %d" % proc.returncode)
        return "ERROR: %s" % msg
    return out.strip()


def execute_tool(tools_by_name, name, args):
    tool = tools_by_name.get(name)
    if tool is None:
        return "ERROR: unknown tool %r" % name
    h = tool["handler"]
    try:
        if h["type"] == "echo":
            return json.dumps(args, ensure_ascii=False)
        if h["type"] == "static_map":
            key = h["key"]
            val = args.get(key) if isinstance(args, dict) and key is not None else None
            if val is None:
                return h["default"]
            return h["mapping"].get(_fmt(val), h["default"])
        return _run_tool_script(h, args)
    except Exception as e:  # defensive
        return "ERROR: %s" % e


def openai_tools(tools):
    return [{"type": "function",
             "function": {"name": t["name"], "description": t["description"],
                          "parameters": t["parameters"]}} for t in tools]


# --------------------------------------------------------------------------
# HTTP client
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
    """Raised when a request may not be sent because the budget is spent."""


class CostTracker:
    def __init__(self):
        self.lock = threading.Lock()
        self.prompt = 0.0
        self.completion = 0.0

    @property
    def total(self):
        return self.prompt + self.completion

    def add(self, p, c):
        with self.lock:
            self.prompt += p
            self.completion += c


class Limiter:
    """Per-task scheduler: sliding-window RPM/TPM, concurrency cap, budget."""

    WINDOW = 60.0

    def __init__(self, rpm=None, tpm=None, max_concurrent=None, budget=None,
                 cost_tracker=None):
        self.rpm = rpm
        self.tpm = tpm
        self.max_concurrent = max_concurrent
        self.budget = budget
        self.cost = cost_tracker
        self.cond = threading.Condition()
        self.req_times = []
        self.tokens = []  # entries: [timestamp|None (pending), tokens]
        self.inflight = 0

    def exhausted(self):
        return (self.budget is not None and self.cost is not None
                and self.cost.total >= self.budget)

    def _prune(self, now):
        cut = now - self.WINDOW
        if self.req_times and self.req_times[0] <= cut:
            self.req_times = [t for t in self.req_times if t > cut]
        if self.tokens:
            self.tokens = [e for e in self.tokens if e[0] is None or e[0] > cut]

    def _holding_slot(self):
        return getattr(_tls, "slot_owner", None) is self

    def acquire_slot(self):
        """Hold one concurrency slot for a whole agentic loop."""
        with self.cond:
            while True:
                if self.exhausted():
                    raise BudgetExceeded()
                if self.max_concurrent is None or self.inflight < self.max_concurrent:
                    self.inflight += 1
                    _tls.slot_owner = self
                    return
                self.cond.wait(0.5)

    def release_slot(self):
        with self.cond:
            if getattr(_tls, "slot_owner", None) is self:
                _tls.slot_owner = None
                self.inflight -= 1
                self.cond.notify_all()

    def acquire(self, est_tokens):
        """Block until a request may be sent. Returns a handle for release()."""
        held = self._holding_slot()
        with self.cond:
            while True:
                if self.exhausted():
                    raise BudgetExceeded()
                now = time.monotonic()
                self._prune(now)
                waits = []
                ok = True
                if not held and self.max_concurrent is not None \
                        and self.inflight >= self.max_concurrent:
                    ok = False
                    waits.append(0.5)
                if self.rpm is not None and len(self.req_times) >= self.rpm:
                    ok = False
                    waits.append(self.req_times[0] + self.WINDOW - now)
                if self.tpm is not None:
                    used = sum(e[1] for e in self.tokens)
                    if used > 0 and used + est_tokens > self.tpm:
                        ok = False
                        done = [e[0] for e in self.tokens if e[0] is not None]
                        waits.append((min(done) + self.WINDOW - now) if done else 0.5)
                if ok:
                    self.req_times.append(now)
                    entry = [None, est_tokens]
                    self.tokens.append(entry)
                    if not held:
                        self.inflight += 1
                    return (entry, held)
                self.cond.wait(max(0.005, min(min(waits), 0.5)))

    def release(self, handle, actual_tokens):
        entry, held = handle
        with self.cond:
            entry[0] = time.monotonic()
            entry[1] = actual_tokens
            if not held:
                self.inflight -= 1
            self.cond.notify_all()


def estimate_prompt_tokens(payload):
    """Word count of the rendered prompt / 0.75, rounded up."""
    words = 0
    if "prompt" in payload:
        words = len(str(payload["prompt"]).split())
    else:
        for m in payload.get("messages", []):
            words += len(_message_text(m).split())
    return int(-(-words * 4 // 3))  # ceil(words / 0.75)


_tls = threading.local()


def _dispatch_wait():
    """Before a row's first request, wait until the previous row sent its first."""
    prev = getattr(_tls, "prev_event", None)
    if prev is not None:
        prev.wait()
        _tls.prev_event = None


def _dispatch_sent():
    ev = getattr(_tls, "my_event", None)
    if ev is not None:
        ev.set()
        _tls.my_event = None


class Client:
    def __init__(self, api_url, model, temperature, max_tokens, stats_list,
                 api_type="chat", chat_template="chatml", limiter=None, costs=None,
                 rates=None):
        self.limiter = limiter
        self.costs = costs or []
        self.rates = rates
        self.api_type = api_type
        self.template = chat_template
        if api_type == "completions":
            self.url = api_url + "/v1/completions"
        else:
            self.url = api_url + "/v1/chat/completions"
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.stats_list = stats_list

    def _post(self, body):
        u = urllib.parse.urlsplit(self.url)
        if u.scheme not in ("http", "https") or not u.hostname:
            _dispatch_sent()
            raise urllib.error.URLError("unsupported url %s" % self.url)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        conn = cls(u.hostname, u.port, timeout=REQUEST_TIMEOUT)
        try:
            try:
                conn.request("POST", path, body=body, headers={
                    "Content-Type": "application/json", "Accept": "application/json"})
            finally:
                _dispatch_sent()
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                raise urllib.error.HTTPError(self.url, resp.status, resp.reason,
                                             resp.headers, None)
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def complete(self, messages):
        """One logical call (with retries). Returns (response_text|None, meta)."""
        resp, meta = self.request(messages)
        if resp is None:
            return None, meta
        return resp["text"], meta

    def request(self, messages, tools=None):
        """One logical call (with retries).

        Returns ({"text": str, "tool_calls": list}|None, meta). Tool calls are
        only parsed when `tools` is given (agentic mode)."""
        _dispatch_wait()
        if self.api_type == "completions":
            payload = {
                "model": self.model,
                "prompt": render_chat_template(self.template, messages, tools),
                "temperature": self.temperature,
                "max_tokens": self.max_tokens,
            }
        else:
            payload = {
                "model": self.model,
                "messages": messages,
                "temperature": self.temperature,
                "max_tokens": self.max_tokens,
            }
            if tools:
                payload["tools"] = openai_tools(tools)
        body = json.dumps(payload).encode("utf-8")
        agentic = tools is not None
        last_latency = 0
        est_prompt = estimate_prompt_tokens(payload)
        for attempt in range(MAX_HTTP_TRIES):
            handle = None
            if self.limiter is not None:
                handle = self.limiter.acquire(est_prompt + self.max_tokens)
            actual = est_prompt
            parsed = None
            try:
                t0 = [s.start() for s in self.stats_list][0]
                retryable = False
                data = None
                try:
                    data = self._post(body)
                except urllib.error.HTTPError as e:
                    try:
                        e.read()
                    except Exception:
                        pass
                    retryable = e.code >= 500
                except (urllib.error.URLError, http.client.HTTPException, OSError,
                        ValueError):
                    retryable = True
                t1 = [s.end() for s in self.stats_list][0]
                last_latency = int(round((t1 - t0) * 1000))
                if data is not None:
                    parsed = self._parse(data, last_latency, agentic)
                    if parsed is None:
                        u = self._meta(data.get("usage") if isinstance(data, dict)
                                       else None, None, 0)
                    else:
                        u = parsed[1]
                    if u["prompt_tokens"] or u["completion_tokens"]:
                        actual = u["prompt_tokens"] + u["completion_tokens"]
                    self._charge(u["prompt_tokens"], u["completion_tokens"])
            finally:
                if handle is not None:
                    self.limiter.release(handle, actual)
            if data is not None:
                if parsed is not None:
                    return parsed
                retryable = False
            if not retryable:
                break
            if attempt < MAX_HTTP_TRIES - 1:
                time.sleep(min(0.25 * (2 ** attempt), 2.0))
        return None, self._meta(None, None, last_latency)

    def _charge(self, pt, ct):
        if self.rates is None:
            return
        p = pt / 1000.0 * self.rates["prompt_cost_per_1k"]
        c = ct / 1000.0 * self.rates["completion_cost_per_1k"]
        for tr in self.costs:
            tr.add(p, c)

    def _meta(self, usage, finish_reason, latency):
        usage = usage if isinstance(usage, dict) else {}

        def g(k):
            v = usage.get(k, 0)
            return v if _is_int(v) else 0
        pt, ct = g("prompt_tokens"), g("completion_tokens")
        tt = usage.get("total_tokens")
        if not _is_int(tt):
            tt = pt + ct
        return {
            "model": self.model,
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": tt,
            "latency_ms": latency,
            "finish_reason": finish_reason,
        }

    def _parse(self, data, latency, agentic=False):
        tool_calls = []
        try:
            choice = data["choices"][0]
            if self.api_type == "completions":
                content = choice["text"]
                if content is None:
                    content = ""
                if not isinstance(content, str):
                    return None
                if agentic:
                    tool_calls = parse_text_tool_calls(content)
            else:
                msg = choice["message"]
                content = msg.get("content")
                if content is None:
                    content = ""
                if not isinstance(content, str):
                    return None
                if agentic:
                    tcs = msg.get("tool_calls")
                    if isinstance(tcs, list):
                        tool_calls = [tc for tc in tcs if isinstance(tc, dict)]
                    elif isinstance(msg.get("function_call"), dict):
                        tool_calls = [{"id": "call_0", "type": "function",
                                       "function": msg["function_call"]}]
                    if not tool_calls and "<tool_call>" in content:
                        tool_calls = parse_text_tool_calls(content)
        except (KeyError, IndexError, TypeError, AttributeError):
            return None
        meta = self._meta(data.get("usage"), choice.get("finish_reason"), latency)
        return {"text": content, "tool_calls": tool_calls}, meta


# --------------------------------------------------------------------------
# Row processing
# --------------------------------------------------------------------------

def _parse_args(raw):
    if isinstance(raw, dict):
        return raw
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


def run_agentic(cfg, client, messages):
    """Run one agentic loop, holding one concurrency slot for its lifetime.

    Returns (final_text|None, tool_call_records, iterations, meta)."""
    lim = client.limiter
    if lim is None:
        return _run_agentic(cfg, client, messages)
    _dispatch_wait()  # keep input-order dispatch without holding a slot
    lim.acquire_slot()
    try:
        return _run_agentic(cfg, client, messages)
    finally:
        lim.release_slot()


def _run_agentic(cfg, client, messages):
    tools = cfg["tools"]
    by_name = {t["name"]: t for t in tools}
    convo = [dict(m) for m in messages]
    records = []
    details = []
    final = None
    finish = "max_iterations"
    t_start = time.monotonic()
    iteration = 0
    while iteration < cfg["max_iterations"]:
        resp, m = client.request(convo, tools)
        iteration += 1
        details.append({k: m[k] for k in ("prompt_tokens", "completion_tokens",
                                          "total_tokens", "latency_ms", "finish_reason")})
        if resp is None:
            finish = "error"
            break
        calls = resp["tool_calls"]
        if not calls:
            final = resp["text"]
            finish = "stop"
            break
        norm = []
        for k, tc in enumerate(calls):
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            name = fn.get("name")
            raw = fn.get("arguments")
            cid = tc.get("id") or "call_%d_%d" % (iteration, k)
            norm.append({"id": cid, "type": "function",
                         "function": {"name": name,
                                      "arguments": raw if isinstance(raw, str)
                                      else json.dumps(raw if raw is not None else {},
                                                      ensure_ascii=False)}})
        assistant = {"role": "assistant",
                     "content": resp["text"] if resp["text"] else None,
                     "tool_calls": norm}
        convo.append(assistant)
        for tc in norm:
            name = tc["function"]["name"]
            args = _parse_args(tc["function"]["arguments"])
            result = execute_tool(by_name, name, args)
            records.append({"iteration": iteration, "tool": name, "args": args,
                            "result": result})
            convo.append({"role": "tool", "tool_call_id": tc["id"], "name": name,
                          "content": result})
    elapsed = int(round((time.monotonic() - t_start) * 1000))
    tp = sum(d["prompt_tokens"] for d in details)
    tc_ = sum(d["completion_tokens"] for d in details)
    tt = sum(d["total_tokens"] for d in details)
    meta = {
        "model": client.model,
        "total_prompt_tokens": tp,
        "total_completion_tokens": tc_,
        "total_tokens": tt,
        "latency_ms": elapsed,
        "finish_reason": finish,
        "iterations_detail": details,
    }
    return final, records, iteration, meta


def process_row_agentic(cfg, client, judge_client, row, idx, messages):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    is_judge = ev is not None and ev["type"] == "llm_judge"
    text, records, iters, meta = run_agentic(cfg, client, messages)
    # A loop with no final text (max_iterations / error) fails evaluation,
    # even when no evaluation block is configured.
    has_eval = ev is not None or cfg.get("output_schema") is not None
    passed = False if (has_eval or text is None) else None
    extracted = None
    extra = {"judge_score": None} if is_judge else {}
    sinfo = {}
    value = None
    if text is not None:
        p, ext, x, jmeta, value, sinfo = check_output(cfg, text, row, idx, judge_client)
        passed, extracted = p, ext
        if x:
            extra = x
        if jmeta is not None:
            meta["judge_meta"] = jmeta
    elif cfg.get("output_schema") is not None:
        sinfo = {"schema_valid": False, "schema_error": "No final response"}
    result = {"passed": passed, "extracted_answer": extracted, "attempts": 1}
    result.update(extra)
    result.update(sinfo)
    result["iterations"] = iters
    result["tool_calls"] = records
    return {
        "input": row,
        "output": {of: value} if (text is not None and sinfo.get("schema_valid", True))
        else None,
        "result": result,
        "meta": meta,
    }


def process_row(cfg, client, judge_client, row, idx, messages):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
    is_judge = ev is not None and ev["type"] == "llm_judge"
    schema = cfg.get("output_schema")
    metas = []
    final_text = None
    final_value = None
    passed = False if (ev is not None or schema is not None) else None
    extracted = None
    extra = {"judge_score": None} if is_judge else {}
    sinfo = {}
    for _ in range(attempts):
        text, meta = client.complete(messages)
        metas.append(meta)
        if text is None:
            continue  # API failure for this attempt
        p, ext, x, jmeta, value, si = check_output(cfg, text, row, idx, judge_client)
        sinfo = si
        if jmeta is not None:
            meta["judge_meta"] = jmeta
        if x:
            extra = x
        if schema is not None and not si.get("schema_valid"):
            if cfg["scheme"] != "rejection":
                passed = False
                break
            continue
        if cfg["scheme"] != "rejection":
            final_text, final_value, passed, extracted = text, value, p, ext
            break
        if p:
            final_text, final_value, passed, extracted = text, value, True, ext
            break
    if cfg["scheme"] == "rejection" and final_text is None:
        passed, extracted = False, None
    if schema is not None and not sinfo:
        sinfo = {"schema_valid": False, "schema_error": "No response received"}
    n_att = len(metas)
    result = {"passed": passed, "extracted_answer": extracted, "attempts": n_att}
    result.update(extra)
    result.update(sinfo)
    return {
        "input": row,
        "output": {of: final_value} if final_text is not None else None,
        "result": result,
        "meta": metas[0] if n_att == 1 else metas,
    }


def _avg(a, b):
    return round(a / b, 2) if b else 0.0


def _choose_setup(strategy, n_setups, attempt_no, rng):
    if strategy == "fixed":
        return 0
    if strategy == "round_robin":
        return attempt_no % n_setups
    return rng.randrange(n_setups)


def process_row_multi(cfg, client, judge_client, row, idx, messages):
    """List-format processing (ICL configured or num_solutions > 1)."""
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    icl = cfg["icl"]
    scheme = cfg["scheme"]
    ns = cfg["num_solutions"]
    setups = icl["setups"] if icl is not None else None
    rng = random.Random()

    # Plan of setup indexes (None = no ICL); for rejection, generated lazily.
    if scheme == "greedy":
        if icl is not None and ns > 1:
            plan = list(range(min(ns, len(setups))))
        elif icl is not None:
            plan = [_choose_setup(icl["strategy"], len(setups), 0, rng)]
        else:
            plan = [None]
        limit = len(plan)
    elif scheme in ("sample", "agentic"):
        limit = ns
        plan = None
    else:
        limit = cfg["max_attempts"]
        plan = None

    outputs = []
    metas = []
    n_pass = 0
    n_fail = 0
    attempt = 0
    while attempt < limit:
        if plan is not None:
            si = plan[attempt]
        elif icl is not None:
            si = _choose_setup(icl["strategy"], len(setups), attempt, rng)
        else:
            si = None
        attempt += 1
        msgs = messages if si is None else messages[si]
        sname = None if si is None else setups[si]["name"]
        if scheme == "agentic":
            text, records, iters, meta = run_agentic(cfg, client, msgs)
            meta["iterations"] = iters
            meta["tool_calls"] = records
        else:
            text, meta = client.complete(msgs)
        meta["icl_setup"] = sname
        metas.append(meta)
        if text is None:
            meta["evaluation_passed"] = False if ev is not None else None
            n_fail += 1
            continue
        p, _ext, _x, jmeta, value, si = check_output(cfg, text, row, idx, judge_client)
        if jmeta is not None:
            meta["judge_meta"] = jmeta
        meta["evaluation_passed"] = p
        meta.update(si)
        if si and not si.get("schema_valid"):
            n_fail += 1
            continue
        has_eval = ev is not None or cfg.get("output_schema") is not None
        if not has_eval:
            outputs.append({of: value, "icl_setup": sname})
            n_pass += 1
        elif scheme == "rejection":
            if p:
                outputs.append({of: value, "icl_setup": sname})
                n_pass += 1
                if n_pass >= ns:
                    break
            else:
                n_fail += 1
        else:
            outputs.append({of: value, "icl_setup": sname})
            if p:
                n_pass += 1
            else:
                n_fail += 1
    return {
        "input": row,
        "output": outputs,
        "result": {"passed": n_pass, "failed": n_fail, "attempts": len(metas)},
        "meta": metas,
    }


def _token_sums(meta):
    tp = tc = 0
    metas = meta if isinstance(meta, list) else [meta]
    for m in metas:
        if not isinstance(m, dict):
            continue
        tp += m.get("prompt_tokens", m.get("total_prompt_tokens", 0)) or 0
        tc += m.get("completion_tokens", m.get("total_completion_tokens", 0)) or 0
        jm = m.get("judge_meta")
        if isinstance(jm, dict):
            tp += jm.get("prompt_tokens", 0) or 0
            tc += jm.get("completion_tokens", 0) or 0
    return tp, tc


# --------------------------------------------------------------------------
# Input/output resolution
# --------------------------------------------------------------------------

def resolve_io(is_multi, cfgs, args):
    """Return list of (cfg, input_path, output_path)."""
    inputs = args.input or []
    if inputs and args.input_dir:
        raise ConfigError("--input and --input-dir cannot be combined")
    if not inputs and not args.input_dir:
        raise ConfigError("an input is required (--input or --input-dir)")

    if not is_multi:
        cfg = cfgs[0]
        if args.input_dir:
            if cfg["name"] is None:
                raise ConfigError("--input-dir requires task.name in the config")
            path = os.path.join(args.input_dir, cfg["name"] + ".jsonl")
            if not os.path.isfile(path):
                raise ConfigError("input file not found for task %r: %s"
                                  % (cfg["name"], path))
        else:
            if len(inputs) != 1:
                raise ConfigError("single-task config accepts exactly one --input")
            path = inputs[0]
            if "=" in path and not os.path.exists(path):
                nm, _, rest = path.partition("=")
                if cfg["name"] is not None and nm == cfg["name"]:
                    path = rest
        out = args.output
        if os.path.isdir(out):
            if cfg["name"] is None:
                raise ConfigError("--output %s is a directory" % out)
            out = os.path.join(out, cfg["name"] + ".jsonl")
        return [(cfg, path, out)]

    names = [c["name"] for c in cfgs]
    mapping = {}
    all_names = None
    if inputs:
        for spec in inputs:
            if "=" not in spec:
                raise ConfigError("multi-task config requires --input <task>=<path>, "
                                  "got %r" % spec)
            nm, _, path = spec.partition("=")
            nm = nm.strip()
            if not nm or not path:
                raise ConfigError("invalid --input %r; expected <task>=<path>" % spec)
            if nm in mapping:
                raise ConfigError("duplicate --input for task %r" % nm)
            mapping[nm] = path
        all_names = set(args._all_task_names)
        for nm in mapping:
            if nm not in all_names:
                raise ConfigError("--input refers to unknown task %r" % nm)
        for nm in names:
            if nm not in mapping:
                raise ConfigError("no --input given for task %r" % nm)
    else:
        if not os.path.isdir(args.input_dir):
            raise ConfigError("--input-dir %s is not a directory" % args.input_dir)
        for nm in names:
            path = os.path.join(args.input_dir, nm + ".jsonl")
            if not os.path.isfile(path):
                raise ConfigError("input file not found for task %r: %s" % (nm, path))
            mapping[nm] = path

    out_dir = args.output
    if os.path.exists(out_dir) and not os.path.isdir(out_dir):
        raise ConfigError("--output must be a directory for multi-task configs: %s"
                          % out_dir)
    return [(c, mapping[c["name"]], os.path.join(out_dir, c["name"] + ".jsonl"))
            for c in cfgs]


# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------

def _all_task_names(path):
    raw = _read_yaml(path)
    if isinstance(raw, dict) and isinstance(raw.get("tasks"), dict):
        return [str(k) for k in raw["tasks"].keys()]
    return []


def _row_ok(r):
    if isinstance(r["output"], list):
        return r["result"]["passed"] > 0
    return not (r["output"] is None or r["result"]["passed"] is False)


def _row_complete(obj, cfg):
    """Whether a previously written output row may be skipped on resume."""
    res = obj.get("result")
    if not isinstance(res, dict) or "input" not in obj:
        return False
    p = res.get("passed")
    if isinstance(obj.get("output"), list) or (_is_int(p) and cfg["list_format"]):
        if cfg["scheme"] == "rejection" or cfg["num_solutions"] > 1:
            return _is_num(p) and p >= cfg["num_solutions"]
        return True
    if cfg["scheme"] == "rejection":
        return p is True
    return True


def read_existing(path, cfg, n_rows):
    """Return (raw_lines, complete_flags) for the leading valid output rows."""
    lines, flags = [], []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                s = raw.strip()
                if not s:
                    continue
                if len(lines) >= n_rows:
                    break
                try:
                    obj = json.loads(s)
                except ValueError:
                    break  # truncated / corrupt tail: reprocess from here
                if not isinstance(obj, dict):
                    break
                lines.append(s)
                flags.append(_row_complete(obj, cfg))
    except OSError as e:
        raise ConfigError("cannot read existing output file %s: %s" % (path, e))
    return lines, flags


class Progress:
    def __init__(self, total, has_eval, has_cost, stats, cost, enabled):
        self.total = total
        self.has_eval = has_eval
        self.has_cost = has_cost
        self.stats = stats
        self.cost = cost
        self.enabled = enabled and total > 0
        self.lock = threading.Lock()
        self.done = self.passed = self.failed = 0
        self.t0 = time.monotonic()
        self.last_emit = self.t0
        self.last_bucket = 0
        self.stop_ev = threading.Event()
        self.thread = None

    def start(self):
        if not self.enabled:
            return
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stop_ev.wait(0.25):
            with self.lock:
                if time.monotonic() - self.last_emit >= 5.0:
                    self._emit()

    def row_done(self, ok):
        if not self.enabled:
            return
        with self.lock:
            self.done += 1
            if ok:
                self.passed += 1
            else:
                self.failed += 1
            bucket = self.done * 10 // self.total
            if bucket > self.last_bucket:
                self.last_bucket = bucket
                self._emit()

    def _emit(self):
        now = time.monotonic()
        self.last_emit = now
        elapsed = now - self.t0
        pct = int(self.done * 100 / self.total) if self.total else 100
        parts = ["[%d/%d] %d%% complete" % (self.done, self.total, pct)]
        if self.has_eval:
            parts.append("%d passed, %d failed" % (self.passed, self.failed))
        rpm = self.stats.api_calls / elapsed * 60 if elapsed > 0 else 0.0
        parts.append("%.1f rpm" % rpm)
        if self.has_cost:
            parts.append("$%.2f spent" % self.cost.total)
        if self.done > 0:
            eta = elapsed / self.done * (self.total - self.done)
            parts.append("ETA: %ds" % int(round(eta)))
        else:
            parts.append("ETA: --")
        try:
            sys.stderr.write(" | ".join(parts) + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    def finish(self):
        if not self.enabled:
            return
        self.stop_ev.set()
        if self.thread is not None:
            self.thread.join(1.0)


def _prompt_words(msgs):
    if msgs and isinstance(msgs[0], list):
        msgs = msgs[0]
    return sum(len(_message_text(m).split()) for m in msgs)


def dry_run(tasks):
    out_tasks = {}
    total_inputs = total_tokens = 0
    total_cost = 0.0
    minutes = 0.0
    for t in tasks:
        cfg = t["cfg"]
        n = len(t["rows"])
        words = sum(_prompt_words(m) for m in t["messages"])
        avg = words / n if n else 0.0
        est_prompt = int(round(avg * 1.33 * n))
        est_comp = n * cfg["max_tokens"]
        est_total = est_prompt + est_comp
        cost = 0.0
        if cfg["cost"] is not None:
            cost = (est_prompt / 1000.0 * cfg["cost"]["prompt_cost_per_1k"]
                    + est_comp / 1000.0 * cfg["cost"]["completion_cost_per_1k"])
        attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
        if cfg["rpm"]:
            minutes += n * attempts / float(cfg["rpm"])
        key = cfg["name"] if cfg["name"] is not None else "task"
        out_tasks[key] = {
            "inputs": n,
            "est_prompt_tokens": est_prompt,
            "est_completion_tokens": est_comp,
            "est_total_tokens": est_total,
            "est_cost": round(cost, 6),
        }
        total_inputs += n
        total_tokens += est_total
        total_cost += cost
    est = {
        "tasks": out_tasks,
        "total_inputs": total_inputs,
        "est_total_tokens": total_tokens,
        "est_total_cost": round(total_cost, 6),
        "est_time_minutes": round(minutes, 4),
    }
    sys.stdout.write(json.dumps(est) + "\n")
    sys.stdout.flush()
    return 0


def run(args):
    args._config_dir = os.path.dirname(os.path.abspath(args.config))
    for flag in ("tpm", "max_concurrent"):
        v = getattr(args, flag)
        if v is not None and v <= 0:
            raise ConfigError("--%s must be a positive integer" % flag.replace("_", "-"))
    if args.rpm is not None and args.rpm <= 0:
        raise ConfigError("--rpm must be a positive integer")
    if args.budget is not None and args.budget < 0:
        raise ConfigError("--budget must be a non-negative number")
    is_multi, cfgs = load_configs(args.config, args)
    args._all_task_names = _all_task_names(args.config) if is_multi else []
    plan = resolve_io(is_multi, cfgs, args)

    tasks = []
    for cfg, in_path, out_path in plan:
        rows = load_input(in_path)
        msgs = build_messages(cfg, rows)
        tasks.append({"cfg": cfg, "rows": rows, "messages": msgs, "out": out_path})

    if args.dry_run:
        return dry_run(tasks)

    # Resume: inspect existing outputs before touching them.
    for t in tasks:
        t["old_lines"], t["old_ok"] = [], []
        if args.resume and os.path.isfile(t["out"]):
            t["old_lines"], t["old_ok"] = read_existing(t["out"], t["cfg"], len(t["rows"]))
        t["resumed_from"] = sum(1 for f in t["old_ok"] if f)
        t["todo"] = [i for i, f in enumerate(t["old_ok"]) if not f] + \
            list(range(len(t["old_lines"]), len(t["rows"])))

    if is_multi:
        try:
            os.makedirs(args.output, exist_ok=True)
        except OSError as e:
            raise ConfigError("cannot create output directory %s: %s" % (args.output, e))

    # Open all output files before doing any work so errors surface early.
    for t in tasks:
        try:
            t["fh"] = open(t["out"], "a" if args.resume else "w", encoding="utf-8")
        except OSError as e:
            for t2 in tasks:
                if "fh" in t2:
                    t2["fh"].close()
            raise ConfigError("cannot open output file %s: %s" % (t["out"], e))

    gstats = Stats()
    gcost = CostTracker()
    cost_enabled = any(t["cfg"]["cost"] is not None for t in tasks)
    g_budget = args.budget
    if g_budget is None:
        for t in tasks:
            c = t["cfg"]["cost"]
            if c is not None and c["budget"] is not None:
                g_budget = c["budget"]
                break
    jobs = []
    conc = 0
    for t in tasks:
        cfg = t["cfg"]
        t["stats"] = Stats()
        t["cost"] = CostTracker()
        sl = [gstats, t["stats"]]
        rates = cfg["cost"]
        t["limiter"] = Limiter(cfg["rpm"], cfg["tpm"], cfg["max_concurrent"],
                               rates["budget"] if rates is not None else None, gcost)
        kw = {"limiter": t["limiter"], "costs": [gcost, t["cost"]], "rates": rates}
        t["client"] = Client(cfg["api_url"], cfg["model"], cfg["temperature"],
                             cfg["max_tokens"], sl, cfg["api_type"], cfg["chat_template"],
                             **kw)
        ev = cfg["evaluation"]
        if ev is not None and ev["type"] == "llm_judge":
            t["judge"] = Client(cfg["api_url"], ev["model"], 0.0, cfg["max_tokens"], sl,
                                cfg["api_type"], cfg["chat_template"], **kw)
        else:
            t["judge"] = None
        t["results"] = [None] * len(t["rows"])
        conc += cfg["max_concurrent"] or 16
        for i in t["todo"]:
            jobs.append((t, i))

    has_eval = any(t["cfg"]["evaluation"] is not None
                   or t["cfg"]["output_schema"] is not None for t in tasks)
    progress = Progress(len(jobs), has_eval, cost_enabled, gstats, gcost, args.progress)
    events = [threading.Event() for _ in jobs]

    def job(k):
        t, i = jobs[k]
        cfg = t["cfg"]
        _tls.prev_event = events[k - 1] if k > 0 else None
        _tls.my_event = events[k]
        _tls.slot_owner = None
        try:
            _job(t, i, cfg)
        finally:
            _tls.prev_event = None
            _tls.my_event = None
            events[k].set()
        r = t["results"][i]
        if r is not None:
            progress.row_done(_row_ok(r))

    def _job(t, i, cfg):
        try:
            if cfg["list_format"]:
                fn = process_row_multi
            elif cfg["scheme"] == "agentic":
                fn = process_row_agentic
            else:
                fn = process_row
            t["results"][i] = fn(cfg, t["client"], t["judge"], t["rows"][i], i,
                                 t["messages"][i])
        except BudgetExceeded:
            t["results"][i] = None  # incomplete: not written
        except Exception as e:  # defensive: never lose a row
            sys.stderr.write("task %s row %d: unexpected error: %s\n" % (cfg["name"], i, e))
            if cfg["list_format"]:
                m = t["client"]._meta(None, None, 0)
                m["icl_setup"] = None
                m["evaluation_passed"] = False if cfg["evaluation"] else None
                t["results"][i] = {"input": t["rows"][i], "output": [],
                                   "result": {"passed": 0, "failed": 1, "attempts": 1},
                                   "meta": [m]}
                return
            res = {"passed": False if (cfg["evaluation"] or cfg["output_schema"]) else None,
                   "extracted_answer": None, "attempts": 1}
            if cfg["evaluation"] is not None and cfg["evaluation"]["type"] == "llm_judge":
                res["judge_score"] = None
            t["results"][i] = {
                "input": t["rows"][i], "output": None, "result": res,
                "meta": t["client"]._meta(None, None, 0),
            }

    # Rows are processed concurrently; each row's first request is dispatched
    # only after the previous row's first request has been sent, so requests
    # start in input order. Results are stored per row and written in order.
    progress.start()
    workers = max(1, min(len(jobs), max(16, min(conc, 256))))
    try:
        if workers == 1:
            for k in range(len(jobs)):
                job(k)
        else:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                list(ex.map(job, range(len(jobs))))
    finally:
        progress.finish()

    summary_tasks = {}
    g_total = g_passed = g_failed = g_tp = g_tc = g_sols = g_resumed = 0
    for t in tasks:
        # Assemble the file content: kept rows, reprocessed rows, then new rows
        # (stopping at the first row left unfinished, e.g. by the budget).
        out_lines = []
        written = []
        n_old = len(t["old_lines"])
        for i in range(len(t["rows"])):
            r = t["results"][i]
            if i < n_old:
                if r is not None:
                    out_lines.append(json.dumps(r, ensure_ascii=False))
                    written.append(r)
                else:
                    out_lines.append(t["old_lines"][i])
            elif r is not None:
                out_lines.append(json.dumps(r, ensure_ascii=False))
                written.append(r)
            else:
                break
        with t["fh"] as fh:
            if args.resume:
                if t["old_lines"] and all(t["old_ok"]) and \
                        _file_has_lines(t["out"], t["old_lines"]):
                    out_lines = out_lines[n_old:]
                else:
                    fh.truncate(0)
            for line in out_lines:
                fh.write(line + "\n")
        passed = failed = tp = tc = sols = 0
        for r in written:
            a, b = _token_sums(r["meta"])
            tp += a
            tc += b
            if isinstance(r["output"], list):
                sols += len(r["output"])
            elif r["output"] is not None:
                sols += 1
            if _row_ok(r):
                passed += 1
            else:
                failed += 1
        n = len(written)
        g_sols += sols
        g_total += n
        g_passed += passed
        g_failed += failed
        g_tp += tp
        g_tc += tc
        g_resumed += t["resumed_from"]
        key = t["cfg"]["name"] if t["cfg"]["name"] is not None else "task"
        st = {
            "total": n,
            "passed": passed,
            "failed": failed,
            "total_prompt_tokens": tp,
            "total_completion_tokens": tc,
            "total_solutions": sols,
            "avg_solutions_per_input": _avg(sols, n),
            "total_api_calls": t["stats"].api_calls,
        }
        if args.resume:
            st["resumed_from"] = t["resumed_from"]
        if t["cfg"]["cost"] is not None:
            st["cost"] = {"total": round(t["cost"].total, 6),
                          "prompt": round(t["cost"].prompt, 6),
                          "completion": round(t["cost"].completion, 6)}
        summary_tasks[key] = st

    if gstats.first_start is not None and gstats.last_end is not None:
        elapsed = max(0.0, gstats.last_end - gstats.first_start)
    else:
        elapsed = 0.0
    throughput = (gstats.api_calls / elapsed * 60) if elapsed > 0 else 0.0
    summary = {"total": g_total}
    if args.resume:
        summary["resumed_from"] = g_resumed
    summary.update({
        "passed": g_passed,
        "failed": g_failed,
        "total_prompt_tokens": g_tp,
        "total_completion_tokens": g_tc,
        "total_solutions": g_sols,
        "avg_solutions_per_input": _avg(g_sols, g_total),
        "total_api_calls": gstats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    })
    if cost_enabled:
        total = gcost.total
        summary["cost"] = {
            "total": round(total, 6),
            "prompt": round(gcost.prompt, 6),
            "completion": round(gcost.completion, 6),
            "budget": g_budget,
            "budget_remaining": (round(max(0.0, g_budget - total), 6)
                                 if g_budget is not None else None),
            "budget_exceeded": g_budget is not None and total >= g_budget,
        }
    if is_multi:
        summary["tasks"] = summary_tasks
    sys.stdout.write(json.dumps(summary) + "\n")
    sys.stdout.flush()
    return 0


def _file_has_lines(path, lines):
    """True if the file's non-empty lines are exactly `lines` and end with a newline."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = f.read()
    except OSError:
        return False
    if data and not data.endswith("\n"):
        return False
    return [s.strip() for s in data.splitlines() if s.strip()] == lines


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.print_help(sys.stderr)
        return 1
    try:
        return run(args)
    except ConfigError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
