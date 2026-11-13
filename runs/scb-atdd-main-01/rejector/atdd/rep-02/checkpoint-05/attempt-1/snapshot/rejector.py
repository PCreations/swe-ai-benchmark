#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat API.

Usage (single task or multi-task config):
    python rejector.py run --config task.yaml --input data.jsonl \
        --output results.jsonl [overrides]
"""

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
from collections import deque
from concurrent.futures import ThreadPoolExecutor

SCHEMES = ("greedy", "sample", "rejection", "agentic")
API_TYPES = ("chat", "completions")
CHAT_TEMPLATES = ("chatml", "llama3", "mistral", "zephyr")
HANDLER_TYPES = ("echo", "static_map", "script")
TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
EVAL_TYPES = ("exact_match", "contains", "regex", "script", "llm_judge")
EXTRACTS = ("last_number", "first_number", "letter", "last_line", "full")
ICL_STRATEGIES = ("fixed", "random", "round_robin")
SCRIPT_TIMEOUT = 10.0
RESPONSE_KEY = "__response__"
LETTER_RES = [
    re.compile(r"\b(?i:answer|choice|option)\s*(?i:is)?\s*[:\-]?\s*"
               r"\(?([A-D])(?![\w'])"),
    re.compile(r"\(([A-D])\)"),
    re.compile(r"\b([A-D])\)"),
    re.compile(r"\b([A-D])(?![\w'])"),
]
MAX_RETRIES = 3  # retries after the first failure => up to 4 HTTP calls
REQUEST_TIMEOUT = 300.0
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+")
FIRST_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?|-?\.\d+")


class ConfigError(Exception):
    pass


class InputError(Exception):
    pass


# --------------------------------------------------------------------- YAML

def _load_yaml_text(text):
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ConfigError(f"malformed YAML config: {e}")
    # Fallback: JSON first (JSON is valid YAML), then a minimal YAML subset.
    try:
        return json.loads(text)
    except ValueError:
        pass
    return _mini_yaml(text)


def _mini_scalar(s, lineno):
    s = s.strip()
    if s == "":
        return None
    if s[0] in "\"'":
        q = s[0]
        end = s.rfind(q)
        if end <= 0:
            raise ConfigError(f"malformed YAML config: unterminated string "
                              f"on line {lineno}")
        rest = s[end + 1:].strip()
        if rest and not rest.startswith("#"):
            raise ConfigError(f"malformed YAML config: unexpected text on "
                              f"line {lineno}")
        body = s[1:end]
        if q == '"':
            try:
                return json.loads('"' + body + '"')
            except ValueError:
                return body
        return body.replace("''", "'")
    if s[0] in "[{":
        try:
            return json.loads(s)
        except ValueError:
            raise ConfigError(f"malformed YAML config: cannot parse flow "
                              f"collection on line {lineno}")
    if " #" in s:
        s = s.split(" #", 1)[0].strip()
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


def _mini_yaml(text):
    """Parse nested block mappings with scalar values (no lists)."""
    root = {}
    stack = [(-1, root)]
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        m = re.match(r"^([^:#]+?|\"[^\"]*\"|'[^']*'):(\s+(.*))?$", stripped)
        if not m:
            raise ConfigError(f"malformed YAML config: cannot parse line "
                              f"{lineno}: {stripped!r}")
        key = m.group(1).strip().strip("\"'")
        value = m.group(3)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if not stack:
            raise ConfigError(f"malformed YAML config: bad indentation on "
                              f"line {lineno}")
        parent = stack[-1][1]
        if not isinstance(parent, dict):
            raise ConfigError(f"malformed YAML config: bad structure on "
                              f"line {lineno}")
        if value is None or value.strip() == "" or value.strip().startswith("#"):
            child = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _mini_scalar(value, lineno)
    # convert empty dicts that never got children into None
    def fix(d):
        for k, v in d.items():
            if isinstance(v, dict):
                d[k] = fix(v) if v else None
        return d
    return fix(root)


# ------------------------------------------------------------------ config

def _num(value, name, kind=float, minimum=None, strict=False):
    if isinstance(value, bool) or value is None:
        raise ConfigError(f"'{name}' must be a number, got {value!r}")
    try:
        if kind is int:
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            v = int(value)
        else:
            v = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"'{name}' must be a{'n integer' if kind is int else ' number'}, got {value!r}")
    if kind is float and (math.isnan(v) or math.isinf(v)):
        raise ConfigError(f"'{name}' must be finite")
    if minimum is not None:
        if strict and not v > minimum:
            raise ConfigError(f"'{name}' must be > {minimum}, got {v}")
        if not strict and v < minimum:
            raise ConfigError(f"'{name}' must be >= {minimum}, got {v}")
    return v


def _str(value, name):
    if not isinstance(value, str) or not value:
        raise ConfigError(f"'{name}' must be a non-empty string")
    return value


def read_config(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}")
    data = _load_yaml_text(text)
    if not isinstance(data, dict):
        raise ConfigError("config must be a mapping with a top-level 'task' "
                          "or 'defaults'/'tasks' section")
    return data


def _deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def select_tasks(data, selected):
    """Return (multi, [(name, raw_task_dict)]) for the selected tasks."""
    selected = selected or []
    if "task" in data and "tasks" not in data:
        task = data["task"]
        if not isinstance(task, dict):
            raise ConfigError("config must contain a top-level 'task' mapping")
        name = task.get("name")
        name = str(name) if name not in (None, "") else "default"
        for s in selected:
            if s != name:
                raise ConfigError(f"unknown task {s!r}; available: {name}")
        return False, [(name, task)]
    tasks = data.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("config must contain a top-level 'task' mapping or "
                          "a non-empty 'tasks' mapping")
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError("'defaults' must be a mapping")
    names = [str(n) for n in tasks]
    for s in selected:
        if s not in names:
            raise ConfigError(f"unknown task {s!r}; available: "
                              f"{', '.join(names)}")
    out = []
    for name, t in tasks.items():
        name = str(name)
        if selected and name not in selected:
            continue
        if t is None:
            t = {}
        if not isinstance(t, dict):
            raise ConfigError(f"task {name!r} must be a mapping")
        out.append((name, _deep_merge(defaults, t)))
    return True, out


def build_task(name, task, args, multi):
    try:
        cfg = _build_task(task, args)
    except ConfigError as e:
        if multi:
            raise ConfigError(f"task {name!r}: {e}")
        raise
    cfg["name"] = name
    return cfg


def _build_task(task, args):
    cfg = {}
    api_url = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["api_url"] = _str(api_url, "task.api_url").rstrip("/")
    model = args.model if args.model is not None else task.get("model")
    cfg["model"] = _str(model, "task.model")
    rl = task.get("rate_limits")
    if rl is None:
        rl = {}
    if not isinstance(rl, dict):
        raise ConfigError("'rate_limits' must be a mapping")
    rpm = args.rpm if args.rpm is not None else rl.get("rpm")
    if rpm is None:
        rpm = task.get("rpm")
    cfg["rpm"] = None if rpm is None else _num(rpm, "rate_limits.rpm", int,
                                                0, strict=True)
    tpm = getattr(args, "tpm", None)
    if tpm is None:
        tpm = rl.get("tpm")
    cfg["tpm"] = None if tpm is None else _num(tpm, "rate_limits.tpm", int,
                                                0, strict=True)
    mc = getattr(args, "max_concurrent", None)
    if mc is None:
        mc = rl.get("max_concurrent")
    cfg["max_concurrent"] = None if mc is None else _num(
        mc, "rate_limits.max_concurrent", int, 1)
    cfg["cost"] = _build_cost(task.get("cost"))
    schema = task.get("output_schema")
    if schema is not None and not isinstance(schema, (dict, bool)):
        raise ConfigError("'output_schema' must be a mapping")
    if isinstance(schema, dict):
        _check_schema_def(schema, "output_schema")
    cfg["output_schema"] = schema

    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise ConfigError("'task.prompt' must be a mapping with 'user' "
                          "(and optional 'system')")
    system = prompt.get("system")
    user = prompt.get("user")
    if system is not None and not isinstance(system, str):
        raise ConfigError("'task.prompt.system' must be a string")
    if not isinstance(user, str):
        raise ConfigError("'task.prompt.user' must be a string")
    cfg["system"] = system
    cfg["user"] = user

    gen = task.get("generation") or {}
    if not isinstance(gen, dict):
        raise ConfigError("'task.generation' must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme",
                                                                 "greedy")
    if scheme not in SCHEMES:
        raise ConfigError(f"invalid generation scheme {scheme!r}; expected "
                          f"one of {', '.join(SCHEMES)}")
    cfg["scheme"] = scheme
    temperature = args.temperature if args.temperature is not None \
        else gen.get("temperature")
    if scheme == "agentic":
        cfg["temperature"] = 0.0 if temperature is None else _num(
            temperature, "generation.temperature", float, 0)
    elif scheme == "greedy":
        if temperature is not None:
            _num(temperature, "generation.temperature")
        cfg["temperature"] = 0.0
    else:
        if temperature is None:
            raise ConfigError(f"scheme {scheme!r} requires "
                              f"'generation.temperature' > 0")
        t = _num(temperature, "generation.temperature")
        if not t > 0:
            raise ConfigError(f"scheme {scheme!r} requires temperature > 0, "
                              f"got {t}")
        cfg["temperature"] = t
    max_tokens = args.max_tokens if args.max_tokens is not None \
        else gen.get("max_tokens", 512)
    cfg["max_tokens"] = _num(max_tokens, "generation.max_tokens", int, 1)
    n = args.n if args.n is not None else gen.get("n", 1)
    if scheme == "rejection":
        cfg["n"] = _num(n, "generation.n", int, 1)
    else:
        if n is not None:
            _num(n, "generation.n", int)
        cfg["n"] = 1

    api_type = getattr(args, "api_type", None)
    if api_type is None:
        api_type = task.get("api_type") or "chat"
    if api_type not in API_TYPES:
        raise ConfigError(f"invalid api_type {api_type!r}; expected one of "
                          f"{', '.join(API_TYPES)}")
    cfg["api_type"] = api_type
    tpl = getattr(args, "chat_template", None)
    if tpl is None:
        tpl = task.get("chat_template")
    if tpl is None:
        tpl = "chatml"
    if tpl not in CHAT_TEMPLATES:
        raise ConfigError(f"invalid chat_template {tpl!r}; expected one of "
                          f"{', '.join(CHAT_TEMPLATES)}")
    cfg["chat_template"] = tpl
    if scheme == "agentic":
        mi = gen.get("max_iterations", 10)
        if mi is None:
            mi = 10
        cfg["max_iterations"] = _num(mi, "generation.max_iterations", int, 1)
        cfg["tools"] = _build_tools(task.get("tools"))
    else:
        cfg["max_iterations"] = None
        cfg["tools"] = []

    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection" and cfg["output_schema"] is None:
            raise ConfigError("scheme 'rejection' requires an 'evaluation' "
                              "section or an 'output_schema'")
        cfg["evaluation"] = None
    else:
        cfg["evaluation"] = _build_eval(ev, cfg, args)

    of = task.get("output_field", "output")
    cfg["output_field"] = _str(of, "task.output_field")

    ns = getattr(args, "num_solutions", None)
    if ns is None:
        ns = task.get("num_solutions", 1)
    if ns is None:
        ns = 1
    cfg["num_solutions"] = _num(ns, "num_solutions", int, 1)
    cfg["icl"] = _build_icl(task.get("icl"), cfg, args)
    cfg["list_format"] = cfg["icl"] is not None or cfg["num_solutions"] > 1
    ma = gen.get("max_attempts")
    if ma is None:
        cfg["max_attempts"] = 3 * cfg["num_solutions"]
    else:
        cfg["max_attempts"] = _num(ma, "generation.max_attempts", int, 1)
    return cfg


def _build_tools(tools):
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ConfigError("'tools' must be a list")
    out = []
    seen = set()
    for i, t in enumerate(tools):
        if not isinstance(t, dict):
            raise ConfigError(f"tools[{i}] must be a mapping")
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"tools[{i}] requires a 'name'")
        if name in seen:
            raise ConfigError(f"duplicate tool name {name!r}")
        seen.add(name)
        desc = t.get("description")
        if desc is None:
            desc = ""
        if not isinstance(desc, str):
            raise ConfigError(f"tool {name!r}: 'description' must be a string")
        params = t.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise ConfigError(f"tool {name!r}: 'parameters' must be a mapping")
        h = t.get("handler")
        if not isinstance(h, dict):
            raise ConfigError(f"tool {name!r} requires a 'handler' mapping")
        htype = h.get("type")
        if htype not in HANDLER_TYPES:
            raise ConfigError(f"tool {name!r}: invalid handler type "
                              f"{htype!r}; expected one of "
                              f"{', '.join(HANDLER_TYPES)}")
        handler = {"type": htype}
        if htype == "static_map":
            mapping = h.get("mapping") or {}
            if not isinstance(mapping, dict):
                raise ConfigError(f"tool {name!r}: 'mapping' must be a "
                                  f"mapping")
            handler["mapping"] = {str(k): _field_text(v)
                                  for k, v in mapping.items()}
            d = h.get("default", "NOT_FOUND")
            handler["default"] = "NOT_FOUND" if d is None else _field_text(d)
            req = params.get("required") or []
            props = params.get("properties") or {}
            key = None
            if isinstance(req, list) and req:
                key = str(req[0])
            elif isinstance(props, dict) and props:
                key = str(next(iter(props)))
            handler["key"] = key
        elif htype == "script":
            cmd = h.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise ConfigError(f"tool {name!r}: script handler requires "
                                  f"'command'")
            try:
                handler["argv"] = shlex.split(cmd)
            except ValueError as e:
                raise ConfigError(f"tool {name!r}: invalid command: {e}")
            af = h.get("arg_field")
            if not isinstance(af, str) or not af:
                raise ConfigError(f"tool {name!r}: script handler requires "
                                  f"'arg_field'")
            handler["arg_field"] = af
        out.append({"name": name, "description": desc, "parameters": params,
                    "handler": handler})
    return out


def _build_cost(cost):
    if cost is None:
        return None
    if not isinstance(cost, dict):
        raise ConfigError("'cost' must be a mapping")
    out = {}
    for key in ("prompt_cost_per_1k", "completion_cost_per_1k"):
        v = cost.get(key)
        out[key] = 0.0 if v is None else _num(v, f"cost.{key}", float, 0)
    b = cost.get("budget")
    out["budget"] = None if b is None else _num(b, "cost.budget", float, 0)
    return out


# ------------------------------------------------------------------ schema

SCHEMA_TYPES = ("string", "integer", "number", "boolean", "null", "array",
                "object")


def _check_schema_def(schema, where):
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise ConfigError(f"{where} must be a mapping")
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        for x in types:
            if x not in SCHEMA_TYPES:
                raise ConfigError(f"{where}: unsupported type {x!r}")
    if "pattern" in schema:
        try:
            re.compile(schema["pattern"])
        except (re.error, TypeError) as e:
            raise ConfigError(f"{where}: invalid pattern: {e}")
    if "required" in schema and not isinstance(schema["required"], list):
        raise ConfigError(f"{where}: 'required' must be a list")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise ConfigError(f"{where}: 'enum' must be a list")
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            raise ConfigError(f"{where}: 'properties' must be a mapping")
        for k, v in props.items():
            _check_schema_def(v, f"{where}.properties.{k}")
    items = schema.get("items")
    if isinstance(items, list):
        for i, v in enumerate(items):
            _check_schema_def(v, f"{where}.items[{i}]")
    elif items is not None:
        _check_schema_def(items, f"{where}.items")


def _type_ok(value, t):
    if t == "string":
        return isinstance(value, str)
    if t == "integer":
        if isinstance(value, bool):
            return False
        return isinstance(value, int) or (isinstance(value, float)
                                          and value.is_integer())
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "boolean":
        return isinstance(value, bool)
    if t == "null":
        return value is None
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    return True


def _json_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _loc(path):
    return path or "value"


def validate_schema(schema, value, path=""):
    """Return None if `value` satisfies `schema`, else an error message."""
    if schema is True or schema is None:
        return None
    if schema is False:
        return f"{_loc(path)}: no value is allowed"
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_type_ok(value, x) for x in types):
            return (f"{_loc(path)}: expected type {' or '.join(types)}, got "
                    f"{_json_type(value)}")
    if "enum" in schema:
        if not any(_json_equal(value, e) for e in schema["enum"]):
            return (f"{_loc(path)}: value {json.dumps(value)} is not one of "
                    f"{json.dumps(schema['enum'])}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            return (f"{_loc(path)}: string shorter than minLength "
                    f"{schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return (f"{_loc(path)}: string longer than maxLength "
                    f"{schema['maxLength']}")
        if "pattern" in schema and \
                re.search(schema["pattern"], value) is None:
            return (f"{_loc(path)}: string does not match pattern "
                    f"{schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return (f"{_loc(path)}: {value} is less than minimum "
                    f"{schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            return (f"{_loc(path)}: {value} is greater than maximum "
                    f"{schema['maximum']}")
    if isinstance(value, dict):
        for k in schema.get("required") or []:
            if k not in value:
                prefix = f"{path}." if path else ""
                return f"Missing required field: {prefix}{k}"
        for k, sub in (schema.get("properties") or {}).items():
            if k in value:
                err = validate_schema(sub, value[k],
                                      f"{path}.{k}" if path else k)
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
            err = validate_schema(sub, v, f"{path}[{i}]")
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


def check_output_schema(schema, text):
    """Returns (ok, parsed_value, error_message)."""
    s = text.strip()
    if s.startswith("```"):
        m = re.match(r"^```[\w-]*\s*\n?(.*?)\n?```$", s, re.DOTALL)
        if m:
            s = m.group(1).strip()
    try:
        value = json.loads(s)
    except ValueError as e:
        return False, None, f"Invalid JSON: {e}"
    err = validate_schema(schema, value)
    if err:
        return False, None, err
    return True, value, None


def _load_icl_file(path, setup_name):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise ConfigError(f"ICL setup {setup_name!r}: cannot read file "
                          f"{path}: {e}")
    examples = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise ConfigError(f"ICL setup {setup_name!r}: {path} line "
                              f"{lineno}: invalid JSON: {e}")
        examples.append(_check_example(obj, f"ICL setup {setup_name!r}: "
                                            f"{path} line {lineno}"))
    return examples


def _check_example(obj, where):
    if not isinstance(obj, dict):
        raise ConfigError(f"{where}: example must be an object")
    if "input" not in obj or not isinstance(obj["input"], dict):
        raise ConfigError(f"{where}: example requires an 'input' object")
    if "output" not in obj or not isinstance(obj["output"], str):
        raise ConfigError(f"{where}: example requires an 'output' string")
    return {"input": obj["input"], "output": obj["output"]}


def _build_icl(icl, cfg, args):
    if icl is None:
        return None
    if not isinstance(icl, dict):
        raise ConfigError("'icl' must be a mapping")
    setups = icl.get("setups")
    if not isinstance(setups, list) or not setups:
        raise ConfigError("'icl.setups' must be a non-empty list")
    base = os.path.dirname(os.path.abspath(args.config))
    k = getattr(args, "icl_k", None)
    if k is None:
        k = icl.get("k")
    if k is not None:
        k = _num(k, "icl.k", int, 1)
    strategy = getattr(args, "icl_strategy", None)
    if strategy is None:
        strategy = icl.get("strategy")
    if strategy is None:
        strategy = "round_robin"
    if strategy not in ICL_STRATEGIES:
        raise ConfigError(f"invalid icl.strategy {strategy!r}; expected one "
                          f"of {', '.join(ICL_STRATEGIES)}")
    out = []
    seen = set()
    for i, s in enumerate(setups):
        if not isinstance(s, dict):
            raise ConfigError(f"icl.setups[{i}] must be a mapping")
        name = s.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"icl.setups[{i}] requires a 'name'")
        if name in seen:
            raise ConfigError(f"duplicate ICL setup name {name!r}")
        seen.add(name)
        has_ex = "examples" in s and s["examples"] is not None
        has_file = "file" in s and s["file"] is not None
        if has_ex == has_file:
            raise ConfigError(f"ICL setup {name!r} must have exactly one of "
                              f"'examples' or 'file'")
        if has_ex:
            if not isinstance(s["examples"], list):
                raise ConfigError(f"ICL setup {name!r}: 'examples' must be "
                                  f"a list")
            examples = [_check_example(e, f"ICL setup {name!r} example {j}")
                        for j, e in enumerate(s["examples"])]
        else:
            f = s["file"]
            if not isinstance(f, str) or not f:
                raise ConfigError(f"ICL setup {name!r}: 'file' must be a "
                                  f"non-empty string")
            examples = _load_icl_file(os.path.join(base, f), name)
        if k is not None:
            examples = examples[:k]
        messages = []
        for j, e in enumerate(examples):
            try:
                user = render(cfg["user"], e["input"], j,
                              f"prompt template (ICL setup {name!r})")
            except InputError as err:
                raise ConfigError(f"ICL setup {name!r} example {j}: {err}")
            messages.append({"role": "user", "content": user})
            messages.append({"role": "assistant", "content": e["output"]})
        out.append({"name": name, "messages": messages})
    return {"setups": out, "strategy": strategy}


def _extract_method(ev, default):
    extract = ev.get("extract", default)
    if extract is None:
        extract = default
    if extract not in EXTRACTS:
        raise ConfigError(f"invalid extract method {extract!r}; expected "
                          f"one of {', '.join(EXTRACTS)}")
    return extract


def _build_eval(ev, cfg, args):
    if not isinstance(ev, dict):
        raise ConfigError("'task.evaluation' must be a mapping")
    etype = ev.get("type")
    if etype not in EVAL_TYPES:
        raise ConfigError(f"invalid evaluation type {etype!r}; expected "
                          f"one of {', '.join(EVAL_TYPES)}")
    e = {"type": etype}
    if etype in ("exact_match", "contains"):
        af = ev.get("answer_field")
        if not isinstance(af, str) or not af:
            raise ConfigError(f"evaluation type {etype!r} requires "
                              f"'answer_field'")
        e["answer_field"] = af
        e["extract"] = _extract_method(ev, "full")
    elif etype == "regex":
        pattern = ev.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise ConfigError("evaluation type 'regex' requires 'pattern'")
        try:
            e["regex"] = re.compile(pattern)
        except re.error as err:
            raise ConfigError(f"invalid regex pattern {pattern!r}: {err}")
        e["pattern"] = pattern
        af = ev.get("answer_field")
        e["answer_field"] = af if isinstance(af, str) and af else None
        e["extract"] = _extract_method(ev, "full")
    elif etype == "script":
        tpl = ev.get("command_template")
        if not isinstance(tpl, str) or not tpl.strip():
            raise ConfigError("evaluation type 'script' requires "
                              "'command_template'")
        e["command_template"] = tpl
        code = ev.get("success_exit_code", 0)
        if code is None:
            code = 0
        e["success_exit_code"] = _num(code, "evaluation.success_exit_code",
                                      int)
        e["extract"] = None
    else:  # llm_judge
        jp = ev.get("judge_prompt")
        if not isinstance(jp, dict) or not isinstance(jp.get("user"), str):
            raise ConfigError("evaluation type 'llm_judge' requires "
                              "'judge_prompt' with a 'user' template")
        if jp.get("system") is not None and \
                not isinstance(jp.get("system"), str):
            raise ConfigError("'evaluation.judge_prompt.system' must be a "
                              "string")
        e["judge_system"] = jp.get("system")
        e["judge_user"] = jp["user"]
        if ev.get("threshold") is None:
            raise ConfigError("evaluation type 'llm_judge' requires "
                              "'threshold'")
        e["threshold"] = _num(ev.get("threshold"), "evaluation.threshold")
        e["extract"] = _extract_method(ev, "first_number")
        jm = args.eval_model if args.eval_model is not None \
            else ev.get("model")
        e["model"] = _str(jm, "evaluation.model") if jm is not None \
            else cfg["model"]
    return e


# ------------------------------------------------------------------- input

def _field_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list, bool)) or v is None:
        return json.dumps(v)
    return str(v)


def render(template, row, idx, what="prompt template", keep=()):
    """Substitute {field} placeholders from row. Placeholders named in
    `keep` are left untouched (to be filled later)."""
    if template is None:
        return None

    def sub(m):
        key = m.group(1)
        if key in keep:
            return m.group(0)
        if key not in row:
            raise InputError(f"row {idx}: missing field '{key}' referenced "
                             f"by {what}")
        return _field_text(row[key])

    return PLACEHOLDER_RE.sub(sub, template)


def fill_response(text, response):
    return text.replace("{" + RESPONSE_KEY + "}", response)


def load_input(path, cfg):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise InputError(f"cannot read input file {path}: {e}")
    rows = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        idx = len(rows)
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise InputError(f"row {idx} (line {lineno}): invalid JSON: {e}")
        if not isinstance(obj, dict):
            raise InputError(f"row {idx} (line {lineno}): expected a JSON "
                             f"object")
        rows.append(obj)
    prepared = []
    ev = cfg["evaluation"]
    for idx, row in enumerate(rows):
        system = render(cfg["system"], row, idx)
        user = render(cfg["user"], row, idx)
        if ev is not None and ev.get("answer_field") and \
                ev["type"] in ("exact_match", "contains") and \
                ev["answer_field"] not in row:
            raise InputError(f"row {idx}: missing answer field "
                             f"'{ev['answer_field']}'")
        item = {"row": row, "messages": _messages(system, user),
                "system": system, "user": user}
        keep = (RESPONSE_KEY,)
        if ev is not None and ev["type"] == "script":
            item["command"] = render(ev["command_template"], row, idx,
                                     "evaluation.command_template", keep)
        elif ev is not None and ev["type"] == "llm_judge":
            item["judge_system"] = render(ev["judge_system"], row, idx,
                                          "evaluation.judge_prompt", keep)
            item["judge_user"] = render(ev["judge_user"], row, idx,
                                        "evaluation.judge_prompt", keep)
        prepared.append(item)
    return prepared


def _messages(system, user):
    messages = []
    if system is not None:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})
    return messages


# -------------------------------------------------------------- evaluation

def extract(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        if not nums:
            return None
        return nums[-1].replace(",", "")
    if method == "first_number":
        m = FIRST_NUMBER_RE.search(text)
        return m.group(0) if m else None
    if method == "letter":
        for rx in LETTER_RES:
            m = rx.search(text)
            if m:
                return m.group(1)
        return None
    if method == "last_line":
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        return lines[-1] if lines else None
    return text


def _as_text(v):
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _numbers_equal(a, b):
    try:
        return float(a.replace(",", "")) == float(b.replace(",", ""))
    except (ValueError, AttributeError):
        return False


def evaluate(ev, text, row):
    """Return (passed, extracted_answer)."""
    extracted = extract(text, ev["extract"])
    if ev["type"] == "exact_match":
        gold = _as_text(row.get(ev["answer_field"])).strip()
        if extracted is None:
            return False, None
        cand = extracted.strip() if ev["extract"] != "full" else extracted
        passed = cand.strip() == gold
        if not passed and ev["extract"] == "letter":
            passed = cand.strip() == gold.upper()
        if not passed and ev["extract"] in ("last_number", "first_number"):
            passed = _numbers_equal(cand, gold)
        return passed, extracted
    if ev["type"] == "contains":
        gold = _as_text(row.get(ev["answer_field"]))
        return gold in text, extracted
    return ev["regex"].search(text) is not None, extracted


def run_script(command, expected_code):
    """Run `command` in a shell; True iff it exits with expected_code within
    the timeout. Output is captured and discarded."""
    try:
        proc = subprocess.Popen(command, shell=True,
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as e:
        print(f"warning: cannot run evaluation command: {e}",
              file=sys.stderr)
        return False
    try:
        proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return False
    return proc.returncode == expected_code


def _kill_tree(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def parse_score(text, method):
    s = extract(text, method)
    if s is None:
        return None
    try:
        v = float(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return int(v) if v.is_integer() else v


# --------------------------------------------------------------- templates

def _content(m):
    c = m.get("content")
    return c if isinstance(c, str) else ("" if c is None else _field_text(c))


def render_chat_template(name, messages):
    """Render a message list into a completion prompt for a built-in
    template, ending with the assistant generation marker."""
    if name == "llama3":
        roles = {"tool": "ipython"}
        out = "<|begin_of_text|>"
        for m in messages:
            role = roles.get(m["role"], m["role"])
            out += (f"<|start_header_id|>{role}<|end_header_id|>\n\n"
                    f"{_content(m)}<|eot_id|>")
        return out + "<|start_header_id|>assistant<|end_header_id|>"
    if name == "zephyr":
        out = ""
        for m in messages:
            out += f"<|{m['role']}|>\n{_content(m)}</s>\n"
        return out + "<|assistant|>"
    if name == "mistral":
        out = ""
        pending_sys = None
        pending_tools = []

        def flush_tools():
            nonlocal out
            if pending_tools:
                body = "\n".join(f"[TOOL_RESULTS] {c} [/TOOL_RESULTS]"
                                 for c in pending_tools)
                out += f"[INST] {body} [/INST]"
                pending_tools.clear()

        for m in messages:
            role, c = m["role"], _content(m)
            if role != "tool":
                flush_tools()
            if role == "system":
                pending_sys = c if pending_sys is None \
                    else pending_sys + "\n\n" + c
            elif role == "user":
                body = f"{pending_sys}\n\n{c}" if pending_sys is not None \
                    else c
                pending_sys = None
                out += f"[INST] {body} [/INST]"
            elif role == "assistant":
                out += f" {c}</s>"
            else:
                pending_tools.append(c)
        flush_tools()
        if pending_sys is not None:
            out += f"[INST] {pending_sys} [/INST]"
        return out
    # chatml (default)
    out = ""
    for m in messages:
        out += f"<|im_start|>{m['role']}\n{_content(m)}<|im_end|>\n"
    return out + "<|im_start|>assistant"


# ------------------------------------------------------------------- tools

def _tool_prompt(tools):
    defs = [{"name": t["name"], "description": t["description"],
             "parameters": t["parameters"]} for t in tools]
    return ("You have access to the following tools:\n"
            + json.dumps(defs, indent=2, ensure_ascii=False) + "\n\n"
            "To call a tool, respond with one or more blocks of the form:\n"
            "<tool_call>\n"
            "{\"name\": \"<tool name>\", \"arguments\": {<JSON arguments>}}\n"
            "</tool_call>\n"
            "Tool results will be provided in the following turn. When you "
            "have the final answer, respond with plain text and no tool "
            "calls.")


def _inject_tool_prompt(messages, tools):
    if not tools:
        return list(messages)
    text = _tool_prompt(tools)
    messages = list(messages)
    if messages and messages[0]["role"] == "system":
        messages[0] = {"role": "system",
                       "content": _content(messages[0]) + "\n\n" + text}
    else:
        messages.insert(0, {"role": "system", "content": text})
    return messages


def _parse_args(raw):
    """Returns (args, error)."""
    if isinstance(raw, dict):
        return raw, None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, None
    if isinstance(raw, str):
        try:
            return json.loads(raw), None
        except ValueError as e:
            return raw, f"ERROR: invalid JSON arguments: {e}"
    return raw, "ERROR: invalid tool arguments"


def _chat_tool_calls(tool_calls):
    out = []
    for i, tc in enumerate(tool_calls):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        args, err = _parse_args(fn.get("arguments"))
        out.append((tc.get("id") or f"call_{i}", fn.get("name"), args, err))
    return out


def _text_tool_calls(text, iteration):
    out = []
    for i, m in enumerate(TOOL_CALL_RE.finditer(text)):
        cid = f"call_{iteration}_{i}"
        try:
            obj = json.loads(m.group(1))
        except ValueError as e:
            out.append((cid, None, m.group(1),
                        f"ERROR: invalid tool call JSON: {e}"))
            continue
        if not isinstance(obj, dict):
            out.append((cid, None, obj, "ERROR: tool call must be an object"))
            continue
        args, err = _parse_args(obj.get("arguments", obj.get("parameters")))
        out.append((cid, obj.get("name"), args, err))
    return out


def run_tool(tools, name, args):
    tool = next((t for t in tools if t["name"] == name), None)
    if tool is None:
        return f"ERROR: unknown tool {name!r}"
    h = tool["handler"]
    if h["type"] == "echo":
        return json.dumps(args, ensure_ascii=False)
    if not isinstance(args, dict):
        return "ERROR: tool arguments must be a JSON object"
    if h["type"] == "static_map":
        key = h["key"]
        v = args.get(key) if key is not None else None
        if v is None:
            return h["default"]
        return h["mapping"].get(_field_text(v), h["default"])
    # script
    v = args.get(h["arg_field"])
    if v is None:
        return f"ERROR: missing argument {h['arg_field']!r}"
    try:
        proc = subprocess.Popen(h["argv"] + [_field_text(v)],
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as e:
        return f"ERROR: cannot run command: {e}"
    try:
        out, err = proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return f"ERROR: command timed out after {SCRIPT_TIMEOUT:g}s"
    if proc.returncode != 0:
        msg = err.decode("utf-8", "replace").strip()
        return f"ERROR: {msg or f'command exited with code {proc.returncode}'}"
    return out.decode("utf-8", "replace")


DETAIL_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens",
               "latency_ms", "finish_reason")


def agentic_loop(cfg, client, base_messages):
    """Run one tool-calling loop. Returns (text_or_None, meta, iterations,
    tool_calls)."""
    completions = client.completions
    tools = cfg["tools"]
    tools_payload = None
    if completions:
        messages = _inject_tool_prompt(base_messages, tools)
    else:
        messages = list(base_messages)
        if tools:
            tools_payload = [{"type": "function",
                              "function": {"name": t["name"],
                                           "description": t["description"],
                                           "parameters": t["parameters"]}}
                             for t in tools]
    details, calls = [], []
    iterations = 0
    text = None
    finish = "max_iterations"
    start = time.monotonic()
    while iterations < cfg["max_iterations"]:
        msg, meta = client.call(messages, tools=tools_payload)
        if msg is None:
            finish = "error"
            break
        iterations += 1
        details.append({k: meta[k] for k in DETAIL_KEYS})
        if completions:
            parsed = _text_tool_calls(msg["content"], iterations)
        else:
            parsed = _chat_tool_calls(msg["tool_calls"] or [])
        if not parsed:
            text = msg["content"]
            finish = "stop"
            break
        if completions:
            messages.append({"role": "assistant", "content": msg["content"]})
        else:
            asst = dict(msg["raw"] or {})
            asst["role"] = "assistant"
            asst.setdefault("content", None)
            messages.append(asst)
        for cid, name, args, err in parsed:
            result = err if err is not None else run_tool(tools, name, args)
            calls.append({"iteration": iterations, "tool": name,
                          "args": args, "result": result})
            tm = {"role": "tool", "content": result}
            if not completions:
                tm["tool_call_id"] = cid
            messages.append(tm)
    elapsed = time.monotonic() - start
    meta = {"model": cfg["model"],
            "total_prompt_tokens": sum(d["prompt_tokens"] for d in details),
            "total_completion_tokens":
                sum(d["completion_tokens"] for d in details),
            "total_tokens": sum(d["total_tokens"] for d in details),
            "latency_ms": int(round(elapsed * 1000)),
            "finish_reason": finish,
            "iterations_detail": details}
    return text, meta, iterations, calls


# ------------------------------------------------------------------ client

class BudgetExceeded(Exception):
    """Raised instead of sending a request once the cost budget is spent."""


class CostTracker:
    def __init__(self, budget):
        self.lock = threading.Lock()
        self.budget = budget
        self.prompt = 0.0
        self.completion = 0.0

    def add(self, rates, pt, ct):
        if rates is None:
            return
        with self.lock:
            self.prompt += pt / 1000.0 * rates["prompt_cost_per_1k"]
            self.completion += ct / 1000.0 * rates["completion_cost_per_1k"]

    @property
    def total(self):
        with self.lock:
            return self.prompt + self.completion

    def exhausted(self):
        return self.budget is not None and self.total >= self.budget - 1e-12

    def summary(self):
        total = self.total
        out = {"total": round(total, 6), "prompt": round(self.prompt, 6),
               "completion": round(self.completion, 6),
               "budget": self.budget}
        if self.budget is not None:
            out["budget_remaining"] = round(max(0.0, self.budget - total), 6)
        else:
            out["budget_remaining"] = None
        out["budget_exceeded"] = self.exhausted()
        return out


WINDOW = 60.0


class RateLimiter:
    """Sliding 60-second window limiter for requests (rpm) and tokens (tpm).
    Also refuses to dispatch once the cost budget has been exhausted."""

    def __init__(self, rpm, tpm, cost=None):
        self.rpm = rpm
        self.tpm = tpm
        self.cost = cost
        self.cond = threading.Condition()
        self.starts = deque()
        self.tokens = deque()  # [start_time, tokens] (mutable)

    def _prune(self, now):
        while self.starts and self.starts[0] <= now - WINDOW:
            self.starts.popleft()
        while self.tokens and self.tokens[0][0] <= now - WINDOW:
            self.tokens.popleft()

    def acquire(self, reserve):
        with self.cond:
            while True:
                if self.cost is not None and self.cost.exhausted():
                    raise BudgetExceeded()
                now = time.monotonic()
                self._prune(now)
                wait = 0.0
                if self.rpm is not None and len(self.starts) >= self.rpm:
                    wait = self.starts[0] + WINDOW - now
                if self.tpm is not None and self.tokens:
                    used = sum(e[1] for e in self.tokens)
                    if used + reserve > self.tpm:
                        need = used + reserve - self.tpm
                        w = self.tokens[-1][0] + WINDOW - now
                        freed = 0
                        for e in self.tokens:
                            freed += e[1]
                            if freed >= need:
                                w = e[0] + WINDOW - now
                                break
                        wait = max(wait, w, 0.01)
                if wait <= 0:
                    self.starts.append(now)
                    entry = [now, reserve]
                    if self.tpm is not None:
                        self.tokens.append(entry)
                    return entry
                self.cond.wait(min(wait, 0.25))

    def settle(self, entry, actual):
        """Replace a reservation with the actual token usage."""
        with self.cond:
            entry[1] = actual
            self.cond.notify_all()


def estimate_tokens(messages):
    words = 0
    for m in messages:
        words += len(_content(m).split())
    return int(math.ceil(words / 0.75))


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.api_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.first_start = None
        self.last_end = None

    def record(self, start, end):
        with self.lock:
            self.api_calls += 1
            if self.first_start is None or start < self.first_start:
                self.first_start = start
            if self.last_end is None or end > self.last_end:
                self.last_end = end

    def tokens(self, p, c):
        with self.lock:
            self.prompt_tokens += p
            self.completion_tokens += c


class Client:
    def __init__(self, cfg, stats_list, limiter, cost=None):
        self.cost = cost
        self.completions = cfg.get("api_type") == "completions"
        self.url = cfg["api_url"] + ("/v1/completions" if self.completions
                                     else "/v1/chat/completions")
        self.cfg = cfg
        self.stats = stats_list
        self.limiter = limiter

    def _post(self, payload, reserve):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=data, method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json"})
        entry = self.limiter.acquire(reserve)
        start = time.monotonic()
        status, body, err = None, None, None
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                body = e.read()
            except Exception:
                body = b""
        except Exception as e:  # connection errors, timeouts
            err = e
        end = time.monotonic()
        for s in self.stats:
            s.record(start, end)
        return status, body, err, (end - start), entry

    def complete(self, messages, model=None, temperature=None):
        """One logical attempt with 5xx retries. Returns (text, meta) or
        (None, None) if the request ultimately failed."""
        msg, meta = self.call(messages, model, temperature)
        if msg is None:
            return None, None
        return msg["content"], meta

    def call(self, messages, model=None, temperature=None, tools=None):
        """Like complete() but returns (message, meta) where message is
        {"content": str, "tool_calls": list|None, "raw": dict|None}."""
        model = model if model is not None else self.cfg["model"]
        temperature = self.cfg["temperature"] if temperature is None \
            else temperature
        completions = self.completions
        if completions:
            payload = {"model": model,
                       "prompt": render_chat_template(
                           self.cfg["chat_template"], messages),
                       "temperature": temperature,
                       "max_tokens": self.cfg["max_tokens"]}
        else:
            payload = {"model": model, "messages": messages,
                       "temperature": temperature,
                       "max_tokens": self.cfg["max_tokens"]}
            if tools:
                payload["tools"] = tools
        reserve = estimate_tokens(messages) + self.cfg["max_tokens"]
        last_problem = None
        for attempt in range(MAX_RETRIES + 1):
            status, body, err, latency, entry = self._post(payload, reserve)
            self.limiter.settle(entry, 0)
            retryable = False
            if err is not None:
                last_problem = f"request error: {err}"
                retryable = True
            elif status >= 500:
                last_problem = f"HTTP {status}"
                retryable = True
            elif status >= 400:
                last_problem = f"HTTP {status}"
            else:
                try:
                    obj = json.loads(body.decode("utf-8"))
                    choice = obj["choices"][0]
                    raw = None
                    tool_calls = None
                    if completions:
                        text = choice.get("text")
                    else:
                        raw = choice.get("message") or {}
                        text = raw.get("content")
                        tool_calls = raw.get("tool_calls") or None
                    if text is None:
                        text = ""
                    if not isinstance(text, str):
                        text = _field_text(text)
                    usage = obj.get("usage") or {}
                    pt = int(usage.get("prompt_tokens") or 0)
                    ct = int(usage.get("completion_tokens") or 0)
                    tt = usage.get("total_tokens")
                    tt = int(tt) if tt is not None else pt + ct
                    for s in self.stats:
                        s.tokens(pt, ct)
                    self.limiter.settle(entry, pt + ct)
                    if self.cost is not None:
                        self.cost.add(self.cfg["cost"], pt, ct)
                    meta = {"model": model,
                            "prompt_tokens": pt,
                            "completion_tokens": ct,
                            "total_tokens": tt,
                            "latency_ms": int(round(latency * 1000)),
                            "finish_reason": choice.get("finish_reason")}
                    return {"content": text, "tool_calls": tool_calls,
                            "raw": raw}, meta
                except Exception as e:
                    last_problem = f"invalid response body: {e}"
            if not retryable:
                break
        print(f"warning: request failed after retries ({last_problem})",
              file=sys.stderr)
        return None, None


# --------------------------------------------------------------- execution

def judge(ev, client, item, text, meta):
    """Run the LLM judge. Returns (passed, score) and attaches judge_meta."""
    system = fill_response(item["judge_system"], text) \
        if item["judge_system"] is not None else None
    user = fill_response(item["judge_user"], text)
    jtext, jmeta = client.complete(_messages(system, user),
                                   model=ev["model"], temperature=0.0)
    meta["judge_meta"] = jmeta
    if jtext is None:
        return False, None
    score = parse_score(jtext, ev["extract"])
    if score is None:
        return False, None
    return score >= ev["threshold"], score


def evaluate_item(ev, client, item, text, meta):
    """Returns (passed, extracted_answer, judge_score)."""
    if ev["type"] == "script":
        command = fill_response(item["command"], text)
        return run_script(command, ev["success_exit_code"]), None, None
    if ev["type"] == "llm_judge":
        passed, score = judge(ev, client, item, text, meta)
        return passed, None, score
    passed, extracted = evaluate(ev, text, item["row"])
    return passed, extracted, None


def _icl_messages(item, setup):
    messages = []
    if item["system"] is not None:
        messages.append({"role": "system", "content": item["system"]})
    messages.extend(setup["messages"])
    messages.append({"role": "user", "content": item["user"]})
    return messages


def _attempt_plan(cfg):
    """Yield the ICL setup (or None) to use for each successive attempt and
    the maximum number of attempts; returns (picker, max_attempts)."""
    icl = cfg["icl"]
    scheme = cfg["scheme"]
    ns = cfg["num_solutions"]
    if scheme == "greedy":
        if icl is None:
            return (lambda i: None), 1
        setups = icl["setups"]
        return (lambda i: setups[i]), min(ns, len(setups))
    max_attempts = ns if scheme in ("sample", "agentic") \
        else cfg["max_attempts"]
    if icl is None:
        return (lambda i: None), max_attempts
    setups = icl["setups"]
    strategy = icl["strategy"]
    if strategy == "fixed":
        return (lambda i: setups[0]), max_attempts
    if strategy == "random":
        rng = random.Random()
        return (lambda i: rng.choice(setups)), max_attempts
    return (lambda i: setups[i % len(setups)]), max_attempts


def process_row_multi(cfg, client, item):
    ev = cfg["evaluation"]
    field = cfg["output_field"]
    gated = cfg["scheme"] == "rejection"
    schema = cfg["output_schema"]
    pick, max_attempts = _attempt_plan(cfg)
    outputs, metas = [], []
    passed_count = failed_count = attempts = 0
    for i in range(max_attempts):
        if gated and passed_count >= cfg["num_solutions"]:
            break
        attempts += 1
        setup = pick(i)
        name = setup["name"] if setup is not None else None
        messages = item["messages"] if setup is None \
            else _icl_messages(item, setup)
        if cfg["scheme"] == "agentic":
            text, meta, iters, calls = agentic_loop(cfg, client, messages)
            meta["iterations"] = iters
            meta["tool_calls"] = calls
        else:
            text, meta = client.complete(messages)
        if text is None and meta is None:
            meta = {"model": cfg["model"], "prompt_tokens": None,
                    "completion_tokens": None, "total_tokens": None,
                    "latency_ms": None, "finish_reason": None}
        meta["icl_setup"] = name
        metas.append(meta)
        if text is None:
            meta["evaluation_passed"] = None if ev is None else False
            failed_count += 1
            continue
        value = text
        if schema is not None:
            ok, parsed, err = check_output_schema(schema, text)
            meta["schema_valid"] = ok
            if not ok:
                meta["schema_error"] = err
                meta["evaluation_passed"] = False
                failed_count += 1
                continue
            value = parsed
        if ev is None:
            meta["evaluation_passed"] = None if schema is None else True
            outputs.append({field: value, "icl_setup": name})
            passed_count += 1
            continue
        passed, extracted, score = evaluate_item(ev, client, item, text, meta)
        passed = bool(passed)
        meta["evaluation_passed"] = passed
        if extracted is not None:
            meta["extracted_answer"] = extracted
        if ev["type"] == "llm_judge":
            meta["judge_score"] = score
        if passed:
            passed_count += 1
        else:
            failed_count += 1
        if passed or not gated:
            outputs.append({field: value, "icl_setup": name})
    return {"input": item["row"], "output": outputs,
            "result": {"passed": passed_count, "failed": failed_count,
                       "attempts": attempts},
            "meta": metas}


def process_row(cfg, client, item):
    if cfg["list_format"]:
        return process_row_multi(cfg, client, item)
    if cfg["scheme"] == "agentic":
        return process_row_agentic(cfg, client, item)
    ev = cfg["evaluation"]
    field = cfg["output_field"]
    row = item["row"]
    metas = []
    attempts = 0
    attempts_allowed = cfg["n"] if cfg["scheme"] == "rejection" else 1
    schema = cfg["output_schema"]
    gated = cfg["scheme"] == "rejection"
    score = None
    sinfo = None
    for _ in range(attempts_allowed):
        attempts += 1
        text, meta = client.complete(item["messages"])
        if text is None:
            # request failed after retries: row fails
            break
        metas.append(meta)
        value = text
        if schema is not None:
            ok, parsed, err = check_output_schema(schema, text)
            if not ok:
                sinfo = {"schema_valid": False, "schema_error": err}
                score = None
                if gated:
                    continue
                return _row(row, None, False, None, attempts, metas, cfg,
                            None, sinfo)
            sinfo = {"schema_valid": True}
            value = parsed
        if ev is None:
            passed = None if schema is None else True
            return _row(row, {field: value}, passed, None, attempts, metas,
                        cfg, None, sinfo)
        passed, extracted, score = evaluate_item(ev, client, item, text, meta)
        if passed or not gated:
            return _row(row, {field: value}, passed, extracted, attempts,
                        metas, cfg, score, sinfo)
    return _row(row, None, False, None, attempts, metas, cfg, score, sinfo)


def process_row_agentic(cfg, client, item):
    ev = cfg["evaluation"]
    text, meta, iters, calls = agentic_loop(cfg, client, item["messages"])
    schema = cfg["output_schema"]
    passed, extracted, score = False, None, None
    output = None
    sinfo = None
    if text is not None:
        value = text
        ok = True
        if schema is not None:
            ok, parsed, err = check_output_schema(schema, text)
            sinfo = {"schema_valid": ok}
            if ok:
                value = parsed
            else:
                sinfo["schema_error"] = err
        if ok:
            output = {cfg["output_field"]: value}
            if ev is None:
                passed = None if schema is None else True
            else:
                passed, extracted, score = evaluate_item(ev, client, item,
                                                         text, meta)
                passed = bool(passed)
    result = {"passed": passed, "extracted_answer": extracted,
              "attempts": 1, "iterations": iters, "tool_calls": calls}
    if ev is not None and ev["type"] == "llm_judge":
        result["judge_score"] = score
    if sinfo:
        result.update(sinfo)
    return {"input": item["row"], "output": output, "result": result,
            "meta": meta}


def _row(row, output, passed, extracted, attempts, metas, cfg, score=None,
         sinfo=None):
    if cfg["scheme"] == "rejection" and attempts > 1:
        meta = metas
    else:
        meta = metas[0] if metas else None
    result = {"passed": passed, "extracted_answer": extracted,
              "attempts": attempts}
    ev = cfg["evaluation"]
    if ev is not None and ev["type"] == "llm_judge":
        result["judge_score"] = score
    if sinfo:
        result.update(sinfo)
    return {"input": row, "output": output, "result": result, "meta": meta}


def concurrency_for(rpm):
    # Enough workers that request starts are bounded by the rate limiter
    # rather than by waiting for responses (latency up to ~30s at the cap).
    return max(4, min(256, int(math.ceil(rpm / 2.0))))


def parse_inputs(args, multi, names):
    """Map task name -> input path."""
    inputs = args.input or []
    if inputs and args.input_dir is not None:
        raise InputError("--input and --input-dir cannot be combined")
    if args.input_dir is not None:
        if not os.path.isdir(args.input_dir):
            raise InputError(f"input directory not found: {args.input_dir}")
        paths = {}
        for n in names:
            p = os.path.join(args.input_dir, f"{n}.jsonl")
            if not os.path.isfile(p):
                raise InputError(f"missing input file for task {n!r}: {p}")
            paths[n] = p
        return paths
    if not inputs:
        raise InputError("an input is required (--input or --input-dir)")
    if not multi:
        if len(inputs) != 1:
            raise InputError("single-task configs take exactly one --input")
        spec = inputs[0]
        name = names[0]
        if spec.startswith(name + "=") and not os.path.exists(spec):
            spec = spec[len(name) + 1:]
        return {name: spec}
    paths = {}
    for spec in inputs:
        if "=" not in spec:
            raise InputError(f"multi-task configs require --input "
                             f"<task>=<path>, got {spec!r}")
        n, p = spec.split("=", 1)
        if not n or not p:
            raise InputError(f"invalid --input value {spec!r}")
        if n in paths:
            raise InputError(f"duplicate --input for task {n!r}")
        paths[n] = p
    for n in names:
        if n not in paths:
            raise InputError(f"missing --input for task {n!r}")
    return paths


def _output_paths(args, multi, names):
    if not multi:
        return {names[0]: args.output}
    out_dir = args.output
    if os.path.exists(out_dir) and not os.path.isdir(out_dir):
        raise InputError(f"--output must be a directory for multi-task "
                         f"configs: {out_dir}")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as e:
        raise InputError(f"cannot create output directory {out_dir}: {e}")
    return {n: os.path.join(out_dir, f"{n}.jsonl") for n in names}


def _row_complete(obj, cfg):
    """Whether a previously written output row can be kept on resume."""
    if not isinstance(obj, dict) or "input" not in obj or \
            not isinstance(obj.get("result"), dict):
        return False
    out = obj.get("output")
    ns = cfg["num_solutions"]
    if isinstance(out, list):
        return len(out) >= ns
    if cfg["scheme"] == "rejection" or cfg["list_format"]:
        return out is not None and ns <= 1
    return True


def _resume_prefix(path, cfg):
    """Return the leading lines of an existing output file that represent
    completed rows."""
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise InputError(f"cannot read output file {path}: {e}")
    keep = []
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            break
        if not _row_complete(obj, cfg):
            break
        keep.append(line)
    return keep


def _open_outputs(paths, keep):
    files = {}
    try:
        for n, p in paths.items():
            f = open(p, "w", encoding="utf-8")
            files[n] = f
            for line in keep.get(n, []):
                f.write(line + "\n")
            f.flush()
    except OSError as e:
        for f in files.values():
            f.close()
        raise InputError(f"cannot open output file {p}: {e}")
    return files


def _row_passed(r):
    if isinstance(r["output"], list):
        return r["result"]["passed"] > 0
    return r["output"] is not None and r["result"]["passed"] is not False


def _counts(results):
    passed = sum(1 for r in results if _row_passed(r))
    return len(results), passed, len(results) - passed


def _solutions(results):
    total = 0
    for r in results:
        if isinstance(r["output"], list):
            total += len(r["output"])
        elif r["output"] is not None:
            total += 1
    return total


# ----------------------------------------------------------------- dry run

def _avg_attempts(cfg):
    if cfg["list_format"]:
        return _attempt_plan(cfg)[1]
    if cfg["scheme"] == "rejection":
        return cfg["n"]
    return 1


def dry_run_estimate(tasks, prepared):
    per = {}
    total_inputs = 0
    total_tokens = 0
    total_cost = 0.0
    minutes = 0.0
    for t in tasks:
        items = prepared[t["name"]]
        k = len(items)
        words = 0
        setup = t["icl"]["setups"][0] if t["icl"] else None
        for item in items:
            msgs = item["messages"] if setup is None \
                else _icl_messages(item, setup)
            words += sum(len(_content(m).split()) for m in msgs)
        avg = words / k if k else 0.0
        est_prompt = avg * 1.33 * k
        est_comp = k * t["max_tokens"]
        rates = t["cost"]
        est_cost = 0.0
        if rates is not None:
            est_cost = (est_prompt / 1000.0 * rates["prompt_cost_per_1k"] +
                        est_comp / 1000.0 * rates["completion_cost_per_1k"])
        per[t["name"]] = {"inputs": k,
                          "est_prompt_tokens": int(round(est_prompt)),
                          "est_completion_tokens": est_comp,
                          "est_total_tokens":
                              int(round(est_prompt + est_comp)),
                          "est_cost": round(est_cost, 6)}
        total_inputs += k
        total_tokens += est_prompt + est_comp
        total_cost += est_cost
        if t["rpm"]:
            minutes += k * _avg_attempts(t) / t["rpm"]
    return {"tasks": per, "total_inputs": total_inputs,
            "est_total_tokens": int(round(total_tokens)),
            "est_total_cost": round(total_cost, 6),
            "est_time_minutes": round(minutes, 2)}


# ---------------------------------------------------------------- progress

class Progress:
    INTERVAL = 5.0

    def __init__(self, total, show_eval, cost, stats):
        self.total = total
        self.show_eval = show_eval
        self.cost = cost
        self.stats = stats
        self.lock = threading.Lock()
        self.done = self.passed = self.failed = 0
        self.start = time.monotonic()
        self.step = total / 10.0
        self.next_mark = self.step
        self.last_print = self.start
        self.last_done = None
        self.stop_ev = threading.Event()
        self.thread = threading.Thread(target=self._tick, daemon=True)

    def begin(self):
        self.thread.start()

    def _tick(self):
        while not self.stop_ev.wait(0.5):
            with self.lock:
                if time.monotonic() - self.last_print >= self.INTERVAL:
                    self._print()

    def row_done(self, r):
        with self.lock:
            self.done += 1
            if _row_passed(r):
                self.passed += 1
            else:
                self.failed += 1
            if self.done >= self.next_mark - 1e-9:
                while self.next_mark <= self.done + 1e-9:
                    self.next_mark += self.step
                self._print()

    def _print(self):
        now = time.monotonic()
        self.last_print = now
        self.last_done = self.done
        elapsed = now - self.start
        total = self.total
        pct = int(self.done * 100 / total) if total else 100
        parts = [f"[{self.done}/{total}] {pct}% complete"]
        if self.show_eval:
            parts.append(f"{self.passed} passed, {self.failed} failed")
        rpm = self.stats.api_calls / elapsed * 60 if elapsed > 0 else 0.0
        parts.append(f"{rpm:.1f} rpm")
        if self.cost is not None:
            parts.append(f"${self.cost.total:.2f} spent")
        if self.done:
            eta = elapsed / self.done * (total - self.done)
        else:
            eta = 0.0
        parts.append(f"ETA: {int(round(eta))}s")
        print(" | ".join(parts), file=sys.stderr, flush=True)

    def finish(self):
        self.stop_ev.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        with self.lock:
            if self.last_done != self.done:
                self._print()


# --------------------------------------------------------------------- run

def run(args):
    data = read_config(args.config)
    multi, raw = select_tasks(data, args.task)
    tasks = [build_task(n, t, args, multi) for n, t in raw]
    names = [t["name"] for t in tasks]
    paths = parse_inputs(args, multi, names)
    if multi:
        extra = sorted(set(paths) - set(names))
        if extra:
            raise InputError(f"--input given for unknown or unselected "
                             f"task(s): {', '.join(extra)}")
    prepared = {t["name"]: load_input(paths[t["name"]], t) for t in tasks}
    if args.dry_run:
        print(json.dumps(dry_run_estimate(tasks, prepared)))
        return 0

    budget = args.budget
    if budget is not None:
        budget = _num(budget, "--budget", float, 0)
    else:
        for t in tasks:
            if t["cost"] is not None and t["cost"]["budget"] is not None:
                budget = t["cost"]["budget"]
                break
    cost_enabled = budget is not None or \
        any(t["cost"] is not None for t in tasks)
    cost = CostTracker(budget)

    out_paths = _output_paths(args, multi, names)
    keep = {}
    if args.resume:
        for t in tasks:
            keep[t["name"]] = _resume_prefix(out_paths[t["name"]], t)
    resumed = {n: len(keep.get(n, [])) for n in names}
    outputs = _open_outputs(out_paths, keep)
    todo = {n: prepared[n][resumed[n]:] for n in names}

    stats = Stats()
    task_stats = {n: Stats() for n in names}
    limiters = {}
    clients = {}
    for t in tasks:
        key = (t["api_url"], t["rpm"], t["tpm"])
        if key not in limiters:
            limiters[key] = RateLimiter(t["rpm"], t["tpm"], cost)
        clients[t["name"]] = Client(t, [stats, task_stats[t["name"]]],
                                    limiters[key], cost)
    total_rows = sum(len(p) for p in todo.values())
    progress = None
    if args.progress and total_rows:
        show_eval = any(t["evaluation"] is not None or
                        t["output_schema"] is not None for t in tasks)
        progress = Progress(total_rows, show_eval,
                            cost if cost_enabled else None, stats)
        progress.begin()

    def on_done(fut):
        if progress is None or fut.cancelled() or \
                fut.exception() is not None:
            return
        progress.row_done(fut.result())

    pools = {}
    futures = {}
    try:
        for t in tasks:
            n = t["name"]
            items = todo[n]
            mc = t["max_concurrent"]
            if mc is None:
                mc = concurrency_for(t["rpm"]) if t["rpm"] else 64
            pools[n] = ThreadPoolExecutor(
                max_workers=max(1, min(mc, len(items) or 1)))
            futures[n] = []
            for item in items:
                fut = pools[n].submit(process_row, t, clients[n], item)
                fut.add_done_callback(on_done)
                futures[n].append(fut)
        results = {}
        for t in tasks:
            n = t["name"]
            res = []
            with outputs[n] as out:
                for fut in futures[n]:
                    try:
                        r = fut.result()
                    except BudgetExceeded:
                        break
                    res.append(r)
                    out.write(json.dumps(r, ensure_ascii=False) + "\n")
                    out.flush()
            results[n] = res
    finally:
        for p in pools.values():
            p.shutdown(wait=True, cancel_futures=True)
        for f in outputs.values():
            if not f.closed:
                f.close()
        if progress is not None:
            progress.finish()

    all_results = [r for n in names for r in results[n]]
    total, passed, failed = _counts(all_results)
    if stats.first_start is not None and stats.last_end is not None:
        elapsed = stats.last_end - stats.first_start
    else:
        elapsed = 0.0
    elapsed_r = round(elapsed, 1)
    throughput = round(stats.api_calls / elapsed * 60, 1) if elapsed > 0 \
        else 0.0
    per = {}
    for n in names:
        tt, tp, tf = _counts(results[n])
        ts = task_stats[n]
        sol = _solutions(results[n])
        per[n] = {"total": tt, "passed": tp, "failed": tf,
                  "total_solutions": sol,
                  "avg_solutions_per_input":
                      round(sol / tt, 2) if tt else 0.0,
                  "total_api_calls": ts.api_calls,
                  "total_prompt_tokens": ts.prompt_tokens,
                  "total_completion_tokens": ts.completion_tokens}
        if args.resume:
            per[n]["resumed_from"] = resumed[n]
    summary = {"total": total}
    if args.resume:
        summary["resumed_from"] = sum(resumed.values())
    summary.update({"passed": passed,
                    "failed": failed,
                    "total_prompt_tokens": stats.prompt_tokens,
                    "total_completion_tokens": stats.completion_tokens,
                    "total_api_calls": stats.api_calls,
                    "elapsed_seconds": elapsed_r,
                    "throughput_rpm": throughput,
                    "tasks": per})
    if cost_enabled:
        summary["cost"] = cost.summary()
    print(json.dumps(summary))
    return 0


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py")
    sub = p.add_subparsers(dest="command")
    r = sub.add_parser("run", help="run one or more tasks")
    r.add_argument("--config", required=True)
    r.add_argument("--input", action="append",
                   help="input JSONL path, or <task>=<path> (repeatable)")
    r.add_argument("--input-dir", dest="input_dir",
                   help="directory containing <task_name>.jsonl files")
    r.add_argument("--output", required=True)
    r.add_argument("--task", action="append",
                   help="run only the named task (repeatable)")
    r.add_argument("--api-url", dest="api_url")
    r.add_argument("--model")
    r.add_argument("--eval-model", dest="eval_model")
    r.add_argument("--rpm", type=int)
    r.add_argument("--tpm", type=int)
    r.add_argument("--max-concurrent", dest="max_concurrent", type=int)
    r.add_argument("--budget", type=float)
    r.add_argument("--resume", action="store_true")
    r.add_argument("--dry-run", dest="dry_run", action="store_true")
    r.add_argument("--progress", action="store_true")
    r.add_argument("--max-tokens", dest="max_tokens", type=int)
    r.add_argument("--scheme")
    r.add_argument("--temperature", type=float)
    r.add_argument("--n", type=int)
    r.add_argument("--num-solutions", dest="num_solutions", type=int)
    r.add_argument("--icl-strategy", dest="icl_strategy",
                   choices=ICL_STRATEGIES)
    r.add_argument("--icl-k", dest="icl_k", type=int)
    r.add_argument("--api-type", dest="api_type", choices=API_TYPES)
    r.add_argument("--chat-template", dest="chat_template",
                   choices=CHAT_TEMPLATES)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.print_help(sys.stderr)
        return 1
    try:
        return run(args)
    except ConfigError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        return 1
    except InputError as e:
        print(f"input error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
