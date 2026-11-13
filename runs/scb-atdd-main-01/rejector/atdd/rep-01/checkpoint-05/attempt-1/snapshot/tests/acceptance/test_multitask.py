"""Acceptance tests for Part 2: multi-task configs, letter/first_number
extraction, script and llm_judge evaluation, --task / --input-dir / --eval-model."""

import json
import subprocess
import sys
import time
from pathlib import Path

import yaml

from conftest import REJECTOR, TIMEOUT, parse_summary, read_jsonl, user_msg, write_jsonl


def sys_msg(body):
    for m in body["messages"]:
        if m["role"] == "system":
            return m["content"]
    return ""


JUDGE_SYS = "You are a quality evaluator. Respond with only a single integer from 1 to 10."


def routing_responder(body, srv):
    """Deterministic responses keyed by system prompt + user message."""
    s = sys_msg(body)
    u = user_msg(body)
    if s == JUDGE_SYS:
        # judge: score encoded in the response being judged: "...score=N..."
        marker = u.split("score=")[1].split(";")[0]
        return 200, marker, {"prompt_tokens": 50, "completion_tokens": 2}
    if s.startswith("MATH"):
        q = u
        if q == "fail":
            return 200, "#### 0", None
        return 200, "work\n#### %s" % q.split()[-1], None
    if s.startswith("MCQ"):
        return 200, u.split("||")[1], None
    if s.startswith("WRITE"):
        return 200, "essay score=%s; end" % u.split("=")[1], {"prompt_tokens": 12, "completion_tokens": 30}
    if s.startswith("CODE"):
        return 200, u.split("=>")[1], None
    return 200, "unknown", None


def math_task(**over):
    t = {
        "prompt": {"system": "MATH solve. Answer after ####.", "user": "{question}"},
        "generation": {"scheme": "greedy"},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }
    t.update(over)
    return t


def mcq_task(**over):
    t = {
        "prompt": {"system": "MCQ answer with a letter.", "user": "{question}||{reply}"},
        "generation": {"scheme": "greedy"},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "letter"},
        "output_field": "choice",
    }
    t.update(over)
    return t


def judge_task(threshold=7, **ev_over):
    ev = {
        "type": "llm_judge",
        "judge_prompt": {
            "system": JUDGE_SYS,
            "user": "Original: {prompt_text}\nResponse:\n{__response__}\nCriteria: {criteria}\nScore:",
        },
        "threshold": threshold,
        "extract": "first_number",
    }
    ev.update(ev_over)
    return {
        "prompt": {"system": "WRITE a response.", "user": "{prompt_text}"},
        "generation": {"scheme": "greedy"},
        "evaluation": ev,
        "output_field": "response",
    }


def script_task(template="{test_code}", success=0, scheme="greedy", n=1):
    gen = {"scheme": scheme}
    if scheme != "greedy":
        gen.update({"temperature": 0.8, "n": n})
    return {
        "prompt": {"system": "CODE write.", "user": "{problem}"},
        "generation": gen,
        "evaluation": {"type": "script", "command_template": template, "success_exit_code": success},
        "output_field": "code",
    }


def defaults(url, **over):
    d = {"api_url": url, "model": "gpt-4", "rpm": 6000, "generation": {"max_tokens": 64}}
    d.update(over)
    return d


def run_multi(tmp_path, config, inputs, mode="map", extra_args=(), output=None):
    cfg = tmp_path / "multi.yaml"
    cfg.write_text(yaml.safe_dump(config, sort_keys=False))
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    args = []
    for name, rows in inputs.items():
        p = data / ("%s.jsonl" % name)
        write_jsonl(p, rows)
        if mode == "map":
            args += ["--input", "%s=%s" % (name, p)]
    if mode == "dir":
        args += ["--input-dir", str(data)]
    out = output if output is not None else tmp_path / "results"
    cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg), *args,
           "--output", str(out), *extra_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))
    return proc, Path(out)


def run_single(tmp_path, task, rows, extra_args=()):
    cfg = tmp_path / "single.yaml"
    cfg.write_text(yaml.safe_dump({"task": task}, sort_keys=False))
    inp = tmp_path / "in.jsonl"
    write_jsonl(inp, rows)
    out = tmp_path / "single_out.jsonl"
    cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg), "--input", str(inp),
           "--output", str(out), *extra_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))
    return proc, out


MATH_ROWS = [
    {"question": "q 3", "answer": "3"},
    {"question": "fail", "answer": "5"},
    {"question": "q 7", "answer": "7"},
]
MCQ_ROWS = [
    {"question": "capital?", "reply": "The answer is B) Paris", "answer": "B"},
    {"question": "x?", "reply": "A", "answer": "A"},
    {"question": "y?", "reply": "(C)", "answer": "C"},
    {"question": "z?", "reply": "D) because", "answer": "D"},
    {"question": "w?", "reply": "Answer: A", "answer": "A"},
    {"question": "v?", "reply": "Answer: C", "answer": "B"},
]


# ---------------------------------------------------------------- multi-task basics


def test_multitask_explicit_inputs_outputs_and_summary(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"gsm8k": math_task(), "mmlu": mcq_task()}}
    proc, out = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS, "mmlu": MCQ_ROWS})
    assert proc.returncode == 0, proc.stderr
    assert out.is_dir()
    assert sorted(p.name for p in out.iterdir()) == ["gsm8k.jsonl", "mmlu.jsonl"]

    g = read_jsonl(out / "gsm8k.jsonl")
    assert [r["input"] for r in g] == MATH_ROWS
    assert [r["result"]["passed"] for r in g] == [True, False, True]
    assert g[0]["output"] == {"solution": "work\n#### 3"}

    m = read_jsonl(out / "mmlu.jsonl")
    assert [r["input"] for r in m] == MCQ_ROWS
    assert [r["result"]["extracted_answer"] for r in m] == ["B", "A", "C", "D", "A", "C"]
    assert [r["result"]["passed"] for r in m] == [True, True, True, True, True, False]
    assert m[0]["output"] == {"choice": "The answer is B) Paris"}

    s = parse_summary(proc.stdout)
    assert s["total"] == 9
    assert s["passed"] == 7
    assert s["failed"] == 2
    assert s["total_api_calls"] == 9
    assert isinstance(s["elapsed_seconds"], (int, float))
    assert isinstance(s["throughput_rpm"], (int, float))
    assert set(s["tasks"]) == {"gsm8k", "mmlu"}
    gs = s["tasks"]["gsm8k"]
    assert (gs["total"], gs["passed"], gs["failed"], gs["total_api_calls"]) == (3, 2, 1, 3)
    ms = s["tasks"]["mmlu"]
    assert (ms["total"], ms["passed"], ms["failed"], ms["total_api_calls"]) == (6, 5, 1, 6)


def test_multitask_input_dir_mode(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"gsm8k": math_task(), "mmlu": mcq_task()}}
    proc, out = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS, "mmlu": MCQ_ROWS}, mode="dir")
    assert proc.returncode == 0, proc.stderr
    assert [r["result"]["passed"] for r in read_jsonl(out / "gsm8k.jsonl")] == [True, False, True]
    assert len(read_jsonl(out / "mmlu.jsonl")) == 6
    s = parse_summary(proc.stdout)
    assert s["total"] == 9
    assert set(s["tasks"]) == {"gsm8k", "mmlu"}


def test_defaults_merge_and_task_overrides(tmp_path, make_server):
    srv = make_server(routing_responder)
    d = defaults(srv.url, model="base-model")
    d["generation"] = {"max_tokens": 77, "temperature": 0.5}
    d["prompt"] = {"system": "MATH default system. ####"}
    t1 = math_task()
    t1["prompt"] = {"user": "{question}"}  # system comes from defaults
    t1["generation"] = {"scheme": "sample"}  # temperature + max_tokens from defaults
    t2 = mcq_task(model="other-model")
    t2["generation"] = {"scheme": "greedy", "max_tokens": 11}
    config = {"defaults": d, "tasks": {"a": t1, "b": t2}}
    proc, out = run_multi(tmp_path, config, {"a": MATH_ROWS[:1], "b": MCQ_ROWS[:1]})
    assert proc.returncode == 0, proc.stderr
    by_sys = {sys_msg(b): b for b in srv.requests}
    a = by_sys["MATH default system. ####"]
    assert a["model"] == "base-model"
    assert a["max_tokens"] == 77
    assert a["temperature"] == 0.5
    assert user_msg(a) == "q 3"
    b = by_sys["MCQ answer with a letter."]
    assert b["model"] == "other-model"
    assert b["max_tokens"] == 11
    assert b["temperature"] == 0.0
    assert read_jsonl(out / "a.jsonl")[0]["meta"]["model"] == "base-model"
    assert read_jsonl(out / "b.jsonl")[0]["meta"]["model"] == "other-model"


def test_missing_required_field_in_defaults_and_task(tmp_path, make_server):
    srv = make_server(routing_responder)
    d = defaults(srv.url)
    del d["model"]
    config = {"defaults": d, "tasks": {"gsm8k": math_task()}}
    proc, _ = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS})
    assert proc.returncode == 1
    assert proc.stderr.strip()
    assert srv.requests == []


def test_task_selection_runs_only_selected(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"gsm8k": math_task(), "mmlu": mcq_task()}}
    # no input supplied for mmlu: must not be required
    proc, out = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS}, extra_args=["--task", "gsm8k"])
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in out.iterdir()) == ["gsm8k.jsonl"]
    assert all(sys_msg(b).startswith("MATH") for b in srv.requests)
    s = parse_summary(proc.stdout)
    assert set(s["tasks"]) == {"gsm8k"}
    assert s["total"] == 3
    assert s["total_api_calls"] == 3


def test_task_selection_input_dir_ignores_unselected(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {
        "defaults": defaults(srv.url),
        "tasks": {"gsm8k": math_task(), "mmlu": mcq_task(), "other": math_task()},
    }
    proc, out = run_multi(
        tmp_path, config, {"gsm8k": MATH_ROWS, "mmlu": MCQ_ROWS}, mode="dir",
        extra_args=["--task", "gsm8k", "--task", "mmlu"],
    )
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in out.iterdir()) == ["gsm8k.jsonl", "mmlu.jsonl"]
    s = parse_summary(proc.stdout)
    assert set(s["tasks"]) == {"gsm8k", "mmlu"}
    assert s["total"] == 9


def test_missing_input_for_selected_task_errors(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"gsm8k": math_task(), "mmlu": mcq_task()}}
    proc, _ = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS})
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_missing_file_in_input_dir_errors(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"gsm8k": math_task(), "mmlu": mcq_task()}}
    proc, _ = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS}, mode="dir",
                        extra_args=["--task", "mmlu"])
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_input_map_and_input_dir_cannot_combine(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"gsm8k": math_task()}}
    data = tmp_path / "data"
    proc, _ = run_multi(tmp_path, config, {"gsm8k": MATH_ROWS},
                        extra_args=["--input-dir", str(data)])
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_multitask_order_preserved_with_interleaving(tmp_path, make_server):
    def responder(body, srv):
        u = user_msg(body)
        i = int(u.split("||")[0].split()[-1])
        time.sleep(0.03 * (8 - i))
        if sys_msg(body).startswith("MATH"):
            return 200, "#### %d" % i, None
        return 200, "ABCD"[i % 4], None

    srv = make_server(responder)
    config = {"defaults": defaults(srv.url), "tasks": {"m": math_task(), "q": mcq_task()}}
    mrows = [{"question": "row %d" % i, "answer": str(i)} for i in range(8)]
    qrows = [{"question": "row %d" % i, "reply": "x", "answer": "ABCD"[i % 4]} for i in range(8)]
    proc, out = run_multi(tmp_path, config, {"m": mrows, "q": qrows})
    assert proc.returncode == 0, proc.stderr
    m = read_jsonl(out / "m.jsonl")
    q = read_jsonl(out / "q.jsonl")
    assert [r["input"] for r in m] == mrows
    assert [r["input"] for r in q] == qrows
    assert [r["output"]["solution"] for r in m] == ["#### %d" % i for i in range(8)]
    assert all(r["result"]["passed"] for r in m + q)


# ---------------------------------------------------------------- single-task compat


def test_single_task_letter_extract_still_single_file(tmp_path, make_server):
    srv = make_server(routing_responder)
    task = dict(mcq_task(), name="mmlu", api_url=srv.url, model="gpt-4", rpm=6000)
    proc, out = run_single(tmp_path, task, MCQ_ROWS)
    assert proc.returncode == 0, proc.stderr
    assert out.is_file()
    res = read_jsonl(out)
    assert [r["result"]["passed"] for r in res] == [True, True, True, True, True, False]
    s = parse_summary(proc.stdout)
    assert s["total"] == 6 and s["passed"] == 5


# ---------------------------------------------------------------- llm_judge


JUDGE_ROWS = [
    {"prompt_text": "p=8", "criteria": "clarity"},
    {"prompt_text": "p=6", "criteria": "depth"},
    {"prompt_text": "p=7", "criteria": "style"},
]


def test_llm_judge_threshold_score_and_meta(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"review": judge_task(threshold=7)}}
    proc, out = run_multi(tmp_path, config, {"review": JUDGE_ROWS})
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out / "review.jsonl")
    assert [r["result"]["passed"] for r in res] == [True, False, True]
    assert [r["result"]["judge_score"] for r in res] == [8, 6, 7]
    assert res[0]["output"] == {"response": "essay score=8; end"}
    for r in res:
        meta = r["meta"]
        assert meta["model"] == "gpt-4"
        assert meta["prompt_tokens"] == 12 and meta["completion_tokens"] == 30
        jm = meta["judge_meta"]
        assert jm["model"] == "gpt-4"
        assert jm["prompt_tokens"] == 50
        assert jm["completion_tokens"] == 2
        assert jm["total_tokens"] == 52
        assert jm["finish_reason"] == "stop"
        assert isinstance(jm["latency_ms"], (int, float))

    judge_reqs = [b for b in srv.requests if sys_msg(b) == JUDGE_SYS]
    assert len(judge_reqs) == 3
    assert all(b["model"] == "gpt-4" for b in judge_reqs)
    assert sorted(user_msg(b) for b in judge_reqs) == sorted(
        "Original: %s\nResponse:\nessay score=%s; end\nCriteria: %s\nScore:"
        % (r["prompt_text"], r["prompt_text"].split("=")[1], r["criteria"])
        for r in JUDGE_ROWS
    )

    s = parse_summary(proc.stdout)
    assert s["total"] == 3 and s["passed"] == 2 and s["failed"] == 1
    assert s["total_api_calls"] == 6
    assert s["tasks"]["review"]["total_api_calls"] == 6


def test_llm_judge_first_number_decimal_and_text(tmp_path, make_server):
    def responder(body, srv):
        if sys_msg(body) == JUDGE_SYS:
            return 200, {"a": "Score: 7.5 out of 10", "b": "I give it 3, maybe 9"}[
                user_msg(body).split("|")[1]], None
        return 200, "resp|%s|" % user_msg(body), None

    srv = make_server(responder)
    t = judge_task(threshold=7)
    t["evaluation"]["judge_prompt"]["user"] = "{__response__}"
    config = {"defaults": defaults(srv.url), "tasks": {"review": t}}
    rows = [{"prompt_text": "a"}, {"prompt_text": "b"}]
    proc, out = run_multi(tmp_path, config, {"review": rows})
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out / "review.jsonl")
    assert [r["result"]["judge_score"] for r in res] == [7.5, 3]
    assert [r["result"]["passed"] for r in res] == [True, False]


def test_llm_judge_evaluation_model(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url),
              "tasks": {"review": judge_task(model="judge-model")}}
    proc, out = run_multi(tmp_path, config, {"review": JUDGE_ROWS[:1]})
    assert proc.returncode == 0, proc.stderr
    gen = [b for b in srv.requests if sys_msg(b) != JUDGE_SYS]
    jud = [b for b in srv.requests if sys_msg(b) == JUDGE_SYS]
    assert [b["model"] for b in gen] == ["gpt-4"]
    assert [b["model"] for b in jud] == ["judge-model"]
    r = read_jsonl(out / "review.jsonl")[0]
    assert r["meta"]["model"] == "gpt-4"
    assert r["meta"]["judge_meta"]["model"] == "judge-model"


def test_eval_model_cli_override(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url),
              "tasks": {"review": judge_task(model="judge-model"), "gsm8k": math_task()}}
    proc, out = run_multi(tmp_path, config, {"review": JUDGE_ROWS[:1], "gsm8k": MATH_ROWS[:1]},
                          extra_args=["--eval-model", "cli-judge"])
    assert proc.returncode == 0, proc.stderr
    jud = [b for b in srv.requests if sys_msg(b) == JUDGE_SYS]
    gen = [b for b in srv.requests if sys_msg(b) != JUDGE_SYS]
    assert [b["model"] for b in jud] == ["cli-judge"]
    assert all(b["model"] == "gpt-4" for b in gen)
    r = read_jsonl(out / "review.jsonl")[0]
    assert r["meta"]["judge_meta"]["model"] == "cli-judge"


# ---------------------------------------------------------------- script


def test_script_eval_pass_fail_with_nested_response(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"code_gen": script_task()}}
    rows = [
        {"problem": "p=>write good code", "test_code": "echo '{__response__}' | grep -q 'good code'"},
        {"problem": "p=>write bad stuff", "test_code": "echo '{__response__}' | grep -q 'good code'"},
        {"problem": "p=>hello", "test_code": "test '{__response__}' = 'hello'"},
    ]
    proc, out = run_multi(tmp_path, config, {"code_gen": rows})
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out / "code_gen.jsonl")
    assert [r["result"]["passed"] for r in res] == [True, False, True]
    assert res[0]["output"] == {"code": "write good code"}
    s = parse_summary(proc.stdout)
    assert (s["passed"], s["failed"], s["total_api_calls"]) == (2, 1, 3)
    assert s["tasks"]["code_gen"]["total_api_calls"] == 3


def test_script_eval_template_fields_and_success_code(tmp_path, make_server):
    srv = make_server(routing_responder)
    t = script_task(template="test '{__response__}' = '{expected}' && exit 3 || exit 0", success=3)
    config = {"defaults": defaults(srv.url), "tasks": {"c": t}}
    rows = [
        {"problem": "x=>abc", "expected": "abc"},
        {"problem": "x=>abc", "expected": "xyz"},
    ]
    proc, out = run_multi(tmp_path, config, {"c": rows})
    assert proc.returncode == 0, proc.stderr
    assert [r["result"]["passed"] for r in read_jsonl(out / "c.jsonl")] == [True, False]


def test_script_output_not_in_results(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"c": script_task()}}
    rows = [{"problem": "x=>ok", "test_code": "echo SCRIPT_STDOUT_MARK; echo SCRIPT_STDERR_MARK 1>&2; exit 0"}]
    proc, out = run_multi(tmp_path, config, {"c": rows})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "c.jsonl")[0]
    assert r["result"]["passed"] is True
    rest = dict(r)
    rest.pop("input")
    assert "SCRIPT_STDOUT_MARK" not in json.dumps(rest)
    assert "SCRIPT_STDERR_MARK" not in json.dumps(rest)
    assert "SCRIPT_STDOUT_MARK" not in proc.stdout
    assert parse_summary(proc.stdout)["passed"] == 1


def test_script_rejection_retries_until_pass(tmp_path, make_server):
    def responder(body, srv):
        c = srv.bump("k")
        return 200, "v%d" % c, None

    srv = make_server(responder)
    t = script_task(scheme="rejection", n=3)
    config = {"defaults": defaults(srv.url), "tasks": {"c": t}}
    rows = [{"problem": "x", "test_code": "test '{__response__}' = 'v2'"}]
    proc, out = run_multi(tmp_path, config, {"c": rows})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "c.jsonl")[0]
    assert r["result"]["passed"] is True
    assert r["result"]["attempts"] == 2
    assert r["output"] == {"code": "v2"}


def test_script_timeout_is_failure(tmp_path, make_server):
    srv = make_server(routing_responder)
    config = {"defaults": defaults(srv.url), "tasks": {"c": script_task()}}
    rows = [
        {"problem": "x=>slow", "test_code": "sleep 15; exit 0"},
        {"problem": "x=>fast", "test_code": "exit 0"},
    ]
    proc, out = run_multi(tmp_path, config, {"c": rows})
    assert proc.returncode == 0, proc.stderr
    assert [r["result"]["passed"] for r in read_jsonl(out / "c.jsonl")] == [False, True]
