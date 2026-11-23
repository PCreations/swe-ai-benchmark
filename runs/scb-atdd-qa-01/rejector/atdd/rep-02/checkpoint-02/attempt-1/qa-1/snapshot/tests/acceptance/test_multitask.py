"""Acceptance tests for Part 2: multi-task configs, letter/first_number
extraction, script and llm_judge evaluation, --task / --eval-model /
--input-dir CLI handling and per-task summary."""
import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import (
    COMPLETION_TOKENS,
    ENTRY,
    PROMPT_TOKENS,
    REPO_ROOT,
    Result,
    base_task,
    read_jsonl,
    run_cli,
    write_jsonl,
)

META_KEYS = {
    "model",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "latency_ms",
    "finish_reason",
}


def check_meta(meta, model="gpt-4"):
    assert isinstance(meta, dict)
    assert META_KEYS <= set(meta)
    assert meta["model"] == model
    assert meta["prompt_tokens"] == PROMPT_TOKENS
    assert meta["completion_tokens"] == COMPLETION_TOKENS
    assert meta["total_tokens"] == PROMPT_TOKENS + COMPLETION_TOKENS
    assert meta["finish_reason"] == "stop"
    assert isinstance(meta["latency_ms"], (int, float))
    assert meta["latency_ms"] >= 0


def _env():
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


def run_args(args, timeout=50):
    cmd = [sys.executable, str(ENTRY), "run", *[str(a) for a in args]]
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=_env(),
    )
    return Result(proc, None)


def write_multi(path, defaults, tasks):
    Path(path).write_text(
        json.dumps({"defaults": defaults, "tasks": tasks}, indent=2), encoding="utf-8"
    )


def defaults_for(url, **extra):
    d = {
        "api_url": url,
        "model": "gpt-4",
        "rpm": 600,
        "generation": {"max_tokens": 128},
    }
    d.update(extra)
    return d


MMLU_USER = "{question}\n\nA) {a}\nB) {b}\nC) {c}\nD) {d}"


def mmlu_user(row):
    return "%s\n\nA) %s\nB) %s\nC) %s\nD) %s" % (
        row["question"], row["a"], row["b"], row["c"], row["d"]
    )


def gsm_task():
    return {
        "prompt": {
            "system": "Solve the math problem step by step. Put your final answer after ####.",
            "user": "{question}",
        },
        "generation": {"scheme": "rejection", "temperature": 0.7, "n": 3},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }


def mmlu_task():
    return {
        "prompt": {
            "system": "Answer the multiple choice question with a single letter.",
            "user": MMLU_USER,
        },
        "generation": {"scheme": "greedy"},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "letter"},
        "output_field": "choice",
    }


MMLU_ROWS = [
    {"question": "Capital of France?", "a": "London", "b": "Paris", "c": "Berlin", "d": "Madrid", "answer": "B"},
    {"question": "Largest planet?", "a": "Mars", "b": "Venus", "c": "Jupiter", "d": "Earth", "answer": "C"},
    {"question": "Smallest prime?", "a": "2", "b": "1", "c": "3", "d": "5", "answer": "A"},
]
GSM_ROWS = [
    {"question": "gsm one", "answer": "5"},
    {"question": "gsm two", "answer": "8"},
]


def setup_two_tasks(tmp_path, server):
    server.script["gsm one"] = ["#### 3", "#### 5"]
    server.script["gsm two"] = ["#### 1"]
    server.script[mmlu_user(MMLU_ROWS[0])] = ["The answer is B) Paris"]
    server.script[mmlu_user(MMLU_ROWS[1])] = ["(C)"]
    server.script[mmlu_user(MMLU_ROWS[2])] = ["Answer: D"]
    cfg = tmp_path / "multi.yaml"
    write_multi(cfg, defaults_for(server.url), {"gsm8k": gsm_task(), "mmlu": mmlu_task()})
    write_jsonl(tmp_path / "math.jsonl", GSM_ROWS)
    write_jsonl(tmp_path / "qa.jsonl", MMLU_ROWS)
    out = tmp_path / "results"
    out.mkdir()
    return cfg, out


def check_two_task_results(server, res, out):
    assert res.returncode == 0, res.stderr
    gsm = read_jsonl(out / "gsm8k.jsonl")
    mmlu = read_jsonl(out / "mmlu.jsonl")

    assert [r["input"] for r in gsm] == GSM_ROWS
    assert gsm[0]["output"] == {"solution": "#### 5"}
    assert gsm[0]["result"] == {"passed": True, "extracted_answer": "5", "attempts": 2}
    assert gsm[1]["output"] is None
    assert gsm[1]["result"] == {"passed": False, "extracted_answer": None, "attempts": 3}

    assert [r["input"] for r in mmlu] == MMLU_ROWS
    assert mmlu[0]["output"] == {"choice": "The answer is B) Paris"}
    assert mmlu[0]["result"] == {"passed": True, "extracted_answer": "B", "attempts": 1}
    assert mmlu[1]["result"] == {"passed": True, "extracted_answer": "C", "attempts": 1}
    assert mmlu[2]["result"] == {"passed": False, "extracted_answer": "D", "attempts": 1}
    for r in mmlu:
        check_meta(r["meta"])

    # defaults merged into per-task generation settings
    for body in server.requests:
        assert body["model"] == "gpt-4"
        assert body["max_tokens"] == 128
    for body in server.requests_for("gsm one") + server.requests_for("gsm two"):
        assert body["temperature"] == 0.7
        assert body["messages"][0]["content"].startswith("Solve the math problem")
    for row in MMLU_ROWS:
        reqs = server.requests_for(mmlu_user(row))
        assert len(reqs) == 1
        assert reqs[0]["temperature"] == 0.0
        assert reqs[0]["messages"][0] == {
            "role": "system",
            "content": "Answer the multiple choice question with a single letter.",
        }
    assert len(server.requests) == 2 + 3 + 3

    s = res.summary
    assert s["total"] == 5
    assert s["passed"] == 3
    assert s["failed"] == 2
    assert s["total_api_calls"] == 8
    assert "elapsed_seconds" in s and "throughput_rpm" in s
    assert set(s["tasks"]) == {"gsm8k", "mmlu"}
    assert s["tasks"]["gsm8k"]["total"] == 2
    assert s["tasks"]["gsm8k"]["passed"] == 1
    assert s["tasks"]["gsm8k"]["failed"] == 1
    assert s["tasks"]["gsm8k"]["total_api_calls"] == 5
    assert s["tasks"]["mmlu"]["total"] == 3
    assert s["tasks"]["mmlu"]["passed"] == 2
    assert s["tasks"]["mmlu"]["failed"] == 1
    assert s["tasks"]["mmlu"]["total_api_calls"] == 3


# ------------------------------------------------------------ multi-task runs


def test_multi_task_explicit_input_mapping(tmp_path, server):
    cfg, out = setup_two_tasks(tmp_path, server)
    res = run_args([
        "--config", cfg,
        "--input", "gsm8k=%s" % (tmp_path / "math.jsonl"),
        "--input", "mmlu=%s" % (tmp_path / "qa.jsonl"),
        "--output", out,
    ])
    check_two_task_results(server, res, out)
    assert sorted(p.name for p in out.iterdir()) == ["gsm8k.jsonl", "mmlu.jsonl"]


def test_multi_task_input_dir(tmp_path, server):
    cfg, out = setup_two_tasks(tmp_path, server)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "gsm8k.jsonl", GSM_ROWS)
    write_jsonl(data / "mmlu.jsonl", MMLU_ROWS)
    res = run_args(["--config", cfg, "--input-dir", data, "--output", out])
    check_two_task_results(server, res, out)


def test_task_selection_runs_only_selected(tmp_path, server):
    cfg, out = setup_two_tasks(tmp_path, server)
    res = run_args([
        "--config", cfg,
        "--input", "gsm8k=%s" % (tmp_path / "math.jsonl"),
        "--output", out,
        "--task", "gsm8k",
    ])
    assert res.returncode == 0, res.stderr
    assert sorted(p.name for p in out.iterdir()) == ["gsm8k.jsonl"]
    assert len(read_jsonl(out / "gsm8k.jsonl")) == 2
    for row in MMLU_ROWS:
        assert server.requests_for(mmlu_user(row)) == []
    s = res.summary
    assert set(s["tasks"]) == {"gsm8k"}
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["total_api_calls"] == 5
    assert s["tasks"]["gsm8k"]["total_api_calls"] == 5


def test_task_selection_repeatable_with_input_dir(tmp_path, server):
    server.script["gsm one"] = ["#### 5"]
    server.script["gsm two"] = ["#### 8"]
    cfg = tmp_path / "multi.yaml"
    third = {
        "prompt": {"user": "{question}"},
        "generation": {"scheme": "greedy"},
        "output_field": "text",
    }
    write_multi(cfg, defaults_for(server.url), {"gsm8k": gsm_task(), "mmlu": mmlu_task(), "free": third})
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "gsm8k.jsonl", GSM_ROWS)
    write_jsonl(data / "free.jsonl", [{"question": "free one"}])
    # no mmlu.jsonl: mmlu is not selected so it must not be required
    out = tmp_path / "results"
    out.mkdir()
    res = run_args([
        "--config", cfg, "--input-dir", data, "--output", out,
        "--task", "gsm8k", "--task", "free",
    ])
    assert res.returncode == 0, res.stderr
    assert sorted(p.name for p in out.iterdir()) == ["free.jsonl", "gsm8k.jsonl"]
    free = read_jsonl(out / "free.jsonl")
    assert free[0]["output"] == {"text": "Echo: free one"}
    s = res.summary
    assert set(s["tasks"]) == {"gsm8k", "free"}
    assert s["total"] == 3
    assert s["passed"] == 3
    assert s["tasks"]["free"]["total"] == 1
    assert s["tasks"]["free"]["passed"] == 1
    assert s["tasks"]["free"]["failed"] == 0
    assert s["tasks"]["free"]["total_api_calls"] == 1


def test_task_overrides_defaults(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    t1 = {
        "model": "small-model",
        "prompt": {"user": "{question}"},
        "generation": {"scheme": "greedy", "max_tokens": 32},
        "output_field": "o1",
    }
    t2 = {
        "prompt": {"user": "{question}"},
        "generation": {"scheme": "sample", "temperature": 0.5},
        "output_field": "o2",
    }
    write_multi(cfg, defaults_for(server.url), {"t1": t1, "t2": t2})
    write_jsonl(tmp_path / "a.jsonl", [{"question": "alpha"}])
    write_jsonl(tmp_path / "b.jsonl", [{"question": "beta"}])
    out = tmp_path / "results"
    out.mkdir()
    res = run_args([
        "--config", cfg, "--input", "t1=%s" % (tmp_path / "a.jsonl"),
        "--input", "t2=%s" % (tmp_path / "b.jsonl"), "--output", out,
    ])
    assert res.returncode == 0, res.stderr
    (a,) = server.requests_for("alpha")
    (b,) = server.requests_for("beta")
    assert a["model"] == "small-model"
    assert a["max_tokens"] == 32
    assert b["model"] == "gpt-4"
    assert b["max_tokens"] == 128
    assert b["temperature"] == 0.5
    assert read_jsonl(out / "t1.jsonl")[0]["output"] == {"o1": "Echo: alpha"}
    assert read_jsonl(out / "t1.jsonl")[0]["meta"]["model"] == "small-model"
    assert read_jsonl(out / "t2.jsonl")[0]["output"] == {"o2": "Echo: beta"}


def test_row_order_preserved_per_task(tmp_path, server):
    server.delays["slow first"] = 0.6
    server.delays["slow other"] = 0.4
    cfg = tmp_path / "multi.yaml"
    t = {"prompt": {"user": "{question}"}, "generation": {"scheme": "greedy"}, "output_field": "o"}
    write_multi(cfg, defaults_for(server.url), {"x": dict(t), "y": dict(t)})
    xrows = [{"question": "slow first"}, {"question": "x2"}, {"question": "x3"}]
    yrows = [{"question": "slow other"}, {"question": "y2"}]
    write_jsonl(tmp_path / "x.jsonl", xrows)
    write_jsonl(tmp_path / "y.jsonl", yrows)
    out = tmp_path / "results"
    out.mkdir()
    res = run_args([
        "--config", cfg, "--input", "x=%s" % (tmp_path / "x.jsonl"),
        "--input", "y=%s" % (tmp_path / "y.jsonl"), "--output", out,
    ])
    assert res.returncode == 0, res.stderr
    assert [r["input"] for r in read_jsonl(out / "x.jsonl")] == xrows
    assert [r["input"] for r in read_jsonl(out / "y.jsonl")] == yrows


# ------------------------------------------------------------ multi-task CLI errors


def test_input_mapping_and_input_dir_cannot_be_combined(tmp_path, server):
    cfg, out = setup_two_tasks(tmp_path, server)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "gsm8k.jsonl", GSM_ROWS)
    write_jsonl(data / "mmlu.jsonl", MMLU_ROWS)
    res = run_args([
        "--config", cfg, "--input", "gsm8k=%s" % (tmp_path / "math.jsonl"),
        "--input-dir", data, "--output", out,
    ])
    assert res.returncode == 1
    assert res.stderr.strip()
    assert server.requests == []


def test_missing_input_for_task_is_error(tmp_path, server):
    cfg, out = setup_two_tasks(tmp_path, server)
    res = run_args([
        "--config", cfg, "--input", "gsm8k=%s" % (tmp_path / "math.jsonl"),
        "--output", out,
    ])
    assert res.returncode == 1
    assert res.stderr.strip()
    assert server.requests == []


def test_input_dir_missing_task_file_is_error(tmp_path, server):
    cfg, out = setup_two_tasks(tmp_path, server)
    data = tmp_path / "data"
    data.mkdir()
    write_jsonl(data / "gsm8k.jsonl", GSM_ROWS)
    res = run_args(["--config", cfg, "--input-dir", data, "--output", out])
    assert res.returncode == 1
    assert res.stderr.strip()
    assert server.requests == []


def test_missing_required_field_in_defaults_and_task(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    d = defaults_for(server.url)
    del d["model"]
    t = {"prompt": {"user": "{question}"}, "generation": {"scheme": "greedy"}, "output_field": "o"}
    write_multi(cfg, d, {"x": t})
    write_jsonl(tmp_path / "x.jsonl", [{"question": "q"}])
    out = tmp_path / "results"
    out.mkdir()
    res = run_args(["--config", cfg, "--input", "x=%s" % (tmp_path / "x.jsonl"), "--output", out])
    assert res.returncode == 1
    assert res.stderr.strip()
    assert server.requests == []


def test_unselected_invalid_task_is_ignored(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    good = {"prompt": {"user": "{question}"}, "generation": {"scheme": "greedy"}, "output_field": "o"}
    bad = {"prompt": {"user": "{question}"}, "generation": {"scheme": "bogus"}, "output_field": "o"}
    write_multi(cfg, defaults_for(server.url), {"good": good, "bad": bad})
    write_jsonl(tmp_path / "g.jsonl", [{"question": "q"}])
    out = tmp_path / "results"
    out.mkdir()
    res = run_args([
        "--config", cfg, "--input", "good=%s" % (tmp_path / "g.jsonl"),
        "--output", out, "--task", "good",
    ])
    assert res.returncode == 0, res.stderr
    assert read_jsonl(out / "good.jsonl")[0]["output"] == {"o": "Echo: q"}


def test_multi_task_output_must_be_directory(tmp_path, server):
    cfg, _ = setup_two_tasks(tmp_path, server)
    outfile = tmp_path / "not_a_dir.jsonl"
    outfile.write_text("existing\n", encoding="utf-8")
    res = run_args([
        "--config", cfg,
        "--input", "gsm8k=%s" % (tmp_path / "math.jsonl"),
        "--input", "mmlu=%s" % (tmp_path / "qa.jsonl"),
        "--output", outfile,
    ])
    assert res.returncode == 1
    assert res.stderr.strip()


# ------------------------------------------------------------ single-task compat


def test_single_task_summary_has_no_tasks_key(tmp_path, server):
    # Single-task (Part 1 `task:`) configs keep the Part 1 summary shape:
    # the per-task `tasks` object is only part of the multi-task summary.
    server.script["q1"] = ["#### 4"]
    server.script["q2"] = ["#### 1"]
    task = base_task(server.url)
    rows = [{"question": "q1", "answer": "4"}, {"question": "q2", "answer": "2"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    assert len(res.rows) == 2
    s = res.summary
    assert "tasks" not in s, s
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["total_api_calls"] == 2
    for key in (
        "total", "passed", "failed", "total_prompt_tokens",
        "total_completion_tokens", "total_api_calls",
        "elapsed_seconds", "throughput_rpm",
    ):
        assert key in s, key


# ------------------------------------------------------------ extraction


def test_letter_extraction_forms(tmp_path, server):
    responses = {
        "q1": "A",
        "q2": "(B)",
        "q3": "C)",
        "q4": "Answer: D",
        "q5": "I think it is (C) because of reasons",
        "q6": "no letter here",
    }
    expected = {"q1": "A", "q2": "B", "q3": "C", "q4": "D", "q5": "C", "q6": None}
    for k, v in responses.items():
        server.script[k] = [v]
    task = base_task(server.url)
    task["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "letter"}
    rows = [{"question": k, "answer": expected[k] or "A"} for k in responses]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    out = res.rows
    for row, r in zip(rows, out):
        exp = expected[row["question"]]
        assert r["result"]["extracted_answer"] == exp, (row, r)
        assert r["result"]["passed"] is (exp is not None)


def test_first_number_extraction(tmp_path, server):
    server.script["n1"] = ["Score 7 then 9"]
    server.script["n2"] = ["value is 3.25, later 10"]
    server.script["n3"] = ["nothing"]
    task = base_task(server.url)
    task["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "first_number"}
    rows = [
        {"question": "n1", "answer": "7"},
        {"question": "n2", "answer": "3.25"},
        {"question": "n3", "answer": "1"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r1, r2, r3 = res.rows
    assert r1["result"]["extracted_answer"] == "7"
    assert r1["result"]["passed"] is True
    assert r2["result"]["extracted_answer"] == "3.25"
    assert r2["result"]["passed"] is True
    assert r3["result"]["passed"] is False
    assert r3["result"]["extracted_answer"] is None


# ------------------------------------------------------------ script evaluation


def script_task(url, command_template, success=0, scheme="greedy", n=None):
    task = base_task(url)
    task["prompt"] = {"system": "Write code.", "user": "{problem}"}
    gen = {"scheme": scheme, "max_tokens": 64}
    if scheme != "greedy":
        gen["temperature"] = 0.8
        gen["n"] = n
    task["generation"] = gen
    task["evaluation"] = {
        "type": "script",
        "command_template": command_template,
        "success_exit_code": success,
    }
    task["output_field"] = "code"
    return task


def test_script_evaluation_nested_response_placeholder(tmp_path, server):
    server.script["write good code"] = ["this is good code indeed"]
    server.script["write bad code"] = ["this is terrible"]
    task = script_task(server.url, "{test_code}")
    test_code = "echo '{__response__}' | grep -q 'good code'"
    rows = [
        {"problem": "write good code", "test_code": test_code},
        {"problem": "write bad code", "test_code": test_code},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["input"] == rows[0]
    assert r0["output"] == {"code": "this is good code indeed"}
    assert r0["result"]["passed"] is True
    assert r0["result"]["attempts"] == 1
    assert r1["result"]["passed"] is False
    assert r1["output"] == {"code": "this is terrible"}
    s = res.summary
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["total_api_calls"] == 2


def test_script_direct_response_and_row_fields(tmp_path, server):
    server.script["p1"] = ["hello"]
    server.script["p2"] = ["world"]
    task = script_task(server.url, "test '{__response__}' = '{expected}'")
    rows = [
        {"problem": "p1", "expected": "hello"},
        {"problem": "p2", "expected": "nope"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["passed"] is True
    assert r1["result"]["passed"] is False


def test_script_custom_success_exit_code(tmp_path, server):
    server.script["p3"] = ["x"]
    server.script["p0"] = ["y"]
    task = script_task(server.url, "exit {code}", success=3)
    rows = [{"problem": "p3", "code": 3}, {"problem": "p0", "code": 0}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["passed"] is True
    assert r1["result"]["passed"] is False


def test_script_output_not_in_jsonl(tmp_path, server):
    server.script["p"] = ["resp"]
    task = script_task(server.url, "echo STDOUT_MARKER_XYZ; echo STDERR_MARKER_XYZ 1>&2; exit 0")
    res = run_cli(tmp_path, task, [{"problem": "p"}])
    assert res.returncode == 0, res.stderr
    text = Path(res.output_path).read_text(encoding="utf-8")
    assert "STDOUT_MARKER_XYZ" not in text
    assert "STDERR_MARKER_XYZ" not in text
    assert res.rows[0]["result"]["passed"] is True
    assert res.summary["passed"] == 1


def test_script_with_rejection_sampling(tmp_path, server):
    server.script["gen"] = ["bad one", "still bad", "good code", "never reached"]
    task = script_task(
        server.url, "echo '{__response__}' | grep -q 'good code'", scheme="rejection", n=4
    )
    res = run_cli(tmp_path, task, [{"problem": "gen"}])
    assert res.returncode == 0, res.stderr
    r = res.rows[0]
    assert r["output"] == {"code": "good code"}
    assert r["result"]["passed"] is True
    assert r["result"]["attempts"] == 3
    assert len(server.requests_for("gen")) == 3
    assert res.summary["total_api_calls"] == 3


def test_script_timeout_is_failure(tmp_path, server):
    server.script["slow"] = ["zzz"]
    server.script["fast"] = ["ok"]
    task = script_task(server.url, "{cmd}")
    rows = [{"problem": "slow", "cmd": "sleep 20"}, {"problem": "fast", "cmd": "true"}]
    res = run_cli(tmp_path, task, rows, timeout=55)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["passed"] is False
    assert r1["result"]["passed"] is True


# ------------------------------------------------------------ llm_judge


JUDGE_SYSTEM = "You are a quality evaluator. Respond with only a single integer from 1 to 10."
JUDGE_USER = "Rate this response:\n{__response__}\n\nCriteria: {criteria}\n\nScore:"


def judge_user(response, criteria):
    return "Rate this response:\n%s\n\nCriteria: %s\n\nScore:" % (response, criteria)


def judge_task(url, model=None):
    task = base_task(url)
    task["name"] = "review"
    task["prompt"] = {"system": "You are a writing assistant.", "user": "{prompt_text}"}
    task["generation"] = {"scheme": "greedy", "max_tokens": 64}
    ev = {
        "type": "llm_judge",
        "judge_prompt": {"system": JUDGE_SYSTEM, "user": JUDGE_USER},
        "threshold": 7,
        "extract": "first_number",
    }
    if model is not None:
        ev["model"] = model
    task["evaluation"] = ev
    task["output_field"] = "response"
    return task


def test_llm_judge_pass_fail_and_meta(tmp_path, server):
    server.script["write a poem"] = ["Roses are red"]
    server.script["write a story"] = ["Once upon a time"]
    server.script[judge_user("Roses are red", "rhyme")] = ["8"]
    server.script[judge_user("Once upon a time", "plot")] = ["Score: 4"]
    task = judge_task(server.url)
    rows = [
        {"prompt_text": "write a poem", "criteria": "rhyme"},
        {"prompt_text": "write a story", "criteria": "plot"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["input"] == rows[0]
    assert r0["output"] == {"response": "Roses are red"}
    assert r0["result"]["passed"] is True
    assert r0["result"]["judge_score"] == 8
    assert r0["result"]["attempts"] == 1
    check_meta(r0["meta"])
    check_meta(r0["meta"]["judge_meta"])

    assert r1["output"] == {"response": "Once upon a time"}
    assert r1["result"]["passed"] is False
    assert r1["result"]["judge_score"] == 4
    check_meta(r1["meta"]["judge_meta"])

    (j0,) = server.requests_for(judge_user("Roses are red", "rhyme"))
    assert j0["messages"][0] == {"role": "system", "content": JUDGE_SYSTEM}
    assert j0["model"] == "gpt-4"
    assert len(server.requests) == 4

    s = res.summary
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["total_api_calls"] == 4
    # single-task (Part 1 format) summary has no per-task `tasks` object;
    # per-task judge call counting is covered by the multi-task judge test.
    assert "tasks" not in s


def test_llm_judge_threshold_is_inclusive(tmp_path, server):
    server.script["p"] = ["resp"]
    server.script[judge_user("resp", "c")] = ["7"]
    task = judge_task(server.url)
    res = run_cli(tmp_path, task, [{"prompt_text": "p", "criteria": "c"}])
    assert res.returncode == 0, res.stderr
    r = res.rows[0]
    assert r["result"]["passed"] is True
    assert r["result"]["judge_score"] == 7


def test_llm_judge_uses_evaluation_model(tmp_path, server):
    server.script["p"] = ["resp"]
    server.script[judge_user("resp", "c")] = ["9"]
    task = judge_task(server.url, model="judge-model")
    res = run_cli(tmp_path, task, [{"prompt_text": "p", "criteria": "c"}])
    assert res.returncode == 0, res.stderr
    (gen,) = server.requests_for("p")
    (jr,) = server.requests_for(judge_user("resp", "c"))
    assert gen["model"] == "gpt-4"
    assert jr["model"] == "judge-model"
    r = res.rows[0]
    assert r["meta"]["model"] == "gpt-4"
    assert r["meta"]["judge_meta"]["model"] == "judge-model"


def test_eval_model_cli_override(tmp_path, server):
    server.script["p"] = ["resp"]
    server.script[judge_user("resp", "c")] = ["9"]
    task = judge_task(server.url, model="judge-model")
    res = run_cli(
        tmp_path, task, [{"prompt_text": "p", "criteria": "c"}],
        extra_args=["--eval-model", "override-judge"],
    )
    assert res.returncode == 0, res.stderr
    (gen,) = server.requests_for("p")
    (jr,) = server.requests_for(judge_user("resp", "c"))
    assert gen["model"] == "gpt-4"
    assert jr["model"] == "override-judge"
    assert res.rows[0]["meta"]["judge_meta"]["model"] == "override-judge"


def test_llm_judge_in_multi_task_counts_calls(tmp_path, server):
    server.script["gsm one"] = ["#### 5"]
    server.script["gsm two"] = ["#### 8"]
    server.script["p1"] = ["r1"]
    server.script["p2"] = ["r2"]
    server.script[judge_user("r1", "c")] = ["10"]
    server.script[judge_user("r2", "c")] = ["2"]
    review = {
        "prompt": {"system": "You are a writing assistant.", "user": "{prompt_text}"},
        "generation": {"scheme": "greedy"},
        "evaluation": {
            "type": "llm_judge",
            "judge_prompt": {"system": JUDGE_SYSTEM, "user": JUDGE_USER},
            "threshold": 7,
            "extract": "first_number",
        },
        "output_field": "response",
    }
    cfg = tmp_path / "multi.yaml"
    write_multi(cfg, defaults_for(server.url), {"gsm8k": gsm_task(), "review": review})
    write_jsonl(tmp_path / "math.jsonl", GSM_ROWS)
    rrows = [{"prompt_text": "p1", "criteria": "c"}, {"prompt_text": "p2", "criteria": "c"}]
    write_jsonl(tmp_path / "rev.jsonl", rrows)
    out = tmp_path / "results"
    out.mkdir()
    res = run_args([
        "--config", cfg,
        "--input", "gsm8k=%s" % (tmp_path / "math.jsonl"),
        "--input", "review=%s" % (tmp_path / "rev.jsonl"),
        "--output", out, "--eval-model", "judge-x",
    ])
    assert res.returncode == 0, res.stderr
    rev = read_jsonl(out / "review.jsonl")
    assert [r["input"] for r in rev] == rrows
    assert rev[0]["result"]["passed"] is True
    assert rev[0]["result"]["judge_score"] == 10
    assert rev[1]["result"]["passed"] is False
    assert rev[1]["result"]["judge_score"] == 2
    assert server.requests_for(judge_user("r1", "c"))[0]["model"] == "judge-x"
    assert server.requests_for("p1")[0]["model"] == "gpt-4"
    s = res.summary
    assert s["total"] == 4
    assert s["passed"] == 3
    assert s["failed"] == 1
    assert s["total_api_calls"] == 6
    assert s["tasks"]["gsm8k"]["total_api_calls"] == 2
    assert s["tasks"]["review"]["total_api_calls"] == 4
    assert s["tasks"]["review"]["passed"] == 1
