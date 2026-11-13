"""Acceptance tests for Part 3: ICL setups, multiple solutions per input,
list-format outputs and new summary fields."""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import yaml

from conftest import REJECTOR, TIMEOUT, parse_summary, read_jsonl, write_jsonl

SYSTEM = "Solve the math problem. Final answer after ####."


def last_user(body):
    users = [m for m in body["messages"] if m["role"] == "user"]
    return users[-1]["content"] if users else ""


def setup_tag(body):
    """Setups in these tests tag their example outputs as '[TAG] ...'."""
    for m in body["messages"]:
        if m["role"] == "assistant":
            return m["content"].split("]")[0].lstrip("[")
    return None


def examples(tag, count=2):
    return [
        {"input": {"question": "%s ex %d" % (tag, i)}, "output": "[%s] answer %d\n#### %d" % (tag, i, i)}
        for i in range(1, count + 1)
    ]


def task(scheme="greedy", icl=None, evaluation=True, **over):
    gen = {"scheme": scheme, "max_tokens": 64}
    if scheme != "greedy":
        gen["temperature"] = 0.7
    t = {
        "prompt": {"system": SYSTEM, "user": "Q: {question}"},
        "generation": gen,
        "output_field": "solution",
    }
    if evaluation:
        t["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}
    if icl is not None:
        t["icl"] = icl
    for k, v in over.items():
        if k in ("n", "max_attempts"):
            t["generation"][k] = v
        else:
            t[k] = v
    return t


def run_cfg(tmp_path, url, tasks, inputs, extra_args=(), defaults_over=None, cfg_dir=None):
    d = {"api_url": url, "model": "gpt-4", "rpm": 6000}
    d.update(defaults_over or {})
    config = {"defaults": d, "tasks": tasks}
    cdir = Path(cfg_dir) if cfg_dir else tmp_path
    cdir.mkdir(parents=True, exist_ok=True)
    cfg = cdir / "cfg.yaml"
    cfg.write_text(yaml.safe_dump(config, sort_keys=False))
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    args = []
    for name, rows in inputs.items():
        p = data / ("%s.jsonl" % name)
        write_jsonl(p, rows)
        args += ["--input", "%s=%s" % (name, p)]
    out = tmp_path / "results"
    cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg), *args,
           "--output", str(out), *extra_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))
    return proc, out


def tag_responder(passing_tags):
    def responder(body, srv):
        tag = setup_tag(body)
        ans = "42" if tag in passing_tags else "0"
        return 200, "[%s] reply\n#### %s" % (tag, ans), {"prompt_tokens": 20, "completion_tokens": 4}
    return responder


ROW = {"question": "What is 15 + 27?", "answer": "42"}


# ---------------------------------------------------------------- prompt construction


def test_icl_messages_inserted_between_system_and_user(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A", "examples": examples("A", 2)}], "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 1
    body = srv.requests[0]
    assert body["temperature"] == 0
    assert body["messages"] == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "Q: A ex 1"},
        {"role": "assistant", "content": "[A] answer 1\n#### 1"},
        {"role": "user", "content": "Q: A ex 2"},
        {"role": "assistant", "content": "[A] answer 2\n#### 2"},
        {"role": "user", "content": "Q: What is 15 + 27?"},
    ]


def test_icl_k_uses_first_k_examples(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A", "examples": examples("A", 3)}], "k": 2, "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    msgs = srv.requests[0]["messages"]
    assert [m["content"] for m in msgs[1:-1]] == [
        "Q: A ex 1", "[A] answer 1\n#### 1", "Q: A ex 2", "[A] answer 2\n#### 2"]


def test_icl_k_defaults_to_all_examples(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A", "examples": examples("A", 3)}], "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    msgs = srv.requests[0]["messages"]
    assert len(msgs) == 1 + 6 + 1
    assert [m["role"] for m in msgs] == ["system"] + ["user", "assistant"] * 3 + ["user"]


def test_cli_icl_k_overrides_config(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A", "examples": examples("A", 3)}], "k": 3, "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]},
                      extra_args=["--icl-k", "1"])
    assert proc.returncode == 0, proc.stderr
    msgs = srv.requests[0]["messages"]
    assert [m["content"] for m in msgs[1:-1]] == ["Q: A ex 1", "[A] answer 1\n#### 1"]


def test_icl_file_setup_relative_to_config_dir(tmp_path, make_server):
    srv = make_server(tag_responder({"F"}))
    cfg_dir = tmp_path / "conf"
    (cfg_dir / "icl").mkdir(parents=True)
    (cfg_dir / "icl" / "f.jsonl").write_text(
        json.dumps({"input": {"question": "What is 10 / 2?"}, "output": "[F] 10/2=5\n#### 5"}) + "\n"
        + "\n"
        + json.dumps({"input": {"question": "What is 3 * 3?"}, "output": "[F] 9\n#### 9"}) + "\n"
    )
    icl = {"setups": [{"name": "detailed", "file": "icl/f.jsonl"}], "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]}, cfg_dir=cfg_dir)
    assert proc.returncode == 0, proc.stderr
    msgs = srv.requests[0]["messages"]
    assert [m["content"] for m in msgs[1:-1]] == [
        "Q: What is 10 / 2?", "[F] 10/2=5\n#### 5", "Q: What is 3 * 3?", "[F] 9\n#### 9"]
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == [{"solution": "[F] reply\n#### 42", "icl_setup": "detailed"}]


def _bad_file_run(tmp_path, make_server, content):
    srv = make_server(tag_responder({"A"}))
    (tmp_path / "bad.jsonl").write_text(content)
    icl = {"setups": [{"name": "A", "examples": examples("A")}, {"name": "B", "file": "bad.jsonl"}],
           "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 1
    assert proc.stderr.strip()
    assert srv.requests == []


def test_icl_file_malformed_json_line(tmp_path, make_server):
    _bad_file_run(tmp_path, make_server,
                  json.dumps({"input": {"question": "x"}, "output": "y"}) + "\n{not json\n")


def test_icl_file_missing_output_key(tmp_path, make_server):
    _bad_file_run(tmp_path, make_server, json.dumps({"input": {"question": "x"}}) + "\n")


def test_icl_file_missing_input_key(tmp_path, make_server):
    _bad_file_run(tmp_path, make_server, json.dumps({"output": "y"}) + "\n")


def test_icl_file_missing_file(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "B", "file": "nope.jsonl"}], "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 1
    assert srv.requests == []


def test_icl_setup_with_both_examples_and_file_rejected(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    (tmp_path / "ok.jsonl").write_text(json.dumps({"input": {"question": "x"}, "output": "y"}) + "\n")
    icl = {"setups": [{"name": "A", "examples": examples("A"), "file": "ok.jsonl"}], "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 1
    assert srv.requests == []


def test_icl_setup_with_neither_examples_nor_file_rejected(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A"}], "strategy": "fixed"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 1
    assert srv.requests == []


def test_invalid_icl_strategy_rejected(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A", "examples": examples("A")}], "strategy": "bogus"}
    proc, _ = run_cfg(tmp_path, srv.url, {"g": task(icl=icl)}, {"g": [ROW]})
    assert proc.returncode == 1
    assert srv.requests == []


# ---------------------------------------------------------------- single-solution ICL output


def test_single_solution_icl_uses_list_format(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": "A", "examples": examples("A")}, {"name": "B", "examples": examples("B")}],
           "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task(icl=icl, num_solutions=1)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["input"] == ROW
    assert r["output"] == [{"solution": "[A] reply\n#### 42", "icl_setup": "A"}]
    assert r["result"] == {"passed": 1, "failed": 0, "attempts": 1}
    assert isinstance(r["meta"], list) and len(r["meta"]) == 1
    m = r["meta"][0]
    assert m["model"] == "gpt-4"
    assert m["prompt_tokens"] == 20 and m["completion_tokens"] == 4 and m["total_tokens"] == 24
    assert m["finish_reason"] == "stop"
    assert isinstance(m["latency_ms"], (int, float))
    assert m["icl_setup"] == "A"
    assert m["evaluation_passed"] is True


# ---------------------------------------------------------------- strategies


def test_round_robin_sample_cycles_setups(tmp_path, make_server):
    srv = make_server(tag_responder({"A", "C"}))
    icl = {"setups": [{"name": n, "examples": examples(n)} for n in "ABC"], "strategy": "round_robin"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", icl=icl, num_solutions=5)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 5
    assert all(b["temperature"] == 0.7 for b in srv.requests)
    assert Counter(setup_tag(b) for b in srv.requests) == Counter({"A": 2, "B": 2, "C": 1})
    r = read_jsonl(out / "g.jsonl")[0]
    assert [o["icl_setup"] for o in r["output"]] == ["A", "B", "C", "A", "B"]
    assert [o["solution"] for o in r["output"]] == [
        "[A] reply\n#### 42", "[B] reply\n#### 0", "[C] reply\n#### 42",
        "[A] reply\n#### 42", "[B] reply\n#### 0"]
    # sample: evaluation does not gate inclusion
    assert r["result"] == {"passed": 3, "failed": 2, "attempts": 5}
    assert [m["icl_setup"] for m in r["meta"]] == ["A", "B", "C", "A", "B"]
    assert [m["evaluation_passed"] for m in r["meta"]] == [True, False, True, True, False]


def test_fixed_strategy_always_first_setup(tmp_path, make_server):
    srv = make_server(tag_responder({"A"}))
    icl = {"setups": [{"name": n, "examples": examples(n)} for n in "AB"], "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", icl=icl, num_solutions=3)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert [setup_tag(b) for b in srv.requests] == ["A", "A", "A"]
    r = read_jsonl(out / "g.jsonl")[0]
    assert [o["icl_setup"] for o in r["output"]] == ["A", "A", "A"]


def test_cli_icl_strategy_overrides_config(tmp_path, make_server):
    srv = make_server(tag_responder({"A", "B"}))
    icl = {"setups": [{"name": n, "examples": examples(n)} for n in "AB"], "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", icl=icl, num_solutions=4)}, {"g": [ROW]},
                        extra_args=["--icl-strategy", "round_robin"])
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "g.jsonl")[0]
    assert [o["icl_setup"] for o in r["output"]] == ["A", "B", "A", "B"]


def test_random_strategy_records_consistent_setups(tmp_path, make_server):
    srv = make_server(tag_responder({"A", "B", "C"}))
    icl = {"setups": [{"name": n, "examples": examples(n)} for n in "ABC"], "strategy": "random"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", icl=icl, num_solutions=6)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 6
    r = read_jsonl(out / "g.jsonl")[0]
    assert len(r["output"]) == 6
    for o in r["output"]:
        assert o["icl_setup"] in {"A", "B", "C"}
        assert o["solution"] == "[%s] reply\n#### 42" % o["icl_setup"]
    assert Counter(setup_tag(b) for b in srv.requests) == Counter(m["icl_setup"] for m in r["meta"])
    assert r["result"] == {"passed": 6, "failed": 0, "attempts": 6}


# ---------------------------------------------------------------- greedy with ICL


def test_greedy_icl_capped_at_number_of_setups(tmp_path, make_server):
    srv = make_server(tag_responder({"A", "B"}))
    icl = {"setups": [{"name": n, "examples": examples(n)} for n in "AB"], "strategy": "random"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("greedy", icl=icl, num_solutions=5)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    assert all(b["temperature"] == 0 for b in srv.requests)
    assert sorted(setup_tag(b) for b in srv.requests) == ["A", "B"]
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == [
        {"solution": "[A] reply\n#### 42", "icl_setup": "A"},
        {"solution": "[B] reply\n#### 42", "icl_setup": "B"},
    ]
    assert r["result"]["passed"] == 2
    assert r["result"]["attempts"] == 2
    assert [m["icl_setup"] for m in r["meta"]] == ["A", "B"]


def test_greedy_icl_stops_when_enough_solutions(tmp_path, make_server):
    srv = make_server(tag_responder({"A", "B", "C"}))
    icl = {"setups": [{"name": n, "examples": examples(n)} for n in "ABC"], "strategy": "fixed"}
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("greedy", icl=icl, num_solutions=2)}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert [setup_tag(b) for b in srv.requests] == ["A", "B"]
    r = read_jsonl(out / "g.jsonl")[0]
    assert [o["icl_setup"] for o in r["output"]] == ["A", "B"]
    assert r["result"] == {"passed": 2, "failed": 0, "attempts": 2}


# ---------------------------------------------------------------- rejection


def counter_responder(pass_at):
    """Per-question counter; attempt c passes iff c in pass_at[question] (or 'all')."""
    def responder(body, srv):
        q = last_user(body)
        c = srv.bump(q)
        spec = pass_at[q]
        ok = spec == "all" or c in spec
        return 200, "attempt %d\n#### %s" % (c, "42" if ok else "7"), None
    return responder


def test_rejection_partial_result(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: hard": {3, 7}}))
    t = task("rejection", num_solutions=5, n=5, max_attempts=10)
    proc, out = run_cfg(tmp_path, srv.url, {"g": t}, {"g": [{"question": "hard", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 10
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["result"] == {"passed": 2, "failed": 8, "attempts": 10}
    assert sorted(o["solution"] for o in r["output"]) == ["attempt 3\n#### 42", "attempt 7\n#### 42"]
    assert all(o["icl_setup"] is None for o in r["output"])
    assert len(r["meta"]) == 10
    assert Counter(m["evaluation_passed"] for m in r["meta"]) == Counter({True: 2, False: 8})
    assert all(m["icl_setup"] is None for m in r["meta"])
    # every attempt uses the same prompt
    assert len({json.dumps(b["messages"]) for b in srv.requests}) == 1


def test_rejection_stops_when_num_solutions_collected(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: easy": "all"}))
    t = task("rejection", num_solutions=3, max_attempts=10)
    proc, out = run_cfg(tmp_path, srv.url, {"g": t}, {"g": [{"question": "easy", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["result"] == {"passed": 3, "failed": 0, "attempts": 3}
    assert len(r["output"]) == 3 and len(r["meta"]) == 3


def test_rejection_max_attempts_defaults_to_three_times_num_solutions(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: never": set()}))
    t = task("rejection", num_solutions=2, n=1)
    proc, out = run_cfg(tmp_path, srv.url, {"g": t}, {"g": [{"question": "never", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 6
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == []
    assert r["result"] == {"passed": 0, "failed": 6, "attempts": 6}
    assert len(r["meta"]) == 6


def test_rejection_with_icl_round_robin(tmp_path, make_server):
    srv = make_server(tag_responder({"G"}))
    icl = {"setups": [{"name": "bad", "examples": examples("X")}, {"name": "good", "examples": examples("G")}],
           "strategy": "round_robin"}
    t = task("rejection", icl=icl, num_solutions=2, max_attempts=10)
    proc, out = run_cfg(tmp_path, srv.url, {"g": t}, {"g": [ROW]})
    assert proc.returncode == 0, proc.stderr
    assert [setup_tag(b) for b in srv.requests] == ["X", "G", "X", "G"]
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == [
        {"solution": "[G] reply\n#### 42", "icl_setup": "good"},
        {"solution": "[G] reply\n#### 42", "icl_setup": "good"},
    ]
    assert r["result"] == {"passed": 2, "failed": 2, "attempts": 4}
    assert [m["icl_setup"] for m in r["meta"]] == ["bad", "good", "bad", "good"]
    assert [m["evaluation_passed"] for m in r["meta"]] == [False, True, False, True]


def test_legacy_rejection_single_solution_ignores_max_attempts(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: never": set()}))
    t = task("rejection", num_solutions=1, n=4, max_attempts=2)
    proc, out = run_cfg(tmp_path, srv.url, {"g": t}, {"g": [{"question": "never", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 4
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] is None
    assert r["result"] == {"passed": False, "extracted_answer": None, "attempts": 4}
    assert isinstance(r["meta"], list) and len(r["meta"]) == 4


def test_legacy_greedy_single_solution_keeps_part1_format(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: easy": "all"}))
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("greedy", num_solutions=1)},
                        {"g": [{"question": "easy", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "g.jsonl")[0]
    assert r["output"] == {"solution": "attempt 1\n#### 42"}
    assert r["result"] == {"passed": True, "extracted_answer": "42", "attempts": 1}
    assert isinstance(r["meta"], dict)


# ---------------------------------------------------------------- sample without ICL / config sources


def test_sample_without_icl_multiple_solutions(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: s": {2}}))
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", num_solutions=3)},
                        {"g": [{"question": "s", "answer": "42"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    r = read_jsonl(out / "g.jsonl")[0]
    assert len(r["output"]) == 3
    assert sorted(o["solution"] for o in r["output"]) == [
        "attempt 1\n#### 7", "attempt 2\n#### 42", "attempt 3\n#### 7"]
    assert all(o["icl_setup"] is None for o in r["output"])
    assert r["result"] == {"passed": 1, "failed": 2, "attempts": 3}
    assert sorted(m["evaluation_passed"] for m in r["meta"]) == [False, False, True]


def test_sample_without_evaluation_list_format(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: s": "all"}))
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", evaluation=False, num_solutions=3)},
                        {"g": [{"question": "s"}]})
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out / "g.jsonl")[0]
    assert len(r["output"]) == 3
    assert r["result"] == {"passed": 3, "failed": 0, "attempts": 3}
    assert len(r["meta"]) == 3
    assert all(m["evaluation_passed"] is None for m in r["meta"])
    assert all(m["icl_setup"] is None for m in r["meta"])


def test_num_solutions_from_defaults(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: s": "all"}))
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample")},
                        {"g": [{"question": "s", "answer": "42"}]},
                        defaults_over={"num_solutions": 2})
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    r = read_jsonl(out / "g.jsonl")[0]
    assert len(r["output"]) == 2
    assert r["result"]["attempts"] == 2


def test_cli_num_solutions_overrides_config(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: s": "all"}))
    proc, out = run_cfg(tmp_path, srv.url, {"g": task("sample", num_solutions=2)},
                        {"g": [{"question": "s", "answer": "42"}]},
                        extra_args=["--num-solutions", "4"])
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 4
    r = read_jsonl(out / "g.jsonl")[0]
    assert len(r["output"]) == 4
    assert r["result"] == {"passed": 4, "failed": 0, "attempts": 4}


# ---------------------------------------------------------------- summary


def test_summary_solution_fields(tmp_path, make_server):
    srv = make_server(counter_responder({"Q: hard": {3, 7}, "Q: easy": "all"}))
    t = task("rejection", num_solutions=5, max_attempts=10)
    rows = [{"question": "hard", "answer": "42"}, {"question": "easy", "answer": "42"}]
    proc, out = run_cfg(tmp_path, srv.url, {"g": t}, {"g": rows})
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out / "g.jsonl")
    assert [r["input"] for r in res] == rows
    assert [r["result"]["passed"] for r in res] == [2, 5]
    assert [r["result"]["attempts"] for r in res] == [10, 5]
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 15
    g = s["tasks"]["g"]
    assert g["total"] == 2
    assert g["total_solutions"] == 7
    assert g["avg_solutions_per_input"] == 3.5
    assert g["total_api_calls"] == 15
