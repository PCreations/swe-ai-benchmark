import pytest

from conftest import Reply, make_config


def run_one(server, runner, content, answer, evaluation, extra_row=None):
    server.responder = lambda b, i: Reply(content)
    row = {"question": "q", "answer": answer}
    if extra_row:
        row.update(extra_row)
    r = runner.run(make_config(server.url, evaluation=evaluation), [row])
    assert r.code == 0, r.stderr
    return r.rows[0]


EM_LAST_NUMBER = {"type": "exact_match", "answer_field": "answer",
                  "extract": "last_number"}


def test_last_number_picks_last_integer(server, runner):
    row = run_one(server, runner, "First 3, then 12 and finally 42.", "42",
                  EM_LAST_NUMBER)
    assert row["result"]["passed"] is True
    assert row["result"]["extracted_answer"] == "42"


def test_last_number_mismatch_fails(server, runner):
    row = run_one(server, runner, "The answer is 7, not 42? No: 41", "42",
                  EM_LAST_NUMBER)
    assert row["result"]["passed"] is False
    assert row["result"]["extracted_answer"] == "41"
    # failing evaluation still records the response for greedy
    assert row["output"] == {"solution": "The answer is 7, not 42? No: 41"}


def test_last_number_decimal(server, runner):
    row = run_one(server, runner, "Speed is 2 then 3.75\n#### 3.75", "3.75",
                  EM_LAST_NUMBER)
    assert row["result"]["passed"] is True
    assert row["result"]["extracted_answer"] == "3.75"


def test_last_number_after_hashes(server, runner):
    row = run_one(server, runner, "5 + 3 = 8\n#### 8", "8", EM_LAST_NUMBER)
    assert row["result"]["passed"] is True
    assert row["result"]["extracted_answer"] == "8"


def test_last_number_no_number_fails(server, runner):
    row = run_one(server, runner, "I do not know.", "8", EM_LAST_NUMBER)
    assert row["result"]["passed"] is False


def test_exact_match_last_line(server, runner):
    ev = {"type": "exact_match", "answer_field": "answer",
          "extract": "last_line"}
    row = run_one(server, runner, "Thinking hard\nParis\n\n", "Paris", ev)
    assert row["result"]["passed"] is True
    assert row["result"]["extracted_answer"] == "Paris"


def test_exact_match_last_line_mismatch(server, runner):
    ev = {"type": "exact_match", "answer_field": "answer",
          "extract": "last_line"}
    row = run_one(server, runner, "Paris\nLyon", "Paris", ev)
    assert row["result"]["passed"] is False
    assert row["result"]["extracted_answer"] == "Lyon"


def test_exact_match_full(server, runner):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "full"}
    row = run_one(server, runner, "yes", "yes", ev)
    assert row["result"]["passed"] is True
    assert row["result"]["extracted_answer"] == "yes"


def test_exact_match_full_mismatch(server, runner):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "full"}
    row = run_one(server, runner, "the answer is yes", "yes", ev)
    assert row["result"]["passed"] is False


def test_exact_match_custom_answer_field(server, runner):
    ev = {"type": "exact_match", "answer_field": "gold",
          "extract": "last_number"}
    row = run_one(server, runner, "#### 17", "999", ev,
                  extra_row={"gold": "17"})
    assert row["result"]["passed"] is True


def test_contains_pass(server, runner):
    ev = {"type": "contains", "answer_field": "answer"}
    row = run_one(server, runner, "I believe the capital is Paris, France.",
                  "Paris", ev)
    assert row["result"]["passed"] is True


def test_contains_fail(server, runner):
    ev = {"type": "contains", "answer_field": "answer"}
    row = run_one(server, runner, "I believe the capital is Lyon.",
                  "Paris", ev)
    assert row["result"]["passed"] is False


def test_regex_pass(server, runner):
    ev = {"type": "regex", "pattern": r"#### \d+"}
    server.responder = lambda b, i: Reply("work\n#### 12")
    r = runner.run(make_config(server.url, evaluation=ev),
                   [{"question": "q"}])  # no answer field needed
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is True


def test_regex_fail(server, runner):
    ev = {"type": "regex", "pattern": r"#### \d+"}
    server.responder = lambda b, i: Reply("no final answer")
    r = runner.run(make_config(server.url, evaluation=ev),
                   [{"question": "q"}])
    assert r.code == 0, r.stderr
    assert r.rows[0]["result"]["passed"] is False


def test_summary_counts_pass_and_fail(server, runner):
    rows = [{"question": f"q{i}", "answer": str(i)} for i in range(5)]
    # rows 0,2,4 correct; 1,3 wrong
    server.responder = lambda b, i: Reply(
        "#### " + (b["messages"][-1]["content"][1:]
                   if int(b["messages"][-1]["content"][1:]) % 2 == 0
                   else "999"),
        prompt_tokens=11, completion_tokens=7)
    r = runner.run(make_config(server.url), rows)
    assert r.code == 0, r.stderr
    s = r.summary
    assert s["total"] == 5
    assert s["passed"] == 3
    assert s["failed"] == 2
    assert s["total_prompt_tokens"] == 55
    assert s["total_completion_tokens"] == 35
    assert s["total_api_calls"] == 5
    assert [row["result"]["passed"] for row in r.rows] == \
        [True, False, True, False, True]
