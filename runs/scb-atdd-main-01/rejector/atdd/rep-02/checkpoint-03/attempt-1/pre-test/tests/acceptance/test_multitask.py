"""Part 2 multi-task configs: defaults/tasks merge, --input task=path,
--input-dir, --task selection, output directory and per-task summary."""

import json
import subprocess
import sys

from conftest import (ROOT, SUBPROCESS_TIMEOUT, Reply, clean_env,
                      system_content, user_content)

MATH_SYS = "Solve the math problem. Put your final answer after ####."
MC_SYS = "Answer the multiple choice question with a single letter."
WRITE_SYS = "You are a writing assistant."
JUDGE_SYS = "You are a quality evaluator. Respond with only an integer."


def multi_config(url, **extra_defaults):
    defaults = {"api_url": url, "model": "base-model", "rpm": 600,
                "generation": {"max_tokens": 77}}
    defaults.update(extra_defaults)
    return {
        "defaults": defaults,
        "tasks": {
            "gsm8k": {
                "prompt": {"system": MATH_SYS, "user": "{question}"},
                "generation": {"scheme": "rejection", "temperature": 0.7,
                               "n": 3},
                "evaluation": {"type": "exact_match", "answer_field": "answer",
                               "extract": "last_number"},
                "output_field": "solution",
            },
            "mmlu": {
                "model": "mc-model",
                "prompt": {"system": MC_SYS,
                           "user": "{question}\n\nA) {a}\nB) {b}\nC) {c}\nD) {d}"},
                "generation": {"scheme": "greedy", "max_tokens": 5},
                "evaluation": {"type": "exact_match", "answer_field": "answer",
                               "extract": "letter"},
                "output_field": "choice",
            },
            "review": {
                "prompt": {"system": WRITE_SYS, "user": "{prompt_text}"},
                "generation": {"scheme": "greedy"},
                "evaluation": {
                    "type": "llm_judge",
                    "judge_prompt": {
                        "system": JUDGE_SYS,
                        "user": "Prompt: {prompt_text}\nResponse:\n"
                                "{__response__}\nCriteria: {criteria}\nScore:"},
                    "threshold": 7,
                    "extract": "first_number"},
                "output_field": "response",
            },
        },
    }


MATH_ROWS = [{"question": "m0", "answer": "4"},
             {"question": "m1", "answer": "5"},
             {"question": "m2", "answer": "6"}]
MC_ROWS = [{"question": "Capital of France?", "a": "London", "b": "Paris",
            "c": "Berlin", "d": "Madrid", "answer": "B"},
           {"question": "Capital of Spain?", "a": "London", "b": "Paris",
            "c": "Berlin", "d": "Madrid", "answer": "D"}]
REVIEW_ROWS = [{"prompt_text": "write about cats", "criteria": "clear"},
               {"prompt_text": "write about dogs", "criteria": "clear"}]


def responder(body, idx):
    sysmsg = system_content(body)
    user = user_content(body) or ""
    if sysmsg == MATH_SYS:
        # m0: correct first try; m1: correct on 2nd try; m2: never correct
        q = user
        if q == "m0":
            return Reply("#### 4")
        if q == "m1":
            return Reply("#### 5" if idx == 1 else "#### 0", delay=0.2)
        return Reply("#### 0")
    if sysmsg == MC_SYS:
        return Reply("The answer is B) Paris")
    if sysmsg == WRITE_SYS:
        return Reply(f"essay on {user}")
    if sysmsg == JUDGE_SYS:
        return Reply("8" if "cats" in user else "3",
                     prompt_tokens=40, completion_tokens=1)
    return Reply("unexpected", status=400)


def write_cfg(tmp, cfg, name="multi.yaml"):
    p = tmp / name
    p.write_text(json.dumps(cfg, indent=2))
    return p


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def cli(*args):
    cmd = [sys.executable, str(ROOT / "rejector.py"), "run", *map(str, args)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=SUBPROCESS_TIMEOUT, env=clean_env(),
                          stdin=subprocess.DEVNULL)


def read_jsonl(path):
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def setup_all(tmp_path, server, cfg=None):
    server.responder = responder
    cfg_path = write_cfg(tmp_path, cfg or multi_config(server.url))
    m = write_rows(tmp_path / "math.jsonl", MATH_ROWS)
    q = write_rows(tmp_path / "qa.jsonl", MC_ROWS)
    rv = write_rows(tmp_path / "rev.jsonl", REVIEW_ROWS)
    out = tmp_path / "results"
    out.mkdir()
    return cfg_path, m, q, rv, out


def by_sys(server, sysmsg):
    return [b for b in server.requests if system_content(b) == sysmsg]


# ---------------------------------------------------------------- full run

def test_multi_task_explicit_inputs(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--input", f"mmlu={q}",
            "--input", f"review={rv}", "--output", out)
    assert p.returncode == 0, p.stderr
    assert sorted(x.name for x in out.iterdir()) == \
        ["gsm8k.jsonl", "mmlu.jsonl", "review.jsonl"]

    g = read_jsonl(out / "gsm8k.jsonl")
    assert [r["input"] for r in g] == MATH_ROWS
    assert [r["result"]["passed"] for r in g] == [True, True, False]
    assert [r["result"]["attempts"] for r in g] == [1, 2, 3]
    assert g[0]["output"] == {"solution": "#### 4"}
    assert g[2]["output"] is None

    mm = read_jsonl(out / "mmlu.jsonl")
    assert [r["input"] for r in mm] == MC_ROWS
    assert [r["result"]["extracted_answer"] for r in mm] == ["B", "B"]
    assert [r["result"]["passed"] for r in mm] == [True, False]
    assert mm[0]["output"] == {"choice": "The answer is B) Paris"}

    rr = read_jsonl(out / "review.jsonl")
    assert [r["input"] for r in rr] == REVIEW_ROWS
    assert [r["result"]["passed"] for r in rr] == [True, False]
    assert [r["result"]["judge_score"] for r in rr] == [8, 3]
    assert rr[0]["output"] == {"response": "essay on write about cats"}
    assert rr[0]["meta"]["judge_meta"]["prompt_tokens"] == 40

    s = json.loads(p.stdout.strip())
    assert s["total"] == 7
    assert s["passed"] == 4
    assert s["failed"] == 3
    # gsm8k 1+2+3 = 6, mmlu 2, review 2 gen + 2 judge = 4  -> 12
    # (consistent with the per-task totals asserted below: 6 + 2 + 4)
    assert s["total_api_calls"] == 12
    assert len(server.requests) == 12
    assert "elapsed_seconds" in s and "throughput_rpm" in s
    t = s["tasks"]
    assert set(t) == {"gsm8k", "mmlu", "review"}
    assert {k: t["gsm8k"][k] for k in
            ("total", "passed", "failed", "total_api_calls")} == \
        {"total": 3, "passed": 2, "failed": 1, "total_api_calls": 6}
    assert {k: t["mmlu"][k] for k in
            ("total", "passed", "failed", "total_api_calls")} == \
        {"total": 2, "passed": 1, "failed": 1, "total_api_calls": 2}
    assert {k: t["review"][k] for k in
            ("total", "passed", "failed", "total_api_calls")} == \
        {"total": 2, "passed": 1, "failed": 1, "total_api_calls": 4}


def test_defaults_merge_and_task_overrides(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--input", f"mmlu={q}",
            "--input", f"review={rv}", "--output", out)
    assert p.returncode == 0, p.stderr
    math = by_sys(server, MATH_SYS)
    mc = by_sys(server, MC_SYS)
    wr = by_sys(server, WRITE_SYS)
    jd = by_sys(server, JUDGE_SYS)
    # model: default vs task override; judge uses its task's model
    assert {b["model"] for b in math} == {"base-model"}
    assert {b["model"] for b in mc} == {"mc-model"}
    assert {b["model"] for b in wr} == {"base-model"}
    assert {b["model"] for b in jd} == {"base-model"}
    # generation merged per key: max_tokens from defaults unless overridden
    assert {b["max_tokens"] for b in math} == {77}
    assert {b["max_tokens"] for b in wr} == {77}
    assert {b["max_tokens"] for b in mc} == {5}
    assert {b["temperature"] for b in math} == {0.7}
    assert {b["temperature"] for b in mc} == {0.0}
    assert user_content(mc[0]).startswith("Capital of")
    assert "B) Paris" in user_content(mc[0])


def test_nested_prompt_merged_from_defaults(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 1")
    cfg = {"defaults": {"api_url": server.url, "model": "m", "rpm": 600,
                        "prompt": {"system": "SHARED SYSTEM"},
                        "evaluation": {"type": "exact_match",
                                       "answer_field": "answer",
                                       "extract": "last_number"}},
           "tasks": {"t1": {"prompt": {"user": "Q1 {question}"},
                            "output_field": "o"}}}
    cp = write_cfg(tmp_path, cfg)
    inp = write_rows(tmp_path / "in.jsonl", [{"question": "x", "answer": "1"}])
    out = tmp_path / "res"
    out.mkdir()
    p = cli("--config", cp, "--input", f"t1={inp}", "--output", out)
    assert p.returncode == 0, p.stderr
    assert system_content(server.requests[0]) == "SHARED SYSTEM"
    assert user_content(server.requests[0]) == "Q1 x"
    rows = read_jsonl(out / "t1.jsonl")
    assert rows[0]["result"]["passed"] is True
    assert rows[0]["output"] == {"o": "#### 1"}


def test_input_dir_mode(server, tmp_path):
    server.responder = responder
    cfg = write_cfg(tmp_path, multi_config(server.url))
    data = tmp_path / "data"
    write_rows(data / "gsm8k.jsonl", MATH_ROWS)
    write_rows(data / "mmlu.jsonl", MC_ROWS)
    write_rows(data / "review.jsonl", REVIEW_ROWS)
    out = tmp_path / "results"
    out.mkdir()
    p = cli("--config", cfg, "--input-dir", data, "--output", out)
    assert p.returncode == 0, p.stderr
    s = json.loads(p.stdout.strip())
    assert set(s["tasks"]) == {"gsm8k", "mmlu", "review"}
    assert s["total"] == 7
    assert len(read_jsonl(out / "mmlu.jsonl")) == 2
    assert len(read_jsonl(out / "gsm8k.jsonl")) == 3
    assert len(read_jsonl(out / "review.jsonl")) == 2


# ---------------------------------------------------------- task selection

def test_task_selection_only_runs_selected(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--output", out,
            "--task", "gsm8k")
    assert p.returncode == 0, p.stderr
    assert [x.name for x in out.iterdir()] == ["gsm8k.jsonl"]
    assert by_sys(server, MC_SYS) == [] and by_sys(server, WRITE_SYS) == []
    s = json.loads(p.stdout.strip())
    assert list(s["tasks"]) == ["gsm8k"]
    assert s["total"] == 3
    assert s["total_api_calls"] == 6


def test_task_selection_repeatable(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"mmlu={q}", "--input",
            f"review={rv}", "--output", out, "--task", "mmlu",
            "--task", "review")
    assert p.returncode == 0, p.stderr
    assert sorted(x.name for x in out.iterdir()) == \
        ["mmlu.jsonl", "review.jsonl"]
    assert by_sys(server, MATH_SYS) == []
    s = json.loads(p.stdout.strip())
    assert set(s["tasks"]) == {"mmlu", "review"}
    assert s["total"] == 4
    assert s["total_api_calls"] == 6


def test_task_selection_with_input_dir_missing_unselected(server, tmp_path):
    server.responder = responder
    cfg = write_cfg(tmp_path, multi_config(server.url))
    data = tmp_path / "data"
    write_rows(data / "mmlu.jsonl", MC_ROWS)  # no gsm8k / review files
    out = tmp_path / "results"
    out.mkdir()
    p = cli("--config", cfg, "--input-dir", data, "--output", out,
            "--task", "mmlu")
    assert p.returncode == 0, p.stderr
    assert [x.name for x in out.iterdir()] == ["mmlu.jsonl"]
    assert list(json.loads(p.stdout.strip())["tasks"]) == ["mmlu"]


def test_unselected_task_invalid_config_ignored(server, tmp_path):
    server.responder = responder
    cfg = multi_config(server.url)
    cfg["tasks"]["broken"] = {"prompt": {"user": "{x}"},
                              "generation": {"scheme": "nonsense"}}
    cp = write_cfg(tmp_path, cfg)
    q = write_rows(tmp_path / "qa.jsonl", MC_ROWS)
    out = tmp_path / "results"
    out.mkdir()
    p = cli("--config", cp, "--input", f"mmlu={q}", "--output", out,
            "--task", "mmlu")
    assert p.returncode == 0, p.stderr
    assert [x.name for x in out.iterdir()] == ["mmlu.jsonl"]


def test_eval_model_flag_multi(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"review={rv}", "--output", out,
            "--task", "review", "--eval-model", "judge-cli")
    assert p.returncode == 0, p.stderr
    assert {b["model"] for b in by_sys(server, JUDGE_SYS)} == {"judge-cli"}
    assert {b["model"] for b in by_sys(server, WRITE_SYS)} == {"base-model"}
    rr = read_jsonl(out / "review.jsonl")
    assert rr[0]["meta"]["judge_meta"]["model"] == "judge-cli"


# ------------------------------------------------------------------ errors

def test_missing_input_for_task_is_error(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--output", out)
    assert p.returncode == 1
    assert p.stderr.strip()
    assert server.requests == []


def test_missing_input_for_selected_task_is_error(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--output", out,
            "--task", "mmlu")
    assert p.returncode == 1
    assert p.stderr.strip()
    assert server.requests == []


def test_input_dir_missing_file_is_error(server, tmp_path):
    server.responder = responder
    cfg = write_cfg(tmp_path, multi_config(server.url))
    data = tmp_path / "data"
    write_rows(data / "gsm8k.jsonl", MATH_ROWS)
    out = tmp_path / "results"
    out.mkdir()
    p = cli("--config", cfg, "--input-dir", data, "--output", out)
    assert p.returncode == 1
    assert p.stderr.strip()
    assert server.requests == []


def test_input_and_input_dir_combined_is_error(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    data = tmp_path / "data"
    write_rows(data / "gsm8k.jsonl", MATH_ROWS)
    write_rows(data / "mmlu.jsonl", MC_ROWS)
    write_rows(data / "review.jsonl", REVIEW_ROWS)
    p = cli("--config", cfg, "--input-dir", data, "--input", f"gsm8k={m}",
            "--output", out)
    assert p.returncode == 1
    assert p.stderr.strip()
    assert server.requests == []


def test_unknown_selected_task_is_error(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--output", out,
            "--task", "nope")
    assert p.returncode == 1
    assert p.stderr.strip()
    assert server.requests == []


def test_required_field_missing_from_defaults_and_task(server, tmp_path):
    server.responder = responder
    cfg = multi_config(server.url)
    del cfg["defaults"]["model"]
    cp = write_cfg(tmp_path, cfg)
    q = write_rows(tmp_path / "qa.jsonl", MC_ROWS)
    m = write_rows(tmp_path / "math.jsonl", MATH_ROWS)
    out = tmp_path / "results"
    out.mkdir()
    # mmlu defines its own model, gsm8k has none anywhere
    p = cli("--config", cp, "--input", f"gsm8k={m}", "--output", out,
            "--task", "gsm8k")
    assert p.returncode == 1
    assert p.stderr.strip()
    assert server.requests == []
    p2 = cli("--config", cp, "--input", f"mmlu={q}", "--output", out,
             "--task", "mmlu")
    assert p2.returncode == 0, p2.stderr
    assert {b["model"] for b in server.requests} == {"mc-model"}


def test_output_must_be_directory(server, tmp_path):
    cfg, m, q, rv, out = setup_all(tmp_path, server)
    f = tmp_path / "file.jsonl"
    f.write_text("")
    p = cli("--config", cfg, "--input", f"gsm8k={m}", "--output", f,
            "--task", "gsm8k")
    assert p.returncode == 1
    assert p.stderr.strip()


# --------------------------------------------------- single-task compat

def test_single_task_config_still_writes_single_file(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 5")
    cfg = {"task": {"name": "solo", "api_url": server.url, "model": "m",
                    "rpm": 600,
                    "prompt": {"system": MATH_SYS, "user": "{question}"},
                    "generation": {"scheme": "greedy"},
                    "evaluation": {"type": "exact_match",
                                   "answer_field": "answer",
                                   "extract": "last_number"},
                    "output_field": "solution"}}
    cp = write_cfg(tmp_path, cfg, "single.yaml")
    inp = write_rows(tmp_path / "in.jsonl", [{"question": "q", "answer": "5"}])
    out = tmp_path / "single_out.jsonl"
    p = cli("--config", cp, "--input", inp, "--output", out)
    assert p.returncode == 0, p.stderr
    assert out.is_file()
    assert read_jsonl(out)[0]["result"]["passed"] is True
    s = json.loads(p.stdout.strip())
    assert list(s["tasks"]) == ["solo"]
    assert s["tasks"]["solo"]["total_api_calls"] == 1
