#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat API."""

import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCHEMES = ("greedy", "sample", "rejection")
EVAL_TYPES = ("exact_match", "contains", "regex")
EXTRACTS = ("last_number", "last_line", "full")
MAX_TRIES = 3  # total HTTP attempts per logical call (initial + retries)
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
# Talk to the API directly; ignore HTTP(S)_PROXY environment settings.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
NUMBER = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?|-?\.\d+")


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


def load_config(args):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise ConfigError("PyYAML is required (pip install -r requirements.txt)")
    try:
        with open(args.config, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % args.config)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (args.config, e))
    except yaml.YAMLError as e:
        raise ConfigError("malformed YAML in %s: %s" % (args.config, e))

    if not isinstance(raw, dict) or not isinstance(raw.get("task"), dict):
        raise ConfigError("config must contain a 'task' mapping")
    task = raw["task"]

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

    for key in ("system", "user"):
        v = prompt.get(key)
        if v is not None and not isinstance(v, str):
            raise ConfigError("prompt.%s must be a string" % key)
    if prompt.get("user") is None:
        raise ConfigError("prompt.user is required")
    cfg["system"] = prompt.get("system")
    cfg["user"] = prompt["user"]

    if evaluation is None:
        if scheme == "rejection":
            raise ConfigError("evaluation is required for scheme 'rejection'")
        cfg["evaluation"] = None
    else:
        etype = evaluation.get("type")
        if etype not in EVAL_TYPES:
            raise ConfigError("evaluation.type must be one of %s, got %r" % (", ".join(EVAL_TYPES), etype))
        ev = {"type": etype}
        default_extract = "last_number" if etype == "exact_match" else "full"
        extract = evaluation.get("extract", default_extract) or default_extract
        if extract not in EXTRACTS:
            raise ConfigError("evaluation.extract must be one of %s, got %r" % (", ".join(EXTRACTS), extract))
        ev["extract"] = extract
        if etype in ("exact_match", "contains"):
            af = evaluation.get("answer_field")
            if not isinstance(af, str) or not af:
                raise ConfigError("evaluation.answer_field is required for type %r" % etype)
            ev["answer_field"] = af
        else:
            pat = evaluation.get("pattern")
            if not isinstance(pat, str) or not pat:
                raise ConfigError("evaluation.pattern is required for type 'regex'")
            try:
                ev["regex"] = re.compile(pat)
            except re.error as e:
                raise ConfigError("evaluation.pattern is not a valid regex: %s" % e)
            ev["answer_field"] = None
        cfg["evaluation"] = ev

    of = task.get("output_field", "output")
    if not isinstance(of, str) or not of:
        raise ConfigError("task.output_field must be a non-empty string")
    cfg["output_field"] = of
    return cfg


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
            raise ConfigError("row %d: missing field '%s' referenced in prompt.%s" % (idx, key, where))
        return _stringify(row[key])

    return PLACEHOLDER.sub(sub, template)


def build_messages(cfg, rows):
    all_msgs = []
    ev = cfg["evaluation"]
    for idx, row in enumerate(rows):
        msgs = []
        if cfg["system"] is not None:
            msgs.append({"role": "system", "content": render(cfg["system"], row, idx, "system")})
        msgs.append({"role": "user", "content": render(cfg["user"], row, idx, "user")})
        if ev and ev.get("answer_field") and ev["answer_field"] not in row:
            raise ConfigError("row %d: missing answer field '%s'" % (idx, ev["answer_field"]))
        all_msgs.append(msgs)
    return all_msgs


# ---------------------------------------------------------------- evaluation


def extract(text, method):
    if method == "last_number":
        nums = NUMBER.findall(text)
        return nums[-1].replace(",", "") if nums else None
    if method == "last_line":
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        return lines[-1] if lines else None
    return text


def _norm(s):
    return s.strip()


def evaluate(ev, text, row):
    """Returns (passed, extracted_answer)."""
    if ev is None:
        return None, None
    extracted = extract(text, ev["extract"])
    if ev["type"] == "exact_match":
        expected = _stringify(row[ev["answer_field"]])
        if extracted is None:
            return False, None
        if _norm(extracted) == _norm(expected):
            return True, extracted
        if ev["extract"] == "last_number":
            try:
                return float(extracted) == float(expected.replace(",", "").strip()), extracted
            except ValueError:
                pass
        return False, extracted
    if ev["type"] == "contains":
        expected = _stringify(row[ev["answer_field"]])
        if extracted is None:
            return False, None
        return expected in extracted, extracted
    # regex
    if extracted is None:
        return False, None
    m = ev["regex"].search(extracted)
    return (True, m.group(0)) if m else (False, extracted)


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
    def __init__(self, cfg, stats):
        self.cfg = cfg
        self.url = cfg["api_url"] + "/v1/chat/completions"
        self.pacer = Pacer(cfg["rpm"])
        self.stats = stats

    def _post(self, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=data, method="POST", headers={"Content-Type": "application/json"}
        )
        with _OPENER.open(req, timeout=600) as resp:
            return resp.status, resp.read()

    def complete(self, messages):
        """One logical generation attempt with retries.
        Returns (text_or_None, meta)."""
        cfg = self.cfg
        payload = {
            "model": cfg["model"],
            "messages": messages,
            "temperature": cfg["temperature"],
            "max_tokens": cfg["max_tokens"],
        }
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
            self.stats.record(start, end)
            latency_ms = int(round((end - start) * 1000))
            if body is not None and status is not None and 200 <= status < 300:
                try:
                    obj = json.loads(body)
                    choice = obj["choices"][0]
                    text = choice["message"]["content"]
                    if text is None:
                        text = ""
                    usage = obj.get("usage") or {}
                    pt = int(usage.get("prompt_tokens") or 0)
                    ct = int(usage.get("completion_tokens") or 0)
                    tt = int(usage.get("total_tokens") or (pt + ct))
                    self.stats.tokens(pt, ct)
                    return text, {
                        "model": cfg["model"],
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
        return None, {
            "model": cfg["model"],
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": latency_ms,
            "finish_reason": None,
            "error": error,
        }


# ---------------------------------------------------------------- processing


def process_row(cfg, client, row, messages):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    if cfg["scheme"] == "rejection":
        metas = []
        for _ in range(cfg["n"]):
            text, meta = client.complete(messages)
            metas.append(meta)
            if text is None:
                continue
            passed, extracted = evaluate(ev, text, row)
            if passed:
                return {
                    "input": row,
                    "output": {of: text},
                    "result": {"passed": True, "extracted_answer": extracted, "attempts": len(metas)},
                    "meta": metas[0] if len(metas) == 1 else metas,
                }
        return {
            "input": row,
            "output": None,
            "result": {"passed": False, "extracted_answer": None, "attempts": len(metas)},
            "meta": metas[0] if len(metas) == 1 else metas,
        }

    text, meta = client.complete(messages)
    if text is None:
        return {
            "input": row,
            "output": None,
            "result": {"passed": False, "extracted_answer": None, "attempts": 1},
            "meta": meta,
        }
    passed, extracted = evaluate(ev, text, row)
    return {
        "input": row,
        "output": {of: text},
        "result": {"passed": passed, "extracted_answer": extracted, "attempts": 1},
        "meta": meta,
    }


def run(args):
    cfg = load_config(args)
    rows = load_rows(args.input)
    messages = build_messages(cfg, rows)

    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        raise ConfigError("cannot open output file %s: %s" % (args.output, e))

    stats = Stats()
    client = Client(cfg, stats)
    results = [None] * len(rows)
    if rows:
        workers = max(1, min(len(rows), 256))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(process_row, cfg, client, row, msgs)
                for row, msgs in zip(rows, messages)
            ]
            for i, fut in enumerate(futures):
                results[i] = fut.result()

    with out_f:
        for r in results:
            out_f.write(json.dumps(r, ensure_ascii=False) + "\n")

    passed = failed = 0
    for r in results:
        p = r["result"]["passed"]
        if r["output"] is None or p is False:
            failed += 1
        elif p is True or p is None:
            passed += 1

    if stats.first_start is not None and stats.last_end is not None:
        elapsed_raw = stats.last_end - stats.first_start
    else:
        elapsed_raw = 0.0
    throughput = stats.api_calls / elapsed_raw * 60 if elapsed_raw > 0 else 0.0
    summary = {
        "total": len(rows),
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": stats.prompt_tokens,
        "total_completion_tokens": stats.completion_tokens,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed_raw, 1),
        "throughput_rpm": round(throughput, 1),
    }
    print(json.dumps(summary))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rejector")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("run", help="run a task")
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
