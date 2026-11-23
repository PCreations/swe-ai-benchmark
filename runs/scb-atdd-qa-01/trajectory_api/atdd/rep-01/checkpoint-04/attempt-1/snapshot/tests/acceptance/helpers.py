import base64
import copy
import json
import re
from urllib.parse import urlencode

UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def step(role, content="x", it=None, ot=None, cost=None):
    return {"role": role, "content": content, "input_tokens": it,
            "output_tokens": ot, "cost": cost}


def asst(ot, cost, it=1, content="answer"):
    return step("assistant", content, it, ot, cost)


def example_doc(task="cot_math_gsm8k"):
    return {
        "date": "2025-10-12T00:00:00Z",
        "task": task,
        "environment": "local-sim",
        "model": "gpt-x-pro",
        "framework": "my-agent-v2",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "trajectory": [
            step("system", "You are helpful."),
            step("user", "What is 2+2?"),
            asst(20, 0.0025, 12, "Thinking... Answer: 4"),
            step("environment", "graded: correct"),
            asst(28, 0.0039, 3, "Final answer: 4"),
        ],
    }


def doc(task, date="2025-10-12T00:00:00Z", environment="env", model="m",
        framework="fw", metrics=None, trajectory=None):
    return {
        "date": date,
        "task": task,
        "environment": environment,
        "model": model,
        "framework": framework,
        "metrics": {} if metrics is None else metrics,
        "trajectory": trajectory if trajectory is not None else [
            step("user", "hello"), asst(10, 0.5),
            step("environment", "done")],
    }


def clone(d):
    return copy.deepcopy(d)


def qs(**params):
    return urlencode({k: v for k, v in params.items() if v is not None})


def cursor(offset):
    return base64.b64encode(json.dumps({"offset": offset}).encode()).decode()


def assert_error(resp, status, code, field_path="__any__"):
    assert resp.status == status, (resp.status, resp.json)
    assert isinstance(resp.json, dict) and set(resp.json.keys()) == {"error"}, resp.json
    err = resp.json["error"]
    assert err["code"] == code, err
    assert isinstance(err["message"], str) and err["message"]
    assert "field_path" in err
    if field_path != "__any__":
        assert err["field_path"] == field_path, err


def create(client, d):
    r = client.post("/trajectories", d)
    assert r.status == 201, (r.status, r.json)
    return r.json


def base_derived(derived):
    """Part 4 adds tool_calls/tool_call_count to derived; compare the original keys."""
    return {k: derived[k] for k in ("steps", "final_output_tokens", "final_cost")
            if k in derived}
