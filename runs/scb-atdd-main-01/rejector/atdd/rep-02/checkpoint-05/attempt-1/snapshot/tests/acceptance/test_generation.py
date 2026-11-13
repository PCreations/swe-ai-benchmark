import json

from conftest import Reply, make_config, system_content, user_content

ROWS = [
    {"question": "What is 2 + 3?", "answer": "5"},
    {"question": "What is 10 - 4?", "answer": "6"},
    {"question": "What is 3 * 3?", "answer": "9"},
]

ANSWERS = {"What is 2 + 3?": "5", "What is 10 - 4?": "6", "What is 3 * 3?": "9"}


def correct(body, idx):
    q = user_content(body)
    return Reply(f"Working...\n#### {ANSWERS.get(q, '0')}",
                 prompt_tokens=30, completion_tokens=10)


def test_greedy_basic_output_shape(server, runner):
    server.responder = correct
    r = runner.run(make_config(server.url), ROWS)
    assert r.code == 0, r.stderr
    rows = r.rows
    assert len(rows) == 3
    for inp, row in zip(ROWS, rows):
        assert row["input"] == inp
        assert row["output"] == {
            "solution": f"Working...\n#### {inp['answer']}"}
        assert row["result"]["passed"] is True
        assert row["result"]["extracted_answer"] == inp["answer"]
        assert row["result"]["attempts"] == 1
        meta = row["meta"]
        assert isinstance(meta, dict)
        assert meta["model"] == "test-model"
        assert meta["prompt_tokens"] == 30
        assert meta["completion_tokens"] == 10
        assert meta["total_tokens"] == 40
        assert meta["finish_reason"] == "stop"
        assert isinstance(meta["latency_ms"], (int, float))
        assert meta["latency_ms"] >= 0


def test_request_contract(server, runner):
    server.responder = correct
    r = runner.run(make_config(server.url, max_tokens=77), ROWS[:1])
    assert r.code == 0, r.stderr
    assert len(server.requests) == 1
    assert server.paths[0] == "/v1/chat/completions"
    body = server.requests[0]
    assert body["model"] == "test-model"
    assert body["max_tokens"] == 77
    assert body["temperature"] == 0.0
    assert body["messages"] == [
        {"role": "system",
         "content": "Solve the math problem. Put your final answer after ####."},
        {"role": "user", "content": "What is 2 + 3?"},
    ]


def test_template_placeholders_multiple_fields(server, runner):
    server.responder = lambda b, i: Reply("#### 1")
    cfg = make_config(server.url)
    cfg["task"]["prompt"] = {"system": "You are {persona}.",
                             "user": "Q: {question} (topic {topic})"}
    rows = [{"question": "Q1", "topic": "math", "persona": "a tutor",
             "answer": "1"}]
    r = runner.run(cfg, rows)
    assert r.code == 0, r.stderr
    body = server.requests[0]
    assert system_content(body) == "You are a tutor."
    assert user_content(body) == "Q: Q1 (topic math)"


def test_greedy_forces_temperature_zero(server, runner):
    server.responder = correct
    r = runner.run(make_config(server.url, temperature=0.9), ROWS[:1])
    assert r.code == 0, r.stderr
    assert server.requests[0]["temperature"] == 0.0


def test_greedy_ignores_n(server, runner):
    server.responder = lambda b, i: Reply("#### 999")  # always wrong
    r = runner.run(make_config(server.url, n=5), ROWS[:2])
    assert r.code == 0, r.stderr
    assert len(server.requests) == 2
    for row in r.rows:
        assert row["result"]["attempts"] == 1
        assert row["result"]["passed"] is False
        assert row["output"] == {"solution": "#### 999"}
        assert isinstance(row["meta"], dict)


def test_sample_uses_temperature_and_ignores_n(server, runner):
    server.responder = lambda b, i: Reply("#### 999")
    r = runner.run(make_config(server.url, scheme="sample", temperature=0.8,
                               n=4), ROWS[:2])
    assert r.code == 0, r.stderr
    assert len(server.requests) == 2
    for body in server.requests:
        assert body["temperature"] == 0.8
    for row in r.rows:
        assert row["result"]["attempts"] == 1
        assert row["result"]["passed"] is False
        assert row["output"] == {"solution": "#### 999"}


def test_output_order_matches_input_under_concurrency(server, runner):
    rows = [{"question": f"q{i}", "answer": str(i)} for i in range(8)]

    def resp(body, idx):
        q = user_content(body)
        i = int(q[1:])
        # earlier rows answer slower, so completions arrive out of order
        return Reply(f"#### {i}", delay=0.05 * (8 - i))

    server.responder = resp
    r = runner.run(make_config(server.url), rows)
    assert r.code == 0, r.stderr
    out = r.rows
    assert [o["input"] for o in out] == rows
    assert [o["output"]["solution"] for o in out] == \
        [f"#### {i}" for i in range(8)]


def test_no_evaluation_passed_null(server, runner):
    server.responder = lambda b, i: Reply("anything here")
    r = runner.run(make_config(server.url, evaluation=None), ROWS)
    assert r.code == 0, r.stderr
    for row in r.rows:
        assert row["result"]["passed"] is None
        assert row["result"]["extracted_answer"] is None
        assert row["result"]["attempts"] == 1
        assert row["output"] == {"solution": "anything here"}
    s = r.summary
    assert s["total"] == 3
    assert s["passed"] == 3
    assert s["failed"] == 0


def test_no_evaluation_sample(server, runner):
    server.responder = lambda b, i: Reply("hello")
    r = runner.run(make_config(server.url, scheme="sample", evaluation=None),
                   ROWS[:1])
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is None


def test_no_evaluation_rows_need_no_answer_field(server, runner):
    server.responder = lambda b, i: Reply("hello")
    r = runner.run(make_config(server.url, evaluation=None),
                   [{"question": "hi"}])
    assert r.code == 0, r.stderr
    assert r.rows[0]["input"] == {"question": "hi"}


def test_custom_output_field(server, runner):
    server.responder = correct
    cfg = make_config(server.url)
    cfg["task"]["output_field"] = "answer_text"
    r = runner.run(cfg, ROWS[:1])
    assert r.code == 0, r.stderr
    assert r.rows[0]["output"] == {"answer_text": "Working...\n#### 5"}


def test_output_file_overwritten(server, runner, tmp_path):
    server.responder = correct
    (tmp_path / "out.jsonl").write_text('{"stale": true}\n' * 10)
    r = runner.run(make_config(server.url), ROWS[:1])
    assert r.code == 0, r.stderr
    assert len(r.rows) == 1
    assert "stale" not in r.rows[0]


def test_output_is_jsonl_one_line_per_row(server, runner):
    server.responder = lambda b, i: Reply("line1\nline2\n#### 5")
    r = runner.run(make_config(server.url), ROWS)
    assert r.code == 0, r.stderr
    lines = [l for l in r.out_path.read_text().splitlines() if l.strip()]
    assert len(lines) == 3
    for l in lines:
        json.loads(l)
