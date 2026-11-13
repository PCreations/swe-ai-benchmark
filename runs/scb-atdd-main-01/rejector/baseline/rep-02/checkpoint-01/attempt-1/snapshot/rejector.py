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


def load_config(path, args):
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

    if not isinstance(raw, dict) or not isinstance(raw.get("task"), dict):
        raise UserError("config must contain a top-level 'task' mapping")
    task = raw["task"]

    gen = task.get("generation") or {}
    if not isinstance(gen, dict):
        raise UserError("task.generation must be a mapping")
    prompt = task.get("prompt")
    if not isinstance(prompt, dict):
        raise UserError("task.prompt must be a mapping with 'user' (and optional 'system')")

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
        "evaluation": task.get("evaluation"),
        "output_field": task.get("output_field", "output"),
    }

    # CLI overrides
    for key in ("api_url", "model", "rpm", "max_tokens", "scheme", "temperature", "n"):
        val = getattr(args, key)
        if val is not None:
            cfg[key] = val

    # Validation
    if not isinstance(cfg["api_url"], str) or not cfg["api_url"].strip():
        raise UserError("task.api_url is required and must be a non-empty string")
    cfg["api_url"] = cfg["api_url"].strip().rstrip("/")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise UserError("task.model is required and must be a non-empty string")
    if not _is_int(cfg["rpm"]) or cfg["rpm"] <= 0:
        raise UserError("task.rpm must be a positive integer (got %r)" % (cfg["rpm"],))
    if not isinstance(cfg["user"], str):
        raise UserError("task.prompt.user is required and must be a string")
    if cfg["system"] is not None and not isinstance(cfg["system"], str):
        raise UserError("task.prompt.system must be a string")
    if not isinstance(cfg["output_field"], str) or not cfg["output_field"]:
        raise UserError("task.output_field must be a non-empty string")

    scheme = cfg["scheme"]
    if scheme not in SCHEMES:
        raise UserError("generation.scheme must be one of %s (got %r)" % (", ".join(SCHEMES), scheme))
    if not _is_int(cfg["max_tokens"]) or cfg["max_tokens"] <= 0:
        raise UserError("generation.max_tokens must be a positive integer (got %r)" % (cfg["max_tokens"],))

    temp = cfg["temperature"]
    if temp is not None and not _is_num(temp):
        raise UserError("generation.temperature must be a number (got %r)" % (temp,))
    if scheme == "greedy":
        cfg["temperature"] = 0.0
        cfg["n"] = 1
    else:
        if temp is None:
            temp = 1.0
        temp = float(temp)
        if not math.isfinite(temp) or temp <= 0:
            raise UserError("generation.temperature must be > 0 for scheme '%s' (got %r)" % (scheme, temp))
        cfg["temperature"] = temp
        if scheme == "sample":
            cfg["n"] = 1
        else:
            if not _is_int(cfg["n"]) or cfg["n"] < 1:
                raise UserError("generation.n must be a positive integer for rejection (got %r)" % (cfg["n"],))

    ev = cfg["evaluation"]
    if ev is None:
        if scheme == "rejection":
            raise UserError("task.evaluation is required for scheme 'rejection'")
    else:
        if not isinstance(ev, dict):
            raise UserError("task.evaluation must be a mapping")
        etype = ev.get("type")
        if etype not in EVAL_TYPES:
            raise UserError("evaluation.type must be one of %s (got %r)" % (", ".join(EVAL_TYPES), etype))
        extract = ev.get("extract", "full")
        if extract not in EXTRACTS:
            raise UserError("evaluation.extract must be one of %s (got %r)" % (", ".join(EXTRACTS), extract))
        parsed = {"type": etype, "extract": extract, "answer_field": None, "pattern": None}
        if etype in ("exact_match", "contains"):
            af = ev.get("answer_field")
            if not isinstance(af, str) or not af:
                raise UserError("evaluation.answer_field is required for type '%s'" % etype)
            parsed["answer_field"] = af
        else:
            pat = ev.get("pattern")
            if not isinstance(pat, str) or not pat:
                raise UserError("evaluation.pattern is required for type 'regex'")
            try:
                parsed["pattern"] = re.compile(pat)
            except re.error as e:
                raise UserError("evaluation.pattern is not a valid regex: %s" % e)
            af = ev.get("answer_field")
            if isinstance(af, str) and af:
                parsed["answer_field"] = af
        cfg["evaluation"] = parsed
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


def render(template, row, idx):
    def repl(m):
        key = m.group(1)
        if key not in row:
            raise UserError("row %d: missing field '%s' referenced by prompt template" % (idx, key))
        return _stringify(row[key])
    return PLACEHOLDER_RE.sub(repl, template)


def build_messages(cfg, rows):
    all_msgs = []
    ev = cfg["evaluation"]
    for idx, row in enumerate(rows):
        msgs = []
        if cfg["system"] is not None:
            msgs.append({"role": "system", "content": render(cfg["system"], row, idx)})
        msgs.append({"role": "user", "content": render(cfg["user"], row, idx)})
        if ev and ev["answer_field"] and ev["type"] != "regex" and ev["answer_field"] not in row:
            raise UserError("row %d: missing field '%s' (evaluation.answer_field)" % (idx, ev["answer_field"]))
        all_msgs.append(msgs)
    return all_msgs


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def extract_answer(text, method):
    if method == "last_number":
        nums = NUMBER_RE.findall(text)
        if not nums:
            return None
        return nums[-1].replace(",", "")
    if method == "last_line":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else None
    return text


def _to_number(s):
    try:
        return float(str(s).strip().replace(",", ""))
    except (ValueError, TypeError):
        return None


def evaluate(ev, text, row):
    """Return (passed, extracted_answer)."""
    if ev is None:
        return None, None
    if ev["type"] == "regex":
        m = ev["pattern"].search(text)
        if not m:
            return False, None
        extracted = m.group(1) if m.re.groups and m.group(1) is not None else m.group(0)
        return True, extracted

    expected = row.get(ev["answer_field"])
    exp_str = _stringify(expected).strip() if expected is not None else ""
    extracted = extract_answer(text, ev["extract"])

    if ev["type"] == "contains":
        target = extracted if extracted is not None else ""
        return (exp_str in target), extracted

    # exact_match
    if extracted is None:
        return False, None
    if ev["extract"] == "last_number":
        got = _to_number(extracted)
        want = _to_number(exp_str)
        if want is None:
            exp_num = extract_answer(exp_str, "last_number")
            want = _to_number(exp_num) if exp_num is not None else None
        if got is not None and want is not None:
            return math.isclose(got, want, rel_tol=1e-9, abs_tol=1e-9), extracted
        return extracted.strip() == exp_str, extracted
    return extracted.strip() == exp_str, extracted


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


def call_api(cfg, messages, stats):
    """Perform one logical generation with retries.

    Returns dict with keys: ok, text, meta.
    """
    url = cfg["api_url"] + "/v1/chat/completions"
    body = json.dumps({
        "model": cfg["model"],
        "messages": messages,
        "temperature": cfg["temperature"],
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
                "model": data.get("model") or cfg["model"],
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
            "model": cfg["model"],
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


def process_row(cfg, row, messages, stats):
    ev = cfg["evaluation"]
    of = cfg["output_field"]
    if cfg["scheme"] != "rejection":
        res = call_api(cfg, messages, stats)
        if not res["ok"]:
            return {
                "input": row, "output": None,
                "result": {"passed": False, "extracted_answer": None, "attempts": 1},
                "meta": res["meta"],
            }
        passed, extracted = evaluate(ev, res["text"], row)
        return {
            "input": row, "output": {of: res["text"]},
            "result": {"passed": passed, "extracted_answer": extracted, "attempts": 1},
            "meta": res["meta"],
        }

    metas = []
    output = None
    passed = False
    extracted = None
    for _ in range(cfg["n"]):
        res = call_api(cfg, messages, stats)
        metas.append(res["meta"])
        if not res["ok"]:
            # Request failed after all retries: the row is failed.
            break
        p, x = evaluate(ev, res["text"], row)
        if p:
            output = {of: res["text"]}
            passed = True
            extracted = x
            break
    return {
        "input": row, "output": output,
        "result": {"passed": passed, "extracted_answer": extracted, "attempts": len(metas)},
        "meta": metas[0] if len(metas) == 1 else metas,
    }


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def cmd_run(args):
    cfg = load_config(args.config, args)
    rows = load_input(args.input)
    all_msgs = build_messages(cfg, rows)

    try:
        out_f = open(args.output, "w", encoding="utf-8")
    except OSError as e:
        raise UserError("cannot open output file %s: %s" % (args.output, e))

    stats = Stats()
    # The server queues requests; keep roughly the per-minute budget in flight
    # so its capacity is never idle.
    workers = max(1, min(len(rows) or 1, cfg["rpm"], 256))
    results = [None] * len(rows)
    with out_f:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(process_row, cfg, rows[i], all_msgs[i], stats)
                       for i in range(len(rows))]
            for i, fut in enumerate(futures):
                results[i] = fut.result()
                out_f.write(json.dumps(results[i], ensure_ascii=False) + "\n")
            out_f.flush()

    passed = sum(1 for r in results
                 if r["output"] is not None and r["result"]["passed"] is not False)
    failed = len(results) - passed
    pt = ct = 0
    for r in results:
        metas = r["meta"] if isinstance(r["meta"], list) else [r["meta"]]
        for m in metas:
            if m:
                pt += m.get("prompt_tokens") or 0
                ct += m.get("completion_tokens") or 0
    if stats.first_start is not None and stats.last_end is not None:
        elapsed = max(0.0, stats.last_end - stats.first_start)
    else:
        elapsed = 0.0
    throughput = (stats.api_calls / elapsed * 60.0) if elapsed > 0 else 0.0
    summary = {
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "total_prompt_tokens": pt,
        "total_completion_tokens": ct,
        "total_api_calls": stats.api_calls,
        "elapsed_seconds": round(elapsed, 1),
        "throughput_rpm": round(throughput, 1),
    }
    print(json.dumps(summary))
    return 0


def main(argv=None):
    parser = ArgParser(prog="rejector")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run a task")
    run.error = parser.error
    run.add_argument("--config", required=True)
    run.add_argument("--input", required=True)
    run.add_argument("--output", required=True)
    run.add_argument("--api-url", dest="api_url")
    run.add_argument("--model")
    run.add_argument("--rpm", type=int)
    run.add_argument("--max-tokens", dest="max_tokens", type=int)
    run.add_argument("--scheme", choices=SCHEMES)
    run.add_argument("--temperature", type=float)
    run.add_argument("--n", type=int)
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
