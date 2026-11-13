"""Part 4: agentic generation (tool loops) and /v1/completions mode."""

import json
import shlex
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ROOT, SUBPROCESS_TIMEOUT, clean_env


# ----------------------------------------------------------- mock server

class RawServer:
    """Mock server: responder(path, body) -> (response_dict, delay)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # (path, body)
        self.in_flight = 0
        self.max_in_flight = 0
        self.responder = None
        self.httpd = None

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def bodies(self):
        return [b for _, b in self.requests]

    @property
    def paths(self):
        return [p for p, _ in self.requests]

    def start(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = {}
                with server.lock:
                    server.requests.append((self.path, body))
                    server.in_flight += 1
                    server.max_in_flight = max(server.max_in_flight,
                                               server.in_flight)
                try:
                    resp, delay = server.responder(self.path, body)
                    if delay:
                        time.sleep(delay)
                    data = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    with server.lock:
                        server.in_flight -= 1

        class Srv(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 128

        self.httpd = Srv(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def rs():
    s = RawServer()
    s.start()
    try:
        yield s
    finally:
        s.stop()


def usage(p, c):
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def chat_final(text, p=10, c=5):
    return {"choices": [{"index": 0,
                         "message": {"role": "assistant", "content": text},
                         "finish_reason": "stop"}],
            "usage": usage(p, c)}


def chat_tools(calls, p=10, c=5):
    """calls: list of (id, name, args_dict)."""
    return {"choices": [{"index": 0,
                         "message": {"role": "assistant", "content": None,
                                     "tool_calls": [
                                         {"id": cid, "type": "function",
                                          "function": {
                                              "name": name,
                                              "arguments": json.dumps(args)}}
                                         for cid, name, args in calls]},
                         "finish_reason": "tool_calls"}],
            "usage": usage(p, c)}


def comp_text(text, p=10, c=5):
    return {"choices": [{"index": 0, "text": text, "finish_reason": "stop"}],
            "usage": usage(p, c)}


def tool_msgs(body):
    return [m for m in body.get("messages", []) if m.get("role") == "tool"]


def user_of(body):
    users = [m for m in body.get("messages", []) if m.get("role") == "user"]
    return users[-1]["content"] if users else None


# ---------------------------------------------------------------- config

SYS = "You are a data analysis assistant. Use the provided tools."

LOOKUP = {"name": "lookup",
          "description": "Look up a value in the database by key",
          "parameters": {"type": "object",
                         "properties": {"key": {"type": "string",
                                                "description": "The key"}},
                         "required": ["key"]},
          "handler": {"type": "static_map",
                      "mapping": {"revenue_q1": "1250000",
                                  "revenue_q2": "1480000",
                                  "employees": "142"},
                      "default": "KEY_NOT_FOUND"}}

CALC = {"name": "calculate",
        "description": "Evaluate a mathematical expression",
        "parameters": {"type": "object",
                       "properties": {"expression": {"type": "string"}},
                       "required": ["expression"]},
        "handler": {"type": "echo"}}

EVAL = {"type": "exact_match", "answer_field": "answer",
        "extract": "last_number"}


def agent_cfg(url, tools=(LOOKUP, CALC), max_iterations=10,
              evaluation="default", defaults_extra=None, **task_extra):
    task = {"prompt": {"system": SYS, "user": "{question}"},
            "generation": {"scheme": "agentic",
                           "max_iterations": max_iterations,
                           "temperature": 0.0, "max_tokens": 128},
            "output_field": "answer",
            "tools": list(tools)}
    if evaluation == "default":
        evaluation = EVAL
    if evaluation is not None:
        task["evaluation"] = evaluation
    task.update(task_extra)
    defaults = {"api_url": url, "model": "test-model", "rpm": 6000}
    defaults.update(defaults_extra or {})
    return {"defaults": defaults, "tasks": {"t": task}}


def plain_cfg(url, defaults_extra=None, **task_extra):
    task = {"prompt": {"system": "SYS-X", "user": "Q: {question}"},
            "generation": {"scheme": "greedy", "max_tokens": 64},
            "evaluation": EVAL, "output_field": "solution"}
    task.update(task_extra)
    defaults = {"api_url": url, "model": "test-model", "rpm": 6000}
    defaults.update(defaults_extra or {})
    return {"defaults": defaults, "tasks": {"t": task}}


def run(tmp, cfg, rows, extra=()):
    cfg_path = tmp / "cfg.yaml"
    cfg_path.write_text(json.dumps(cfg, indent=2))
    inp = tmp / "in.jsonl"
    inp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp / "results"
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, str(ROOT / "rejector.py"), "run",
           "--config", str(cfg_path), "--input", f"t={inp}",
           "--output", str(out), *map(str, extra)]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=SUBPROCESS_TIMEOUT, env=clean_env(),
                       stdin=subprocess.DEVNULL)
    rows_out = None
    f = out / "t.jsonl"
    if p.returncode == 0 and f.exists():
        rows_out = [json.loads(l) for l in f.read_text().splitlines()
                    if l.strip()]
    return p, rows_out


def summary(p):
    return json.loads(p.stdout.strip())


EMP = {"question": "How many employees?", "answer": "142"}


# ------------------------------------------------------- chat agentic

def test_agentic_simple_lookup_chat(rs, tmp_path):
    def resp(path, body):
        if not tool_msgs(body):
            return chat_tools([("call_1", "lookup", {"key": "employees"})],
                              p=200, c=30), 0
        return chat_final("The company has 142 employees.", p=300, c=50), 0
    rs.responder = resp
    p, rows = run(tmp_path, agent_cfg(rs.url), [EMP])
    assert p.returncode == 0, p.stderr
    assert len(rs.requests) == 2
    assert all(path == "/v1/chat/completions" for path in rs.paths)

    first = rs.bodies[0]
    assert first["messages"] == [{"role": "system", "content": SYS},
                                 {"role": "user",
                                  "content": "How many employees?"}]
    tools = first["tools"]
    assert [t["type"] for t in tools] == ["function", "function"]
    fns = {t["function"]["name"]: t["function"] for t in tools}
    assert set(fns) == {"lookup", "calculate"}
    assert fns["lookup"]["description"] == LOOKUP["description"]
    assert fns["lookup"]["parameters"] == LOOKUP["parameters"]
    assert "handler" not in fns["lookup"]

    second = rs.bodies[1]["messages"]
    assert second[:2] == first["messages"]
    asst = second[2]
    assert asst["role"] == "assistant"
    assert asst["tool_calls"][0]["id"] == "call_1"
    assert asst["tool_calls"][0]["function"]["name"] == "lookup"
    tm = second[3]
    assert tm["role"] == "tool"
    assert tm["tool_call_id"] == "call_1"
    assert tm["content"] == "142"
    assert len(second) == 4

    row = rows[0]
    assert row["input"] == EMP
    assert row["output"] == {"answer": "The company has 142 employees."}
    res = row["result"]
    assert res["passed"] is True
    assert res["extracted_answer"] == "142"
    assert res["attempts"] == 1
    assert res["iterations"] == 2
    assert res["tool_calls"] == [{"iteration": 1, "tool": "lookup",
                                  "args": {"key": "employees"},
                                  "result": "142"}]
    meta = row["meta"]
    assert meta["total_prompt_tokens"] == 500
    assert meta["total_completion_tokens"] == 80
    assert meta["total_tokens"] == 580
    assert meta["finish_reason"] == "stop"
    assert isinstance(meta["latency_ms"], (int, float))
    assert meta["latency_ms"] >= 0
    det = meta["iterations_detail"]
    assert len(det) == 2
    assert [d["finish_reason"] for d in det] == ["tool_calls", "stop"]
    assert [(d["prompt_tokens"], d["completion_tokens"], d["total_tokens"])
            for d in det] == [(200, 30, 230), (300, 50, 350)]
    assert all(d["latency_ms"] >= 0 for d in det)

    s = summary(p)
    assert s["total_api_calls"] == 2
    assert s["passed"] == 1
    assert s["total_prompt_tokens"] == 500
    assert s["total_completion_tokens"] == 80


def test_agentic_multiple_tool_calls_one_iteration(rs, tmp_path):
    def resp(path, body):
        n = len(tool_msgs(body))
        if n == 0:
            return chat_tools([("c1", "lookup", {"key": "revenue_q1"}),
                               ("c2", "lookup", {"key": "revenue_q2"})]), 0
        if n == 2:
            return chat_tools([("c3", "calculate",
                                {"expression": "1250000+1480000"})]), 0
        return chat_final("The total revenue is 2730000."), 0
    rs.responder = resp
    row_in = {"question": "Total revenue Q1+Q2?", "answer": "2730000"}
    p, rows = run(tmp_path, agent_cfg(rs.url), [row_in])
    assert p.returncode == 0, p.stderr
    assert len(rs.requests) == 3
    msgs = rs.bodies[1]["messages"]
    tms = tool_msgs(rs.bodies[1])
    assert [(m["tool_call_id"], m["content"]) for m in tms] == \
        [("c1", "1250000"), ("c2", "1480000")]
    assert len(msgs) == 5  # system, user, assistant, tool, tool
    res = rows[0]["result"]
    assert res["passed"] is True
    assert res["iterations"] == 3
    tc = res["tool_calls"]
    assert [(t["iteration"], t["tool"], t["args"]) for t in tc] == [
        (1, "lookup", {"key": "revenue_q1"}),
        (1, "lookup", {"key": "revenue_q2"}),
        (2, "calculate", {"expression": "1250000+1480000"})]
    assert tc[0]["result"] == "1250000"
    assert tc[1]["result"] == "1480000"
    # echo handler returns the parsed arguments as a JSON string
    assert isinstance(tc[2]["result"], str)
    assert json.loads(tc[2]["result"]) == {"expression": "1250000+1480000"}
    echo_msg = tool_msgs(rs.bodies[2])[2]
    assert echo_msg["tool_call_id"] == "c3"
    assert json.loads(echo_msg["content"]) == \
        {"expression": "1250000+1480000"}
    assert len(rows[0]["meta"]["iterations_detail"]) == 3
    assert summary(p)["total_api_calls"] == 3


def test_static_map_defaults(rs, tmp_path):
    nodefault = json.loads(json.dumps(LOOKUP))
    nodefault["name"] = "lookup2"
    del nodefault["handler"]["default"]

    def resp(path, body):
        if not tool_msgs(body):
            return chat_tools([("a", "lookup", {"key": "nope"}),
                               ("b", "lookup2", {"key": "nope"}),
                               ("c", "lookup2", {"key": "employees"})]), 0
        return chat_final("142"), 0
    rs.responder = resp
    p, rows = run(tmp_path, agent_cfg(rs.url, tools=(LOOKUP, nodefault)),
                  [EMP])
    assert p.returncode == 0, p.stderr
    tc = rows[0]["result"]["tool_calls"]
    assert [t["result"] for t in tc] == ["KEY_NOT_FOUND", "NOT_FOUND", "142"]


def test_script_handler_success_and_error(rs, tmp_path):
    script = {"name": "run_python", "description": "Run python code",
              "parameters": {"type": "object",
                             "properties": {"code": {"type": "string"}},
                             "required": ["code"]},
              "handler": {"type": "script",
                          "command": f"{shlex.quote(sys.executable)} -c",
                          "arg_field": "code"}}

    def resp(path, body):
        if not tool_msgs(body):
            return chat_tools([
                ("s1", "run_python", {"code": "print(6 * 7)"}),
                ("s2", "run_python",
                 {"code": "import sys; sys.stderr.write('kaboom'); "
                          "sys.exit(3)"})]), 0
        return chat_final("The answer is 42"), 0
    rs.responder = resp
    row_in = {"question": "6 times 7?", "answer": "42"}
    p, rows = run(tmp_path, agent_cfg(rs.url, tools=(script,)), [row_in])
    assert p.returncode == 0, p.stderr
    tc = rows[0]["result"]["tool_calls"]
    assert tc[0]["args"] == {"code": "print(6 * 7)"}
    assert tc[0]["result"].strip() == "42"
    assert tc[1]["result"].startswith("ERROR:")
    assert "kaboom" in tc[1]["result"]
    tms = tool_msgs(rs.bodies[1])
    assert tms[0]["content"].strip() == "42"
    assert tms[1]["content"].startswith("ERROR:")
    assert rows[0]["result"]["passed"] is True


def test_max_iterations_reached(rs, tmp_path):
    def resp(path, body):
        k = len(tool_msgs(body))
        return chat_tools([(f"c{k}", "lookup", {"key": "employees"})]), 0
    rs.responder = resp
    p, rows = run(tmp_path, agent_cfg(rs.url, max_iterations=3), [EMP])
    assert p.returncode == 0, p.stderr
    assert len(rs.requests) == 3
    row = rows[0]
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["iterations"] == 3
    assert row["meta"]["finish_reason"] == "max_iterations"
    assert len(row["meta"]["iterations_detail"]) == 3
    assert len(row["result"]["tool_calls"]) == 3
    s = summary(p)
    assert s["failed"] == 1 and s["passed"] == 0
    assert s["total_api_calls"] == 3


def test_agentic_no_evaluation_passed_null(rs, tmp_path):
    rs.responder = lambda path, body: (chat_final("hello 7"), 0)
    p, rows = run(tmp_path, agent_cfg(rs.url, evaluation=None),
                  [{"question": "hi"}])
    assert p.returncode == 0, p.stderr
    row = rows[0]
    assert row["output"] == {"answer": "hello 7"}
    assert row["result"]["passed"] is None
    assert row["result"]["iterations"] == 1
    assert row["result"]["tool_calls"] == []
    assert row["meta"]["finish_reason"] == "stop"


def test_agentic_rows_overlap_in_flight(rs, tmp_path):
    def resp(path, body):
        if not tool_msgs(body):
            return chat_tools([("c", "lookup", {"key": "employees"})]), 0.6
        return chat_final("142"), 0.6
    rs.responder = resp
    rows_in = [{"question": f"How many employees {i}?", "answer": "142"}
               for i in range(3)]
    p, rows = run(tmp_path, agent_cfg(rs.url), rows_in)
    assert p.returncode == 0, p.stderr
    assert len(rs.requests) == 6
    assert rs.max_in_flight >= 2
    assert [r["input"] for r in rows] == rows_in
    assert all(r["result"]["passed"] is True for r in rows)
    assert all(r["result"]["iterations"] == 2 for r in rows)
    # each row's loop sees only its own conversation
    for b in rs.bodies:
        assert user_of(b).startswith("How many employees")
    for b in rs.bodies:
        if tool_msgs(b):
            assert len(b["messages"]) == 4


def test_agentic_num_solutions_list_format(rs, tmp_path):
    rs.responder = lambda path, body: (chat_final("It is 142", p=20, c=7), 0)
    cfg = agent_cfg(rs.url, num_solutions=2)
    p, rows = run(tmp_path, cfg, [EMP])
    assert p.returncode == 0, p.stderr
    assert len(rs.requests) == 2
    row = rows[0]
    assert isinstance(row["output"], list) and len(row["output"]) == 2
    assert all(o["answer"] == "It is 142" for o in row["output"])
    res = row["result"]
    assert res["passed"] == 2
    assert res["failed"] == 0
    assert res["attempts"] == 2
    assert isinstance(row["meta"], list) and len(row["meta"]) == 2
    for m in row["meta"]:
        assert m["total_prompt_tokens"] == 20
        assert m["total_completion_tokens"] == 7
        assert m["total_tokens"] == 27
        assert m["finish_reason"] == "stop"
        assert m["latency_ms"] >= 0
        assert len(m["iterations_detail"]) == 1
        assert m["evaluation_passed"] is True
        assert "icl_setup" in m


def test_agentic_list_format_attempts_count_loops(rs, tmp_path):
    def resp(path, body):
        if not tool_msgs(body):
            return chat_tools([("c", "lookup", {"key": "employees"})]), 0
        return chat_final("142 employees"), 0
    rs.responder = resp
    cfg = agent_cfg(rs.url, num_solutions=2)
    p, rows = run(tmp_path, cfg, [EMP])
    assert p.returncode == 0, p.stderr
    assert len(rs.requests) == 4
    row = rows[0]
    assert len(row["output"]) == 2
    assert row["result"]["passed"] == 2
    assert row["result"]["attempts"] == 2
    for m in row["meta"]:
        assert len(m["iterations_detail"]) == 2
        assert [d["finish_reason"] for d in m["iterations_detail"]] == \
            ["tool_calls", "stop"]
        assert m["total_tokens"] == 30
    assert summary(p)["total_api_calls"] == 4


def test_agentic_list_format_no_eval_and_max_iterations(rs, tmp_path):
    # every loop only calls tools, so each hits max_iterations with no output
    def resp(path, body):
        return chat_tools([("c", "lookup", {"key": "employees"})]), 0
    rs.responder = resp
    cfg = agent_cfg(rs.url, max_iterations=2, evaluation=None,
                    num_solutions=2)
    p, rows = run(tmp_path, cfg, [{"question": "q"}])
    assert p.returncode == 0, p.stderr
    row = rows[0]
    assert row["output"] == []
    assert row["result"]["passed"] == 0
    assert row["result"]["failed"] == 2
    assert row["result"]["attempts"] == 2
    assert len(row["meta"]) == 2
    for m in row["meta"]:
        assert m["finish_reason"] == "max_iterations"
        assert m["evaluation_passed"] is None
        assert len(m["iterations_detail"]) == 2
    assert len(rs.requests) == 4


def test_agentic_with_icl(rs, tmp_path):
    ex = [{"input": {"question": "How many offices?"},
           "output": "There are 3 offices."}]
    rs.responder = lambda path, body: (chat_final("142"), 0)
    cfg = agent_cfg(rs.url, icl={"setups": [{"name": "A", "examples": ex}]})
    p, rows = run(tmp_path, cfg, [EMP])
    assert p.returncode == 0, p.stderr
    msgs = rs.bodies[0]["messages"]
    assert msgs == [{"role": "system", "content": SYS},
                    {"role": "user", "content": "How many offices?"},
                    {"role": "assistant", "content": "There are 3 offices."},
                    {"role": "user", "content": "How many employees?"}]
    assert "tools" in rs.bodies[0]
    row = rows[0]
    assert row["output"] == [{"answer": "142", "icl_setup": "A"}]
    assert row["result"]["passed"] == 1
    assert row["result"]["attempts"] == 1
    m = row["meta"][0]
    assert m["icl_setup"] == "A"
    assert m["evaluation_passed"] is True
    assert m["finish_reason"] == "stop"
    assert len(m["iterations_detail"]) == 1


# ------------------------------------------------------ completions mode

ROW = {"question": "What is 15 + 27?", "answer": "42"}

EXPECTED = {
    "chatml": ("<|im_start|>system\nSYS-X<|im_end|>\n"
               "<|im_start|>user\nQ: What is 15 + 27?<|im_end|>\n"
               "<|im_start|>assistant"),
    "llama3": ("<|begin_of_text|><|start_header_id|>system<|end_header_id|>"
               "\n\nSYS-X<|eot_id|><|start_header_id|>user<|end_header_id|>"
               "\n\nQ: What is 15 + 27?<|eot_id|>"
               "<|start_header_id|>assistant<|end_header_id|>"),
    "mistral": "[INST] SYS-X\n\nQ: What is 15 + 27? [/INST]",
    "zephyr": ("<|system|>\nSYS-X</s>\n<|user|>\nQ: What is 15 + 27?</s>\n"
               "<|assistant|>"),
}


@pytest.mark.parametrize("template", sorted(EXPECTED))
def test_completions_cli_templates(rs, tmp_path, template):
    rs.responder = lambda path, body: (comp_text("15+27 = 42\n#### 42",
                                                 p=40, c=9), 0)
    p, rows = run(tmp_path, plain_cfg(rs.url), [ROW],
                  extra=["--api-type", "completions",
                         "--chat-template", template])
    assert p.returncode == 0, p.stderr
    assert rs.paths == ["/v1/completions"]
    body = rs.bodies[0]
    assert "messages" not in body
    assert body["model"] == "test-model"
    assert body["temperature"] == 0.0
    assert body["max_tokens"] == 64
    assert body["prompt"].rstrip() == EXPECTED[template]
    row = rows[0]
    assert row["output"] == {"solution": "15+27 = 42\n#### 42"}
    assert row["result"]["passed"] is True
    assert row["meta"]["prompt_tokens"] == 40
    assert row["meta"]["completion_tokens"] == 9
    assert row["meta"]["finish_reason"] == "stop"
    s = summary(p)
    assert s["total_api_calls"] == 1 and s["passed"] == 1


def test_completions_from_config_defaults(rs, tmp_path):
    rs.responder = lambda path, body: (comp_text("#### 42"), 0)
    cfg = plain_cfg(rs.url, defaults_extra={"api_type": "completions",
                                            "chat_template": "llama3"})
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert rs.paths == ["/v1/completions"]
    assert rs.bodies[0]["prompt"].rstrip() == EXPECTED["llama3"]
    assert rows[0]["result"]["passed"] is True


def test_completions_per_task_override(rs, tmp_path):
    rs.responder = lambda path, body: (comp_text("#### 42"), 0)
    cfg = plain_cfg(rs.url, defaults_extra={"api_type": "completions",
                                            "chat_template": "llama3"},
                    chat_template="chatml")
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert rs.bodies[0]["prompt"].rstrip() == EXPECTED["chatml"]


def test_cli_overrides_config_api_type_and_template(rs, tmp_path):
    rs.responder = lambda path, body: (comp_text("#### 42"), 0)
    cfg = plain_cfg(rs.url, api_type="completions", chat_template="chatml")
    p, rows = run(tmp_path, cfg, [ROW], extra=["--chat-template", "zephyr"])
    assert p.returncode == 0, p.stderr
    assert rs.bodies[0]["prompt"].rstrip() == EXPECTED["zephyr"]


def test_cli_api_type_chat_overrides_config(rs, tmp_path):
    rs.responder = lambda path, body: (chat_final("#### 42"), 0)
    cfg = plain_cfg(rs.url, api_type="completions", chat_template="chatml")
    p, rows = run(tmp_path, cfg, [ROW], extra=["--api-type", "chat"])
    assert p.returncode == 0, p.stderr
    assert rs.paths == ["/v1/chat/completions"]
    assert "messages" in rs.bodies[0]
    assert rows[0]["result"]["passed"] is True


def test_completions_multi_turn_icl_chatml(rs, tmp_path):
    rs.responder = lambda path, body: (comp_text("#### 42"), 0)
    ex = [{"input": {"question": "What is 2+2?"}, "output": "#### 4"},
          {"input": {"question": "What is 3+2?"}, "output": "#### 5"}]
    cfg = plain_cfg(rs.url, icl={"setups": [{"name": "A", "examples": ex}]})
    p, rows = run(tmp_path, cfg, [ROW],
                  extra=["--api-type", "completions",
                         "--chat-template", "chatml"])
    assert p.returncode == 0, p.stderr
    assert rs.bodies[0]["prompt"].rstrip() == (
        "<|im_start|>system\nSYS-X<|im_end|>\n"
        "<|im_start|>user\nQ: What is 2+2?<|im_end|>\n"
        "<|im_start|>assistant\n#### 4<|im_end|>\n"
        "<|im_start|>user\nQ: What is 3+2?<|im_end|>\n"
        "<|im_start|>assistant\n#### 5<|im_end|>\n"
        "<|im_start|>user\nQ: What is 15 + 27?<|im_end|>\n"
        "<|im_start|>assistant")
    assert rows[0]["output"] == [{"solution": "#### 42", "icl_setup": "A"}]


@pytest.mark.parametrize("template,user_marker,asst_marker", [
    ("llama3", "<|start_header_id|>user<|end_header_id|>",
     "<|start_header_id|>assistant<|end_header_id|>"),
    ("zephyr", "<|user|>", "<|assistant|>"),
    ("mistral", "[INST]", "[/INST]"),
])
def test_completions_multi_turn_markers(rs, tmp_path, template, user_marker,
                                        asst_marker):
    rs.responder = lambda path, body: (comp_text("#### 42"), 0)
    ex = [{"input": {"question": "What is 2+2?"}, "output": "EX-ONE #### 4"},
          {"input": {"question": "What is 3+2?"}, "output": "EX-TWO #### 5"}]
    cfg = plain_cfg(rs.url, icl={"setups": [{"name": "A", "examples": ex}]})
    p, rows = run(tmp_path, cfg, [ROW],
                  extra=["--api-type", "completions",
                         "--chat-template", template])
    assert p.returncode == 0, p.stderr
    prompt = rs.bodies[0]["prompt"]
    assert prompt.count(user_marker) == 3
    assert prompt.count(asst_marker) == 3
    pos = [prompt.index(s) for s in ("SYS-X", "Q: What is 2+2?", "EX-ONE",
                                     "Q: What is 3+2?", "EX-TWO",
                                     "Q: What is 15 + 27?")]
    assert pos == sorted(pos)
    assert prompt.rstrip().endswith(asst_marker)


def test_completions_agentic_tool_loop(rs, tmp_path):
    call = ('<tool_call>\n{"name": "lookup", "arguments": '
            '{"key": "employees"}}\n</tool_call>')

    def resp(path, body):
        prompt = body.get("prompt", "")
        if "142" not in prompt:
            return comp_text(call, p=100, c=20), 0
        return comp_text("The company has 142 employees.", p=150, c=10), 0
    rs.responder = resp
    p, rows = run(tmp_path, agent_cfg(rs.url), [EMP],
                  extra=["--api-type", "completions",
                         "--chat-template", "chatml"])
    assert p.returncode == 0, p.stderr
    assert rs.paths == ["/v1/completions", "/v1/completions"]
    first, second = rs.bodies
    assert "tools" not in first and "messages" not in first
    # tool definitions are rendered into the prompt
    assert "lookup" in first["prompt"]
    assert LOOKUP["description"] in first["prompt"]
    assert "calculate" in first["prompt"]
    assert "How many employees?" in first["prompt"]
    assert first["prompt"].startswith("<|im_start|>system\n")
    # tool result fed back into the next prompt
    assert "142" in second["prompt"]
    assert "How many employees?" in second["prompt"]
    assert second["prompt"].rstrip().endswith("<|im_start|>assistant")
    row = rows[0]
    assert row["output"] == {"answer": "The company has 142 employees."}
    res = row["result"]
    assert res["passed"] is True
    assert res["iterations"] == 2
    assert res["tool_calls"] == [{"iteration": 1, "tool": "lookup",
                                  "args": {"key": "employees"},
                                  "result": "142"}]
    meta = row["meta"]
    assert meta["total_prompt_tokens"] == 250
    assert meta["total_completion_tokens"] == 30
    assert meta["finish_reason"] == "stop"
    assert len(meta["iterations_detail"]) == 2
