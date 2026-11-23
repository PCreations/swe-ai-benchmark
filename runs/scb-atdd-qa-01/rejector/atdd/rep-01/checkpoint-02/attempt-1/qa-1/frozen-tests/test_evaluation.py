"""Acceptance tests for evaluation types and extract methods."""

from conftest import Reply, make_config, user_prompt


def bot(table):
    return lambda body, idx: Reply(table[user_prompt(body)])


def run_eval(server, run, evaluation, rows, table):
    server.handler = bot(table)
    cfg = make_config(server.url, scheme="greedy", evaluation=evaluation)
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    return r


def test_exact_match_last_number_integer_and_decimal(server, run):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}
    rows = [
        {"question": "q1", "answer": "8"},
        {"question": "q2", "answer": "2.25"},
        {"question": "q3", "answer": "12"},
    ]
    r = run_eval(server, run, ev, rows, {
        "q1": "5 + 3 = 8\n#### 8",
        "q2": "first 3.5 then 2.25",
        "q3": "I think 12 but actually 13",
    })
    out = r.rows
    assert out[0]["result"]["passed"] is True
    assert out[0]["result"]["extracted_answer"] == "8"
    assert out[1]["result"]["passed"] is True
    assert out[1]["result"]["extracted_answer"] == "2.25"
    assert out[2]["result"]["passed"] is False
    assert out[2]["result"]["extracted_answer"] == "13"
    assert r.summary["passed"] == 2
    assert r.summary["failed"] == 1


def test_exact_match_last_line(server, run):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "last_line"}
    rows = [{"question": "q1", "answer": "Final: blue"},
            {"question": "q2", "answer": "Final: blue"}]
    r = run_eval(server, run, ev, rows, {
        "q1": "Thinking...\nmore thinking\nFinal: blue\n\n",
        "q2": "Final: blue\nFinal: red",
    })
    out = r.rows
    assert out[0]["result"]["extracted_answer"] == "Final: blue"
    assert out[0]["result"]["passed"] is True
    assert out[1]["result"]["extracted_answer"] == "Final: red"
    assert out[1]["result"]["passed"] is False


def test_exact_match_full(server, run):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "full"}
    rows = [{"question": "q1", "answer": "yes"}, {"question": "q2", "answer": "yes"}]
    r = run_eval(server, run, ev, rows, {"q1": "yes", "q2": "yes indeed"})
    out = r.rows
    assert out[0]["result"]["passed"] is True
    assert out[0]["result"]["extracted_answer"] == "yes"
    assert out[1]["result"]["passed"] is False
    assert out[1]["result"]["extracted_answer"] == "yes indeed"


def test_contains(server, run):
    ev = {"type": "contains", "answer_field": "answer"}
    rows = [{"question": "q1", "answer": "Paris"}, {"question": "q2", "answer": "Paris"}]
    r = run_eval(server, run, ev, rows, {
        "q1": "The capital of France is Paris, of course.",
        "q2": "The capital of France is Lyon.",
    })
    out = r.rows
    assert out[0]["result"]["passed"] is True
    assert out[1]["result"]["passed"] is False
    assert out[1]["output"] == {"solution": "The capital of France is Lyon."}
    assert r.summary["passed"] == 1 and r.summary["failed"] == 1


def test_regex_does_not_need_answer_field(server, run):
    ev = {"type": "regex", "pattern": r"ANSWER: \d+"}
    rows = [{"question": "q1"}, {"question": "q2"}]
    r = run_eval(server, run, ev, rows, {"q1": "ANSWER: 12", "q2": "no idea"})
    out = r.rows
    assert out[0]["result"]["passed"] is True
    assert out[1]["result"]["passed"] is False
    assert r.summary["passed"] == 1 and r.summary["failed"] == 1


def test_rejection_with_regex(server, run):
    server.handler = lambda body, idx: Reply(["nope", "still nope", "ANSWER: 3"][min(idx, 2)])
    cfg = make_config(server.url, scheme="rejection", temperature=0.7, n=5,
                      evaluation={"type": "regex", "pattern": r"ANSWER: \d+"})
    r = run(cfg, [{"question": "q"}])
    assert r.returncode == 0, r.stderr
    o = r.rows[0]
    assert o["result"]["passed"] is True
    assert o["result"]["attempts"] == 3
    assert o["output"] == {"solution": "ANSWER: 3"}
    assert len(o["meta"]) == 3
