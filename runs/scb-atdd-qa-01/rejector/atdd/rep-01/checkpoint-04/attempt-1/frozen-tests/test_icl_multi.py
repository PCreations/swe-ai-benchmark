"""Acceptance tests for Part 3: ICL setups and multiple solutions per input."""

import json
import threading
from pathlib import Path

from test_multitask import cli, read_jsonl, write_jsonl
from conftest import Reply

SYS = "SYS"

SETUPS = {
    "A": [({"question": "exA1"}, "outA1"), ({"question": "exA2"}, "outA2")],
    "B": [({"question": "exB1"}, "outB1"), ({"question": "exB2"}, "outB2")],
    "C": [({"question": "exC1"}, "outC1"), ({"question": "exC2"}, "outC2")],
}


def icl_block(names, k=None, strategy=None, file_setups=None):
    lines = ["    icl:", "      setups:"]
    for n in names:
        lines.append(f'        - name: "{n}"')
        if file_setups and n in file_setups:
            lines.append(f'          file: "{file_setups[n]}"')
            continue
        lines.append("          examples:")
        for inp, out in SETUPS[n]:
            lines.append(f"            - input: {json.dumps(inp)}")
            lines.append(f"              output: {json.dumps(out)}")
    if k is not None:
        lines.append(f"      k: {k}")
    if strategy is not None:
        lines.append(f'      strategy: "{strategy}"')
    return "\n".join(lines) + "\n"


def config(url, *, scheme="greedy", temperature=None, n=None, max_attempts=None,
           evaluation=True, num_solutions=None, defaults_num_solutions=None,
           icl="", user="Q: {question}"):
    gen = [f'      scheme: "{scheme}"']
    if temperature is not None:
        gen.append(f"      temperature: {temperature}")
    if n is not None:
        gen.append(f"      n: {n}")
    if max_attempts is not None:
        gen.append(f"      max_attempts: {max_attempts}")
    text = f"""defaults:
  api_url: "{url}"
  model: "m"
  rpm: 6000
"""
    if defaults_num_solutions is not None:
        text += f"  num_solutions: {defaults_num_solutions}\n"
    text += f"""tasks:
  t:
    prompt:
      system: "{SYS}"
      user: {json.dumps(user)}
    generation:
""" + "\n".join(gen) + "\n"
    if evaluation:
        text += """    evaluation:
      type: "exact_match"
      answer_field: "answer"
      extract: "last_number"
"""
    if num_solutions is not None:
        text += f"    num_solutions: {num_solutions}\n"
    text += icl
    text += '    output_field: "solution"\n'
    return text


def setup_of(body):
    """Return which ICL setup a request used (by first example output), or None."""
    msgs = body["messages"]
    for m in msgs:
        if m["role"] == "assistant":
            return m["content"][3]  # "outA1" -> "A"
    return None


class Bot:
    """Deterministic handler: fn(question, setup, per_row_index) -> str."""

    def __init__(self, fn):
        self.fn = fn
        self.lock = threading.Lock()
        self.counts = {}
        self.log = {}

    def __call__(self, body, _idx):
        q = body["messages"][-1]["content"]
        s = setup_of(body)
        with self.lock:
            i = self.counts.get(q, 0)
            self.counts[q] = i + 1
            self.log.setdefault(q, []).append(s)
        return Reply(self.fn(q, s, i))


def go(server, tmp_path, cfg_text, rows, fn, extra=(), cfg_dir=None):
    bot = Bot(fn)
    server.handler = bot
    d = cfg_dir or tmp_path
    d.mkdir(parents=True, exist_ok=True)
    cfg = d / "c.yaml"
    cfg.write_text(cfg_text)
    write_jsonl(tmp_path / "t.jsonl", rows)
    out = tmp_path / "out"
    p = cli(["--config", cfg, "--input", f"t={tmp_path / 't.jsonl'}",
             "--output", out, *extra])
    return p, out, bot


def rows_of(out):
    return read_jsonl(out / "t.jsonl")


ROW = {"question": "q1", "answer": "5"}


# ------------------------------------------------------------- ICL prompts

def test_icl_single_solution_messages_and_list_output(server, tmp_path):
    cfg = config(server.url, icl=icl_block(["A", "B"], strategy="fixed"))
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5")
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 1
    body = server.requests[0]["body"]
    assert body["temperature"] == 0.0
    assert body["messages"] == [
        {"role": "system", "content": SYS},
        {"role": "user", "content": "Q: exA1"},
        {"role": "assistant", "content": "outA1"},
        {"role": "user", "content": "Q: exA2"},
        {"role": "assistant", "content": "outA2"},
        {"role": "user", "content": "Q: q1"},
    ]
    r = rows_of(out)[0]
    assert r["input"] == ROW
    assert r["output"] == [{"solution": "#### 5", "icl_setup": "A"}]
    assert r["result"]["passed"] == 1
    assert r["result"]["failed"] == 0
    assert r["result"]["attempts"] == 1
    assert isinstance(r["meta"], list) and len(r["meta"]) == 1
    m = r["meta"][0]
    assert m["icl_setup"] == "A"
    assert m["evaluation_passed"] is True
    assert m["model"] == "m"
    assert m["prompt_tokens"] == 10 and m["completion_tokens"] == 5
    assert m["total_tokens"] == 15
    assert m["finish_reason"] == "stop"
    assert "latency_ms" in m


def test_icl_k_uses_first_k_examples(server, tmp_path):
    cfg = config(server.url, icl=icl_block(["A"], k=1, strategy="fixed"))
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5")
    assert p.returncode == 0, p.stderr
    assert server.requests[0]["body"]["messages"] == [
        {"role": "system", "content": SYS},
        {"role": "user", "content": "Q: exA1"},
        {"role": "assistant", "content": "outA1"},
        {"role": "user", "content": "Q: q1"},
    ]


def test_icl_k_cli_override(server, tmp_path):
    cfg = config(server.url, icl=icl_block(["A"], k=2, strategy="fixed"))
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5",
                   extra=["--icl-k", "1"])
    assert p.returncode == 0, p.stderr
    msgs = server.requests[0]["body"]["messages"]
    assert len(msgs) == 4
    assert msgs[1] == {"role": "user", "content": "Q: exA1"}


def test_icl_file_setup_relative_to_config_dir(server, tmp_path):
    cdir = tmp_path / "conf"
    (cdir / "icl").mkdir(parents=True)
    (cdir / "icl" / "f.jsonl").write_text(
        json.dumps({"input": {"question": "exF1"}, "output": "outF1"}) + "\n\n"
        + json.dumps({"input": {"question": "exF2"}, "output": "outF2\n#### 2"}) + "\n")
    cfg = config(server.url, icl=icl_block(["F"], strategy="fixed",
                                           file_setups={"F": "icl/f.jsonl"}))
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5", cfg_dir=cdir)
    assert p.returncode == 0, p.stderr
    assert server.requests[0]["body"]["messages"] == [
        {"role": "system", "content": SYS},
        {"role": "user", "content": "Q: exF1"},
        {"role": "assistant", "content": "outF1"},
        {"role": "user", "content": "Q: exF2"},
        {"role": "assistant", "content": "outF2\n#### 2"},
        {"role": "user", "content": "Q: q1"},
    ]
    assert rows_of(out)[0]["output"] == [{"solution": "#### 5", "icl_setup": "F"}]


def _bad_file(server, tmp_path, content):
    (tmp_path / "icl").mkdir()
    (tmp_path / "icl" / "f.jsonl").write_text(content)
    cfg = config(server.url, icl=icl_block(["F"], strategy="fixed",
                                           file_setups={"F": "icl/f.jsonl"}))
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5")
    assert p.returncode == 1, (p.stdout, p.stderr)
    assert server.requests == []


def test_icl_file_malformed_json_is_error(server, tmp_path):
    _bad_file(server, tmp_path,
              json.dumps({"input": {"question": "x"}, "output": "y"}) + "\n{not json\n")


def test_icl_file_missing_output_key_is_error(server, tmp_path):
    _bad_file(server, tmp_path, json.dumps({"input": {"question": "x"}}) + "\n")


def test_icl_file_missing_input_key_is_error(server, tmp_path):
    _bad_file(server, tmp_path, json.dumps({"output": "y"}) + "\n")


# ------------------------------------------------------------- strategies

def test_round_robin_sample_cycles_setups(server, tmp_path):
    cfg = config(server.url, scheme="sample", temperature=0.7, evaluation=False,
                 num_solutions=5, icl=icl_block(["A", "B", "C"], strategy="round_robin"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: f"sol{i}")
    assert p.returncode == 0, p.stderr
    assert bot.log["Q: q1"] == ["A", "B", "C", "A", "B"]
    r = rows_of(out)[0]
    assert r["output"] == [{"solution": f"sol{i}", "icl_setup": s}
                           for i, s in enumerate(["A", "B", "C", "A", "B"])]
    assert r["result"]["passed"] == 5
    assert r["result"]["failed"] == 0
    assert r["result"]["attempts"] == 5
    assert [m["icl_setup"] for m in r["meta"]] == ["A", "B", "C", "A", "B"]
    assert [m["evaluation_passed"] for m in r["meta"]] == [None] * 5
    for b in (x["body"] for x in server.requests):
        assert b["temperature"] == 0.7


def test_icl_strategy_cli_override(server, tmp_path):
    cfg = config(server.url, scheme="sample", temperature=0.7, evaluation=False,
                 num_solutions=4, icl=icl_block(["A", "B"], strategy="fixed"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "x",
                     extra=["--icl-strategy", "round_robin"])
    assert p.returncode == 0, p.stderr
    assert bot.log["Q: q1"] == ["A", "B", "A", "B"]


def test_fixed_strategy_always_first_setup(server, tmp_path):
    cfg = config(server.url, scheme="sample", temperature=0.7, evaluation=False,
                 num_solutions=3, icl=icl_block(["B", "A"], strategy="fixed"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "x")
    assert p.returncode == 0, p.stderr
    assert bot.log["Q: q1"] == ["B", "B", "B"]
    assert [o["icl_setup"] for o in rows_of(out)[0]["output"]] == ["B", "B", "B"]


def test_random_strategy_records_used_setup(server, tmp_path):
    cfg = config(server.url, scheme="sample", temperature=0.7, evaluation=False,
                 num_solutions=6, icl=icl_block(["A", "B"], strategy="random"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: f"{s}-{i}")
    assert p.returncode == 0, p.stderr
    used = bot.log["Q: q1"]
    assert len(used) == 6 and set(used) <= {"A", "B"}
    r = rows_of(out)[0]
    assert len(r["output"]) == 6
    for o in r["output"]:
        assert o["solution"][0] == o["icl_setup"]
    assert sorted(m["icl_setup"] for m in r["meta"]) == sorted(used)


# ------------------------------------------------------------- greedy

def test_greedy_icl_capped_by_number_of_setups(server, tmp_path):
    cfg = config(server.url, num_solutions=5,
                 icl=icl_block(["A", "B"], strategy="round_robin"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: f"{s} #### 5")
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 2
    assert bot.log["Q: q1"] == ["A", "B"]
    for b in (x["body"] for x in server.requests):
        assert b["temperature"] == 0.0
    r = rows_of(out)[0]
    assert r["output"] == [{"solution": "A #### 5", "icl_setup": "A"},
                           {"solution": "B #### 5", "icl_setup": "B"}]
    assert r["result"]["attempts"] == 2
    assert r["result"]["passed"] == 2


def test_greedy_icl_walks_setups_even_with_random_strategy(server, tmp_path):
    cfg = config(server.url, num_solutions=3,
                 icl=icl_block(["C", "A", "B"], strategy="random"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5")
    assert p.returncode == 0, p.stderr
    assert bot.log["Q: q1"] == ["C", "A", "B"]


def test_greedy_icl_stops_at_num_solutions(server, tmp_path):
    cfg = config(server.url, num_solutions=2,
                 icl=icl_block(["A", "B", "C"], strategy="fixed"))
    p, out, bot = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5")
    assert p.returncode == 0, p.stderr
    assert bot.log["Q: q1"] == ["A", "B"]
    assert len(rows_of(out)[0]["output"]) == 2


# ------------------------------------------------------------- sample

def test_sample_without_icl_multiple_solutions(server, tmp_path):
    cfg = config(server.url, scheme="sample", temperature=0.9, num_solutions=3)
    p, out, bot = go(server, tmp_path, cfg, [ROW],
                     lambda q, s, i: ["#### 5", "#### 4", "#### 5"][i])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    for b in (x["body"] for x in server.requests):
        assert b["messages"] == [{"role": "system", "content": SYS},
                                 {"role": "user", "content": "Q: q1"}]
    r = rows_of(out)[0]
    # evaluation does not gate inclusion for sample
    assert r["output"] == [{"solution": "#### 5", "icl_setup": None},
                           {"solution": "#### 4", "icl_setup": None},
                           {"solution": "#### 5", "icl_setup": None}]
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 1
    assert r["result"]["attempts"] == 3
    assert [m["evaluation_passed"] for m in r["meta"]] == [True, False, True]
    assert [m["icl_setup"] for m in r["meta"]] == [None, None, None]


def test_num_solutions_from_defaults_and_cli_override(server, tmp_path):
    cfg = config(server.url, scheme="sample", temperature=0.9, evaluation=False,
                 defaults_num_solutions=2)
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "x")
    assert p.returncode == 0, p.stderr
    assert len(rows_of(out)[0]["output"]) == 2
    assert len(server.requests) == 2

    server.requests.clear()
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "x",
                   extra=["--num-solutions", "4"])
    assert p.returncode == 0, p.stderr
    assert len(rows_of(out)[0]["output"]) == 4
    assert len(server.requests) == 4


# ------------------------------------------------------------- rejection

def test_rejection_partial_result(server, tmp_path):
    cfg = config(server.url, scheme="rejection", temperature=0.7, n=5,
                 max_attempts=10, num_solutions=5)
    p, out, bot = go(server, tmp_path, cfg, [ROW],
                     lambda q, s, i: "#### 5" if i in (2, 6) else f"#### {i + 100}")
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 10
    r = rows_of(out)[0]
    assert r["output"] == [{"solution": "#### 5", "icl_setup": None}] * 2
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 8
    assert r["result"]["attempts"] == 10
    assert len(r["meta"]) == 10
    assert [m["evaluation_passed"] for m in r["meta"]] == \
        [i in (2, 6) for i in range(10)]
    assert all(m["icl_setup"] is None for m in r["meta"])


def test_rejection_stops_when_enough_solutions(server, tmp_path):
    cfg = config(server.url, scheme="rejection", temperature=0.7,
                 max_attempts=10, num_solutions=2)
    p, out, _ = go(server, tmp_path, cfg, [ROW],
                   lambda q, s, i: ["#### 1", "#### 5", "#### 5", "#### 5"][min(i, 3)])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    r = rows_of(out)[0]
    assert len(r["output"]) == 2
    assert r["result"] == {**r["result"], "passed": 2, "failed": 1, "attempts": 3}


def test_rejection_default_max_attempts_is_three_times_num_solutions(server, tmp_path):
    cfg = config(server.url, scheme="rejection", temperature=0.7, n=1, num_solutions=2)
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 0")
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 6
    r = rows_of(out)[0]
    assert r["output"] == []
    assert r["result"]["passed"] == 0
    assert r["result"]["failed"] == 6
    assert r["result"]["attempts"] == 6


def test_rejection_legacy_single_solution_ignores_max_attempts(server, tmp_path):
    cfg = config(server.url, scheme="rejection", temperature=0.7, n=3,
                 max_attempts=1, num_solutions=1)
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 0")
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    r = rows_of(out)[0]
    # Part 1 format: a rejection row with no passing attempt has null output
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["result"]["attempts"] == 3
    # Part 1 format: one meta entry per attempt, without the new list-format keys
    assert len(r["meta"]) == 3
    assert all("icl_setup" not in m and "evaluation_passed" not in m
               for m in r["meta"])


def test_rejection_with_icl_round_robin(server, tmp_path):
    cfg = config(server.url, scheme="rejection", temperature=0.7, max_attempts=6,
                 num_solutions=2, icl=icl_block(["A", "B"], strategy="round_robin"))
    p, out, bot = go(server, tmp_path, cfg, [ROW],
                     lambda q, s, i: "#### 5" if s == "B" else "#### 9")
    assert p.returncode == 0, p.stderr
    assert bot.log["Q: q1"] == ["A", "B", "A", "B"]
    r = rows_of(out)[0]
    assert r["output"] == [{"solution": "#### 5", "icl_setup": "B"}] * 2
    assert r["result"]["passed"] == 2
    assert r["result"]["failed"] == 2
    assert r["result"]["attempts"] == 4
    assert [(m["icl_setup"], m["evaluation_passed"]) for m in r["meta"]] == \
        [("A", False), ("B", True), ("A", False), ("B", True)]


# ------------------------------------------------------------- summary

def test_summary_solution_counts(server, tmp_path):
    cfg = config(server.url, scheme="rejection", temperature=0.7, max_attempts=4,
                 num_solutions=2)
    rows = [{"question": "q1", "answer": "5"}, {"question": "q2", "answer": "6"}]
    # q1: passes every time -> 2 solutions in 2 calls
    # q2: never passes -> 0 solutions in 4 calls
    p, out, _ = go(server, tmp_path, cfg, rows, lambda q, s, i: "#### 5")
    assert p.returncode == 0, p.stderr
    s = json.loads(p.stdout.strip())
    t = s["tasks"]["t"]
    assert t["total"] == 2
    assert t["total_solutions"] == 2
    assert t["avg_solutions_per_input"] == 1.0
    assert t["total_api_calls"] == 6
    res = rows_of(out)
    assert [len(r["output"]) for r in res] == [2, 0]


def test_icl_file_malformed_json_error_message_says_not_valid_json(server, tmp_path):
    # QA round 1: a malformed ICL file line must be reported as "not valid JSON",
    # and the run must stop before any API request is sent.
    (tmp_path / "bad_icl.jsonl").write_text(
        json.dumps({"input": {"question": "x"}, "output": "y"}) + "\n"
        + '{"input": {"question": "z"} "output": "w"}\n')
    cfg = config(server.url, icl=icl_block(["F"], strategy="fixed",
                                           file_setups={"F": "bad_icl.jsonl"}))
    p, out, _ = go(server, tmp_path, cfg, [ROW], lambda q, s, i: "#### 5")
    assert p.returncode == 1, (p.stdout, p.stderr)
    assert server.requests == []
    assert "not valid JSON" in p.stderr, p.stderr
