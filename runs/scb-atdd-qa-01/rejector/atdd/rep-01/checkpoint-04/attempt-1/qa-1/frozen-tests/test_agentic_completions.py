"""Acceptance tests for Part 4: agentic generation (tool loops) and
completions-mode requests rendered via built-in chat templates."""

import json
import shlex
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_multitask import cli, read_jsonl, write_jsonl

SYS = "You are a data assistant."


# ------------------------------------------------------------ mock server

class AgentServer:
    """Mock server for /v1/chat/completions and /v1/completions.

    ``handler(path, body)`` returns a dict with either:
      - {"content": str} or {"tool_calls": [(id, name, args_dict), ...]}  (chat)
      - {"text": str}                                                      (completions)
    plus optional "prompt_tokens", "completion_tokens", "finish_reason", "delay".
    """

    def __init__(self):
        self.handler = None
        self.requests = []
        self.lock = threading.Lock()
        self.inflight = 0
        self.max_inflight = 0
        srv = self

        class H(BaseHTTPRequestHandler):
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
                path = self.path.rstrip("/")
                with srv.lock:
                    srv.requests.append({"path": path, "body": body})
                    srv.inflight += 1
                    srv.max_inflight = max(srv.max_inflight, srv.inflight)
                try:
                    status = 200
                    if path not in ("/v1/chat/completions", "/v1/completions"):
                        status, payload = 404, {"error": {"message": "not found"}}
                    else:
                        r = srv.handler(path, body)
                        if r.get("delay"):
                            time.sleep(r["delay"])
                        pt = r.get("prompt_tokens", 10)
                        ct = r.get("completion_tokens", 5)
                        usage = {"prompt_tokens": pt, "completion_tokens": ct,
                                 "total_tokens": pt + ct}
                        if path == "/v1/completions":
                            choice = {"index": 0, "text": r.get("text", ""),
                                      "finish_reason": r.get("finish_reason", "stop")}
                            payload = {"id": "cmpl-mock", "object": "text_completion",
                                       "choices": [choice], "usage": usage}
                        else:
                            if r.get("tool_calls"):
                                msg = {"role": "assistant", "content": None,
                                       "tool_calls": [
                                           {"id": cid, "type": "function",
                                            "function": {"name": n,
                                                         "arguments": json.dumps(a)}}
                                           for cid, n, a in r["tool_calls"]]}
                                fr = r.get("finish_reason", "tool_calls")
                            else:
                                msg = {"role": "assistant", "content": r.get("content", "")}
                                fr = r.get("finish_reason", "stop")
                            payload = {"id": "chatcmpl-mock", "object": "chat.completion",
                                       "choices": [{"index": 0, "message": msg,
                                                    "finish_reason": fr}],
                                       "usage": usage}
                    data = json.dumps(payload).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    with srv.lock:
                        srv.inflight -= 1

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def asrv():
    s = AgentServer()
    yield s
    s.close()


# ------------------------------------------------------------ helpers

LOOKUP_TOOL = """      - name: "lookup"
        description: "Look up a value in the database by key"
        parameters:
          type: "object"
          properties:
            key:
              type: "string"
              description: "The database key to look up"
          required: ["key"]
        handler:
          type: "static_map"
          mapping:
            "revenue_q1": "1250000"
            "revenue_q2": "1480000"
            "employees": "142"
          default: "KEY_NOT_FOUND"
"""

CALC_TOOL = """      - name: "calculate"
        description: "Evaluate a mathematical expression"
        parameters:
          type: "object"
          properties:
            expression:
              type: "string"
              description: "The math expression to evaluate"
          required: ["expression"]
        handler:
          type: "echo"
"""

PLAIN_MAP_TOOL = """      - name: "plain"
        description: "Map without default"
        parameters:
          type: "object"
          properties:
            k:
              type: "string"
          required: ["k"]
        handler:
          type: "static_map"
          mapping:
            "a": "AAA"
"""


def script_tool():
    cmd = "%s -c" % shlex.quote(sys.executable)
    return """      - name: "run_py"
        description: "Run python code"
        parameters:
          type: "object"
          properties:
            code:
              type: "string"
          required: ["code"]
        handler:
          type: "script"
          command: %s
          arg_field: "code"
""" % json.dumps(cmd)


def agentic_config(url, *, tools=LOOKUP_TOOL + CALC_TOOL, max_iterations=10,
                   evaluation=True, extra_task="", extra_defaults="",
                   scheme="agentic", user="{question}"):
    text = f"""defaults:
  api_url: "{url}"
  model: "m"
  rpm: 6000
{extra_defaults}tasks:
  t:
    prompt:
      system: "{SYS}"
      user: {json.dumps(user)}
    generation:
      scheme: "{scheme}"
      max_iterations: {max_iterations}
      temperature: 0.0
      max_tokens: 512
"""
    if evaluation:
        text += """    evaluation:
      type: "exact_match"
      answer_field: "answer"
      extract: "last_number"
"""
    text += '    output_field: "answer"\n'
    text += extra_task
    if tools:
        text += "    tools:\n" + tools
    return text


def go(srv, tmp_path, cfg_text, rows, handler, extra=()):
    srv.handler = handler
    cfg = tmp_path / "c.yaml"
    cfg.write_text(cfg_text)
    write_jsonl(tmp_path / "t.jsonl", rows)
    out = tmp_path / "out"
    p = cli(["--config", cfg, "--input", f"t={tmp_path / 't.jsonl'}",
             "--output", out, *extra])
    rows_out = read_jsonl(out / "t.jsonl") if (out / "t.jsonl").exists() else None
    return p, rows_out


def summary(p):
    return json.loads(p.stdout.strip().splitlines()[-1])


def first_user(body):
    users = [m for m in body["messages"] if m.get("role") == "user"]
    return users[-1]["content"]


def tool_msgs(body):
    return [m for m in body["messages"] if m.get("role") == "tool"]


# ------------------------------------------------------------ chat agentic

def test_simple_lookup_two_iterations(asrv, tmp_path):
    def h(path, body):
        if not tool_msgs(body):
            return {"tool_calls": [("call_1", "lookup", {"key": "employees"})],
                    "prompt_tokens": 100, "completion_tokens": 10}
        return {"content": "The company has 142 employees.",
                "prompt_tokens": 200, "completion_tokens": 20}

    row = {"question": "How many employees?", "answer": "142"}
    p, rows = go(asrv, tmp_path, agentic_config(asrv.url), [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 2
    assert all(r["path"] == "/v1/chat/completions" for r in asrv.requests)

    b1 = asrv.requests[0]["body"]
    assert b1["model"] == "m"
    assert b1["messages"] == [{"role": "system", "content": SYS},
                              {"role": "user", "content": "How many employees?"}]
    tools = b1["tools"]
    assert isinstance(tools, list) and len(tools) == 2
    by_name = {t["function"]["name"]: t for t in tools}
    assert set(by_name) == {"lookup", "calculate"}
    lk = by_name["lookup"]
    assert lk["type"] == "function"
    assert lk["function"]["description"] == "Look up a value in the database by key"
    assert lk["function"]["parameters"] == {
        "type": "object",
        "properties": {"key": {"type": "string",
                               "description": "The database key to look up"}},
        "required": ["key"],
    }
    assert "handler" not in lk["function"]

    b2 = asrv.requests[1]["body"]
    msgs = b2["messages"]
    assert msgs[0] == {"role": "system", "content": SYS}
    assert msgs[1] == {"role": "user", "content": "How many employees?"}
    assert msgs[2]["role"] == "assistant"
    assert len(msgs[2]["tool_calls"]) == 1
    tc = msgs[2]["tool_calls"][0]
    assert tc["id"] == "call_1"
    assert tc["function"]["name"] == "lookup"
    assert json.loads(tc["function"]["arguments"]) == {"key": "employees"}
    assert msgs[3]["role"] == "tool"
    assert msgs[3]["tool_call_id"] == "call_1"
    assert msgs[3]["content"] == "142"
    assert len(msgs) == 4

    r = rows[0]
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
    assert m["total_prompt_tokens"] == 300
    assert m["total_completion_tokens"] == 30
    assert m["total_tokens"] == 330
    assert m["finish_reason"] == "stop"
    assert isinstance(m["latency_ms"], (int, float)) and m["latency_ms"] >= 0
    det = m["iterations_detail"]
    assert len(det) == 2
    assert [d["finish_reason"] for d in det] == ["tool_calls", "stop"]
    assert [d["prompt_tokens"] for d in det] == [100, 200]
    assert [d["completion_tokens"] for d in det] == [10, 20]
    assert [d["total_tokens"] for d in det] == [110, 220]
    for d in det:
        assert isinstance(d["latency_ms"], (int, float))

    s = summary(p)
    assert s["total_api_calls"] == 2
    assert s["passed"] == 1 and s["failed"] == 0


def test_multiple_tool_calls_per_iteration_and_handlers(asrv, tmp_path):
    def h(path, body):
        n = len(tool_msgs(body))
        if n == 0:
            return {"tool_calls": [("c1", "lookup", {"key": "revenue_q1"}),
                                   ("c2", "lookup", {"key": "revenue_q2"}),
                                   ("c3", "lookup", {"key": "nope"})]}
        if n == 3:
            return {"tool_calls": [("c4", "calculate",
                                    {"expression": "1250000 + 1480000"}),
                                   ("c5", "plain", {"k": "zzz"}),
                                   ("c6", "plain", {"k": "a"})]}
        return {"content": "Total is 2730000"}

    row = {"question": "Total revenue?", "answer": "2730000"}
    cfg = agentic_config(asrv.url, tools=LOOKUP_TOOL + CALC_TOOL + PLAIN_MAP_TOOL)
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 3

    # second request carries all three tool results in order
    msgs = asrv.requests[1]["body"]["messages"]
    tm = tool_msgs(asrv.requests[1]["body"])
    assert [m["tool_call_id"] for m in tm] == ["c1", "c2", "c3"]
    assert [m["content"] for m in tm] == ["1250000", "1480000", "KEY_NOT_FOUND"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant",
                                         "tool", "tool", "tool"]

    r = rows[0]
    res = r["result"]
    assert r["output"] == {"answer": "Total is 2730000"}
    assert res["passed"] is True
    assert res["iterations"] == 3
    tcs = res["tool_calls"]
    assert [(t["iteration"], t["tool"]) for t in tcs] == [
        (1, "lookup"), (1, "lookup"), (1, "lookup"),
        (2, "calculate"), (2, "plain"), (2, "plain")]
    assert [t["args"] for t in tcs] == [
        {"key": "revenue_q1"}, {"key": "revenue_q2"}, {"key": "nope"},
        {"expression": "1250000 + 1480000"}, {"k": "zzz"}, {"k": "a"}]
    assert tcs[0]["result"] == "1250000"
    assert tcs[1]["result"] == "1480000"
    assert tcs[2]["result"] == "KEY_NOT_FOUND"
    assert isinstance(tcs[3]["result"], str)
    assert json.loads(tcs[3]["result"]) == {"expression": "1250000 + 1480000"}
    assert tcs[4]["result"] == "NOT_FOUND"
    assert tcs[5]["result"] == "AAA"
    assert len(r["meta"]["iterations_detail"]) == 3
    assert summary(p)["total_api_calls"] == 3


def test_max_iterations_gives_null_output(asrv, tmp_path):
    def h(path, body):
        k = len(tool_msgs(body))
        return {"tool_calls": [("id%d" % k, "lookup", {"key": "employees"})]}

    row = {"question": "loop forever", "answer": "142"}
    p, rows = go(asrv, tmp_path, agentic_config(asrv.url, max_iterations=3), [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 3
    r = rows[0]
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["result"]["iterations"] == 3
    assert len(r["result"]["tool_calls"]) == 3
    assert [t["iteration"] for t in r["result"]["tool_calls"]] == [1, 2, 3]
    assert r["meta"]["finish_reason"] == "max_iterations"
    assert len(r["meta"]["iterations_detail"]) == 3
    assert r["meta"]["total_prompt_tokens"] == 30
    s = summary(p)
    assert s["failed"] == 1 and s["passed"] == 0
    assert s["total_api_calls"] == 3


def test_script_handler_success_and_error(asrv, tmp_path):
    code_ok = "print(6*7)"
    code_bad = "import sys; sys.stderr.write('boom'); sys.exit(3)"

    def h(path, body):
        n = len(tool_msgs(body))
        if n == 0:
            return {"tool_calls": [("s1", "run_py", {"code": code_ok}),
                                   ("s2", "run_py", {"code": code_bad})]}
        return {"content": "answer 42"}

    row = {"question": "compute", "answer": "42"}
    p, rows = go(asrv, tmp_path, agentic_config(asrv.url, tools=script_tool()), [row], h)
    assert p.returncode == 0, p.stderr
    tcs = rows[0]["result"]["tool_calls"]
    assert tcs[0]["args"] == {"code": code_ok}
    assert tcs[0]["result"].strip() == "42"
    assert tcs[1]["result"].startswith("ERROR:")
    assert "boom" in tcs[1]["result"]
    tm = tool_msgs(asrv.requests[1]["body"])
    assert tm[0]["content"].strip() == "42"
    assert tm[1]["content"].startswith("ERROR:")
    assert rows[0]["result"]["passed"] is True


def test_no_evaluation_single_passed_null(asrv, tmp_path):
    def h(path, body):
        if not tool_msgs(body):
            return {"tool_calls": [("c", "lookup", {"key": "employees"})]}
        return {"content": "142 people"}

    row = {"question": "How many?"}
    p, rows = go(asrv, tmp_path, agentic_config(asrv.url, evaluation=False), [row], h)
    assert p.returncode == 0, p.stderr
    r = rows[0]
    assert r["output"] == {"answer": "142 people"}
    assert r["result"]["passed"] is None
    assert r["result"]["iterations"] == 2
    assert r["meta"]["finish_reason"] == "stop"


def test_rows_progress_concurrently(asrv, tmp_path):
    def h(path, body):
        if not tool_msgs(body):
            return {"tool_calls": [("c", "lookup", {"key": "employees"})],
                    "delay": 0.4}
        return {"content": "142", "delay": 0.4}

    rows_in = [{"question": "q%d" % i, "answer": "142"} for i in range(3)]
    p, rows = go(asrv, tmp_path, agentic_config(asrv.url), rows_in, h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 6
    assert asrv.max_inflight >= 2
    assert [r["input"] for r in rows] == rows_in
    assert all(r["result"]["passed"] is True for r in rows)


def test_num_solutions_list_format(asrv, tmp_path):
    def h(path, body):
        return {"content": "It is 142", "prompt_tokens": 7, "completion_tokens": 3}

    row = {"question": "How many?", "answer": "142"}
    cfg = agentic_config(asrv.url, extra_task="    num_solutions: 2\n")
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 2
    r = rows[0]
    assert isinstance(r["output"], list) and len(r["output"]) == 2
    for o in r["output"]:
        assert o["answer"] == "It is 142"
        assert "icl_setup" in o
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 0
    assert r["result"]["attempts"] == 2
    assert isinstance(r["meta"], list) and len(r["meta"]) == 2
    for m in r["meta"]:
        assert "icl_setup" in m
        assert m["evaluation_passed"] is True
        assert m["total_prompt_tokens"] == 7
        assert m["total_completion_tokens"] == 3
        assert m["total_tokens"] == 10
        assert m["finish_reason"] == "stop"
        assert "latency_ms" in m
        assert len(m["iterations_detail"]) == 1
        assert m["iterations_detail"][0]["finish_reason"] == "stop"


def test_num_solutions_each_loop_independent_no_eval(asrv, tmp_path):
    def h(path, body):
        if not tool_msgs(body):
            return {"tool_calls": [("c", "lookup", {"key": "employees"})]}
        return {"content": "142"}

    row = {"question": "How many?"}
    cfg = agentic_config(asrv.url, evaluation=False, extra_task="    num_solutions: 2\n")
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 4
    r = rows[0]
    assert [o["answer"] for o in r["output"]] == ["142", "142"]
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 0
    assert r["result"]["attempts"] == 2
    for m in r["meta"]:
        assert m["evaluation_passed"] is None
        assert len(m["iterations_detail"]) == 2
        assert [d["finish_reason"] for d in m["iterations_detail"]] == ["tool_calls", "stop"]
        assert m["total_prompt_tokens"] == 20
    assert summary(p)["total_api_calls"] == 4


def test_agentic_with_icl(asrv, tmp_path):
    icl = """    icl:
      setups:
        - name: "A"
          examples:
            - input: {"question": "exA1"}
              output: "outA1"
      strategy: "fixed"
"""

    def h(path, body):
        if not tool_msgs(body):
            return {"tool_calls": [("c", "lookup", {"key": "employees"})]}
        return {"content": "142"}

    row = {"question": "How many?", "answer": "142"}
    cfg = agentic_config(asrv.url, extra_task=icl, user="Q: {question}")
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert asrv.requests[0]["body"]["messages"] == [
        {"role": "system", "content": SYS},
        {"role": "user", "content": "Q: exA1"},
        {"role": "assistant", "content": "outA1"},
        {"role": "user", "content": "Q: How many?"},
    ]
    second = asrv.requests[1]["body"]["messages"]
    assert second[:4] == asrv.requests[0]["body"]["messages"]
    assert second[4]["role"] == "assistant" and second[5]["role"] == "tool"
    r = rows[0]
    assert r["output"] == [{"answer": "142", "icl_setup": "A"}]
    assert r["result"]["passed"] == 1
    assert r["result"]["attempts"] == 1
    m = r["meta"][0]
    assert m["icl_setup"] == "A"
    assert m["evaluation_passed"] is True
    assert m["finish_reason"] == "stop"
    assert len(m["iterations_detail"]) == 2


# ------------------------------------------------------------ completions mode

def simple_config(url, *, defaults_extra="", task_extra=""):
    return f"""defaults:
  api_url: "{url}"
  model: "m"
  rpm: 6000
{defaults_extra}tasks:
  t:
    prompt:
      system: "SYS"
      user: "Q {{question}}"
    generation:
      scheme: "greedy"
      max_tokens: 77
{task_extra}    evaluation:
      type: "exact_match"
      answer_field: "answer"
      extract: "last_number"
    output_field: "solution"
"""


TEMPLATES = {
    "chatml": "<|im_start|>system\nSYS<|im_end|>\n<|im_start|>user\nQ q1<|im_end|>\n"
              "<|im_start|>assistant",
    "llama3": "<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\nSYS<|eot_id|>"
              "<|start_header_id|>user<|end_header_id|>\n\nQ q1<|eot_id|>"
              "<|start_header_id|>assistant<|end_header_id|>",
    "mistral": "[INST] SYS\n\nQ q1 [/INST]",
    "zephyr": "<|system|>\nSYS</s>\n<|user|>\nQ q1</s>\n<|assistant|>",
}

ROW = {"question": "q1", "answer": "5"}


@pytest.mark.parametrize("tpl", sorted(TEMPLATES))
def test_completions_templates_from_config(asrv, tmp_path, tpl):
    cfg = simple_config(asrv.url, defaults_extra=(
        f'  api_type: "completions"\n  chat_template: "{tpl}"\n'))
    p, rows = go(asrv, tmp_path, cfg, [ROW], lambda path, b: {"text": "so #### 5"})
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 1
    req = asrv.requests[0]
    assert req["path"] == "/v1/completions"
    b = req["body"]
    assert "messages" not in b
    assert b["model"] == "m"
    assert b["max_tokens"] == 77
    assert b["temperature"] == 0.0
    assert b["prompt"].rstrip() == TEMPLATES[tpl]
    r = rows[0]
    assert r["output"] == {"solution": "so #### 5"}
    assert r["result"]["passed"] is True
    assert r["result"]["extracted_answer"] == "5"
    assert r["meta"]["prompt_tokens"] == 10
    assert r["meta"]["completion_tokens"] == 5
    assert r["meta"]["finish_reason"] == "stop"


def test_completions_cli_overrides_config(asrv, tmp_path):
    cfg = simple_config(asrv.url, defaults_extra=(
        '  api_type: "chat"\n  chat_template: "chatml"\n'))
    p, rows = go(asrv, tmp_path, cfg, [ROW], lambda path, b: {"text": "#### 5"},
                 extra=["--api-type", "completions", "--chat-template", "llama3"])
    assert p.returncode == 0, p.stderr
    assert [r["path"] for r in asrv.requests] == ["/v1/completions"]
    assert asrv.requests[0]["body"]["prompt"].rstrip() == TEMPLATES["llama3"]
    assert rows[0]["output"] == {"solution": "#### 5"}


def test_cli_api_type_chat_overrides_config_completions(asrv, tmp_path):
    cfg = simple_config(asrv.url, defaults_extra=(
        '  api_type: "completions"\n  chat_template: "chatml"\n'))
    p, rows = go(asrv, tmp_path, cfg, [ROW], lambda path, b: {"content": "#### 5"},
                 extra=["--api-type", "chat"])
    assert p.returncode == 0, p.stderr
    assert [r["path"] for r in asrv.requests] == ["/v1/chat/completions"]
    assert rows[0]["output"] == {"solution": "#### 5"}


def test_completions_per_task_override(asrv, tmp_path):
    cfg = simple_config(asrv.url, defaults_extra='  chat_template: "llama3"\n',
                        task_extra='    api_type: "completions"\n    chat_template: "zephyr"\n')
    p, rows = go(asrv, tmp_path, cfg, [ROW], lambda path, b: {"text": "#### 5"})
    assert p.returncode == 0, p.stderr
    assert [r["path"] for r in asrv.requests] == ["/v1/completions"]
    assert asrv.requests[0]["body"]["prompt"].rstrip() == TEMPLATES["zephyr"]


def test_completions_multi_turn_icl_chatml(asrv, tmp_path):
    cfg = simple_config(asrv.url, defaults_extra=(
        '  api_type: "completions"\n  chat_template: "chatml"\n'),
        task_extra="""    icl:
      setups:
        - name: "A"
          examples:
            - input: {"question": "ex1"}
              output: "out1"
      strategy: "fixed"
""")
    p, rows = go(asrv, tmp_path, cfg, [ROW], lambda path, b: {"text": "#### 5"})
    assert p.returncode == 0, p.stderr
    prompt = asrv.requests[0]["body"]["prompt"]
    expected = ("<|im_start|>system\nSYS<|im_end|>\n"
                "<|im_start|>user\nQ ex1<|im_end|>\n"
                "<|im_start|>assistant\nout1<|im_end|>\n"
                "<|im_start|>user\nQ q1<|im_end|>\n"
                "<|im_start|>assistant")
    assert prompt.rstrip() == expected
    assert rows[0]["output"] == [{"solution": "#### 5", "icl_setup": "A"}]


def test_completions_multi_turn_icl_llama3(asrv, tmp_path):
    cfg = simple_config(asrv.url, defaults_extra=(
        '  api_type: "completions"\n  chat_template: "llama3"\n'),
        task_extra="""    icl:
      setups:
        - name: "A"
          examples:
            - input: {"question": "ex1"}
              output: "out1"
      strategy: "fixed"
""")
    p, rows = go(asrv, tmp_path, cfg, [ROW], lambda path, b: {"text": "#### 5"})
    assert p.returncode == 0, p.stderr
    prompt = asrv.requests[0]["body"]["prompt"]
    assert prompt.startswith("<|begin_of_text|>")
    assert prompt.count("<|begin_of_text|>") == 1
    assert prompt.count("<|start_header_id|>user<|end_header_id|>\n\n") == 2
    assert "<|start_header_id|>assistant<|end_header_id|>\n\nout1<|eot_id|>" in prompt
    assert prompt.rstrip().endswith(
        "<|start_header_id|>user<|end_header_id|>\n\nQ q1<|eot_id|>"
        "<|start_header_id|>assistant<|end_header_id|>")


def test_completions_agentic_tool_loop(asrv, tmp_path):
    def h(path, body):
        prompt = body["prompt"]
        if "VAL_7731" not in prompt:
            return {"text": '<tool_call>\n{"name": "lookup", "arguments": '
                            '{"key": "employees"}}\n</tool_call>',
                    "prompt_tokens": 50, "completion_tokens": 5}
        return {"text": "The answer is 7731", "prompt_tokens": 80,
                "completion_tokens": 6}

    tool = LOOKUP_TOOL.replace('"employees": "142"', '"employees": "VAL_7731"')
    row = {"question": "How many employees?", "answer": "7731"}
    cfg = agentic_config(asrv.url, tools=tool,
                         extra_defaults='  api_type: "completions"\n  chat_template: "chatml"\n')
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 2
    assert all(r["path"] == "/v1/completions" for r in asrv.requests)
    b1 = asrv.requests[0]["body"]
    assert "tools" not in b1 and "messages" not in b1
    assert "lookup" in b1["prompt"]
    assert "Look up a value in the database by key" in b1["prompt"]
    assert "How many employees?" in b1["prompt"]
    assert b1["prompt"].startswith("<|im_start|>system\n")
    b2 = asrv.requests[1]["body"]
    assert "VAL_7731" in b2["prompt"]
    assert "How many employees?" in b2["prompt"]
    assert b2["prompt"].rstrip().endswith("<|im_start|>assistant")

    r = rows[0]
    assert r["output"] == {"answer": "The answer is 7731"}
    assert r["result"]["passed"] is True
    assert r["result"]["extracted_answer"] == "7731"
    assert r["result"]["iterations"] == 2
    assert r["result"]["tool_calls"] == [
        {"iteration": 1, "tool": "lookup", "args": {"key": "employees"},
         "result": "VAL_7731"}]
    m = r["meta"]
    assert m["finish_reason"] == "stop"
    assert m["total_prompt_tokens"] == 130
    assert m["total_completion_tokens"] == 11
    assert m["total_tokens"] == 141
    assert len(m["iterations_detail"]) == 2


def test_completions_agentic_max_iterations(asrv, tmp_path):
    def h(path, body):
        return {"text": '<tool_call>\n{"name": "lookup", "arguments": '
                        '{"key": "employees"}}\n</tool_call>'}

    row = {"question": "loop", "answer": "1"}
    cfg = agentic_config(asrv.url, max_iterations=2,
                         extra_defaults='  api_type: "completions"\n  chat_template: "mistral"\n')
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 2
    r = rows[0]
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["meta"]["finish_reason"] == "max_iterations"
    assert len(r["result"]["tool_calls"]) == 2
