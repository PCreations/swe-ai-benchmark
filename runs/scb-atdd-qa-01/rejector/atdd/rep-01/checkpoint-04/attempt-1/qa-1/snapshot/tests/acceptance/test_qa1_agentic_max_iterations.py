"""QA round 1: "agentic max iterations: assert None is False".

Spec: "if max_iterations is hit, evaluation fails because output is null".
A loop that hits max_iterations must report result.passed == False, even
when the task has no evaluation block (the null-passed rule for omitted
evaluation only applies to rows that actually produced an output).
"""

import json

from test_agentic_completions import (  # noqa: F401  (asrv is a fixture)
    agentic_config, asrv, go, summary, tool_msgs)


def _loop_forever_chat(path, body):
    k = len(tool_msgs(body))
    return {"tool_calls": [("id%d" % k, "lookup", {"key": "employees"})]}


def test_max_iterations_without_evaluation_passed_false(asrv, tmp_path):
    row = {"question": "loop forever"}
    cfg = agentic_config(asrv.url, max_iterations=2, evaluation=False)
    p, rows = go(asrv, tmp_path, cfg, [row], _loop_forever_chat)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 2
    r = rows[0]
    assert r["output"] is None
    assert r["meta"]["finish_reason"] == "max_iterations"
    assert r["result"]["iterations"] == 2
    assert r["result"]["passed"] is False
    s = summary(p)
    assert s["failed"] == 1 and s["passed"] == 0


def test_completions_max_iterations_without_evaluation_passed_false(asrv, tmp_path):
    def h(path, body):
        return {"text": '<tool_call>\n{"name": "lookup", "arguments": '
                        '{"key": "employees"}}\n</tool_call>'}

    row = {"question": "loop"}
    cfg = agentic_config(asrv.url, max_iterations=2, evaluation=False,
                         extra_defaults='  api_type: "completions"\n'
                                        '  chat_template: "chatml"\n')
    p, rows = go(asrv, tmp_path, cfg, [row], h)
    assert p.returncode == 0, p.stderr
    assert len(asrv.requests) == 2
    r = rows[0]
    assert r["output"] is None
    assert r["meta"]["finish_reason"] == "max_iterations"
    assert r["result"]["passed"] is False
