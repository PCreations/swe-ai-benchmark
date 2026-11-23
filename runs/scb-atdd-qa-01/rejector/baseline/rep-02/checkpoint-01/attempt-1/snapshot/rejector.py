#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat completions API."""

import argparse
import json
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
MAX_HTTP_TRIES = 3
REQUEST_TIMEOUT = 600
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+")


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


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def load_config(path, args):
    if yaml is None:
        raise ConfigError("PyYAML is required (pip install -r requirements.txt)")
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    except yaml.YAMLError as e:
        raise ConfigError("invalid YAML in config %s: %s" % (path, e))

    if not isinstance(raw, dict) or not isinstance(raw.get("task"), dict):
        raise ConfigError("config must contain a 'task' mapping")
    task = raw["task"]

    cfg = {}
    cfg["name"] = task.get("name")
    cfg["api_url"] = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["model"] = args.model if args.model is not None else task.get("model")
    cfg["rpm"] = args.rpm if args.rpm is not None else task.get("rpm", 60)

    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise ConfigError("task.api_url is required and must be a non-empty string")
    cfg["api_url"] = cfg["api_url"].strip().rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise ConfigError("task.model is required and must be a non-empty string")
    if not _is_int(cfg["rpm"]) or cfg["rpm"] <= 0:
        raise ConfigError("task.rpm must be a positive integer")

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

    gen = task.get("generation")
    if gen is None:
        gen = {}
    if not isinstance(gen, dict):
        raise ConfigError("task.generation must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError("task.generation.scheme must be one of %s, got %r"
                          % ("/".join(SCHEMES), scheme))
    temperature = args.temperature if args.temperature is not None else gen.get("temperature")
    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    n = args.n if args.n is not None else gen.get("n", 1)

    if not _is_int(max_tokens) or max_tokens <= 0:
        raise ConfigError("task.generation.max_tokens must be a positive integer")
    if temperature is not None and not _is_num(temperature):
        raise ConfigError("task.generation.temperature must be a number")

    if scheme == "greedy":
        temperature = 0.0
        n = 1
    else:
        if temperature is None:
            temperature = 1.0
        if temperature <= 0:
            raise ConfigError("task.generation.temperature must be > 0 for scheme %r "
                              "(got %r)" % (scheme, temperature))
        if scheme == "sample":
            n = 1
        else:
            if not _is_int(n) or n < 1:
                raise ConfigError("task.generation.n must be a positive integer for "
                                  "rejection scheme")
    cfg["scheme"] = scheme
    cfg["temperature"] = float(temperature)
    cfg["max_tokens"] = max_tokens
    cfg["n"] = n

    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection":
            raise ConfigError("task.evaluation is required for the rejection scheme")
        cfg["evaluation"] = None
    else:
        if not isinstance(ev, dict):
            raise ConfigError("task.evaluation must be a mapping")
        etype = ev.get("type")
        if etype not in EVAL_TYPES:
            raise ConfigError("task.evaluation.type must be one of %s, got %r"
                              % ("/".join(EVAL_TYPES), etype))
        extract = ev.get("extract", "full")
        if extract not in EXTRACTS:
            raise ConfigError("task.evaluation.extract must be one of %s, got %r"
                              % ("/".join(EXTRACTS), extract))
        e = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
        if etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not isinstance(af, str) or not af:
                raise ConfigError("task.evaluation.answer_field is required for "
                                  "evaluation type %r" % etype)
            e["answer_field"] = af
        else:
            pat = ev.get("pattern")
            if not isinstance(pat, str) or not pat:
                raise ConfigError("task.evaluation.pattern is required for "
                                  "evaluation type 'regex'")
            try:
                e["regex"] = re.compile(pat)
            except re.error as ex:
                raise ConfigError("task.evaluation.pattern is not a valid regex: %s" % ex)
            e["pattern"] = pat
        cfg["evaluation"] = e

    of = task.get("output_field")
    if not isinstance(of, str) or not of:
        raise ConfigError("task.output_field is required and must be a non-empty string")
    cfg["output_field"] = of
    return cfg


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
                    raise ConfigError("invalid JSON on input line %d: %s" % (lineno, e))
                if not isinstance(obj, dict):
                    raise ConfigError("input line %d is not a JSON object" % lineno)
                rows.append(obj)
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    return rows


def _fmt(v):
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def render(template, row, idx, which):
    def sub(m):
        key = m.group(1)
        if key not in row:
            raise ConfigError("row %d: missing field '%s' referenced by prompt.%s"
                              % (idx, key, which))
        return _fmt(row[key])
    return PLACEHOLDER_RE.sub(sub, template)


def build_messages(cfg, rows):
    out = []
    ev = cfg["evaluation"]
    for i, row in enumerate(rows):
        msgs = []
        if cfg["system"] is not None:
            msgs.append({"role": "system", "content": render(cfg["system"], row, i, "system")})
        msgs.append({"role": "user", "content": render(cfg["user"], row, i, "user")})
        if ev is not None and ev["answer_field"] is not None and ev["answer_field"] not in row:
            raise ConfigError("row %d: missing field '%s' (evaluation.answer_field)"
                              % (i, ev["answer_field"]))
        out.append(msgs)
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


def evaluate(ev, text, row):
    """Return (passed, extracted_answer)."""
    if ev is None:
        return None, None
    t = ev["type"]
    if t == "exact_match":
        ext = extract_answer(text, ev["extract"])
        return answers_equal(ext, row[ev["answer_field"]]), ext
    if t == "contains":
        ext = extract_answer(text, ev["extract"])
        needle = _fmt(row[ev["answer_field"]])
        return (needle in text), ext
    # regex
    m = ev["regex"].search(text)
    if m:
        return True, m.group(0)
    return False, None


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


class Client:
    def __init__(self, cfg, stats):
        self.url = cfg["api_url"] + "/v1/chat/completions"
        self.model = cfg["model"]
        self.temperature = cfg["temperature"]
        self.max_tokens = cfg["max_tokens"]
        self.stats = stats

    def _post(self, body):
        req = urllib.request.Request(
            self.url, data=body, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def complete(self, messages):
        """One logical call (with retries). Returns (response_dict|None, meta)."""
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }).encode("utf-8")
        last_latency = 0
        for attempt in range(MAX_HTTP_TRIES):
            t0 = self.stats.start()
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
            except (urllib.error.URLError, OSError, ValueError):
                retryable = True
            t1 = self.stats.end()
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

def process_row(cfg, client, row, messages):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
    metas = []
    final_text = None
    passed = False if ev is not None else None
    extracted = None
    for _ in range(attempts):
        text, meta = client.complete(messages)
        metas.append(meta)
        if text is None:
            continue  # API failure for this attempt
        p, ext = evaluate(ev, text, row)
        if cfg["scheme"] != "rejection":
            final_text, passed, extracted = text, p, ext
            break
        if p:
            final_text, passed, extracted = text, True, ext
            break
    if cfg["scheme"] == "rejection" and final_text is None:
        passed, extracted = False, None
    n_att = len(metas)
    return {
        "input": row,
        "output": {of: final_text} if final_text is not None else None,
        "result": {"passed": passed, "extracted_answer": extracted, "attempts": n_att},
        "meta": metas[0] if n_att == 1 else metas,
    }


def run(args):
    cfg = load_config(args.config, args)
    rows = load_input(args.input)
    all_messages = build_messages(cfg, rows)

    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        raise ConfigError("cannot open output file %s: %s" % (args.output, e))

    stats = Stats()
    client = Client(cfg, stats)
    results = [None] * len(rows)
    workers = max(1, min(len(rows), max(cfg["rpm"], 8), 256))

    def job(i):
        try:
            results[i] = process_row(cfg, client, rows[i], all_messages[i])
        except Exception as e:  # defensive: never lose a row
            sys.stderr.write("row %d: unexpected error: %s\n" % (i, e))
            results[i] = {
                "input": rows[i], "output": None,
                "result": {"passed": False if cfg["evaluation"] else None,
                           "extracted_answer": None, "attempts": 1},
                "meta": client._meta(None, None, 0),
            }

    if rows:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(job, range(len(rows))))

    with out_f:
        for r in results:
            out_f.write(json.dumps(r, ensure_ascii=False) + "\n")

    passed = failed = 0
    tp = tc = 0
    for r in results:
        metas = r["meta"] if isinstance(r["meta"], list) else [r["meta"]]
        for m in metas:
            tp += m.get("prompt_tokens", 0) or 0
            tc += m.get("completion_tokens", 0) or 0
        if r["output"] is None or r["result"]["passed"] is False:
            failed += 1
        elif r["result"]["passed"] is True or r["result"]["passed"] is None:
            passed += 1

    if stats.first_start is not None and stats.last_end is not None:
        elapsed = max(0.0, stats.last_end - stats.first_start)
    else:
        elapsed = 0.0
    throughput = (stats.api_calls / elapsed * 60) if elapsed > 0 else 0.0
    summary = {
        "total": len(rows),
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": tp,
        "total_completion_tokens": tc,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    }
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
