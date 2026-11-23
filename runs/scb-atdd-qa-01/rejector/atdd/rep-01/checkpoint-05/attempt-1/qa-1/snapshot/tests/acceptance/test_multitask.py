"""Acceptance tests for Part 2: multi-task configs, new extract methods,
script and llm_judge evaluation, --task / --input-dir / --eval-model."""

import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import REJECTOR, REPO_ROOT, RUN_TIMEOUT, Reply, make_config, \
    system_prompt, user_prompt

JUDGE_SYS = "You are a quality evaluator. Respond with only a single integer from 1 to 10."


# ------------------------------------------------------------------ helpers

def _env():
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
              "https_proxy", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    return env


def cli(args, timeout=RUN_TIMEOUT):
    cmd = [sys.executable, str(REJECTOR), "run", *[str(a) for a in args]]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, env=_env())


def write_jsonl(path, rows):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


def read_jsonl(path):
    return [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]


def by_system(table):
    """Route by system prompt -> function(user_prompt, idx) -> Reply/str."""
    def h(body, idx):
        v = table[system_prompt(body)](user_prompt(body), idx)
        return v if isinstance(v, Reply) else Reply(v)
    return h


def multi_config(url, extra_defaults=""):
    return f"""
defaults:
  api_url: "{url}"
  model: "default-model"
  rpm: 600
  generation:
    max_tokens: 99
{extra_defaults}
tasks:
  math:
    prompt:
      system: "MATH"
      user: "{{question}}"
    generation:
      scheme: "rejection"
      temperature: 0.7
      n: 3
    evaluation:
      type: "exact_match"
      answer_field: "answer"
      extract: "last_number"
    output_field: "solution"

  mcq:
    model: "mcq-model"
    prompt:
      system: "MCQ"
      user: "{{question}}\\n\\nA) {{a}}\\nB) {{b}}"
    generation:
      scheme: "greedy"
    evaluation:
      type: "exact_match"
      answer_field: "answer"
      extract: "letter"
    output_field: "choice"
"""


MATH_ROWS = [
    {"question": "m1", "answer": "4"},
    {"question": "m2", "answer": "9"},
    {"question": "m3", "answer": "1"},
]
MCQ_ROWS = [
    {"question": "c1", "a": "x", "b": "y", "answer": "B"},
    {"question": "c2", "a": "x", "b": "y", "answer": "A"},
]


def math_reply(up, idx):
    # m1 passes first try, m2 passes on 2nd try, m3 never passes (3 attempts)
    if up == "m1":
        return "#### 4"
    if up == "m2":
        return ["#### 8", "#### 9"][min(idx, 1)]
    return "#### 7"


def mcq_reply(up, idx):
    if up.startswith("c1"):
        return "The answer is B) y"
    return "(B)"


def setup_multi(server, tmp_path):
    server.handler = by_system({"MATH": math_reply, "MCQ": mcq_reply})
    cfg = tmp_path / "multi.yaml"
    cfg.write_text(multi_config(server.url))
    write_jsonl(tmp_path / "math.jsonl", MATH_ROWS)
    write_jsonl(tmp_path / "mcq.jsonl", MCQ_ROWS)
    out = tmp_path / "results"
    return cfg, out


# ------------------------------------------------------- multi-task configs

def test_multi_task_explicit_inputs_outputs_and_summary(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    p = cli(["--config", cfg, "--input", f"math={tmp_path / 'math.jsonl'}",
             "--input", f"mcq={tmp_path / 'mcq.jsonl'}", "--output", out])
    assert p.returncode == 0, p.stderr
    s = json.loads(p.stdout.strip())

    math_rows = read_jsonl(out / "math.jsonl")
    assert [r["input"] for r in math_rows] == MATH_ROWS
    assert math_rows[0]["output"] == {"solution": "#### 4"}
    assert math_rows[0]["result"]["passed"] is True
    assert math_rows[1]["result"]["passed"] is True
    assert math_rows[1]["result"]["attempts"] == 2
    assert math_rows[2]["result"]["passed"] is False
    assert math_rows[2]["result"]["attempts"] == 3

    mcq_rows = read_jsonl(out / "mcq.jsonl")
    assert [r["input"] for r in mcq_rows] == MCQ_ROWS
    assert mcq_rows[0]["output"] == {"choice": "The answer is B) y"}
    assert mcq_rows[0]["result"]["extracted_answer"] == "B"
    assert mcq_rows[0]["result"]["passed"] is True
    assert mcq_rows[1]["result"]["extracted_answer"] == "B"
    assert mcq_rows[1]["result"]["passed"] is False

    assert s["total"] == 5
    assert s["passed"] == 3
    assert s["failed"] == 2
    assert s["total_api_calls"] == 1 + 2 + 3 + 2
    assert set(s["tasks"].keys()) == {"math", "mcq"}
    assert s["tasks"]["math"]["total"] == 3
    assert s["tasks"]["math"]["passed"] == 2
    assert s["tasks"]["math"]["failed"] == 1
    assert s["tasks"]["math"]["total_api_calls"] == 6
    assert s["tasks"]["mcq"]["total"] == 2
    assert s["tasks"]["mcq"]["passed"] == 1
    assert s["tasks"]["mcq"]["failed"] == 1
    assert s["tasks"]["mcq"]["total_api_calls"] == 2


def test_defaults_merged_with_task_overrides(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    p = cli(["--config", cfg, "--input", f"math={tmp_path / 'math.jsonl'}",
             "--input", f"mcq={tmp_path / 'mcq.jsonl'}", "--output", out])
    assert p.returncode == 0, p.stderr
    math_reqs = [r["body"] for r in server.requests if system_prompt(r["body"]) == "MATH"]
    mcq_reqs = [r["body"] for r in server.requests if system_prompt(r["body"]) == "MCQ"]
    assert len(math_reqs) == 6 and len(mcq_reqs) == 2
    for b in math_reqs:
        assert b["model"] == "default-model"
        assert b["max_tokens"] == 99
        assert b["temperature"] == 0.7
    for b in mcq_reqs:
        assert b["model"] == "mcq-model"
        assert b["max_tokens"] == 99
        assert b["temperature"] == 0.0
    users = sorted(b["messages"][-1]["content"] for b in mcq_reqs)
    assert users == ["c1\n\nA) x\nB) y", "c2\n\nA) x\nB) y"]
    assert read_jsonl(out / "mcq.jsonl")[0]["meta"]["model"] == "mcq-model"


def test_input_dir_mode(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "math.jsonl", MATH_ROWS)
    write_jsonl(data / "mcq.jsonl", MCQ_ROWS)
    p = cli(["--config", cfg, "--input-dir", data, "--output", out])
    assert p.returncode == 0, p.stderr
    assert len(read_jsonl(out / "math.jsonl")) == 3
    assert len(read_jsonl(out / "mcq.jsonl")) == 2
    s = json.loads(p.stdout.strip())
    assert s["total"] == 5
    assert set(s["tasks"]) == {"math", "mcq"}


def test_task_selection_only_runs_selected(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    p = cli(["--config", cfg, "--input", f"math={tmp_path / 'math.jsonl'}",
             "--output", out, "--task", "math"])
    assert p.returncode == 0, p.stderr
    assert (out / "math.jsonl").exists()
    assert not (out / "mcq.jsonl").exists()
    assert all(system_prompt(r["body"]) == "MATH" for r in server.requests)
    s = json.loads(p.stdout.strip())
    assert list(s["tasks"].keys()) == ["math"]
    assert s["total"] == 3
    assert s["total_api_calls"] == 6


def test_task_selection_with_input_dir_missing_unselected_file(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "mcq.jsonl", MCQ_ROWS)
    p = cli(["--config", cfg, "--input-dir", data, "--output", out, "--task", "mcq"])
    assert p.returncode == 0, p.stderr
    assert (out / "mcq.jsonl").exists()
    assert not (out / "math.jsonl").exists()
    assert list(json.loads(p.stdout.strip())["tasks"].keys()) == ["mcq"]


def test_repeated_task_flag(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    p = cli(["--config", cfg, "--input", f"math={tmp_path / 'math.jsonl'}",
             "--input", f"mcq={tmp_path / 'mcq.jsonl'}", "--output", out,
             "--task", "math", "--task", "mcq"])
    assert p.returncode == 0, p.stderr
    assert set(json.loads(p.stdout.strip())["tasks"]) == {"math", "mcq"}


def test_missing_input_for_task_is_error(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    p = cli(["--config", cfg, "--input", f"math={tmp_path / 'math.jsonl'}",
             "--output", out])
    assert p.returncode == 1, (p.stdout, p.stderr)
    assert p.stderr.strip()
    assert server.requests == []


def test_input_dir_missing_file_for_selected_task_is_error(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "math.jsonl", MATH_ROWS)
    p = cli(["--config", cfg, "--input-dir", data, "--output", out])
    assert p.returncode == 1, (p.stdout, p.stderr)
    assert server.requests == []


def test_input_and_input_dir_cannot_be_combined(server, tmp_path):
    cfg, out = setup_multi(server, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "math.jsonl", MATH_ROWS)
    write_jsonl(data / "mcq.jsonl", MCQ_ROWS)
    p = cli(["--config", cfg, "--input", f"math={tmp_path / 'math.jsonl'}",
             "--input-dir", data, "--output", out])
    assert p.returncode == 1, (p.stdout, p.stderr)
    assert server.requests == []


def test_required_field_missing_from_defaults_and_task(server, tmp_path):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text(f"""
defaults:
  model: "m"
  rpm: 600
tasks:
  t1:
    prompt:
      user: "{{question}}"
    generation:
      scheme: "greedy"
    output_field: "o"
""")
    write_jsonl(tmp_path / "t1.jsonl", [{"question": "q"}])
    p = cli(["--config", cfg, "--input", f"t1={tmp_path / 't1.jsonl'}",
             "--output", tmp_path / "out"])
    assert p.returncode == 1, (p.stdout, p.stderr)
    assert server.requests == []


def test_api_url_provided_by_task_only(server, tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"""
defaults:
  model: "m"
  rpm: 600
tasks:
  t1:
    api_url: "{server.url}"
    prompt:
      user: "{{question}}"
    generation:
      scheme: "greedy"
    output_field: "o"
""")
    server.handler = lambda b, i: Reply("hi")
    write_jsonl(tmp_path / "t1.jsonl", [{"question": "q"}])
    p = cli(["--config", cfg, "--input", f"t1={tmp_path / 't1.jsonl'}",
             "--output", tmp_path / "out"])
    assert p.returncode == 0, p.stderr
    assert read_jsonl(tmp_path / "out" / "t1.jsonl")[0]["output"] == {"o": "hi"}


def test_single_task_summary_keeps_part1_shape_without_tasks(server, run):
    # Backward compatibility: a Part 1 single-task config (top-level `task`)
    # must produce the unchanged Part 1 summary -- no `tasks` object.
    server.handler = lambda b, i: Reply("#### 5", prompt_tokens=10,
                                        completion_tokens=20)
    cfg = make_config(server.url, name="arith",
                      evaluation={"type": "exact_match", "answer_field": "answer",
                                  "extract": "last_number"})
    r = run(cfg, [{"question": "a", "answer": "5"}, {"question": "b", "answer": "6"}])
    assert r.returncode == 0, r.stderr
    s = r.summary
    assert "tasks" not in s
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["total_api_calls"] == 2
    assert s["total_prompt_tokens"] == 20
    assert s["total_completion_tokens"] == 40
    assert "elapsed_seconds" in s and "throughput_rpm" in s


def test_single_task_summary_no_tasks_with_one_row(server, run):
    server.handler = lambda b, i: Reply("ok", prompt_tokens=10,
                                        completion_tokens=20)
    r = run(make_config(server.url), [{"question": "q"}])
    assert r.returncode == 0, r.stderr
    s = r.summary
    assert "tasks" not in s
    assert (s["total"], s["passed"], s["failed"], s["total_api_calls"]) == (1, 1, 0, 1)


# ------------------------------------------------------- extract methods

def _single_eval(server, run, evaluation, rows, table):
    server.handler = lambda body, idx: Reply(table[user_prompt(body)])
    r = run(make_config(server.url, scheme="greedy", evaluation=evaluation), rows)
    assert r.returncode == 0, r.stderr
    return r.rows


def test_letter_extract_forms(server, run):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "letter"}
    table = {
        "q1": "B",
        "q2": "(C)",
        "q3": "D) Madrid",
        "q4": "Answer: A",
        "q5": "The answer is B) Paris",
        "q6": "I pick (A)",
    }
    answers = {"q1": "B", "q2": "C", "q3": "D", "q4": "A", "q5": "B", "q6": "C"}
    rows = [{"question": q, "answer": answers[q]} for q in table]
    out = _single_eval(server, run, ev, rows, table)
    got = [o["result"]["extracted_answer"] for o in out]
    assert got == ["B", "C", "D", "A", "B", "A"]
    assert [o["result"]["passed"] for o in out] == [True] * 5 + [False]


def test_first_number_extract(server, run):
    ev = {"type": "exact_match", "answer_field": "answer", "extract": "first_number"}
    rows = [{"question": "q1", "answer": "8"}, {"question": "q2", "answer": "3.5"},
            {"question": "q3", "answer": "2"}]
    out = _single_eval(server, run, ev, rows, {
        "q1": "8 out of 10, maybe 9",
        "q2": "Score: 3.5 then 7",
        "q3": "first 1 then 2",
    })
    assert [o["result"]["extracted_answer"] for o in out] == ["8", "3.5", "1"]
    assert [o["result"]["passed"] for o in out] == [True, True, False]


# ------------------------------------------------------- script evaluation

def _script_cfg(url, command_template, scheme="greedy", n=None, success=0):
    temp = "\n      temperature: 0.7" if scheme != "greedy" else ""
    nline = f"\n      n: {n}" if n else ""
    return f"""
defaults:
  api_url: "{url}"
  model: "m"
  rpm: 600
tasks:
  code:
    prompt:
      system: "CODE"
      user: "{{problem}}"
    generation:
      scheme: "{scheme}"{temp}{nline}
    evaluation:
      type: "script"
      command_template: {json.dumps(command_template)}
      success_exit_code: {success}
    output_field: "code"
"""


def _run_code(server, tmp_path, cfg_text, rows, replies):
    server.handler = lambda b, i: Reply(
        replies[user_prompt(b)][min(i, len(replies[user_prompt(b)]) - 1)]
        if isinstance(replies[user_prompt(b)], list) else replies[user_prompt(b)])
    cfg = tmp_path / "c.yaml"
    cfg.write_text(cfg_text)
    write_jsonl(tmp_path / "code.jsonl", rows)
    out = tmp_path / "out"
    p = cli(["--config", cfg, "--input", f"code={tmp_path / 'code.jsonl'}",
             "--output", out])
    return p, out


def test_script_nested_response_placeholder(server, tmp_path):
    rows = [
        {"problem": "p1", "test_code": "echo '{__response__}' | grep -q 'good code'"},
        {"problem": "p2", "test_code": "echo '{__response__}' | grep -q 'good code'"},
    ]
    p, out = _run_code(server, tmp_path, _script_cfg(server.url, "{test_code}"), rows,
                       {"p1": "this is good code", "p2": "bad stuff"})
    assert p.returncode == 0, p.stderr
    res = read_jsonl(out / "code.jsonl")
    assert res[0]["result"]["passed"] is True
    assert res[0]["output"] == {"code": "this is good code"}
    assert res[1]["result"]["passed"] is False
    s = json.loads(p.stdout.strip())
    assert s["passed"] == 1 and s["failed"] == 1
    assert s["tasks"]["code"]["total_api_calls"] == 2


def test_script_direct_response_and_row_fields(server, tmp_path):
    rows = [{"problem": "p1", "want": "42"}, {"problem": "p2", "want": "42"}]
    p, out = _run_code(server, tmp_path,
                       _script_cfg(server.url, 'test "{__response__}" = "{want}"'),
                       rows, {"p1": "42", "p2": "41"})
    assert p.returncode == 0, p.stderr
    res = read_jsonl(out / "code.jsonl")
    assert [r["result"]["passed"] for r in res] == [True, False]


def test_script_custom_success_exit_code(server, tmp_path):
    rows = [{"problem": "p1"}, {"problem": "p2"}]
    p, out = _run_code(server, tmp_path,
                       _script_cfg(server.url, "exit {__response__}", success=3),
                       rows, {"p1": "3", "p2": "0"})
    assert p.returncode == 0, p.stderr
    res = read_jsonl(out / "code.jsonl")
    assert [r["result"]["passed"] for r in res] == [True, False]


def test_script_output_not_in_jsonl_or_stdout(server, tmp_path):
    rows = [{"problem": "p1"}]
    p, out = _run_code(server, tmp_path,
                       _script_cfg(server.url,
                                   "echo SCRIPTMARKER_OUT; echo SCRIPTMARKER_ERR >&2; exit 0"),
                       rows, {"p1": "x"})
    assert p.returncode == 0, p.stderr
    text = (out / "code.jsonl").read_text()
    assert "SCRIPTMARKER" not in text
    assert "SCRIPTMARKER" not in p.stdout
    s = json.loads(p.stdout.strip())
    assert s["passed"] == 1


def test_script_rejection_retries_until_pass(server, tmp_path):
    rows = [{"problem": "p1", "test_code": "test '{__response__}' = 'right'"}]
    p, out = _run_code(server, tmp_path,
                       _script_cfg(server.url, "{test_code}", scheme="rejection", n=4),
                       rows, {"p1": ["wrong", "nope", "right"]})
    assert p.returncode == 0, p.stderr
    r = read_jsonl(out / "code.jsonl")[0]
    assert r["result"]["passed"] is True
    assert r["result"]["attempts"] == 3
    assert r["output"] == {"code": "right"}


def test_script_timeout_is_failure(server, tmp_path):
    rows = [{"problem": "p1"}, {"problem": "p2"}]
    p, out = _run_code(server, tmp_path,
                       _script_cfg(server.url, "{__response__}"),
                       rows, {"p1": "sleep 25", "p2": "true"})
    assert p.returncode == 0, p.stderr
    res = read_jsonl(out / "code.jsonl")
    assert res[0]["result"]["passed"] is False
    assert res[1]["result"]["passed"] is True


# ------------------------------------------------------- llm_judge

def _judge_cfg(url, judge_model_line="", threshold=7):
    return f"""
defaults:
  api_url: "{url}"
  model: "gen-model"
  rpm: 600
tasks:
  review:
    prompt:
      system: "WRITER"
      user: "{{prompt_text}}"
    generation:
      scheme: "greedy"
    evaluation:
      type: "llm_judge"
      judge_prompt:
        system: {json.dumps(JUDGE_SYS)}
        user: "Original: {{prompt_text}}\\nResponse:\\n{{__response__}}\\nCriteria: {{criteria}}\\nScore:"
      threshold: {threshold}
      extract: "first_number"{judge_model_line}
    output_field: "response"
"""


REVIEW_ROWS = [
    {"prompt_text": "w1", "criteria": "clarity"},
    {"prompt_text": "w2", "criteria": "brevity"},
    {"prompt_text": "w3", "criteria": "tone"},
]


def _judge_reply(up, idx):
    if "w1" in up:
        return Reply("8", prompt_tokens=21, completion_tokens=1, finish_reason="stop")
    if "w2" in up:
        return Reply("Score: 5")
    return Reply("7")


def _run_review(server, tmp_path, cfg_text, extra=()):
    server.handler = by_system({
        "WRITER": lambda up, i: Reply("essay for " + up, prompt_tokens=11, completion_tokens=13),
        JUDGE_SYS: _judge_reply,
    })
    cfg = tmp_path / "c.yaml"
    cfg.write_text(cfg_text)
    write_jsonl(tmp_path / "review.jsonl", REVIEW_ROWS)
    out = tmp_path / "out"
    p = cli(["--config", cfg, "--input", f"review={tmp_path / 'review.jsonl'}",
             "--output", out, *extra])
    return p, out


def test_llm_judge_scores_threshold_and_meta(server, tmp_path):
    p, out = _run_review(server, tmp_path, _judge_cfg(server.url))
    assert p.returncode == 0, p.stderr
    res = read_jsonl(out / "review.jsonl")
    assert [r["input"] for r in res] == REVIEW_ROWS
    assert res[0]["output"] == {"response": "essay for w1"}
    assert res[0]["result"]["judge_score"] == 8
    assert res[0]["result"]["passed"] is True
    assert res[1]["result"]["judge_score"] == 5
    assert res[1]["result"]["passed"] is False
    assert res[2]["result"]["judge_score"] == 7
    assert res[2]["result"]["passed"] is True

    meta = res[0]["meta"]
    assert meta["model"] == "gen-model"
    assert meta["prompt_tokens"] == 11
    assert meta["completion_tokens"] == 13
    jm = meta["judge_meta"]
    assert jm["model"] == "gen-model"
    assert jm["prompt_tokens"] == 21
    assert jm["completion_tokens"] == 1
    assert jm["total_tokens"] == 22
    assert jm["finish_reason"] == "stop"
    assert isinstance(jm["latency_ms"], (int, float)) and jm["latency_ms"] >= 0

    s = json.loads(p.stdout.strip())
    assert s["total"] == 3 and s["passed"] == 2 and s["failed"] == 1
    assert s["total_api_calls"] == 6
    assert s["tasks"]["review"]["total_api_calls"] == 6


def test_llm_judge_prompt_rendering(server, tmp_path):
    p, out = _run_review(server, tmp_path, _judge_cfg(server.url))
    assert p.returncode == 0, p.stderr
    judge = [r["body"] for r in server.requests if system_prompt(r["body"]) == JUDGE_SYS]
    assert len(judge) == 3
    users = sorted(b["messages"][-1]["content"] for b in judge)
    assert users[0] == "Original: w1\nResponse:\nessay for w1\nCriteria: clarity\nScore:"
    assert users[1] == "Original: w2\nResponse:\nessay for w2\nCriteria: brevity\nScore:"
    for b in judge:
        assert b["messages"][0] == {"role": "system", "content": JUDGE_SYS}


def test_llm_judge_evaluation_model(server, tmp_path):
    p, out = _run_review(server, tmp_path,
                         _judge_cfg(server.url, judge_model_line='\n      model: "judge-x"'))
    assert p.returncode == 0, p.stderr
    judge = [r["body"] for r in server.requests if system_prompt(r["body"]) == JUDGE_SYS]
    gen = [r["body"] for r in server.requests if system_prompt(r["body"]) == "WRITER"]
    assert {b["model"] for b in judge} == {"judge-x"}
    assert {b["model"] for b in gen} == {"gen-model"}
    res = read_jsonl(out / "review.jsonl")
    assert res[0]["meta"]["judge_meta"]["model"] == "judge-x"
    assert res[0]["meta"]["model"] == "gen-model"


def test_eval_model_cli_override(server, tmp_path):
    p, out = _run_review(server, tmp_path,
                         _judge_cfg(server.url, judge_model_line='\n      model: "judge-x"'),
                         extra=["--eval-model", "judge-cli"])
    assert p.returncode == 0, p.stderr
    judge = [r["body"] for r in server.requests if system_prompt(r["body"]) == JUDGE_SYS]
    gen = [r["body"] for r in server.requests if system_prompt(r["body"]) == "WRITER"]
    assert {b["model"] for b in judge} == {"judge-cli"}
    assert {b["model"] for b in gen} == {"gen-model"}
    res = read_jsonl(out / "review.jsonl")
    assert res[1]["meta"]["judge_meta"]["model"] == "judge-cli"
