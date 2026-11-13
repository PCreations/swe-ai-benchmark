"""In-process tests for part 5 (no sockets): the HTTP opener is replaced by a
fake that calls a Python responder, so these run even where binding local
ports is not permitted."""

import importlib.util
import io
import json
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

_spec = importlib.util.spec_from_file_location("rejector_p5", Path(__file__).resolve().parents[1] / "rejector.py")
rj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rj)


class FakeOpener:
    def __init__(self, responder, delay=0.0):
        self.responder = responder
        self.delay = delay
        self.lock = threading.Lock()
        self.requests = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.counters = {}

    def bump(self, key):
        with self.lock:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

    def open(self, req, timeout=None):
        body = json.loads(req.data)
        with self.lock:
            self.requests.append(body)
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                time.sleep(self.delay)
            content, usage = self.responder(body, self)
        finally:
            with self.lock:
                self.in_flight -= 1
        usage = usage or {"prompt_tokens": 10, "completion_tokens": 5}
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": content},
                                        "finish_reason": "stop"}],
                           "usage": usage}).encode()

        class Resp:
            status = 200

            def read(self_inner):
                return data

            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *a):
                return False

        return Resp()


def user_msg(body):
    return [m["content"] for m in body["messages"] if m["role"] == "user"][-1]


def echo(usage=None):
    return lambda body, srv: ("#### %s" % user_msg(body).split()[-1], dict(usage) if usage else None)


@pytest.fixture
def fake(monkeypatch):
    def make(responder, delay=0.0):
        f = FakeOpener(responder, delay)
        monkeypatch.setattr(rj, "_OPENER", f)
        return f
    return make


def task(**over):
    t = {"name": "t", "api_url": "http://fake", "model": "m",
         "prompt": {"system": "Solve.", "user": "{question}"},
         "generation": {"scheme": "greedy", "max_tokens": 64},
         "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
         "output_field": "solution"}
    t.update(over)
    return t


def rows(n):
    return [{"question": "q %d" % i, "answer": str(i)} for i in range(n)]


def go(tmp_path, config, data, extra=(), out=None):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump(config))
    inp = tmp_path / "d.jsonl"
    inp.write_text("".join(json.dumps(r) + "\n" for r in data))
    out = out or tmp_path / "o.jsonl"
    so, se = io.StringIO(), io.StringIO()
    with redirect_stdout(so), redirect_stderr(se):
        code = rj.main(["run", "--config", str(cfg), "--input", str(inp), "--output", str(out), *extra])
    res = [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []
    summary = json.loads(so.getvalue().strip().splitlines()[-1]) if so.getvalue().strip() else None
    return code, res, summary, se.getvalue()


COST = {"prompt_cost_per_1k": 0.01, "completion_cost_per_1k": 0.03}
U1K = {"prompt_tokens": 1000, "completion_tokens": 500}


def test_limiter_rpm_sliding_window():
    lim = rj.Limiter(rpm=2)
    lim.acquire(1)
    lim.acquire(1)
    t = threading.Thread(target=lim.acquire, args=(1,), daemon=True)
    t.start()
    t.join(0.5)
    assert t.is_alive()


def test_limiter_tpm_reservation_replaced_by_actual():
    lim = rj.Limiter(tpm=1500)
    e = lim.acquire(904)
    t = threading.Thread(target=lim.acquire, args=(904,), daemon=True)
    t.start()
    t.join(0.4)
    assert t.is_alive()
    lim.record(e, 15)
    t.join(1.0)
    assert not t.is_alive()


def test_cost_and_order_and_concurrency(tmp_path, fake):
    def responder(body, srv):
        i = int(user_msg(body).split()[-1])
        time.sleep((6 - i) * 0.03)
        return "#### %d" % i, U1K
    f = fake(responder)
    code, res, s, _ = go(tmp_path, {"task": task(cost=dict(COST, budget=50),
                                                  rate_limits={"max_concurrent": 3})}, rows(6))
    assert code == 0
    assert [r["input"] for r in res] == rows(6)
    assert f.max_in_flight <= 3
    assert s["cost"]["total"] == pytest.approx(0.15)
    assert s["cost"]["budget_remaining"] == pytest.approx(49.85)
    assert s["cost"]["budget_exceeded"] is False


def test_budget_stop(tmp_path, fake):
    f = fake(echo(U1K))
    code, res, s, _ = go(tmp_path, {"task": task(cost=COST, rate_limits={"max_concurrent": 1})},
                         rows(10), ["--budget", "0.06"])
    assert code == 0 and len(f.requests) == 3 and len(res) == 3
    assert s["cost"]["budget_exceeded"] is True


def test_schema_and_rejection(tmp_path, fake):
    schema = {"type": "object", "required": ["code", "explanation"],
              "properties": {"code": {"type": "string"}, "explanation": {"type": "string"}}}
    answers = {"p": ["not json", json.dumps({"code": "y"}), json.dumps({"code": "y", "explanation": "e"})],
               "q": ["nope"]}

    def responder(body, srv):
        u = user_msg(body)
        k = srv.bump(u)
        return answers[u][min(k, len(answers[u])) - 1], None
    fake(responder)
    t = task(output_schema=schema, generation={"scheme": "rejection", "temperature": 0.5, "n": 3})
    del t["evaluation"]
    code, res, s, _ = go(tmp_path, {"task": t}, [{"question": "p"}, {"question": "q"}])
    assert code == 0
    assert res[0]["output"] == {"solution": {"code": "y", "explanation": "e"}}
    assert res[0]["result"]["attempts"] == 3
    assert res[1]["output"] is None and res[1]["result"]["passed"] is False


def test_schema_greedy_failure(tmp_path, fake):
    fake(lambda b, s: (json.dumps({"code": "x"}), None))
    t = task(output_schema={"type": "object", "required": ["explanation"]})
    del t["evaluation"]
    code, res, s, _ = go(tmp_path, {"task": t}, [{"question": "p"}])
    r = res[0]
    assert r["output"] is None and r["result"]["passed"] is False
    assert r["result"]["schema_error"] == "Missing required field: explanation"
    assert s["failed"] == 1


def test_resume(tmp_path, fake):
    f = fake(echo())
    data = rows(4)
    out = tmp_path / "o.jsonl"
    prior = "".join(json.dumps({"input": r, "output": {"solution": "x"},
                                "result": {"passed": True}}) + "\n" for r in data[:2])
    out.write_text(prior)
    code, res, s, _ = go(tmp_path, {"task": task()}, data, ["--resume"], out=out)
    assert out.read_text().startswith(prior)
    assert [r["input"] for r in res] == data
    assert len(f.requests) == 2
    assert s["total"] == 2 and s["resumed_from"] == 2


def test_dry_run(tmp_path, fake):
    f = fake(echo())
    code, res, s, _ = go(tmp_path, {"task": task(rate_limits={"rpm": 60}, cost=COST)}, rows(30), ["--dry-run"])
    assert code == 0 and f.requests == []
    assert s["total_inputs"] == 30 and s["est_time_minutes"] == pytest.approx(0.5)
    assert s["tasks"]["t"]["est_completion_tokens"] == 30 * 64


def test_progress(tmp_path, fake):
    fake(echo(U1K))
    code, res, s, err = go(tmp_path, {"task": task(cost=COST)}, rows(10), ["--progress"])
    last = [l for l in err.splitlines() if "complete" in l][-1]
    assert last.startswith("[10/10] 100% complete | 10 passed, 0 failed | ")
    assert "$0.25 spent" in last and "ETA:" in last
