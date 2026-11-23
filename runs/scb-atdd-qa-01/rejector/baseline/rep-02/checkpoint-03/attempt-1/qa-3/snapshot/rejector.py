#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import json
import os
import random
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

SCHEMES = ("greedy", "sample", "rejection")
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


SECTION_KEYS = ("prompt", "generation", "evaluation", "icl")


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
    cfg["rpm"] = args.rpm if args.rpm is not None else task.get("rpm", 60)

    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise ConfigError("%s.api_url is required and must be a non-empty string" % prefix)
    cfg["api_url"] = cfg["api_url"].strip().rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise ConfigError("%s.model is required and must be a non-empty string" % prefix)
    if not _is_int(cfg["rpm"]) or cfg["rpm"] <= 0:
        raise ConfigError("%s.rpm must be a positive integer" % prefix)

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
    return cfg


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
        if scheme == "rejection":
            raise ConfigError("%s is required for the rejection scheme" % p)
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
    def __init__(self, api_url, model, temperature, max_tokens, stats_list):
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
        _dispatch_wait()
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }).encode("utf-8")
        last_latency = 0
        for attempt in range(MAX_HTTP_TRIES):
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
            except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
                retryable = True
            t1 = [s.end() for s in self.stats_list][0]
            last_latency = int(round((t1 - t0) * 1000))
            if data is not None:
                parsed = self._parse(data, last_latency)
                if parsed is not None:
                    return parsed
                retryable = False
            if not retryable:
                break
            if attempt < MAX_HTTP_TRIES - 1:
                time.sleep(min(0.25 * (2 ** attempt), 2.0))
        return None, self._meta(None, None, last_latency)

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

    def _parse(self, data, latency):
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if content is None:
                content = ""
            if not isinstance(content, str):
                return None
        except (KeyError, IndexError, TypeError):
            return None
        return content, self._meta(data.get("usage"), choice.get("finish_reason"), latency)


# --------------------------------------------------------------------------
# Row processing
# --------------------------------------------------------------------------

def process_row(cfg, client, judge_client, row, idx, messages):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
    is_judge = ev is not None and ev["type"] == "llm_judge"
    metas = []
    final_text = None
    passed = False if ev is not None else None
    extracted = None
    extra = {"judge_score": None} if is_judge else {}
    for _ in range(attempts):
        text, meta = client.complete(messages)
        metas.append(meta)
        if text is None:
            continue  # API failure for this attempt
        p, ext, x, jmeta = evaluate(ev, text, row, idx, judge_client)
        if jmeta is not None:
            meta["judge_meta"] = jmeta
        if x:
            extra = x
        if cfg["scheme"] != "rejection":
            final_text, passed, extracted = text, p, ext
            break
        if p:
            final_text, passed, extracted = text, True, ext
            break
    if cfg["scheme"] == "rejection" and final_text is None:
        passed, extracted = False, None
    n_att = len(metas)
    result = {"passed": passed, "extracted_answer": extracted, "attempts": n_att}
    result.update(extra)
    return {
        "input": row,
        "output": {of: final_text} if final_text is not None else None,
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
    elif scheme == "sample":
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
        text, meta = client.complete(msgs)
        meta["icl_setup"] = sname
        metas.append(meta)
        if text is None:
            meta["evaluation_passed"] = False if ev is not None else None
            n_fail += 1
            continue
        p, _ext, _x, jmeta = evaluate(ev, text, row, idx, judge_client)
        if jmeta is not None:
            meta["judge_meta"] = jmeta
        meta["evaluation_passed"] = p
        if ev is None:
            outputs.append({of: text, "icl_setup": sname})
            n_pass += 1
        elif scheme == "rejection":
            if p:
                outputs.append({of: text, "icl_setup": sname})
                n_pass += 1
                if n_pass >= ns:
                    break
            else:
                n_fail += 1
        else:
            outputs.append({of: text, "icl_setup": sname})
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
        tp += m.get("prompt_tokens", 0) or 0
        tc += m.get("completion_tokens", 0) or 0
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


def run(args):
    args._config_dir = os.path.dirname(os.path.abspath(args.config))
    is_multi, cfgs = load_configs(args.config, args)
    args._all_task_names = _all_task_names(args.config) if is_multi else []
    plan = resolve_io(is_multi, cfgs, args)

    tasks = []
    for cfg, in_path, out_path in plan:
        rows = load_input(in_path)
        msgs = build_messages(cfg, rows)
        tasks.append({"cfg": cfg, "rows": rows, "messages": msgs, "out": out_path})

    if is_multi:
        try:
            os.makedirs(args.output, exist_ok=True)
        except OSError as e:
            raise ConfigError("cannot create output directory %s: %s" % (args.output, e))

    # Open all output files before doing any work so errors surface early.
    for t in tasks:
        try:
            t["fh"] = open(t["out"], "w", encoding="utf-8")
        except OSError as e:
            for t2 in tasks:
                if "fh" in t2:
                    t2["fh"].close()
            raise ConfigError("cannot open output file %s: %s" % (t["out"], e))

    gstats = Stats()
    jobs = []
    total_rpm = 0
    for t in tasks:
        cfg = t["cfg"]
        t["stats"] = Stats()
        sl = [gstats, t["stats"]]
        t["client"] = Client(cfg["api_url"], cfg["model"], cfg["temperature"],
                             cfg["max_tokens"], sl)
        ev = cfg["evaluation"]
        if ev is not None and ev["type"] == "llm_judge":
            t["judge"] = Client(cfg["api_url"], ev["model"], 0.0, cfg["max_tokens"], sl)
        else:
            t["judge"] = None
        t["results"] = [None] * len(t["rows"])
        total_rpm += cfg["rpm"]
        for i in range(len(t["rows"])):
            jobs.append((t, i))

    events = [threading.Event() for _ in jobs]

    def job(k):
        t, i = jobs[k]
        cfg = t["cfg"]
        _tls.prev_event = events[k - 1] if k > 0 else None
        _tls.my_event = events[k]
        try:
            _job(t, i, cfg)
        finally:
            _tls.prev_event = None
            _tls.my_event = None
            events[k].set()

    def _job(t, i, cfg):
        try:
            fn = process_row_multi if cfg["list_format"] else process_row
            t["results"][i] = fn(cfg, t["client"], t["judge"], t["rows"][i], i,
                                          t["messages"][i])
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
            res = {"passed": False if cfg["evaluation"] else None,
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
    workers = max(1, min(len(jobs), 16))
    if workers == 1:
        for k in range(len(jobs)):
            job(k)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(job, range(len(jobs))))

    summary_tasks = {}
    g_total = g_passed = g_failed = g_tp = g_tc = g_sols = 0
    for t in tasks:
        with t["fh"] as fh:
            for r in t["results"]:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        passed = failed = tp = tc = sols = 0
        for r in t["results"]:
            a, b = _token_sums(r["meta"])
            tp += a
            tc += b
            if isinstance(r["output"], list):
                sols += len(r["output"])
                ok = r["result"]["passed"] > 0
            else:
                ok = not (r["output"] is None or r["result"]["passed"] is False)
                if r["output"] is not None:
                    sols += 1
            if ok:
                passed += 1
            else:
                failed += 1
        g_sols += sols
        g_total += len(t["rows"])
        g_passed += passed
        g_failed += failed
        g_tp += tp
        g_tc += tc
        key = t["cfg"]["name"] if t["cfg"]["name"] is not None else "task"
        summary_tasks[key] = {
            "total": len(t["rows"]),
            "passed": passed,
            "failed": failed,
            "total_prompt_tokens": tp,
            "total_completion_tokens": tc,
            "total_solutions": sols,
            "avg_solutions_per_input": _avg(sols, len(t["rows"])),
            "total_api_calls": t["stats"].api_calls,
        }

    if gstats.first_start is not None and gstats.last_end is not None:
        elapsed = max(0.0, gstats.last_end - gstats.first_start)
    else:
        elapsed = 0.0
    throughput = (gstats.api_calls / elapsed * 60) if elapsed > 0 else 0.0
    summary = {
        "total": g_total,
        "passed": g_passed,
        "failed": g_failed,
        "total_prompt_tokens": g_tp,
        "total_completion_tokens": g_tc,
        "total_solutions": g_sols,
        "avg_solutions_per_input": _avg(g_sols, g_total),
        "total_api_calls": gstats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    }
    if is_multi:
        summary["tasks"] = summary_tasks
    sys.stdout.write(json.dumps(summary) + "\n")
    sys.stdout.flush()
    return 0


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
