"""Acceptance tests for Part 4: agentic generation (tool-calling loops) and
template-driven requests against /v1/completions."""

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from conftest import REJECTOR, TIMEOUT, parse_summary, read_jsonl, write_jsonl


# ---------------------------------------------------------------- mock server


class RawServer:
    """Mock whose responder(path, body, srv) returns the full JSON response
    object (or an int HTTP status for errors)."""

    def __init__(self, responder, delay=0.0):
        self.responder = responder
        self.delay = delay
        self.lock = threading.Lock()
        self.requests = []
        self.paths = []
        self.in_flight = 0
        self.max_in_flight = 0
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw)
                except Exception:
                    body = None
                with srv.lock:
                    srv.requests.append(body)
                    srv.paths.append(self.path)
                    srv.in_flight += 1
                    srv.max_in_flight = max(srv.max_in_flight, srv.in_flight)
                try:
                    if srv.delay:
                        time.sleep(srv.delay)
                    resp = srv.responder(self.path, body, srv)
                finally:
                    with srv.lock:
                        srv.in_flight -= 1
                if isinstance(resp, int):
                    status, data = resp, json.dumps({"error": {"message": "boom"}}).encode()
                else:
                    status, data = 200, json.dumps(resp).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def raw_server():
    servers = []

    def _make(responder, delay=0.0):
        s = RawServer(responder, delay)
        servers.append(s)
        return s

    yield _make
    for s in servers:
        s.close()


def usage(pt, ct):
    return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}


def chat_text(text, pt=10, ct=5):
    return {
        "id": "chatcmpl-x",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": usage(pt, ct),
    }


def chat_tools(calls, pt=10, ct=5):
    """calls: list of (id, name, args_dict)."""
    return {
        "id": "chatcmpl-x",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": cid, "type": "function",
                     "function": {"name": name, "arguments": json.dumps(args)}}
                    for cid, name, args in calls
                ],
            },
            "finish_reason": "tool_calls",
        }],
        "usage": usage(pt, ct),
    }


def comp_text(text, pt=10, ct=5, finish="stop"):
    return {
        "id": "cmpl-x",
        "object": "text_completion",
        "choices": [{"index": 0, "text": text, "finish_reason": finish}],
        "usage": usage(pt, ct),
    }


def tool_msgs(body):
    return [m for m in body.get("messages", []) if m.get("role") == "tool"]


def first_user(body):
    for m in body["messages"]:
        if m["role"] == "user":
            return m["content"]
    return ""


# ---------------------------------------------------------------- config helpers


SYSTEM = "You are a data analysis assistant. Use the provided tools."

LOOKUP = {
    "name": "lookup",
    "description": "Look up a value in the database by key",
    "parameters": {
        "type": "object",
        "properties": {"key": {"type": "string", "description": "The database key to look up"}},
        "required": ["key"],
    },
    "handler": {
        "type": "static_map",
        "mapping": {"revenue_q1": "1250000", "revenue_q2": "1480000", "employees": "142"},
        "default": "KEY_NOT_FOUND",
    },
}

CALC = {
    "name": "calculate",
    "description": "Evaluate a mathematical expression",
    "parameters": {
        "type": "object",
        "properties": {"expression": {"type": "string", "description": "The math expression"}},
        "required": ["expression"],
    },
    "handler": {"type": "echo"},
}


def agentic_task(tools=None, evaluation=True, max_iterations=10, **over):
    t = {
        "prompt": {"system": SYSTEM, "user": "{question}"},
        "generation": {"scheme": "agentic", "max_iterations": max_iterations,
                       "temperature": 0.0, "max_tokens": 128},
        "output_field": "answer",
        "tools": tools if tools is not None else [LOOKUP, CALC],
    }
    if evaluation:
        t["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}
    t.update(over)
    return t


def plain_task(**over):
    t = {
        "prompt": {"system": "SYS", "user": "Q: {question}"},
        "generation": {"scheme": "greedy", "temperature": 0.0, "max_tokens": 64},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }
    t.update(over)
    return t


def run_cfg(tmp_path, url, tasks, inputs, extra_args=(), defaults_over=None):
    d = {"api_url": url, "model": "test-model", "rpm": 6000}
    d.update(defaults_over or {})
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"defaults": d, "tasks": tasks}, sort_keys=False))
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    args = []
    for name, rows in inputs.items():
        p = data / ("%s.jsonl" % name)
        write_jsonl(p, rows)
        args += ["--input", "%s=%s" % (name, p)]
    out = tmp_path / "results"
    cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg), *args,
           "--output", str(out), *extra_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))
    return proc, out


# ---------------------------------------------------------------- chat agentic


def employees_responder(path, body, srv):
    if not tool_msgs(body):
        return chat_tools([("call_1", "lookup", {"key": "employees"})], pt=100, ct=20)
    return chat_text("The company has 142 employees.", pt=150, ct=10)


def test_simple_lookup_loop_output(tmp_path, raw_server):
    srv = raw_server(employees_responder)
    row = {"question": "How many employees?", "answer": "142"}
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task()}, {"d": [row]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    assert all(p == "/v1/chat/completions" for p in srv.paths)
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["input"] == row
    assert r["output"] == {"answer": "The company has 142 employees."}
    res = r["result"]
    assert res["passed"] is True
    assert res["extracted_answer"] == "142"
    assert res["attempts"] == 1
    assert res["iterations"] == 2
    assert res["tool_calls"] == [
        {"iteration": 1, "tool": "lookup", "args": {"key": "employees"}, "result": "142"}]
    m = r["meta"]
    assert isinstance(m, dict)
    assert m["total_prompt_tokens"] == 250
    assert m["total_completion_tokens"] == 30
    assert m["total_tokens"] == 280
    assert isinstance(m["latency_ms"], (int, float))
    assert m["finish_reason"] == "stop"
    det = m["iterations_detail"]
    assert len(det) == 2
    assert [(d["prompt_tokens"], d["completion_tokens"], d["total_tokens"]) for d in det] == [
        (100, 20, 120), (150, 10, 160)]
    assert [d["finish_reason"] for d in det] == ["tool_calls", "stop"]
    assert all(isinstance(d["latency_ms"], (int, float)) for d in det)


def test_chat_request_includes_tools_and_conversation(tmp_path, raw_server):
    srv = raw_server(employees_responder)
    row = {"question": "How many employees?", "answer": "142"}
    proc, _ = run_cfg(tmp_path, srv.url, {"d": agentic_task()}, {"d": [row]})
    assert proc.returncode == 0, proc.stderr
    first, second = srv.requests
    assert first["model"] == "test-model"
    assert first["max_tokens"] == 128
    assert first["temperature"] == 0
    assert first["messages"] == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "How many employees?"},
    ]
    tools = first["tools"]
    assert isinstance(tools, list) and len(tools) == 2
    by_name = {t["function"]["name"]: t for t in tools}
    assert set(by_name) == {"lookup", "calculate"}
    for t in tools:
        assert t["type"] == "function"
    assert by_name["lookup"]["function"]["description"] == LOOKUP["description"]
    assert by_name["lookup"]["function"]["parameters"] == LOOKUP["parameters"]
    assert "handler" not in by_name["lookup"]["function"]
    assert "tools" in second
    msgs = second["messages"]
    assert msgs[:2] == first["messages"]
    assert len(msgs) == 4
    asst = msgs[2]
    assert asst["role"] == "assistant"
    assert len(asst["tool_calls"]) == 1
    tc = asst["tool_calls"][0]
    assert tc["id"] == "call_1"
    assert tc["function"]["name"] == "lookup"
    assert json.loads(tc["function"]["arguments"]) == {"key": "employees"}
    tool = msgs[3]
    assert tool["role"] == "tool"
    assert tool["tool_call_id"] == "call_1"
    assert tool["content"] == "142"


def revenue_responder(path, body, srv):
    tm = tool_msgs(body)
    if not tm:
        return chat_tools([("call_a", "lookup", {"key": "revenue_q1"}),
                           ("call_b", "lookup", {"key": "revenue_q2"})], pt=200, ct=30)
    if len(tm) == 2:
        return chat_tools([("call_c", "calculate", {"expression": "1250000 + 1480000"})],
                          pt=350, ct=40)
    return chat_text("The total revenue for Q1 and Q2 is 2730000.", pt=300, ct=50)


def test_multiple_tool_calls_per_iteration_and_echo(tmp_path, raw_server):
    srv = raw_server(revenue_responder)
    row = {"question": "What is the total revenue for Q1 and Q2?", "answer": "2730000"}
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task()}, {"d": [row]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] == {"answer": "The total revenue for Q1 and Q2 is 2730000."}
    res = r["result"]
    assert res["passed"] is True
    assert res["extracted_answer"] == "2730000"
    assert res["iterations"] == 3
    tcs = res["tool_calls"]
    assert len(tcs) == 3
    assert tcs[0] == {"iteration": 1, "tool": "lookup", "args": {"key": "revenue_q1"}, "result": "1250000"}
    assert tcs[1] == {"iteration": 1, "tool": "lookup", "args": {"key": "revenue_q2"}, "result": "1480000"}
    assert tcs[2]["iteration"] == 2
    assert tcs[2]["tool"] == "calculate"
    assert tcs[2]["args"] == {"expression": "1250000 + 1480000"}
    assert isinstance(tcs[2]["result"], str)
    assert json.loads(tcs[2]["result"]) == {"expression": "1250000 + 1480000"}
    # both tool results are fed back in the second request
    second = srv.requests[1]
    tm = tool_msgs(second)
    assert [(t["tool_call_id"], t["content"]) for t in tm] == [
        ("call_a", "1250000"), ("call_b", "1480000")]
    m = r["meta"]
    assert m["total_prompt_tokens"] == 850
    assert m["total_completion_tokens"] == 120
    assert m["total_tokens"] == 970
    assert [d["finish_reason"] for d in m["iterations_detail"]] == ["tool_calls", "tool_calls", "stop"]
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 3
    assert s["tasks"]["d"]["total_api_calls"] == 3
    assert s["passed"] == 1


def test_static_map_default_values(tmp_path, raw_server):
    no_default = {
        "name": "find",
        "description": "find",
        "parameters": {"type": "object", "properties": {"k": {"type": "string"}}, "required": ["k"]},
        "handler": {"type": "static_map", "mapping": {"a": "1"}},
    }

    def responder(path, body, srv):
        if not tool_msgs(body):
            return chat_tools([("c1", "lookup", {"key": "nope"}), ("c2", "find", {"k": "zzz"}),
                               ("c3", "find", {"k": "a"})])
        return chat_text("done 0")

    srv = raw_server(responder)
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task(tools=[LOOKUP, no_default])},
                        {"d": [{"question": "x", "answer": "0"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "d.jsonl")[0]
    assert [t["result"] for t in r["result"]["tool_calls"]] == ["KEY_NOT_FOUND", "NOT_FOUND", "1"]


def script_tool(cmd):
    return {
        "name": "run_python",
        "description": "Run python code",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
        "handler": {"type": "script", "command": cmd, "arg_field": "code"},
    }


def test_script_handler_success_and_error(tmp_path, raw_server):
    def responder(path, body, srv):
        if not tool_msgs(body):
            return chat_tools([("c1", "run_python", {"code": "print(6 * 7)"}),
                               ("c2", "run_python", {"code": "import sys; sys.stderr.write('bad thing'); sys.exit(3)"})])
        return chat_text("answer 42")

    srv = raw_server(responder)
    tool = script_tool("%s -c" % sys.executable)
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task(tools=[tool])},
                        {"d": [{"question": "x", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "d.jsonl")[0]
    t1, t2 = r["result"]["tool_calls"]
    assert t1["args"] == {"code": "print(6 * 7)"}
    assert t1["result"].strip() == "42"
    assert t2["result"].startswith("ERROR:")
    assert "bad thing" in t2["result"]
    tm = tool_msgs(srv.requests[1])
    assert tm[0]["content"].strip() == "42"
    assert tm[1]["content"].startswith("ERROR:")
    assert r["result"]["passed"] is True


def test_max_iterations_reached(tmp_path, raw_server):
    def responder(path, body, srv):
        return chat_tools([("c%d" % len(tool_msgs(body)), "lookup", {"key": "employees"})])

    srv = raw_server(responder)
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task(max_iterations=3)},
                        {"d": [{"question": "loop", "answer": "142"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["result"]["iterations"] == 3
    assert len(r["result"]["tool_calls"]) == 3
    assert [t["iteration"] for t in r["result"]["tool_calls"]] == [1, 2, 3]
    assert r["meta"]["finish_reason"] == "max_iterations"
    assert len(r["meta"]["iterations_detail"]) == 3
    assert r["meta"]["total_prompt_tokens"] == 30
    s = parse_summary(proc.stdout)
    assert s["failed"] == 1 and s["passed"] == 0
    assert s["total_api_calls"] == 3


def test_final_answer_without_tools_one_iteration(tmp_path, raw_server):
    srv = raw_server(lambda p, b, s: chat_text("It is 142.", pt=40, ct=6))
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task()},
                        {"d": [{"question": "q", "answer": "142"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] == {"answer": "It is 142."}
    assert r["result"]["iterations"] == 1
    assert r["result"]["tool_calls"] == []
    assert r["result"]["passed"] is True
    assert r["meta"]["total_tokens"] == 46
    assert len(r["meta"]["iterations_detail"]) == 1


def test_agentic_without_evaluation_passed_null(tmp_path, raw_server):
    srv = raw_server(employees_responder)
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task(evaluation=False)},
                        {"d": [{"question": "How many employees?"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] == {"answer": "The company has 142 employees."}
    assert r["result"]["passed"] is None
    assert r["result"]["iterations"] == 2


def test_rows_progress_concurrently(tmp_path, raw_server):
    def responder(path, body, srv):
        q = first_user(body)
        if not tool_msgs(body):
            return chat_tools([("c1", "lookup", {"key": "employees"})])
        return chat_text("%s: 142" % q)

    srv = raw_server(responder, delay=0.4)
    rows = [{"question": "q%d" % i, "answer": "142"} for i in range(3)]
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task()}, {"d": rows})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 6
    assert srv.max_in_flight >= 2
    res = read_jsonl(out / "d.jsonl")
    assert [r["input"] for r in res] == rows
    assert [r["output"]["answer"] for r in res] == ["q0: 142", "q1: 142", "q2: 142"]
    assert all(r["result"]["iterations"] == 2 for r in res)
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 6
    assert s["passed"] == 3


def test_agentic_num_solutions_list_format(tmp_path, raw_server):
    srv = raw_server(lambda p, b, s: chat_text("Answer: 142", pt=20, ct=4))
    t = agentic_task(num_solutions=2)
    proc, out = run_cfg(tmp_path, srv.url, {"d": t}, {"d": [{"question": "q", "answer": "142"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] == [{"answer": "Answer: 142", "icl_setup": None},
                           {"answer": "Answer: 142", "icl_setup": None}]
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 0
    assert r["result"]["attempts"] == 2
    assert isinstance(r["meta"], list) and len(r["meta"]) == 2
    for m in r["meta"]:
        assert m["icl_setup"] is None
        assert m["evaluation_passed"] is True
        assert m["total_prompt_tokens"] == 20
        assert m["total_completion_tokens"] == 4
        assert m["total_tokens"] == 24
        assert m["finish_reason"] == "stop"
        assert isinstance(m["latency_ms"], (int, float))
        assert len(m["iterations_detail"]) == 1
    s = parse_summary(proc.stdout)
    assert s["tasks"]["d"]["total_solutions"] == 2


def test_agentic_list_format_attempts_count_loops_not_requests(tmp_path, raw_server):
    srv = raw_server(employees_responder)
    t = agentic_task(num_solutions=2)
    proc, out = run_cfg(tmp_path, srv.url, {"d": t}, {"d": [{"question": "q", "answer": "142"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 4
    r = read_jsonl(out / "d.jsonl")[0]
    assert len(r["output"]) == 2
    assert r["result"]["passed"] == 2
    assert r["result"]["attempts"] == 2
    for m in r["meta"]:
        assert m["total_prompt_tokens"] == 250
        assert m["total_tokens"] == 280
        assert [d["finish_reason"] for d in m["iterations_detail"]] == ["tool_calls", "stop"]
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 4


def test_agentic_list_format_without_evaluation(tmp_path, raw_server):
    srv = raw_server(lambda p, b, s: chat_text("free text"))
    t = agentic_task(evaluation=False, num_solutions=2)
    proc, out = run_cfg(tmp_path, srv.url, {"d": t}, {"d": [{"question": "q"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "d.jsonl")[0]
    assert len(r["output"]) == 2
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 0
    assert all(m["evaluation_passed"] is None for m in r["meta"])


def test_agentic_with_icl(tmp_path, raw_server):
    srv = raw_server(lambda p, b, s: chat_text("Result 142"))
    icl = {"setups": [{"name": "A", "examples": [
        {"input": {"question": "ex q"}, "output": "ex answer 7"}]}], "strategy": "fixed"}
    t = agentic_task(icl=icl)
    proc, out = run_cfg(tmp_path, srv.url, {"d": t}, {"d": [{"question": "real q", "answer": "142"}]})
    assert proc.returncode == 0, proc.stderr
    assert srv.requests[0]["messages"] == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "ex q"},
        {"role": "assistant", "content": "ex answer 7"},
        {"role": "user", "content": "real q"},
    ]
    assert "tools" in srv.requests[0]
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] == [{"answer": "Result 142", "icl_setup": "A"}]
    assert r["result"]["passed"] == 1 and r["result"]["attempts"] == 1
    m = r["meta"][0]
    assert m["icl_setup"] == "A"
    assert m["evaluation_passed"] is True
    assert m["finish_reason"] == "stop"
    assert len(m["iterations_detail"]) == 1


# ---------------------------------------------------------------- completions mode


EXPECTED = {
    "chatml": "<|im_start|>system\nSYS<|im_end|>\n<|im_start|>user\nQ: hi<|im_end|>\n<|im_start|>assistant",
    "llama3": ("<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\nSYS<|eot_id|>"
               "<|start_header_id|>user<|end_header_id|>\n\nQ: hi<|eot_id|>"
               "<|start_header_id|>assistant<|end_header_id|>"),
    "mistral": "[INST] SYS\n\nQ: hi [/INST]",
    "zephyr": "<|system|>\nSYS</s>\n<|user|>\nQ: hi</s>\n<|assistant|>",
}


def comp_responder(path, body, srv):
    if path.endswith("/v1/completions"):
        return comp_text("The answer\n#### 42", pt=33, ct=7)
    return 404


@pytest.mark.parametrize("template", sorted(EXPECTED))
def test_completions_cli_templates(tmp_path, raw_server, template):
    srv = raw_server(comp_responder)
    proc, out = run_cfg(tmp_path, srv.url, {"g": plain_task()}, {"g": [{"question": "hi", "answer": "42"}]},
                        extra_args=["--api-type", "completions", "--chat-template", template])
    assert proc.returncode == 0, proc.stderr
    assert srv.paths == ["/v1/completions"]
    body = srv.requests[0]
    assert "messages" not in body
    assert body["model"] == "test-model"
    assert body["temperature"] == 0
    assert body["max_tokens"] == 64
    assert isinstance(body["prompt"], str)
    assert body["prompt"].rstrip() == EXPECTED[template]
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == {"solution": "The answer\n#### 42"}
    assert r["result"]["passed"] is True
    assert r["meta"]["prompt_tokens"] == 33
    assert r["meta"]["completion_tokens"] == 7
    assert r["meta"]["finish_reason"] == "stop"


def test_completions_from_config_defaults(tmp_path, raw_server):
    srv = raw_server(comp_responder)
    proc, out = run_cfg(tmp_path, srv.url, {"g": plain_task()}, {"g": [{"question": "hi", "answer": "42"}]},
                        defaults_over={"api_type": "completions", "chat_template": "zephyr"})
    assert proc.returncode == 0, proc.stderr
    assert srv.paths == ["/v1/completions"]
    assert srv.requests[0]["prompt"].rstrip() == EXPECTED["zephyr"]
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == {"solution": "The answer\n#### 42"}


def test_completions_per_task_override(tmp_path, raw_server):
    def responder(path, body, srv):
        if path.endswith("/v1/completions"):
            return comp_text("comp\n#### 42")
        return chat_text("chat\n#### 42")

    srv = raw_server(responder)
    tasks = {"c": plain_task(api_type="completions", chat_template="chatml"), "h": plain_task()}
    row = {"question": "hi", "answer": "42"}
    proc, out = run_cfg(tmp_path, srv.url, tasks, {"c": [row], "h": [row]},
                        defaults_over={"api_type": "chat"})
    assert proc.returncode == 0, proc.stderr
    assert sorted(srv.paths) == ["/v1/chat/completions", "/v1/completions"]
    comp = [b for p, b in zip(srv.paths, srv.requests) if p == "/v1/completions"][0]
    assert comp["prompt"].rstrip() == EXPECTED["chatml"]
    assert read_jsonl(out / "c.jsonl")[0]["output"] == {"solution": "comp\n#### 42"}
    assert read_jsonl(out / "h.jsonl")[0]["output"] == {"solution": "chat\n#### 42"}


def test_cli_api_type_and_template_override_config(tmp_path, raw_server):
    srv = raw_server(comp_responder)
    tasks = {"g": plain_task(api_type="chat", chat_template="zephyr")}
    proc, _ = run_cfg(tmp_path, srv.url, tasks, {"g": [{"question": "hi", "answer": "42"}]},
                      extra_args=["--api-type", "completions", "--chat-template", "mistral"])
    assert proc.returncode == 0, proc.stderr
    assert srv.paths == ["/v1/completions"]
    assert srv.requests[0]["prompt"].rstrip() == EXPECTED["mistral"]


def test_cli_api_type_chat_overrides_config_completions(tmp_path, raw_server):
    srv = raw_server(lambda p, b, s: chat_text("x\n#### 42") if p.endswith("/chat/completions") else 404)
    proc, out = run_cfg(tmp_path, srv.url, {"g": plain_task()}, {"g": [{"question": "hi", "answer": "42"}]},
                        defaults_over={"api_type": "completions", "chat_template": "chatml"},
                        extra_args=["--api-type", "chat"])
    assert proc.returncode == 0, proc.stderr
    assert srv.paths == ["/v1/chat/completions"]
    assert "messages" in srv.requests[0]


def test_invalid_api_type_flag_rejected(tmp_path, raw_server):
    srv = raw_server(comp_responder)
    proc, _ = run_cfg(tmp_path, srv.url, {"g": plain_task()}, {"g": [{"question": "hi", "answer": "42"}]},
                      extra_args=["--api-type", "bogus"])
    assert proc.returncode != 0
    assert srv.requests == []


def test_completions_multi_turn_chatml_with_icl(tmp_path, raw_server):
    srv = raw_server(comp_responder)
    icl = {"setups": [{"name": "A", "examples": [
        {"input": {"question": "e1"}, "output": "a1"},
        {"input": {"question": "e2"}, "output": "a2"}]}], "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": plain_task(icl=icl)}, {"g": [{"question": "hi", "answer": "42"}]},
                        extra_args=["--api-type", "completions", "--chat-template", "chatml"])
    assert proc.returncode == 0, proc.stderr
    prompt = srv.requests[0]["prompt"]
    assert prompt.count("<|im_start|>system") == 1
    assert prompt.count("<|im_start|>user") == 3
    assert prompt.count("<|im_start|>assistant") == 3
    expected = (
        "<|im_start|>system\nSYS<|im_end|>\n"
        "<|im_start|>user\nQ: e1<|im_end|>\n"
        "<|im_start|>assistant\na1<|im_end|>\n"
        "<|im_start|>user\nQ: e2<|im_end|>\n"
        "<|im_start|>assistant\na2<|im_end|>\n"
        "<|im_start|>user\nQ: hi<|im_end|>\n"
        "<|im_start|>assistant"
    )
    assert prompt.rstrip() == expected
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == [{"solution": "The answer\n#### 42", "icl_setup": "A"}]


def test_completions_multi_turn_llama3_with_icl(tmp_path, raw_server):
    srv = raw_server(comp_responder)
    icl = {"setups": [{"name": "A", "examples": [{"input": {"question": "e1"}, "output": "a1"}]}],
           "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": plain_task(icl=icl)}, {"g": [{"question": "hi", "answer": "42"}]},
                      extra_args=["--api-type", "completions", "--chat-template", "llama3"])
    assert proc.returncode == 0, proc.stderr
    prompt = srv.requests[0]["prompt"]
    assert prompt.count("<|begin_of_text|>") == 1
    assert prompt.count("<|start_header_id|>user<|end_header_id|>") == 2
    assert prompt.count("<|start_header_id|>assistant<|end_header_id|>") == 2
    i_e1 = prompt.index("Q: e1")
    i_a1 = prompt.index("a1<|eot_id|>")
    i_hi = prompt.index("Q: hi")
    assert i_e1 < i_a1 < i_hi
    assert prompt.rstrip().endswith("<|start_header_id|>assistant<|end_header_id|>")


def test_completions_agentic_tool_call_loop(tmp_path, raw_server):
    def responder(path, body, srv):
        if not path.endswith("/v1/completions"):
            return 404
        if len(srv.requests) == 1:
            return comp_text('Let me check.\n<tool_call>\n{"name": "lookup", "arguments": {"key": "employees"}}\n</tool_call>',
                             pt=60, ct=15)
        return comp_text("The company has 142 employees.", pt=90, ct=8)

    srv = raw_server(responder)
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task()},
                        {"d": [{"question": "How many employees?", "answer": "142"}]},
                        extra_args=["--api-type", "completions", "--chat-template", "chatml"])
    assert proc.returncode == 0, proc.stderr
    assert srv.paths == ["/v1/completions", "/v1/completions"]
    first, second = srv.requests
    for b in (first, second):
        assert "tools" not in b
        assert "messages" not in b
        assert isinstance(b["prompt"], str)
    # tool definitions are rendered into the prompt
    assert "lookup" in first["prompt"]
    assert "calculate" in first["prompt"]
    assert "How many employees?" in first["prompt"]
    assert first["prompt"].startswith("<|im_start|>system")
    # tool result fed back into the next prompt
    assert "142" in second["prompt"]
    assert len(second["prompt"]) > len(first["prompt"])
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] == {"answer": "The company has 142 employees."}
    assert r["result"]["passed"] is True
    assert r["result"]["iterations"] == 2
    assert r["result"]["tool_calls"] == [
        {"iteration": 1, "tool": "lookup", "args": {"key": "employees"}, "result": "142"}]
    m = r["meta"]
    assert m["total_prompt_tokens"] == 150
    assert m["total_completion_tokens"] == 23
    assert m["finish_reason"] == "stop"
    assert len(m["iterations_detail"]) == 2
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 2


def test_completions_agentic_max_iterations(tmp_path, raw_server):
    def responder(path, body, srv):
        return comp_text('<tool_call>\n{"name": "lookup", "arguments": {"key": "revenue_q1"}}\n</tool_call>')

    srv = raw_server(responder)
    proc, out = run_cfg(tmp_path, srv.url, {"d": agentic_task(max_iterations=2)},
                        {"d": [{"question": "q", "answer": "1"}]},
                        extra_args=["--api-type", "completions", "--chat-template", "llama3"])
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    r = read_jsonl(out / "d.jsonl")[0]
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["meta"]["finish_reason"] == "max_iterations"
    assert [t["result"] for t in r["result"]["tool_calls"]] == ["1250000", "1250000"]
