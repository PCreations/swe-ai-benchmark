import copy
import re

UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
ZTS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def step(role, content="hello", inp=None, out=None, cost=None):
    return {
        "role": role,
        "content": content,
        "input_tokens": inp,
        "output_tokens": out,
        "cost": cost,
    }


def asst(content="answer", inp=1, out=1, cost=0.0):
    return step("assistant", content, inp, out, cost)


def example_doc(**overrides):
    doc = {
        "date": "2025-10-12T00:00:00Z",
        "task": "cot_math_gsm8k",
        "environment": "local-sim",
        "model": "gpt-x-pro",
        "framework": "my-agent-v2",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "trajectory": [
            step("system", "You are helpful."),
            step("user", "What is 2+2?"),
            asst("Thinking... Answer: 4", 12, 20, 0.0025),
            step("environment", "graded: correct"),
            asst("Final answer: 4", 3, 28, 0.0039),
        ],
    }
    doc.update(copy.deepcopy(overrides))
    return doc


def simple_doc(task, date="2025-10-12T00:00:00Z", model="m1", environment="env1",
               framework="fw1", trajectory=None, metrics=None):
    return {
        "date": date,
        "task": task,
        "environment": environment,
        "model": model,
        "framework": framework,
        "metrics": {} if metrics is None else metrics,
        "trajectory": trajectory if trajectory is not None else [
            step("user", "question for " + task),
            asst("reply", 5, 10, 0.5),
        ],
    }


def assert_error(resp, status, code, field_path="__any__"):
    assert resp.status == status, (resp.status, resp.raw)
    assert resp.content_type.lower().startswith("application/json"), resp.content_type
    assert isinstance(resp.json, dict), resp.raw
    err = resp.json.get("error")
    assert isinstance(err, dict), resp.json
    assert err.get("code") == code, err
    assert isinstance(err.get("message"), str) and err["message"], err
    assert "field_path" in err, err
    if field_path != "__any__":
        assert err["field_path"] == field_path, err
