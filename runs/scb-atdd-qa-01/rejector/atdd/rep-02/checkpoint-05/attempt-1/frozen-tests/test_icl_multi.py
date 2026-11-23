"""Acceptance tests for Part 3: in-context learning setups and multiple
solutions per input (list output format, rejection with max_attempts,
greedy setup cap, per-task solution summary)."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import (
    COMPLETION_TOKENS,
    ENTRY,
    PROMPT_TOKENS,
    REPO_ROOT,
    Result,
    write_jsonl,
)

SYSTEM = "Solve the math problem. Final answer after ####."

SETUP_A = {
    "name": "A",
    "examples": [
        {"input": {"question": "What is 2+2?"}, "output": "A-think 2+2=4\n#### 4"},
        {"input": {"question": "What is 3+2?"}, "output": "A-think 3+2=5\n#### 5"},
    ],
}
SETUP_B = {
    "name": "B",
    "examples": [
        {"input": {"question": "What is 1+1?"}, "output": "B-direct #### 2"},
        {"input": {"question": "What is 6+1?"}, "output": "B-direct #### 7"},
    ],
}
SETUP_C = {
    "name": "C",
    "examples": [
        {"input": {"question": "What is 9+0?"}, "output": "C-plain #### 9"},
    ],
}


# --------------------------------------------------------------------------- mock

def _last_user(body):
    users = [m for m in body.get("messages", []) if m.get("role") == "user"]
    return users[-1].get("content") if users else None


def setup_of(body):
    """Identify which ICL setup a request used from its assistant turns."""
    for m in body.get("messages", []):
        if m.get("role") == "assistant":
            c = m.get("content") or ""
            if c.startswith("A-"):
                return "A"
            if c.startswith("B-"):
                return "B"
            if c.startswith("C-"):
                return "C"
            if c.startswith("F-"):
                return "F"
    return None


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        self.counts = {}
        # callable(body, idx) -> str content or int HTTP status
        self.responder = lambda body, idx: "no answer"


def _handler(state):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                body = {}
            key = _last_user(body)
            with state.lock:
                state.requests.append(body)
                idx = state.counts.get(key, 0)
                state.counts[key] = idx + 1
            try:
                item = state.responder(body, idx)
            except Exception:
                item = 500
            if isinstance(item, int):
                self._send(item, {"error": {"message": "err"}})
                return
            self._send(200, {
                "id": "x",
                "object": "chat.completion",
                "model": body.get("model"),
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": item},
                    "finish_reason": "stop",
                }],
                "usage": {
                    "prompt_tokens": PROMPT_TOKENS,
                    "completion_tokens": COMPLETION_TOKENS,
                    "total_tokens": PROMPT_TOKENS + COMPLETION_TOKENS,
                },
            })

        def _send(self, status, obj):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return H


@pytest.fixture
def srv():
    state = State()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    state.url = "http://127.0.0.1:%d" % httpd.server_address[1]
    try:
        yield state
    finally:
        httpd.shutdown()
        httpd.server_close()


# --------------------------------------------------------------------------- helpers

def _env():
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


def run_args(args, timeout=50):
    cmd = [sys.executable, str(ENTRY), "run", *[str(a) for a in args]]
    proc = subprocess.run(
        cmd, cwd=str(REPO_ROOT), capture_output=True, text=True,
        timeout=timeout, stdin=subprocess.DEVNULL, env=_env(),
    )
    return proc


def task_cfg(url, scheme="greedy", icl=None, num_solutions=None, temperature=0.7,
             evaluation=True, **gen_extra):
    gen = {"scheme": scheme, "max_tokens": 64}
    if scheme != "greedy":
        gen["temperature"] = temperature
    gen.update(gen_extra)
    t = {
        "name": "math",
        "api_url": url,
        "model": "gpt-4",
        "rpm": 6000,
        "prompt": {"system": SYSTEM, "user": "Q: {question}"},
        "generation": gen,
        "output_field": "solution",
    }
    if evaluation:
        t["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}
    if icl is not None:
        t["icl"] = icl
    if num_solutions is not None:
        t["num_solutions"] = num_solutions
    return t


def run_single(tmp_path, task, rows, extra=(), cfg_dir=None):
    cfg_dir = Path(cfg_dir) if cfg_dir else tmp_path
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = cfg_dir / "task.yaml"
    cfg.write_text(json.dumps({"task": task}, indent=2), encoding="utf-8")
    inp = tmp_path / "input.jsonl"
    out = tmp_path / "output.jsonl"
    write_jsonl(inp, rows)
    proc = run_args(["--config", cfg, "--input", inp, "--output", out, *extra])
    return Result(proc, out)


ROW = {"question": "What is 15 + 27?", "answer": "42"}
ROW_USER = "Q: What is 15 + 27?"


def by_setup(mapping):
    """Responder answering based on the ICL setup used."""
    return lambda body, idx: mapping[setup_of(body)]


def check_list_meta(meta):
    assert isinstance(meta, dict)
    for k in ("model", "prompt_tokens", "completion_tokens", "total_tokens",
              "latency_ms", "finish_reason", "icl_setup", "evaluation_passed"):
        assert k in meta, k
    assert meta["model"] == "gpt-4"


# --------------------------------------------------------------------------- ICL prompt construction

def test_icl_messages_inserted_between_system_and_user(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    icl = {"setups": [SETUP_A], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 1
    msgs = [(m["role"], m["content"]) for m in srv.requests[0]["messages"]]
    assert msgs == [
        ("system", SYSTEM),
        ("user", "Q: What is 2+2?"),
        ("assistant", "A-think 2+2=4\n#### 4"),
        ("user", "Q: What is 3+2?"),
        ("assistant", "A-think 3+2=5\n#### 5"),
        ("user", ROW_USER),
    ]


def test_single_solution_icl_uses_list_format(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    icl = {"setups": [SETUP_A, SETUP_B], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl, num_solutions=1), [ROW])
    assert res.returncode == 0, res.stderr
    rows = res.rows
    assert len(rows) == 1
    rec = rows[0]
    assert rec["input"] == ROW
    assert rec["output"] == [{"solution": "#### 42", "icl_setup": "A"}]
    assert rec["result"]["passed"] == 1
    assert rec["result"]["failed"] == 0
    assert rec["result"]["attempts"] == 1
    assert isinstance(rec["meta"], list) and len(rec["meta"]) == 1
    check_list_meta(rec["meta"][0])
    assert rec["meta"][0]["icl_setup"] == "A"
    assert rec["meta"][0]["evaluation_passed"] is True


def test_icl_k_limits_examples_to_first_k(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    icl = {"setups": [SETUP_A], "strategy": "fixed", "k": 1}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW])
    assert res.returncode == 0, res.stderr
    msgs = [(m["role"], m["content"]) for m in srv.requests[0]["messages"]]
    assert msgs == [
        ("system", SYSTEM),
        ("user", "Q: What is 2+2?"),
        ("assistant", "A-think 2+2=4\n#### 4"),
        ("user", ROW_USER),
    ]


def test_icl_k_cli_override(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    icl = {"setups": [SETUP_A], "strategy": "fixed", "k": 2}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW], extra=["--icl-k", "1"])
    assert res.returncode == 0, res.stderr
    roles = [m["role"] for m in srv.requests[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_icl_file_setup_relative_to_config_dir(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    cfg_dir = tmp_path / "conf"
    (cfg_dir / "icl").mkdir(parents=True)
    (cfg_dir / "icl" / "ex.jsonl").write_text(
        json.dumps({"input": {"question": "What is 10 / 2?"}, "output": "F-10 divided by 2 is 5.\n#### 5"})
        + "\n\n"
        + json.dumps({"input": {"question": "What is 1 + 2?"}, "output": "F-#### 3"})
        + "\n",
        encoding="utf-8",
    )
    icl = {"setups": [{"name": "detailed", "file": "icl/ex.jsonl"}], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW], cfg_dir=cfg_dir)
    assert res.returncode == 0, res.stderr
    msgs = [(m["role"], m["content"]) for m in srv.requests[0]["messages"]]
    assert msgs == [
        ("system", SYSTEM),
        ("user", "Q: What is 10 / 2?"),
        ("assistant", "F-10 divided by 2 is 5.\n#### 5"),
        ("user", "Q: What is 1 + 2?"),
        ("assistant", "F-#### 3"),
        ("user", ROW_USER),
    ]
    assert res.rows[0]["output"] == [{"solution": "#### 42", "icl_setup": "detailed"}]


@pytest.mark.parametrize("content", [
    "not json at all\n",
    json.dumps({"input": {"question": "x"}}) + "\n",
    json.dumps({"output": "y"}) + "\n",
])
def test_icl_file_malformed_is_error_before_requests(tmp_path, srv, content):
    srv.responder = lambda b, i: "#### 42"
    cfg_dir = tmp_path / "conf"
    cfg_dir.mkdir()
    (cfg_dir / "bad.jsonl").write_text(
        json.dumps({"input": {"question": "ok"}, "output": "F-ok"}) + "\n" + content,
        encoding="utf-8",
    )
    icl = {"setups": [{"name": "bad", "file": "bad.jsonl"}], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW], cfg_dir=cfg_dir)
    assert res.returncode == 1
    assert srv.requests == []


def test_icl_setup_with_both_examples_and_file_is_error(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    (tmp_path / "ex.jsonl").write_text(
        json.dumps({"input": {"question": "ok"}, "output": "F-ok"}) + "\n", encoding="utf-8"
    )
    setup = dict(SETUP_A, file="ex.jsonl")
    icl = {"setups": [setup], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW])
    assert res.returncode != 0
    assert srv.requests == []


# --------------------------------------------------------------------------- strategies

def test_round_robin_cycles_setups_across_attempts(tmp_path, srv):
    srv.responder = by_setup({"A": "#### 1", "B": "#### 2", "C": "#### 3"})
    icl = {"setups": [SETUP_A, SETUP_B, SETUP_C], "strategy": "round_robin"}
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample", icl=icl, num_solutions=5), [ROW])
    assert res.returncode == 0, res.stderr
    assert [setup_of(b) for b in srv.requests] == ["A", "B", "C", "A", "B"]
    rec = res.rows[0]
    assert [o["icl_setup"] for o in rec["output"]] == ["A", "B", "C", "A", "B"]
    assert [o["solution"] for o in rec["output"]] == ["#### 1", "#### 2", "#### 3", "#### 1", "#### 2"]
    assert [m["icl_setup"] for m in rec["meta"]] == ["A", "B", "C", "A", "B"]
    assert rec["result"]["attempts"] == 5


def test_fixed_strategy_always_first_setup(tmp_path, srv):
    srv.responder = by_setup({"A": "#### 42", "B": "#### 42"})
    icl = {"setups": [SETUP_A, SETUP_B], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample", icl=icl, num_solutions=3), [ROW])
    assert res.returncode == 0, res.stderr
    assert [setup_of(b) for b in srv.requests] == ["A", "A", "A"]
    assert [o["icl_setup"] for o in res.rows[0]["output"]] == ["A", "A", "A"]


def test_icl_strategy_cli_override(tmp_path, srv):
    srv.responder = by_setup({"A": "#### 42", "B": "#### 42"})
    icl = {"setups": [SETUP_A, SETUP_B], "strategy": "round_robin"}
    res = run_single(
        tmp_path, task_cfg(srv.url, scheme="sample", icl=icl, num_solutions=3), [ROW],
        extra=["--icl-strategy", "fixed"],
    )
    assert res.returncode == 0, res.stderr
    assert [setup_of(b) for b in srv.requests] == ["A", "A", "A"]


def test_random_strategy_uses_declared_setups(tmp_path, srv):
    srv.responder = by_setup({"A": "#### 42", "B": "#### 41"})
    icl = {"setups": [SETUP_A, SETUP_B], "strategy": "random"}
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample", icl=icl, num_solutions=4), [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 4
    rec = res.rows[0]
    assert len(rec["output"]) == 4
    for o in rec["output"]:
        assert o["icl_setup"] in ("A", "B")
        assert o["solution"] == {"A": "#### 42", "B": "#### 41"}[o["icl_setup"]]
    assert sorted(setup_of(b) for b in srv.requests) == sorted(o["icl_setup"] for o in rec["output"])
    assert rec["result"]["passed"] == sum(1 for o in rec["output"] if o["icl_setup"] == "A")


# --------------------------------------------------------------------------- greedy

def test_greedy_icl_capped_by_number_of_setups(tmp_path, srv):
    srv.responder = by_setup({"A": "A says #### 42", "B": "B says #### 42"})
    icl = {"setups": [SETUP_A, SETUP_B], "strategy": "random"}
    res = run_single(tmp_path, task_cfg(srv.url, scheme="greedy", icl=icl, num_solutions=5), [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 2
    assert [setup_of(b) for b in srv.requests] == ["A", "B"]
    for b in srv.requests:
        assert b["temperature"] == 0
    rec = res.rows[0]
    assert rec["output"] == [
        {"solution": "A says #### 42", "icl_setup": "A"},
        {"solution": "B says #### 42", "icl_setup": "B"},
    ]
    assert rec["result"]["passed"] == 2
    assert rec["result"]["failed"] == 0
    assert rec["result"]["attempts"] == 2
    assert len(rec["meta"]) == 2
    assert [m["icl_setup"] for m in rec["meta"]] == ["A", "B"]
    assert [m["evaluation_passed"] for m in rec["meta"]] == [True, True]


# --------------------------------------------------------------------------- sample

def test_sample_without_icl_multiple_solutions_not_gated(tmp_path, srv):
    answers = ["#### 42", "#### 7", "#### 42"]
    srv.responder = lambda b, i: answers[min(i, 2)]
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample", num_solutions=3), [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 3
    for b in srv.requests:
        roles = [m["role"] for m in b["messages"]]
        assert roles == ["system", "user"]
        assert b["temperature"] == 0.7
    rec = res.rows[0]
    assert isinstance(rec["output"], list) and len(rec["output"]) == 3
    assert sorted(o["solution"] for o in rec["output"]) == sorted(answers)
    assert all(o["icl_setup"] is None for o in rec["output"])
    assert rec["result"]["passed"] == 2
    assert rec["result"]["failed"] == 1
    assert rec["result"]["attempts"] == 3
    assert len(rec["meta"]) == 3
    for m in rec["meta"]:
        check_list_meta(m)
        assert m["icl_setup"] is None
    assert sorted(m["evaluation_passed"] for m in rec["meta"]) == [False, True, True]


def test_num_solutions_cli_flag(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample"), [ROW], extra=["--num-solutions", "2"])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 2
    rec = res.rows[0]
    assert rec["output"] == [
        {"solution": "#### 42", "icl_setup": None},
        {"solution": "#### 42", "icl_setup": None},
    ]


def test_num_solutions_cli_overrides_config(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42"
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample", num_solutions=4), [ROW],
                     extra=["--num-solutions", "2"])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 2
    assert len(res.rows[0]["output"]) == 2


def test_no_evaluation_list_format(tmp_path, srv):
    script = ["plain answer", 400, 400]
    srv.responder = lambda b, i: script[min(i, 2)]
    res = run_single(tmp_path, task_cfg(srv.url, scheme="sample", num_solutions=3, evaluation=False), [ROW])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] == [{"solution": "plain answer", "icl_setup": None}]
    assert rec["result"]["passed"] == 1
    assert rec["result"]["failed"] == 2
    assert rec["result"]["attempts"] == 3
    assert len(rec["meta"]) == 3
    assert all(m["evaluation_passed"] is None for m in rec["meta"])


# --------------------------------------------------------------------------- rejection

def test_rejection_partial_result_respects_max_attempts(tmp_path, srv):
    # attempts 3 and 7 pass; everything else fails
    srv.responder = lambda b, i: "#### 42" if i in (2, 6) else "#### %d" % (100 + i)
    task = task_cfg(srv.url, scheme="rejection", num_solutions=5, n=5, max_attempts=10)
    res = run_single(tmp_path, task, [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 10
    rec = res.rows[0]
    assert rec["output"] == [
        {"solution": "#### 42", "icl_setup": None},
        {"solution": "#### 42", "icl_setup": None},
    ]
    assert rec["result"]["passed"] == 2
    assert rec["result"]["failed"] == 8
    assert rec["result"]["attempts"] == 10
    assert len(rec["meta"]) == 10
    assert [m["evaluation_passed"] for m in rec["meta"]] == [
        False, False, True, False, False, False, True, False, False, False
    ]
    assert res.summary["total_api_calls"] == 10


def test_rejection_stops_when_enough_solutions_collected(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42" if i % 2 == 1 else "#### 0"
    task = task_cfg(srv.url, scheme="rejection", num_solutions=2, max_attempts=20)
    res = run_single(tmp_path, task, [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 4
    rec = res.rows[0]
    assert len(rec["output"]) == 2
    assert rec["result"]["passed"] == 2
    assert rec["result"]["failed"] == 2
    assert rec["result"]["attempts"] == 4
    # every attempt uses the same prompt
    prompts = [json.dumps(b["messages"]) for b in srv.requests]
    assert len(set(prompts)) == 1


def test_rejection_default_max_attempts_is_three_times_num_solutions(tmp_path, srv):
    srv.responder = lambda b, i: "#### 0"
    task = task_cfg(srv.url, scheme="rejection", num_solutions=2, n=50)
    res = run_single(tmp_path, task, [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 6
    rec = res.rows[0]
    assert rec["output"] == []
    assert rec["result"]["passed"] == 0
    assert rec["result"]["failed"] == 6
    assert rec["result"]["attempts"] == 6


def test_rejection_with_icl_round_robin(tmp_path, srv):
    srv.responder = by_setup({"A": "A #### 1", "B": "B #### 42"})
    icl = {"setups": [SETUP_A, SETUP_B], "strategy": "round_robin"}
    task = task_cfg(srv.url, scheme="rejection", icl=icl, num_solutions=2, max_attempts=10)
    res = run_single(tmp_path, task, [ROW])
    assert res.returncode == 0, res.stderr
    assert [setup_of(b) for b in srv.requests] == ["A", "B", "A", "B"]
    rec = res.rows[0]
    assert rec["output"] == [
        {"solution": "B #### 42", "icl_setup": "B"},
        {"solution": "B #### 42", "icl_setup": "B"},
    ]
    assert rec["result"]["passed"] == 2
    assert rec["result"]["failed"] == 2
    assert rec["result"]["attempts"] == 4
    assert [m["icl_setup"] for m in rec["meta"]] == ["A", "B", "A", "B"]
    assert [m["evaluation_passed"] for m in rec["meta"]] == [False, True, False, True]


def test_rejection_single_solution_with_icl_applies_max_attempts(tmp_path, srv):
    srv.responder = lambda b, i: "#### 0"
    icl = {"setups": [SETUP_A], "strategy": "fixed"}
    task = task_cfg(srv.url, scheme="rejection", icl=icl, num_solutions=1, n=10, max_attempts=2)
    res = run_single(tmp_path, task, [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 2
    rec = res.rows[0]
    assert rec["output"] == []
    assert rec["result"]["attempts"] == 2
    assert rec["result"]["failed"] == 2
    assert rec["result"]["passed"] == 0


def test_legacy_single_solution_no_icl_ignores_max_attempts(tmp_path, srv):
    srv.responder = lambda b, i: "#### 42" if i == 3 else "#### 0"
    task = task_cfg(srv.url, scheme="rejection", num_solutions=1, n=5, max_attempts=2)
    res = run_single(tmp_path, task, [ROW])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 4
    rec = res.rows[0]
    assert rec["output"] == {"solution": "#### 42"}
    assert rec["result"]["passed"] is True
    assert rec["result"]["attempts"] == 4
    assert isinstance(rec["meta"], list) and len(rec["meta"]) == 4


# --------------------------------------------------------------------------- summary

def test_multi_task_summary_solution_counts(tmp_path, srv):
    rows = [
        {"question": "one", "answer": "1"},
        {"question": "two", "answer": "2"},
    ]

    def responder(body, idx):
        q = _last_user(body)
        if q == "Q: one":
            return "#### 1"  # always passes
        return "#### 2" if idx == 0 else "#### 9"  # passes once, then fails

    srv.responder = responder
    cfg = tmp_path / "multi.yaml"
    defaults = {"api_url": srv.url, "model": "gpt-4", "rpm": 6000, "num_solutions": 2,
                "generation": {"max_tokens": 64}}
    t = task_cfg(srv.url, scheme="rejection", max_attempts=4)
    for k in ("name", "api_url", "model", "rpm", "num_solutions"):
        t.pop(k, None)
    cfg.write_text(json.dumps({"defaults": defaults, "tasks": {"gsm": t}}), encoding="utf-8")
    write_jsonl(tmp_path / "gsm.jsonl", rows)
    out = tmp_path / "out"
    proc = run_args(["--config", cfg, "--input", "gsm=%s" % (tmp_path / "gsm.jsonl"), "--output", out])
    res = Result(proc, out / "gsm.jsonl")
    assert proc.returncode == 0, proc.stderr
    recs = res.rows
    assert len(recs[0]["output"]) == 2 and recs[0]["result"]["attempts"] == 2
    assert len(recs[1]["output"]) == 1 and recs[1]["result"]["attempts"] == 4
    ts = res.summary["tasks"]["gsm"]
    assert ts["total"] == 2
    assert ts["total_solutions"] == 3
    assert ts["avg_solutions_per_input"] == 1.5
    assert ts["total_api_calls"] == 6


def test_icl_file_invalid_json_reports_not_valid_json(tmp_path, srv):
    """QA round 1: an ICL file line that is not valid JSON must abort with
    exit code 1, before any request, and the error must say the line is
    'not valid JSON' (same wording as for invalid input lines)."""
    srv.responder = lambda b, i: "#### 42"
    cfg_dir = tmp_path / "conf"
    cfg_dir.mkdir()
    (cfg_dir / "bad_icl.jsonl").write_text(
        json.dumps({"input": {"question": "ok"}, "output": "F-ok"}) + "\n"
        + '{"input": {"question": "What is 10 / 2?"} "output": "#### 5"}\n',
        encoding="utf-8",
    )
    icl = {"setups": [{"name": "bad", "file": "bad_icl.jsonl"}], "strategy": "fixed"}
    res = run_single(tmp_path, task_cfg(srv.url, icl=icl), [ROW], cfg_dir=cfg_dir)
    assert res.returncode == 1
    assert srv.requests == []
    assert "not valid JSON" in res.stderr
    assert "bad_icl.jsonl" in res.stderr
    assert "line 2" in res.stderr
