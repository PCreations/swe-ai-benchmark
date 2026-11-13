#!/usr/bin/env python3
"""rejector: run prompt tasks against an OpenAI-compatible chat API.

Usage:
    python rejector.py run --config task.yaml --input data.jsonl \
        --output results.jsonl [overrides]
"""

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

SCHEMES = ("greedy", "sample", "rejection")
EVAL_TYPES = ("exact_match", "contains", "regex")
EXTRACTS = ("last_number", "last_line", "full")
MAX_RETRIES = 3  # retries after the first failure => up to 4 HTTP calls
REQUEST_TIMEOUT = 300.0
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+")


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


def load_config(path, args):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}")
    data = _load_yaml_text(text)
    if not isinstance(data, dict) or not isinstance(data.get("task"), dict):
        raise ConfigError("config must contain a top-level 'task' mapping")
    task = data["task"]

    cfg = {}
    cfg["name"] = task.get("name")
    api_url = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["api_url"] = _str(api_url, "task.api_url").rstrip("/")
    model = args.model if args.model is not None else task.get("model")
    cfg["model"] = _str(model, "task.model")
    rpm = args.rpm if args.rpm is not None else task.get("rpm", 60)
    cfg["rpm"] = _num(rpm, "task.rpm", int, 0, strict=True)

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
    if scheme == "greedy":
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

    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection":
            raise ConfigError("scheme 'rejection' requires an 'evaluation' "
                              "section")
        cfg["evaluation"] = None
    else:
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
        else:
            pattern = ev.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise ConfigError("evaluation type 'regex' requires "
                                  "'pattern'")
            try:
                e["regex"] = re.compile(pattern)
            except re.error as err:
                raise ConfigError(f"invalid regex pattern {pattern!r}: {err}")
            e["pattern"] = pattern
            af = ev.get("answer_field")
            e["answer_field"] = af if isinstance(af, str) and af else None
        extract = ev.get("extract", "full")
        if extract is None:
            extract = "full"
        if extract not in EXTRACTS:
            raise ConfigError(f"invalid extract method {extract!r}; expected "
                              f"one of {', '.join(EXTRACTS)}")
        e["extract"] = extract
        cfg["evaluation"] = e

    of = task.get("output_field", "output")
    cfg["output_field"] = _str(of, "task.output_field")
    return cfg


# ------------------------------------------------------------------- input

def render(template, row, idx):
    if template is None:
        return None

    def sub(m):
        key = m.group(1)
        if key not in row:
            raise InputError(f"row {idx}: missing field '{key}' referenced "
                             f"by prompt template")
        v = row[key]
        return v if isinstance(v, str) else json.dumps(v) \
            if isinstance(v, (dict, list, bool)) or v is None else str(v)

    return PLACEHOLDER_RE.sub(sub, template)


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
        messages = []
        if system is not None:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})
        prepared.append((row, messages))
    return prepared


# -------------------------------------------------------------- evaluation

def extract(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        if not nums:
            return None
        return nums[-1].replace(",", "")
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
        if not passed and ev["extract"] == "last_number":
            passed = _numbers_equal(cand, gold)
        return passed, extracted
    if ev["type"] == "contains":
        gold = _as_text(row.get(ev["answer_field"]))
        return gold in text, extracted
    return ev["regex"].search(text) is not None, extracted


# ------------------------------------------------------------------ client

class RateLimiter:
    """Spaces request starts evenly at the configured requests-per-minute."""

    def __init__(self, rpm):
        self.interval = 60.0 / rpm
        self.lock = threading.Lock()
        self.next_time = None

    def acquire(self):
        with self.lock:
            now = time.monotonic()
            if self.next_time is None or self.next_time < now:
                self.next_time = now
            slot = self.next_time
            self.next_time = slot + self.interval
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
        self.url = cfg["api_url"] + "/v1/chat/completions"
        self.cfg = cfg
        self.stats = stats
        self.limiter = RateLimiter(cfg["rpm"])

    def _post(self, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=data, method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json"})
        self.limiter.acquire()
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
        self.stats.record(start, end)
        return status, body, err, (end - start)

    def complete(self, messages):
        """One logical attempt with 5xx retries. Returns (text, meta) or
        (None, None) if the request ultimately failed."""
        payload = {"model": self.cfg["model"], "messages": messages,
                   "temperature": self.cfg["temperature"],
                   "max_tokens": self.cfg["max_tokens"]}
        last_problem = None
        for attempt in range(MAX_RETRIES + 1):
            status, body, err, latency = self._post(payload)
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
                    text = choice.get("message", {}).get("content")
                    if text is None:
                        text = ""
                    usage = obj.get("usage") or {}
                    pt = int(usage.get("prompt_tokens") or 0)
                    ct = int(usage.get("completion_tokens") or 0)
                    tt = usage.get("total_tokens")
                    tt = int(tt) if tt is not None else pt + ct
                    self.stats.tokens(pt, ct)
                    meta = {"model": self.cfg["model"],
                            "prompt_tokens": pt,
                            "completion_tokens": ct,
                            "total_tokens": tt,
                            "latency_ms": int(round(latency * 1000)),
                            "finish_reason": choice.get("finish_reason")}
                    return text, meta
                except Exception as e:
                    last_problem = f"invalid response body: {e}"
            if not retryable:
                break
        print(f"warning: request failed after retries ({last_problem})",
              file=sys.stderr)
        return None, None


# --------------------------------------------------------------- execution

def process_row(cfg, client, row, messages):
    ev = cfg["evaluation"]
    field = cfg["output_field"]
    metas = []
    attempts = 0
    attempts_allowed = cfg["n"] if cfg["scheme"] == "rejection" else 1
    for _ in range(attempts_allowed):
        attempts += 1
        text, meta = client.complete(messages)
        if text is None:
            # request failed after retries: row fails
            break
        metas.append(meta)
        if ev is None:
            return _row(row, {field: text}, None, None, attempts, metas, cfg)
        passed, extracted = evaluate(ev, text, row)
        if passed or cfg["scheme"] != "rejection":
            return _row(row, {field: text}, passed, extracted, attempts,
                        metas, cfg)
    return _row(row, None, False, None, attempts, metas, cfg)


def _row(row, output, passed, extracted, attempts, metas, cfg):
    if cfg["scheme"] == "rejection" and attempts > 1:
        meta = metas
    else:
        meta = metas[0] if metas else None
    return {"input": row,
            "output": output,
            "result": {"passed": passed, "extracted_answer": extracted,
                       "attempts": attempts},
            "meta": meta}


def concurrency_for(rpm):
    # Enough workers that request starts are bounded by the rate limiter
    # rather than by waiting for responses (latency up to ~30s at the cap).
    return max(4, min(256, int(math.ceil(rpm / 2.0))))


def run(args):
    cfg = load_config(args.config, args)
    prepared = load_input(args.input, cfg)
    try:
        out = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        raise InputError(f"cannot open output file {args.output}: {e}")

    stats = Stats()
    client = Client(cfg, stats)
    results = [None] * len(prepared)
    workers = min(concurrency_for(cfg["rpm"]), max(1, len(prepared)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(process_row, cfg, client, row, msgs)
                   for row, msgs in prepared]
        with out:
            for i, fut in enumerate(futures):
                results[i] = fut.result()
                out.write(json.dumps(results[i], ensure_ascii=False) + "\n")
                out.flush()

    passed = sum(1 for r in results if r["output"] is not None and
                 r["result"]["passed"] is not False)
    failed = len(results) - passed
    if stats.first_start is not None and stats.last_end is not None:
        elapsed = stats.last_end - stats.first_start
    else:
        elapsed = 0.0
    elapsed_r = round(elapsed, 1)
    throughput = round(stats.api_calls / elapsed * 60, 1) if elapsed > 0 \
        else 0.0
    summary = {"total": len(results),
               "passed": passed,
               "failed": failed,
               "total_prompt_tokens": stats.prompt_tokens,
               "total_completion_tokens": stats.completion_tokens,
               "total_api_calls": stats.api_calls,
               "elapsed_seconds": elapsed_r,
               "throughput_rpm": throughput}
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
    r = sub.add_parser("run", help="run a task")
    r.add_argument("--config", required=True)
    r.add_argument("--input", required=True)
    r.add_argument("--output", required=True)
    r.add_argument("--api-url", dest="api_url")
    r.add_argument("--model")
    r.add_argument("--rpm", type=int)
    r.add_argument("--max-tokens", dest="max_tokens", type=int)
    r.add_argument("--scheme")
    r.add_argument("--temperature", type=float)
    r.add_argument("--n", type=int)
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
