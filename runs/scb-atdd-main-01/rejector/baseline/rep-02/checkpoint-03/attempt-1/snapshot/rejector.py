#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import json
import math
import os
import random
import re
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

SCHEMES = ("greedy", "sample", "rejection")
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
        "rpm": task.get("rpm", 60),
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
    }

    # CLI overrides
    for key in ("api_url", "model", "rpm", "max_tokens", "scheme", "temperature", "n",
                "num_solutions"):
        val = getattr(args, key, None)
        if val is not None:
            cfg[key] = val

    # Validation
    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise UserError("%s.api_url is required and must be a non-empty string" % where)
    cfg["api_url"] = cfg["api_url"].strip().rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise UserError("%s.model is required and must be a non-empty string" % where)
    if not _is_int(cfg["rpm"]) or cfg["rpm"] <= 0:
        raise UserError("%s.rpm must be a positive integer (got %r)" % (where, cfg["rpm"]))
    if not isinstance(cfg["user"], str):
        raise UserError("%s.prompt.user is required and must be a string" % where)
    if cfg["system"] is not None and not isinstance(cfg["system"], str):
        raise UserError("%s.prompt.system must be a string" % where)
    if not isinstance(cfg["output_field"], str) or not cfg["output_field"]:
        raise UserError("%s.output_field must be a non-empty string" % where)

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
        if scheme == "rejection":
            raise UserError("%s.evaluation is required for scheme 'rejection'" % where)
    else:
        cfg["evaluation"] = parse_evaluation(ev, cfg, args, where)
    return cfg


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


class TaskStats:
    """Per-task API call counter that also feeds the global Stats."""

    def __init__(self, parent):
        self.parent = parent
        self.lock = threading.Lock()
        self.api_calls = 0

    def start(self):
        with self.lock:
            self.api_calls += 1
        return self.parent.start()

    def end(self):
        return self.parent.end()


def call_api(cfg, messages, stats, model=None, temperature=None):
    """Perform one logical generation with retries.

    Returns dict with keys: ok, text, meta.
    """
    model = model or cfg["model"]
    if temperature is None:
        temperature = cfg["temperature"]
    url = cfg["api_url"] + "/v1/chat/completions"
    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": cfg["max_tokens"],
    }).encode("utf-8")
    last_meta = None
    for attempt in range(MAX_REQUEST_TRIES):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json"})
        t0 = stats.start()
        retryable = False
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                payload = resp.read()
            t1 = stats.end()
            data = json.loads(payload.decode("utf-8"))
            choice = (data.get("choices") or [{}])[0]
            text = (choice.get("message") or {}).get("content")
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
            return {"ok": True, "text": text, "meta": meta}
        except urllib.error.HTTPError as e:
            t1 = stats.end()
            try:
                e.read()
            except Exception:
                pass
            retryable = 500 <= e.code < 600
            err = "HTTP %d" % e.code
        except (urllib.error.URLError, OSError, ValueError) as e:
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
        if not retryable:
            break
        if attempt < MAX_REQUEST_TRIES - 1:
            time.sleep(min(0.25 * (2 ** attempt), 2.0))
    return {"ok": False, "text": None, "meta": last_meta}


def _attach(meta, extras):
    if "judge_meta" in extras and meta is not None:
        meta = dict(meta)
        meta["judge_meta"] = extras["judge_meta"]
    return meta


def process_row(cfg, row, messages, stats, idx=0):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    is_judge = ev is not None and ev["type"] == "llm_judge"
    ctx = {"cfg": cfg, "stats": stats}

    def make_result(passed, extracted, attempts, judge_score):
        r = {"passed": passed, "extracted_answer": extracted, "attempts": attempts}
        if is_judge:
            r["judge_score"] = judge_score
        return r

    if cfg["list_mode"]:
        return process_row_multi(cfg, row, messages, stats, idx)

    if cfg["scheme"] != "rejection":
        res = call_api(cfg, messages, stats)
        if not res["ok"]:
            return {
                "input": row, "output": None,
                "result": make_result(False, None, 1, None),
                "meta": res["meta"],
            }
        passed, extracted, extras = evaluate(ev, res["text"], row, ctx, idx)
        return {
            "input": row, "output": {of: res["text"]},
            "result": make_result(passed, extracted, 1, extras.get("judge_score")),
            "meta": _attach(res["meta"], extras),
        }

    metas = []
    output = None
    passed = False
    extracted = None
    judge_score = None
    for _ in range(cfg["n"]):
        res = call_api(cfg, messages, stats)
        if not res["ok"]:
            metas.append(res["meta"])
            # Request failed after all retries: the row is failed.
            break
        p, x, extras = evaluate(ev, res["text"], row, ctx, idx)
        metas.append(_attach(res["meta"], extras))
        if "judge_score" in extras:
            judge_score = extras["judge_score"]
        if p:
            output = {of: res["text"]}
            passed = True
            extracted = x
            break
    return {
        "input": row, "output": output,
        "result": make_result(passed, extracted, len(metas), judge_score),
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
    elif scheme == "sample":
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
        res = call_api(cfg, msgs, stats)
        if not res["ok"]:
            meta = dict(res["meta"] or {})
            meta["icl_setup"] = setup
            meta["evaluation_passed"] = False if ev is not None else None
            metas.append(meta)
            n_failed += 1
            continue
        p, _x, extras = evaluate(ev, res["text"], row, ctx, idx)
        meta = dict(_attach(res["meta"], extras))
        meta["icl_setup"] = setup
        meta["evaluation_passed"] = p
        metas.append(meta)
        item = {of: res["text"], "icl_setup": setup}
        if ev is None:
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

    # Open outputs
    out_files = {}
    if multi:
        out_dir = args.output
        if os.path.exists(out_dir) and not os.path.isdir(out_dir):
            raise UserError("--output must be a directory for multi-task configs: %s" % out_dir)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            raise UserError("cannot create output directory %s: %s" % (out_dir, e))
        for name, _, _, _ in prepared:
            p = os.path.join(out_dir, name + ".jsonl")
            try:
                out_files[name] = open(p, "w", encoding="utf-8")
            except OSError as e:
                raise UserError("cannot open output file %s: %s" % (p, e))
    else:
        if os.path.isdir(args.output):
            raise UserError("--output must be a file path for single-task configs: %s" % args.output)
        try:
            out_files[prepared[0][0]] = open(args.output, "w", encoding="utf-8")
        except OSError as e:
            raise UserError("cannot open output file %s: %s" % (args.output, e))

    stats = Stats()
    task_stats = {name: TaskStats(stats) for name, _, _, _ in prepared}
    # The server queues requests; keep roughly the per-minute budget in flight
    # so its capacity is never idle.
    workers = 0
    for _, cfg, rows, _ in prepared:
        workers += max(1, min(len(rows) or 1, cfg["rpm"], 256))
    workers = max(1, min(workers, 512))

    futures = {name: [None] * len(rows) for name, _, rows, _ in prepared}
    results = {name: [None] * len(rows) for name, _, rows, _ in prepared}
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            # Submit round-robin across tasks so they interleave.
            maxlen = max((len(p[2]) for p in prepared), default=0)
            for i in range(maxlen):
                for name, cfg, rows, msgs in prepared:
                    if i < len(rows):
                        futures[name][i] = pool.submit(process_row, cfg, rows[i], msgs[i],
                                                       task_stats[name], i)
            for name, _, rows, _ in prepared:
                f = out_files[name]
                for i, fut in enumerate(futures[name]):
                    results[name][i] = fut.result()
                    f.write(json.dumps(results[name][i], ensure_ascii=False) + "\n")
                f.flush()
    finally:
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
                pt += m.get("prompt_tokens") or 0
                ct += m.get("completion_tokens") or 0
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
    summary = {
        "total": len(all_results),
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
        "tasks": per_task,
    }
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
    run.add_argument("--output", required=True)
    run.add_argument("--task", action="append")
    run.add_argument("--api-url", dest="api_url")
    run.add_argument("--model")
    run.add_argument("--eval-model", dest="eval_model")
    run.add_argument("--rpm", type=int)
    run.add_argument("--max-tokens", dest="max_tokens", type=int)
    run.add_argument("--scheme", choices=SCHEMES)
    run.add_argument("--temperature", type=float)
    run.add_argument("--n", type=int)
    run.add_argument("--num-solutions", dest="num_solutions", type=int)
    run.add_argument("--icl-strategy", dest="icl_strategy", choices=ICL_STRATEGIES)
    run.add_argument("--icl-k", dest="icl_k", type=int)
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
