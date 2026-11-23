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

SCHEMES = ("greedy", "sample", "rejection")
EVAL_TYPES = ("exact_match", "contains", "regex")
EXTRACTS = ("last_number", "last_line", "full")
MAX_RETRIES = 3
MAX_CONN_RETRIES = 8
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
NUMBER_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------------- YAML


def _load_yaml(text):
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ConfigError("invalid YAML: %s" % e)
    try:
        return json.loads(text)
    except ValueError:
        pass
    return _mini_yaml(text)


def _scalar(v):
    v = v.strip()
    if v == "" or v in ("null", "~", "Null", "NULL"):
        return None
    if v[0] in "\"'":
        if v[0] == '"':
            try:
                return json.loads(v)
            except ValueError:
                raise ConfigError("invalid quoted string: %s" % v)
        if v.endswith("'") and len(v) >= 2:
            return v[1:-1].replace("''", "'")
        raise ConfigError("invalid quoted string: %s" % v)
    if v in ("true", "True", "TRUE"):
        return True
    if v in ("false", "False", "FALSE"):
        return False
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    if " #" in v:
        return _scalar(v.split(" #", 1)[0])
    return v


def _mini_yaml(text):
    """Minimal block-mapping YAML parser (fallback when PyYAML is absent)."""
    root = {}
    stack = [(-1, root)]
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if ":" not in stripped:
            raise ConfigError("cannot parse config line %d" % lineno)
        key, _, val = stripped.partition(":")
        key = key.strip().strip("\"'")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if not stack:
            raise ConfigError("bad indentation at line %d" % lineno)
        parent = stack[-1][1]
        if val.strip() == "" or val.strip().startswith("#"):
            child = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _scalar(val)
    # empty mappings become None (as in YAML)
    def fix(d):
        for k, v in list(d.items()):
            if isinstance(v, dict):
                d[k] = fix(v) if v else None
        return d
    return fix(root)


# --------------------------------------------------------------------------- config


def _num(value, name, kind):
    if isinstance(value, bool):
        raise ConfigError("%s must be a number" % name)
    try:
        return kind(value)
    except (TypeError, ValueError):
        raise ConfigError("%s must be a %s, got %r" % (name, kind.__name__, value))


def load_config(path, args):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    data = _load_yaml(text)
    if not isinstance(data, dict) or not isinstance(data.get("task"), dict):
        raise ConfigError("config must contain a 'task' mapping")
    task = data["task"]

    cfg = {}
    cfg["name"] = task.get("name")
    cfg["api_url"] = args.api_url if args.api_url is not None else task.get("api_url")
    cfg["model"] = args.model if args.model is not None else task.get("model")
    rpm = args.rpm if args.rpm is not None else task.get("rpm", 60)
    cfg["rpm"] = _num(rpm, "rpm", int)
    if cfg["rpm"] <= 0:
        raise ConfigError("rpm must be > 0")
    if not cfg["api_url"] or not isinstance(cfg["api_url"], str):
        raise ConfigError("task.api_url is required")
    if not cfg["model"] or not isinstance(cfg["model"], str):
        raise ConfigError("task.model is required")

    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise ConfigError("task.prompt is required and must be a mapping")
    system = prompt.get("system")
    user = prompt.get("user")
    if user is None or not isinstance(user, str):
        raise ConfigError("task.prompt.user is required and must be a string")
    if system is not None and not isinstance(system, str):
        raise ConfigError("task.prompt.system must be a string")
    cfg["system"] = system
    cfg["user"] = user

    gen = task.get("generation") or {}
    if not isinstance(gen, dict):
        raise ConfigError("task.generation must be a mapping")
    scheme = args.scheme if args.scheme is not None else gen.get("scheme", "greedy")
    if scheme not in SCHEMES:
        raise ConfigError(
            "generation.scheme must be one of %s, got %r" % (", ".join(SCHEMES), scheme)
        )
    cfg["scheme"] = scheme
    temp = args.temperature if args.temperature is not None else gen.get("temperature")
    max_tokens = args.max_tokens if args.max_tokens is not None else gen.get("max_tokens", 512)
    cfg["max_tokens"] = _num(max_tokens, "max_tokens", int)
    if cfg["max_tokens"] <= 0:
        raise ConfigError("max_tokens must be > 0")
    n = args.n if args.n is not None else gen.get("n", 1)
    n = _num(n if n is not None else 1, "n", int)

    if scheme == "greedy":
        cfg["temperature"] = 0.0
        cfg["n"] = 1
    else:
        if temp is None:
            raise ConfigError("generation.temperature is required and must be > 0 for scheme %r" % scheme)
        temp = _num(temp, "temperature", float)
        if not temp > 0:
            raise ConfigError("generation.temperature must be > 0 for scheme %r, got %s" % (scheme, temp))
        cfg["temperature"] = temp
        if scheme == "rejection":
            if n < 1:
                raise ConfigError("generation.n must be >= 1 for rejection, got %d" % n)
            cfg["n"] = n
        else:
            cfg["n"] = 1

    ev = task.get("evaluation")
    if ev is None:
        if scheme == "rejection":
            raise ConfigError("evaluation is required for scheme 'rejection'")
        cfg["evaluation"] = None
    else:
        if not isinstance(ev, dict):
            raise ConfigError("task.evaluation must be a mapping")
        etype = ev.get("type")
        if etype not in EVAL_TYPES:
            raise ConfigError(
                "evaluation.type must be one of %s, got %r" % (", ".join(EVAL_TYPES), etype)
            )
        extract = ev.get("extract", "full")
        if extract is None:
            extract = "full"
        if extract not in EXTRACTS:
            raise ConfigError(
                "evaluation.extract must be one of %s, got %r" % (", ".join(EXTRACTS), extract)
            )
        e = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
        if etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not af or not isinstance(af, str):
                raise ConfigError("evaluation.answer_field is required for type %r" % etype)
            e["answer_field"] = af
        else:
            pat = ev.get("pattern")
            if not pat or not isinstance(pat, str):
                raise ConfigError("evaluation.pattern is required for type 'regex'")
            try:
                e["regex"] = re.compile(pat)
            except re.error as err:
                raise ConfigError("evaluation.pattern is not a valid regex: %s" % err)
            e["pattern"] = pat
        cfg["evaluation"] = e

    of = task.get("output_field", "output")
    if not of or not isinstance(of, str):
        raise ConfigError("task.output_field must be a non-empty string")
    cfg["output_field"] = of
    return cfg


# --------------------------------------------------------------------------- input


def load_input(path, cfg):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise ConfigError("cannot read input file %s: %s" % (path, e))
    rows = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as e:
            raise ConfigError("input line %d is not valid JSON: %s" % (lineno, e))
        if not isinstance(row, dict):
            raise ConfigError("input line %d must be a JSON object" % lineno)
        rows.append(row)

    templates = [cfg["user"]] + ([cfg["system"]] if cfg["system"] else [])
    fields = []
    for t in templates:
        for name in PLACEHOLDER_RE.findall(t):
            if name not in fields:
                fields.append(name)
    ev = cfg["evaluation"]
    for idx, row in enumerate(rows):
        for name in fields:
            if name not in row:
                raise ConfigError(
                    "row %d: missing field '%s' referenced by prompt template" % (idx, name)
                )
        if ev and ev["answer_field"] and ev["answer_field"] not in row:
            raise ConfigError(
                "row %d: missing answer field '%s'" % (idx, ev["answer_field"])
            )
    return rows


def render(template, row):
    def repl(m):
        v = row[m.group(1)]
        return v if isinstance(v, str) else json.dumps(v) if not isinstance(v, (int, float)) else str(v)
    return PLACEHOLDER_RE.sub(repl, template)


# --------------------------------------------------------------------------- evaluation


def extract(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        return nums[-1].replace(",", "") if nums else None
    if method == "last_line":
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        return lines[-1] if lines else None
    return text


def _as_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    return str(v)


def _numeq(a, b):
    try:
        return float(a.replace(",", "")) == float(b.replace(",", ""))
    except (ValueError, AttributeError):
        return False


def evaluate(text, row, ev):
    """Return (passed, extracted_answer)."""
    extracted = extract(text, ev["extract"])
    if ev["type"] == "exact_match":
        expected = _as_str(row[ev["answer_field"]]).strip()
        if extracted is None:
            return False, None
        got = extracted.strip()
        passed = got == expected or (ev["extract"] == "last_number" and _numeq(got, expected))
        return passed, extracted
    if ev["type"] == "contains":
        expected = _as_str(row[ev["answer_field"]])
        return expected in text, extracted
    # regex
    target = extracted if extracted is not None else ""
    return ev["regex"].search(target) is not None, extracted


# --------------------------------------------------------------------------- client


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = 0
        self.first_start = None
        self.last_end = None

    def started(self, t):
        with self.lock:
            if self.first_start is None or t < self.first_start:
                self.first_start = t

    def pace(self, interval):
        """Space out request starts slightly (never slower than 2x rpm)."""
        with self.lock:
            now = time.monotonic()
            slot = max(now, getattr(self, "_next_slot", now))
            self._next_slot = slot + interval
        delay = slot - now
        if delay > 0:
            time.sleep(delay)

    def counted(self):
        with self.lock:
            self.calls += 1

    def ended(self, t):
        with self.lock:
            if self.last_end is None or t > self.last_end:
                self.last_end = t


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call_api(cfg, messages, stats):
    """Perform one logical call with retries. Returns (ok, content, meta)."""
    url = cfg["api_url"].rstrip("/") + "/v1/chat/completions"
    body = json.dumps(
        {
            "model": cfg["model"],
            "messages": messages,
            "temperature": cfg["temperature"],
            "max_tokens": cfg["max_tokens"],
        }
    ).encode("utf-8")
    meta = None
    attempt = 0  # HTTP-level (5xx) retries
    conn_failures = 0  # connection-level failures (no HTTP response received)
    while True:
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        stats.pace(min(30.0 / cfg["rpm"], 0.05))
        t0 = time.monotonic()
        stats.started(t0)
        status = None
        payload = None
        try:
            with _OPENER.open(req, timeout=300) as resp:
                status = resp.status
                payload = resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                e.read()
            except Exception:
                pass
        except Exception:
            status = None  # connection error: no HTTP response received
        t1 = time.monotonic()
        stats.ended(t1)
        if status is not None:
            stats.counted()
        latency = int(round((t1 - t0) * 1000))
        meta = {
            "model": cfg["model"],
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "latency_ms": latency,
            "finish_reason": None,
        }
        if status is not None and 200 <= status < 300:
            try:
                data = json.loads(payload.decode("utf-8"))
                choice = data["choices"][0]
                content = choice["message"]["content"] or ""
                usage = data.get("usage") or {}
                meta["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
                meta["completion_tokens"] = int(usage.get("completion_tokens") or 0)
                meta["total_tokens"] = int(
                    usage.get("total_tokens") or meta["prompt_tokens"] + meta["completion_tokens"]
                )
                meta["finish_reason"] = choice.get("finish_reason")
                return True, content, meta
            except Exception:
                return False, None, meta
        if status is None:
            # Connection refused/reset (e.g. server accept backlog full):
            # nothing reached the server, so retry without counting a call.
            if conn_failures >= MAX_CONN_RETRIES:
                return False, None, meta
            time.sleep(min(0.05 * (2 ** conn_failures), 1.0))
            conn_failures += 1
            continue
        attempt += 1  # number of 5xx (or other HTTP error) failures so far
        # "After the third failure, treat that row as failed": at most
        # MAX_RETRIES HTTP requests in total for a failing call.
        if status < 500 or attempt >= MAX_RETRIES:
            return False, None, meta
        time.sleep(min(0.1 * (2 ** (attempt - 1)), 1.0))


def process_row(cfg, row, stats):
    messages = []
    if cfg["system"] is not None:
        messages.append({"role": "system", "content": render(cfg["system"], row)})
    messages.append({"role": "user", "content": render(cfg["user"], row)})
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    metas = []
    attempts = cfg["n"] if cfg["scheme"] == "rejection" else 1
    output = None
    passed = None if ev is None else False
    extracted = None
    used = 0
    for _ in range(attempts):
        used += 1
        ok, content, meta = call_api(cfg, messages, stats)
        metas.append(meta)
        if not ok:
            continue
        if ev is None:
            output = {of: content}
            passed = None
            break
        p, x = evaluate(content, row, ev)
        if cfg["scheme"] != "rejection" or p:
            output = {of: content}
            passed = p
            extracted = x
            break
    if output is None and ev is None:
        passed = None
    rec = {
        "input": row,
        "output": output,
        "result": {"passed": passed, "extracted_answer": extracted, "attempts": used},
        "meta": metas[0] if len(metas) == 1 else metas,
    }
    usage = (
        sum(m["prompt_tokens"] for m in metas),
        sum(m["completion_tokens"] for m in metas),
    )
    return rec, usage


# --------------------------------------------------------------------------- main


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("error: %s\n" % message)
        sys.exit(1)


def build_parser():
    p = _Parser(prog="rejector.py")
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


def run(args):
    cfg = load_config(args.config, args)
    rows = load_input(args.input, cfg)
    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        raise ConfigError("cannot open output file %s: %s" % (args.output, e))

    stats = Stats()
    workers = max(8, min(256, cfg["rpm"] // 2))
    workers = max(1, min(workers, len(rows))) if rows else 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(process_row, cfg, row, stats) for row in rows]
        results = [f.result() for f in futures]

    passed = 0
    pt = ct = 0
    with out_f:
        for rec, (p, c) in results:
            out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            pt += p
            ct += c
            r = rec["result"]["passed"]
            if r is True or (r is None and rec["output"] is not None):
                passed += 1

    if stats.first_start is not None and stats.last_end is not None:
        elapsed_raw = max(stats.last_end - stats.first_start, 0.0)
    else:
        elapsed_raw = 0.0
    elapsed = round(elapsed_raw, 1)
    throughput = round(stats.calls / elapsed * 60, 1) if elapsed > 0 else 0.0
    summary = {
        "total": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": stats.calls,
        "elapsed_seconds": elapsed,
        "throughput_rpm": throughput,
    }
    print(json.dumps(summary))
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except ConfigError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
