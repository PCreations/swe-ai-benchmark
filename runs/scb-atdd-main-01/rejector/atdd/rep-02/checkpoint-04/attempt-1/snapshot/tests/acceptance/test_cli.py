from conftest import Reply, make_config, user_content

ROW = [{"question": "q", "answer": "5"}]


def ok(b, i):
    return Reply("#### 5")


# ---------------------------------------------------------------- overrides

def test_override_api_url(server, runner):
    server.responder = ok
    cfg = make_config("http://127.0.0.1:1")  # nothing listens here
    r = runner.run(cfg, ROW, extra=["--api-url", server.url])
    assert r.code == 0, r.stderr
    assert len(server.requests) == 1
    assert r.rows[0]["output"] == {"solution": "#### 5"}


def test_override_model(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url), ROW,
                   extra=["--model", "other-model"])
    assert r.code == 0, r.stderr
    assert server.requests[0]["model"] == "other-model"
    assert r.rows[0]["meta"]["model"] == "other-model"


def test_override_max_tokens(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url), ROW, extra=["--max-tokens", "33"])
    assert r.code == 0, r.stderr
    assert server.requests[0]["max_tokens"] == 33


def test_override_rpm_accepted(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url), ROW, extra=["--rpm", "300"])
    assert r.code == 0, r.stderr
    assert len(r.rows) == 1


def test_override_scheme_and_temperature(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url, scheme="greedy"), ROW,
                   extra=["--scheme", "sample", "--temperature", "0.5"])
    assert r.code == 0, r.stderr
    assert server.requests[0]["temperature"] == 0.5


def test_override_scheme_to_greedy_forces_zero(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url, scheme="sample", temperature=0.9),
                   ROW, extra=["--scheme", "greedy"])
    assert r.code == 0, r.stderr
    assert server.requests[0]["temperature"] == 0.0


def test_override_n_for_rejection(server, runner):
    server.responder = lambda b, i: Reply("#### 0")
    r = runner.run(make_config(server.url, scheme="rejection", n=5), ROW,
                   extra=["--n", "2"])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["attempts"] == 2
    assert len(server.requests) == 2
    assert row["output"] is None


def test_override_temperature_zero_for_sample_is_error(server, runner):
    r = runner.run(make_config(server.url, scheme="sample", temperature=0.7),
                   ROW, extra=["--temperature", "0"])
    assert r.code == 1
    assert r.stderr.strip()


# ---------------------------------------------------------------- summary

def test_summary_shape(server, runner):
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=45,
                                          completion_tokens=120)
    rows = [{"question": f"q{i}", "answer": "5"} for i in range(4)]
    r = runner.run(make_config(server.url), rows)
    assert r.code == 0, r.stderr
    s = r.summary
    for key in ("total", "passed", "failed", "total_prompt_tokens",
                "total_completion_tokens", "total_api_calls",
                "elapsed_seconds", "throughput_rpm"):
        assert key in s, key
    assert s["total"] == 4
    assert s["passed"] == 4
    assert s["failed"] == 0
    assert s["total_prompt_tokens"] == 180
    assert s["total_completion_tokens"] == 480
    assert s["total_api_calls"] == 4
    assert isinstance(s["elapsed_seconds"], (int, float))
    assert s["elapsed_seconds"] >= 0
    assert round(s["elapsed_seconds"], 1) == s["elapsed_seconds"]
    assert isinstance(s["throughput_rpm"], (int, float))
    assert round(s["throughput_rpm"], 1) == s["throughput_rpm"]


def test_summary_throughput_consistent_with_slow_server(server, runner):
    server.responder = lambda b, i: Reply("#### 5", delay=1.0)
    rows = [{"question": f"q{i}", "answer": "5"} for i in range(4)]
    r = runner.run(make_config(server.url), rows)
    assert r.code == 0, r.stderr
    s = r.summary
    assert s["total_api_calls"] == 4
    assert s["elapsed_seconds"] >= 0.9
    expected = s["total_api_calls"] / s["elapsed_seconds"] * 60
    # elapsed_seconds is rounded to 0.1s; allow for that
    assert abs(s["throughput_rpm"] - expected) <= expected * 0.08 + 0.1


# ---------------------------------------------------------------- errors

def test_missing_placeholder_field_row0(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url, evaluation=None),
                   [{"text": "hello"}])
    assert r.code == 1
    assert "question" in r.stderr
    assert "0" in r.stderr


def test_missing_placeholder_field_later_row(server, runner):
    server.responder = ok
    rows = [{"question": "a", "answer": "1"},
            {"question": "b", "answer": "1"},
            {"question": "c", "answer": "1"},
            {"prompt": "d", "answer": "1"}]
    r = runner.run(make_config(server.url), rows)
    assert r.code == 1
    assert "question" in r.stderr
    assert "3" in r.stderr


def test_missing_placeholder_in_system_prompt(server, runner):
    server.responder = ok
    cfg = make_config(server.url)
    cfg["task"]["prompt"]["system"] = "You are {persona}."
    r = runner.run(cfg, [{"question": "q", "answer": "1"}])
    assert r.code == 1
    assert "persona" in r.stderr


def test_missing_answer_field_is_input_error(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url), [{"question": "q"}])
    assert r.code == 1
    assert r.stderr.strip()


def test_malformed_input_jsonl(server, runner):
    server.responder = ok
    p = runner.write_raw('{"question": "q", "answer": "1"}\n{not json\n',
                         "bad.jsonl")
    r = runner.run(make_config(server.url), input_path=p)
    assert r.code == 1
    assert r.stderr.strip()


def test_missing_input_file(server, runner, tmp_path):
    r = runner.run(make_config(server.url),
                   input_path=tmp_path / "does_not_exist.jsonl")
    assert r.code == 1
    assert r.stderr.strip()


def test_missing_config_file(server, runner, tmp_path):
    r = runner.run(tmp_path / "nope.yaml", ROW)
    assert r.code == 1
    assert r.stderr.strip()


def test_malformed_yaml(server, runner):
    p = runner.write_raw("task: [unclosed\n  - : :\n", "bad.yaml")
    r = runner.run(p, ROW)
    assert r.code == 1
    assert r.stderr.strip()


def test_real_yaml_config(server, runner):
    server.responder = lambda b, i: Reply("2 + 3 = 5\n#### 5")
    text = f"""task:
  name: "math_solve"
  api_url: "{server.url}"
  model: "gpt-4"
  rpm: 60
  prompt:
    system: "Solve the math problem. Final answer after ####."
    user: "{{question}}"
  generation:
    scheme: "greedy"
    max_tokens: 256
  evaluation:
    type: "exact_match"
    answer_field: "answer"
    extract: "last_number"
  output_field: "solution"
"""
    p = runner.write_raw(text, "real.yaml")
    r = runner.run(p, [{"question": "What is 2 + 3?", "answer": "5"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row == {
        "input": {"question": "What is 2 + 3?", "answer": "5"},
        "output": {"solution": "2 + 3 = 5\n#### 5"},
        "result": {"passed": True, "extracted_answer": "5", "attempts": 1},
        "meta": row["meta"],
    }
    assert row["meta"]["model"] == "gpt-4"
    assert server.requests[0]["max_tokens"] == 256
    assert server.requests[0]["temperature"] == 0.0
    assert server.requests[0]["messages"][1]["content"] == "What is 2 + 3?"


def _cfg_error(server, runner, mutate, rows=ROW):
    server.responder = ok
    cfg = make_config(server.url)
    mutate(cfg["task"])
    r = runner.run(cfg, rows)
    assert r.code == 1, (r.stdout, r.stderr)
    assert r.stderr.strip()
    assert len(server.requests) == 0
    return r


def test_rejection_requires_evaluation(server, runner):
    def m(t):
        t["generation"]["scheme"] = "rejection"
        t["generation"]["temperature"] = 0.7
        t["generation"]["n"] = 3
        del t["evaluation"]
    _cfg_error(server, runner, m)


def test_sample_requires_positive_temperature(server, runner):
    def m(t):
        t["generation"]["scheme"] = "sample"
        t["generation"]["temperature"] = 0.0
    _cfg_error(server, runner, m)


def test_rejection_requires_positive_temperature(server, runner):
    def m(t):
        t["generation"]["scheme"] = "rejection"
        t["generation"]["temperature"] = 0.0
        t["generation"]["n"] = 3
    _cfg_error(server, runner, m)


def test_invalid_scheme(server, runner):
    def m(t):
        t["generation"]["scheme"] = "beam"
    _cfg_error(server, runner, m)


def test_invalid_scheme_cli_override(server, runner):
    server.responder = ok
    r = runner.run(make_config(server.url), ROW, extra=["--scheme", "beam"])
    assert r.code != 0
    assert len(server.requests) == 0


def test_exact_match_requires_answer_field(server, runner):
    def m(t):
        t["evaluation"] = {"type": "exact_match", "extract": "last_number"}
    _cfg_error(server, runner, m)


def test_contains_requires_answer_field(server, runner):
    def m(t):
        t["evaluation"] = {"type": "contains"}
    _cfg_error(server, runner, m)


def test_regex_requires_pattern(server, runner):
    def m(t):
        t["evaluation"] = {"type": "regex"}
    _cfg_error(server, runner, m)


def test_unknown_evaluation_type(server, runner):
    def m(t):
        t["evaluation"] = {"type": "fuzzy", "answer_field": "answer"}
    _cfg_error(server, runner, m)


def test_unknown_extract_method(server, runner):
    def m(t):
        t["evaluation"]["extract"] = "first_word"
    _cfg_error(server, runner, m)


def test_missing_task_key(server, runner):
    server.responder = ok
    p = runner.write_raw('{"not_task": {}}', "cfg.yaml")
    r = runner.run(p, ROW)
    assert r.code == 1
    assert r.stderr.strip()
