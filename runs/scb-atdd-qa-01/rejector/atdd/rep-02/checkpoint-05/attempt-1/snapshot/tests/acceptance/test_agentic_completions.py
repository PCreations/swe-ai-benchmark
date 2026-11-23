"""Acceptance tests for Part 4: agentic generation (tool-calling loop) and
completions mode with built-in chat templates."""
import json
import os
import shlex
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import ENTRY, REPO_ROOT, Result, write_jsonl

PT = 13
CT = 5

SYSTEM = "You are a data analysis assistant. Use the provided tools to look up data and answer questions."

LOOKUP_TOOL = {
    "name": "lookup",
    "description": "Look up a value in the database by key",
    "parameters": {
        "type": "object",
        "properties": {
            "key": {"type": "string", "description": "The database key to look up"}
        },
        "required": ["key"],
    },
    "handler": {
        "type": "static_map",
        "mapping": {"revenue_q1": "1250000", "revenue_q2": "1480000", "employees": "142"},
        "default": "KEY_NOT_FOUND",
    },
}

CALC_TOOL = {
    "name": "calculate",
    "description": "Evaluate a mathematical expression",
    "parameters": {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "description": "The math expression to evaluate"}
        },
        "required": ["expression"],
    },
    "handler": {"type": "echo"},
}


# --------------------------------------------------------------------------- mock server

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # (path, body)
        self.inflight = 0
        self.max_inflight = 0
        self.gate = None  # optional threading.Barrier-like hook
        # responder(path, body) -> dict:
        #   chat: {"content": str|None, "tool_calls": [...]}
        #   completions: {"text": str}
        self.responder = lambda path, body: {"content": "nothing", "text": "nothing"}

    def bodies(self, path_suffix=None):
        with self.lock:
            return [b for p, b in self.requests if path_suffix is None or p.rstrip("/").endswith(path_suffix)]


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
            path = self.path.rstrip("/")
            with state.lock:
                state.requests.append((path, body))
                state.inflight += 1
                state.max_inflight = max(state.max_inflight, state.inflight)
            try:
                if state.gate is not None:
                    state.gate(path, body)
                try:
                    item = state.responder(path, body)
                except Exception:
                    item = 500
                if isinstance(item, int):
                    self._send(item, {"error": {"message": "err"}})
                    return
                usage = {"prompt_tokens": PT, "completion_tokens": CT, "total_tokens": PT + CT}
                if path == "/v1/chat/completions":
                    msg = {"role": "assistant", "content": item.get("content")}
                    fr = "stop"
                    if item.get("tool_calls"):
                        msg["tool_calls"] = item["tool_calls"]
                        fr = "tool_calls"
                    self._send(200, {
                        "id": "x", "object": "chat.completion", "model": body.get("model"),
                        "choices": [{"index": 0, "message": msg, "finish_reason": fr}],
                        "usage": usage,
                    })
                elif path == "/v1/completions":
                    self._send(200, {
                        "id": "x", "object": "text_completion", "model": body.get("model"),
                        "choices": [{"index": 0, "text": item.get("text"), "finish_reason": "stop"}],
                        "usage": usage,
                    })
                else:
                    self._send(404, {"error": "not found"})
            finally:
                with state.lock:
                    state.inflight -= 1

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


def run_config(tmp_path, config, rows, extra=(), timeout=50):
    cfg = tmp_path / "task.yaml"
    cfg.write_text(json.dumps(config, indent=2), encoding="utf-8")
    inp = tmp_path / "input.jsonl"
    out = tmp_path / "output.jsonl"
    write_jsonl(inp, rows)
    cmd = [sys.executable, str(ENTRY), "run", "--config", str(cfg), "--input", str(inp),
           "--output", str(out), *[str(a) for a in extra]]
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL, env=_env())
    return Result(proc, out)


def agentic_task(url, tools, max_iterations=10, evaluation=True, **extra):
    t = {
        "name": "data_lookup",
        "api_url": url,
        "model": "gpt-4",
        "rpm": 6000,
        "prompt": {"system": SYSTEM, "user": "{question}"},
        "generation": {
            "scheme": "agentic",
            "max_iterations": max_iterations,
            "temperature": 0.0,
            "max_tokens": 512,
        },
        "output_field": "answer",
        "tools": tools,
    }
    if evaluation:
        t["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}
    t.update(extra)
    return t


def plain_task(url, **extra):
    t = {
        "name": "math",
        "api_url": url,
        "model": "meta-llama/llama-3-70b",
        "rpm": 6000,
        "prompt": {"system": "SYS PROMPT", "user": "Q: {question}"},
        "generation": {"scheme": "greedy", "max_tokens": 64},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }
    t.update(extra)
    return t


def tc(call_id, name, args):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def last_user(body):
    users = [m for m in body.get("messages", []) if m.get("role") == "user"]
    return users[-1].get("content") if users else None


def tool_msgs(body):
    return [m for m in body.get("messages", []) if m.get("role") == "tool"]


def chat_script(steps_by_question):
    """Responder: picks step by number of assistant tool-call turns already in
    the conversation (deterministic, independent of request order)."""
    def responder(path, body):
        steps = steps_by_question[last_user(body)]
        done = sum(1 for m in body.get("messages", [])
                   if m.get("role") == "assistant" and m.get("tool_calls"))
        return steps[min(done, len(steps) - 1)]
    return responder


# --------------------------------------------------------------------------- agentic (chat)

def test_agentic_simple_lookup_chat(tmp_path, srv):
    q = "How many employees does the company have?"
    srv.responder = chat_script({q: [
        {"content": None, "tool_calls": [tc("call_1", "lookup", {"key": "employees"})]},
        {"content": "The company has 142 employees."},
    ]})
    row = {"question": q, "answer": "142"}
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL])}, [row])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["input"] == row
    assert rec["output"] == {"answer": "The company has 142 employees."}
    r = rec["result"]
    assert r["passed"] is True
    assert r["extracted_answer"] == "142"
    assert r["iterations"] == 2
    assert r["tool_calls"] == [
        {"iteration": 1, "tool": "lookup", "args": {"key": "employees"}, "result": "142"}
    ]
    m = rec["meta"]
    assert m["finish_reason"] == "stop"
    assert m["total_prompt_tokens"] == 2 * PT
    assert m["total_completion_tokens"] == 2 * CT
    assert m["total_tokens"] == 2 * (PT + CT)
    assert isinstance(m["latency_ms"], (int, float)) and m["latency_ms"] >= 0
    det = m["iterations_detail"]
    assert len(det) == 2
    assert [d["finish_reason"] for d in det] == ["tool_calls", "stop"]
    for d in det:
        assert d["prompt_tokens"] == PT
        assert d["completion_tokens"] == CT
        assert d["total_tokens"] == PT + CT
        assert isinstance(d["latency_ms"], (int, float))
    assert res.summary["total_api_calls"] == 2
    assert res.summary["passed"] == 1


def test_agentic_chat_request_includes_tools_and_conversation(tmp_path, srv):
    q = "How many employees?"
    srv.responder = chat_script({q: [
        {"content": None, "tool_calls": [tc("call_abc123", "lookup", {"key": "employees"})]},
        {"content": "142"},
    ]})
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL, CALC_TOOL])},
                     [{"question": q, "answer": "142"}])
    assert res.returncode == 0, res.stderr
    bodies = srv.bodies("/v1/chat/completions")
    assert len(bodies) == 2
    first, second = bodies
    # tools sent natively in chat mode
    tools = first["tools"]
    names = [t["function"]["name"] for t in tools]
    assert names == ["lookup", "calculate"]
    for t in tools:
        assert t["type"] == "function"
        assert "handler" not in t["function"] and "handler" not in t
    assert tools[0]["function"]["description"] == LOOKUP_TOOL["description"]
    assert tools[0]["function"]["parameters"] == LOOKUP_TOOL["parameters"]
    assert "tools" in second
    # initial conversation
    assert [(m["role"], m["content"]) for m in first["messages"]] == [("system", SYSTEM), ("user", q)]
    # second request: assistant tool-call message then tool result message
    msgs = second["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool"]
    assert msgs[2]["tool_calls"][0]["id"] == "call_abc123"
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "lookup"
    assert msgs[3]["tool_call_id"] == "call_abc123"
    assert msgs[3]["content"] == "142"


def test_agentic_multiple_tool_calls_per_iteration_and_echo(tmp_path, srv):
    q = "What is the total revenue for Q1 and Q2?"
    srv.responder = chat_script({q: [
        {"content": None, "tool_calls": [
            tc("c1", "lookup", {"key": "revenue_q1"}),
            tc("c2", "lookup", {"key": "revenue_q2"}),
        ]},
        {"content": None, "tool_calls": [tc("c3", "calculate", {"expression": "1250000 + 1480000"})]},
        {"content": "The total revenue for Q1 and Q2 is 2730000."},
    ]})
    row = {"question": q, "answer": "2730000"}
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL, CALC_TOOL])}, [row])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    r = rec["result"]
    assert r["passed"] is True
    assert r["iterations"] == 3
    calls = r["tool_calls"]
    assert [(c["iteration"], c["tool"], c["args"]) for c in calls] == [
        (1, "lookup", {"key": "revenue_q1"}),
        (1, "lookup", {"key": "revenue_q2"}),
        (2, "calculate", {"expression": "1250000 + 1480000"}),
    ]
    assert calls[0]["result"] == "1250000"
    assert calls[1]["result"] == "1480000"
    assert json.loads(calls[2]["result"]) == {"expression": "1250000 + 1480000"}
    # second request carries both tool results
    bodies = srv.bodies("/v1/chat/completions")
    assert len(bodies) == 3
    tm = tool_msgs(bodies[1])
    assert [(m["tool_call_id"], m["content"]) for m in tm] == [("c1", "1250000"), ("c2", "1480000")]
    assert len(rec["meta"]["iterations_detail"]) == 3
    assert res.summary["total_api_calls"] == 3


def test_static_map_default_values(tmp_path, srv):
    no_default = json.loads(json.dumps(LOOKUP_TOOL))
    no_default["name"] = "lookup2"
    del no_default["handler"]["default"]
    q = "Unknown keys?"
    srv.responder = chat_script({q: [
        {"content": None, "tool_calls": [
            tc("c1", "lookup", {"key": "missing"}),
            tc("c2", "lookup2", {"key": "missing"}),
            tc("c3", "lookup2", {"key": "employees"}),
        ]},
        {"content": "Answer 0"},
    ]})
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL, no_default])},
                     [{"question": q, "answer": "0"}])
    assert res.returncode == 0, res.stderr
    calls = res.rows[0]["result"]["tool_calls"]
    assert [c["result"] for c in calls] == ["KEY_NOT_FOUND", "NOT_FOUND", "142"]


def test_script_handler_success_and_error(tmp_path, srv):
    script_tool = {
        "name": "run_python",
        "description": "Run python code",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
        "handler": {"type": "script", "command": shlex.quote(sys.executable) + " -c", "arg_field": "code"},
    }
    q = "Compute with python"
    srv.responder = chat_script({q: [
        {"content": None, "tool_calls": [
            tc("c1", "run_python", {"code": "print(6 * 7)"}),
            tc("c2", "run_python", {"code": "import sys; sys.stderr.write('boom-failure'); sys.exit(3)"}),
        ]},
        {"content": "The answer is 42"},
    ]})
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [script_tool])},
                     [{"question": q, "answer": "42"}])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    calls = rec["result"]["tool_calls"]
    assert len(calls) == 2
    assert calls[0]["result"].strip() == "42"
    assert calls[1]["result"].startswith("ERROR:")
    assert "boom-failure" in calls[1]["result"]
    assert rec["result"]["passed"] is True


def test_agentic_max_iterations(tmp_path, srv):
    q = "Loop forever"
    srv.responder = lambda path, body: {
        "content": None, "tool_calls": [tc("c%d" % len(body.get("messages", [])), "lookup", {"key": "employees"})]
    }
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL], max_iterations=3)},
                     [{"question": q, "answer": "142"}])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] is None
    assert rec["result"]["passed"] is False
    assert rec["result"]["iterations"] == 3
    assert [c["iteration"] for c in rec["result"]["tool_calls"]] == [1, 2, 3]
    assert rec["meta"]["finish_reason"] == "max_iterations"
    assert len(rec["meta"]["iterations_detail"]) == 3
    assert len(srv.bodies()) == 3
    assert res.summary["total_api_calls"] == 3
    assert res.summary["failed"] == 1


def test_agentic_without_evaluation_passed_null(tmp_path, srv):
    q = "Hello"
    srv.responder = chat_script({q: [{"content": "Hi there"}]})
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL], evaluation=False)},
                     [{"question": q}])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] == {"answer": "Hi there"}
    assert rec["result"]["passed"] is None
    assert rec["result"]["iterations"] == 1
    assert rec["result"]["tool_calls"] == []


def test_agentic_rows_overlap_in_flight(tmp_path, srv):
    qs = ["Row one?", "Row two?", "Row three?"]
    steps = {q: [
        {"content": None, "tool_calls": [tc("c1", "lookup", {"key": "employees"})]},
        {"content": "There are 142."},
    ] for q in qs}
    srv.responder = chat_script(steps)
    cond = threading.Condition()

    def gate(path, body):
        # Hold each request until at least two are in flight (or 5s elapse).
        with cond:
            cond.notify_all()
            cond.wait_for(lambda: srv.inflight >= 2, timeout=5)
            cond.notify_all()

    srv.gate = gate
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL])},
                     [{"question": q, "answer": "142"} for q in qs])
    assert res.returncode == 0, res.stderr
    assert srv.max_inflight >= 2
    rows = res.rows
    assert [r["input"]["question"] for r in rows] == qs
    assert all(r["result"]["passed"] is True and r["result"]["iterations"] == 2 for r in rows)
    assert res.summary["total_api_calls"] == 6


def test_agentic_num_solutions_list_format(tmp_path, srv):
    q = "How many employees?"
    srv.responder = chat_script({q: [{"content": "There are 142 employees."}]})
    task = agentic_task(srv.url, [LOOKUP_TOOL], num_solutions=2)
    task["generation"]["temperature"] = 0.7
    res = run_config(tmp_path, {"task": task}, [{"question": q, "answer": "142"}])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert isinstance(rec["output"], list) and len(rec["output"]) == 2
    assert [o["answer"] for o in rec["output"]] == ["There are 142 employees."] * 2
    r = rec["result"]
    assert r["passed"] == 2
    assert r["failed"] == 0
    assert r["attempts"] == 2
    assert isinstance(rec["meta"], list) and len(rec["meta"]) == 2
    for m in rec["meta"]:
        for k in ("icl_setup", "evaluation_passed", "total_prompt_tokens", "total_completion_tokens",
                  "total_tokens", "latency_ms", "finish_reason", "iterations_detail"):
            assert k in m, k
        assert m["evaluation_passed"] is True
        assert m["finish_reason"] == "stop"
        assert m["total_prompt_tokens"] == PT
        assert m["total_tokens"] == PT + CT
        assert len(m["iterations_detail"]) == 1
    assert res.summary["total_api_calls"] == 2


def test_agentic_list_format_aggregates_per_loop(tmp_path, srv):
    q = "How many employees?"
    srv.responder = chat_script({q: [
        {"content": None, "tool_calls": [tc("c1", "lookup", {"key": "employees"})]},
        {"content": "There are 142 employees."},
    ]})
    task = agentic_task(srv.url, [LOOKUP_TOOL], evaluation=False, num_solutions=2)
    task["generation"]["temperature"] = 0.7
    res = run_config(tmp_path, {"task": task}, [{"question": q}])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert len(rec["output"]) == 2
    assert rec["result"]["passed"] == 2
    assert rec["result"]["failed"] == 0
    assert rec["result"]["attempts"] == 2
    for m in rec["meta"]:
        assert m["evaluation_passed"] is None
        assert m["total_prompt_tokens"] == 2 * PT
        assert m["total_completion_tokens"] == 2 * CT
        assert [d["finish_reason"] for d in m["iterations_detail"]] == ["tool_calls", "stop"]
    assert res.summary["total_api_calls"] == 4


def test_agentic_with_icl_examples_in_conversation(tmp_path, srv):
    q = "How many employees?"
    srv.responder = chat_script({q: [{"content": "There are 142 employees."}]})
    icl = {"setups": [{"name": "S", "examples": [
        {"input": {"question": "How many offices?"}, "output": "There are 3 offices."}
    ]}], "strategy": "fixed"}
    task = agentic_task(srv.url, [LOOKUP_TOOL], icl=icl)
    res = run_config(tmp_path, {"task": task}, [{"question": q, "answer": "142"}])
    assert res.returncode == 0, res.stderr
    body = srv.bodies()[0]
    assert [(m["role"], m["content"]) for m in body["messages"]] == [
        ("system", SYSTEM),
        ("user", "How many offices?"),
        ("assistant", "There are 3 offices."),
        ("user", q),
    ]
    rec = res.rows[0]
    assert isinstance(rec["output"], list)
    assert rec["output"][0]["answer"] == "There are 142 employees."
    assert rec["output"][0]["icl_setup"] == "S"
    assert rec["meta"][0]["icl_setup"] == "S"


# --------------------------------------------------------------------------- completions mode

EXPECTED = {
    "chatml": "<|im_start|>system\nSYS PROMPT<|im_end|>\n<|im_start|>user\nQ: What is 2+3?<|im_end|>\n<|im_start|>assistant\n",
    "llama3": "<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\nSYS PROMPT<|eot_id|>"
              "<|start_header_id|>user<|end_header_id|>\n\nQ: What is 2+3?<|eot_id|>"
              "<|start_header_id|>assistant<|end_header_id|>\n\n",
    "mistral": "[INST] SYS PROMPT\n\nQ: What is 2+3? [/INST]",
    "zephyr": "<|system|>\nSYS PROMPT</s>\n<|user|>\nQ: What is 2+3?</s>\n<|assistant|>\n",
}

ROW5 = {"question": "What is 2+3?", "answer": "5"}


def text_responder(text):
    return lambda path, body: {"text": text, "content": "CHAT:" + text}


@pytest.mark.parametrize("template", ["chatml", "llama3", "mistral", "zephyr"])
def test_completions_cli_flags_render_template(tmp_path, srv, template):
    srv.responder = text_responder("2+3=5 #### 5")
    res = run_config(tmp_path, {"task": plain_task(srv.url)}, [ROW5],
                     extra=["--api-type", "completions", "--chat-template", template])
    assert res.returncode == 0, res.stderr
    assert len(srv.requests) == 1
    path, body = srv.requests[0]
    assert path == "/v1/completions"
    assert "messages" not in body
    assert body["model"] == "meta-llama/llama-3-70b"
    assert body["max_tokens"] == 64
    assert "temperature" in body
    assert body["prompt"].rstrip() == EXPECTED[template].rstrip()
    assert body["prompt"].startswith(EXPECTED[template].rstrip())
    rec = res.rows[0]
    assert rec["output"] == {"solution": "2+3=5 #### 5"}
    assert rec["result"]["passed"] is True
    assert rec["meta"]["prompt_tokens"] == PT
    assert rec["meta"]["completion_tokens"] == CT
    assert rec["meta"]["finish_reason"] == "stop"


def test_completions_from_config_defaults(tmp_path, srv):
    srv.responder = text_responder("#### 5")
    config = {
        "defaults": {"api_url": srv.url, "model": "meta-llama/llama-3-70b", "rpm": 6000,
                     "api_type": "completions", "chat_template": "llama3"},
        "tasks": {"math": {k: v for k, v in plain_task(srv.url).items()
                           if k not in ("api_url", "model", "rpm", "name")}},
    }
    cfg = tmp_path / "task.yaml"
    cfg.write_text(json.dumps(config, indent=2), encoding="utf-8")
    write_jsonl(tmp_path / "math_in.jsonl", [ROW5])
    outdir = tmp_path / "outdir"
    cmd = [sys.executable, str(ENTRY), "run", "--config", str(cfg),
           "--input", "math=%s" % (tmp_path / "math_in.jsonl"), "--output", str(outdir)]
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          timeout=50, stdin=subprocess.DEVNULL, env=_env())
    assert proc.returncode == 0, proc.stderr
    res = Result(proc, outdir / "math.jsonl")
    path, body = srv.requests[0]
    assert path == "/v1/completions"
    assert body["prompt"].rstrip() == EXPECTED["llama3"].rstrip()
    assert res.rows[0]["output"] == {"solution": "#### 5"}


def test_completions_per_task_override(tmp_path, srv):
    srv.responder = text_responder("#### 5")
    base = {k: v for k, v in plain_task(srv.url).items() if k not in ("api_url", "model", "rpm", "name")}
    config = {
        "defaults": {"api_url": srv.url, "model": "meta-llama/llama-3-70b", "rpm": 6000,
                     "api_type": "chat"},
        "tasks": {
            "plain": dict(base),
            "templ": dict(base, api_type="completions", chat_template="chatml"),
        },
    }
    cfg = tmp_path / "task.yaml"
    cfg.write_text(json.dumps(config, indent=2), encoding="utf-8")
    write_jsonl(tmp_path / "a.jsonl", [ROW5])
    write_jsonl(tmp_path / "b.jsonl", [ROW5])
    cmd = [sys.executable, str(ENTRY), "run", "--config", str(cfg),
           "--input", "plain=%s" % (tmp_path / "a.jsonl"),
           "--input", "templ=%s" % (tmp_path / "b.jsonl"),
           "--output", str(tmp_path / "outdir")]
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          timeout=50, stdin=subprocess.DEVNULL, env=_env())
    assert proc.returncode == 0, proc.stderr
    paths = sorted(p for p, _ in srv.requests)
    assert paths == ["/v1/chat/completions", "/v1/completions"]
    comp = [b for p, b in srv.requests if p == "/v1/completions"][0]
    assert comp["prompt"].rstrip() == EXPECTED["chatml"].rstrip()


def test_cli_api_type_overrides_config(tmp_path, srv):
    srv.responder = text_responder("#### 5")
    task = plain_task(srv.url, api_type="chat")
    res = run_config(tmp_path, {"task": task}, [ROW5],
                     extra=["--api-type", "completions", "--chat-template", "zephyr"])
    assert res.returncode == 0, res.stderr
    path, body = srv.requests[0]
    assert path == "/v1/completions"
    assert body["prompt"].rstrip() == EXPECTED["zephyr"].rstrip()


def test_cli_chat_template_overrides_config(tmp_path, srv):
    srv.responder = text_responder("#### 5")
    task = plain_task(srv.url, api_type="completions", chat_template="llama3")
    res = run_config(tmp_path, {"task": task}, [ROW5], extra=["--chat-template", "mistral"])
    assert res.returncode == 0, res.stderr
    path, body = srv.requests[0]
    assert path == "/v1/completions"
    assert body["prompt"].rstrip() == EXPECTED["mistral"].rstrip()


def test_cli_api_type_chat_overrides_config_completions(tmp_path, srv):
    srv.responder = text_responder("#### 5")
    task = plain_task(srv.url, api_type="completions", chat_template="llama3")
    res = run_config(tmp_path, {"task": task}, [ROW5], extra=["--api-type", "chat"])
    assert res.returncode == 0, res.stderr
    path, body = srv.requests[0]
    assert path == "/v1/chat/completions"
    assert "messages" in body
    assert res.rows[0]["output"] == {"solution": "CHAT:#### 5"}


@pytest.mark.parametrize("template,turn", [
    ("chatml", "<|im_start|>user\nQ: What is 1+1?<|im_end|>\n<|im_start|>assistant\nTwo #### 2<|im_end|>\n"
               "<|im_start|>user\nQ: What is 2+3?<|im_end|>\n<|im_start|>assistant\n"),
    ("llama3", "<|start_header_id|>user<|end_header_id|>\n\nQ: What is 1+1?<|eot_id|>"
               "<|start_header_id|>assistant<|end_header_id|>\n\nTwo #### 2<|eot_id|>"
               "<|start_header_id|>user<|end_header_id|>\n\nQ: What is 2+3?<|eot_id|>"
               "<|start_header_id|>assistant<|end_header_id|>"),
    ("zephyr", "<|user|>\nQ: What is 1+1?</s>\n<|assistant|>\nTwo #### 2</s>\n"
               "<|user|>\nQ: What is 2+3?</s>\n<|assistant|>\n"),
])
def test_completions_multi_turn_icl(tmp_path, srv, template, turn):
    srv.responder = text_responder("#### 5")
    icl = {"setups": [{"name": "S", "examples": [
        {"input": {"question": "What is 1+1?"}, "output": "Two #### 2"}]}], "strategy": "fixed"}
    task = plain_task(srv.url, icl=icl)
    res = run_config(tmp_path, {"task": task}, [ROW5],
                     extra=["--api-type", "completions", "--chat-template", template])
    assert res.returncode == 0, res.stderr
    path, body = srv.requests[0]
    assert path == "/v1/completions"
    assert turn in body["prompt"]
    assert "SYS PROMPT" in body["prompt"]
    assert res.rows[0]["output"] == [{"solution": "#### 5", "icl_setup": "S"}]


def test_completions_mode_agentic_tool_calls_in_text(tmp_path, srv):
    q = "How many employees does the company have?"

    def responder(path, body):
        prompt = body.get("prompt", "")
        if "142" in prompt:
            return {"text": "The company has 142 employees."}
        return {"text": 'Let me check.\n<tool_call>\n{"name": "lookup", "arguments": {"key": "employees"}}\n</tool_call>'}

    srv.responder = responder
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL])},
                     [{"question": q, "answer": "142"}],
                     extra=["--api-type", "completions", "--chat-template", "chatml"])
    assert res.returncode == 0, res.stderr
    bodies = srv.bodies()
    assert [p for p, _ in srv.requests] == ["/v1/completions", "/v1/completions"]
    first, second = bodies
    assert "tools" not in first
    assert "messages" not in first
    # tool definitions rendered into prompt
    assert "lookup" in first["prompt"]
    assert LOOKUP_TOOL["description"] in first["prompt"]
    assert q in first["prompt"]
    assert first["prompt"].startswith("<|im_start|>system\n")
    # tool result fed back into the next prompt
    assert "142" in second["prompt"]
    assert q in second["prompt"]
    rec = res.rows[0]
    assert rec["output"] == {"answer": "The company has 142 employees."}
    assert rec["result"]["passed"] is True
    assert rec["result"]["iterations"] == 2
    assert rec["result"]["tool_calls"] == [
        {"iteration": 1, "tool": "lookup", "args": {"key": "employees"}, "result": "142"}
    ]
    assert rec["meta"]["finish_reason"] == "stop"
    assert [d["finish_reason"] for d in rec["meta"]["iterations_detail"]][-1] == "stop"
    assert res.summary["total_api_calls"] == 2


def test_agentic_max_iterations_without_evaluation_fails(tmp_path, srv):
    # QA round 1: hitting max_iterations means the loop produced no output, so
    # the row is a failure ("evaluation fails because output is null") even
    # when no evaluation block is configured -> result.passed must be False.
    q = "Loop forever without evaluation"
    srv.responder = lambda path, body: {
        "content": None, "tool_calls": [tc("c%d" % len(body.get("messages", [])), "lookup", {"key": "employees"})]
    }
    res = run_config(tmp_path, {"task": agentic_task(srv.url, [LOOKUP_TOOL], max_iterations=2,
                                                     evaluation=False)},
                     [{"question": q}])
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] is None
    assert rec["meta"]["finish_reason"] == "max_iterations"
    assert rec["result"]["iterations"] == 2
    assert rec["result"]["passed"] is False
