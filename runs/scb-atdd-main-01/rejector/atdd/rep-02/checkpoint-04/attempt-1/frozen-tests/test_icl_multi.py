"""Part 3: in-context learning setups and multiple solutions per input."""

import json
import subprocess
import sys
from collections import Counter

from conftest import ROOT, SUBPROCESS_TIMEOUT, Reply, clean_env

SYS = "Solve the math problem step by step. Final answer after ####."
EVAL = {"type": "exact_match", "answer_field": "answer",
        "extract": "last_number"}

EX_A = [{"input": {"question": "What is 2+2?"},
         "output": "A-think 2 + 2 = 4\n#### 4"},
        {"input": {"question": "3 cats plus 2?"},
         "output": "A-think 3 + 2 = 5\n#### 5"}]
EX_B = [{"input": {"question": "What is 2+2?"}, "output": "B-direct #### 4"},
        {"input": {"question": "3 cats plus 2?"}, "output": "B-direct #### 5"}]
EX_C = [{"input": {"question": "What is 1+1?"}, "output": "C-short #### 2"}]

SETUPS = {"A": EX_A, "B": EX_B, "C": EX_C}
MARKERS = {"A-think": "A", "B-direct": "B", "C-short": "C"}


def last_user(body):
    users = [m for m in body.get("messages", []) if m.get("role") == "user"]
    return users[-1]["content"] if users else None


def setup_of(body):
    """Identify which ICL setup a request used from its assistant turns."""
    for m in body.get("messages", []):
        if m.get("role") == "assistant":
            for mark, name in MARKERS.items():
                if m.get("content", "").startswith(mark):
                    return name
    return None


def task_cfg(url, scheme="rejection", icl=None, evaluation="default",
             num_solutions=None, **gen):
    generation = {"scheme": scheme, "max_tokens": 64,
                  "temperature": 0.0 if scheme == "greedy" else 0.7}
    generation.update(gen)
    task = {"prompt": {"system": SYS, "user": "Q: {question}"},
            "generation": generation, "output_field": "solution"}
    if evaluation == "default":
        evaluation = EVAL
    if evaluation is not None:
        task["evaluation"] = evaluation
    if icl is not None:
        task["icl"] = icl
    if num_solutions is not None:
        task["num_solutions"] = num_solutions
    return {"defaults": {"api_url": url, "model": "test-model", "rpm": 600},
            "tasks": {"gsm8k": task}}


def icl(names=("A", "B"), **kw):
    d = {"setups": [{"name": n, "examples": SETUPS[n]} for n in names]}
    d.update(kw)
    return d


def run(tmp, cfg, rows, extra=(), cfg_path=None):
    if cfg_path is None:
        cfg_path = tmp / "cfg.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, indent=2))
    inp = tmp / "in.jsonl"
    inp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp / "results"
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, str(ROOT / "rejector.py"), "run",
           "--config", str(cfg_path), "--input", f"gsm8k={inp}",
           "--output", str(out), *map(str, extra)]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=SUBPROCESS_TIMEOUT, env=clean_env(),
                       stdin=subprocess.DEVNULL)
    rows_out = None
    f = out / "gsm8k.jsonl"
    if p.returncode == 0 and f.exists():
        rows_out = [json.loads(l) for l in f.read_text().splitlines()
                    if l.strip()]
    return p, rows_out


def summary(p):
    return json.loads(p.stdout.strip())


ROW = {"question": "What is 15 + 27?", "answer": "42"}


# ------------------------------------------------------------ prompt layout

def test_icl_messages_layout_and_single_solution_list_format(server, tmp_path):
    server.responder = lambda b, i: Reply("15 + 27 = 42\n#### 42",
                                          prompt_tokens=80,
                                          completion_tokens=15)
    cfg = task_cfg(server.url, scheme="greedy", icl=icl(("A",)))
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 1
    msgs = server.requests[0]["messages"]
    assert msgs == [
        {"role": "system", "content": SYS},
        {"role": "user", "content": "Q: What is 2+2?"},
        {"role": "assistant", "content": EX_A[0]["output"]},
        {"role": "user", "content": "Q: 3 cats plus 2?"},
        {"role": "assistant", "content": EX_A[1]["output"]},
        {"role": "user", "content": "Q: What is 15 + 27?"},
    ]
    assert server.requests[0]["temperature"] == 0.0
    row = rows[0]
    assert row["input"] == ROW
    assert row["output"] == [{"solution": "15 + 27 = 42\n#### 42",
                              "icl_setup": "A"}]
    assert row["result"]["passed"] == 1
    assert row["result"]["failed"] == 0
    assert row["result"]["attempts"] == 1
    assert isinstance(row["meta"], list) and len(row["meta"]) == 1
    m = row["meta"][0]
    assert m["model"] == "test-model"
    assert m["prompt_tokens"] == 80
    assert m["completion_tokens"] == 15
    assert m["total_tokens"] == 95
    assert m["finish_reason"] == "stop"
    assert m["latency_ms"] >= 0
    assert m["icl_setup"] == "A"
    assert m["evaluation_passed"] is True


def test_icl_k_uses_first_k_examples(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="greedy", icl=icl(("A",), k=1))
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    msgs = server.requests[0]["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[1]["content"] == "Q: What is 2+2?"
    assert msgs[2]["content"] == EX_A[0]["output"]


def test_cli_icl_k_overrides_config(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="greedy", icl=icl(("A",), k=2))
    p, rows = run(tmp_path, cfg, [ROW], extra=["--icl-k", "1"])
    assert p.returncode == 0, p.stderr
    msgs = server.requests[0]["messages"]
    assert len(msgs) == 4
    assert msgs[2]["content"] == EX_A[0]["output"]


def test_icl_file_setup_relative_to_config_dir(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg_dir = tmp_path / "conf"
    (cfg_dir / "icl").mkdir(parents=True)
    (cfg_dir / "icl" / "det.jsonl").write_text(
        json.dumps({"input": {"question": "What is 10 / 2?"},
                    "output": "10 divided by 2 is 5.\n#### 5"}) + "\n\n"
        + json.dumps({"input": {"question": "What is 3 * 3?"},
                      "output": "3 times 3 is 9.\n#### 9"}) + "\n")
    cfg = task_cfg(server.url, scheme="greedy",
                   icl={"setups": [{"name": "detailed",
                                    "file": "icl/det.jsonl"}],
                        "strategy": "fixed"})
    p, rows = run(tmp_path, cfg, [ROW], cfg_path=cfg_dir / "cfg.yaml")
    assert p.returncode == 0, p.stderr
    msgs = server.requests[0]["messages"]
    assert msgs[1:] == [
        {"role": "user", "content": "Q: What is 10 / 2?"},
        {"role": "assistant", "content": "10 divided by 2 is 5.\n#### 5"},
        {"role": "user", "content": "Q: What is 3 * 3?"},
        {"role": "assistant", "content": "3 times 3 is 9.\n#### 9"},
        {"role": "user", "content": "Q: What is 15 + 27?"},
    ]
    assert rows[0]["output"] == [{"solution": "#### 42",
                                  "icl_setup": "detailed"}]


def _bad_file_run(server, tmp_path, content):
    server.responder = lambda b, i: Reply("#### 42")
    (tmp_path / "bad.jsonl").write_text(content)
    cfg = task_cfg(server.url, scheme="greedy",
                   icl={"setups": [{"name": "bad", "file": "bad.jsonl"}]})
    p, _ = run(tmp_path, cfg, [ROW])
    return p


def test_icl_file_malformed_json_exits_1(server, tmp_path):
    p = _bad_file_run(server, tmp_path,
                      json.dumps({"input": {"question": "x"},
                                  "output": "y"}) + "\n{not json\n")
    assert p.returncode == 1
    assert server.requests == []


def test_icl_file_missing_output_key_exits_1(server, tmp_path):
    p = _bad_file_run(server, tmp_path,
                      json.dumps({"input": {"question": "x"}}) + "\n")
    assert p.returncode == 1
    assert server.requests == []


def test_icl_file_missing_input_key_exits_1(server, tmp_path):
    p = _bad_file_run(server, tmp_path, json.dumps({"output": "y"}) + "\n")
    assert p.returncode == 1
    assert server.requests == []


def test_icl_setup_with_both_examples_and_file_exits_1(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    (tmp_path / "ok.jsonl").write_text(
        json.dumps({"input": {"question": "x"}, "output": "y"}) + "\n")
    cfg = task_cfg(server.url, scheme="greedy",
                   icl={"setups": [{"name": "both", "file": "ok.jsonl",
                                    "examples": EX_A}]})
    p, _ = run(tmp_path, cfg, [ROW])
    assert p.returncode == 1
    assert server.requests == []


# ------------------------------------------------------------- strategies

def test_round_robin_cycles_across_attempts(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 0")
    cfg = task_cfg(server.url, icl=icl(("A", "B", "C"),
                                       strategy="round_robin"),
                   num_solutions=5, max_attempts=5)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    row = rows[0]
    assert [m["icl_setup"] for m in row["meta"]] == ["A", "B", "C", "A", "B"]
    assert all(m["evaluation_passed"] is False for m in row["meta"])
    assert Counter(setup_of(b) for b in server.requests) == \
        {"A": 2, "B": 2, "C": 1}
    assert row["output"] == []
    assert row["result"] == {**row["result"], "passed": 0, "failed": 5,
                             "attempts": 5}


def test_fixed_strategy_always_first_setup(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="sample",
                   icl=icl(("A", "B", "C"), strategy="fixed"),
                   num_solutions=3)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert [setup_of(b) for b in server.requests] == ["A", "A", "A"]
    assert [o["icl_setup"] for o in rows[0]["output"]] == ["A", "A", "A"]


def test_cli_icl_strategy_overrides_config(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="sample",
                   icl=icl(("A", "B"), strategy="fixed"), num_solutions=4)
    p, rows = run(tmp_path, cfg, [ROW],
                  extra=["--icl-strategy", "round_robin"])
    assert p.returncode == 0, p.stderr
    assert [m["icl_setup"] for m in rows[0]["meta"]] == ["A", "B", "A", "B"]
    assert Counter(setup_of(b) for b in server.requests) == {"A": 2, "B": 2}


def test_random_strategy_uses_declared_setups(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="sample",
                   icl=icl(("A", "B"), strategy="random"), num_solutions=6)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    row = rows[0]
    assert len(server.requests) == 6
    assert len(row["output"]) == 6
    assert len(row["meta"]) == 6
    for o, m in zip(row["output"], row["meta"]):
        assert o["icl_setup"] in ("A", "B")
        assert m["icl_setup"] in ("A", "B")
    assert sorted(setup_of(b) for b in server.requests) == \
        sorted(m["icl_setup"] for m in row["meta"])


# ------------------------------------------------------------- greedy + ICL

def test_greedy_icl_capped_by_number_of_setups(server, tmp_path):
    server.responder = lambda b, i: Reply(f"{setup_of(b)} says #### 42")
    cfg = task_cfg(server.url, scheme="greedy",
                   icl=icl(("A", "B"), strategy="random"), num_solutions=5)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 2
    assert all(b["temperature"] == 0 for b in server.requests)
    assert sorted(setup_of(b) for b in server.requests) == ["A", "B"]
    row = rows[0]
    assert row["output"] == [{"solution": "A says #### 42", "icl_setup": "A"},
                             {"solution": "B says #### 42", "icl_setup": "B"}]
    assert row["result"]["passed"] == 2
    assert row["result"]["failed"] == 0
    assert row["result"]["attempts"] == 2
    assert [m["icl_setup"] for m in row["meta"]] == ["A", "B"]
    s = summary(p)["tasks"]["gsm8k"]
    assert s["total_solutions"] == 2
    assert s["total_api_calls"] == 2


def test_greedy_icl_stops_when_enough_solutions(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="greedy", icl=icl(("A", "B", "C")),
                   num_solutions=2)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 2
    assert [o["icl_setup"] for o in rows[0]["output"]] == ["A", "B"]


# ------------------------------------------------------------- sample

def test_sample_without_icl_multiple_solutions_not_gated(server, tmp_path):
    server.responder = lambda b, i: Reply(f"#### {42 if i == 0 else i}")
    cfg = task_cfg(server.url, scheme="sample", num_solutions=3)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    assert all(b["temperature"] == 0.7 for b in server.requests)
    assert all(len(b["messages"]) == 2 for b in server.requests)
    row = rows[0]
    assert len(row["output"]) == 3
    assert sorted(o["solution"] for o in row["output"]) == \
        ["#### 1", "#### 2", "#### 42"]
    assert all(o["icl_setup"] is None for o in row["output"])
    assert row["result"]["passed"] == 1
    assert row["result"]["failed"] == 2
    assert row["result"]["attempts"] == 3
    assert len(row["meta"]) == 3
    assert sorted(m["evaluation_passed"] for m in row["meta"]) == \
        [False, False, True]
    assert all(m["icl_setup"] is None for m in row["meta"])


def test_sample_without_evaluation_list_format(server, tmp_path):
    server.responder = lambda b, i: Reply(f"text {i}")
    cfg = task_cfg(server.url, scheme="sample", evaluation=None,
                   num_solutions=2)
    p, rows = run(tmp_path, cfg, [{"question": "hello"}])
    assert p.returncode == 0, p.stderr
    row = rows[0]
    assert sorted(o["solution"] for o in row["output"]) == ["text 0",
                                                           "text 1"]
    assert all(m["evaluation_passed"] is None for m in row["meta"])
    assert row["result"]["passed"] == 2
    assert row["result"]["failed"] == 0
    assert row["result"]["attempts"] == 2


def test_sample_with_icl_round_robin(server, tmp_path):
    server.responder = lambda b, i: Reply(f"{setup_of(b)} #### 42")
    cfg = task_cfg(server.url, scheme="sample",
                   icl=icl(("A", "B"), strategy="round_robin"),
                   num_solutions=3)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    row = rows[0]
    assert [o["icl_setup"] for o in row["output"]] == ["A", "B", "A"]
    for o in row["output"]:
        assert o["solution"] == f"{o['icl_setup']} #### 42"
    assert row["result"]["passed"] == 3
    assert row["result"]["attempts"] == 3


# ------------------------------------------------------------- rejection

def test_rejection_partial_result_without_icl(server, tmp_path):
    passing = {3, 7}
    server.responder = lambda b, i: Reply("#### 42" if i in passing
                                          else f"#### {i}")
    cfg = task_cfg(server.url, num_solutions=5, max_attempts=10)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 10
    msgs = [b["messages"] for b in server.requests]
    assert all(m == msgs[0] for m in msgs)
    row = rows[0]
    assert row["output"] == [{"solution": "#### 42", "icl_setup": None},
                             {"solution": "#### 42", "icl_setup": None}]
    assert row["result"]["passed"] == 2
    assert row["result"]["failed"] == 8
    assert row["result"]["attempts"] == 10
    assert len(row["meta"]) == 10
    assert sum(1 for m in row["meta"] if m["evaluation_passed"] is True) == 2
    assert sum(1 for m in row["meta"] if m["evaluation_passed"] is False) == 8
    s = summary(p)
    t = s["tasks"]["gsm8k"]
    assert t["total"] == 1
    assert t["total_solutions"] == 2
    assert t["avg_solutions_per_input"] == 2
    assert t["total_api_calls"] == 10


def test_rejection_stops_once_enough_pass(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, icl=icl(("A", "B")), num_solutions=3,
                   max_attempts=10)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    row = rows[0]
    assert [o["icl_setup"] for o in row["output"]] == ["A", "B", "A"]
    assert row["result"]["passed"] == 3
    assert row["result"]["failed"] == 0
    assert row["result"]["attempts"] == 3


def test_rejection_max_attempts_defaults_to_3x_num_solutions(server,
                                                             tmp_path):
    server.responder = lambda b, i: Reply("#### 0")
    cfg = task_cfg(server.url, num_solutions=2, n=1)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 6
    row = rows[0]
    assert row["output"] == []
    assert row["result"]["passed"] == 0
    assert row["result"]["failed"] == 6
    assert row["result"]["attempts"] == 6


def test_rejection_icl_single_solution_default_max_attempts(server, tmp_path):
    # ICL configured, num_solutions defaults to 1 -> max_attempts = 3
    server.responder = lambda b, i: Reply("#### 0")
    cfg = task_cfg(server.url, icl=icl(("A", "B")), n=10)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    row = rows[0]
    assert row["output"] == []
    assert row["result"]["attempts"] == 3
    assert [m["icl_setup"] for m in row["meta"]] == ["A", "B", "A"]


def test_rejection_with_icl_collects_passing_with_setups(server, tmp_path):
    # only setup B produces the correct answer
    server.responder = lambda b, i: Reply(
        "#### 42" if setup_of(b) == "B" else "#### 1")
    cfg = task_cfg(server.url, icl=icl(("A", "B"), strategy="round_robin"),
                   num_solutions=2, max_attempts=10)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    row = rows[0]
    assert row["output"] == [{"solution": "#### 42", "icl_setup": "B"},
                             {"solution": "#### 42", "icl_setup": "B"}]
    assert row["result"]["passed"] == 2
    assert row["result"]["failed"] == 2
    assert row["result"]["attempts"] == 4
    assert [(m["icl_setup"], m["evaluation_passed"]) for m in row["meta"]] \
        == [("A", False), ("B", True), ("A", False), ("B", True)]


# ------------------------------------------------------------- config / CLI

def test_legacy_single_solution_ignores_max_attempts(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 0")
    cfg = task_cfg(server.url, n=4, max_attempts=2, num_solutions=1)
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 4
    row = rows[0]
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["attempts"] == 4


def test_num_solutions_from_defaults(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="sample")
    cfg["defaults"]["num_solutions"] = 2
    p, rows = run(tmp_path, cfg, [ROW])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 2
    assert len(rows[0]["output"]) == 2


def test_cli_num_solutions_overrides_config(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 42")
    cfg = task_cfg(server.url, scheme="sample", num_solutions=1)
    p, rows = run(tmp_path, cfg, [ROW], extra=["--num-solutions", "3"])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    row = rows[0]
    assert len(row["output"]) == 3
    assert row["result"]["passed"] == 3
    assert row["result"]["attempts"] == 3


def test_summary_solution_counts_multiple_rows(server, tmp_path):
    # q1 passes always, q2 never (rejection, num_solutions 2)
    server.responder = lambda b, i: Reply(
        "#### 1" if last_user(b) == "Q: q1" else "#### 0")
    rows = [{"question": "q1", "answer": "1"},
            {"question": "q2", "answer": "2"}]
    cfg = task_cfg(server.url, num_solutions=2, max_attempts=3)
    p, out = run(tmp_path, cfg, rows)
    assert p.returncode == 0, p.stderr
    assert [r["input"] for r in out] == rows
    assert [r["result"]["passed"] for r in out] == [2, 0]
    assert [r["result"]["attempts"] for r in out] == [2, 3]
    t = summary(p)["tasks"]["gsm8k"]
    assert t["total"] == 2
    assert t["total_solutions"] == 2
    assert t["avg_solutions_per_input"] == 1
    assert t["total_api_calls"] == 5
