#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat API."""

import argparse
import json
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

SCHEMES = ("greedy", "sample", "rejection", "agentic")
API_TYPES = ("chat", "completions")
CHAT_TEMPLATES = ("chatml", "llama3", "mistral", "zephyr")
HANDLER_TYPES = ("echo", "static_map", "script")
TOOL_CALL_BLOCK = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
ICL_STRATEGIES = ("fixed", "random", "round_robin")
EVAL_TYPES = ("exact_match", "contains", "regex", "llm_judge", "script")
EXTRACTS = ("last_number", "first_number", "last_line", "letter", "full")
NUMERIC_EXTRACTS = ("last_number", "first_number")
MAX_TRIES = 3  # total HTTP attempts per logical call (initial + retries)
SCRIPT_TIMEOUT = 10.0
RESPONSE_KEY = "__response__"
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
# Talk to the API directly; ignore HTTP(S)_PROXY environment settings.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
NUMBER = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?|-?\.\d+")
FIRST_NUMBER = re.compile(r"-?\d+(?:\.\d+)?|-?\.\d+")
LETTER_PATTERNS = [
    re.compile(r"(?i:answer)\s*(?:(?i:is)\s*)?[:\-]?\s*\(?([A-D])(?![A-Za-z0-9])"),
    re.compile(r"\(([A-D])\)"),
    re.compile(r"(?<![A-Za-z0-9])([A-D])\)"),
    re.compile(r"(?<![A-Za-z0-9])([A-D])(?![A-Za-z0-9])"),
]


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------- config


def _num(value, kind, name):
    if isinstance(value, bool):
        raise ConfigError("%s must be a number" % name)
    try:
        return kind(value)
    except (TypeError, ValueError):
        raise ConfigError("%s must be a%s %s" % (name, "n" if kind is int else "", kind.__name__))


def _merge(base, over):
    """Recursively merge mapping `over` onto mapping `base`."""
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def read_yaml(path):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise ConfigError("PyYAML is required (pip install -r requirements.txt)")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("malformed YAML in %s: %s" % (path, e))


def _prompt_pair(prompt, where):
    for key in ("system", "user"):
        v = prompt.get(key)
        if v is not None and not isinstance(v, str):
            raise ConfigError("%s.%s must be a string" % (where, key))
    if prompt.get("user") is None:
        raise ConfigError("%s.user is required" % where)
    return prompt.get("system"), prompt["user"]


def build_task_cfg(task, args):
    """Validate one (already merged) task mapping and apply CLI overrides."""

    def section(name, required=True):
        v = task.get(name)
        if v is None:
            if required:
                raise ConfigError("task.%s is required" % name)
            return None
        if not isinstance(v, dict):
            raise ConfigError("task.%s must be a mapping" % name)
        return v

    prompt = section("prompt")
    gen = section("generation", required=False) or {}
    evaluation = section("evaluation", required=False)

    cfg = {}
    cfg["name"] = task.get("name")
    cfg["api_url"] = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["model"] = args.model if args.model is not None else task.get("model")
    rpm = args.rpm if args.rpm is not None else task.get("rpm", 60)
    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    temperature = args.temperature if args.temperature is not None else gen.get("temperature")
    n = args.n if args.n is not None else gen.get("n", 1)

    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise ConfigError("task.api_url is required and must be a string")
    cfg["api_url"] = cfg["api_url"].rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"]:
        raise ConfigError("task.model is required and must be a string")
    rpm = _num(rpm, float, "task.rpm")
    if rpm <= 0:
        raise ConfigError("task.rpm must be > 0")
    cfg["rpm"] = rpm
    max_tokens = _num(max_tokens, int, "generation.max_tokens")
    if max_tokens <= 0:
        raise ConfigError("generation.max_tokens must be > 0")
    cfg["max_tokens"] = max_tokens

    if scheme not in SCHEMES:
        raise ConfigError("generation.scheme must be one of %s, got %r" % (", ".join(SCHEMES), scheme))
    cfg["scheme"] = scheme
    if scheme == "greedy":
        temperature = 0.0
    elif scheme == "agentic":
        temperature = 0.0 if temperature is None else _num(temperature, float, "generation.temperature")
        if temperature < 0:
            raise ConfigError("generation.temperature must be >= 0")
    else:
        if temperature is None:
            raise ConfigError("generation.temperature is required for scheme %r" % scheme)
        temperature = _num(temperature, float, "generation.temperature")
        if temperature <= 0:
            raise ConfigError("generation.temperature must be > 0 for scheme %r" % scheme)
    cfg["temperature"] = float(temperature)
    if scheme == "rejection":
        n = _num(n, int, "generation.n")
        if n < 1:
            raise ConfigError("generation.n must be >= 1 for rejection")
    else:
        n = 1
    cfg["n"] = n

    api_type = getattr(args, "api_type", None) or task.get("api_type", "chat")
    if api_type not in API_TYPES:
        raise ConfigError("api_type must be one of %s, got %r" % (", ".join(API_TYPES), api_type))
    cfg["api_type"] = api_type
    tmpl = getattr(args, "chat_template", None) or task.get("chat_template") or "chatml"
    if tmpl not in CHAT_TEMPLATES:
        raise ConfigError("chat_template must be one of %s, got %r" % (", ".join(CHAT_TEMPLATES), tmpl))
    cfg["chat_template"] = tmpl

    if scheme == "agentic":
        mi = _num(gen.get("max_iterations", 10), int, "generation.max_iterations")
        if mi < 1:
            raise ConfigError("generation.max_iterations must be >= 1")
        cfg["max_iterations"] = mi
        cfg["tools"] = build_tools(task.get("tools"))
    else:
        cfg["max_iterations"] = None
        cfg["tools"] = None

    cfg["system"], cfg["user"] = _prompt_pair(prompt, "prompt")

    if evaluation is None:
        if scheme == "rejection":
            raise ConfigError("evaluation is required for scheme 'rejection'")
        cfg["evaluation"] = None
    else:
        cfg["evaluation"] = build_eval_cfg(evaluation, cfg, args)

    of = task.get("output_field", "output")
    if not isinstance(of, str) or not of:
        raise ConfigError("task.output_field must be a non-empty string")
    cfg["output_field"] = of

    ns = getattr(args, "num_solutions", None)
    if ns is None:
        ns = task.get("num_solutions", 1)
    ns = _num(ns, int, "num_solutions")
    if ns < 1:
        raise ConfigError("num_solutions must be >= 1")
    cfg["num_solutions"] = ns

    cfg["icl"] = build_icl_cfg(task.get("icl"), cfg, args)

    ma = gen.get("max_attempts")
    if ma is None:
        ma = 3 * ns
    ma = _num(ma, int, "generation.max_attempts")
    if ma < 1:
        raise ConfigError("generation.max_attempts must be >= 1")
    cfg["max_attempts"] = ma
    cfg["list_format"] = cfg["icl"] is not None or ns > 1
    return cfg


def build_tools(tools):
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ConfigError("tools must be a list")
    out = []
    seen = set()
    for i, t in enumerate(tools):
        where = "tools[%d]" % i
        if not isinstance(t, dict):
            raise ConfigError("%s must be a mapping" % where)
        name = t.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("%s.name is required and must be a non-empty string" % where)
        if name in seen:
            raise ConfigError("duplicate tool name %r" % name)
        seen.add(name)
        desc = t.get("description", "")
        if not isinstance(desc, str):
            raise ConfigError("%s.description must be a string" % where)
        params = t.get("parameters")
        if params is None:
            params = {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            raise ConfigError("%s.parameters must be a mapping" % where)
        h = t.get("handler")
        if not isinstance(h, dict):
            raise ConfigError("%s.handler is required and must be a mapping" % where)
        htype = h.get("type")
        if htype not in HANDLER_TYPES:
            raise ConfigError("%s.handler.type must be one of %s, got %r"
                              % (where, ", ".join(HANDLER_TYPES), htype))
        handler = {"type": htype}
        if htype == "static_map":
            mapping = h.get("mapping") or {}
            if not isinstance(mapping, dict):
                raise ConfigError("%s.handler.mapping must be a mapping" % where)
            handler["mapping"] = {str(k): v for k, v in mapping.items()}
            handler["default"] = h.get("default", "NOT_FOUND")
            req = params.get("required") or []
            props = params.get("properties") or {}
            if isinstance(req, list) and req:
                handler["key"] = str(req[0])
            elif isinstance(props, dict) and props:
                handler["key"] = str(next(iter(props)))
            else:
                handler["key"] = None
        elif htype == "script":
            cmd = h.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise ConfigError("%s.handler.command is required for type 'script'" % where)
            try:
                handler["argv"] = shlex.split(cmd)
            except ValueError as e:
                raise ConfigError("%s.handler.command is invalid: %s" % (where, e))
            af = h.get("arg_field")
            if not isinstance(af, str) or not af:
                raise ConfigError("%s.handler.arg_field is required for type 'script'" % where)
            handler["arg_field"] = af
            to = h.get("timeout", SCRIPT_TIMEOUT)
            handler["timeout"] = _num(to, float, "%s.handler.timeout" % where)
        out.append({"name": name, "description": desc, "parameters": params, "handler": handler})
    return out


def _load_icl_file(path, where):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        raise ConfigError("%s: ICL file not found: %s" % (where, path))
    except OSError as e:
        raise ConfigError("%s: cannot read ICL file %s: %s" % (where, path, e))
    out = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise ConfigError("%s: invalid JSON in %s line %d: %s" % (where, path, lineno, e))
        out.append((obj, "%s line %d" % (path, lineno)))
    return out


def build_icl_cfg(icl, cfg, args):
    """Returns None or {"setups": [(name, [messages...])], "strategy": str}."""
    if icl is None:
        return None
    if not isinstance(icl, dict):
        raise ConfigError("icl must be a mapping")
    setups = icl.get("setups")
    if not isinstance(setups, list) or not setups:
        raise ConfigError("icl.setups must be a non-empty list")
    strategy = getattr(args, "icl_strategy", None) or icl.get("strategy", "fixed")
    if strategy not in ICL_STRATEGIES:
        raise ConfigError("icl.strategy must be one of %s, got %r" % (", ".join(ICL_STRATEGIES), strategy))
    k = getattr(args, "icl_k", None)
    if k is None:
        k = icl.get("k")
    if k is not None:
        k = _num(k, int, "icl.k")
        if k < 1:
            raise ConfigError("icl.k must be >= 1")
    base_dir = os.path.dirname(os.path.abspath(args.config))
    out = []
    seen = set()
    for i, st in enumerate(setups):
        where = "icl.setups[%d]" % i
        if not isinstance(st, dict):
            raise ConfigError("%s must be a mapping" % where)
        name = st.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError("%s.name is required and must be a non-empty string" % where)
        if name in seen:
            raise ConfigError("duplicate ICL setup name %r" % name)
        seen.add(name)
        has_ex = st.get("examples") is not None
        has_file = st.get("file") is not None
        if has_ex == has_file:
            raise ConfigError("%s must have exactly one of 'examples' or 'file'" % where)
        if has_ex:
            exs = st["examples"]
            if not isinstance(exs, list):
                raise ConfigError("%s.examples must be a list" % where)
            items = [(e, "%s.examples[%d]" % (where, j)) for j, e in enumerate(exs)]
        else:
            fp = st["file"]
            if not isinstance(fp, str) or not fp:
                raise ConfigError("%s.file must be a non-empty string" % where)
            if not os.path.isabs(fp):
                fp = os.path.join(base_dir, fp)
            items = _load_icl_file(fp, where)
        examples = []
        for ex, ewhere in items:
            if not isinstance(ex, dict):
                raise ConfigError("%s must be an object" % ewhere)
            if not isinstance(ex.get("input"), dict):
                raise ConfigError("%s: 'input' is required and must be an object" % ewhere)
            if not isinstance(ex.get("output"), str):
                raise ConfigError("%s: 'output' is required and must be a string" % ewhere)
            examples.append((ex["input"], ex["output"], ewhere))
        if k is not None:
            examples = examples[:k]
        rendered = []
        for inp, outp, ewhere in examples:
            def sub(m, inp=inp, ewhere=ewhere):
                key = m.group(1)
                if key not in inp:
                    raise ConfigError("%s: missing field '%s' referenced in prompt.user" % (ewhere, key))
                return _stringify(inp[key])

            rendered.append({"role": "user", "content": PLACEHOLDER.sub(sub, cfg["user"])})
            rendered.append({"role": "assistant", "content": outp})
        out.append((name, rendered))
    return {"setups": out, "strategy": strategy}


def build_eval_cfg(evaluation, cfg, args):
    etype = evaluation.get("type")
    if etype not in EVAL_TYPES:
        raise ConfigError("evaluation.type must be one of %s, got %r" % (", ".join(EVAL_TYPES), etype))
    ev = {"type": etype, "answer_field": None}
    if etype == "script":
        tmpl = evaluation.get("command_template")
        if not isinstance(tmpl, str) or not tmpl.strip():
            raise ConfigError("evaluation.command_template is required for type 'script'")
        ev["command_template"] = tmpl
        code = evaluation.get("success_exit_code", 0)
        ev["success_exit_code"] = _num(code, int, "evaluation.success_exit_code")
        return ev

    if etype == "exact_match":
        default_extract = "last_number"
    elif etype == "llm_judge":
        default_extract = "first_number"
    else:
        default_extract = "full"
    extract_m = evaluation.get("extract", default_extract) or default_extract
    if extract_m not in EXTRACTS:
        raise ConfigError("evaluation.extract must be one of %s, got %r" % (", ".join(EXTRACTS), extract_m))
    ev["extract"] = extract_m

    if etype in ("exact_match", "contains"):
        af = evaluation.get("answer_field")
        if not isinstance(af, str) or not af:
            raise ConfigError("evaluation.answer_field is required for type %r" % etype)
        ev["answer_field"] = af
    elif etype == "regex":
        pat = evaluation.get("pattern")
        if not isinstance(pat, str) or not pat:
            raise ConfigError("evaluation.pattern is required for type 'regex'")
        try:
            ev["regex"] = re.compile(pat)
        except re.error as e:
            raise ConfigError("evaluation.pattern is not a valid regex: %s" % e)
    else:  # llm_judge
        jp = evaluation.get("judge_prompt")
        if not isinstance(jp, dict):
            raise ConfigError("evaluation.judge_prompt is required for type 'llm_judge'")
        ev["system"], ev["user"] = _prompt_pair(jp, "evaluation.judge_prompt")
        if evaluation.get("threshold") is None:
            raise ConfigError("evaluation.threshold is required for type 'llm_judge'")
        ev["threshold"] = _num(evaluation["threshold"], float, "evaluation.threshold")
        model = getattr(args, "eval_model", None) or evaluation.get("model") or cfg["model"]
        if not isinstance(model, str) or not model:
            raise ConfigError("evaluation.model must be a non-empty string")
        ev["model"] = model
    return ev


def load_tasks(args):
    """Returns (multi, [(name, cfg), ...]) for the selected tasks."""
    raw = read_yaml(args.config)
    if not isinstance(raw, dict):
        raise ConfigError("config must be a mapping with a 'task' or 'tasks' key")
    selected = args.task or []

    if "task" in raw:
        task = raw["task"]
        if not isinstance(task, dict):
            raise ConfigError("config must contain a 'task' mapping")
        cfg = build_task_cfg(task, args)
        name = cfg["name"] if isinstance(cfg["name"], str) and cfg["name"] else "task"
        for s in selected:
            if s != name:
                raise ConfigError("unknown task %r (config defines only %r)" % (s, name))
        return False, [(name, cfg)]

    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise ConfigError("config must contain a 'task' mapping or a non-empty 'tasks' mapping")
    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError("defaults must be a mapping")
    for s in selected:
        if s not in tasks:
            raise ConfigError("unknown task %r; available: %s" % (s, ", ".join(map(str, tasks))))
    names = [n for n in tasks if not selected or n in selected]
    out = []
    for name in names:
        t = tasks[name]
        if t is None:
            t = {}
        if not isinstance(t, dict):
            raise ConfigError("tasks.%s must be a mapping" % name)
        merged = _merge(defaults, t)
        merged.setdefault("name", name)
        try:
            cfg = build_task_cfg(merged, args)
        except ConfigError as e:
            raise ConfigError("task '%s': %s" % (name, e))
        cfg["name"] = str(name)
        out.append((str(name), cfg))
    return True, out


# ---------------------------------------------------------------- input


def load_rows(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        raise ConfigError("input file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    rows = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            raise ConfigError("invalid JSON on input line %d (row %d): %s" % (lineno, len(rows), e))
        if not isinstance(row, dict):
            raise ConfigError("input line %d (row %d) is not a JSON object" % (lineno, len(rows)))
        rows.append(row)
    return rows


def _stringify(v):
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def render(template, row, idx, where):
    def sub(m):
        key = m.group(1)
        if key not in row:
            raise ConfigError("row %d: missing field '%s' referenced in %s" % (idx, key, where))
        return _stringify(row[key])

    return PLACEHOLDER.sub(sub, template)


def render_lenient(template, values):
    """Substitute known placeholders; leave unknown ones untouched."""

    def sub(m):
        key = m.group(1)
        if key in values:
            return _stringify(values[key])
        return m.group(0)

    return PLACEHOLDER.sub(sub, template)


def check_fields(template, row, idx, where):
    for key in PLACEHOLDER.findall(template):
        if key != RESPONSE_KEY and key not in row:
            raise ConfigError("row %d: missing field '%s' referenced in %s" % (idx, key, where))


def make_messages(system, user, row, idx, where):
    msgs = []
    if system is not None:
        msgs.append({"role": "system", "content": render(system, row, idx, where + ".system")})
    msgs.append({"role": "user", "content": render(user, row, idx, where + ".user")})
    return msgs


def build_messages(cfg, rows):
    all_msgs = []
    ev = cfg["evaluation"]
    for idx, row in enumerate(rows):
        all_msgs.append(make_messages(cfg["system"], cfg["user"], row, idx, "prompt"))
        if ev and ev.get("answer_field") and ev["answer_field"] not in row:
            raise ConfigError("row %d: missing answer field '%s'" % (idx, ev["answer_field"]))
        if ev and ev["type"] == "llm_judge":
            if ev["system"] is not None:
                check_fields(ev["system"], row, idx, "evaluation.judge_prompt.system")
            check_fields(ev["user"], row, idx, "evaluation.judge_prompt.user")
    return all_msgs


# ---------------------------------------------------------------- evaluation


def extract(text, method):
    if method == "last_number":
        nums = NUMBER.findall(text)
        return nums[-1].replace(",", "") if nums else None
    if method == "first_number":
        m = FIRST_NUMBER.search(text)
        return m.group(0) if m else None
    if method == "last_line":
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        return lines[-1] if lines else None
    if method == "letter":
        for pat in LETTER_PATTERNS:
            m = pat.search(text)
            if m:
                return m.group(1)
        return None
    return text


def _norm(s):
    return s.strip()


def _to_number(s):
    v = float(s)
    if v.is_integer() and "." not in s:
        return int(v)
    return v


def run_script(command, success_code):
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
        return False
    try:
        proc.communicate(timeout=SCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return False
    return proc.returncode == success_code


def evaluate(ev, text, row, client=None, idx=0):
    """Returns (passed, extracted_answer, extra) where extra is a dict of
    additional result fields and an optional judge meta."""
    if ev is None:
        return None, None, {}
    etype = ev["type"]
    if etype == "script":
        values = dict(row)
        values[RESPONSE_KEY] = text
        cmd = render_lenient(ev["command_template"], values)
        cmd = render_lenient(cmd, {RESPONSE_KEY: text})
        return run_script(cmd, ev["success_exit_code"]), None, {}
    if etype == "llm_judge":
        values = dict(row)
        values[RESPONSE_KEY] = text
        msgs = make_messages(ev["system"], ev["user"], values, idx, "evaluation.judge_prompt")
        jtext, jmeta = client.complete(msgs, model=ev["model"], temperature=0.0)
        score = None
        extracted = None
        if jtext is not None:
            extracted = extract(jtext, ev["extract"])
            if extracted is not None and ev["extract"] in NUMERIC_EXTRACTS:
                try:
                    score = _to_number(extracted)
                except ValueError:
                    score = None
            elif extracted is not None:
                m = FIRST_NUMBER.search(extracted)
                score = _to_number(m.group(0)) if m else None
        passed = score is not None and score >= ev["threshold"]
        return passed, extracted, {"judge_score": score, "judge_meta": jmeta}

    extracted = extract(text, ev["extract"])
    if etype == "exact_match":
        expected = _stringify(row[ev["answer_field"]])
        if extracted is None:
            return False, None, {}
        if _norm(extracted) == _norm(expected):
            return True, extracted, {}
        if ev["extract"] in NUMERIC_EXTRACTS:
            try:
                return float(extracted) == float(expected.replace(",", "").strip()), extracted, {}
            except ValueError:
                pass
        return False, extracted, {}
    if etype == "contains":
        expected = _stringify(row[ev["answer_field"]])
        if extracted is None:
            return False, None, {}
        return expected in extracted, extracted, {}
    # regex
    if extracted is None:
        return False, None, {}
    m = ev["regex"].search(extracted)
    return (True, m.group(0), {}) if m else (False, extracted, {})


# ---------------------------------------------------------------- templates & tools


def _content(m):
    c = m.get("content")
    return "" if c is None else str(c)


def render_template(name, messages):
    """Render a chat conversation into a completions prompt string."""
    if name == "chatml":
        parts = []
        for m in messages:
            parts.append("<|im_start|>%s\n%s<|im_end|>\n" % (m["role"], _content(m)))
        parts.append("<|im_start|>assistant\n")
        return "".join(parts)
    if name == "llama3":
        roles = {"tool": "ipython"}
        parts = ["<|begin_of_text|>"]
        for m in messages:
            parts.append("<|start_header_id|>%s<|end_header_id|>\n\n%s<|eot_id|>"
                         % (roles.get(m["role"], m["role"]), _content(m)))
        parts.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(parts)
    if name == "zephyr":
        parts = []
        for m in messages:
            parts.append("<|%s|>\n%s</s>\n" % (m["role"], _content(m)))
        parts.append("<|assistant|>\n")
        return "".join(parts)
    # mistral
    system = None
    parts = []
    for m in messages:
        role = m["role"]
        if role == "system":
            system = _content(m) if system is None else system + "\n\n" + _content(m)
        elif role == "user":
            text = _content(m)
            if system is not None:
                text = system + "\n\n" + text
                system = None
            parts.append("[INST] %s [/INST]" % text)
        elif role == "assistant":
            parts.append(" %s</s>" % _content(m))
        else:  # tool
            parts.append("[TOOL_RESULTS] %s [/TOOL_RESULTS]" % _content(m))
    if system is not None:
        parts.insert(0, "[INST] %s [/INST]" % system)
    return "".join(parts)


def tool_specs(tools):
    return [{"type": "function",
             "function": {"name": t["name"], "description": t["description"],
                          "parameters": t["parameters"]}} for t in tools]


def tools_prompt(tools):
    lines = ["You have access to the following tools:", "<tools>"]
    for spec in tool_specs(tools):
        lines.append(json.dumps(spec["function"], ensure_ascii=False))
    lines.append("</tools>")
    lines.append("To call a tool, reply with one or more blocks of the form:")
    lines.append('<tool_call>\n{"name": "<tool name>", "arguments": {<JSON arguments>}}\n</tool_call>')
    lines.append("Tool results will be returned to you. When you have the final answer, "
                 "reply with plain text and no tool calls.")
    return "\n".join(lines)


def _with_tools_prompt(messages, tools):
    text = tools_prompt(tools)
    if messages and messages[0]["role"] == "system":
        first = dict(messages[0])
        first["content"] = _content(first) + "\n\n" + text
        return [first] + list(messages[1:])
    return [{"role": "system", "content": text}] + list(messages)


def parse_text_tool_calls(text, iteration):
    calls = []
    for i, block in enumerate(TOOL_CALL_BLOCK.findall(text or "")):
        cid = "call_%d_%d" % (iteration, i + 1)
        try:
            obj = json.loads(block)
        except ValueError:
            calls.append({"id": cid, "name": None, "arguments": block})
            continue
        if not isinstance(obj, dict):
            calls.append({"id": cid, "name": None, "arguments": block})
            continue
        calls.append({"id": cid, "name": obj.get("name"), "arguments": obj.get("arguments", {})})
    return calls


def run_tool_script(handler, value):
    argv = handler["argv"] + [value]
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        return "ERROR: %s" % e
    try:
        out, err = proc.communicate(timeout=handler["timeout"])
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return "ERROR: timeout after %gs" % handler["timeout"]
    out = out.decode("utf-8", "replace")
    if proc.returncode != 0:
        err = err.decode("utf-8", "replace").strip()
        return "ERROR: %s" % (err or "exit code %d" % proc.returncode)
    return out


def execute_tool(tools, name, args):
    tool = next((t for t in tools if t["name"] == name), None)
    if tool is None:
        return "ERROR: unknown tool %r" % name
    if not isinstance(args, dict):
        return "ERROR: invalid tool arguments"
    h = tool["handler"]
    if h["type"] == "echo":
        return json.dumps(args, ensure_ascii=False)
    if h["type"] == "static_map":
        key = h["key"]
        if key is None or key not in args:
            return _stringify(h["default"])
        v = args[key]
        v = v if isinstance(v, str) else _stringify(v)
        if v in h["mapping"]:
            return _stringify(h["mapping"][v])
        return _stringify(h["default"])
    # script
    if h["arg_field"] not in args:
        return "ERROR: missing argument %r" % h["arg_field"]
    return run_tool_script(h, _stringify(args[h["arg_field"]]))


# ---------------------------------------------------------------- client


class Pacer:
    """Spaces request starts evenly at the configured requests-per-minute."""

    def __init__(self, rpm):
        self.interval = 60.0 / rpm
        self.lock = threading.Lock()
        self.next_at = None

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if self.next_at is None or self.next_at < now:
                self.next_at = now
            slot = self.next_at
            self.next_at = slot + self.interval
        delay = slot - time.monotonic()
        if delay > 0:
            time.sleep(delay)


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
    def __init__(self, cfg, stats_list, pacer):
        self.cfg = cfg
        self.completions = cfg.get("api_type") == "completions"
        self.template = cfg.get("chat_template") or "chatml"
        if self.completions:
            self.url = cfg["api_url"] + "/v1/completions"
        else:
            self.url = cfg["api_url"] + "/v1/chat/completions"
        self.pacer = pacer
        self.stats_list = stats_list

    def _post(self, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=data, method="POST", headers={"Content-Type": "application/json"}
        )
        with _OPENER.open(req, timeout=600) as resp:
            return resp.status, resp.read()

    def complete(self, messages, model=None, temperature=None):
        """One logical API call with retries. Returns (text_or_None, meta)."""
        text, _calls, meta = self.call(messages, model=model, temperature=temperature)
        return text, meta

    def call(self, messages, model=None, temperature=None, tools=None, iteration=1):
        """Like complete(), but also returns tool calls: (text, tool_calls, meta).

        tool_calls is a list of {"id", "name", "arguments", "raw"} where
        "arguments" is the unparsed value from the model and "raw" is the
        original chat tool-call object (chat mode only)."""
        cfg = self.cfg
        model = model or cfg["model"]
        payload = {"model": model}
        if self.completions:
            msgs = _with_tools_prompt(messages, tools) if tools else messages
            payload["prompt"] = render_template(self.template, msgs)
        else:
            payload["messages"] = messages
            if tools:
                payload["tools"] = tool_specs(tools)
        payload["temperature"] = cfg["temperature"] if temperature is None else temperature
        payload["max_tokens"] = cfg["max_tokens"]
        error = None
        latency_ms = 0
        for attempt in range(MAX_TRIES):
            self.pacer.wait()
            start = time.monotonic()
            retryable = False
            try:
                status, body = self._post(payload)
                end = time.monotonic()
            except urllib.error.HTTPError as e:
                end = time.monotonic()
                try:
                    e.read()
                except Exception:
                    pass
                status, body = e.code, None
                error = "HTTP %d" % e.code
                retryable = e.code >= 500
            except Exception as e:  # connection errors, timeouts
                end = time.monotonic()
                status, body = None, None
                error = "request error: %s" % e
                retryable = True
            for st in self.stats_list:
                st.record(start, end)
            latency_ms = int(round((end - start) * 1000))
            if body is not None and status is not None and 200 <= status < 300:
                try:
                    obj = json.loads(body)
                    choice = obj["choices"][0]
                    calls = []
                    if self.completions:
                        text = choice["text"]
                        if text is None:
                            text = ""
                        if tools:
                            calls = parse_text_tool_calls(text, iteration)
                    else:
                        msg = choice["message"]
                        text = msg.get("content")
                        if text is None:
                            text = ""
                        for tc in msg.get("tool_calls") or []:
                            fn = tc.get("function") or {}
                            calls.append({"id": tc.get("id"), "name": fn.get("name"),
                                          "arguments": fn.get("arguments"), "raw": tc})
                    if not isinstance(text, str):
                        raise TypeError("response text is not a string")
                    usage = obj.get("usage") or {}
                    pt = int(usage.get("prompt_tokens") or 0)
                    ct = int(usage.get("completion_tokens") or 0)
                    tt = int(usage.get("total_tokens") or (pt + ct))
                    for st in self.stats_list:
                        st.tokens(pt, ct)
                    return text, calls, {
                        "model": model,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "total_tokens": tt,
                        "latency_ms": latency_ms,
                        "finish_reason": choice.get("finish_reason"),
                    }
                except (ValueError, KeyError, IndexError, TypeError) as e:
                    error = "malformed API response: %s" % e
                    retryable = False
            if not retryable:
                break
        return None, [], {
            "model": model,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": latency_ms,
            "finish_reason": None,
            "error": error,
        }


# ---------------------------------------------------------------- processing


def _parse_args(raw):
    if isinstance(raw, dict):
        return raw, True
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, True
    if isinstance(raw, str):
        try:
            v = json.loads(raw)
        except ValueError:
            return raw, False
        return v, isinstance(v, dict)
    return raw, False


def agentic_loop(cfg, client, messages):
    """Run one tool-calling loop. Returns (text_or_None, iterations, tool_calls, meta)."""
    tools = cfg["tools"]
    conv = list(messages)
    records = []
    details = []
    start = time.monotonic()
    text = None
    finish = "max_iterations"
    error = None
    iterations = 0
    while iterations < cfg["max_iterations"]:
        iterations += 1
        out, calls, m = client.call(conv, tools=tools or None, iteration=iterations)
        d = {k: m.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                                   "latency_ms", "finish_reason")}
        if "error" in m:
            d["error"] = m["error"]
        details.append(d)
        if out is None:
            finish = None
            error = m.get("error")
            break
        if not calls:
            text = out
            finish = "stop"
            break
        results = []
        for c in calls:
            args, ok = _parse_args(c["arguments"])
            if c["name"] is None:
                res = "ERROR: malformed tool call"
            elif not ok:
                res = "ERROR: tool arguments are not a valid JSON object"
            else:
                res = execute_tool(tools, c["name"], args)
            records.append({"iteration": iterations, "tool": c["name"], "args": args, "result": res})
            results.append((c, res))
        if client.completions:
            conv.append({"role": "assistant", "content": out})
            for c, res in results:
                conv.append({"role": "tool", "content": res})
        else:
            conv.append({"role": "assistant", "content": out or None,
                         "tool_calls": [c["raw"] for c in calls]})
            for c, res in results:
                conv.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": res})
    meta = {
        "model": cfg["model"],
        "total_prompt_tokens": sum(d["prompt_tokens"] or 0 for d in details),
        "total_completion_tokens": sum(d["completion_tokens"] or 0 for d in details),
        "total_tokens": sum(d["total_tokens"] or 0 for d in details),
        "latency_ms": int(round((time.monotonic() - start) * 1000)),
        "finish_reason": finish,
        "iterations_detail": details,
    }
    if error is not None:
        meta["error"] = error
    return text, iterations, records, meta


def _attempt(cfg, client, row, idx, messages):
    """One generation + evaluation. Returns (text, passed, extracted, extra, meta)."""
    if cfg["scheme"] == "agentic":
        text, iters, records, meta = agentic_loop(cfg, client, messages)
        agent = {"iterations": iters, "tool_calls": records}
    else:
        text, meta = client.complete(messages)
        agent = None
    text, passed, extracted, extra, meta = _evaluate_attempt(cfg, client, row, idx, text, meta)
    if agent is not None:
        extra = dict(extra)
        extra["agent"] = agent
    return text, passed, extracted, extra, meta


def _evaluate_attempt(cfg, client, row, idx, text, meta):
    if text is None:
        return None, False, None, {}, meta
    passed, extracted, extra = evaluate(cfg["evaluation"], text, row, client, idx)
    extra = dict(extra)
    jmeta = extra.pop("judge_meta", None)
    if jmeta is not None:
        meta = dict(meta)
        meta["judge_meta"] = jmeta
    return text, passed, extracted, extra, meta


def _result(passed, extracted, attempts, extra, ev):
    res = {"passed": passed, "extracted_answer": extracted, "attempts": attempts}
    if ev is not None and ev["type"] == "llm_judge":
        res["judge_score"] = extra.get("judge_score")
    agent = extra.get("agent")
    if agent is not None:
        res["iterations"] = agent["iterations"]
        res["tool_calls"] = agent["tool_calls"]
    return res


def _with_icl(messages, icl_msgs):
    """Insert ICL turns between the system message and the final user message."""
    if not icl_msgs:
        return messages
    return messages[:-1] + icl_msgs + messages[-1:]


class SetupPicker:
    def __init__(self, cfg):
        icl = cfg["icl"]
        self.setups = icl["setups"] if icl else [(None, [])]
        self.strategy = icl["strategy"] if icl else "fixed"
        self.pos = 0
        self.rng = random.Random()

    def next(self):
        if self.strategy == "random":
            return self.rng.choice(self.setups)
        if self.strategy == "round_robin":
            s = self.setups[self.pos % len(self.setups)]
            self.pos += 1
            return s
        return self.setups[0]


def process_row_multi(cfg, client, row, idx, messages):
    """List-format processing: ICL setups and/or multiple solutions."""
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    scheme = cfg["scheme"]
    ns = cfg["num_solutions"]
    picker = SetupPicker(cfg)

    if scheme == "greedy" and ns > 1:
        plan = list(picker.setups[:ns])
        gate = False
    elif scheme == "rejection":
        plan = None
        gate = True
    else:
        plan = [picker.next() for _ in range(ns)] if scheme in ("sample", "agentic") else [picker.next()]
        gate = False

    outputs = []
    metas = []
    passed = failed = 0
    i = 0
    while True:
        if plan is not None:
            if i >= len(plan):
                break
            name, icl_msgs = plan[i]
        else:
            if passed >= ns or i >= cfg["max_attempts"]:
                break
            name, icl_msgs = picker.next()
        i += 1
        text, ok, _extracted, extra, meta = _attempt(cfg, client, row, idx, _with_icl(messages, icl_msgs))
        meta = dict(meta)
        meta["icl_setup"] = name
        agent = extra.get("agent")
        if agent is not None:
            meta["iterations"] = agent["iterations"]
            meta["tool_calls"] = agent["tool_calls"]
        if text is None:
            meta["evaluation_passed"] = None if ev is None else False
            metas.append(meta)
            failed += 1
            continue
        meta["evaluation_passed"] = ok if ev is not None else None
        metas.append(meta)
        if gate:
            if ok:
                outputs.append({of: text, "icl_setup": name})
                passed += 1
            else:
                failed += 1
        else:
            outputs.append({of: text, "icl_setup": name})
            if ev is None or ok:
                passed += 1
            else:
                failed += 1
    return {
        "input": row,
        "output": outputs,
        "result": {"passed": passed, "failed": failed, "attempts": len(metas)},
        "meta": metas,
    }


def process_row(cfg, client, row, idx, messages):
    if cfg["list_format"]:
        return process_row_multi(cfg, client, row, idx, messages)
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    if cfg["scheme"] == "rejection":
        metas = []
        last_extra = {}
        for _ in range(cfg["n"]):
            text, passed, extracted, extra, meta = _attempt(cfg, client, row, idx, messages)
            metas.append(meta)
            if text is None:
                continue
            last_extra = extra
            if passed:
                return {
                    "input": row,
                    "output": {of: text},
                    "result": _result(True, extracted, len(metas), extra, ev),
                    "meta": metas[0] if len(metas) == 1 else metas,
                }
        return {
            "input": row,
            "output": None,
            "result": _result(False, None, len(metas), last_extra, ev),
            "meta": metas[0] if len(metas) == 1 else metas,
        }

    text, passed, extracted, extra, meta = _attempt(cfg, client, row, idx, messages)
    if text is None:
        return {
            "input": row,
            "output": None,
            "result": _result(False, None, 1, extra, ev),
            "meta": meta,
        }
    return {
        "input": row,
        "output": {of: text},
        "result": _result(passed, extracted, 1, extra, ev),
        "meta": meta,
    }


def resolve_inputs(args, multi, tasks):
    """Returns {task_name: path} for the selected tasks."""
    inputs = args.input or []
    if not multi:
        name = tasks[0][0]
        if inputs and args.input_dir:
            raise ConfigError("--input and --input-dir cannot be combined")
        if args.input_dir:
            return {name: os.path.join(args.input_dir, "%s.jsonl" % name)}
        if len(inputs) != 1:
            raise ConfigError("exactly one --input is required for a single-task config")
        val = inputs[0]
        if not os.path.exists(val) and "=" in val:
            k, v = val.split("=", 1)
            if k == name:
                val = v
        return {name: val}

    if inputs and args.input_dir:
        raise ConfigError("--input <task=path> and --input-dir cannot be combined")
    names = [n for n, _ in tasks]
    if args.input_dir:
        if not os.path.isdir(args.input_dir):
            raise ConfigError("input directory not found: %s" % args.input_dir)
        paths = {}
        for n in names:
            p = os.path.join(args.input_dir, "%s.jsonl" % n)
            if not os.path.isfile(p):
                raise ConfigError("input file for task '%s' not found: %s" % (n, p))
            paths[n] = p
        return paths
    if not inputs:
        raise ConfigError("multi-task configs require --input <task=path> or --input-dir")
    mapping = {}
    for val in inputs:
        if "=" not in val:
            raise ConfigError("multi-task configs require --input in the form <task>=<path>, got %r" % val)
        k, v = val.split("=", 1)
        if not k or not v:
            raise ConfigError("invalid --input mapping %r" % val)
        mapping[k] = v
    paths = {}
    for n in names:
        if n not in mapping:
            raise ConfigError("no --input given for task '%s'" % n)
        paths[n] = mapping[n]
    return paths


def _count(results):
    passed = failed = 0
    for r in results:
        p = r["result"]["passed"]
        if isinstance(r["output"], list):
            # list format: a row counts as passed if it produced a passing solution
            if p > 0:
                passed += 1
            else:
                failed += 1
            continue
        if r["output"] is None or p is False:
            failed += 1
        elif p is True or p is None:
            passed += 1
    return passed, failed


def run(args):
    multi, tasks = load_tasks(args)
    paths = resolve_inputs(args, multi, tasks)

    prepared = []
    for name, cfg in tasks:
        try:
            rows = load_rows(paths[name])
            messages = build_messages(cfg, rows)
        except ConfigError as e:
            raise ConfigError(("task '%s': %s" % (name, e)) if multi else str(e))
        prepared.append((name, cfg, rows, messages))

    if multi:
        out_dir = args.output
        if os.path.exists(out_dir) and not os.path.isdir(out_dir):
            raise ConfigError("--output must be a directory for multi-task configs: %s" % out_dir)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            raise ConfigError("cannot create output directory %s: %s" % (out_dir, e))
        out_paths = {name: os.path.join(out_dir, "%s.jsonl" % name) for name, _ in tasks}
    else:
        out_paths = {tasks[0][0]: args.output}
    out_files = {}
    try:
        for name, p in out_paths.items():
            out_files[name] = open(p, "w", encoding="utf-8")
    except OSError as e:
        for f in out_files.values():
            f.close()
        raise ConfigError("cannot open output file %s: %s" % (p, e))

    total_stats = Stats()
    task_stats = {}
    pacers = {}
    jobs = []
    for name, cfg, rows, messages in prepared:
        task_stats[name] = Stats()
        key = (cfg["api_url"], cfg["rpm"])
        pacer = pacers.get(key) or pacers.setdefault(key, Pacer(cfg["rpm"]))
        client = Client(cfg, [total_stats, task_stats[name]], pacer)
        for idx, (row, msgs) in enumerate(zip(rows, messages)):
            jobs.append((name, idx, cfg, client, row, msgs))

    results = {name: [None] * len(rows) for name, _, rows, _ in prepared}
    if jobs:
        workers = max(1, min(len(jobs), 256))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                (name, idx, pool.submit(process_row, cfg, client, row, idx, msgs))
                for name, idx, cfg, client, row, msgs in jobs
            ]
            for name, idx, fut in futures:
                results[name][idx] = fut.result()

    for name, f in out_files.items():
        with f:
            for r in results[name]:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    total = passed = failed = 0
    per_task = {}
    for name, _, rows, _ in prepared:
        p, fl = _count(results[name])
        total += len(rows)
        passed += p
        failed += fl
        sols = 0
        for r in results[name]:
            o = r["output"]
            if isinstance(o, list):
                sols += len(o)
            elif o is not None:
                sols += 1
        per_task[name] = {
            "total": len(rows),
            "passed": p,
            "failed": fl,
            "total_solutions": sols,
            "avg_solutions_per_input": round(sols / len(rows), 4) if rows else 0.0,
            "total_api_calls": task_stats[name].api_calls,
        }

    stats = total_stats
    if stats.first_start is not None and stats.last_end is not None:
        elapsed_raw = stats.last_end - stats.first_start
    else:
        elapsed_raw = 0.0
    throughput = stats.api_calls / elapsed_raw * 60 if elapsed_raw > 0 else 0.0
    summary = {
        "total": total,
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": stats.prompt_tokens,
        "total_completion_tokens": stats.completion_tokens,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed_raw, 1),
        "throughput_rpm": round(throughput, 1),
        "tasks": per_task,
    }
    print(json.dumps(summary))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rejector")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("run", help="run one or more tasks")
    p.add_argument("--config", required=True)
    p.add_argument("--input", action="append",
                   help="input JSONL path (single-task) or <task>=<path> (multi-task); repeatable")
    p.add_argument("--input-dir", dest="input_dir",
                   help="directory containing <task_name>.jsonl files")
    p.add_argument("--output", required=True)
    p.add_argument("--task", action="append", help="run only the named task; repeatable")
    p.add_argument("--api-url", dest="api_url")
    p.add_argument("--model")
    p.add_argument("--eval-model", dest="eval_model")
    p.add_argument("--rpm", type=int)
    p.add_argument("--max-tokens", dest="max_tokens", type=int)
    p.add_argument("--scheme", choices=SCHEMES)
    p.add_argument("--temperature", type=float)
    p.add_argument("--n", type=int)
    p.add_argument("--num-solutions", dest="num_solutions", type=int)
    p.add_argument("--icl-strategy", dest="icl_strategy", choices=ICL_STRATEGIES)
    p.add_argument("--icl-k", dest="icl_k", type=int)
    p.add_argument("--api-type", dest="api_type", choices=API_TYPES)
    p.add_argument("--chat-template", dest="chat_template", choices=CHAT_TEMPLATES)
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 1 if e.code else 0
    if args.command != "run":
        parser.print_usage(sys.stderr)
        return 1
    try:
        return run(args)
    except ConfigError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
