#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import json
import math
import re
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
EVAL_TYPES = ("exact_match", "contains", "regex")
EXTRACTS = ("last_number", "last_line", "full")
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


def load_config(path, args):
    if yaml is None:
        raise ConfigError("PyYAML is not installed")
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config %s: %s" % (path, e))

    if not isinstance(raw, dict) or "task" not in raw:
        raise ConfigError("config must contain a top-level 'task' mapping")
    task = raw["task"]
    if not isinstance(task, dict):
        raise ConfigError("'task' must be a mapping")

    cfg = {}
    cfg["name"] = task.get("name")

    # Connection settings
    api_url = args.api_url if args.api_url is not None else task.get("api_url")
    if not isinstance(api_url, str) or not api_url.strip():
        raise ConfigError("task.api_url is required and must be a non-empty string")
    cfg["api_url"] = api_url.strip().rstrip("/")

    model = args.model if args.model is not None else task.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ConfigError("task.model is required and must be a non-empty string")
    cfg["model"] = model

    rpm = args.rpm if args.rpm is not None else task.get("rpm", 60)
    if not _is_number(rpm) or rpm <= 0:
        raise ConfigError("task.rpm must be a positive number (got %r)" % (rpm,))
    cfg["rpm"] = float(rpm)

    # Prompt
    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise ConfigError("task.prompt is required and must be a mapping with 'user' (and optional 'system')")
    user = prompt.get("user")
    if not isinstance(user, str):
        raise ConfigError("task.prompt.user is required and must be a string")
    system = prompt.get("system")
    if system is not None and not isinstance(system, str):
        raise ConfigError("task.prompt.system must be a string")
    cfg["system"] = system
    cfg["user"] = user

    # Generation
    gen = task.get("generation", {})
    if gen is None:
        gen = {}
    if not isinstance(gen, dict):
        raise ConfigError("task.generation must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError("task.generation.scheme must be one of %s (got %r)" % (", ".join(SCHEMES), scheme))
    cfg["scheme"] = scheme

    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    if not _is_int(max_tokens) or max_tokens <= 0:
        raise ConfigError("task.generation.max_tokens must be a positive integer (got %r)" % (max_tokens,))
    cfg["max_tokens"] = max_tokens

    temperature = args.temperature if args.temperature is not None else gen.get("temperature")
    if temperature is not None and not _is_number(temperature):
        raise ConfigError("task.generation.temperature must be a number (got %r)" % (temperature,))
    if scheme == "greedy":
        temperature = 0.0
    else:
        if temperature is None:
            temperature = 1.0
        if temperature <= 0:
            raise ConfigError("temperature must be > 0 for scheme '%s' (got %r)" % (scheme, temperature))
    cfg["temperature"] = float(temperature)

    n = args.n if args.n is not None else gen.get("n", 1)
    if scheme == "rejection":
        if not _is_int(n) or n < 1:
            raise ConfigError("task.generation.n must be a positive integer for rejection (got %r)" % (n,))
    else:
        n = 1
    cfg["n"] = n

    # Evaluation
    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection":
            raise ConfigError("task.evaluation is required for scheme 'rejection'")
        cfg["evaluation"] = None
    else:
        if not isinstance(ev, dict):
            raise ConfigError("task.evaluation must be a mapping")
        etype = ev.get("type")
        if etype not in EVAL_TYPES:
            raise ConfigError("task.evaluation.type must be one of %s (got %r)" % (", ".join(EVAL_TYPES), etype))
        extract = ev.get("extract", "full")
        if extract not in EXTRACTS:
            raise ConfigError("task.evaluation.extract must be one of %s (got %r)" % (", ".join(EXTRACTS), extract))
        evc = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
        if etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not isinstance(af, str) or not af:
                raise ConfigError("task.evaluation.answer_field is required for evaluation type '%s'" % etype)
            evc["answer_field"] = af
        else:
            pat = ev.get("pattern")
            if not isinstance(pat, str) or not pat:
                raise ConfigError("task.evaluation.pattern is required for evaluation type 'regex'")
            try:
                evc["pattern"] = re.compile(pat)
            except re.error as e:
                raise ConfigError("task.evaluation.pattern is not a valid regex: %s" % e)
        cfg["evaluation"] = evc

    out_field = task.get("output_field", "output")
    if not isinstance(out_field, str) or not out_field:
        raise ConfigError("task.output_field must be a non-empty string")
    cfg["output_field"] = out_field
    return cfg


# ---------------------------------------------------------------------------
# Templates and input
# ---------------------------------------------------------------------------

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
    for t in (cfg["system"], cfg["user"]):
        for fld in template_fields(t):
            if fld not in fields:
                fields.append(fld)
    ev = cfg["evaluation"]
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
                raise InputError("row %d: missing field '%s' referenced by prompt template" % (idx, fld))
        if answer_field is not None and answer_field not in obj:
            raise InputError("row %d: missing field '%s' (evaluation answer_field)" % (idx, answer_field))
        rows.append(obj)
    return rows


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?|-?\.\d+")


def extract_answer(text, method):
    if text is None:
        return None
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
    if method == "last_number":
        fa, fb = _to_float(a), _to_float(b)
        if fa is not None and fb is not None:
            return fa == fb
    return False


def evaluate(ev, text, row):
    """Return (passed, extracted_answer)."""
    if ev is None:
        return None, None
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


class Client:
    def __init__(self, cfg, stats):
        self.cfg = cfg
        self.url = cfg["api_url"] + "/v1/chat/completions"
        self.stats = stats
        concurrency = int(min(max(cfg["rpm"], 4), 256))
        self.inflight = threading.BoundedSemaphore(concurrency)
        self.limiter = RateLimiter(cfg["rpm"], max(1.0, cfg["rpm"] / 60.0 * 2))

    def _post_once(self, body):
        """Perform one HTTP request. Returns (status, parsed_json_or_None, error, latency_ms)."""
        self.limiter.acquire()
        with self.inflight:
            self.stats.start()
            t0 = time.monotonic()
            status, data, err = None, None, None
            try:
                req = urllib.request.Request(
                    self.url, data=body, method="POST",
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
            self.stats.finish(_int_or_zero(usage.get("prompt_tokens")),
                              _int_or_zero(usage.get("completion_tokens")))
            return status, data, err, latency_ms

    def generate(self, messages):
        """One logical attempt (with retries on 5xx / transport errors).

        Returns (text_or_None, meta, ok)."""
        payload = {
            "model": self.cfg["model"],
            "messages": messages,
            "temperature": self.cfg["temperature"],
            "max_tokens": self.cfg["max_tokens"],
        }
        body = json.dumps(payload).encode("utf-8")
        err = None
        latency_ms = 0
        for attempt in range(MAX_REQUEST_TRIES):
            status, data, err, latency_ms = self._post_once(body)
            retryable = status is None or status >= 500
            if err is None and status is not None and 200 <= status < 300:
                parsed = _parse_completion(data)
                if parsed is not None:
                    text, finish_reason, usage = parsed
                    meta = {
                        "model": self.cfg["model"],
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": usage.get("completion_tokens"),
                        "total_tokens": usage.get("total_tokens"),
                        "latency_ms": latency_ms,
                        "finish_reason": finish_reason,
                    }
                    return text, meta, True
                err = "malformed completion response"
                retryable = False
            if not retryable:
                break
            if attempt < MAX_REQUEST_TRIES - 1:
                time.sleep(min(0.25 * (2 ** attempt), 2.0))
        meta = {
            "model": self.cfg["model"],
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "latency_ms": latency_ms,
            "finish_reason": None,
            "error": err,
        }
        return None, meta, False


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
    text = msg.get("content")
    if text is None:
        text = ""
    if not isinstance(text, str):
        text = _stringify(text)
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    return text, choices[0].get("finish_reason"), usage


# ---------------------------------------------------------------------------
# Row processing
# ---------------------------------------------------------------------------

def build_messages(cfg, row):
    msgs = []
    if cfg["system"] is not None:
        msgs.append({"role": "system", "content": render(cfg["system"], row)})
    msgs.append({"role": "user", "content": render(cfg["user"], row)})
    return msgs


def process_row(cfg, client, row):
    messages = build_messages(cfg, row)
    ev = cfg["evaluation"]
    out_field = cfg["output_field"]

    if cfg["scheme"] in ("greedy", "sample"):
        text, meta, ok = client.generate(messages)
        if not ok:
            passed = False if ev is not None else None
            return {"input": row, "output": None,
                    "result": {"passed": passed, "extracted_answer": None, "attempts": 1},
                    "meta": meta}
        passed, extracted = evaluate(ev, text, row)
        return {"input": row, "output": {out_field: text},
                "result": {"passed": passed, "extracted_answer": extracted, "attempts": 1},
                "meta": meta}

    # rejection
    metas = []
    final_output = None
    final_passed = False
    final_extracted = None
    for _ in range(cfg["n"]):
        text, meta, ok = client.generate(messages)
        metas.append(meta)
        if not ok:
            break
        passed, extracted = evaluate(ev, text, row)
        if passed:
            final_output = {out_field: text}
            final_passed = True
            final_extracted = extracted
            break
    return {"input": row, "output": final_output,
            "result": {"passed": final_passed, "extracted_answer": final_extracted,
                       "attempts": len(metas)},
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
    r.add_argument("--input", required=True)
    r.add_argument("--output", required=True)
    r.add_argument("--api-url", dest="api_url")
    r.add_argument("--model")
    r.add_argument("--rpm", type=int)
    r.add_argument("--max-tokens", dest="max_tokens", type=int)
    r.add_argument("--scheme", choices=SCHEMES)
    r.add_argument("--temperature", type=float)
    r.add_argument("--n", type=int)
    return p


def cmd_run(args):
    try:
        cfg = load_config(args.config, args)
        rows = load_input(args.input, cfg)
    except (ConfigError, InputError) as e:
        sys.stderr.write("error: %s\n" % e)
        return 1

    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        sys.stderr.write("error: cannot open output file %s: %s\n" % (args.output, e))
        return 1

    stats = Stats()
    client = Client(cfg, stats)
    results = [None] * len(rows)
    workers = max(1, min(len(rows), int(min(max(cfg["rpm"], 4), 256))))

    def work(i):
        try:
            results[i] = process_row(cfg, client, rows[i])
        except Exception as e:  # defensive: never lose a row
            results[i] = {"input": rows[i], "output": None,
                          "result": {"passed": False if cfg["evaluation"] or cfg["scheme"] == "rejection" else None,
                                     "extracted_answer": None, "attempts": 1},
                          "meta": {"model": cfg["model"], "prompt_tokens": None, "completion_tokens": None,
                                   "total_tokens": None, "latency_ms": 0, "finish_reason": None,
                                   "error": "internal error: %s" % e}}

    if rows:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(work, range(len(rows))))

    with out_f:
        for res in results:
            out_f.write(json.dumps(res, ensure_ascii=False) + "\n")

    passed = sum(1 for r in results
                 if r["result"]["passed"] is True or (r["result"]["passed"] is None and r["output"] is not None))
    if stats.first_request is not None and stats.last_response is not None:
        elapsed = max(0.0, stats.last_response - stats.first_request)
    else:
        elapsed = 0.0
    elapsed_r = round(elapsed, 1)
    denom = elapsed_r if elapsed_r > 0 else elapsed
    throughput = (stats.api_calls / denom * 60.0) if denom > 0 else 0.0
    summary = {
        "total": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "total_prompt_tokens": stats.prompt_tokens,
        "total_completion_tokens": stats.completion_tokens,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": elapsed_r,
        "throughput_rpm": round(throughput, 1),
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
