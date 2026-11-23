#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import json
import re
import string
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


def load_config(path, args):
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

    if not isinstance(raw, dict) or not isinstance(raw.get("task"), dict):
        raise ConfigError("config must contain a top-level 'task' mapping")
    task = raw["task"]

    cfg = {}
    cfg["name"] = task.get("name")

    # Simple top-level fields with overrides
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
        raise ConfigError("task.rpm must be a positive number")
    cfg["rpm"] = rpm

    # Prompt
    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise ConfigError("task.prompt is required and must be a mapping")
    system = prompt.get("system")
    user = prompt.get("user")
    if system is not None and not isinstance(system, str):
        raise ConfigError("task.prompt.system must be a string")
    if not isinstance(user, str):
        raise ConfigError("task.prompt.user is required and must be a string")
    cfg["system"] = system
    cfg["user"] = user
    fields = []
    if system is not None:
        fields += template_fields(system, "task.prompt.system")
    for f in template_fields(user, "task.prompt.user"):
        if f not in fields:
            fields.append(f)
    cfg["template_fields"] = fields

    # Generation
    gen = task.get("generation")
    if gen is None:
        gen = {}
    if not isinstance(gen, dict):
        raise ConfigError("task.generation must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError("task.generation.scheme must be one of %s, got %r"
                          % (", ".join(SCHEMES), scheme))
    cfg["scheme"] = scheme

    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    if not _is_int(max_tokens) or max_tokens <= 0:
        raise ConfigError("task.generation.max_tokens must be a positive integer")
    cfg["max_tokens"] = max_tokens

    if args.temperature is not None:
        temperature = args.temperature
    else:
        temperature = gen.get("temperature")
    if temperature is not None and not _is_number(temperature):
        raise ConfigError("task.generation.temperature must be a number")
    if scheme == "greedy":
        temperature = 0.0
    else:
        if temperature is None:
            temperature = 1.0
        if temperature <= 0:
            raise ConfigError("task.generation.temperature must be > 0 for scheme '%s'" % scheme)
    cfg["temperature"] = float(temperature)

    n = args.n if args.n is not None else gen.get("n", 1)
    if scheme == "rejection":
        if not _is_int(n) or n < 1:
            raise ConfigError("task.generation.n must be a positive integer for scheme 'rejection'")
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
            raise ConfigError("task.evaluation.type must be one of %s, got %r"
                              % (", ".join(EVAL_TYPES), etype))
        extract = ev.get("extract", "full")
        if extract not in EXTRACTS:
            raise ConfigError("task.evaluation.extract must be one of %s, got %r"
                              % (", ".join(EXTRACTS), extract))
        evc = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
        if etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not isinstance(af, str) or not af:
                raise ConfigError("task.evaluation.answer_field is required for type '%s'" % etype)
            evc["answer_field"] = af
        else:
            pattern = ev.get("pattern")
            if not isinstance(pattern, str) or pattern == "":
                raise ConfigError("task.evaluation.pattern is required for type 'regex'")
            try:
                evc["regex"] = re.compile(pattern)
            except re.error as e:
                raise ConfigError("task.evaluation.pattern is not a valid regex: %s" % e)
            evc["pattern"] = pattern
        cfg["evaluation"] = evc

    of = task.get("output_field")
    if not isinstance(of, str) or not of:
        raise ConfigError("task.output_field is required and must be a non-empty string")
    cfg["output_field"] = of
    return cfg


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
        # Validate rendering
        try:
            render(cfg, row)
        except (KeyError, IndexError, AttributeError, ValueError) as e:
            raise ConfigError("row %d: cannot render prompt template: %s" % (idx, e))
    return rows


def render(cfg, row):
    messages = []
    if cfg["system"] is not None:
        messages.append({"role": "system", "content": cfg["system"].format_map(row)})
    messages.append({"role": "user", "content": cfg["user"].format_map(row)})
    return messages


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?|-?\.\d+")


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

class RateLimiter:
    """Token bucket: refills at rpm/60 tokens per second with a small burst."""

    def __init__(self, rpm):
        self.rate = rpm / 60.0
        self.capacity = max(1.0, min(self.rate * 2.0, 20.0))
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


class Client:
    def __init__(self, cfg, stats):
        self.cfg = cfg
        self.url = cfg["api_url"] + "/v1/chat/completions"
        self.stats = stats
        self.limiter = RateLimiter(cfg["rpm"])

    def _post_once(self, body):
        self.limiter.acquire()
        req = urllib.request.Request(
            self.url, data=body, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        self.stats.request_started()
        start = time.monotonic()
        status, payload, err = None, None, None
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                status = resp.status
                payload = resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                payload = e.read()
            except Exception:
                payload = None
            err = "HTTP %d" % e.code
        except Exception as e:  # connection errors, timeouts
            err = "%s: %s" % (type(e).__name__, e)
        latency_ms = int(round((time.monotonic() - start) * 1000))
        return status, payload, err, latency_ms

    def complete(self, messages):
        """Returns (ok, text, meta). Retries 5xx / connection errors."""
        body = json.dumps({
            "model": self.cfg["model"],
            "messages": messages,
            "temperature": self.cfg["temperature"],
            "max_tokens": self.cfg["max_tokens"],
        }).encode("utf-8")
        last_latency = 0
        last_err = None
        for attempt in range(MAX_HTTP_TRIES):
            status, payload, err, latency_ms = self._post_once(body)
            last_latency = latency_ms
            if err is None and status is not None and 200 <= status < 300:
                try:
                    data = json.loads(payload.decode("utf-8"))
                    choice = data["choices"][0]
                    text = choice.get("message", {}).get("content")
                    if text is None:
                        text = ""
                    usage = data.get("usage") or {}
                    pt = usage.get("prompt_tokens", 0) or 0
                    ct = usage.get("completion_tokens", 0) or 0
                    tt = usage.get("total_tokens", pt + ct)
                    self.stats.response_received(pt, ct)
                    meta = {
                        "model": data.get("model") or self.cfg["model"],
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "total_tokens": tt,
                        "latency_ms": latency_ms,
                        "finish_reason": choice.get("finish_reason"),
                    }
                    meta["model"] = self.cfg["model"]
                    return True, text, meta
                except Exception as e:
                    self.stats.response_received(0, 0)
                    last_err = "invalid response: %s" % e
                    break
            self.stats.response_received(0, 0)
            last_err = err or ("HTTP %s" % status)
            retryable = status is None or status >= 500
            if not retryable:
                break
            if attempt < MAX_HTTP_TRIES - 1:
                time.sleep(min(0.25 * (2 ** attempt), 2.0))
        meta = {
            "model": self.cfg["model"],
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": last_latency,
            "finish_reason": None,
            "error": last_err,
        }
        return False, None, meta


# --------------------------------------------------------------------------
# Row processing
# --------------------------------------------------------------------------

def process_row(cfg, client, row):
    messages = render(cfg, row)
    ev = cfg["evaluation"]
    of = cfg["output_field"]

    if cfg["scheme"] != "rejection":
        ok, text, meta = client.complete(messages)
        if not ok:
            return {"input": row, "output": None,
                    "result": {"passed": False if ev is not None else None,
                               "extracted_answer": None, "attempts": 1},
                    "meta": meta}, False
        if ev is None:
            passed, extracted = None, None
        else:
            passed, extracted = evaluate(ev, row, text)
        return {"input": row, "output": {of: text},
                "result": {"passed": passed, "extracted_answer": extracted, "attempts": 1},
                "meta": meta}, (passed is not False)

    metas = []
    for _ in range(cfg["n"]):
        ok, text, meta = client.complete(messages)
        metas.append(meta)
        if not ok:
            break
        passed, extracted = evaluate(ev, row, text)
        if passed:
            return {"input": row, "output": {of: text},
                    "result": {"passed": True, "extracted_answer": extracted,
                               "attempts": len(metas)},
                    "meta": metas[0] if len(metas) == 1 else metas}, True
    return {"input": row, "output": None,
            "result": {"passed": False, "extracted_answer": None, "attempts": len(metas)},
            "meta": metas[0] if len(metas) == 1 else metas}, False


def run(args):
    try:
        cfg = load_config(args.config, args)
        rows = load_input(args.input, cfg)
    except ConfigError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1

    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        print("error: cannot open output file %s: %s" % (args.output, e), file=sys.stderr)
        return 1

    stats = Stats()
    client = Client(cfg, stats)
    results = [None] * len(rows)

    if rows:
        # Enough workers to keep the rate limiter saturated even with slow responses.
        workers = int(min(len(rows), 512, max(16, cfg["rpm"])))

        def job(i):
            try:
                return i, process_row(cfg, client, rows[i])
            except Exception as e:  # defensive: never lose a row
                return i, ({"input": rows[i], "output": None,
                            "result": {"passed": False, "extracted_answer": None, "attempts": 1},
                            "meta": {"model": cfg["model"], "error": str(e)}}, False)

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for i, res in ex.map(job, range(len(rows))):
                results[i] = res

    passed = 0
    with out_f:
        for rec, ok in results:
            out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if ok and rec["output"] is not None and rec["result"]["passed"] is not False:
                passed += 1

    if stats.first_request is not None and stats.last_response is not None:
        elapsed = max(0.0, stats.last_response - stats.first_request)
    else:
        elapsed = 0.0
    throughput = (stats.api_calls / elapsed * 60.0) if elapsed > 0 else 0.0
    summary = {
        "total": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "total_prompt_tokens": stats.prompt_tokens,
        "total_completion_tokens": stats.completion_tokens,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    }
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
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--api-url", dest="api_url")
    p.add_argument("--model")
    p.add_argument("--rpm", type=int)
    p.add_argument("--max-tokens", dest="max_tokens", type=int)
    p.add_argument("--scheme", choices=SCHEMES)
    p.add_argument("--temperature", type=float)
    p.add_argument("--n", type=int)
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.print_usage(sys.stderr)
        print("error: a command is required (run)", file=sys.stderr)
        return 1
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
