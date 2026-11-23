#!/usr/bin/env python3
"""rejector: run prompt tasks (greedy / sample / rejection sampling) against an
OpenAI-compatible chat completions API."""

import argparse
import json
import math
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCHEMES = ("greedy", "sample", "rejection")
EVAL_TYPES = ("exact_match", "contains", "regex")
EXTRACTS = ("last_number", "last_line", "full")
MAX_HTTP_ATTEMPTS = 3          # initial try + retries; row fails after 3rd 5xx
REQUEST_TIMEOUT = 300.0
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------- config

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load_yaml(path):
    try:
        import yaml
    except ImportError as e:  # pragma: no cover
        raise ConfigError("PyYAML is required to read the config: %s" % e)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config %s: %s" % (path, e))


def build_task(raw, args):
    if not isinstance(raw, dict) or not isinstance(raw.get("task"), dict):
        raise ConfigError("config must contain a 'task' mapping")
    t = raw["task"]

    def section(name, required=True):
        v = t.get(name)
        if v is None:
            if required:
                raise ConfigError("config is missing 'task.%s'" % name)
            return None
        if not isinstance(v, dict):
            raise ConfigError("'task.%s' must be a mapping" % name)
        return v

    prompt = section("prompt")
    gen = section("generation", required=False) or {}
    evaluation = section("evaluation", required=False)

    task = {
        "name": t.get("name"),
        "api_url": t.get("api_url"),
        "model": t.get("model"),
        "rpm": t.get("rpm", 60),
        "system": prompt.get("system"),
        "user": prompt.get("user"),
        "scheme": gen.get("scheme", "greedy"),
        "temperature": gen.get("temperature"),
        "max_tokens": gen.get("max_tokens", 512),
        "n": gen.get("n", 1),
        "output_field": t.get("output_field", "output"),
    }
    overrides = {
        "api_url": args.api_url, "model": args.model, "rpm": args.rpm,
        "max_tokens": args.max_tokens, "scheme": args.scheme,
        "temperature": args.temperature, "n": args.n,
    }
    for k, v in overrides.items():
        if v is not None:
            task[k] = v

    if not isinstance(task["api_url"], str) or not task["api_url"].strip():
        raise ConfigError("'task.api_url' must be a non-empty string")
    if not isinstance(task["model"], str) or not task["model"].strip():
        raise ConfigError("'task.model' must be a non-empty string")
    if not _is_number(task["rpm"]) or task["rpm"] <= 0:
        raise ConfigError("'task.rpm' must be a positive number")
    for k in ("system", "user"):
        v = task[k]
        if v is None and k == "system":
            continue
        if not isinstance(v, str):
            raise ConfigError("'task.prompt.%s' must be a string" % k)
    if not isinstance(task["output_field"], str) or not task["output_field"]:
        raise ConfigError("'task.output_field' must be a non-empty string")

    scheme = task["scheme"]
    if scheme not in SCHEMES:
        raise ConfigError("unknown generation scheme %r (expected one of %s)"
                          % (scheme, ", ".join(SCHEMES)))
    mt = task["max_tokens"]
    if not isinstance(mt, int) or isinstance(mt, bool) or mt <= 0:
        raise ConfigError("'generation.max_tokens' must be a positive integer")
    n = task["n"]
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ConfigError("'generation.n' must be a positive integer")

    temp = task["temperature"]
    if temp is not None and not _is_number(temp):
        raise ConfigError("'generation.temperature' must be a number")
    if scheme == "greedy":
        task["temperature"] = 0.0
        task["n"] = 1
    else:
        if temp is None:
            temp = 1.0
        if temp <= 0:
            raise ConfigError("scheme %r requires 'generation.temperature' > 0 (got %s)"
                              % (scheme, temp))
        task["temperature"] = float(temp)
        if scheme == "sample":
            task["n"] = 1

    if evaluation is None:
        if scheme == "rejection":
            raise ConfigError("scheme 'rejection' requires an 'evaluation' section")
        task["evaluation"] = None
    else:
        task["evaluation"] = validate_evaluation(evaluation)
    return task


def validate_evaluation(ev):
    etype = ev.get("type")
    if etype not in EVAL_TYPES:
        raise ConfigError("unknown evaluation type %r (expected one of %s)"
                          % (etype, ", ".join(EVAL_TYPES)))
    out = {"type": etype, "answer_field": ev.get("answer_field"),
           "pattern": None, "regex": None}
    if etype in ("exact_match", "contains"):
        af = out["answer_field"]
        if not isinstance(af, str) or not af:
            raise ConfigError("evaluation type %r requires 'answer_field'" % etype)
    else:
        out["answer_field"] = None
        pattern = ev.get("pattern")
        if not isinstance(pattern, str) or pattern == "":
            raise ConfigError("evaluation type 'regex' requires 'pattern'")
        try:
            out["regex"] = re.compile(pattern)
        except re.error as e:
            raise ConfigError("invalid regex pattern %r: %s" % (pattern, e))
        out["pattern"] = pattern
    default_extract = "last_number" if etype == "exact_match" else "full"
    extract = ev.get("extract", default_extract)
    if extract not in EXTRACTS:
        raise ConfigError("unknown extract method %r (expected one of %s)"
                          % (extract, ", ".join(EXTRACTS)))
    out["extract"] = extract
    return out


# ---------------------------------------------------------------------- input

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
                    raise ConfigError("invalid JSON on line %d of %s: %s" % (lineno, path, e))
                if not isinstance(obj, dict):
                    raise ConfigError("line %d of %s is not a JSON object" % (lineno, path))
                rows.append(obj)
    except FileNotFoundError:
        raise ConfigError("input file not found: %s" % path)
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    return rows


def render(template, row, index):
    if template is None:
        return None

    def sub(m):
        name = m.group(1)
        if name not in row:
            raise ConfigError("row %d: missing field '%s' referenced by prompt template"
                              % (index, name))
        v = row[name]
        return v if isinstance(v, str) else json.dumps(v) if isinstance(v, (dict, list)) else str(v)

    return PLACEHOLDER_RE.sub(sub, template)


def prepare_rows(task, rows):
    prepared = []
    ev = task["evaluation"]
    for i, row in enumerate(rows):
        messages = []
        system = render(task["system"], row, i)
        if system is not None:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": render(task["user"], row, i)})
        if ev and ev["answer_field"] and ev["answer_field"] not in row:
            raise ConfigError("row %d: missing field '%s' required by evaluation"
                              % (i, ev["answer_field"]))
        prepared.append(messages)
    return prepared


# ----------------------------------------------------------------- evaluation

def _to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return json.dumps(v) if isinstance(v, (dict, list, bool)) or v is None else str(v)


def extract(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text.replace(",", ""))
        return nums[-1] if nums else None
    if method == "last_line":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else None
    return text.strip()


def _num(s):
    try:
        return float(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def evaluate(ev, text, row):
    """Return (passed, extracted_answer)."""
    if ev is None:
        return None, None
    extracted = extract(text, ev["extract"])
    if ev["type"] == "exact_match":
        expected = _to_str(row.get(ev["answer_field"])).strip()
        if extracted is None:
            return False, None
        if extracted.strip() == expected:
            return True, extracted
        if ev["extract"] == "last_number":
            a, b = _num(extracted), _num(expected)
            if a is not None and b is not None and math.isclose(a, b, rel_tol=0, abs_tol=1e-9):
                return True, extracted
        return False, extracted
    if ev["type"] == "contains":
        expected = _to_str(row.get(ev["answer_field"]))
        return (extracted is not None and expected in extracted), extracted
    # regex
    if extracted is None:
        return False, None
    m = ev["regex"].search(extracted)
    return (m is not None), (m.group(0) if m else extracted)


# ------------------------------------------------------------------------ http

class RateLimiter:
    """Spaces request starts evenly at the configured requests-per-minute."""

    def __init__(self, rpm):
        self.interval = 60.0 / float(rpm)
        self.lock = threading.Lock()
        self.next_time = None

    def acquire(self):
        with self.lock:
            now = time.monotonic()
            if self.next_time is None or self.next_time < now:
                self.next_time = now
            wait = self.next_time - now
            self.next_time += self.interval
        if wait > 0:
            time.sleep(wait)


class Client:
    def __init__(self, api_url, rpm):
        self.url = api_url.rstrip("/") + "/v1/chat/completions"
        host = (urllib.parse.urlparse(self.url).hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1"):
            self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        else:
            self.opener = urllib.request.build_opener()
        self.limiter = RateLimiter(rpm)
        self.lock = threading.Lock()
        self.calls = 0
        self.first_start = None
        self.last_end = None

    def _record(self, start, end):
        with self.lock:
            self.calls += 1
            if self.first_start is None or start < self.first_start:
                self.first_start = start
            if self.last_end is None or end > self.last_end:
                self.last_end = end

    def _post_once(self, payload):
        """Return (kind, data, latency_ms). kind: ok | retry | fatal."""
        self.limiter.acquire()
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        start = time.monotonic()
        try:
            with self.opener.open(req, timeout=REQUEST_TIMEOUT) as resp:
                body = resp.read()
            kind = "ok"
        except urllib.error.HTTPError as e:
            try:
                e.read()
            except Exception:
                pass
            body = None
            kind = "retry" if e.code >= 500 else "fatal"
        except Exception:
            body = None
            kind = "retry"
        end = time.monotonic()
        self._record(start, end)
        latency = int(round((end - start) * 1000))
        if kind != "ok":
            return kind, None, latency
        try:
            parsed = json.loads(body)
            choice = parsed["choices"][0]
            content = choice["message"]["content"]
            if content is None:
                content = ""
            return "ok", (parsed, choice, content), latency
        except Exception:
            return "retry", None, latency

    def complete(self, payload):
        """Return (success, content, meta, http_calls)."""
        latency = 0
        for attempt in range(MAX_HTTP_ATTEMPTS):
            kind, data, latency = self._post_once(payload)
            if kind == "ok":
                parsed, choice, content = data
                usage = parsed.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                ct = int(usage.get("completion_tokens") or 0)
                tt = usage.get("total_tokens")
                meta = {
                    "model": payload["model"],
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": int(tt) if tt is not None else pt + ct,
                    "latency_ms": latency,
                    "finish_reason": choice.get("finish_reason"),
                }
                return True, content, meta
            if kind == "fatal":
                break
            if attempt + 1 < MAX_HTTP_ATTEMPTS:
                time.sleep(min(0.2 * (2 ** attempt), 2.0))
        meta = {"model": payload["model"], "prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "latency_ms": latency, "finish_reason": None}
        return False, None, meta


# ---------------------------------------------------------------------- runner

def process_row(task, client, row, messages):
    payload = {
        "model": task["model"],
        "messages": messages,
        "temperature": task["temperature"],
        "max_tokens": task["max_tokens"],
    }
    ev = task["evaluation"]
    attempts = 1 if task["scheme"] != "rejection" else task["n"]
    metas = []
    output = None
    passed = False if ev else None
    extracted = None
    for _ in range(attempts):
        ok, content, meta = client.complete(payload)
        metas.append(meta)
        if not ok:
            output, extracted = None, None
            passed = False if ev else None
            break
        p, x = evaluate(ev, content, row)
        if task["scheme"] != "rejection":
            output, passed, extracted = {task["output_field"]: content}, p, x
            break
        if p:
            output, passed, extracted = {task["output_field"]: content}, True, x
            break
        passed, extracted = False, None
    return {
        "input": row,
        "output": output,
        "result": {"passed": passed, "extracted_answer": extracted,
                   "attempts": len(metas)},
        "meta": metas[0] if len(metas) == 1 else metas,
    }


def run(args):
    raw = load_yaml(args.config)
    task = build_task(raw, args)
    rows = load_input(args.input)
    prepared = prepare_rows(task, rows)

    client = Client(task["api_url"], task["rpm"])
    workers = int(max(8, min(256, task["rpm"] // 4)))
    workers = max(1, min(workers, len(rows))) if rows else 1
    results = [None] * len(rows)
    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        raise ConfigError("cannot open output file %s: %s" % (args.output, e))
    with out_f:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(process_row, task, client, row, msgs)
                       for row, msgs in zip(rows, prepared)]
            for i, fut in enumerate(futures):
                results[i] = fut.result()
                out_f.write(json.dumps(results[i]) + "\n")
                out_f.flush()

    passed = failed = pt = ct = 0
    for r in results:
        metas = r["meta"] if isinstance(r["meta"], list) else [r["meta"]]
        for m in metas:
            pt += m.get("prompt_tokens") or 0
            ct += m.get("completion_tokens") or 0
        rp = r["result"]["passed"]
        if r["output"] is None or rp is False:
            failed += 1
        elif rp is True or rp is None:
            passed += 1
    elapsed = 0.0
    if client.first_start is not None and client.last_end is not None:
        elapsed = max(0.0, client.last_end - client.first_start)
    throughput = (client.calls / elapsed * 60.0) if elapsed > 0 else 0.0
    summary = {
        "total": len(rows),
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": client.calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    }
    sys.stdout.write(json.dumps(summary) + "\n")
    sys.stdout.flush()
    return 0


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py")
    sub = p.add_subparsers(dest="command", parser_class=_Parser)
    r = sub.add_parser("run", help="run a task")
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


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.print_usage(sys.stderr)
        sys.stderr.write("error: a command is required (run)\n")
        return 1
    try:
        return run(args)
    except ConfigError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
