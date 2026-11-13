"""Part 2 evaluation additions exercised through single-task configs:
`letter` / `first_number` extract methods, `script` and `llm_judge` modes."""

import pytest

from conftest import Reply, make_config, system_content, user_content

JUDGE_SYSTEM = "You are a quality evaluator. Respond with only an integer."


def single(server, evaluation, scheme="greedy", **gen):
    cfg = make_config(server.url, scheme=scheme, evaluation=evaluation, **gen)
    return cfg


# ------------------------------------------------------------ letter extract

LETTER = {"type": "exact_match", "answer_field": "answer", "extract": "letter"}


@pytest.mark.parametrize("content,expected", [
    ("The answer is B) Paris", "B"),
    ("B", "B"),
    ("(C)", "C"),
    ("A) London", "A"),
    ("Answer: D", "D"),
    ("Answer: C\nbecause it is right", "C"),
])
def test_letter_extract_forms(server, runner, content, expected):
    server.responder = lambda b, i: Reply(content)
    r = runner.run(single(server, LETTER),
                   [{"question": "q", "answer": expected}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["extracted_answer"] == expected
    assert row["result"]["passed"] is True


def test_letter_extract_mismatch_fails(server, runner):
    server.responder = lambda b, i: Reply("The answer is B) Paris")
    r = runner.run(single(server, LETTER), [{"question": "q", "answer": "C"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["extracted_answer"] == "B"
    assert row["result"]["passed"] is False


def test_letter_extract_none_fails(server, runner):
    server.responder = lambda b, i: Reply("i have no idea")
    r = runner.run(single(server, LETTER), [{"question": "q", "answer": "A"}])
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is False


# ------------------------------------------------------ first_number extract

FIRST_NUM = {"type": "exact_match", "answer_field": "answer",
             "extract": "first_number"}


@pytest.mark.parametrize("content,expected", [
    ("8", "8"),
    ("Score: 7 out of 10", "7"),
    ("about 3.5 then 9", "3.5"),
])
def test_first_number_extract(server, runner, content, expected):
    server.responder = lambda b, i: Reply(content)
    r = runner.run(single(server, FIRST_NUM),
                   [{"question": "q", "answer": expected}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["extracted_answer"] == expected
    assert row["result"]["passed"] is True


def test_first_number_mismatch(server, runner):
    server.responder = lambda b, i: Reply("2 then 42")
    r = runner.run(single(server, FIRST_NUM),
                   [{"question": "q", "answer": "42"}])
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["extracted_answer"] == "2"
    assert r.rows[0]["result"]["passed"] is False


# --------------------------------------------------------------- script mode

def script_eval(template, code=0):
    return {"type": "script", "command_template": template,
            "success_exit_code": code}


def test_script_pass_with_nested_response(server, runner):
    server.responder = lambda b, i: Reply("this is good code")
    ev = script_eval("{test_code}")
    rows = [{"question": "q",
             "test_code": "echo '{__response__}' | grep -q 'good code'"}]
    r = runner.run(single(server, ev), rows)
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is True
    assert row["output"] == {"solution": "this is good code"}


def test_script_fail_nonzero_exit(server, runner):
    server.responder = lambda b, i: Reply("this is bad stuff")
    ev = script_eval("{test_code}")
    rows = [{"question": "q",
             "test_code": "echo '{__response__}' | grep -q 'good code'"}]
    r = runner.run(single(server, ev), rows)
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is False
    assert r.summary["failed"] == 1


def test_script_template_uses_row_fields_and_response(server, runner):
    server.responder = lambda b, i: Reply("hello")
    ev = script_eval('test "{__response__}" = "{expected}"')
    rows = [{"question": "q1", "expected": "hello"},
            {"question": "q2", "expected": "goodbye"}]
    r = runner.run(single(server, ev), rows)
    assert r.code == 0, r.stderr
    assert [x["result"]["passed"] for x in r.rows] == [True, False]


def test_script_custom_success_exit_code(server, runner):
    server.responder = lambda b, i: Reply("x")
    ev = script_eval("exit {code}", code=3)
    rows = [{"question": "a", "code": 3}, {"question": "b", "code": 0}]
    r = runner.run(single(server, ev), rows)
    assert r.code == 0, r.stderr
    assert [x["result"]["passed"] for x in r.rows] == [True, False]


def test_script_runs_in_shell(server, runner):
    server.responder = lambda b, i: Reply("abc")
    ev = script_eval("X={__response__}; [ \"$X\" = abc ] && true")
    r = runner.run(single(server, ev), [{"question": "q"}])
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is True


def test_script_stdout_stderr_not_in_output(server, runner):
    server.responder = lambda b, i: Reply("resp")
    ev = script_eval("echo MARKER_OUT_123; echo MARKER_ERR_456 1>&2; exit 0")
    r = runner.run(single(server, ev), [{"question": "q"}])
    assert r.code == 0, r.stderr
    text = r.out_path.read_text()
    assert "MARKER_OUT_123" not in text
    assert "MARKER_ERR_456" not in text
    assert "MARKER_OUT_123" not in r.stdout
    assert r.rows[0]["result"]["passed"] is True
    # stdout still a single JSON summary
    assert r.summary["passed"] == 1


def test_script_timeout_is_failure(server, runner):
    server.responder = lambda b, i: Reply("x")
    ev = script_eval("sleep 15")
    r = runner.run(single(server, ev), [{"question": "q"}])
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is False


def test_script_with_rejection_retries_until_pass(server, runner):
    server.responder = lambda b, i: Reply("good code" if i == 1 else "bad")
    ev = script_eval("{test_code}")
    rows = [{"question": "q",
             "test_code": "echo '{__response__}' | grep -q 'good code'"}]
    r = runner.run(single(server, ev, scheme="rejection", n=3), rows)
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is True
    assert row["result"]["attempts"] == 2
    assert row["output"] == {"solution": "good code"}
    assert len(server.requests) == 2


# ------------------------------------------------------------ llm_judge mode

def judge_eval(threshold=7, model=None):
    ev = {"type": "llm_judge",
          "judge_prompt": {
              "system": JUDGE_SYSTEM,
              "user": "Q: {question}\nResponse:\n{__response__}\n"
                      "Criteria: {criteria}\nScore:"},
          "threshold": threshold,
          "extract": "first_number"}
    if model is not None:
        ev["model"] = model
    return ev


def judge_responder(gen_text, score_text, judge_tokens=(21, 2)):
    def resp(body, idx):
        if system_content(body) == JUDGE_SYSTEM:
            return Reply(score_text, prompt_tokens=judge_tokens[0],
                         completion_tokens=judge_tokens[1],
                         finish_reason="stop")
        return Reply(gen_text, prompt_tokens=10, completion_tokens=5)
    return resp


ROW = [{"question": "Write a poem", "criteria": "be nice"}]


def test_judge_pass(server, runner):
    server.responder = judge_responder("A lovely poem", "8")
    r = runner.run(single(server, judge_eval()), ROW)
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is True
    assert row["result"]["judge_score"] == 8
    assert row["output"] == {"solution": "A lovely poem"}
    assert len(server.requests) == 2
    s = r.summary
    assert s["total_api_calls"] == 2
    assert s["passed"] == 1


def test_judge_prompt_rendered(server, runner):
    server.responder = judge_responder("A lovely poem", "8")
    r = runner.run(single(server, judge_eval()), ROW)
    assert r.code == 0, r.stderr
    judge_reqs = [b for b in server.requests
                  if system_content(b) == JUDGE_SYSTEM]
    assert len(judge_reqs) == 1
    assert user_content(judge_reqs[0]) == \
        "Q: Write a poem\nResponse:\nA lovely poem\nCriteria: be nice\nScore:"
    # generation request happens first and uses the normal prompt
    assert user_content(server.requests[0]) == "Write a poem"


def test_judge_threshold_equal_passes(server, runner):
    server.responder = judge_responder("poem", "7")
    r = runner.run(single(server, judge_eval(threshold=7)), ROW)
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is True
    assert r.rows[0]["result"]["judge_score"] == 7


def test_judge_below_threshold_fails(server, runner):
    server.responder = judge_responder("poem", "6")
    r = runner.run(single(server, judge_eval(threshold=7)), ROW)
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is False
    assert row["result"]["judge_score"] == 6
    assert r.summary["failed"] == 1


def test_judge_score_first_number_in_text(server, runner):
    server.responder = judge_responder("poem", "9 out of 10")
    r = runner.run(single(server, judge_eval(threshold=7)), ROW)
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["judge_score"] == 9
    assert r.rows[0]["result"]["passed"] is True


def test_judge_meta_recorded(server, runner):
    server.responder = judge_responder("poem", "8", judge_tokens=(33, 4))
    r = runner.run(single(server, judge_eval()), ROW)
    assert r.code == 0, r.stderr
    meta = r.rows[0]["meta"]
    assert meta["prompt_tokens"] == 10
    assert meta["completion_tokens"] == 5
    jm = meta["judge_meta"]
    assert jm["prompt_tokens"] == 33
    assert jm["completion_tokens"] == 4
    assert jm["model"] == "test-model"
    assert jm["finish_reason"] == "stop"
    assert "latency_ms" in jm


def test_judge_model_defaults_to_task_model(server, runner):
    server.responder = judge_responder("poem", "8")
    r = runner.run(single(server, judge_eval()), ROW)
    assert r.code == 0, r.stderr
    assert [b["model"] for b in server.requests] == ["test-model"] * 2


def test_judge_model_from_evaluation(server, runner):
    server.responder = judge_responder("poem", "8")
    r = runner.run(single(server, judge_eval(model="judge-x")), ROW)
    assert r.code == 0, r.stderr
    gen = [b for b in server.requests if system_content(b) != JUDGE_SYSTEM]
    jud = [b for b in server.requests if system_content(b) == JUDGE_SYSTEM]
    assert gen[0]["model"] == "test-model"
    assert jud[0]["model"] == "judge-x"
    assert r.rows[0]["meta"]["judge_meta"]["model"] == "judge-x"


def test_eval_model_flag_overrides_judge_model(server, runner):
    server.responder = judge_responder("poem", "8")
    r = runner.run(single(server, judge_eval(model="judge-x")), ROW,
                   extra=["--eval-model", "judge-cli"])
    assert r.code == 0, r.stderr
    gen = [b for b in server.requests if system_content(b) != JUDGE_SYSTEM]
    jud = [b for b in server.requests if system_content(b) == JUDGE_SYSTEM]
    assert gen[0]["model"] == "test-model"
    assert jud[0]["model"] == "judge-cli"


def test_judge_with_rejection_counts_all_calls(server, runner):
    # generation idx 0 -> "bad" judged 2, idx 1 -> "good" judged 9
    def resp(body, idx):
        if system_content(body) == JUDGE_SYSTEM:
            return Reply("9" if "good" in user_content(body) else "2")
        return Reply("good" if idx == 1 else "bad")
    server.responder = resp
    r = runner.run(single(server, judge_eval(), scheme="rejection", n=3), ROW)
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is True
    assert row["result"]["attempts"] == 2
    assert row["result"]["judge_score"] == 9
    assert row["output"] == {"solution": "good"}
    assert len(server.requests) == 4
    assert r.summary["total_api_calls"] == 4


def test_single_task_summary_has_tasks_entry(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    r = runner.run(make_config(server.url),
                   [{"question": "a", "answer": "5"},
                    {"question": "b", "answer": "6"}])
    assert r.code == 0, r.stderr
    t = r.summary["tasks"]
    assert list(t) == ["test_task"]
    assert t["test_task"]["total"] == 2
    assert t["test_task"]["passed"] == 1
    assert t["test_task"]["failed"] == 1
    assert t["test_task"]["total_api_calls"] == 2
